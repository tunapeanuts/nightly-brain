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
from .config import OUTPUT_DIR, Config, current_host, find_vault, language_of, load_config, render_default_config
from .lang import LANGUAGES, count, set_language, tr, versioned
from .pipeline import CycleResult, IndexPlan, plan_index, run_cycle
from .report import KINDS, REPORT_PREFIX, REPORTS_DIR, kind_about, kind_label, newest_first, report_path, story_text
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

# ヘルプの文を作る前に、見つかった Vault の設定から言語を決める（--vault で別の Vault を指したときは、_open で決め直す）
set_language(language_of(find_vault()))

app = typer.Typer(help="Your knowledge works while you sleep.", no_args_is_help=True, add_completion=False)
console = Console()

VaultOption = Annotated[
    Path | None,
    typer.Option(
        "--vault",
        "-v",
        help=tr(
            "Vault のパス（省略時は NIGHTLYBRAIN_VAULT、または現在のディレクトリから探す）",
            "Path to the vault (default: NIGHTLYBRAIN_VAULT, or search up from the current directory)",
        ),
    ),
]


def _open(vault: Path | None) -> tuple[Path, Config]:
    path = find_vault(vault)
    if path is None or not (path / ".nightlybrain" / "config.yaml").is_file():
        console.print(
            tr(
                "[red]Vault が見つかりません。`nightlybrain init <vault>` で初期化してください。[/red]",
                "[red]Vault not found. Set one up with `nightlybrain init <vault>`.[/red]",
            )
        )
        raise typer.Exit(1)
    config = load_config(path)
    set_language(config.language)
    return path, config


def _require_host(config: Config) -> None:
    host = current_host()
    if config.host and config.host != host:
        console.print(
            tr(
                f"[red]この端末（{host}）は実行端末ではありません（設定: {config.host}）。[/red]\n"
                "整理の処理は、設定ファイルの host に書かれた端末でだけ実行します。",
                f"[red]This machine ({host}) is not the host machine (config: {config.host}).[/red]\n"
                "Notes are organized only on the machine named in `host` in config.yaml.",
            )
        )
        raise typer.Exit(1)


@app.command(
    help=tr(
        "Vault に .nightlybrain/ を作る。メモには触れない。",
        "Create .nightlybrain/ in the vault. Your notes are not touched.",
    )
)
def init(
    vault: Annotated[Path, typer.Argument(help=tr("Vault のパス", "Path to the vault"))],
    language: Annotated[
        str,
        typer.Option(
            "--language",
            "-l",
            help=tr(
                "NightlyBrain が書く言語（ja か en）。config.yaml で変えられる",
                "Language NightlyBrain writes in (ja or en). Can be changed later in config.yaml",
            ),
        ),
    ] = "ja",
) -> None:
    if language not in LANGUAGES:
        console.print(tr("[red]--language は ja か en です。[/red]", "[red]--language must be ja or en.[/red]"))
        raise typer.Exit(1)
    set_language(language)
    vault = vault.expanduser().resolve()
    if not vault.is_dir():
        console.print(tr(f"[red]ディレクトリがありません: {vault}[/red]", f"[red]No such directory: {vault}[/red]"))
        raise typer.Exit(1)
    if init_state(vault, render_default_config(current_host(), language)):
        console.print(tr(f"初期化しました: {vault / '.nightlybrain'}", f"Initialized: {vault / '.nightlybrain'}"))
        console.print(
            tr(
                "設定は .nightlybrain/config.yaml で変えられます。次は `nightlybrain index` を実行してください。",
                "Settings are in .nightlybrain/config.yaml. Next, run `nightlybrain index`.",
            )
        )
    else:
        console.print(tr("すでに初期化されています。", "Already initialized."))


