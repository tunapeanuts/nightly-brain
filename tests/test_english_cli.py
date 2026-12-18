"""cli.py が自分で書く文が、language: en の Vault では英語で出ることを確かめる。

確かめるのは cli.py の文だけ。ほかのモジュールの文（pipeline の進み具合、discord や schedule の理由など）と、
AI の答えを通した一晩の全体は test_english_e2e.py で確かめる。そのため、ここでは AI を呼ぶ処理（run_cycle）や
Task Scheduler を差し替え、記録（グループ、発見、実行の記録）は英語の架空のデータを直接置く。
メモの題名やパスも英語にして、出力に日本語が 1 文字でもあれば、cli.py の訳し漏れとみなす。
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import HOST
from typer.testing import CliRunner

from nightlybrain import cli, discord
from nightlybrain.ai import CallRecord
from nightlybrain.config import render_default_config
from nightlybrain.lang import set_language
from nightlybrain.pipeline import CycleResult
from nightlybrain.store import init_state, save_discoveries, save_groups, save_history

JA = re.compile(r"[ぁ-んァ-ヶ一-龠々「」『』（）、。]")
URL = "https://discord.com/api/webhooks/123456789/AbCdEf-ghIJ_kl"

# 同じ名前のメモ（Notes）を 2 つ置き、名前だけでは決まらないときの文も確かめる
NOTES = {
    "Rust/Ownership.md": "# Ownership\nEvery value in Rust has exactly one owner. #rust #ownership\n",
    "Rust/Borrowing.md": "# Borrowing\nA reference borrows a value without taking ownership. #rust #ownership\n",
    "Algo/Notes.md": "# Notes\nDynamic programming keeps the answers to subproblems. #dp\n",
    "Sec/Notes.md": "# Notes\nNever build SQL by joining strings together. #sqli\n",
    "Inbox.md": "# Inbox\nThings to sort out later about Rust ownership. #rust\n",
    "Private/Secret.md": "# Secret\nThis note must never be sent anywhere. #secret\n",
}

runner = CliRunner()


@pytest.fixture
def en_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for target in ("nightlybrain.config", "nightlybrain.store", "nightlybrain.cli"):
        monkeypatch.setattr(f"{target}.current_host", lambda: HOST)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))  # Webhook の URL を、本物の設定から離す
    root = tmp_path / "vault"
    for rel, text in NOTES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    config = render_default_config(HOST, "en").replace("local_only: []", 'local_only: ["Private/**"]')
    init_state(root, config)
    return root


def _config(vault: Path, old: str, new: str) -> None:
    path = vault / ".nightlybrain" / "config.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def run(*args: object, code: int = 0, input: str | None = None) -> str:
    """コマンドを実行し、終了コードと、出力に日本語がないことを確かめて、出力を返す。"""
    result = runner.invoke(cli.app, [str(a) for a in args], input=input)
    assert result.exit_code == code, (args, result.output)
    japanese = [line for line in result.output.splitlines() if JA.search(line)]
    assert not japanese, (args, japanese)
    return result.output


def _flat(text: str) -> str:
    """端末の幅での折り返しをならす（長い文を探すとき）。"""
    return " ".join(text.split())


HELP_SCRIPT = """
import typer.main
from typer.testing import CliRunner
from nightlybrain import cli

def walk(command, path):
    yield path
    for name, sub in getattr(command, "commands", {}).items():
        yield from walk(sub, [*path, name])

runner = CliRunner()
for path in walk(typer.main.get_command(cli.app), []):
    result = runner.invoke(cli.app, [*path, "--help"])
    assert result.exit_code == 0, (path, result.output)
    print(result.output)
