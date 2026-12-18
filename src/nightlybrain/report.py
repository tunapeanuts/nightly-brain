"""利用者が読む生成物。Dream Report と、グループごとの整理ノート。AI は呼ばない。

- Dream Report: その日の実行の記録（history）から組み立て、_NightlyBrain/reports/NB-YYYY-MM-DD.md と
  同じ内容の .json を書く。1 日に何回実行しても、その日の分を 1 つのファイルにまとめる。
- 整理ノート: _NightlyBrain/groups/ に、グループごとに 1 つと、一覧を 1 つ書く。毎回書き直す。
- 発見の一覧: _NightlyBrain/discoveries/発見一覧.md に、これまでの発見を観点（種類）ごとに新しい順に書く。
  毎回書き直す。

AI が書いた文字列（概念、理由）やファイル名は、Markdown の記号を無害化してから出す。
リンクは、記録にあるメモのパスからだけ作る。
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path

from .ai import NAMES_PROMPT_VERSION, clean
from .analyze import Group, rank_members, top_concepts
from .config import OUTPUT_DIR
from .discovery import item_paths, note_title
from .store import NoteRecord, atomic_write, load_discoveries, load_histories

REPORTS_DIR = "reports"
# Dream Report のファイル名の頭。日付だけの名前だと、同じ日の日記（2026-12-18.md など）と名前が重なり、
# エディタの検索や wikilink で取り違えるため。
REPORT_PREFIX = "NB-"
GROUPS_DIR = "groups"
GROUPS_INDEX = "グループ一覧.md"
DISCOVERIES_DIR = "discoveries"
DISCOVERIES_INDEX = "発見一覧.md"
GROUP_NOTE = re.compile(r"^g\d+( .*)?\.md$")  # 整理ノートのファイル名。これに合うものだけを消してよい
MAX_ITEMS = 30  # 1 つの一覧に出す最大の件数。残りは件数だけを書く
# 発見の観点（種類）。この順に並べる
KINDS = {
    "rediscovery": ("再発見", "最近書いたメモと関係する、長く手を入れていない古いメモ。"),
    "bridge": ("橋渡し", "2 つ以上のグループ（分野）のメモを、1 つのメモがつないでいるところ。"),
    "gap": ("欠けたつながり", "内容は関係しているのに、メモどうしのリンクがほとんどない分野の組。"),
    "analogy": ("類推", "扱う対象は違うのに、問題や手法の形が同じメモの組。"),
}

# 打ち消す記号。リンク、画像、HTML、強調、コード、見出し、Obsidian のタグ（#）、数式（$）、wikilink と
# 埋め込み（[[ ]]）は、記号 1 つで始まるので、いつも打ち消す。下線（_）は、文字（日本語を含む）に挟まれて
# いれば強調にならないので残す（snake_case の名前が読みにくくならないように）。Obsidian のハイライト（==）と
# コメント（%%）、HTML の文字参照（&amp; など）は、その並びのときだけ打ち消す。
_MARKUP = re.compile(
    r"([\\`*\[\]<>#~$])"
    r"|(?<![^\W_])_|_(?![^\W_])"
    r"|==|%%"
    r"|&(?=#?[A-Za-z0-9]+;)"
)
_HREF_UNSAFE = set(" %()<>[]#?\\|^`{}\"'")


def text(value: object) -> str:
    """1 行のテキストにし、制御文字を取り除き、Markdown（と Obsidian）の記号を打ち消す。"""
    return _MARKUP.sub(lambda m: "".join("\\" + c for c in m.group(0)), clean(value, 10_000))


def escape_href(target: str) -> str:
    """リンク先のパスのうち、Markdown のリンクを壊す文字を % で書き換える。"""
    return "".join(f"%{ord(c):02X}" if c in _HREF_UNSAFE else c for c in target)


def note_link(path: str) -> str:
    """_NightlyBrain/ の下の 1 段深いフォルダ（reports/、groups/）から見た、メモへの相対リンク。"""
    return f"[{text(posixpath.splitext(posixpath.basename(path))[0])}](../../{escape_href(path)})"


_FILENAME_UNSAFE = re.compile(r'[\\/:*?"<>|#^\[\]%{}$`!&=~\x00-\x1f\x7f]')


def group_note_name(group: Group) -> str:
    """整理ノートのファイル名。ID と名前から作り、ファイル名に使えない文字を取り除く。"""
    name = " ".join(_FILENAME_UNSAFE.sub(" ", group.name).split()).strip(". ")[:40].rstrip()
    return f"{group.id} {name}.md" if name else f"{group.id}.md"


def report_path(vault: Path, day: date) -> Path:
    return vault / OUTPUT_DIR / REPORTS_DIR / f"{REPORT_PREFIX}{day.isoformat()}.md"


def write_report(vault: Path, day: date) -> Path | None:
    """その日の実行の記録から、レポートを書き直す。記録がなければ何もしない。"""
    runs = load_histories(vault, f"{day:%Y%m%d}")
    if not runs:
        return None
    path = report_path(vault, day)
    stories = {x["id"]: x["story"] for x in load_discoveries(vault)["items"] if x.get("story")}
    atomic_write(path, render(day, runs, stories))
    data = {"version": 1, "date": day.isoformat(), "runs": runs}
    atomic_write(path.with_suffix(".json"), json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return path


def _items(lines: list[str]) -> list[str]:
    shown = [f"- {line}" for line in lines[:MAX_ITEMS]]
    if len(lines) > MAX_ITEMS:
        shown.append(f"- ほか {len(lines) - MAX_ITEMS} 件")
    return shown


def _group(event: dict) -> str:
    return f"{event['group']}「{text(event['name'])}」"


def _duration(run: dict) -> str:
    seconds = int((datetime.fromisoformat(run["finished"]) - datetime.fromisoformat(run["started"])).total_seconds())
    return f"{seconds // 60} 分 {seconds % 60} 秒" if seconds >= 60 else f"{seconds} 秒"


def _group_line(e: dict) -> str:
    kind = e["type"]
    if kind == "CREATED":
        sources = "、".join(f"{g} から {n} 件" for g, n in e["sources"].items())
        summary = f" {text(e['summary'])}" if e.get("summary") else ""
        return f"新しいグループ {_group(e)}（{e['size']} 件）" + (f"。{sources}" if sources else "") + summary
    if kind == "REMOVED":
        dest = "、".join(f"{g} へ {n} 件" for g, n in e["destinations"].items())
        return f"{_group(e)}（{e['size']} 件）がなくなった" + (f"。{dest}" if dest else "")
    if kind == "SPLIT":
        into = "、".join(f"{_group(x)}（{x['size']} 件）" for x in e["into"])
        return f"{_group(e)} が分かれた → {into}"
    if kind == "MERGED":
        origin = "、".join(f"{_group(x)}（{x['size']} 件）" for x in e["from"])
        return f"{origin} がまとまって {_group(e)}（{e['size']} 件）になった"
    added = "、".join(note_link(p) for p in e["added"][:10]) + (" ほか" if len(e["added"]) > 10 else "")
    removed = "、".join(note_link(p) for p in e["removed"][:10]) + (" ほか" if len(e["removed"]) > 10 else "")
    parts = ([f"加わった {added}"] if e["added"] else []) + ([f"外れた {removed}"] if e["removed"] else [])
    renamed = e.get("previous_name")
    was = f"（旧名「{text(renamed)}」）" if renamed and renamed != e["name"] else ""
    return f"{_group(e)}{was}（{e['size']} 件）: " + " / ".join(parts)


def _sentence(value: str) -> str:
    """文の終わりに句点がなければ付ける。"""
    return value if not value or value.endswith(("。", "！", "？", ".", "!", "?")) else value + "。"


def _plain_story(item: dict, link: Callable[[str], str], esc: Callable[[object], str] = text) -> str:
    """AI の文章がないときに、記録からプログラムで組み立てる文章。

    link はメモの呼び方、esc は記録の文字列の打ち消し方（Markdown なら text）。
    """
    groups = "と".join(f"『{esc(g['name'])}』" for g in item.get("groups", []))
    fact = _sentence(esc(item["fact"]))
    kind = item["kind"]
    if kind == "rediscovery":
        recent, old = item["notes"]
        story = (
            f"最近の『{link(recent)}』に関係して、{item['old_changed']} から手を入れていない『{link(old)}』が"
            f"ありました。{fact}"
        )
    elif kind == "bridge":
        story = f"『{link(item['notes'][0])}』が、{groups}をつないでいます。{fact}"
    elif kind == "gap":
        story = f"{groups}は内容が関係しているのに、メモどうしのリンクが {item['links']} 本しかありません。{fact}"
    else:
        story = f"{groups}に、同じ形のメモがあります（{esc(item['structure'])}）。{fact}"
    if "quotes" in item:
        said = "、".join(f"『{link(p)}』には「{esc(q)}」" for p, q in zip(item["notes"], item["quotes"], strict=True))
        story += f"{said}とあります。"
    else:
        story += f"メモには「{esc(item['quote'])}」とあります。"
    if item.get("via"):
        story += f"つながる先は{'、'.join(f'『{link(p)}』' for p in item['via'])}です。"
    if item.get("idea"):
        story += _sentence(esc(item["idea"]))
    return story


def story_text(item: dict) -> str:
    """発見 1 件の文章（ターミナル向けに、打ち消しもリンクもしない）。AI の文章がなければ組み立てる。"""
    return item.get("story") or _plain_story(item, note_title, str)


def discovery_lines(item: dict, existing: set[str] | None = None, lead: str = "") -> list[str]:
    """発見 1 件を 1 段落の文章にする。AI の文章があればそれを使い、題名をメモへのリンクにする。

    existing を渡すと、今はないメモをリンクにしない。lead は段落の頭に付ける言葉（発見の一覧では日付）。
    """

    def link(path: str) -> str:
        return note_link(path) if existing is None or path in existing else f"{text(path)}（今はない）"

    story = item.get("story")
    if story:
        paragraph = text(story)
        for path in dict.fromkeys(item_paths(item)):
            title = f"『{text(note_title(path))}』"
            paragraph = paragraph.replace(title, f"『{link(path)}』", 1)
    else:
        paragraph = _plain_story(item, link)
    return [f"{lead}{paragraph}", ""]


def net_links(runs: Sequence[dict]) -> tuple[list[dict], list[dict]]:
    """その日のリンクの増減を、組ごとに差し引きする。追加してから解除した組は出さない。"""
    net: dict[tuple[str, str], int] = {}
    last: dict[tuple[str, str], dict] = {}
    for run in runs:
        for e in run.get("events", []):
            if e["type"] in ("LINK_ADDED", "LINK_REMOVED"):
                key = (e["a"], e["b"])
                net[key] = net.get(key, 0) + (1 if e["type"] == "LINK_ADDED" else -1)
                last[key] = e
    added = [last[k] for k, n in net.items() if n > 0]
    removed = [last[k] for k, n in net.items() if n < 0]
    return added, removed


def unique(paths: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(paths))


def _run_line(run: dict) -> list[str]:
    """実行の記録の 1 行と、その実行のエラー。"""
    started = datetime.fromisoformat(run["started"])
    calls = run.get("calls", [])
    tokens_in = sum(c["usage"].get("input_tokens", 0) for c in calls)
    tokens_out = sum(c["usage"].get("output_tokens", 0) for c in calls)
    line = f"- {started:%H:%M} {run['command']}: AI {len(calls)} 回"
    if calls:
        line += f"（入力 {tokens_in:,} / 出力 {tokens_out:,} トークン）"
    line += f"、{_duration(run)}"
    errors = [f"  - エラー: {text(c['task'])}（{c['items']} 件）: {text(c['error'])}" for c in calls if c.get("error")]
    return [line, *errors]


def pending_line(run: dict) -> str | None:
    """その日の最後の実行で、次回に回したもの。"""
    left = f"メモ {run.get('pending', 0)} 件" + (f"とグループ {run['unnamed']} 個" if run.get("unnamed") else "")
    if run.get("halted"):
        return f"保留: AI の呼び出しに失敗したため、{left}を次回に回した。"
    if run.get("deferred"):
        return f"保留: 呼び出し回数の上限（{run.get('max_calls')} 回）に達したため、{left}を次回に回した。"
    if run.get("pending") or run.get("unnamed"):
        return f"保留: {left}が未処理（次回に処理する）。"
    return None


def _join(items: Sequence[str]) -> str:
    """「A、B、C」の形にする。多ければ MAX_ITEMS 件までにする。"""
    shown = "、".join(items[:MAX_ITEMS])
    return shown + (f" ほか {len(items) - MAX_ITEMS} 件" if len(items) > MAX_ITEMS else "")


def intro_sentence(added: int, changed: int, link_added: int, link_removed: int, found: int) -> str:
    read = "と".join(
        x for x in (f"新しいメモ {added} 件" if added else "", f"変わったメモ {changed} 件" if changed else "") if x
    )
    intro = f"夜のあいだに、{read}を読みました。" if read else "新しいメモも、変わったメモもありませんでした。"
    if link_added and link_removed:
        intro += f"メモどうしのつながりが {link_added} 本増え、{link_removed} 本なくなりました。"
    elif link_added:
        intro += f"メモどうしのつながりが {link_added} 本増えました。"
    elif link_removed:
        intro += f"メモどうしのつながりが {link_removed} 本なくなりました。"
    if found:
        intro += f"気づいたことが {found} 件あります。"
    return intro


_STRUCTURAL = ("CREATED", "SPLIT", "MERGED", "REMOVED")  # グループの形が変わる出来事。朝に知らせる


def render(day: date, runs: list[dict], stories: Mapping[str, str] | None = None) -> str:
    """その日の実行をまとめて 1 つのレポートにする。発見を先に、細かい記録を最後に書く。

    stories は、発見の id から、あとで書かせた文章への対応（記録にある発見には、まだ文章がないことがある）。
    """
    added = unique([p for r in runs for p in r.get("changes", {}).get("added", [])])
    changed = [p for p in unique([p for r in runs for p in r.get("changes", {}).get("changed", [])]) if p not in added]
    removed = unique([p for r in runs for p in r.get("changes", {}).get("removed", [])])
    renamed = {old: new for r in runs for old, new in r.get("changes", {}).get("renamed", {}).items()}
    found = [item for r in runs for item in r.get("discoveries", [])]
    if stories:
        found = [{**x, "story": stories[x["id"]]} if x["id"] in stories else x for x in found]
    unverified = sum(r.get("unverified", 0) for r in runs)
    group_events = [e for r in runs for e in r.get("events", []) if not e["type"].startswith("LINK_")]
    link_added, link_removed = net_links(runs)
    writes = {w["path"]: w["action"] for r in runs for w in r.get("link_writes", [])}
    skips = {x["path"]: x["reason"] for x in runs[-1].get("link_skips", [])}
    last = runs[-1]

    lines = [f"# Dream Report {day.isoformat()}", "", NOTICE, ""]
    lines += [intro_sentence(len(added), len(changed), len(link_added), len(link_removed), len(found)), ""]
    if pending := pending_line(last):
        lines += [pending, ""]

    if found or unverified:
        lines += ["## 発見", "", "文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です。", ""]
        if unverified:
            lines += [f"引用をメモの中に確かめられず、出さなかったものが {unverified} 件あります。", ""]
        for kind, (label, _about) in KINDS.items():
            mine = [x for x in found if x["kind"] == kind]
            if mine:
                lines += [f"### {label}", ""]
                for item in mine:
                    lines += discovery_lines(item)

    news = []
    if added:
        news.append(f"新しく書いたメモは、{_join([note_link(p) for p in added])} です。")
    if changed:
        news.append(f"書き直したメモは、{_join([note_link(p) for p in changed])} です。")
    if renamed:
        news.append(
            "".join(f"「{text(old)}」は {note_link(new)} に名前が変わりました。" for old, new in renamed.items())
        )
    if removed:
        news.append(f"{_join([text(p) for p in removed])} は、削除されたか対象から外れました。")
    news += [_sentence(_group_line(e)) for e in group_events if e["type"] in _STRUCTURAL]
    if news:
        lines += ["## 夜のあいだの変化", "", *(x for n in news for x in (n, ""))]

    lines += ["## 詳しい記録", ""]
    updates = [e for e in group_events if e["type"] not in _STRUCTURAL]
    if updates:
        lines += ["### グループの顔ぶれ", "", *_items([_group_line(e) for e in updates]), ""]
    pairs = [f"{note_link(e['a'])} — {note_link(e['b'])}: {text(e['reason'])}" for e in link_added]
    if pairs:
        lines += ["### 増えたつながり", "", *_items(pairs), ""]
    if link_removed:
        gone = [f"{note_link(e['a'])} — {note_link(e['b'])}" for e in link_removed]
        lines += ["### なくなったつながり", "", *_items(gone), ""]
    if writes:
        label = {"added": "追加", "updated": "更新", "removed": "取り除き"}
        written = [f"{note_link(path)}（{label[action]}）" for path, action in writes.items()]
        lines += ["### 関連メモの欄を書き換えたメモ", "", *_items(written), ""]
    if skips:
        skipped = [f"{note_link(path)}: {text(reason)}" for path, reason in skips.items()]
        lines += ["### 関連メモの欄を書き換えなかったメモ", "", *_items(skipped), ""]
    lines += ["### 実行の記録", ""]
    lines.append(f"メモ {last['notes']} 件（対象 {last['eligible']} 件）、グループ {last['groups']} 個。")
    lines.append("")
    for run in runs:
        lines += _run_line(run)
    return "\n".join(lines).rstrip() + "\n"


NOTICE = "NightlyBrain が自動で書いたノートです。手で書き換えても、次の実行で上書きされます。"


# ---- 整理ノート -------------------------------------------------------------


def render_group(group: Group, records: Mapping[str, NoteRecord]) -> str:
    members = rank_members(group.members, records)
    lines = [f"# {text(group.name)}", ""]
    if group.summary:
        lines += [text(group.summary), ""]
    state = "" if group.named == NAMES_PROMPT_VERSION else "（仮の名前。次の実行で AI が名前を付ける）"
    lines.append(f"- グループ {group.id}、メモ {len(members)} 件{state}")
    lines.append(f"- よく出る概念: {text(', '.join(top_concepts(members, records, 8)))}")
    lines += ["", "## メモ", "", "結びつきの強い順。", ""]
    for p in members:
        summary = records[p].card.summary if p in records else ""
        lines.append(f"- {note_link(p)}" + (f" — {text(summary)}" if summary else ""))
    lines += ["", NOTICE]
    return "\n".join(lines) + "\n"


def render_group_index(groups: Sequence[Group]) -> str:
    lines = ["# グループ一覧", "", "メモの多い順。", ""]
    for g in sorted(groups, key=lambda g: (-len(g.members), g.id)):
        link = f"[{text(g.id + ' ' + g.name)}]({escape_href(group_note_name(g))})"
        lines.append(f"- {link}（{len(g.members)} 件）" + (f" — {text(g.summary)}" if g.summary else ""))
    lines += ["", NOTICE]
    return "\n".join(lines) + "\n"


def write_group_notes(vault: Path, groups: Sequence[Group], records: Mapping[str, NoteRecord]) -> None:
    """整理ノートを書き直す。今のグループにない整理ノートは消す（ファイル名が整理ノートの形のものだけ）。"""
    d = vault / OUTPUT_DIR / GROUPS_DIR
    wanted = {group_note_name(g): render_group(g, records) for g in groups}
    wanted[GROUPS_INDEX] = render_group_index(groups)
    for name, content in wanted.items():
        path = d / name
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            atomic_write(path, content)
    for path in d.glob("*.md"):
        if path.name not in wanted and GROUP_NOTE.match(path.name):
            path.unlink()


# ---- 発見の一覧 -------------------------------------------------------------


def newest_first(items: Sequence[dict]) -> list[dict]:
    return sorted(items, key=lambda x: (x["date"], int(x["id"][1:])), reverse=True)


def render_discoveries(items: Sequence[dict], existing: set[str]) -> str:
    lines = [
        "# 発見一覧",
        "",
        "観点ごとに、新しい順。文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です"
        "（メモにあることを確かめています）。",
        "",
    ]
    for kind, (label, about) in KINDS.items():
        mine = newest_first([x for x in items if x["kind"] == kind])
        lines += [f"## {label}（{len(mine)} 件）", "", about, ""]
        if not mine:
            lines += ["まだありません。", ""]
        for item in mine:
            lines += discovery_lines(item, existing, lead=f"**{item['date']}** ")
    lines.append(NOTICE)
    return "\n".join(lines) + "\n"


def write_discovery_notes(vault: Path, items: Sequence[dict], existing: set[str]) -> None:
    """発見の一覧を書き直す。発見がまだなければ何もしない。"""
    if not items:
        return
    path = vault / OUTPUT_DIR / DISCOVERIES_DIR / DISCOVERIES_INDEX
    content = render_discoveries(items, existing)
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        atomic_write(path, content)
