import hashlib
import json
from pathlib import Path

import pytest

from nightlybrain.config import load_config
from nightlybrain.pipeline import plan_index, run_cycle
from nightlybrain.store import LockError, load_groups, load_records, lock


def _run(vault: Path, fake, **kwargs):
    return run_cycle(vault, load_config(vault), run=fake, **kwargs)


def test_first_run_builds_cards_links_and_groups(vault: Path, fake) -> None:
    result = _run(vault, fake)
    records = load_records(vault)
    assert result.cards_made == 7
    assert fake.calls == 2  # カード 1 回、関連付け 1 回
    assert records["Daily/2026-12-01.md"].card.kind == "log"
    related = {r.path for r in records["Rust/所有権.md"].related}
    assert related == {"Rust/borrowing.md"}
    groups = load_groups(vault)["groups"]
    assert sorted(len(g["members"]) for g in groups) == []  # min_size 3 に届くグループはない


def test_second_run_makes_no_codex_calls(vault: Path, fake) -> None:
    _run(vault, fake)
    calls = fake.calls
    result = _run(vault, fake)
    assert fake.calls == calls
    assert result.cards_made == 0 and result.pending == 0


def test_local_only_notes_are_never_sent(vault: Path, fake) -> None:
    _run(vault, fake)
    sent = "\n".join(fake.prompts)
    for secret in ("SECRET-BODY-7731", "秘密の題名", "FM-SECRET-4410", "frontmatter-private", "Private/"):
        assert secret not in sent
    stored = (vault / ".nightlybrain" / "notes.jsonl").read_text(encoding="utf-8")
    assert "Private/" not in stored and "frontmatter-private" not in stored


def test_changed_note_is_the_only_one_reprocessed(vault: Path, fake) -> None:
    _run(vault, fake)
    before = len(fake.prompts)
    (vault / "Algo/LIS.md").write_text("# LIS\nO(N log N) の解法も書いた。#dp #binarysearch\n", encoding="utf-8")
    _run(vault, fake)
    new_prompts = fake.prompts[before:]
    assert len(new_prompts) == 2
    assert new_prompts[0].count("<note id=") == 1 and "O(N log N)" in new_prompts[0]
    targets = new_prompts[1].split("<targets>\n")[1].split("\n</targets>")[0].split("\n")
    assert len(targets) == 1
    assert "binarysearch" in load_records(vault)["Algo/LIS.md"].card.concepts


def test_deleted_note_is_removed_everywhere(vault: Path, fake) -> None:
    _run(vault, fake)
    (vault / "Rust/borrowing.md").unlink()
    _run(vault, fake)
    records = load_records(vault)
    assert "Rust/borrowing.md" not in records
    assert all(r.path != "Rust/borrowing.md" for rec in records.values() for r in rec.related)


def test_renamed_note_keeps_its_card_without_codex(vault: Path, fake) -> None:
    _run(vault, fake)
    calls = fake.calls
    (vault / "Rust/borrowing.md").rename(vault / "Rust/借用.md")
    _run(vault, fake)
    assert fake.calls == calls
    records = load_records(vault)
    assert "Rust/借用.md" in records and "Rust/borrowing.md" not in records
    assert {r.path for r in records["Rust/所有権.md"].related} == {"Rust/借用.md"}


def test_invalid_related_ids_are_dropped(vault: Path, fake) -> None:
    log_path = "Daily/2026-12-01.md"
    log_id = "n" + hashlib.sha1(log_path.encode()).hexdigest()[:7]
    fake.extra_related = [{"id": "n0000000", "reason": "存在しない"}, {"id": log_id, "reason": "log は不可"}]
    _run(vault, fake)
    records = load_records(vault)
    for rec in records.values():
        for rel in rec.related:
            assert rel.path in records
            assert rel.path != log_path  # log は関連先にしない


def test_max_calls_defers_remaining_work(vault: Path, fake) -> None:
    result = _run(vault, fake, max_calls=1)
    assert result.deferred and fake.calls == 1 and result.pending > 0
    result = _run(vault, fake)
    assert not result.deferred and result.pending == 0


