"""日記（log）と目次（index）のメモの関連付け。本文の抜粋を見せ、話題ごとに選ばせる。"""

from pathlib import Path

import pytest

from nightlybrain.ai import (
    LINK_EXCERPT_CHARS,
    LINKS_PROMPT_VERSION,
    LOG_LINKS_PROMPT_VERSION,
    AIResult,
    Card,
    CatalogEntry,
    excerpt,
    link_chunks,
    pick_links,
)
from nightlybrain.config import load_config
from nightlybrain.pipeline import plan_index, run_cycle
from nightlybrain.store import load_records, save_records
from nightlybrain.vault import Note, scan
from nightlybrain.writer import plan_links

DAILY = "Daily/2026-12-01.md"


def _run(vault: Path, fake, **kwargs):
    return run_cycle(vault, load_config(vault), run=fake, **kwargs)


def _link_prompts(fake) -> list[str]:
    return [p for p in fake.prompts if "<targets>" in p]


def test_log_body_is_shown_only_for_log_targets(vault: Path, fake) -> None:
    _run(vault, fake)
    (prompt,) = _link_prompts(fake)
    assert "夜に SQLi の部屋を解いた" in prompt  # 日記の本文
    assert "文字列連結で SQL を組み立てると危険" not in prompt  # topic の本文は送らない（一覧の要約だけ）
    records = load_records(vault)
    assert records[DAILY].links_prompt == LOG_LINKS_PROMPT_VERSION
    assert records["Rust/所有権.md"].links_prompt == LINKS_PROMPT_VERSION
    # 日記は、書かれている 2 つの話題（rust と sqli）の両方にリンクする
    related = {r.path for r in records[DAILY].related}
    assert {"Rust/所有権.md", "Security/SQLインジェクション.md"} <= related


def test_only_log_notes_are_relinked_after_the_prompt_changes(vault: Path, fake) -> None:
    _run(vault, fake)
    records = load_records(vault)
    records[DAILY].links_prompt = "links-v1"  # 本文を見ずに選んでいたころの記録
    save_records(vault, records)
    plan = plan_index(vault, load_config(vault))
    assert plan.to_link == [DAILY] and plan.to_card == [] and plan.link_calls == 1
    before = len(fake.prompts)
    result = _run(vault, fake)
    assert len(fake.prompts) == before + 1 and result.links_made == 1
    assert load_records(vault)[DAILY].links_prompt == LOG_LINKS_PROMPT_VERSION
    assert _run(vault, fake).calls == []


def _note(path: str, body: str) -> Note:
    return Note(path=path, title=path, text=body, body_hash="h")


def test_log_and_topic_targets_have_their_own_limits() -> None:
    topics = [CatalogEntry(f"t{i}.md", f"t{i}", Card("topic", "要約", ["x"], "cards-v2", "m")) for i in range(12)]
    log = CatalogEntry("log.md", "log", Card("log", "日記", ["x"], "cards-v2", "m"))
    catalog = [*topics, log]
    notes = {"log.md": _note("log.md", "今日は t0 と t1 をした。")}

    def run(prompt: str, schema: dict) -> AIResult:
        assert "今日は t0 と t1 をした。" in prompt
        ids = [line.split(" | ")[0] for line in prompt.split("<catalog>\n")[1].split("\n</catalog>")[0].split("\n")]
        everything = [{"id": i, "reason": "r"} for i in ids]
        return AIResult({"links": [{"id": i, "related": everything} for i in ids]}, 0.0, {})

    links, record = pick_links(["t0.md", "log.md"], catalog, run, 5, 8, notes)
    assert record.error is None
    assert len(links["t0.md"]) == 5 and len(links["log.md"]) == 8
    assert all(r.path.startswith("t") for r in links["log.md"])  # topic だけ


def test_private_log_is_never_shown() -> None:
    log = CatalogEntry("log.md", "log", Card("log", "日記", ["x"], "cards-v2", "m"))
    secret = Note(path="log.md", title="log", text="SECRET", body_hash="h", local_only=True)
    with pytest.raises(ValueError):
        pick_links(["log.md"], [log], lambda *_: pytest.fail("呼んではいけない"), 5, 8, {"log.md": secret})


def test_chunks_are_split_by_excerpt_length() -> None:
    notes = {f"log{i:02d}.md": _note(f"log{i:02d}.md", "あ" * 5000) for i in range(25)}  # 抜粋は約 3000 字
    kinds = {p: "log" for p in notes} | {f"t{i:03d}.md": "topic" for i in range(100)}
    targets = sorted(kinds)
    chunks = link_chunks(targets, kinds, notes)
    assert [p for c in chunks for p in c] == targets
    assert len(chunks) > 2
    for chunk in chunks:
        assert len(chunk) <= 60
        assert sum(len(excerpt(notes[p])) for p in chunk if p in notes) <= LINK_EXCERPT_CHARS


def test_writer_allows_more_links_for_logs(vault: Path, fake) -> None:
    _run(vault, fake)
    records = load_records(vault)
    writes, _ = plan_links(vault, scan(vault, load_config(vault)), records, set(), max_per_note=1, max_per_log=3)
    blocks = {w.path: w.after or "" for w in writes}
    assert blocks[DAILY].count("- [") == 3
    assert blocks["Rust/所有権.md"].count("- [") == 1
