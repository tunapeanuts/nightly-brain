"""コマンドラインの入口。処理の中身は持たず、表示と確認だけを行う。"""

from __future__ import annotations

import difflib
import json
import posixpath
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.table import Table

from . import discord
from .ai import NAMES_PROMPT_VERSION, links_version
from .config import OUTPUT_DIR, Config, current_host, find_vault, load_config, render_default_config
from .pipeline import CycleResult, IndexPlan, plan_index, run_cycle
from .report import KINDS, REPORT_PREFIX, REPORTS_DIR, newest_first, report_path, story_text
from .schedule import Due, ScheduleError, check_due, last_checked, log_tail, mark_checked, registered, task_name
from .schedule import disable as disable_schedule
from .schedule import enable as enable_schedule
from .store import (
    LockError,
    init_state,
    latest_history,
    load_discoveries,
    load_groups,
    load_histories,
    load_records,
    load_rejected,
    lock,
    pair,
    save_rejected,
)
from .vault import Note, scan
from .writer import plan_links, write_links

app = typer.Typer(help="Your knowledge works while you sleep.", no_args_is_help=True, add_completion=False)
console = Console()

VaultOption = Annotated[
    Path | None,
    typer.Option("--vault", "-v", help="Vault のパス（省略時は NIGHTLYBRAIN_VAULT、または現在のディレクトリから探す）"),
]


def _open(vault: Path | None) -> tuple[Path, Config]:
    path = find_vault(vault)
    if path is None or not (path / ".nightlybrain" / "config.yaml").is_file():
        console.print("[red]Vault が見つかりません。`nightlybrain init <vault>` で初期化してください。[/red]")
        raise typer.Exit(1)
    return path, load_config(path)


def _require_host(config: Config) -> None:
    host = current_host()
    if config.host and config.host != host:
        console.print(
            f"[red]この端末（{host}）は実行端末ではありません（設定: {config.host}）。[/red]\n"
            "整理の処理は、設定ファイルの host に書かれた端末でだけ実行します。"
        )
        raise typer.Exit(1)


@app.command()
def init(vault: Annotated[Path, typer.Argument(help="Vault のパス")]) -> None:
    """Vault に .nightlybrain/ を作る。メモには触れない。"""
    vault = vault.expanduser().resolve()
    if not vault.is_dir():
        console.print(f"[red]ディレクトリがありません: {vault}[/red]")
        raise typer.Exit(1)
    if init_state(vault, render_default_config(current_host())):
        console.print(f"初期化しました: {vault / '.nightlybrain'}")
        console.print("設定は .nightlybrain/config.yaml で変えられます。次は `nightlybrain index` を実行してください。")
    else:
        console.print("すでに初期化されています。")


def _show_plan(plan: IndexPlan, enabled: bool) -> None:
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("メモ", f"{len(plan.notes)} 件（対象 {len(plan.eligible)} 件）")
    skipped = ", ".join(f"{k} {v}" for k, v in plan.skipped.items() if v)
    if skipped:
        table.add_row("対象外", skipped)
    if plan.renamed:
        table.add_row("名前の変更", f"{len(plan.renamed)} 件")
    if plan.removed:
        table.add_row("削除", f"{len(plan.removed)} 件")
    table.add_row(
        "カードを作る",
        f"{len(plan.to_card)} 件（{plan.chars_to_send} 字を送る / AI {plan.card_calls} 回）",
    )
    table.add_row("関連付け", f"{len(plan.to_link)} 件（AI 約 {plan.link_calls} 回）")
    table.add_row("命名", f"{len(plan.to_name)} 個（AI 約 {plan.name_calls} 回）と、今回新しくできるグループ")
    table.add_row("リンクの書き込み", "有効" if enabled else "無効（config.yaml の links.enabled）")
    table.add_row("発見", "候補があれば AI で確かめ、文章にする（最大 5 回。予算が残っているときだけ）")
    console.print(table)


def _show_sends(plan: IndexPlan) -> None:
    for note in plan.to_card[:30]:
        console.print(f"  送る: {escape(note.path)}")
    if len(plan.to_card) > 30:
        console.print(f"  ほか {len(plan.to_card) - 30} 件")


def _run(path: Path, config: Config, **kwargs) -> CycleResult:
    try:
        return run_cycle(path, config, log=lambda m: console.print(f"  {m}"), **kwargs)
    except LockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


