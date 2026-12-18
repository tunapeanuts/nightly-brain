"""グループの命名、整理ノート、呼び出し回数の上限（Phase 3）。"""

from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from nightlybrain.ai import NAME_MAX_CHARS, AIResult, Card, CatalogEntry, GroupBrief, name_groups
from nightlybrain.analyze import Group
from nightlybrain.config import load_config
from nightlybrain.pipeline import plan_index, run_cycle
from nightlybrain.report import GROUPS_INDEX, render_group
from nightlybrain.store import NoteRecord, load_groups

RUST_NOTES = {
    "Rust/lifetimes.md": "# Lifetimes\n参照の有効期間。#rust #ownership\n",
    "Rust/move.md": "# ムーブ\n値の所有権が移る。#rust #ownership\n",
    "Rust/clone.md": "# Clone\n値を複製して所有権を保つ。#rust #ownership\n",
}


def _run(vault: Path, fake, **kwargs):
    return run_cycle(vault, load_config(vault), run=fake, **kwargs)


def _add(vault: Path, *paths: str) -> None:
    for p in paths:
        (vault / p).write_text(RUST_NOTES[p], encoding="utf-8")


def _groups_dir(vault: Path) -> Path:
    return vault / "_NightlyBrain" / "groups"


def test_new_group_is_named_once(vault: Path, fake) -> None:
    _add(vault, "Rust/lifetimes.md")
    result = _run(vault, fake)
    assert result.named == 1 and result.unnamed == 0
    group = load_groups(vault)["groups"][0]
    assert group["name"] == f"名前-{group['id']}" and group["summary"] == f"{group['id']} の要約"
    created = next(e for e in result.events if e["type"] == "CREATED")
    assert created["name"] == group["name"] and created["summary"] == group["summary"]
    naming = [p for p in fake.prompts if "<group id=" in p]
    assert len(naming) == 1 and "所有権 の要約" in naming[0]  # メンバーのカードを見せている

    calls = fake.calls
    again = _run(vault, fake)
    assert fake.calls == calls and again.named == 0  # 変わっていなければ付け直さない


def test_group_is_renamed_after_a_big_change(vault: Path, fake) -> None:
    _add(vault, "Rust/lifetimes.md")
    _run(vault, fake)
    before = load_groups(vault)["groups"][0]
    _add(vault, "Rust/move.md", "Rust/clone.md")  # 3 件 → 5 件。Jaccard 係数 0.6 < 0.7
    fake.name_prefix = "新しい名前-"
    result = _run(vault, fake)
    after = load_groups(vault)["groups"][0]
    assert after["id"] == before["id"] and after["name"] == f"新しい名前-{after['id']}"
    updated = next(e for e in result.events if e["type"] == "UPDATED")
    assert updated["previous_name"] == before["name"] and updated["name"] == after["name"]


def test_small_change_keeps_the_name(vault: Path, fake) -> None:
    _add(vault, "Rust/lifetimes.md", "Rust/move.md", "Rust/clone.md")
    _run(vault, fake)
    name = load_groups(vault)["groups"][0]["name"]
    (vault / "Rust/borrow-checker.md").write_text("# 借用チェッカー\n#rust #ownership\n", encoding="utf-8")
    fake.name_prefix = "別の名前-"
    _run(vault, fake)  # 5 件 → 6 件。Jaccard 係数 0.83
    assert load_groups(vault)["groups"][0]["name"] == name


@pytest.mark.parametrize("limit", [0, 1, 2, 3])
def test_budget_is_never_exceeded(vault: Path, fake, limit: int) -> None:
    _add(vault, "Rust/lifetimes.md")
    result = _run(vault, fake, max_calls=limit)
    assert fake.calls == len(result.calls) <= limit
    assert result.deferred == (limit < 3)  # カード 1 回、関連付け 1 回、命名 1 回