def _show_plan(plan: IndexPlan, enabled: bool) -> None:
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row(
        tr("メモ", "Notes"),
        tr(
            f"{len(plan.notes)} 件（対象 {len(plan.eligible)} 件）",
            f"{len(plan.notes)} ({len(plan.eligible)} included)",
        ),
    )
    skipped = ", ".join(f"{k} {v}" for k, v in plan.skipped.items() if v)
    if skipped:
        table.add_row(tr("対象外", "Excluded"), skipped)
    if plan.renamed:
        table.add_row(tr("名前の変更", "Renamed"), tr(f"{len(plan.renamed)} 件", count(len(plan.renamed), "note")))
    if plan.removed:
        table.add_row(tr("削除", "Removed"), tr(f"{len(plan.removed)} 件", count(len(plan.removed), "note")))
    table.add_row(
        tr("カードを作る", "Cards to make"),
        tr(
            f"{len(plan.to_card)} 件（{plan.chars_to_send} 字を送る / AI {plan.card_calls} 回）",
            f"{count(len(plan.to_card), 'note')} ({count(plan.chars_to_send, 'character')} to send, "
            f"{count(plan.card_calls, 'AI call')})",
        ),
    )
    table.add_row(
        tr("関連付け", "Linking"),
        tr(
            f"{len(plan.to_link)} 件（AI 約 {plan.link_calls} 回）",
            f"{count(len(plan.to_link), 'note')} (about {count(plan.link_calls, 'AI call')})",
        ),
    )
    table.add_row(
        tr("命名", "Naming"),
        tr(
            f"{len(plan.to_name)} 個（AI 約 {plan.name_calls} 回）と、今回新しくできるグループ",
            f"{count(len(plan.to_name), 'group')} (about {count(plan.name_calls, 'AI call')}), "
            "plus any groups formed in this run",
        ),
    )
    table.add_row(
        tr("リンクの書き込み", "Writing links"),
        tr("有効", "On")
        if enabled
        else tr("無効（config.yaml の links.enabled）", "Off (links.enabled in config.yaml)"),
    )
    table.add_row(
        tr("発見", "Discoveries"),
        tr(
            "候補があれば AI で確かめ、文章にする（最大 5 回。予算が残っているときだけ）",
            "Candidates, if any, are checked and written up by the AI "
            "(up to 5 calls, only while the nightly limit on AI calls allows)",
        ),
    )
    console.print(table)


def _show_sends(plan: IndexPlan) -> None:
    for note in plan.to_card[:30]:
        console.print(tr(f"  送る: {escape(note.path)}", f"  To send: {escape(note.path)}"))
    if len(plan.to_card) > 30:
        console.print(tr(f"  ほか {len(plan.to_card) - 30} 件", f"  and {len(plan.to_card) - 30} more"))


def _run(path: Path, config: Config, **kwargs) -> CycleResult:
    try:
        return run_cycle(path, config, log=lambda m: console.print(f"  {m}"), **kwargs)
    except LockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


def _show_result(result: CycleResult) -> None:
    errors = [c for c in result.calls if c.error]
    console.print(
        tr(
            f"完了: カード {result.cards_made} 件 / 関連付け {result.links_made} 件 / "
            f"グループ {result.groups} 個 / AI {len(result.calls)} 回",
            f"Done: {count(result.cards_made, 'card')}, {count(result.links_made, 'note')} linked, "
            f"{count(result.groups, 'group')}, {count(len(result.calls), 'AI call')}",
        )
    )
    if result.named:
        console.print(tr(f"グループ {result.named} 個に名前を付けました。", f"Named {count(result.named, 'group')}."))
    if result.discoveries:
        console.print(
            tr(
                f"発見が {len(result.discoveries)} 件ありました（`nightlybrain discoveries` で見られます）。",
                f"Found {count(len(result.discoveries), 'discovery', 'discoveries')} "
                "(see them with `nightlybrain discoveries`).",
            )
        )
    left = tr(
        f"メモ {result.pending} 件" + (f"とグループ {result.unnamed} 個" if result.unnamed else ""),
        count(result.pending, "note") + (f" and {count(result.unnamed, 'group')}" if result.unnamed else ""),
    )
    if result.halted:
        console.print(
            tr(
                f"[yellow]AI の呼び出しに失敗したため、{left}を次回に回しました。[/yellow]",
                f"[yellow]Postponed {left} to the next night because an AI call failed.[/yellow]",
            )
        )
        for c in errors:
            console.print(f"  [yellow]{escape(c.error or '')}[/yellow]")
    elif result.deferred:
        console.print(
            tr(
                f"[yellow]呼び出し回数の上限に達したため、{left}を次回に回しました。[/yellow]",
                f"[yellow]Postponed {left} to the next night because the nightly limit on AI calls was reached."
                "[/yellow]",
            )
        )
    elif result.pending or result.unnamed:
        console.print(
            tr(
                f"[yellow]未処理: {left}。もう一度実行すると続きを処理します。[/yellow]",
                f"[yellow]Not processed yet: {left}. Run again to continue.[/yellow]",
            )
        )
    if result.report:
        console.print(tr(f"レポート: {escape(str(result.report))}", f"Report: {escape(str(result.report))}"))
    if result.commit:
        console.print(
            tr(
                f"Vault の git にコミットしました: {result.commit}",
                f"Committed to the vault's git repository: {result.commit}",
            )
        )
    if result.commit_error:
        error = escape(result.commit_error)
        console.print(
            tr(
                f"[yellow]Vault の git へのコミットに失敗しました（次回まとめてコミットします）: {error}[/yellow]",
                "[yellow]Could not commit to the vault's git repository "
                f"(everything will be committed next time): {error}[/yellow]",
            )
        )


