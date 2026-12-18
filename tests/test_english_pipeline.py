"""英語（language: en）での、pipeline、schedule、store、vault、writer が書く文。

ログ、Vault の git へのコミット、メモの管理領域、リンクを書き込まなかった理由、エラーに、日本語が混ざらないことを
確かめる。メモも AI（の偽物）の答えも英語にするので、日本語が出てきたら、それはプログラムの文。
"""

import json
import re
import subprocess
from datetime import datetime, time
from pathlib import Path

import pytest
from conftest import HOST, FakeCodex

from nightlybrain import schedule
from nightlybrain.ai import AIError, AIResult, Related
from nightlybrain.config import load_config, render_default_config
from nightlybrain.lang import set_language
from nightlybrain.pipeline import run_cycle
from nightlybrain.schedule import ScheduleError, check_due, render_script, render_task
from nightlybrain.store import LockError, init_state, lock
from nightlybrain.vault import MANAGED_END, MANAGED_START, split_managed
from nightlybrain.writer import render_block

JA = re.compile(r"[ぁ-んァ-ヶ一-龠]")

NOTES = {
    "Rust/Ownership.md": "# Ownership\nEvery value in Rust has exactly one owner. #rust #ownership\n",
    "Rust/Borrowing.md": "# Borrowing\nA reference borrows a value without taking ownership. #rust #ownership\n",
    "Rust/Lifetimes.md": "# Lifetimes\nThe compiler checks how long each reference stays valid. #rust #ownership\n",
    "Sec/SQL injection.md": "# SQL injection\nBuilding SQL by joining strings is dangerous. #sqli #security\n",
    "Sec/UNION attacks.md": "# UNION attacks\nListing columns with a UNION based injection. #sqli #security\n",
    "Sec/Placeholders.md": "# Placeholders\nStopping SQL injection with placeholders. #sqli #security\n",
    "Daily/2026-12-01.md": "# 2026-12-01\n\n- LOG reviewed ownership. #rust\n- solved an SQLi room. #sqli\n",
}