def _show_result(result: CycleResult) -> None:
    errors = [c for c in result.calls if c.error]
    console.print(
        f"完了: カード {result.cards_made} 件 / 関連付け {result.links_made} 件 / "
        f"グループ {result.groups} 個 / AI {len(result.calls)} 回"
    )
    if result.named:
        console.print(f"グループ {result.named} 個に名前を付けました。")
    if result.discoveries:
        console.print(f"発見が {len(result.discoveries)} 件ありました（`nightlybrain discoveries` で見られます）。")
    left = f"メモ {result.pending} 件" + (f"とグループ {result.unnamed} 個" if result.unnamed else "")
    if result.halted:
        console.print(f"[yellow]AI の呼び出しに失敗したため、{left}を次回に回しました。[/yellow]")
        for c in errors:
            console.print(f"  [yellow]{escape(c.error or '')}[/yellow]")
    elif result.deferred:
        console.print(f"[yellow]呼び出し回数の上限に達したため、{left}を次回に回しました。[/yellow]")
    elif result.pending or result.unnamed:
        console.print(f"[yellow]未処理: {left}。もう一度実行すると続きを処理します。[/yellow]")
    if result.report:
        console.print(f"レポート: {escape(str(result.report))}")
    if result.commit:
        console.print(f"Vault の git にコミットしました: {result.commit}")
    if result.commit_error:
        console.print(f"[yellow]Vault の git へのコミットに失敗しました（次回まとめてコミットします）: "
                      f"{escape(result.commit_error)}[/yellow]")  # fmt: skip


@app.command()
def index(
    vault: VaultOption = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="何を送るかを表示するだけで、AI を呼ばない")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="確認を省く")] = False,
) -> None:
    """初回の構築など、手動での実行。呼び出し回数が上限を超えるときは確認する。"""
    path, config = _open(vault)
    _require_host(config)
    plan = plan_index(path, config)
    _show_plan(plan, config.links.enabled)
    if dry_run:
        _show_sends(plan)
        return
    if plan.total_calls > config.budget.max_calls_per_night and not yes:
        if not sys.stdin.isatty():
            console.print(
                "[red]AI の呼び出しが多いため中止しました。確認なしで実行するには --yes を付けてください。[/red]"
            )
            raise typer.Exit(1)
        if not typer.confirm(f"AI を約 {plan.total_calls} 回呼びます。続けますか"):
            raise typer.Exit(1)
    _show_result(_run(path, config, command="index"))


def _tonight(path: Path, config: Config, now: datetime) -> Due:
    """その晩の実行の記録を読んで、実行するかどうかを決める。"""
    since = datetime.combine(now.date(), config.schedule.at) - timedelta(days=1)
    histories = [h for d in sorted({since.date(), now.date()}) for h in load_histories(path, f"{d:%Y%m%d}")]
    return check_due(histories, now, config.schedule.at, config.budget.max_calls_per_night)


@app.command()
def sleep(
    vault: VaultOption = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="何を送るかを表示するだけで、AI を呼ばない")] = False,
    if_due: Annotated[
        bool, typer.Option("--if-due", help="この晩の分が済んでいれば何もしない（定期実行が使う）")
    ] = False,
) -> None:
    """毎晩の整理。変わったメモを読み、グループを更新し、レポートを書き、Vault の git にコミットする。"""
    path, config = _open(vault)
    _require_host(config)
    limit = config.budget.max_calls_per_night
    if if_due:
        now = datetime.now()
        mark_checked(path, now)
        due = _tonight(path, config, now)
        if not due.due:
            return  # 1 時間ごとに起動されるので、何もしないときは何も書かない
        limit = due.max_calls
        console.print(escape(f"[{now:%Y-%m-%d %H:%M:%S}] 定期実行（{due.since:%m/%d %H:%M} からの晩の分）"))
    plan = plan_index(path, config)
    _show_plan(plan, config.links.enabled)
    if plan.total_calls > limit:
        console.print(f"[yellow]呼び出しは上限の {limit} 回までにして、残りは次回に回します。[/yellow]")
    if dry_run:
        _show_sends(plan)
        return
    result = _run(path, config, command="sleep", max_calls=limit)
    _show_result(result)
    if config.discord.enabled:
        _deliver(
            path, config, load_histories(path, result.run_id), datetime.strptime(result.run_id[:8], "%Y%m%d").date()
        )


