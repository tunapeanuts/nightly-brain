"""Vault の走査。メモの一覧、ハッシュ、題名、local_only の判定、手動リンクの解析。

メモには書き込まない（書き込みは writer.py）。

管理領域は <!-- nightlybrain:start --> から <!-- nightlybrain:end --> まで。終わりのマーカーの直後の
改行 1 つも含む。ファイルの末尾にある管理領域は、始まりのマーカーの直前の改行 1 つも含む
（NightlyBrain が末尾に足すときに挟む改行）。管理領域を取り除けば、書き込む前のファイルに戻る。
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from .config import Config, matches
from .lang import tr

MANAGED_START = b"<!-- nightlybrain:start -->"
MANAGED_END = b"<!-- nightlybrain:end -->"

MIN_BODY_CHARS = 20  # これより短いメモは、カードを作らない

FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
PRIVATE_FLAG = re.compile(r"^nightlybrain:[ \t]*['\"]?(private|local_only)['\"]?[ \t]*$", re.M)
H1 = re.compile(r"^#[ \t]+(\S.*?)[ \t]*#*[ \t]*$", re.M)
NOTION_ID = re.compile(r"\s+[0-9a-f]{32}$")
GENERIC_NAME = re.compile(r"^(untitled|無題|無題のファイル)(\s*\d+)?$", re.I)

CODE_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$", re.M | re.S)
INLINE_CODE = re.compile(r"`[^`\n]+`")
MD_LINK = re.compile(r"(?<!!)\[[^\]\n]*\]\((<[^>\n]+>|[^)\s]+)(?:[ \t]+\"[^\"\n]*\")?\)")
WIKI_LINK = re.compile(r"!?\[\[([^\]|#\n]+)(?:#[^\]|\n]*)?(?:\|[^\]\n]*)?\]\]")
URL_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


@dataclass
class Note:
    path: str  # Vault からの相対パス（/ 区切り）
    title: str
    text: str | None  # 管理領域を除いた本文。UTF-8 で読めなければ None
    body_hash: str  # カードを作り直すかを決めるハッシュ。frontmatter、管理領域、前後の空白を除いた本文から作る
    local_only: bool = False
    block_error: str | None = None
    raw_links: list[tuple[str, str]] = field(default_factory=list)  # (形式, リンク先の文字列)
    links: list[str] = field(default_factory=list)  # 解決できた手動リンクの先（パス）

    @property
    def folder(self) -> str:
        parent = posixpath.dirname(self.path)
        return parent

    @property
    def body(self) -> str:
        """frontmatter を除いた本文。"""
        return strip_frontmatter(self.text or "")

    @property
    def eligible(self) -> bool:
        """AI に読ませてカードを作る対象か。"""
        return self.text is not None and not self.local_only and len(self.body.strip()) >= MIN_BODY_CHARS


def strip_frontmatter(text: str) -> str:
    return FRONTMATTER.sub("", text, count=1)


def managed_span(raw: bytes) -> tuple[tuple[int, int] | None, str | None]:
    """管理領域の位置（始まり、終わり）と、マーカーが壊れていればその説明を返す。"""
    starts, ends = raw.count(MANAGED_START), raw.count(MANAGED_END)
    if starts == 0 and ends == 0:
        return None, None
    if starts != 1 or ends != 1:
        return None, tr("管理マーカーの数が正しくありません", "wrong number of managed-section markers")
    i, j = raw.index(MANAGED_START), raw.index(MANAGED_END)
    if j < i:
        return None, tr("管理マーカーの順序が逆です", "managed-section markers are in the wrong order")
    k = j + len(MANAGED_END)
    if raw[k : k + 2] == b"\r\n":
        k += 2
    elif raw[k : k + 1] == b"\n":
        k += 1
    if k == len(raw):  # ファイルの末尾にある管理領域は、直前の改行 1 つも含む
        if raw[:i].endswith(b"\r\n"):
            i -= 2
        elif raw[:i].endswith(b"\n"):
            i -= 1
    return (i, k), None


def split_managed(raw: bytes) -> tuple[bytes, str | None]:
    """管理領域を取り除いたバイト列と、マーカーが壊れていればその説明を返す。"""
    span, error = managed_span(raw)
    if span is None:
        return raw, error
    return raw[: span[0]] + raw[span[1] :], None


def content_hash(body_bytes: bytes, text: str | None) -> str:
    """カードを作り直すかを決めるハッシュ。カードは frontmatter を見ないので、frontmatter の変更では変わらない。"""
    data = strip_frontmatter(text).strip().encode("utf-8") if text is not None else body_bytes
    return hashlib.sha256(data).hexdigest()


def title_of(path: str, text: str | None) -> str:
    """題名はファイル名（Obsidian や NOTRIUM と同じ）。ファイル名が「無題」などのときだけ見出しを使う。"""
    name = NOTION_ID.sub("", PurePosixPath(path).stem)
    if GENERIC_NAME.match(name) and text:
        m = H1.search(strip_frontmatter(text))
        if m:
            return m.group(1).strip()
    return name


def is_private(text: str) -> bool:
    m = FRONTMATTER.match(text)
    return bool(m and PRIVATE_FLAG.search(m.group(1)))


def extract_links(text: str) -> list[tuple[str, str]]:
    """本文から手動リンクを取り出す。コードブロックとインラインコードの中は無視する。"""
    prose = INLINE_CODE.sub("", CODE_FENCE.sub("", text))
    links = [("markdown", m.group(1)) for m in MD_LINK.finditer(prose)]
    links += [("wiki", m.group(1)) for m in WIKI_LINK.finditer(prose)]
    return links


def resolve_link(src: str, kind: str, target: str, paths: set[str], by_stem: dict[str, list[str]]) -> list[str]:
    """リンク先の文字列を、Vault 内のメモのパスに解決する。曖昧なら候補をすべて返す。"""
    target = target.strip()
    if kind == "markdown":
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        target = unquote(target.split("#", 1)[0])
        if not target or URL_SCHEME.match(target):
            return []
        base = posixpath.dirname(src)
        candidate = posixpath.normpath(posixpath.join(base, target)) if not target.startswith("/") else target[1:]
        for c in (candidate, candidate + ".md"):
            if c in paths:
                return [c]
        return []
    # WikiLink
    name = target[:-3] if target.endswith(".md") else target
    if "/" in name:
        suffix = name.lstrip("/") + ".md"
        return sorted(p for p in paths if p == suffix or p.endswith("/" + suffix))
    return sorted(by_stem.get(name, []))


def scan(vault: Path, config: Config) -> list[Note]:
    notes: list[Note] = []
    for file in sorted(vault.rglob("*.md")):
        rel = file.relative_to(vault).as_posix()
        if any(part.startswith(".") for part in rel.split("/")):
            continue
        if matches(rel, config.vault.exclude):
            continue
        raw = file.read_bytes()
        body_bytes, block_error = split_managed(raw)
        try:
            text = body_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        note = Note(
            path=rel,
            title=title_of(rel, text),
            text=text,
            body_hash=content_hash(body_bytes, text),
            local_only=matches(rel, config.privacy.local_only) or (text is not None and is_private(text)),
            block_error=block_error,
            raw_links=extract_links(text) if text else [],
        )
        notes.append(note)

    paths = {n.path for n in notes}
    by_stem: dict[str, list[str]] = {}
    for p in paths:
        by_stem.setdefault(PurePosixPath(p).stem, []).append(p)
    for note in notes:
        resolved: list[str] = []
        for kind, target in note.raw_links:
            for dst in resolve_link(note.path, kind, target, paths, by_stem):
                if dst != note.path and dst not in resolved:
                    resolved.append(dst)
        note.links = resolved
    return notes
