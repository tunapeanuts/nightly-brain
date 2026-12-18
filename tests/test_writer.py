"""メモへのリンクの書き込み（Phase 4）。管理領域の外が 1 バイトも変わらないことを確かめる。"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nightlybrain import cli
from nightlybrain.config import load_config
from nightlybrain.pipeline import plan_index, run_cycle
from nightlybrain.store import NoteRecord, load_records, pair, save_records, save_rejected
from nightlybrain.vault import MANAGED_END, MANAGED_START, scan, split_managed
from nightlybrain.writer import apply_block, plan_links, wiki_names, write_links

BLOCK = MANAGED_START + b"\n## Related Notes\n\n- [A](A.md)\n\n" + MANAGED_END
BLOCK2 = MANAGED_START + b"\n## Related Notes\n\n- [B](B.md)\n- [C](C.md)\n\n" + MANAGED_END

ORIGINALS = [
    "# メモ\n本文です。\n".encode(),
    "# メモ\n末尾に改行がない".encode(),
    "# メモ\n本文\n\n\n".encode(),
    "﻿# BOM つき\n本文\n".encode(),
    b"---\ntags: [a]\n---\n# frontmatter\n",
    "# CRLF\r\n本文\r\n".encode(),
    "# コードで終わる\n```rust\nfn main() {}\n```".encode(),
    "行末の空白   \n\t".encode(),
    b"",
]


@pytest.mark.parametrize("original", ORIGINALS)
def test_add_update_remove_never_touch_bytes_outside(original: bytes) -> None:
    added = apply_block(original, BLOCK)
    assert added.startswith(original)
    assert split_managed(added) == (original, None)
    updated = apply_block(added, BLOCK2)
    assert updated.startswith(original) and BLOCK2 in updated
    assert split_managed(updated) == (original, None)
    assert apply_block(updated, BLOCK2) == updated  # 同じ内容なら変わらない
    assert apply_block(updated, None) == original


@pytest.mark.parametrize("original", [o for o in ORIGINALS if o])  # 後ろが空なら、末尾の管理領域と同じ扱い
def test_block_moved_by_the_user_is_updated_in_place(original: bytes) -> None:
    head, tail = "# 前\n".encode(), original
    moved = head + BLOCK + b"\n" + tail
    updated = apply_block(moved, BLOCK2)
    assert updated == head + BLOCK2 + b"\n" + tail
    assert apply_block(updated, None) == head + tail


def test_crlf_files_get_crlf_blocks(vault: Path, fake) -> None:
    _enable(vault)
    note = vault / "Rust/所有権.md"
    note.write_bytes("# 所有権\r\nRust の値には所有者が 1 つだけある。#rust #ownership\r\n".encode())
    run_cycle(vault, load_config(vault), run=fake)
    raw = note.read_bytes()
    assert MANAGED_START in raw and b"\n" not in raw.replace(b"\r\n", b"")


def _enable(vault: Path, extra: str = "") -> None:
    config = vault / ".nightlybrain" / "config.yaml"
    text = config.read_text(encoding="utf-8").replace("enabled: false", "enabled: true")
    config.write_text(text + extra, encoding="utf-8")


def _files(vault: Path) -> dict[str, bytes]:
    return {
        p.relative_to(vault).as_posix(): p.read_bytes()
        for p in sorted(vault.rglob("*.md"))
        if not p.relative_to(vault).as_posix().startswith(("_NightlyBrain/", ".nightlybrain/"))
    }


def test_links_are_written_only_inside_the_block(vault: Path, fake) -> None:
    before = _files(vault)
    _enable(vault)
    result = run_cycle(vault, load_config(vault), run=fake)
    after = _files(vault)
    changed = {p for p in after if after[p] != before[p]}
    assert changed == {
        "Rust/所有権.md",
        "Rust/borrowing.md",
        "Security/SQLインジェクション.md",
        "Security/TryHackMe SQLi.md",
        "Algo/ナップサック.md",
        "Algo/LIS.md",
        "Daily/2026-12-01.md",
    }
    for p in changed:
        assert after[p].startswith(before[p]) and split_managed(after[p]) == (before[p], None)
    assert {w["action"] for w in result.link_writes} == {"added"}

    own = (vault / "Rust/所有権.md").read_text(encoding="utf-8")
    assert "- [borrowing](borrowing.md) — 概念が共通" in own
    assert "2026-12-01" not in own  # 日誌は関連先にしない
    daily = (vault / "Daily/2026-12-01.md").read_text(encoding="utf-8")
    assert "[所有権](../Rust/%E6" not in daily and "[所有権](../Rust/所有権.md)" in daily
    assert "[TryHackMe SQLi](../Security/TryHackMe%20SQLi.md)" in daily


def test_second_run_neither_calls_codex_nor_writes(vault: Path, fake) -> None:
    _enable(vault)
    run_cycle(vault, load_config(vault), run=fake)
    calls, files = fake.calls, _files(vault)
    result = run_cycle(vault, load_config(vault), run=fake)
    assert fake.calls == calls and result.link_writes == [] and _files(vault) == files


def test_private_and_unreadable_notes_are_untouched(vault: Path, fake) -> None:
    (vault / "Algo/latin1.md").write_bytes("# DP\n\xe9t\xe9 #dp #algorithm\n".encode("latin-1"))
    _enable(vault)
    before = _files(vault)
    run_cycle(vault, load_config(vault), run=fake)
    after = _files(vault)
    for p in ("Private/secret.md", "Notes/frontmatter-private.md", "Algo/latin1.md", "empty.md"):
        assert after[p] == before[p]


def test_manual_links_are_kept_and_not_duplicated(vault: Path, fake) -> None:
    note = vault / "Rust/所有権.md"
    note.write_text("# 所有権\n詳しくは [[borrowing]] を見る。#rust #ownership\n", encoding="utf-8")
    _enable(vault)
    run_cycle(vault, load_config(vault), run=fake)
    text = note.read_text(encoding="utf-8")
    assert "[[borrowing]]" in text and "(borrowing.md)" not in text
    assert MANAGED_START.decode() not in text  # 書くリンクが残らなければ、管理領域も作らない


def test_rejected_pair_disappears_from_both_notes(vault: Path, fake) -> None:
    _enable(vault)
    run_cycle(vault, load_config(vault), run=fake)
    save_rejected(vault, {pair("Algo/LIS.md", "Algo/ナップサック.md")})
    result = run_cycle(vault, load_config(vault), run=fake)
    assert {w["action"] for w in result.link_writes} == {"removed"}
    for p in ("Algo/LIS.md", "Algo/ナップサック.md"):
        assert MANAGED_START not in (vault / p).read_bytes()
    assert all(r.path != "Algo/LIS.md" for r in load_records(vault)["Algo/ナップサック.md"].related)


def test_file_changed_after_planning_is_skipped(vault: Path, fake) -> None:
    run_cycle(vault, load_config(vault), run=fake)
    config = load_config(vault)
    plan = plan_index(vault, config)
    writes, _ = plan_links(vault, plan.notes, plan.records, set())
    target = vault / writes[0].path
    target.write_text(target.read_text(encoding="utf-8") + "書き足した\n", encoding="utf-8")
    done, skips = write_links(vault, writes)
    assert [s.path for s in skips] == [writes[0].path]
    assert target.read_text(encoding="utf-8").endswith("書き足した\n")
    assert MANAGED_START not in target.read_bytes()
    assert len(done) == len(writes) - 1


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("# 所有権\n<<<<<<< HEAD\nA\n=======\nB\n>>>>>>> other\n#rust #ownership\n", "コンフリクト"),
        ("# 所有権\n#rust #ownership\n" + MANAGED_START.decode() + "\n", "管理マーカー"),
    ],
)
def test_risky_files_are_skipped(vault: Path, fake, content: str, reason: str) -> None:
    _enable(vault)
    run_cycle(vault, load_config(vault), run=fake)
    note = vault / "Rust/所有権.md"
    # 本文を変えずに、危ない形を作る（カードは前回のまま）
    record = load_records(vault)["Rust/所有権.md"]
    note.write_text(content, encoding="utf-8")
    records = load_records(vault)
    fixed = scan(vault, load_config(vault))
    hashes = {n.path: n.body_hash for n in fixed}
    records["Rust/所有権.md"] = NoteRecord(
        record.path, hashes["Rust/所有権.md"], record.card, record.related, record.links_prompt
    )
    save_records(vault, records)
    result = run_cycle(vault, load_config(vault), run=fake)
    assert note.read_text(encoding="utf-8") == content
    assert any(s.path == "Rust/所有権.md" and reason in s.reason for s in result.link_skips)


def test_remove_restores_every_note(vault: Path, fake) -> None:
    before = _files(vault)
    _enable(vault)
    run_cycle(vault, load_config(vault), run=fake)
    result = CliRunner().invoke(cli.app, ["links", "--vault", str(vault), "--remove", "--yes"])
    assert result.exit_code == 0, result.output
    assert _files(vault) == before


def test_links_preview_writes_nothing(vault: Path, fake) -> None:
    run_cycle(vault, load_config(vault), run=fake)
    before = _files(vault)
    result = CliRunner().invoke(cli.app, ["links", "--vault", str(vault)])
    assert result.exit_code == 0 and "追加 7 件" in result.output and "+## 関連メモ" in result.output
    assert _files(vault) == before


def test_wikilink_format_uses_shortest_unique_path(vault: Path, fake) -> None:
    (vault / "Other").mkdir()
    (vault / "Other/LIS.md").write_text("# 別の LIS\n無関係なメモ。#unrelated\n", encoding="utf-8")
    _enable(vault)
    config = vault / ".nightlybrain" / "config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace('format: "markdown"', 'format: "wikilink"'), "utf-8")
    run_cycle(vault, load_config(vault), run=fake)
    text = (vault / "Algo/ナップサック.md").read_text(encoding="utf-8")
    assert "- [[Algo/LIS]]" in text
    assert "- [[ナップサック]]" in (vault / "Algo/LIS.md").read_text(encoding="utf-8")


def test_heading_can_be_changed(vault: Path, fake) -> None:
    _enable(vault)
    run_cycle(vault, load_config(vault), run=fake)
    note = vault / "Algo/LIS.md"
    assert "\n## 関連メモ\n" in note.read_text(encoding="utf-8")
    config = vault / ".nightlybrain" / "config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace('heading: "関連メモ"', 'heading: "Related"'), "utf-8")
    run_cycle(vault, load_config(vault), run=fake)
    text = note.read_text(encoding="utf-8")
    assert "\n## Related\n" in text and "関連メモ" not in text and text.count(MANAGED_START.decode()) == 1


@pytest.mark.parametrize("heading", ["", "# 見出し", "二行\nの見出し", "あ" * 41])
def test_bad_heading_is_rejected(vault: Path, heading: str) -> None:
    config = vault / ".nightlybrain" / "config.yaml"
    text = config.read_text(encoding="utf-8").replace('heading: "関連メモ"', f"heading: {json.dumps(heading)}")
    config.write_text(text, "utf-8")
    with pytest.raises(ValueError):
        load_config(vault)


def test_wiki_names() -> None:
    names = wiki_names(["a/x.md", "b/x.md", "c/y.md", "d/a/x.md"])
    assert names == {"a/x.md": "a/x", "b/x.md": "b/x", "c/y.md": "y", "d/a/x.md": "d/a/x"}


def test_cli_reject_by_file_name(vault: Path, fake) -> None:
    result = CliRunner().invoke(cli.app, ["reject", "LIS", "ナップサック", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    data = json.loads((vault / ".nightlybrain" / "rejected.json").read_text(encoding="utf-8"))
    assert data["pairs"] == [["Algo/LIS.md", "Algo/ナップサック.md"]]
    result = CliRunner().invoke(cli.app, ["reject", "LIS", "ナップサック", "--undo", "--vault", str(vault)])
    data = json.loads((vault / ".nightlybrain" / "rejected.json").read_text(encoding="utf-8"))
    assert data["pairs"] == []
