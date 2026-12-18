"""メモの管理領域へのリンクの書き込み（Link Writer）。AI は呼ばない。

書くのは管理領域の中だけで、管理領域の外のバイト列は変えない（管理領域の範囲は vault.py を参照）。
管理領域がなければファイルの末尾に足し、あれば（利用者が動かした場所でも）その場で書き換える。

- 書き込む直前に、ファイルが読んだときから変わっていないかを確かめる。変わっていればスキップする。
- 管理マーカーが壊れているファイル、git のコンフリクトマーカーを含むファイル、UTF-8 で読めないファイルは
  スキップする。local_only のメモには触れない。
- 改行コード（LF / CRLF）はファイルに合わせる。ファイルの権限は保つ。
"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .ai import LOG_KINDS, Related
from .config import DEFAULT_HEADING
from .lang import language, tr
from .report import escape_href, text
from .store import NoteRecord, pair
from .vault import MANAGED_END, MANAGED_START, Note, managed_span

CONFLICT = re.compile(rb"^(?:<{7}|>{7}|={7})(?: |\r?$)", re.M)
_WIKI_UNSAFE = set("[]|#^")


@dataclass
class LinkWrite:
    """1 件のメモへの書き込み。"""

    path: str
    raw: bytes  # 読んだときのファイル
    new: bytes  # 書き込んだあとのファイル
    before: str | None  # 今の管理領域（なければ None）
    after: str | None  # 新しい管理領域（取り除くなら None）

    @property
    def action(self) -> str:
        return "added" if self.before is None else "removed" if self.after is None else "updated"


@dataclass
class LinkSkip:
    path: str
    reason: str


def choose_links(
    path: str,
    records: Mapping[str, NoteRecord],
    incoming: Mapping[str, list[Related]],
    manual: set[str],
    rejected: set[tuple[str, str]],
    max_per_note: int,
) -> list[Related]:
    """メモに書くリンクを選ぶ。リンクは向きを持たないので、ほかのメモから選ばれた分も含める。

    リンク先は種類が topic のメモだけ。手動でリンク済みの先と、利用者が拒否した組は除く。
    両方から選ばれたもの、このメモが選んだもの（AI が並べた順）、ほかのメモから選ばれたもの（パス順）の順に並べる。
    """
    record = records.get(path)
    if record is None:
        return []

    def usable(dst: str) -> bool:
        return (
            dst != path
            and dst in records
            and records[dst].card.kind == "topic"
            and dst not in manual
            and pair(path, dst) not in rejected
        )

    own = [r for r in record.related if usable(r.path)]
    others = {r.path: r for r in incoming.get(path, []) if usable(r.path)}
    mutual = [r for r in own if r.path in others]
    incoming_only = [others[p] for p in sorted(others.keys() - {r.path for r in own})]
    chosen = mutual + [r for r in own if r.path not in others] + incoming_only
    return chosen[:max_per_note]


def wiki_names(paths: Sequence[str]) -> dict[str, str]:
    """WikiLink に書く、一意に決まる最短のパス（.md を除く）。"""
    parts = {p: p[:-3].split("/") if p.endswith(".md") else p.split("/") for p in paths}
    counts = Counter("/".join(ps[-k:]) for ps in parts.values() for k in range(1, len(ps) + 1))
    names = {}
    for p, ps in parts.items():
        k = next(k for k in range(1, len(ps) + 1) if counts["/".join(ps[-k:])] == 1 or k == len(ps))
        names[p] = "/".join(ps[-k:])
    return names


def render_block(
    path: str,
    links: Sequence[Related],
    titles: Mapping[str, str],
    fmt: str,
    wiki: Mapping[str, str],
    newline: str,
    heading: str | None = None,
) -> str:
    """管理領域の中身。見出しを渡さなければ、今の言語の既定の見出しを使う。"""
    if heading is None:
        heading = DEFAULT_HEADING[language()]
    items = []
    for link in links:
        title = titles.get(link.path, posixpath.splitext(posixpath.basename(link.path))[0])
        name = wiki.get(link.path, "")
        if fmt == "wikilink" and name and not _WIKI_UNSAFE & set(name + title):
            stem = posixpath.basename(name)
            target = f"[[{name}]]" if title == stem else f"[[{name}|{title}]]"
        else:
            href = posixpath.relpath(link.path, posixpath.dirname(path) or ".")
            target = f"[{text(title)}]({escape_href(href)})"
        items.append(f"- {target}" + (f" — {text(link.reason)}" if link.reason else ""))
    lines = [MANAGED_START.decode(), f"## {heading}", "", *items, "", MANAGED_END.decode()]
    return newline.join(lines)


def apply_block(raw: bytes, block: bytes | None) -> bytes:
    """管理領域を block に置き換える（None なら取り除く）。管理領域の外のバイト列は変えない。"""
    span, error = managed_span(raw)
    if error:
        raise ValueError(error)
    if span is None:
        if block is None:
            return raw
        newline = b"\r\n" if b"\r\n" in raw else b"\n"
        return raw + newline + block + newline
    i, k = span
    if block is None:
        return raw[:i] + raw[k:]
    start = raw.index(MANAGED_START)
    end = raw.index(MANAGED_END) + len(MANAGED_END)
    return raw[:start] + block + raw[end:]


def _current_block(raw: bytes) -> str | None:
    if MANAGED_START not in raw or MANAGED_END not in raw:
        return None
    start = raw.index(MANAGED_START)
    end = raw.index(MANAGED_END) + len(MANAGED_END)
    return raw[start:end].decode("utf-8", errors="replace")


def plan_links(
    vault: Path,
    notes: Sequence[Note],
    records: Mapping[str, NoteRecord],
    rejected: set[tuple[str, str]],
    *,
    fmt: str = "markdown",
    max_per_note: int = 5,
    max_per_log: int = 8,
    heading: str | None = None,
    remove_all: bool = False,
) -> tuple[list[LinkWrite], list[LinkSkip]]:
    """各メモの管理領域をどう書き換えるかを決める。ファイルには書かない。

    カードや関連先がまだないメモ、前回の処理のあとで本文が変わったメモは、今の管理領域をそのままにする。
    """
    titles = {n.path: n.title for n in notes}
    wiki = wiki_names([n.path for n in notes])
    incoming: dict[str, list[Related]] = {}
    for src in sorted(records):
        for rel in records[src].related:
            incoming.setdefault(rel.path, []).append(Related(src, rel.reason))

    writes: list[LinkWrite] = []
    skips: list[LinkSkip] = []
    for note in notes:
        if note.local_only:
            continue
        record = records.get(note.path)
        if remove_all or (record is None and not note.eligible):
            links: list[Related] | None = []
        elif record is None or record.body_hash != note.body_hash:
            links = None  # まだ処理していない。今の管理領域をそのままにする
        else:
            limit = max_per_log if record.card.kind in LOG_KINDS else max_per_note
            links = choose_links(note.path, records, incoming, set(note.links), rejected, limit)

        file = vault / note.path
        raw = file.read_bytes()
        has_block = MANAGED_START in raw or MANAGED_END in raw
        if links is None or (not links and not has_block):
            continue
        if note.block_error:
            skips.append(LinkSkip(note.path, note.block_error))
            continue
        if note.text is None:
            skips.append(LinkSkip(note.path, tr("UTF-8 で読めない", "not readable as UTF-8")))
            continue
        if CONFLICT.search(raw):
            skips.append(LinkSkip(note.path, tr("git のコンフリクトマーカーがある", "has git conflict markers")))
            continue
        newline = "\r\n" if b"\r\n" in raw else "\n"
        block = render_block(note.path, links, titles, fmt, wiki, newline, heading) if links else None
        new = apply_block(raw, block.encode("utf-8") if block else None)
        if new != raw:
            writes.append(LinkWrite(note.path, raw, new, _current_block(raw), block))
    return writes, skips


def write_links(vault: Path, writes: Sequence[LinkWrite]) -> tuple[list[LinkWrite], list[LinkSkip]]:
    """書き込む。直前にファイルが変わっていたらスキップする。"""
    done: list[LinkWrite] = []
    skips: list[LinkSkip] = []
    for w in writes:
        file = vault / w.path
        try:
            if file.read_bytes() != w.raw:
                skips.append(LinkSkip(w.path, tr("読んだあとでファイルが変わった", "file changed after it was read")))
                continue
            tmp = file.with_name(f".{file.name}.nightlybrain.tmp")
            with tmp.open("wb") as f:
                f.write(w.new)
                f.flush()
                os.fsync(f.fileno())
            shutil.copymode(file, tmp)
            os.replace(tmp, file)
        except OSError as exc:
            skips.append(LinkSkip(w.path, tr(f"書き込めなかった: {exc}", f"could not write: {exc}")))
            continue
        done.append(w)
    return done, skips