@app.command()
def links(
    vault: VaultOption = None,
    show: Annotated[int, typer.Option("--show", help="差分を表示するメモの数")] = 3,
    remove: Annotated[bool, typer.Option("--remove", help="すべてのメモから管理領域を取り除く")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="確認を省く（--remove のとき）")] = False,
) -> None:
    """メモに書き込むリンクを、書き込まずに確かめる。--remove で、書き込んだリンクをすべて取り除く。"""
    path, config = _open(vault)
    plan = plan_index(path, config)
    writes, skips = plan_links(
        path,
        plan.notes,
        plan.records,
        plan.rejected,
        fmt=config.links.format,
        max_per_note=config.links.max_per_note,
        max_per_log=config.links.max_per_log,
        heading=config.links.heading,
        remove_all=remove,
    )
    acts = [w.action for w in writes]
    console.print(
        f"追加 {acts.count('added')} 件、更新 {acts.count('updated')} 件、取り除き {acts.count('removed')} 件、"
        f"スキップ {len(skips)} 件"
    )
    for x in skips:
        console.print(f"  [yellow]スキップ: {escape(x.path)}（{escape(x.reason)}）[/yellow]")
    if not remove:
        for w in writes[: max(show, 0)]:
            before = w.raw.decode("utf-8", errors="replace").splitlines()
            after = w.new.decode("utf-8", errors="replace").splitlines()
            diff = difflib.unified_diff(before, after, f"a/{w.path}", f"b/{w.path}", n=2, lineterm="")
            console.print(escape("\n".join(diff)), highlight=False)
        if len(writes) > show:
            console.print(f"[dim]ほか {len(writes) - show} 件（--show で数を変えられます）[/dim]")
        state = "有効" if config.links.enabled else "無効"
        console.print(
            f"書き込みは今{state}です。有効なら、次の sleep でこの内容を書き込みます（config.yaml の links.enabled）。"
        )
        return
    if not writes:
        return
    _require_host(config)
    if not yes and not typer.confirm(f"{len(writes)} 件のメモから管理領域を取り除きます。続けますか"):
        raise typer.Exit(1)
    try:
        with lock(path):
            done, late = write_links(path, writes)
    except LockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"{len(done)} 件のメモから取り除きました。" + (f"スキップ {len(late)} 件。" if late else ""))
    if config.links.enabled:
        console.print("[yellow]links.enabled が true のままなので、次の sleep でまた書き込みます。[/yellow]")


def _find_note(notes: list[Note], name: str) -> str:
    paths = {n.path for n in notes if not n.local_only}
    for candidate in (name, name + ".md"):
        if candidate in paths:
            return candidate
    found = [p for p in paths if posixpath.splitext(posixpath.basename(p))[0] == name]
    if len(found) == 1:
        return found[0]
    reason = "見つかりません" if not found else f"{len(found)} 件あります。パスで指定してください"
    console.print(f"[red]メモ「{escape(name)}」が{reason}。[/red]")
    raise typer.Exit(1)


@app.command()
def reject(
    note: Annotated[str, typer.Argument(help="メモ（パス、または一意に決まるファイル名）")],
    target: Annotated[str, typer.Argument(help="リンク先のメモ")],
    vault: VaultOption = None,
    undo: Annotated[bool, typer.Option("--undo", help="拒否を取り消す")] = False,
) -> None:
    """2 つのメモの間の自動リンクを拒否する。次の実行から使わず、メモの管理領域からも消える。"""
    path, config = _open(vault)
    _require_host(config)
    notes = scan(path, config)
    a, b = _find_note(notes, note), _find_note(notes, target)
    try:
        with lock(path):
            pairs = load_rejected(path)
            (pairs.discard if undo else pairs.add)(pair(a, b))
            save_rejected(path, pairs)
    except LockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    verb = "拒否を取り消しました" if undo else "拒否しました。次の実行から、このリンクを使いません"
    console.print(f"{escape(a)} と {escape(b)} のリンクを{verb}。")


@app.command()
def report(
    day: Annotated[str | None, typer.Argument(help="日付（YYYY-MM-DD）。省略時は最新")] = None,
    vault: VaultOption = None,
) -> None:
    """Dream Report を表示する。"""
    path, _config = _open(vault)
    reports = path / OUTPUT_DIR / REPORTS_DIR
    if day:
        try:
            target = report_path(path, date.fromisoformat(day))
        except ValueError as exc:
            console.print("[red]日付は YYYY-MM-DD の形で指定してください。[/red]")
            raise typer.Exit(1) from exc
    else:
        found = sorted(reports.glob(f"{REPORT_PREFIX}*.md")) if reports.exists() else []
        target = found[-1] if found else reports / "none.md"
    if not target.is_file():
        console.print("レポートがありません。`nightlybrain sleep` を実行すると作られます。")
        raise typer.Exit(1)
    console.print(f"[dim]{escape(str(target))}[/dim]")
    console.print(Markdown(target.read_text(encoding="utf-8")))