@app.command(
    help=tr(
        "初回の構築など、手動での実行。呼び出し回数が上限を超えるときは確認する。",
        "Manual run, such as the first build. Asks for confirmation when the nightly limit on AI calls "
        "would be exceeded.",
    )
)
def index(
    vault: VaultOption = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help=tr(
                "何を送るかを表示するだけで、AI を呼ばない", "Only show what would be sent, without calling the AI"
            ),
        ),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help=tr("確認を省く", "Skip confirmation"))] = False,
) -> None:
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
                tr(
                    "[red]AI の呼び出しが多いため中止しました。確認なしで実行するには --yes を付けてください。[/red]",
                    "[red]Stopped because this needs many AI calls. Add --yes to run without confirmation.[/red]",
                )
            )
            raise typer.Exit(1)
        if not typer.confirm(
            tr(
                f"AI を約 {plan.total_calls} 回呼びます。続けますか",
                f"This makes about {count(plan.total_calls, 'AI call')}. Continue?",
            )
        ):
            raise typer.Exit(1)
    _show_result(_run(path, config, command="index"))


def _tonight(path: Path, config: Config, now: datetime) -> Due:
    """その晩の実行の記録を読んで、実行するかどうかを決める。"""
    since = datetime.combine(now.date(), config.schedule.at) - timedelta(days=1)
    histories = [h for d in sorted({since.date(), now.date()}) for h in load_histories(path, f"{d:%Y%m%d}")]
    return check_due(histories, now, config.schedule.at, config.budget.max_calls_per_night)


@app.command(
    help=tr(
        "毎晩の整理。変わったメモを読み、グループを更新し、レポートを書き、Vault の git にコミットする。",
        "The nightly run. Reads changed notes, updates groups, writes the report, and commits to the vault's git "
        "repository.",
    )
)
def sleep(
    vault: VaultOption = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help=tr(
                "何を送るかを表示するだけで、AI を呼ばない", "Only show what would be sent, without calling the AI"
            ),
        ),
    ] = False,
    if_due: Annotated[
        bool,
        typer.Option(
            "--if-due",
            help=tr(
                "この晩の分が済んでいれば何もしない（定期実行が使う）",
                "Do nothing if tonight's run is already done (used by the scheduled run)",
            ),
        ),
    ] = False,
) -> None:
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
        console.print(
            escape(
                tr(
                    f"[{now:%Y-%m-%d %H:%M:%S}] 定期実行（{due.since:%m/%d %H:%M} からの晩の分）",
                    f"[{now:%Y-%m-%d %H:%M:%S}] Scheduled run (for the night from {due.since:%m/%d %H:%M})",
                )
            )
        )
    plan = plan_index(path, config)
    _show_plan(plan, config.links.enabled)
    if plan.total_calls > limit:
        console.print(
            tr(
                f"[yellow]呼び出しは上限の {limit} 回までにして、残りは次回に回します。[/yellow]",
                f"[yellow]Making at most {count(limit, 'AI call')} (the nightly limit); "
                "the rest is postponed to the next night.[/yellow]",
            )
        )
    if dry_run:
        _show_sends(plan)
        return
    result = _run(path, config, command="sleep", max_calls=limit)
    _show_result(result)
    if config.discord.enabled:
        _deliver(
            path, config, load_histories(path, result.run_id), datetime.strptime(result.run_id[:8], "%Y%m%d").date()
        )