"""


def test_help_of_every_command_is_english(en_vault: Path, tmp_path: Path) -> None:
    # ヘルプの文は cli を読み込むときに決まるので、Vault を環境変数で指した別のプロセスで確かめる
    env = {**os.environ, "NIGHTLYBRAIN_VAULT": str(en_vault), "COLUMNS": "200"}
    result = subprocess.run(
        [sys.executable, "-c", HELP_SCRIPT], capture_output=True, text=True, env=env, cwd=tmp_path, check=False
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    for text in ("Path to the vault", "Only show what would be sent", "Scheduled run", "Store the webhook URL"):
        assert text in out
    assert not [line for line in out.splitlines() if JA.search(line)]


def test_messages_before_the_first_run(en_vault: Path, tmp_path: Path) -> None:
    v = ["--vault", en_vault]
    out = run("status", *v)
    assert "Host machine" in out and "Off (discord.enabled in config.yaml)" in out
    out = run("index", "--dry-run", *v)
    assert "Cards to make" in out and "To send: Rust/Ownership.md" in out and "Secret" not in out
    assert "No groups yet." in run("groups", *v)
    assert "No runs recorded yet." in run("history", *v)
    assert "No discoveries yet." in run("discoveries", *v)
    assert "No report found." in run("report", *v, code=1)
    assert "YYYY-MM-DD" in run("report", "2026-13-01", *v, code=1)
    assert "Writing is currently off." in run("links", *v)
    assert "Only json is supported." in run("graph", "--format", "csv", *v, code=1)
    assert "Wrote: " in run("graph", "-o", tmp_path / "graph.json", *v)
    assert "Note `Missing` not found." in run("reject", "Missing", "Ownership", *v, code=1)
    assert "2 notes are named `Notes`." in run("reject", "Notes", "Ownership", *v, code=1)
    assert "Rejected the link between" in run("reject", "Ownership", "Borrowing", *v)
    assert "Undid the rejection" in run("reject", "Ownership", "Borrowing", "--undo", *v)
    assert "Vault not found." in run("status", "--vault", tmp_path / "nowhere", code=1)

    _config(en_vault, "max_calls_per_night: 10", "max_calls_per_night: 0")
    assert "Making at most 0 AI calls" in run("sleep", "--dry-run", *v)
    # 入力が端末でないので、確かめずに止める
    assert "Stopped because this needs many AI calls" in run("index", *v, code=1)
    _config(en_vault, f'host: "{HOST}"', 'host: "another-host"')
    assert "is not the host machine" in run("index", "--dry-run", *v, code=1)


def test_run_summary(en_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一晩の結果の表示。run_cycle を差し替えて、すべての分岐を通す（pipeline の進み具合の文は出さない）。"""
    base = {
        "run_id": "20261218-030000-000",
        "cards_made": 1,
        "links_made": 2,
        "calls": [CallRecord("cards", 1, error="timed out"), CallRecord("links", 1)],
        "groups": 3,
        "deferred": False,
        "halted": False,
        "pending": 0,
        "changes": {},
        "named": 0,
        "unnamed": 0,
        "events": [],
    }
    cases = [
        ({"halted": True, "pending": 2, "unnamed": 1, "named": 1, "discoveries": [{}, {}], "commit": "abc1234",
          "commit_error": "nothing to commit"},
         ["Done: 1 card, 2 notes linked, 3 groups, 2 AI calls", "Named 1 group.", "Found 2 discoveries",
          "Postponed 2 notes and 1 group to the next night because an AI call failed.", "timed out",
          "Committed to the vault's git repository: abc1234", "Could not commit"]),
        ({"deferred": True, "pending": 1, "report": Path("/reports/NB-2026-12-18.md")},
         ["Postponed 1 note to the next night because the nightly limit", "Report: /reports/NB-2026-12-18.md"]),
        ({"unnamed": 2}, ["Not processed yet: 0 notes and 2 groups. Run again to continue."]),
    ]  # fmt: skip
    for update, expected in cases:
        result = CycleResult(**{**base, **update})
        monkeypatch.setattr(cli, "run_cycle", lambda *_a, _r=result, **_k: _r)
        out = _flat(run("index", "--yes", "--vault", en_vault))
        for text in expected:
            assert text in out, (text, out)
    out = run("sleep", "--if-due", "--vault", en_vault)
    assert "Scheduled run (for the night from" in out