def test_history_is_recorded(vault: Path, fake) -> None:
    result = _run(vault, fake)
    data = json.loads((vault / ".nightlybrain" / "history" / f"{result.run_id}.json").read_text(encoding="utf-8"))
    assert data["cards_made"] == 7 and len(data["calls"]) == 2


def test_quick_reruns_keep_every_history(vault: Path, fake) -> None:
    ids = [_run(vault, fake).run_id for _ in range(3)]
    assert len(set(ids)) == 3
    assert len(list((vault / ".nightlybrain" / "history").glob("*.json"))) == 3


def test_plan_does_not_write(vault: Path, fake) -> None:
    _run(vault, fake)
    (vault / "Rust/borrowing.md").unlink()
    before = (vault / ".nightlybrain" / "notes.jsonl").read_text(encoding="utf-8")
    plan = plan_index(vault, load_config(vault))
    assert plan.removed == ["Rust/borrowing.md"]
    assert (vault / ".nightlybrain" / "notes.jsonl").read_text(encoding="utf-8") == before


def test_lock_prevents_concurrent_runs(vault: Path, fake) -> None:
    with lock(vault):
        with pytest.raises(LockError):
            _run(vault, fake)
    _run(vault, fake)  # ロックが外れれば実行できる


def test_stale_lock_is_removed(vault: Path, fake) -> None:
    (vault / ".nightlybrain" / "lock").write_text("999999999 test-host", encoding="utf-8")
    _run(vault, fake)
    assert not (vault / ".nightlybrain" / "lock").exists()


def test_notes_file_is_sorted_and_readable(vault: Path, fake) -> None:
    _run(vault, fake)
    lines = (vault / ".nightlybrain" / "notes.jsonl").read_text(encoding="utf-8").splitlines()
    paths = [json.loads(line)["path"] for line in lines]
    assert paths == sorted(paths)
    assert "所有権" in lines[paths.index("Rust/所有権.md")]  # ensure_ascii=False で人が読める


def test_unchanged_rerun_has_no_changes_or_events(vault: Path, fake) -> None:
    _run(vault, fake)
    result = _run(vault, fake)
    assert result.events == []
    assert result.changes == {"added": [], "changed": [], "removed": [], "renamed": {}}


def test_new_note_produces_link_and_group_events(vault: Path, fake) -> None:
    _run(vault, fake)
    (vault / "Rust/lifetimes.md").write_text("# Lifetimes\n参照の有効期間。#rust #ownership\n", encoding="utf-8")
    result = _run(vault, fake)
    assert result.changes["added"] == ["Rust/lifetimes.md"]
    links = {(e["a"], e["b"]) for e in result.events if e["type"] == "LINK_ADDED"}
    assert links == {("Rust/lifetimes.md", "Rust/所有権.md"), ("Rust/borrowing.md", "Rust/lifetimes.md")}
    created = [e for e in result.events if e["type"] == "CREATED"]
    assert len(created) == 1 and created[0]["size"] == 3
    group_id = created[0]["group"]
    # 何も変わらなければ、次の実行でも ID は同じ
    before = load_groups(vault)
    _run(vault, fake)
    after = load_groups(vault)
    assert [g["id"] for g in after["groups"]] == [group_id]
    assert after["next_id"] == int(group_id[1:]) + 1
    assert after["graph_hash"] == before["graph_hash"]


def test_rename_is_not_reported_as_link_change(vault: Path, fake) -> None:
    _run(vault, fake)
    (vault / "Rust/borrowing.md").rename(vault / "Rust/借用.md")
    result = _run(vault, fake)
    assert result.changes["renamed"] == {"Rust/borrowing.md": "Rust/借用.md"}
    assert result.events == []


def test_deleted_note_links_are_not_listed_separately(vault: Path, fake) -> None:
    _run(vault, fake)
    (vault / "Rust/borrowing.md").unlink()
    result = _run(vault, fake)
    assert result.changes["removed"] == ["Rust/borrowing.md"]
    assert [e for e in result.events if e["type"].startswith("LINK_")] == []