@app.command(
    help=tr(
        "メモに書き込むリンクを、書き込まずに確かめる。--remove で、書き込んだリンクをすべて取り除く。",
        "Show the links that would be written to your notes, without writing them. --remove removes all written links.",
    )
)
def links(
    vault: VaultOption = None,
    show: Annotated[
        int, typer.Option("--show", help=tr("差分を表示するメモの数", "Number of notes to show the diff for"))
    ] = 3,
    remove: Annotated[
        bool,
        typer.Option(
            "--remove", help=tr("すべてのメモから管理領域を取り除く", "Remove the managed section from every note")
        ),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help=tr("確認を省く（--remove のとき）", "Skip confirmation (with --remove)"))
    ] = False,
) -> None:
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
        tr(
            f"追加 {acts.count('added')} 件、更新 {acts.count('updated')} 件、取り除き {acts.count('removed')} 件、"
            f"スキップ {len(skips)} 件",
            f"{acts.count('added')} added, {acts.count('updated')} updated, {acts.count('removed')} removed, "
            f"{len(skips)} skipped",
        )
    )
    for x in skips:
        console.print(
            tr(
                f"  [yellow]スキップ: {escape(x.path)}（{escape(x.reason)}）[/yellow]",
                f"  [yellow]Skipped: {escape(x.path)} ({escape(x.reason)})[/yellow]",
            )
        )
    if not remove:
        for w in writes[: max(show, 0)]:
            before = w.raw.decode("utf-8", errors="replace").splitlines()
            after = w.new.decode("utf-8", errors="replace").splitlines()
            diff = difflib.unified_diff(before, after, f"a/{w.path}", f"b/{w.path}", n=2, lineterm="")
            console.print(escape("\n".join(diff)), highlight=False)
        if len(writes) > show:
            console.print(
                tr(
                    f"[dim]ほか {len(writes) - show} 件（--show で数を変えられます）[/dim]",
                    f"[dim]and {len(writes) - show} more (change the number with --show)[/dim]",
                )
            )
        state = tr("有効", "on") if config.links.enabled else tr("無効", "off")
        console.print(
            tr(
                f"書き込みは今{state}です。"
                "有効なら、次の sleep でこの内容を書き込みます（config.yaml の links.enabled）。",
                f"Writing is currently {state}. When it is on, the next sleep writes these changes "
                "(links.enabled in config.yaml).",
            )
        )
        return
    if not writes:
        return
    _require_host(config)
    if not yes and not typer.confirm(
        tr(
            f"{len(writes)} 件のメモから管理領域を取り除きます。続けますか",
            f"This removes the managed section from {count(len(writes), 'note')}. Continue?",
        )
    ):
        raise typer.Exit(1)
    try:
        with lock(path):
            done, late = write_links(path, writes)
    except LockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        tr(
            f"{len(done)} 件のメモから取り除きました。" + (f"スキップ {len(late)} 件。" if late else ""),
            f"Removed it from {count(len(done), 'note')}." + (f" Skipped {len(late)}." if late else ""),
        )
    )
    if config.links.enabled:
        console.print(
            tr(
                "[yellow]links.enabled が true のままなので、次の sleep でまた書き込みます。[/yellow]",
                "[yellow]links.enabled is still true, so the next sleep will write the links again.[/yellow]",
            )
        )


def _find_note(notes: list[Note], name: str) -> str:
    paths = {n.path for n in notes if not n.local_only}
    for candidate in (name, name + ".md"):
        if candidate in paths:
            return candidate
    found = [p for p in paths if posixpath.splitext(posixpath.basename(p))[0] == name]
    if len(found) == 1:
        return found[0]
    if not found:
        message = tr(f"メモ「{escape(name)}」が見つかりません。", f"Note `{escape(name)}` not found.")
    else:
        message = tr(
            f"メモ「{escape(name)}」が{len(found)} 件あります。パスで指定してください。",
            f"{len(found)} notes are named `{escape(name)}`. Give the path instead.",
        )
    console.print(f"[red]{message}[/red]")
    raise typer.Exit(1)


@app.command(
    help=tr(
        "2 つのメモの間の自動リンクを拒否する。次の実行から使わず、メモの管理領域からも消える。",
        "Reject the automatic link between two notes. It is no longer used from the next run, and is removed "
        "from the notes' managed sections.",
    )
)
def reject(
    note: Annotated[
        str,
        typer.Argument(
            help=tr(
                "メモ（パス、または一意に決まるファイル名）",
                "A note (its path, or a file name that matches only one note)",
            )
        ),
    ],
    target: Annotated[str, typer.Argument(help=tr("リンク先のメモ", "The note it links to"))],
    vault: VaultOption = None,
    undo: Annotated[bool, typer.Option("--undo", help=tr("拒否を取り消す", "Undo the rejection"))] = False,
) -> None:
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
    if undo:
        message = tr(
            f"{escape(a)} と {escape(b)} のリンクを拒否を取り消しました。",
            f"Undid the rejection of the link between {escape(a)} and {escape(b)}.",
        )
    else:
        message = tr(
            f"{escape(a)} と {escape(b)} のリンクを拒否しました。次の実行から、このリンクを使いません。",
            f"Rejected the link between {escape(a)} and {escape(b)}. It will not be used from the next run.",
        )
    console.print(message)