def _english(value):
    """偽物の AI の答え（日本語の決まり文句）を英語にする。"""
    if isinstance(value, dict):
        return {k: _english(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_english(v) for v in value]
    if not isinstance(value, str):
        return value
    for ja, en in (
        (" の要約", " in short"),
        ("概念が共通", "shares concepts"),
        (" の事実", " is what the notes say"),
        (" と ", " and "),
        ("同じ構造", "the same structure"),
        ("推測", "a guess"),
    ):
        value = value.replace(ja, en)
    return value


class EnglishFake(FakeCodex):
    def __init__(self) -> None:
        super().__init__()
        self.name_prefix = "Name-"

    def __call__(self, prompt: str, schema: dict) -> AIResult:
        result = super().__call__(prompt, schema)
        return AIResult(_english(result.output), result.seconds, result.usage)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _japanese(lines) -> list[str]:
    return [line for line in lines if JA.search(line)]


@pytest.fixture
def english_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for target in ("nightlybrain.config", "nightlybrain.store"):
        monkeypatch.setattr(f"{target}.current_host", lambda: HOST)
    root = tmp_path / "vault"
    for rel, text in NOTES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(root, "init", "--quiet")
    for key, value in (("user.name", "test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
        _git(root, "config", key, value)
    config = render_default_config(HOST, "en")
    head, tail = config.split("links:\n", 1)
    init_state(root, head + "links:\n" + tail.replace("  enabled: false", "  enabled: true", 1))
    return root


def test_a_run_logs_commits_and_writes_in_english(english_vault: Path) -> None:
    lines: list[str] = []
    before = (english_vault / "Rust/Ownership.md").read_bytes()
    result = run_cycle(english_vault, load_config(english_vault), command="sleep", run=EnglishFake(), log=lines.append)

    assert "Cards 1/1: 7/7 notes" in lines
    assert any(line.startswith("Linking 1/1: ") for line in lines)
    assert any(line.startswith("Naming 1/1: 2/2 groups") for line in lines)
    assert any(line.startswith("Writing links: ") for line in lines)
    assert not _japanese(lines), lines

    assert result.commit and result.commit_error is None
    assert not _japanese(_git(english_vault, "log", "-1", "--format=%B").splitlines())

    after = (english_vault / "Rust/Ownership.md").read_bytes()
    assert split_managed(after) == (before, None)  # 管理領域の外は変えない
    block = after[after.index(MANAGED_START) : after.index(MANAGED_END)].decode("utf-8")
    assert "## Related notes" in block and not _japanese(block.splitlines()), block


def test_skips_and_failures_are_recorded_in_english(english_vault: Path) -> None:
    (english_vault / "Rust/Broken.md").write_text(
        "# Broken\nOnly the start marker is left here. #rust #ownership\n" + MANAGED_START.decode() + "\n",
        encoding="utf-8",
    )
    (english_vault / "Rust/Conflict.md").write_text(
        "# Conflict\n<<<<<<< HEAD\nMoves transfer ownership of a value. #rust #ownership\n=======\n>>>>>>> other\n",
        encoding="utf-8",
    )
    result = run_cycle(english_vault, load_config(english_vault), run=EnglishFake(), commit=False)
    reasons = {x.path: x.reason for x in result.link_skips}
    assert reasons == {
        "Rust/Broken.md": "wrong number of managed-section markers",
        "Rust/Conflict.md": "has git conflict markers",
    }
    history = json.loads((english_vault / ".nightlybrain/history" / f"{result.run_id}.json").read_text("utf-8"))
    assert {x["path"]: x["reason"] for x in history["link_skips"]} == reasons

    def failing(prompt: str, schema: dict):
        raise AIError("rate limited")

    (english_vault / "Rust/Moves.md").write_text("# Moves\nA move transfers ownership. #rust\n", encoding="utf-8")
    lines: list[str] = []
    run_cycle(english_vault, load_config(english_vault), run=failing, commit=False, log=lines.append)
    assert lines == ["Cards 1/1: 0/1 note (failed: rate limited)", "Writing links: 0 notes written, 2 skipped"]


def test_lock_and_git_errors_in_english(english_vault: Path) -> None:
    hooks = english_vault.parent / "hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (hooks / "pre-commit").chmod(0o755)
    _git(english_vault, "config", "core.hooksPath", str(hooks))
    config = load_config(english_vault)

    with lock(english_vault):
        with pytest.raises(LockError, match=r"^Another run is in progress \("):
            run_cycle(english_vault, config, run=EnglishFake())
    result = run_cycle(english_vault, config, run=EnglishFake())
    assert result.commit is None and result.commit_error.startswith("git commit failed:")


def test_vault_and_writer_texts_in_english() -> None:
    set_language("en")
    assert split_managed(b"text\n" + MANAGED_END + b"\n" + MANAGED_START)[1] == (
        "managed-section markers are in the wrong order"
    )
    block = render_block("a.md", [Related("b.md", "same topic")], {"b.md": "B"}, "markdown", {}, "\n")
    assert block.splitlines()[1] == "## Related notes"


def test_schedule_texts_in_english(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    set_language("en")
    now, at = datetime(2026, 12, 18, 9, 0), time(3, 0)
    done = {"command": "sleep", "started": "2026-12-18T03:01:00", "calls": [], "halted": False}
    assert check_due([done], now, at, 10).reason == "Tonight's run is already done"
    failed = [
        {"command": "sleep", "started": f"2026-12-18T0{h}:01:00", "calls": [{"error": "x"}], "halted": True}
        for h in (3, 4, 5)
    ]
    assert check_due(failed, now, at, 10).reason == "AI calls failed 3 times; postponed to the next night"
    spent = [{**failed[0], "calls": [{"error": None}] * 9 + [{"error": "x"}]}]
    assert check_due(spent, now, at, 10).reason == "Reached the nightly limit on AI calls"

    script = tmp_path / ".nightlybrain" / "local" / "schedule.sh"
    xml = render_task(tmp_path, at, "conhost.exe", "Ubuntu", "me", script)
    text = render_script(tmp_path, "/usr/bin/python3", {"PATH": "/usr/bin"})
    assert not _japanese(xml.splitlines()) and not _japanese(text.splitlines())
    with pytest.raises(ScheduleError, match=r"^Cannot register a path that contains spaces"):
        render_task(tmp_path, at, "conhost.exe", "Ubuntu", "me", Path("/home/me/my vault/x.sh"))

    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(schedule, "_run", lambda *a: pytest.fail("呼んではいけない"))
    with pytest.raises(ScheduleError, match=r"only be registered from WSL"):
        schedule.enable(tmp_path, at)