@app.command()
def history(
    vault: VaultOption = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="表示する件数")] = 10,
) -> None:
    """実行の記録を新しい順に表示する。新/変/外 は新しいメモ、変わったメモ、削除・対象外になったメモの数。"""
    path, _config = _open(vault)
    runs = load_histories(path)[-limit:][::-1]
    if not runs:
        console.print("記録がありません。")
        return
    table = Table("開始", "種類", "新/変/外", "リンク+/-", "グループの変化", "AI", "保留")
    for r in runs:
        changes = r.get("changes")
        events = r.get("events")
        kinds = [e["type"] for e in events or []]
        group_kinds = [k for k in kinds if not k.startswith("LINK_")]
        table.add_row(
            r["started"][5:16].replace("T", " "),
            r["command"],
            f"{len(changes['added'])}/{len(changes['changed'])}/{len(changes['removed'])}" if changes else "-",
            f"{kinds.count('LINK_ADDED')}/{kinds.count('LINK_REMOVED')}" if events is not None else "-",
            " ".join(f"{k} {group_kinds.count(k)}" for k in dict.fromkeys(group_kinds)) or "-",
            str(len(r["calls"])),
            str(r["pending"]) if r.get("pending") else "",
        )
    console.print(table)


@app.command()
def discoveries(
    vault: VaultOption = None,
    n: Annotated[int, typer.Option("-n", min=1, help="観点ごとに表示する件数")] = 5,
) -> None:
    """これまでの発見を、観点（再発見、橋渡し、欠けたつながり、類推）ごとに、新しい順に表示する。"""
    path, _config = _open(vault)
    items = load_discoveries(path)["items"]
    if not items:
        console.print("発見はまだありません。")
        return
    for kind, (label, about) in KINDS.items():
        mine = newest_first([x for x in items if x["kind"] == kind])
        console.print(f"\n[bold]■ {label}（{len(mine)} 件）[/bold] [dim]{about}[/dim]")
        if not mine:
            console.print("  まだありません。")
        for item in mine[:n]:
            console.print(f"\n[bold]{escape(item['date'])}[/bold]")
            # 日本語の文は空白で区切れないので、折り返しは端末に任せる（英単語の前でだけ改行されないように）
            console.print(escape(story_text(item)), soft_wrap=True)
        if len(mine) > n:
            console.print(f"\n[dim]ほか {len(mine) - n} 件[/dim]")
    console.print(
        "\n[dim]文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です。"
        "-n で観点ごとの件数を変えられます。すべては _NightlyBrain/discoveries/発見一覧.md に。[/dim]"
    )


@app.command()
def groups(
    vault: VaultOption = None,
    members: Annotated[int, typer.Option(help="各グループで表示するメモの数")] = 8,
) -> None:
    """グループの一覧を表示する。"""
    path, _config = _open(vault)
    data = load_groups(path)
    if not data or not data["groups"]:
        console.print("グループがありません。`nightlybrain index` を実行してください。")
        return
    for g in sorted(data["groups"], key=lambda g: (-len(g["members"]), g["id"])):
        provisional = "" if g.get("named") == NAMES_PROMPT_VERSION else "  [dim]（仮の名前）[/dim]"
        center = posixpath.splitext(posixpath.basename(g["center"]))[0]
        title = f"[bold]{g['id']}  {escape(g['name'])}[/bold]（{len(g['members'])} 件）"
        console.print(f"{title}{provisional}  中心: {escape(center)}")
        if g.get("summary"):
            console.print(f"    {escape(g['summary'])}")
        shown = ([g["center"]] + [m for m in g["members"] if m != g["center"]])[: max(members, 0)]
        for m in shown:
            folder = posixpath.dirname(m) or "（Vault 直下）"
            stem = posixpath.splitext(posixpath.basename(m))[0]
            console.print(f"    {escape(stem)}  [dim]{escape(folder)}[/dim]")
        if len(g["members"]) > members:
            console.print(f"    [dim]ほか {len(g['members']) - members} 件[/dim]")