@app.command(help=tr("Dream Report を表示する。", "Show the Dream Report."))
def report(
    day: Annotated[
        str | None,
        typer.Argument(help=tr("日付（YYYY-MM-DD）。省略時は最新", "Date (YYYY-MM-DD). Default: the latest")),
    ] = None,
    vault: VaultOption = None,
) -> None:
    path, _config = _open(vault)
    reports = path / OUTPUT_DIR / REPORTS_DIR
    if day:
        try:
            target = report_path(path, date.fromisoformat(day))
        except ValueError as exc:
            console.print(
                tr("[red]日付は YYYY-MM-DD の形で指定してください。[/red]", "[red]Give the date as YYYY-MM-DD.[/red]")
            )
            raise typer.Exit(1) from exc
    else:
        found = sorted(reports.glob(f"{REPORT_PREFIX}*.md")) if reports.exists() else []
        target = found[-1] if found else reports / "none.md"
    if not target.is_file():
        console.print(
            tr(
                "レポートがありません。`nightlybrain sleep` を実行すると作られます。",
                "No report found. Run `nightlybrain sleep` to create one.",
            )
        )
        raise typer.Exit(1)
    console.print(f"[dim]{escape(str(target))}[/dim]")
    console.print(Markdown(target.read_text(encoding="utf-8")))


@app.command(
    help=tr(
        "実行の記録を新しい順に表示する。新/変/外 は新しいメモ、変わったメモ、削除・対象外になったメモの数。",
        "Show the run history, newest first. New/Chg/Out are the numbers of new notes, changed notes, and notes "
        "that were deleted or excluded.",
    )
)
def history(
    vault: VaultOption = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help=tr("表示する件数", "Number of runs to show"))] = 10,
) -> None:
    path, _config = _open(vault)
    runs = load_histories(path)[-limit:][::-1]
    if not runs:
        console.print(tr("記録がありません。", "No runs recorded yet."))
        return
    table = Table(
        tr("開始", "Started"),
        tr("種類", "Command"),
        tr("新/変/外", "New/Chg/Out"),
        tr("リンク+/-", "Links +/-"),
        tr("グループの変化", "Group changes"),
        "AI",
        tr("保留", "Postponed"),
    )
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


@app.command(
    help=tr(
        "これまでの発見を、観点（再発見、橋渡し、欠けたつながり、類推）ごとに、新しい順に表示する。",
        "Show past discoveries by kind (Rediscovery, Bridge, Knowledge gap, Analogy), newest first.",
    )
)
def discoveries(
    vault: VaultOption = None,
    n: Annotated[
        int, typer.Option("-n", min=1, help=tr("観点ごとに表示する件数", "Number of discoveries to show per kind"))
    ] = 5,
) -> None:
    path, _config = _open(vault)
    items = load_discoveries(path)["items"]
    if not items:
        console.print(tr("発見はまだありません。", "No discoveries yet."))
        return
    for kind in KINDS:
        label, about = kind_label(kind), kind_about(kind)
        mine = newest_first([x for x in items if x["kind"] == kind])
        console.print(
            tr(
                f"\n[bold]■ {label}（{len(mine)} 件）[/bold] [dim]{about}[/dim]",
                f"\n[bold]■ {label} ({len(mine)})[/bold] [dim]{about}[/dim]",
            )
        )
        if not mine:
            console.print(tr("  まだありません。", "  None yet."))
        for item in mine[:n]:
            console.print(f"\n[bold]{escape(item['date'])}[/bold]")
            # 日本語の文は空白で区切れないので、折り返しは端末に任せる（英単語の前でだけ改行されないように）
            console.print(escape(story_text(item)), soft_wrap=True)
        if len(mine) > n:
            console.print(tr(f"\n[dim]ほか {len(mine) - n} 件[/dim]", f"\n[dim]and {len(mine) - n} more[/dim]"))
    console.print(
        tr(
            "\n[dim]文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です。"
            "-n で観点ごとの件数を変えられます。すべては _NightlyBrain/discoveries/発見一覧.md に。[/dim]",
            "\n[dim]The paragraphs are written by the AI; text in quotation marks is quoted word for word from "
            "your notes. Change how many are shown per kind with -n. The full list is in "
            "_NightlyBrain/discoveries/.[/dim]",
        )
    )


