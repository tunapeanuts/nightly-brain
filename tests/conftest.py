"""テスト用の架空の Vault と、codex の偽物。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from nightlybrain.ai import AIResult
from nightlybrain.config import render_default_config
from nightlybrain.lang import set_language
from nightlybrain.store import init_state

HOST = "test-host"


@pytest.fixture(autouse=True)
def japanese():
    """言語はモジュールの変数なので、テストごとに既定（日本語）に戻す。"""
    set_language("ja")
    yield
    set_language("ja")


NOTES = {
    "Rust/所有権.md": "# 所有権\nRust の値には所有者が 1 つだけある。#rust #ownership\n",
    "Rust/borrowing.md": "# Borrowing\nReferences borrow a value without taking ownership. #rust #ownership\n",
    "Security/SQLインジェクション.md": "# SQLi\n文字列連結で SQL を組み立てると危険。#sqli #security\n",
    "Security/TryHackMe SQLi.md": "# THM\nUNION ベースの SQLi で列挙した。#sqli #security\n",
    "Algo/ナップサック.md": "# ナップサック\ndp[i][w] で価値の最大値を求める。#dp #algorithm\n",
    "Algo/LIS.md": "# LIS\nLongest increasing subsequence with DP. #dp #algorithm\n",
    "Daily/2026-12-01.md": "#  \n\n- LOG Rust の所有権を復習した。#rust\n- 夜に SQLi の部屋を解いた。#sqli\n",
    "empty.md": "# 空\n",
    "_Configs/template.md": "# テンプレート\nこれはテンプレートなので対象外になるはず。#template\n",
    ".obsidian/hidden.md": "# 隠しファイル\n対象外になるはずのメモ。#hidden\n",
    "Private/secret.md": "# 秘密の題名\nこの本文は絶対に送ってはいけない SECRET-BODY-7731 #secret\n",
    "Notes/frontmatter-private.md": (
        "---\nnightlybrain: private\n---\n# 私的\nFM-SECRET-4410 も送ってはいけない。#secret\n"
    ),
}


def write_vault(root: Path, notes: dict[str, str] = NOTES) -> Path:
    for rel, text in notes.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    config = render_default_config(HOST).replace("local_only: []", 'local_only: ["Private/**"]')
    init_state(root, config)
    return root


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("nightlybrain.config.current_host", lambda: HOST)
    monkeypatch.setattr("nightlybrain.store.current_host", lambda: HOST)
    monkeypatch.setattr("nightlybrain.cli.current_host", lambda: HOST)
    return write_vault(tmp_path / "vault")


NOTE_BLOCK = re.compile(r'<note id="([^"]+)">\n題名: ([^\n]*)\nフォルダ: [^\n]*\n\n(.*?)\n</note>', re.S)
GROUP_BLOCK = re.compile(r'<group id="(g\d+)">')
CANDIDATE_BLOCK = re.compile(r'<candidate id="(c\d+)">\n(.*?)\n</candidate>', re.S)
SOURCE_BLOCK = re.compile(
    r"<(?:bridge|old)>\n題名: [^\n]*\n(?:最後に変わった日: [^\n]*\n)?\n(.*?)\n</(?:bridge|old)>", re.S
)
GROUP_IN_CANDIDATE = re.compile(r"<group>\n(.*?)\n</group>", re.S)
GROUP_FULL = re.compile(r'<group id="(g\d+)">\n(.*?)\n</group>', re.S)
GROUP_NOTE = re.compile(r'<note id="(n\d+)">\n題名: [^\n]*\n(.*?)\n</note>', re.S)
FINDING_BLOCK = re.compile(r'<finding id="(s\d+)">\n(.*?)\n</finding>', re.S)
PAIR_BLOCK = re.compile(r'<pair id="(p\d+)">\n(.*?)\n</pair>', re.S)
CATALOG_LINE = re.compile(r"^(n[0-9a-f]+) \| (\w+) \| ([^|]*) \| ([^|]*) \| (.*)$", re.M)


class FakeCodex:
    """codex の偽物。カードは本文のハッシュタグから作り、関連先は概念が重なるメモを選ぶ。
    グループには name_prefix + ID の名前を付ける。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.extra_related: list[dict] = []  # 関連付けの結果に混ぜる不正な項目
        self.name_prefix = "名前-"  # 命名の結果
        self.keep = True  # 発見の候補を残すか
        self.quote: str | None = None  # 発見の引用（None なら、引用元の本文の 1 行目をそのまま使う）
        self.via: list[str] | None = None  # 橋渡しのつながる先（None なら、各グループの最初のメモ）
        self.override: dict = {}  # 欠けたつながりと類推の答えに上書きする項目
        self.story_text: str | None = None  # 発見の文章（None なら、題名と引用から作る）

    @property
    def calls(self) -> int:
        return len(self.prompts)

    def __call__(self, prompt: str, schema: dict) -> AIResult:
        self.prompts.append(prompt)
        usage = {"input_tokens": len(prompt), "output_tokens": 10}
        if "cards" in schema["properties"]:
            cards = []
            for nid, title, body in NOTE_BLOCK.findall(prompt):
                concepts = sorted(set(re.findall(r"#(\w+)", body))) or ["misc"]
                kind = "log" if "LOG" in body else "topic"
                cards.append({"id": nid, "kind": kind, "summary": f"{title} の要約", "concepts": concepts})
            return AIResult({"cards": cards}, 0.0, usage)
        if "groups" in schema["properties"]:
            groups = [
                {"id": gid, "name": f"{self.name_prefix}{gid}", "summary": f"{gid} の要約"}
                for gid in GROUP_BLOCK.findall(prompt)
            ]
            return AIResult({"groups": groups}, 0.0, usage)
        if "stories" in schema["properties"]:
            return AIResult({"stories": self._stories(prompt)}, 0.0, usage)
        if "gaps" in schema["properties"] or "analogies" in schema["properties"]:
            return AIResult(self._pairs(prompt, schema), 0.0, usage)
        if "items" in schema["properties"]:
            items = []
            for cid, block in CANDIDATE_BLOCK.findall(prompt):
                source = SOURCE_BLOCK.search(block).group(1)
                line = next(x.strip() for x in source.splitlines() if len(x.strip()) >= 6)
                quote = self.quote if self.quote is not None else line
                item = {"id": cid, "keep": self.keep, "fact": f"{cid} の事実", "quote": quote, "idea": "推測"}
                if "via" in schema["properties"]["items"]["items"]["properties"]:
                    firsts = [re.search(r"^- (m\d+) ", g, re.M).group(1) for g in GROUP_IN_CANDIDATE.findall(block)]
                    item["via"] = self.via if self.via is not None else firsts
                items.append(item)
            return AIResult({"items": items}, 0.0, usage)
        catalog = {m[0]: (m[1], set(m[4].split(", "))) for m in CATALOG_LINE.findall(prompt)}
        section = re.search(r"<targets>\n(.*?)\n</targets>", prompt, re.S).group(1)
        targets = re.findall(r'<target id="([^"]+)"', section)
        links = []
        for t in targets:
            related = [
                {"id": other, "reason": "概念が共通"}
                for other, (kind, concepts) in sorted(catalog.items())
                if other != t and kind == "topic" and concepts & catalog[t][1]
            ]
            links.append({"id": t, "related": related + self.extra_related})
        return AIResult({"links": links}, 0.0, usage)

    def _stories(self, prompt: str) -> list[dict]:
        """発見ごとに、最初に出てくる題名と引用を使った文章を書く。story_text があれば、それを使う。"""
        stories = []
        for sid, block in FINDING_BLOCK.findall(prompt):
            title = re.search(r"『([^』]+)』", block).group(1)
            quote = re.search(r"^引用: 「(.*)」（『", block, re.M).group(1)
            text = self.story_text or f"最近の『{title}』には「{quote}」とありました。"
            stories.append({"id": sid, "text": text})
        return stories

    def _answer(self, first: dict[str, tuple[str, str]], a: str, b: str) -> dict:
        (na, ta), (nb, tb) = first[a], first[b]
        quote = {
            n: next(x for x in t.splitlines() if not x.startswith("#") and len(x) >= 10)
            for n, t in ((na, ta), (nb, tb))
        }
        answer = {"note_a": na, "note_b": nb, "fact": f"{a} と {b} の事実", "quote_a": quote[na], "quote_b": quote[nb]}
        return {**answer, "idea": "推測", **self.override}

    def _pairs(self, prompt: str, schema: dict) -> dict:
        """欠けたつながりは最初の組を、類推は各組を選ぶ。証拠は各グループの最初のメモ。"""
        first = {gid: GROUP_NOTE.findall(block)[0] for gid, block in GROUP_FULL.findall(prompt)}
        if not self.keep:
            return {"gaps": []} if "gaps" in schema["properties"] else {"analogies": []}
        if "gaps" in schema["properties"]:
            a, b = re.search(r"<pairs>\n(\S+) (\S+)（", prompt).groups()
            return {"gaps": [{"a": a, "b": b, **self._answer(first, a, b)}]}
        answers = []
        for pid, block in PAIR_BLOCK.findall(prompt):
            a, b = [gid for gid, _ in GROUP_FULL.findall(block)]
            answers.append({"pair": pid, "structure": "同じ構造", **self._answer(first, a, b)})
        return {"analogies": answers}


@pytest.fixture
def fake() -> FakeCodex:
    return FakeCodex()
