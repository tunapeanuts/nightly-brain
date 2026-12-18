from pathlib import Path

import pytest

from nightlybrain.config import Config, matches
from nightlybrain.vault import MANAGED_END, MANAGED_START, extract_links, scan, split_managed, title_of


def test_scan_excludes_hidden_and_configured_paths(vault: Path) -> None:
    paths = {n.path for n in scan(vault, Config())}
    assert "_Configs/template.md" not in paths
    assert ".obsidian/hidden.md" not in paths
    assert "Rust/所有権.md" in paths


def test_local_only_by_pattern_and_frontmatter(vault: Path) -> None:
    config = Config.model_validate({"privacy": {"local_only": ["Private/**"]}})
    notes = {n.path: n for n in scan(vault, config)}
    assert notes["Private/secret.md"].local_only
    assert notes["Notes/frontmatter-private.md"].local_only
    assert not notes["Rust/所有権.md"].local_only
    assert not notes["Private/secret.md"].eligible


def test_short_notes_are_not_eligible(vault: Path) -> None:
    notes = {n.path: n for n in scan(vault, Config())}
    assert not notes["empty.md"].eligible


def test_title_prefers_file_name() -> None:
    assert title_of("a/BloomFilter.md", "# 一言でいうと\n本文") == "BloomFilter"
    assert title_of("a/Untitled 3.md", "# 本当の題名\n") == "本当の題名"
    assert title_of("a/2025-06-19.md", "#  \n\n- メモ") == "2025-06-19"


BLOCK = MANAGED_START + b"\n## Related Notes\n\n- [A](A.md)\n\n" + MANAGED_END


@pytest.mark.parametrize("original", ["# メモ\n本文です。\n".encode(), "# メモ\n末尾に改行なし".encode(), b""])
def test_block_at_the_end_includes_the_newline_before_it(original: bytes) -> None:
    assert split_managed(original + b"\n" + BLOCK + b"\n") == (original, None)


def test_block_in_the_middle_keeps_the_text_around_it() -> None:
    before, after = "# メモ\n前\n".encode(), "後ろに書き足した\n".encode()
    assert split_managed(before + BLOCK + b"\n" + after) == (before + after, None)


def test_broken_markers_are_reported() -> None:
    assert split_managed("本文\n".encode() + MANAGED_START + b"\n")[1] is not None
    assert split_managed(MANAGED_END + b"\n" + MANAGED_START)[1] is not None


def test_frontmatter_and_surrounding_space_do_not_change_the_hash(tmp_path: Path) -> None:
    from nightlybrain.config import load_config, render_default_config
    from nightlybrain.store import init_state

    init_state(tmp_path, render_default_config("h"))
    (tmp_path / "a.md").write_text("---\nupdated: 1\n---\n# A\n本文です。本文です。本文です。\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("---\nupdated: 2\n---\n\n# A\n本文です。本文です。本文です。", encoding="utf-8")
    a, b = scan(tmp_path, load_config(tmp_path))
    assert a.body_hash == b.body_hash


def test_extract_links_ignores_code() -> None:
    text = (
        "[A](a.md) [B](<b c.md>) [C](d%20e.md#見出し) [web](https://example.com) ![img](x.png)\n"
        "[[Wiki]] [[Wiki2|別名]] [[Wiki3#見出し]] ![[埋め込み]]\n"
        "`[[インライン]]`\n```\n[[コード]]\n```\n"
    )
    targets = [t for _, t in extract_links(text)]
    assert targets == ["a.md", "<b c.md>", "d%20e.md#見出し", "https://example.com",
                       "Wiki", "Wiki2", "Wiki3", "埋め込み"]  # fmt: skip


def test_links_are_resolved(tmp_path: Path) -> None:
    files = {
        "dir/src.md": "[rel](../other.md) [sp](sub/my%20note.md) [[other]] [[dup]] [[sub/my note]] [[none]]",
        "other.md": "x",
        "dir/sub/my note.md": "x",
        "a/dup.md": "x",
        "b/dup.md": "x",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    notes = {n.path: n for n in scan(tmp_path, Config())}
    assert notes["dir/src.md"].links == ["other.md", "dir/sub/my note.md", "a/dup.md", "b/dup.md"]


def test_matches() -> None:
    assert matches("Private/a/b.md", ["Private/**"])
    assert matches("Private/b.md", ["Private/"])
    assert not matches("Public/b.md", ["Private/**"])