@app.command(help=tr("グループの一覧を表示する。", "List the groups."))
def groups(
    vault: VaultOption = None,
    members: Annotated[
        int, typer.Option(help=tr("各グループで表示するメモの数", "Number of notes to show per group"))
    ] = 8,
) -> None:
    path, _config = _open(vault)
    data = load_groups(path)
    if not data or not data["groups"]:
        console.print(
            tr(
                "グループがありません。`nightlybrain index` を実行してください。",
                "No groups yet. Run `nightlybrain index`.",
            )
        )
        return
    for g in sorted(data["groups"], key=lambda g: (-len(g["members"]), g["id"])):
        provisional = (
            ""
            if g.get("named") == versioned(NAMES_PROMPT_VERSION)
            else tr("  [dim]（仮の名前）[/dim]", "  [dim](provisional name)[/dim]")
        )
        center = posixpath.splitext(posixpath.basename(g["center"]))[0]
        title = tr(
            f"[bold]{g['id']}  {escape(g['name'])}[/bold]（{len(g['members'])} 件）",
            f"[bold]{g['id']}  {escape(g['name'])}[/bold] ({count(len(g['members']), 'note')})",
        )
        console.print(
            tr(f"{title}{provisional}  中心: {escape(center)}", f"{title}{provisional}  center: {escape(center)}")
        )
        if g.get("summary"):
            console.print(f"    {escape(g['summary'])}")
        shown = ([g["center"]] + [m for m in g["members"] if m != g["center"]])[: max(members, 0)]
        for m in shown:
            folder = posixpath.dirname(m) or tr("（Vault 直下）", "(vault root)")
            stem = posixpath.splitext(posixpath.basename(m))[0]
            console.print(f"    {escape(stem)}  [dim]{escape(folder)}[/dim]")
        if len(g["members"]) > members:
            console.print(
                tr(
                    f"    [dim]ほか {len(g['members']) - members} 件[/dim]",
                    f"    [dim]and {len(g['members']) - members} more[/dim]",
                )
            )


@app.command(help=tr("メモ、リンク、グループを JSON で書き出す。", "Export notes, links, and groups as JSON."))
def graph(
    vault: VaultOption = None,
    format: Annotated[
        str, typer.Option("--format", help=tr("出力形式（json のみ）", "Output format (json only)"))
    ] = "json",
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help=tr("出力先（省略時は標準出力）", "Output file (default: standard output)")),
    ] = None,
) -> None:
    if format != "json":
        console.print(tr("[red]対応している形式は json だけです。[/red]", "[red]Only json is supported.[/red]"))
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
        console.print(tr(f"書き出しました: {output}", f"Wrote: {output}"))
    else:
        sys.stdout.write(text + "\n")


@app.command(
    help=tr("メモの件数、未処理の件数、前回の実行を表示する。", "Show note counts, pending work, and the last run.")
)
def status(vault: VaultOption = None) -> None:
    path, config = _open(vault)
    plan = plan_index(path, config)
    records = plan.records
    linked = sum(1 for r in records.values() if r.links_prompt == links_version(r.card.kind))
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("Vault", str(path))
    host_ok = not config.host or config.host == current_host()
    table.add_row(
        tr("実行端末", "Host machine"),
        f"{config.host}"
        + ("" if host_ok else tr(f"（この端末 {current_host()} ではない）", f" (not this machine, {current_host()})")),
    )
    table.add_row(
        tr("メモ", "Notes"),
        tr(
            f"{len(plan.notes)} 件（対象 {len(plan.eligible)} 件）",
            f"{len(plan.notes)} ({len(plan.eligible)} included)",
        ),
    )
    table.add_row(
        tr("カード", "Cards"),
        tr(
            f"{len(records)} 件（未作成・要更新 {len(plan.to_card)} 件）",
            f"{len(records)} ({len(plan.to_card)} to make or update)",
        ),
    )
    table.add_row(
        tr("関連付け", "Linking"),
        tr(
            f"{linked} 件（未処理 {len(plan.to_link)} 件）",
            f"{count(linked, 'note')} done ({len(plan.to_link)} pending)",
        ),
    )
    data = load_groups(path)
    if data:
        unnamed = sum(1 for g in data["groups"] if g.get("named") != versioned(NAMES_PROMPT_VERSION))
        table.add_row(
            tr("グループ", "Groups"),
            tr(
                f"{len(data['groups'])} 個（{data['generated']}）"
                + (f"、名前を待っている {unnamed} 個" if unnamed else ""),
                f"{len(data['groups'])} ({data['generated']})" + (f", {unnamed} waiting for a name" if unnamed else ""),
            ),
        )
    last = latest_history(path)
    if last:
        tokens_in = sum(c["usage"].get("input_tokens", 0) for c in last["calls"])
        tokens_out = sum(c["usage"].get("output_tokens", 0) for c in last["calls"])
        errors = sum(1 for c in last["calls"] if c["error"])
        table.add_row(
            tr("前回の実行", "Last run"),
            tr(
                f"{last['started']}（{last['command']}）AI {len(last['calls'])} 回、"
                f"入力 {tokens_in} / 出力 {tokens_out} トークン" + (f"、失敗 {errors} 回" if errors else ""),
                f"{last['started']} ({last['command']}): {count(len(last['calls']), 'AI call')}, "
                f"{tokens_in} input / {tokens_out} output tokens" + (f", {errors} failed" if errors else ""),
            ),
        )
    table.add_row("Discord", _discord_state(config))
    console.print(table)