@app.command()
def graph(
    vault: VaultOption = None,
    format: Annotated[str, typer.Option("--format", help="出力形式（json のみ）")] = "json",
    output: Annotated[Path | None, typer.Option("--output", "-o", help="出力先（省略時は標準出力）")] = None,
) -> None:
    """メモ、リンク、グループを JSON で書き出す。"""
    if format != "json":
        console.print("[red]対応している形式は json だけです。[/red]")
        raise typer.Exit(1)
    path, config = _open(vault)
    notes = scan(path, config)
    records = load_records(path)
    data = load_groups(path) or {"groups": []}
    group_of = {m: g["id"] for g in data["groups"] for m in g["members"]}
    out = {
        "version": 1,
        "notes": [
            {
                "path": n.path,
                "title": n.title,
                "local_only": n.local_only,
                "kind": records[n.path].card.kind if n.path in records else None,
                "summary": records[n.path].card.summary if n.path in records else None,
                "concepts": records[n.path].card.concepts if n.path in records else [],
                "group": group_of.get(n.path),
            }
            for n in notes
        ],
        "links": [{"source": n.path, "target": t, "type": "manual"} for n in notes for t in n.links]
        + [
            {"source": r.path, "target": rel.path, "type": "auto", "reason": rel.reason}
            for r in records.values()
            for rel in r.related
        ],
        "groups": data["groups"],
    }
    text = json.dumps(out, ensure_ascii=False, indent=1)
    if output:
        output.write_text(text + "\n", encoding="utf-8")
        console.print(f"書き出しました: {output}")
    else:
        sys.stdout.write(text + "\n")


@app.command()
def status(vault: VaultOption = None) -> None:
    """メモの件数、未処理の件数、前回の実行を表示する。"""
    path, config = _open(vault)
    plan = plan_index(path, config)
    records = plan.records
    linked = sum(1 for r in records.values() if r.links_prompt == links_version(r.card.kind))
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("Vault", str(path))
    host_ok = not config.host or config.host == current_host()
    table.add_row("実行端末", f"{config.host}" + ("" if host_ok else f"（この端末 {current_host()} ではない）"))
    table.add_row("メモ", f"{len(plan.notes)} 件（対象 {len(plan.eligible)} 件）")
    table.add_row("カード", f"{len(records)} 件（未作成・要更新 {len(plan.to_card)} 件）")
    table.add_row("関連付け", f"{linked} 件（未処理 {len(plan.to_link)} 件）")
    data = load_groups(path)
    if data:
        unnamed = sum(1 for g in data["groups"] if g.get("named") != NAMES_PROMPT_VERSION)
        table.add_row(
            "グループ",
            f"{len(data['groups'])} 個（{data['generated']}）"
            + (f"、名前を待っている {unnamed} 個" if unnamed else ""),
        )
    last = latest_history(path)
    if last:
        tokens_in = sum(c["usage"].get("input_tokens", 0) for c in last["calls"])
        tokens_out = sum(c["usage"].get("output_tokens", 0) for c in last["calls"])
        errors = sum(1 for c in last["calls"] if c["error"])
        table.add_row(
            "前回の実行",
            f"{last['started']}（{last['command']}）AI {len(last['calls'])} 回、"
            f"入力 {tokens_in} / 出力 {tokens_out} トークン" + (f"、失敗 {errors} 回" if errors else ""),
        )
    table.add_row("Discord", _discord_state(config))
    console.print(table)


def _discord_state(config: Config) -> str:
    try:
        ready = discord.load_webhook() is not None
    except discord.DiscordError as exc:
        return escape(str(exc))
    if not config.discord.enabled:
        return "送らない（config.yaml の discord.enabled）" + ("。送り先は設定済み" if ready else "")
    return "毎晩送る（送り先は設定済み）" if ready else "毎晩送る設定だが、送り先がない（`nightlybrain discord set`）"


schedule_app = typer.Typer(help="定期実行（Windows の Task Scheduler。今は WSL のみ）。", no_args_is_help=True)
app.add_typer(schedule_app, name="schedule")


@schedule_app.command("enable")
def schedule_enable(vault: VaultOption = None) -> None:
    """1 時間ごとに `sleep --if-due` を起動するタスクを登録する。登録し直すときも使う。"""
    path, config = _open(vault)
    _require_host(config)
    try:
        name = enable_schedule(path, config.schedule.at)
    except (ScheduleError, OSError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"Task Scheduler に登録しました: {escape(name)}")
    console.print(
        f"毎日 {config.schedule.time} のあと、最初の起動で sleep を実行します。起動は 1 時間ごとで、"
        "PC が止まっていたときは、動き出したときに起動します。"
    )
    console.print(f"ログ: {escape(str(path / '.nightlybrain' / 'local' / 'schedule.log'))}")
    console.print(
        "実行時刻、Python の環境、AI の CLI の場所を変えたら、"
        "もう一度 `nightlybrain schedule enable` を実行してください。"
    )