def test_deferred_naming_finishes_next_time(vault: Path, fake) -> None:
    _add(vault, "Rust/lifetimes.md")
    result = _run(vault, fake, max_calls=2)
    assert result.unnamed == 1 and result.pending == 0
    group = load_groups(vault)["groups"][0]
    assert group["named"] is None and group["name"] == "ownership / rust"  # 仮の名前
    assert plan_index(vault, load_config(vault)).name_calls == 1

    result = _run(vault, fake, max_calls=1)
    assert len(result.calls) == 1 and result.named == 1 and result.unnamed == 0
    assert load_groups(vault)["groups"][0]["named"] == "names-v1"


def test_local_only_notes_never_reach_naming(vault: Path, fake) -> None:
    _add(vault, "Rust/lifetimes.md")
    (vault / "Private/rust-secret.md").write_text("# 秘密\nSECRET-RUST-9911 #rust #ownership\n", encoding="utf-8")
    _run(vault, fake)
    sent = "\n".join(fake.prompts)
    assert "SECRET-RUST-9911" not in sent and "rust-secret" not in sent
    for path in _groups_dir(vault).rglob("*.md"):
        assert "rust-secret" not in path.read_text(encoding="utf-8")


def test_group_notes_follow_the_groups(vault: Path, fake) -> None:
    _add(vault, "Rust/lifetimes.md")
    _run(vault, fake)
    gid = load_groups(vault)["groups"][0]["id"]
    note = _groups_dir(vault) / f"{gid} 名前-{gid}.md"
    text = note.read_text(encoding="utf-8")
    assert text.startswith(f"# 名前-{gid}\n\n{gid} の要約")
    assert "[所有権](../../Rust/所有権.md)" in text
    index = (_groups_dir(vault) / GROUPS_INDEX).read_text(encoding="utf-8")
    assert f"({gid}%20名前-{gid}.md)" in index

    own = _groups_dir(vault) / "自分のメモ.md"
    own.write_text("利用者が置いたファイル\n", encoding="utf-8")
    _add(vault, "Rust/move.md", "Rust/clone.md")
    fake.name_prefix = "改名-"
    _run(vault, fake)
    assert not note.exists()
    assert (_groups_dir(vault) / f"{gid} 改名-{gid}.md").exists()
    assert own.exists()  # 整理ノートの形でないファイルは消さない


def _brief(gid: str) -> GroupBrief:
    card = Card("topic", "要約", ["rust"], "cards-v2", "m")
    return GroupBrief(gid, 3, ["rust"], [CatalogEntry("a.md", "A", card)])


def test_name_groups_validates_the_output() -> None:
    def run(prompt: str, schema: dict) -> AIResult:
        return AIResult(
            {
                "groups": [
                    {"id": "g001", "name": "名" * 100 + "\x1b[31m", "summary": "要約\n2 行目"},
                    {"id": "g999", "name": "頼んでいない", "summary": ""},
                    {"id": "g002", "name": "  ", "summary": "名前が空"},
                ]
            },
            0.0,
            {},
        )

    names, record = name_groups([_brief("g001"), _brief("g002")], ["既存の名前"], run)
    assert list(names) == ["g001"] and record.error is None
    name, summary = names["g001"]
    assert len(name) == NAME_MAX_CHARS and "\x1b" not in name and summary == "要約 2 行目"


def test_group_note_neutralizes_codex_text() -> None:
    card = Card("topic", "<script>alert(1)</script>", ["x"], "cards-v2", "m")
    records = {"a.md": NoteRecord("a.md", "h", card)}
    group = Group("g001", "[罠](javascript:alert(1))", "a.md", ["a.md"], "![x](http://example.com/a.png)", "names-v1")
    html = MarkdownIt("commonmark").render(render_group(group, records))
    assert "<script" not in html and "<img" not in html and 'href="javascript' not in html
    assert html.count("<a ") == 1  # メモへのリンクだけ