def _discord_state(config: Config) -> str:
    try:
        ready = discord.load_webhook() is not None
    except discord.DiscordError as exc:
        return escape(str(exc))
    if not config.discord.enabled:
        return tr("送らない（config.yaml の discord.enabled）", "Off (discord.enabled in config.yaml)") + (
            tr("。送り先は設定済み", "; the webhook is set") if ready else ""
        )
    return (
        tr("毎晩送る（送り先は設定済み）", "Posts every night (the webhook is set)")
        if ready
        else tr(
            "毎晩送る設定だが、送り先がない（`nightlybrain discord set`）",
            "Set to post every night, but no webhook is set (`nightlybrain discord set`)",
        )
    )


schedule_app = typer.Typer(
    help=tr(
        "定期実行（Windows の Task Scheduler。今は WSL のみ）。",
        "Scheduled run (Windows Task Scheduler; WSL only for now).",
    ),
    no_args_is_help=True,
)
app.add_typer(schedule_app, name="schedule")


@schedule_app.command(
    "enable",
    help=tr(
        "1 時間ごとに `sleep --if-due` を起動するタスクを登録する。登録し直すときも使う。",
        "Register a task that starts `sleep --if-due` every hour. Also use this to register it again.",
    ),
)
def schedule_enable(vault: VaultOption = None) -> None:
    path, config = _open(vault)
    _require_host(config)
    try:
        name = enable_schedule(path, config.schedule.at)
    except (ScheduleError, OSError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        tr(f"Task Scheduler に登録しました: {escape(name)}", f"Registered with Task Scheduler: {escape(name)}")
    )
    console.print(
        tr(
            f"毎日 {config.schedule.time} のあと、最初の起動で sleep を実行します。起動は 1 時間ごとで、"
            "PC が止まっていたときは、動き出したときに起動します。",
            f"Every day, sleep runs the first time the task starts after {config.schedule.time}. The task starts "
            "every hour; if the PC was off, it starts once the PC is running again.",
        )
    )
    log = escape(str(path / ".nightlybrain" / "local" / "schedule.log"))
    console.print(tr(f"ログ: {log}", f"Log: {log}"))
    console.print(
        tr(
            "実行時刻、Python の環境、AI の CLI の場所を変えたら、"
            "もう一度 `nightlybrain schedule enable` を実行してください。",
            "If you change the run time, the Python environment, or the location of the AI CLI, "
            "run `nightlybrain schedule enable` again.",
        )
    )


@schedule_app.command("disable", help=tr("タスクの登録を消す。", "Remove the registered task."))
def schedule_disable(vault: VaultOption = None) -> None:
    path, _config = _open(vault)
    try:
        existed = disable_schedule(path)
    except (ScheduleError, OSError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        tr(f"登録を消しました: {escape(task_name(path))}", f"Removed the task: {escape(task_name(path))}")
        if existed
        else tr("登録されていません。", "No task is registered.")
    )


@schedule_app.command(
    "status",
    help=tr(
        "登録の有無、最後の起動、この晩の分が済んだか、ログの最後を表示する。",
        "Show whether the task is registered, when it last started, whether tonight's run is done, "
        "and the end of the log.",
    ),
)
def schedule_status(
    vault: VaultOption = None,
    lines: Annotated[
        int, typer.Option("--lines", "-n", min=0, help=tr("表示するログの行数", "Number of log lines to show"))
    ] = 5,
) -> None:
    path, config = _open(vault)
    try:
        state = tr(f"あり（{task_name(path)}）", f"Yes ({task_name(path)})") if registered(path) else tr("なし", "No")
    except ScheduleError as exc:
        state = str(exc)
    now = datetime.now()
    due = _tonight(path, config, now)
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row(tr("登録", "Registered"), escape(state))
    table.add_row(
        tr("実行時刻", "Run time"),
        tr(
            f"毎日 {config.schedule.time} のあと（1 時間ごとに起動して確かめる）",
            f"Every day after {config.schedule.time} (the task starts every hour and checks)",
        ),
    )
    table.add_row(tr("最後の起動", "Last start"), last_checked(path) or tr("まだない", "Not yet"))
    table.add_row(
        tr(f"この晩の分（{due.since:%m/%d %H:%M} から）", f"Tonight's run (from {due.since:%m/%d %H:%M})"),
        tr(
            f"まだ（次の起動で実行する。AI は {due.max_calls} 回まで）",
            f"Not done yet (runs at the next start, with up to {count(due.max_calls, 'AI call')})",
        )
        if due.due
        else due.reason,
    )
    console.print(table)
    tail = log_tail(path, lines) if lines else []
    if tail:
        console.print(tr(f"ログの最後の {len(tail)} 行:", f"Last {count(len(tail), 'line')} of the log:"))
        for line in tail:
            console.print(f"  {escape(line)}")