@schedule_app.command("disable")
def schedule_disable(vault: VaultOption = None) -> None:
    """タスクの登録を消す。"""
    path, _config = _open(vault)
    try:
        existed = disable_schedule(path)
    except (ScheduleError, OSError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"登録を消しました: {escape(task_name(path))}" if existed else "登録されていません。")


@schedule_app.command("status")
def schedule_status(
    vault: VaultOption = None,
    lines: Annotated[int, typer.Option("--lines", "-n", min=0, help="表示するログの行数")] = 5,
) -> None:
    """登録の有無、最後の起動、この晩の分が済んだか、ログの最後を表示する。"""
    path, config = _open(vault)
    try:
        state = f"あり（{task_name(path)}）" if registered(path) else "なし"
    except ScheduleError as exc:
        state = str(exc)
    now = datetime.now()
    due = _tonight(path, config, now)
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("登録", escape(state))
    table.add_row("実行時刻", f"毎日 {config.schedule.time} のあと（1 時間ごとに起動して確かめる）")
    table.add_row("最後の起動", last_checked(path) or "まだない")
    table.add_row(
        f"この晩の分（{due.since:%m/%d %H:%M} から）",
        f"まだ（次の起動で実行する。AI は {due.max_calls} 回まで）" if due.due else due.reason,
    )
    console.print(table)
    tail = log_tail(path, lines) if lines else []
    if tail:
        console.print(f"ログの最後の {len(tail)} 行:")
        for line in tail:
            console.print(f"  {escape(line)}")


discord_app = typer.Typer(help="Dream Report の要点を Discord のチャンネルに送る（Webhook）。", no_args_is_help=True)
app.add_typer(discord_app, name="discord")


def _deliver(path: Path, config: Config, runs: list[dict], day: date) -> bool:
    """runs の書き出しと発見を Discord に送る。失敗しても、整理の結果には影響させない。"""
    if not runs:
        console.print("この日の実行の記録がありません。")
        return False
    stories = {x["id"]: x["story"] for x in load_discoveries(path)["items"] if x.get("story")}
    allowed = {n.path for n in scan(path, config) if n.eligible}
    messages = discord.pack(discord.digest(day, runs, stories, allowed), day)
    try:
        sent = discord.send(messages)
    except discord.DiscordError as exc:
        console.print(f"[yellow]Discord に送れませんでした: {escape(str(exc))}[/yellow]")
        return False
    console.print(f"Discord に送りました（{sent} 件のメッセージ）。")
    return True


@discord_app.command("set")
def discord_set() -> None:
    """送り先の Webhook の URL を、この端末にだけ保存する（Vault にも git にも入れない）。"""
    url = typer.prompt("Webhook の URL（入力は表示しない）", hide_input=True)
    try:
        saved = discord.save_webhook(url)
    except discord.DiscordError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"保存しました: {escape(str(saved))}（持ち主だけが読める）")
    console.print("`nightlybrain discord test` で届くか確かめ、config.yaml の discord.enabled を true にしてください。")


@discord_app.command("test")
def discord_test() -> None:
    """テストのメッセージを送る。"""
    try:
        discord.send(["NightlyBrain からのテストです。このチャンネルに、毎朝の Dream Report が届きます。"])
    except discord.DiscordError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print("送りました。チャンネルに届いたか確かめてください。")


@discord_app.command("send")
def discord_send(
    day: Annotated[str | None, typer.Argument(help="日付（YYYY-MM-DD）。省略時は今日")] = None,
    vault: VaultOption = None,
) -> None:
    """その日の Dream Report の要点を、今すぐ送る（送り直しにも使う）。"""
    path, config = _open(vault)
    try:
        target = date.fromisoformat(day) if day else date.today()
    except ValueError as exc:
        console.print("[red]日付は YYYY-MM-DD の形で指定してください。[/red]")
        raise typer.Exit(1) from exc
    if not _deliver(path, config, load_histories(path, f"{target:%Y%m%d}"), target):
        raise typer.Exit(1)


@discord_app.command("remove")
def discord_remove() -> None:
    """保存した Webhook の URL を消す。"""
    console.print("消しました。" if discord.remove_webhook() else "保存した URL はありません。")


if __name__ == "__main__":
    app()