def test_records_are_shown_in_english(en_vault: Path) -> None:
    """グループ、発見、実行の記録の表示。記録は英語の架空のデータを直接置く。"""
    group = {
        "id": "g001",
        "name": "Rust ownership",
        "summary": "Who owns a value in Rust.",
        "center": "Rust/Ownership.md",
        "members": ["Rust/Ownership.md", "Rust/Borrowing.md", "Inbox.md"],
        "named": "old",  # 今の版で名前を付けていないので、仮の名前として出る
    }
    save_groups(en_vault, {"generated": "2026-12-18T03:00:00", "groups": [group]})
    items = [
        {"id": f"d{i}", "kind": "bridge", "date": f"2026-12-1{i}", "notes": ["Inbox.md"], "story": f"Story {i}."}
        for i in (1, 2)
    ]
    save_discoveries(en_vault, {"version": 1, "next_id": 3, "items": items, "checked": []})
    calls = [{"task": "cards", "items": 1, "usage": {"input_tokens": 50, "output_tokens": 7}, "error": "timed out"}]
    events = [{"type": "LINK_ADDED"}, {"type": "GROUP_SPLIT"}]
    changes = {"added": ["Inbox.md"], "changed": [], "removed": []}
    run_record = {"started": "2026-12-18T03:00:00", "command": "sleep", "changes": changes, "events": events}
    save_history(en_vault, "20261218-030000-000", {**run_record, "calls": calls, "pending": 2})
    v = ["--vault", en_vault]

    out = run("groups", "--members", "3", *v)
    assert "Rust ownership (3 notes)  (provisional name)  center: Ownership" in out
    assert "Inbox  (vault root)" in out
    assert "and 1 more" in run("groups", "--members", "2", *v)

    out = run("discoveries", "-n", "1", *v)
    assert "■ Bridge (2)" in out and "Story 2." in out and "and 1 more" in out and "None yet." in out
    assert "text in quotation marks is quoted word for word" in _flat(out)

    out = run("history", *v)
    assert "Started" in out and "Postponed" in out and "1/0/0" in out

    out = _flat(run("status", *v))
    assert "1 (2026-12-18T03:00:00), 1 waiting for a name" in out
    assert "(sleep): 1 AI call, 50 input / 7 output tokens, 1 failed" in out


def test_schedule_and_discord(en_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """定期実行と Discord の文。Task Scheduler と Discord への送信は差し替える。"""
    v = ["--vault", en_vault]
    monkeypatch.setattr(cli, "enable_schedule", lambda _path, _at: "NightlyBrain-test")
    monkeypatch.setattr(cli, "registered", lambda _path: True)
    out = run("schedule", "enable", *v)
    assert "Registered with Task Scheduler: NightlyBrain-test" in out and "Log: " in out
    out = run("schedule", "status", *v)
    assert "Registered" in out and "Yes (" in out and "Not done yet" in out and "Not yet" in out
    for existed, text in ((True, "Removed the task: "), (False, "No task is registered.")):
        monkeypatch.setattr(cli, "disable_schedule", lambda _path, _e=existed: _e)
        assert text in run("schedule", "disable", *v)

    posted: list[dict] = []
    monkeypatch.setattr(discord, "http_post", lambda _url, payload: posted.append(payload))
    monkeypatch.setattr(discord.time, "sleep", lambda _s: None)
    # discord set、test、remove は Vault を開かないので、言語は起動したときの Vault で決まる（ここではそれを再現する）
    set_language("en")
    assert "No webhook URL is stored." in run("discord", "remove")
    out = run("discord", "set", input=URL + "\n")
    assert "Saved: " in out and "(readable only by you)" in out and URL not in out
    assert "Off (discord.enabled in config.yaml); the webhook is set" in run("status", *v)
    config = en_vault / ".nightlybrain" / "config.yaml"
    head, tail = config.read_text(encoding="utf-8").rsplit("  enabled: false", 1)  # 最後の enabled が discord
    config.write_text(head + "  enabled: true" + tail, encoding="utf-8")
    assert "Posts every night (the webhook is set)" in run("status", *v)
    assert "Sent." in run("discord", "test")
    assert posted and not JA.search(posted[0]["content"]), posted
    assert "No runs recorded for this day." in run("discord", "send", "2001-01-01", *v, code=1)
    assert "YYYY-MM-DD" in run("discord", "send", "2026-13-01", *v, code=1)
    assert "Deleted." in run("discord", "remove")
