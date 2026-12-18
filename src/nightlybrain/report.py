"""利用者が読む生成物。Dream Report と、グループごとの整理ノート。AI は呼ばない。

- Dream Report: その日の実行の記録（history）から組み立て、_NightlyBrain/reports/NB-YYYY-MM-DD.md と
  同じ内容の .json を書く。1 日に何回実行しても、その日の分を 1 つのファイルにまとめる。
- 整理ノート: _NightlyBrain/groups/ に、グループごとに 1 つと、一覧を 1 つ書く。毎回書き直す。
- 発見の一覧: _NightlyBrain/discoveries/発見一覧.md に、これまでの発見を観点（種類）ごとに新しい順に書く。
  毎回書き直す。
- 英語では、一覧のファイル名を Groups.md と Discoveries.md にする。一覧を書くときに、もう一方の言語の一覧を消す。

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
from .lang import count, is_en, tr, versioned
from .store import NoteRecord, atomic_write, load_discoveries, load_histories

REPORTS_DIR = "reports"
# Dream Report のファイル名の頭。日付だけの名前だと、同じ日の日記（2026-12-18.md など）と名前が重なり、
# エディタの検索や wikilink で取り違えるため。
REPORT_PREFIX = "NB-"
GROUPS_DIR = "groups"
GROUPS_INDEX = "グループ一覧.md"
GROUPS_INDEX_EN = "Groups.md"
DISCOVERIES_DIR = "discoveries"
DISCOVERIES_INDEX = "発見一覧.md"
DISCOVERIES_INDEX_EN = "Discoveries.md"
GROUP_NOTE = re.compile(r"^g\d+( .*)?\.md$")  # 整理ノートのファイル名。これに合うものだけを消してよい
MAX_ITEMS = 30  # 1 つの一覧に出す最大の件数。残りは件数だけを書く
# 発見の観点（種類）。この順に並べる
KINDS = {
    "rediscovery": ("再発見", "最近書いたメモと関係する、長く手を入れていない古いメモ。"),
    "bridge": ("橋渡し", "2 つ以上のグループ（分野）のメモを、1 つのメモがつないでいるところ。"),
    "gap": ("欠けたつながり", "内容は関係しているのに、メモどうしのリンクがほとんどない分野の組。"),
    "analogy": ("類推", "扱う対象は違うのに、問題や手法の形が同じメモの組。"),
}
KINDS_EN = {
    "rediscovery": ("Rediscovery", "An old, long-untouched note that relates to something you wrote recently."),
    "bridge": ("Bridge", "A single note that connects notes from two or more groups (fields)."),
    "gap": ("Knowledge gap", "A pair of related fields with almost no links between their notes."),
    "analogy": ("Analogy", "A pair of notes about different subjects that share the same shape of problem or method."),
}


def kind_label(kind: str) -> str:
    """発見の種類の名前（今の言語）。"""
    return (KINDS_EN if is_en() else KINDS)[kind][0]


def kind_about(kind: str) -> str:
    """発見の種類の説明（今の言語）。"""
    return (KINDS_EN if is_en() else KINDS)[kind][1]


def groups_index() -> str:
    """グループ一覧のファイル名（今の言語）。"""
    return tr(GROUPS_INDEX, GROUPS_INDEX_EN)


def discoveries_index() -> str:
    """発見の一覧のファイル名（今の言語）。"""
    return tr(DISCOVERIES_INDEX, DISCOVERIES_INDEX_EN)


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
    data = {"version": 1, "date": day.isoformat(), "runs": [_english_stories(r) for r in runs] if is_en() else runs}
    atomic_write(path.with_suffix(".json"), json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return path


def _english_stories(run: dict) -> dict:
    """英語では、記録にある発見の文章の『』と「」を、ターミナルと同じ書き方（‘’ と “”）に直す。"""
    if "discoveries" not in run:
        return run
    return {**run, "discoveries": [{**x, "story": story_text(x)} if x.get("story") else x for x in run["discoveries"]]}


def _items(lines: list[str]) -> list[str]:
    shown = [f"- {line}" for line in lines[:MAX_ITEMS]]
    if len(lines) > MAX_ITEMS:
        shown.append(tr(f"- ほか {len(lines) - MAX_ITEMS} 件", f"- and {len(lines) - MAX_ITEMS} more"))
    return shown


def _group(event: dict) -> str:
    if is_en():
        return f"{event['group']} *{text(event['name'])}*"
    return f"{event['group']}「{text(event['name'])}」"


def _duration(run: dict) -> str:
    seconds = int((datetime.fromisoformat(run["finished"]) - datetime.fromisoformat(run["started"])).total_seconds())
    if is_en():
        return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"
    return f"{seconds // 60} 分 {seconds % 60} 秒" if seconds >= 60 else f"{seconds} 秒"


def _and(items: Sequence[str]) -> str:
    """英語の並べ方（A and B、A, B, and C）。"""
    return " and ".join(items) if len(items) <= 2 else ", ".join(items[:-1]) + ", and " + items[-1]


def _group_line(e: dict) -> str:
    if is_en():
        return _group_line_en(e)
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


def _group_line_en(e: dict) -> str:
    """_group_line の英語版。"""
    kind = e["type"]
    size = count(e["size"], "note")
    if kind == "CREATED":
        sources = ", ".join(f"{n} from {g}" for g, n in e["sources"].items())
        line = f"New group {_group(e)} ({size}" + (f": {sources}" if sources else "") + ")"
        return line + (f". {text(e['summary'])}" if e.get("summary") else "")
    if kind == "REMOVED":
        dest = ", ".join(f"{n} to {g}" for g, n in e["destinations"].items())
        return f"Group {_group(e)} ({size}) was dissolved" + (f" ({dest})" if dest else "")
    if kind == "SPLIT":
        into = _and([f"{_group(x)} ({count(x['size'], 'note')})" for x in e["into"]])
        return f"Group {_group(e)} split into {into}"
    if kind == "MERGED":
        origin = _and([f"{_group(x)} ({count(x['size'], 'note')})" for x in e["from"]])
        return f"Groups {origin} merged into {_group(e)} ({size})"
    added = ", ".join(note_link(p) for p in e["added"][:10]) + (", and more" if len(e["added"]) > 10 else "")
    removed = ", ".join(note_link(p) for p in e["removed"][:10]) + (", and more" if len(e["removed"]) > 10 else "")
    parts = ([f"joined {added}"] if e["added"] else []) + ([f"left {removed}"] if e["removed"] else [])
    renamed = e.get("previous_name")
    was = f", formerly *{text(renamed)}*" if renamed and renamed != e["name"] else ""
    return f"{_group(e)} ({size}{was}): " + " / ".join(parts)


def _sentence(value: str) -> str:
    """文の終わりに句点がなければ付ける。"""
    if is_en():
        ended = value.rstrip("\"'”’)）」』").endswith(("。", "！", "？", ".", "!", "?"))
        return value if not value or ended else value + "."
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


# ---- 英語の発見の文章 ---------------------------------------------------------
#
# AI は、英語でも、題名と分野の名前を『』で、メモからの引用を「」で囲んで書く（discovery.story_ok が確かめる
# 目印）。英語では、打ち消したあとで、これを出し先ごとの書き方に直す。引用の中の「」（日本語のメモからの引用）は、
# 1 段までなら引用の一部として残す。

_MARK = re.compile(r"『([^『』]+)』|「((?:[^「」]|「[^「」]*」)+)」")


def story_en(
    item: dict,
    title: Callable[[str], str],
    name: Callable[[str], str],
    quote: Callable[[str], str],
    esc: Callable[[str], str],
) -> str:
    """発見 1 件の英語の文章。AI の文章がなければ、記録から組み立てる。

    title はメモのパスから題名の書き方（打ち消しも含む）、name と quote は打ち消した名前と引用の書き方、
    esc は打ち消し方。AI の文章では、発見のメモの題名は、最初に出てきたところだけを title で書き、
    ほかの『』は name で書く。
    """
    story = item.get("story")
    if not story:
        return _plain_story_en(item, title, lambda g: name(esc(g)), lambda q: quote(esc(q)), esc)
    waiting: dict[str, list[str]] = {}
    for path in dict.fromkeys(item_paths(item)):
        waiting.setdefault(esc(note_title(path)), []).append(path)

    def mark(m: re.Match[str]) -> str:
        if m[1] is None:
            return quote(m[2])
        paths = waiting.get(m[1])
        return title(paths.pop(0)) if paths else name(m[1])

    return _MARK.sub(mark, esc(story))


def _plain_story_en(
    item: dict,
    title: Callable[[str], str],
    name: Callable[[str], str],
    quote: Callable[[str], str],
    esc: Callable[[str], str],
) -> str:
    """_plain_story の英語版。title はメモのパス、name は分野の名前、quote は引用から、打ち消した書き方を作る。"""
    groups = _and([name(g["name"]) for g in item.get("groups", [])])
    kind = item["kind"]
    if kind == "rediscovery":
        recent, old = item["notes"]
        since = f"since {esc(item['old_changed'])}" if item.get("old_changed") else "in a long time"
        opening = f"Your recent note {title(recent)} relates to {title(old)}, which you haven't touched {since}."
    elif kind == "bridge":
        opening = f"{title(item['notes'][0])} connects {groups}."
    elif kind == "gap":
        n = item["links"]
        links = f"only {count(n, 'link')}" if n else "no links"
        opening = f"{groups} are related in content, but there {'is' if n == 1 else 'are'} {links} between their notes."
    else:
        opening = f"Notes in {groups} share the same shape ({esc(item['structure'])})."
    sentences = [opening, _sentence(esc(item["fact"]))]
    if "quotes" in item:
        said = _and([f"{title(p)} says {quote(q)}" for p, q in zip(item["notes"], item["quotes"], strict=True)])
        sentences.append(f"{said}.")
    else:
        sentences.append(f"The note says {quote(item['quote'])}.")
    if item.get("via"):
        sentences.append(f"It links to {_and([title(p) for p in item['via']])}.")
    if item.get("idea"):
        sentences.append(_sentence(esc(item["idea"])))
    return " ".join(s for s in sentences if s)


def story_text(item: dict) -> str:
    """発見 1 件の文章（ターミナル向けに、打ち消しもリンクもしない）。AI の文章がなければ組み立てる。"""
    if is_en():
        return story_en(item, lambda p: f"‘{note_title(p)}’", lambda s: f"‘{s}’", lambda s: f"“{s}”", str)
    return item.get("story") or _plain_story(item, note_title, str)


def discovery_lines(item: dict, existing: set[str] | None = None, lead: str = "") -> list[str]:
    """発見 1 件を 1 段落の文章にする。AI の文章があればそれを使い、題名をメモへのリンクにする。

    existing を渡すと、今はないメモをリンクにしない。lead は段落の頭に付ける言葉（発見の一覧では日付）。
    """

    def link(path: str) -> str:
        return note_link(path) if existing is None or path in existing else f"{text(path)}（今はない）"

    if is_en():

        def title(path: str) -> str:
            if existing is None or path in existing:
                return f"*{note_link(path)}*"
            return f"*{text(path)}* (no longer exists)"

        paragraph = story_en(item, title, lambda s: f"*{s}*", lambda s: f"“{s}”", text)
        return [f"{lead}{paragraph}", ""]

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
    if is_en():
        line = f"- {started:%H:%M} {run['command']}: {count(len(calls), 'AI call')}"
        if calls:
            line += f" ({tokens_in:,} input / {tokens_out:,} output tokens)"
        line += f", {_duration(run)}"
        errors = [
            f"  - Error: {text(c['task'])} ({count(c['items'], 'item')}): {text(c['error'])}"
            for c in calls
            if c.get("error")
        ]
        return [line, *errors]
    line = f"- {started:%H:%M} {run['command']}: AI {len(calls)} 回"
    if calls:
        line += f"（入力 {tokens_in:,} / 出力 {tokens_out:,} トークン）"
    line += f"、{_duration(run)}"
    errors = [f"  - エラー: {text(c['task'])}（{c['items']} 件）: {text(c['error'])}" for c in calls if c.get("error")]
    return [line, *errors]


def pending_line(run: dict) -> str | None:
    """その日の最後の実行で、次回に回したもの。"""
    if is_en():
        pending, unnamed = run.get("pending", 0), run.get("unnamed", 0)
        left = " and ".join(
            ([count(pending, "note")] if pending or not unnamed else [])
            + ([count(unnamed, "group")] if unnamed else [])
        )
        if run.get("halted"):
            return f"Postponed to the next night: {left}, because an AI call failed."
        if run.get("deferred"):
            limit = run.get("max_calls")
            return f"Postponed to the next night: {left}, because the nightly limit on AI calls ({limit}) was reached."
        if pending or unnamed:
            return f"Postponed to the next night: {left} still waiting to be processed."
        return None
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
    if is_en():
        shown = ", ".join(items[:MAX_ITEMS])
        return shown + (f", and {len(items) - MAX_ITEMS} more" if len(items) > MAX_ITEMS else "")
    shown = "、".join(items[:MAX_ITEMS])
    return shown + (f" ほか {len(items) - MAX_ITEMS} 件" if len(items) > MAX_ITEMS else "")


def intro_sentence(added: int, changed: int, link_added: int, link_removed: int, found: int) -> str:
    if is_en():
        return _intro_sentence_en(added, changed, link_added, link_removed, found)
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


def _intro_sentence_en(added: int, changed: int, link_added: int, link_removed: int, found: int) -> str:
    """intro_sentence の英語版。"""
    read = " and ".join(
        ([count(added, "new note")] if added else []) + ([count(changed, "changed note")] if changed else [])
    )
    sentences = [f"Overnight, I read {read}." if read else "There were no new or changed notes overnight."]
    if link_added and link_removed:
        sentences.append(
            f"I found {count(link_added, 'new link')} between notes, and {count(link_removed, 'link')} went away."
        )
    elif link_added:
        sentences.append(f"I found {count(link_added, 'new link')} between notes.")
    elif link_removed:
        sentences.append(f"{count(link_removed, 'link')} between notes went away.")
    if found:
        sentences.append(f"I noticed {count(found, 'thing')}.")
    return " ".join(sentences)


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
    en = is_en()

    lines = [f"# Dream Report {day.isoformat()}", "", notice(), ""]
    lines += [intro_sentence(len(added), len(changed), len(link_added), len(link_removed), len(found)), ""]
    if pending := pending_line(last):
        lines += [pending, ""]

    if found or unverified:
        lines += [
            tr("## 発見", "## Discoveries"),
            "",
            tr(
                "文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です。",
                "These paragraphs are written by AI. Words in “quotes” are copied word for word from your notes.",
            ),
            "",
        ]
        if unverified:
            its = "its quote" if unverified == 1 else "their quotes"
            lines += [
                tr(
                    f"引用をメモの中に確かめられず、出さなかったものが {unverified} 件あります。",
                    f"I left out {count(unverified, 'discovery', 'discoveries')} because I couldn't find {its} "
                    "in your notes.",
                ),
                "",
            ]
        for kind in KINDS:
            mine = [x for x in found if x["kind"] == kind]
            if mine:
                lines += [f"### {kind_label(kind)}", ""]
                for item in mine:
                    lines += discovery_lines(item)

    news = []
    if added:
        shown = _join([note_link(p) for p in added])
        news.append(tr(f"新しく書いたメモは、{shown} です。", f"New notes you wrote: {shown}."))
    if changed:
        shown = _join([note_link(p) for p in changed])
        news.append(tr(f"書き直したメモは、{shown} です。", f"Notes you edited: {shown}."))
    if renamed:
        if en:
            news.append(" ".join(f"{text(old)} was renamed to {note_link(new)}." for old, new in renamed.items()))
        else:
            news.append(
                "".join(f"「{text(old)}」は {note_link(new)} に名前が変わりました。" for old, new in renamed.items())
            )
    if removed:
        gone = _join([text(p) for p in removed])
        news.append(tr(f"{gone} は、削除されたか対象から外れました。", f"Deleted or no longer in scope: {gone}."))
    news += [_sentence(_group_line(e)) for e in group_events if e["type"] in _STRUCTURAL]
    if news:
        lines += [tr("## 夜のあいだの変化", "## Changes overnight"), "", *(x for n in news for x in (n, ""))]

    lines += [tr("## 詳しい記録", "## Details"), ""]
    updates = [e for e in group_events if e["type"] not in _STRUCTURAL]
    if updates:
        lines += [
            tr("### グループの顔ぶれ", "### Group membership"),
            "",
            *_items([_group_line(e) for e in updates]),
            "",
        ]
    pairs = [f"{note_link(e['a'])} — {note_link(e['b'])}: {text(e['reason'])}" for e in link_added]
    if pairs:
        lines += [tr("### 増えたつながり", "### New links"), "", *_items(pairs), ""]
    if link_removed:
        gone_links = [f"{note_link(e['a'])} — {note_link(e['b'])}" for e in link_removed]
        lines += [tr("### なくなったつながり", "### Removed links"), "", *_items(gone_links), ""]
    if writes:
        if en:
            written = [f"{note_link(path)} ({action})" for path, action in writes.items()]
        else:
            label = {"added": "追加", "updated": "更新", "removed": "取り除き"}
            written = [f"{note_link(path)}（{label[action]}）" for path, action in writes.items()]
        heading = tr("### 関連メモの欄を書き換えたメモ", "### Notes whose related notes section was written")
        lines += [heading, "", *_items(written), ""]
    if skips:
        skipped = [f"{note_link(path)}: {text(reason)}" for path, reason in skips.items()]
        heading = tr("### 関連メモの欄を書き換えなかったメモ", "### Notes whose related notes section was not written")
        lines += [heading, "", *_items(skipped), ""]
    lines += [tr("### 実行の記録", "### Runs"), ""]
    lines.append(
        tr(
            f"メモ {last['notes']} 件（対象 {last['eligible']} 件）、グループ {last['groups']} 個。",
            f"{count(last['notes'], 'note')} ({last['eligible']} in scope), {count(last['groups'], 'group')}.",
        )
    )
    lines.append("")
    for run in runs:
        lines += _run_line(run)
    return "\n".join(lines).rstrip() + "\n"


NOTICE = "NightlyBrain が自動で書いたノートです。手で書き換えても、次の実行で上書きされます。"
NOTICE_EN = (
    "NightlyBrain wrote this note automatically. Any changes you make by hand will be overwritten on the next run."
)


def notice() -> str:
    """生成したノートの最後に書く断り書き（今の言語）。"""
    return tr(NOTICE, NOTICE_EN)


# ---- 整理ノート -------------------------------------------------------------


def render_group(group: Group, records: Mapping[str, NoteRecord]) -> str:
    members = rank_members(group.members, records)
    lines = [f"# {text(group.name)}", ""]
    if group.summary:
        lines += [text(group.summary), ""]
    named = group.named == versioned(NAMES_PROMPT_VERSION)
    if is_en():
        state = "" if named else " (provisional name; the AI will name it on the next run)"
        lines.append(f"- Group {group.id}, {count(len(members), 'note')}{state}")
        lines.append(f"- Frequent concepts: {text(', '.join(top_concepts(members, records, 8)))}")
        lines += ["", "## Notes", "", "Most connected first.", ""]
    else:
        state = "" if named else "（仮の名前。次の実行で AI が名前を付ける）"
        lines.append(f"- グループ {group.id}、メモ {len(members)} 件{state}")
        lines.append(f"- よく出る概念: {text(', '.join(top_concepts(members, records, 8)))}")
        lines += ["", "## メモ", "", "結びつきの強い順。", ""]
    for p in members:
        summary = records[p].card.summary if p in records else ""
        lines.append(f"- {note_link(p)}" + (f" — {text(summary)}" if summary else ""))
    lines += ["", notice()]
    return "\n".join(lines) + "\n"


def render_group_index(groups: Sequence[Group]) -> str:
    lines = [tr("# グループ一覧", "# Groups"), "", tr("メモの多い順。", "Largest first."), ""]
    for g in sorted(groups, key=lambda g: (-len(g.members), g.id)):
        link = f"[{text(g.id + ' ' + g.name)}]({escape_href(group_note_name(g))})"
        size = tr(f"（{len(g.members)} 件）", f" ({count(len(g.members), 'note')})")
        lines.append(f"- {link}{size}" + (f" — {text(g.summary)}" if g.summary else ""))
    lines += ["", notice()]
    return "\n".join(lines) + "\n"


def _remove_other_index(folder: Path, ja: str, en: str) -> None:
    """もう一方の言語の一覧を消す（言語を切り替えたときに古い一覧を残さない）。消すのは、その名前のファイルだけ。"""
    other = folder / (ja if is_en() else en)
    if other.is_file():
        other.unlink()


def write_group_notes(vault: Path, groups: Sequence[Group], records: Mapping[str, NoteRecord]) -> None:
    """整理ノートを書き直す。今のグループにない整理ノートは消す（ファイル名が整理ノートの形のものだけ）。"""
    d = vault / OUTPUT_DIR / GROUPS_DIR
    wanted = {group_note_name(g): render_group(g, records) for g in groups}
    wanted[groups_index()] = render_group_index(groups)
    for name, content in wanted.items():
        path = d / name
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            atomic_write(path, content)
    _remove_other_index(d, GROUPS_INDEX, GROUPS_INDEX_EN)
    for path in d.glob("*.md"):
        if path.name not in wanted and GROUP_NOTE.match(path.name):
            path.unlink()


# ---- 発見の一覧 -------------------------------------------------------------


def newest_first(items: Sequence[dict]) -> list[dict]:
    return sorted(items, key=lambda x: (x["date"], int(x["id"][1:])), reverse=True)


def render_discoveries(items: Sequence[dict], existing: set[str]) -> str:
    lines = [
        tr("# 発見一覧", "# Discoveries"),
        "",
        tr(
            "観点ごとに、新しい順。文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です"
            "（メモにあることを確かめています）。",
            "By kind, newest first. These paragraphs are written by AI. Words in “quotes” are copied word for word "
            "from your notes (each quote is checked against your notes).",
        ),
        "",
    ]
    for kind in KINDS:
        mine = newest_first([x for x in items if x["kind"] == kind])
        lines += [tr(f"## {kind_label(kind)}（{len(mine)} 件）", f"## {kind_label(kind)} ({len(mine)})"), ""]
        lines += [kind_about(kind), ""]
        if not mine:
            lines += [tr("まだありません。", "None yet."), ""]
        for item in mine:
            lines += discovery_lines(item, existing, lead=f"**{item['date']}** ")
    lines.append(notice())
    return "\n".join(lines) + "\n"


def write_discovery_notes(vault: Path, items: Sequence[dict], existing: set[str]) -> None:
    """発見の一覧を書き直す。発見がまだなければ何もしない。"""
    if not items:
        return
    d = vault / OUTPUT_DIR / DISCOVERIES_DIR
    path = d / discoveries_index()
    content = render_discoveries(items, existing)
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        atomic_write(path, content)
    _remove_other_index(d, DISCOVERIES_INDEX, DISCOVERIES_INDEX_EN)