discord_app = typer.Typer(
    help=tr(
        "Dream Report の要点を Discord のチャンネルに送る（Webhook）。",
        "Post the gist of the Dream Report to a Discord channel (webhook).",
    ),
    no_args_is_help=True,
)
app.add_typer(discord_app, name="discord")


def _deliver(path: Path, config: Config, runs: list[dict], day: date) -> bool:
    """runs の書き出しと発見を Discord に送る。失敗しても、整理の結果には影響させない。"""
    if not runs:
        console.print(tr("この日の実行の記録がありません。", "No runs recorded for this day."))
        return False
    stories = {x["id"]: x["story"] for x in load_discoveries(path)["items"] if x.get("story")}
    allowed = {n.path for n in scan(path, config) if n.eligible}
    messages = discord.pack(discord.digest(day, runs, stories, allowed), day)
    try:
        sent = discord.send(messages)
    except discord.DiscordError as exc:
        console.print(
            tr(
                f"[yellow]Discord に送れませんでした: {escape(str(exc))}[/yellow]",
                f"[yellow]Could not post to Discord: {escape(str(exc))}[/yellow]",
            )
        )
        return False
    console.print(
        tr(f"Discord に送りました（{sent} 件のメッセージ）。", f"Posted to Discord ({count(sent, 'message')}).")
    )
    return True


@discord_app.command(
    "set",
    help=tr(
        "送り先の Webhook の URL を、この端末にだけ保存する（Vault にも git にも入れない）。",
        "Store the webhook URL on this machine only (never in the vault or git).",
    ),
)
def discord_set() -> None:
    url = typer.prompt(tr("Webhook の URL（入力は表示しない）", "Webhook URL (input is hidden)"), hide_input=True)
    try:
        saved = discord.save_webhook(url)
    except discord.DiscordError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        tr(
            f"保存しました: {escape(str(saved))}（持ち主だけが読める）",
            f"Saved: {escape(str(saved))} (readable only by you)",
        )
    )
    console.print(
        tr(
            "`nightlybrain discord test` で届くか確かめ、config.yaml の discord.enabled を true にしてください。",
            "Check that a post arrives with `nightlybrain discord test`, then set discord.enabled to true in "
            "config.yaml.",
        )
    )


@discord_app.command("test", help=tr("テストのメッセージを送る。", "Send a test message."))
def discord_test() -> None:
    try:
        discord.send(
            [
                tr(
                    "NightlyBrain からのテストです。このチャンネルに、毎朝の Dream Report が届きます。",
                    "This is a test from NightlyBrain. The Dream Report will arrive in this channel every morning.",
                )
            ]
        )
    except discord.DiscordError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        tr("送りました。チャンネルに届いたか確かめてください。", "Sent. Check that it arrived in the channel.")
    )


@discord_app.command(
    "send",
    help=tr(
        "その日の Dream Report の要点を、今すぐ送る（送り直しにも使う）。",
        "Post the gist of that day's Dream Report now (also for sending it again).",
    ),
)
def discord_send(
    day: Annotated[
        str | None,
        typer.Argument(help=tr("日付（YYYY-MM-DD）。省略時は今日", "Date (YYYY-MM-DD). Default: today")),
    ] = None,
    vault: VaultOption = None,
) -> None:
    path, config = _open(vault)
    try:
        target = date.fromisoformat(day) if day else date.today()
    except ValueError as exc:
        console.print(
            tr("[red]日付は YYYY-MM-DD の形で指定してください。[/red]", "[red]Give the date as YYYY-MM-DD.[/red]")
        )
        raise typer.Exit(1) from exc
    if not _deliver(path, config, load_histories(path, f"{target:%Y%m%d}"), target):
        raise typer.Exit(1)


@discord_app.command("remove", help=tr("保存した Webhook の URL を消す。", "Delete the stored webhook URL."))
def discord_remove() -> None:
    console.print(
        tr("消しました。", "Deleted.")
        if discord.remove_webhook()
        else tr("保存した URL はありません。", "No webhook URL is stored.")
    )


if __name__ == "__main__":
    app()
