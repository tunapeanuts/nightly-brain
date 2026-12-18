"""index と sleep の処理の流れ。走査 → カード作り → 関連付け → グループ分け → 前回との対応付け
→ グループの命名 → メモへのリンクの書き込み（有効なときだけ） → 記録 → レポートと整理ノート
→ Vault の git へのコミット。

index と sleep は同じ流れを通る。sleep は AI の呼び出し回数に上限を設け、確認なしで動く。
AI の結果は 1 回の呼び出しごとに保存する。途中で止まっても、やり直せば続きから処理する。
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from .ai import (
    CARDS_PROMPT_VERSION,
    NAME_GROUPS_PER_CALL,
    NAME_MEMBERS,
    NAMES_PROMPT_VERSION,
    AIFn,
    CallRecord,
    CatalogEntry,
    GroupBrief,
    Related,
    card_batches,
    excerpt,
    link_chunks,
    links_version,
    make_cards,
    make_runner,
    name_groups,
    pick_links,
)
from .analyze import (
    Group,
    diff_links,
    find_clusters,
    graph_hash,
    link_pairs,
    rank_members,
    top_concepts,
    track_groups,
)
from .config import Config
from .discovery import (
    ANALOGY_PAIRS_PER_NIGHT,
    BRIDGES_PER_NIGHT,
    REDISCOVERIES_PER_NIGHT,
    STORIES_PER_CALL,
    STORY_PROMPT_VERSION,
    analogy_pairs,
    bridge_candidates,
    checked_keys,
    drop_stale,
    gap_pairs,
    groups_basis,
    judge_analogies,
    judge_bridges,
    judge_gaps,
    judge_rediscoveries,
    record_checked,
    rediscovery_candidates,
    rename_discoveries,
    stale_first,
    story_targets,
    write_stories,
)
from .lang import count, set_language, tr, versioned
from .report import write_discovery_notes, write_group_notes, write_report
from .store import (
    GitError,
    NoteRecord,
    commit_state,
    load_discoveries,
    load_groups,
    load_records,
    load_rejected,
    lock,
    new_run_id,
    pair,
    save_discoveries,
    save_groups,
    save_history,
    save_records,
    save_rejected,
)
from .vault import Note, scan
from .writer import LinkSkip, plan_links, write_links


@dataclass
class IndexPlan:
    notes: list[Note]
    eligible: dict[str, Note]
    records: dict[str, NoteRecord]  # 名前の変更と削除を反映済み（まだ保存していない）
    renamed: dict[str, str] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    to_card: list[Note] = field(default_factory=list)
    to_link: list[str] = field(default_factory=list)
    to_name: list[str] = field(default_factory=list)  # 名前を待っているグループ（今回新しくできる分は含まない）
    rejected: set[tuple[str, str]] = field(default_factory=set)  # 利用者が拒否したリンクの組
    dropped: int = 0  # 拒否されたため取り除いたリンクの数

    @property
    def card_batches(self) -> list[list[Note]]:
        return card_batches(self.to_card)

    @property
    def card_calls(self) -> int:
        return len(self.card_batches)

    @property
    def link_calls(self) -> int:
        """見込み。カードをまだ作っていないメモは topic として数える。"""
        kinds = {p: r.card.kind for p, r in self.records.items()}
        return len(link_chunks(self.to_link, kinds, self.eligible))

    @property
    def name_calls(self) -> int:
        return math.ceil(len(self.to_name) / NAME_GROUPS_PER_CALL)

    @property
    def total_calls(self) -> int:
        return self.card_calls + self.link_calls + self.name_calls

    @property
    def chars_to_send(self) -> int:
        return sum(len(excerpt(n)) for n in self.to_card)

    @property
    def skipped(self) -> dict[str, int]:
        return {
            "local_only": sum(n.local_only for n in self.notes),
            "unreadable": sum(n.text is None for n in self.notes),
            "too_short": sum(n.text is not None and not n.local_only and not n.eligible for n in self.notes),
            "broken_marker": sum(n.block_error is not None for n in self.notes),
        }


def reconcile(records: dict[str, NoteRecord], eligible: dict[str, Note]) -> tuple[dict[str, str], list[str]]:
    """名前の変わったメモ（本文が同じ）を追跡し、消えたメモを取り除く。records を書き換える。"""
    unclaimed: dict[str, list[str]] = {}
    for path, note in eligible.items():
        if path not in records:
            unclaimed.setdefault(note.body_hash, []).append(path)
    renamed: dict[str, str] = {}
    missing = sorted(p for p in records if p not in eligible)
    for old in missing:
        candidates = [c for c in unclaimed.get(records[old].body_hash, []) if c not in renamed.values()]
        if len(candidates) == 1:
            new = candidates[0]
            record = records.pop(old)
            record.path = new
            record.body_hash = eligible[new].body_hash
            records[new] = record
            renamed[old] = new
    removed = [p for p in missing if p not in renamed]
    for path in removed:
        records.pop(path)
    for record in records.values():
        fixed: list[Related] = []
        for rel in record.related:
            dst = renamed.get(rel.path, rel.path)
            if dst in records and dst != record.path and all(x.path != dst for x in fixed):
                fixed.append(Related(dst, rel.reason))
        record.related = fixed
    return renamed, removed


def plan_index(vault: Path, config: Config) -> IndexPlan:
    set_language(config.language)
    notes = scan(vault, config)
    eligible = {n.path: n for n in notes if n.eligible}
    records = load_records(vault)
    renamed, removed = reconcile(records, eligible)
    rejected = {pair(renamed.get(a, a), renamed.get(b, b)) for a, b in load_rejected(vault)}
    dropped = 0
    for record in records.values():
        kept = [r for r in record.related if pair(record.path, r.path) not in rejected]
        dropped += len(record.related) - len(kept)
        record.related = kept
    model = config.llm.model_label
    to_card = [
        n
        for p, n in sorted(eligible.items())
        if p not in records
        or records[p].body_hash != n.body_hash
        or records[p].card.prompt != versioned(CARDS_PROMPT_VERSION)
        or records[p].card.model != model
    ]
    carding = {n.path for n in to_card}
    to_link = sorted(carding | {p for p, r in records.items() if r.links_prompt != links_version(r.card.kind)})
    groups = (load_groups(vault) or {"groups": []})["groups"]
    to_name = [g["id"] for g in groups if g.get("named") != versioned(NAMES_PROMPT_VERSION)]
    return IndexPlan(notes, eligible, records, renamed, removed, to_card, to_link, to_name, rejected, dropped)


@dataclass
class CycleResult:
    run_id: str
    cards_made: int
    links_made: int
    calls: list[CallRecord]
    groups: int
    deferred: bool  # 呼び出し回数の上限で、処理を残したか
    halted: bool  # 呼び出しに失敗したため、処理を残したか
    pending: int  # まだカードか関連先がないメモの数
    changes: dict
    named: int  # 今回名前を付けたグループの数
    unnamed: int  # まだ名前のないグループの数
    events: list[dict]
    discoveries: list[dict] = field(default_factory=list)  # 今回の発見
    link_writes: list[dict] = field(default_factory=list)  # メモへの書き込み（変更前後の管理領域）
    link_skips: list[LinkSkip] = field(default_factory=list)
    report: Path | None = None
    commit: str | None = None  # Vault の git に作ったコミット
    commit_error: str | None = None


def _discover(
    vault: Path,
    plan: IndexPlan,
    records: dict[str, NoteRecord],
    groups: list[Group],
    run: AIFn,
    calls: list[CallRecord],
    budget_left: Callable[[], bool],
    run_id: str,
    started: datetime,
    log: Callable[[str], None],
) -> tuple[list[dict], int]:
    """再発見、橋渡し、欠けたつながり、類推の順に、候補があって予算が残っていれば AI に確かめさせる。

    そのあと、予算が残っていれば、文章のない発見を朝に読む文章にさせる。

    返すのは今回の発見と、根拠を確かめられなかった数。discoveries.json を更新する。
    """
    data = load_discoveries(vault)
    if plan.renamed:
        rename_discoveries(data, plan.renamed)
    checked = checked_keys(data)
    notes = plan.eligible
    found: list[dict] = []
    unverified = 0
    dirty = bool(plan.renamed)

    def take(items: list[dict], record: CallRecord, bad: int, keys: list[tuple[str, ...]]) -> bool:
        nonlocal unverified, dirty
        calls.append(record)
        if record.error:
            return False
        unverified += bad
        record_checked(data, keys)
        for item in items:
            found.append({"id": f"d{data['next_id']}", "date": started.date().isoformat(), "run_id": run_id, **item})
            data["next_id"] += 1
            data["items"].append(found[-1])
        dirty = True
        log(
            tr(
                f"発見（{record.task}）: {len(keys)} 件を確かめ、{len(items)} 件を採用",
                f"Discoveries ({record.task}): checked {count(len(keys), 'candidate')}, kept {len(items)}",
            )
        )
        return True

    if budget_left() and (cands := rediscovery_candidates(records, notes, started.date(), checked)):
        cands = stale_first(cands, lambda c: c.key, data)
        take(*judge_rediscoveries(cands[:REDISCOVERIES_PER_NIGHT], records, notes, run))
    if budget_left() and (cands := bridge_candidates(records, groups, checked)):
        cands = stale_first(cands, lambda c: c.key, data)
        take(*judge_bridges(cands[:BRIDGES_PER_NIGHT], records, notes, groups, run))
    basis = groups_basis(groups)
    if budget_left() and data.get("gap_waiting") != basis and (pairs := gap_pairs(records, groups, checked)):
        *result, picked = judge_gaps(pairs, records, notes, groups, run)
        if take(*result):
            if picked:
                data.pop("gap_waiting", None)
            else:
                data["gap_waiting"] = basis  # 何も選ばれなかった。グループが変わるまで聞き直さない
                drop_stale(data, {("gap", a, b) for a, b in pairs})  # 今の版では選ばれない、古い版の発見
    if budget_left() and (pairs := analogy_pairs(records, groups, checked)):
        pairs = stale_first(pairs, lambda p: ("analogy", *p), data)
        take(*judge_analogies(pairs[:ANALOGY_PAIRS_PER_NIGHT], records, notes, groups, run))
    if budget_left() and (targets := story_targets(data, notes)[:STORIES_PER_CALL]):
        stories, record = write_stories(targets, notes, run)
        calls.append(record)
        if not record.error:
            for item in targets:  # 確かめられなかった文章も、書き直させない（レポートはプログラムの文章で出す）
                item["story_prompt"] = versioned(STORY_PROMPT_VERSION)
                if item["id"] in stories:
                    item["story"] = stories[item["id"]]
                else:
                    item.pop("story", None)
            dirty = True
            log(
                tr(
                    f"発見の文章: {len(targets)} 件のうち {len(stories)} 件を採用",
                    f"Discovery paragraphs: kept {len(stories)} of {len(targets)}",
                )
            )
    if dirty:
        save_discoveries(vault, data)
    return found, unverified


def _mtime_date(path: Path, today: date) -> str:
    """初めて見たメモの、本文が最後に変わった日。ファイルの更新日時を使う（今日より後にはしない）。"""
    try:
        day = date.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return today.isoformat()
    return min(day, today).isoformat()


def _previous_groups(vault: Path, renamed: dict[str, str]) -> tuple[list[Group], int, str | None]:
    """前回のグループ、次に使う ID、グラフの指紋。名前の変更を反映する。"""
    data = load_groups(vault) or {"groups": []}
    groups = [
        Group(
            g["id"],
            g["name"],
            renamed.get(g["center"], g["center"]),
            [renamed.get(m, m) for m in g["members"]],
            g.get("summary", ""),
            g.get("named"),
        )
        for g in data["groups"]
    ]
    next_id = data.get("next_id") or max((int(g.id[1:]) for g in groups), default=0) + 1
    return groups, next_id, data.get("graph_hash")


def _brief(group: Group, records: dict[str, NoteRecord], eligible: dict[str, Note]) -> GroupBrief:
    """命名のために AI に見せる、グループの中身。対象のメモ（local_only でないもの）だけを使う。"""
    members = [p for p in rank_members(group.members, records) if p in eligible]
    entries = [CatalogEntry(p, eligible[p].title, records[p].card) for p in members[:NAME_MEMBERS]]
    return GroupBrief(group.id, len(group.members), top_concepts(group.members, records, 8), entries)


def _apply_names(events: list[dict], groups: list[Group]) -> None:
    """命名のあとで、イベントに書いた今回のグループの名前を差し替える。"""
    current = {g.id: g for g in groups}
    for e in events:
        if e["type"] in ("CREATED", "UPDATED", "MERGED") and e["group"] in current:
            e["name"] = current[e["group"]].name
        if e["type"] == "CREATED" and e["group"] in current:
            e["summary"] = current[e["group"]].summary
        for x in e.get("into", []):
            if x["group"] in current:
                x["name"] = current[x["group"]].name


def _failure(error: str | None) -> str:
    """ログの行の末尾に付ける、呼び出しの失敗。"""
    return tr(f"（失敗: {error}）", f" (failed: {error})") if error else ""


def run_cycle(
    vault: Path,
    config: Config,
    *,
    command: str = "index",
    run: AIFn | None = None,
    max_calls: int | None = None,
    commit: bool = True,
    log: Callable[[str], None] = lambda _msg: None,
) -> CycleResult:
    set_language(config.language)
    run = run or make_runner(config.llm.provider, config.llm.command, config.llm.model)
    started = datetime.now()
    today = started.date().isoformat()
    calls: list[CallRecord] = []
    cards_made = links_made = 0
    added: list[str] = []
    changed: list[str] = []
    deferred = False

    def can_call() -> bool:
        """もう 1 回 AI を呼んでよいか。失敗した呼び出しがあれば、使用量の上限などの可能性があるので止める。"""
        nonlocal deferred
        if any(c.error for c in calls):
            return False
        if max_calls is not None and len(calls) >= max_calls:
            deferred = True
            return False
        return True

    with lock(vault):
        run_id = new_run_id(vault, started)
        plan = plan_index(vault, config)
        records = plan.records
        links_before = link_pairs(records)  # 名前の変更を反映し、消えたメモのリンクを除いたもの
        if plan.renamed or plan.removed or plan.dropped:
            save_records(vault, records)
        if plan.renamed and plan.rejected:
            save_rejected(vault, plan.rejected)  # 名前の変更を反映する

        # カード作り
        batches = plan.card_batches
        for i, batch in enumerate(batches, 1):
            if not can_call():
                break
            cards, record = make_cards(batch, run, config.llm.model_label)
            calls.append(record)
            for note in batch:
                card = cards.get(note.path)
                if card is None:
                    continue
                old = records.get(note.path)
                if old is None:
                    added.append(note.path)
                    since = _mtime_date(vault / note.path, started.date())
                elif old.body_hash != note.body_hash:
                    changed.append(note.path)
                    since = today
                else:
                    since = old.changed
                records[note.path] = NoteRecord(
                    note.path,
                    note.body_hash,
                    card,
                    related=old.related if old else [],
                    links_prompt=None,
                    updated=today,
                    changed=since,
                )
                cards_made += 1
            save_records(vault, records)
            log(
                tr(
                    f"カード {i}/{len(batches)}: {len(cards)}/{len(batch)} 件",
                    f"Cards {i}/{len(batches)}: {len(cards)}/{count(len(batch), 'note')}",
                )
                + _failure(record.error)
            )

        # 関連付け
        targets = [
            p for p in plan.to_link if p in records and records[p].links_prompt != links_version(records[p].card.kind)
        ]
        catalog = [
            CatalogEntry(p, plan.eligible[p].title, records[p].card) for p in sorted(records) if p in plan.eligible
        ]
        chunks = link_chunks(targets, {p: r.card.kind for p, r in records.items()}, plan.eligible)
        for i, chunk in enumerate(chunks, 1):
            if not can_call():
                break
            links, record = pick_links(
                chunk, catalog, run, config.links.max_per_note, config.links.max_per_log, plan.eligible
            )
            calls.append(record)
            for src, related in links.items():
                records[src].related = [r for r in related if pair(src, r.path) not in plan.rejected]
                records[src].links_prompt = links_version(records[src].card.kind)
                records[src].updated = today
                links_made += 1
            save_records(vault, records)
            log(
                tr(
                    f"関連付け {i}/{len(chunks)}: {len(links)}/{len(chunk)} 件",
                    f"Linking {i}/{len(chunks)}: {len(links)}/{count(len(chunk), 'note')}",
                )
                + _failure(record.error)
            )

        # グループ分けと、前回との対応付け
        previous, next_id, previous_hash = _previous_groups(vault, plan.renamed)
        params = {
            "resolution": config.groups.resolution,
            "seed": config.groups.seed,
            "min_size": config.groups.min_size,
        }
        current_hash = graph_hash(records, params)
        if current_hash == previous_hash:
            groups, events = previous, []  # グラフが同じなら、グループも前回のまま
        else:
            clusters = find_clusters(
                records,
                resolution=config.groups.resolution,
                seed=config.groups.seed,
                previous=[g.members for g in previous],
            )
            big = [c for c in clusters if len(c) >= config.groups.min_size]
            groups, events, next_id = track_groups(previous, big, records, next_id)

        # グループの命名
        named = 0
        waiting = [g for g in groups if g.named != versioned(NAMES_PROMPT_VERSION)]
        briefs = [_brief(g, records, plan.eligible) for g in waiting]
        chunks = [briefs[i : i + NAME_GROUPS_PER_CALL] for i in range(0, len(briefs), NAME_GROUPS_PER_CALL)]
        by_id = {g.id: g for g in groups}
        for i, chunk in enumerate(chunks, 1):
            if not can_call():
                break
            existing = sorted(g.name for g in groups if g.named == versioned(NAMES_PROMPT_VERSION))
            names, record = name_groups(chunk, existing, run)
            calls.append(record)
            for gid, (name, summary) in names.items():
                by_id[gid].name, by_id[gid].summary, by_id[gid].named = name, summary, versioned(NAMES_PROMPT_VERSION)
                named += 1
            log(
                tr(
                    f"命名 {i}/{len(chunks)}: {len(names)}/{len(chunk)} 個",
                    f"Naming {i}/{len(chunks)}: {len(names)}/{count(len(chunk), 'group')}",
                )
                + _failure(record.error)
            )
        unnamed = sum(1 for g in groups if g.named != versioned(NAMES_PROMPT_VERSION))
        _apply_names(events, groups)

        # 発見。整理のあとの、予算が残っているときだけの追加の処理（残っていなくても保留にはしない）
        def budget_left() -> bool:
            return not any(c.error for c in calls) and (max_calls is None or len(calls) < max_calls)

        found, unverified = _discover(vault, plan, records, groups, run, calls, budget_left, run_id, started, log)

        events += diff_links(links_before, link_pairs(records))

        # メモへのリンクの書き込み
        writes: list[dict] = []
        link_skips: list[LinkSkip] = []
        if config.links.enabled:
            planned, link_skips = plan_links(
                vault,
                scan(vault, config),
                records,
                plan.rejected,
                fmt=config.links.format,
                max_per_note=config.links.max_per_note,
                max_per_log=config.links.max_per_log,
                heading=config.links.heading,
            )
            done, late = write_links(vault, planned)
            link_skips += late
            writes = [{"path": w.path, "action": w.action, "before": w.before, "after": w.after} for w in done]
            if planned or link_skips:
                log(
                    tr(
                        f"リンクの書き込み: {len(done)} 件、スキップ {len(link_skips)} 件",
                        f"Writing links: {count(len(done), 'note')} written, {len(link_skips)} skipped",
                    )
                )
        save_groups(vault, {
            "generated": started.isoformat(timespec="seconds"),
            "params": params,
            "graph_hash": current_hash,
            "next_id": next_id,
            "groups": [asdict(g) for g in groups],
        })  # fmt: skip

        pending = sum(
            1
            for p, n in plan.eligible.items()
            if p not in records
            or records[p].body_hash != n.body_hash
            or records[p].links_prompt != links_version(records[p].card.kind)
        )
        halted = any(c.error for c in calls)
        changes = {"added": added, "changed": changed, "removed": plan.removed, "renamed": plan.renamed}
        save_history(vault, run_id, {
            "run_id": run_id,
            "command": command,
            "started": started.isoformat(timespec="seconds"),
            "finished": datetime.now().isoformat(timespec="seconds"),
            "notes": len(plan.notes),
            "eligible": len(plan.eligible),
            "skipped": plan.skipped,
            "changes": changes,
            "cards_made": cards_made,
            "links_made": links_made,
            "groups": len(groups),
            "named": named,
            "unnamed": unnamed,
            "max_calls": max_calls,
            "deferred": deferred,
            "halted": halted,
            "pending": pending,
            "calls": [asdict(c) for c in calls],
            "events": events,
            "discoveries": found,
            "unverified": unverified,
            "link_writes": writes,
            "link_skips": [asdict(x) for x in link_skips],
        })  # fmt: skip
        report = write_report(vault, started.date())
        write_group_notes(vault, groups, records)
        write_discovery_notes(vault, load_discoveries(vault)["items"], set(plan.eligible))

        result = CycleResult(
            run_id,
            cards_made,
            links_made,
            calls,
            len(groups),
            deferred,
            halted,
            pending,
            changes,
            named,
            unnamed,
            events,
            found,
            writes,
            link_skips,
            report,
        )
        if commit:
            try:
                result.commit = commit_state(vault, f"nightlybrain: {command} {run_id}")
            except (GitError, OSError, subprocess.SubprocessError) as exc:
                result.commit_error = str(exc)
    return result
