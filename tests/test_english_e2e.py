"""英語（language: en）で一晩を通して動かし、NightlyBrain が書くものに日本語が混ざらないことを確かめる。

メモも AI（の偽物）の答えも英語にする。日本語が出てきたら、それは NightlyBrain のプログラムの文。
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import HOST, FakeCodex
from typer.testing import CliRunner

from nightlybrain import cli, discord
from nightlybrain.ai import AIResult
from nightlybrain.config import load_config, render_default_config
from nightlybrain.pipeline import plan_index, run_cycle
from nightlybrain.store import init_state, load_discoveries, load_records

JA = re.compile(r"[ぁ-んァ-ヶ一-龠々〜「」『』、。（）]")
URL = "https://discord.com/api/webhooks/123456789/AbCdEf-ghIJ_kl"

NOTES = {
    "Rust/Ownership.md": "# Ownership\nEvery value in Rust has exactly one owner. #rust #ownership\n",
    "Rust/Borrowing.md": "# Borrowing\nA reference borrows a value without taking ownership. #rust #ownership\n",
    "Rust/Lifetimes.md": "# Lifetimes\nThe compiler checks how long each reference stays valid. #rust #ownership\n",
    "Sec/SQL injection.md": "# SQL injection\nBuilding SQL by joining strings is dangerous. #sqli #security\n",
    "Sec/UNION attacks.md": "# UNION attacks\nListing columns with a UNION based injection. #sqli #security\n",
    "Sec/Placeholders.md": "# Placeholders\nNotes on stopping SQL injection with placeholders. #sqli #security\n",
    "Mix/Ownership and validation.md": (
        "# Ownership and validation\nKeeping input validation inside types, the way ownership works, "
        "could stop SQL injection. #rust #sqli\n"
    ),
    "Daily/2026-12-01.md": "# 2026-12-01\n\n- LOG reviewed ownership. #rust\n- solved an SQLi room. #sqli\n",
    "Private/Secret.md": "# Secret\nSECRET-EN-9917 must never be sent. #rust #sqli\n",
}


def _english(value):
    """偽物の AI の答え（日本語の決まり文句）を英語にする。"""
    if isinstance(value, dict):
        return {k: _english(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_english(v) for v in value]
    if not isinstance(value, str):
        return value
    story = re.fullmatch(r"最近の『(.+?)』には「(.*)」とありました。", value)
    if story:
        return f"Recently, 『{story.group(1)}』 said 「{story.group(2)}」."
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


@pytest.fixture
def english_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for target in ("nightlybrain.config", "nightlybrain.store", "nightlybrain.cli"):
        monkeypatch.setattr(f"{target}.current_host", lambda: HOST)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    root = tmp_path / "vault"
    for rel, text in NOTES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(root, "init", "--quiet")
    for key, value in (("user.name", "test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
        _git(root, "config", key, value)
    config = render_default_config(HOST, "en")
    config = config.replace("local_only: []", 'local_only: ["Private/**"]')
    head, tail = config.split("links:\n", 1)
    config = head + "links:\n" + tail.replace("  enabled: false", "  enabled: true", 1)
    init_state(root, config)
    return root


def _japanese_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if JA.search(line)]


def test_a_night_in_english_has_no_japanese(english_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = EnglishFake()
    monkeypatch.setattr("nightlybrain.pipeline.make_runner", lambda *_args: fake)
    sent: list[dict] = []
    monkeypatch.setattr(discord, "http_post", lambda _url, payload: sent.append(payload))
    monkeypatch.setattr(discord.time, "sleep", lambda _s: None)
    runner = CliRunner()
    v = ["--vault", str(english_vault)]

    outputs = {}
    for args in (["index", "--dry-run"], ["links"], ["sleep"]):
        result = runner.invoke(cli.app, [*args, *v])
        assert result.exit_code == 0, result.output
        outputs[" ".join(args)] = result.output
    assert load_config(english_vault).links.heading == "Related notes"
    assert load_discoveries(english_vault)["items"], "発見が 1 件もない（文章の表示を確かめられない）"

    result = runner.invoke(cli.app, ["discord", "set"], input=URL + "\n")
    assert result.exit_code == 0, result.output
    outputs["discord set"] = result.output
    for args in (
        ["status"],
        ["groups"],
        ["history"],
        ["report"],
        ["discoveries"],
        ["links", "--show", "5"],
        ["discord", "send"],
        ["reject", "Rust/Ownership.md", "Rust/Borrowing.md"],
    ):
        result = runner.invoke(cli.app, [*args, *v])
        assert result.exit_code == 0, (args, result.output)
        outputs[" ".join(args)] = result.output
    result = runner.invoke(cli.app, ["discord", "test"])
    outputs["discord test"] = result.output

    found = {name: _japanese_lines(out) for name, out in outputs.items()}
    for path in sorted((english_vault / "_NightlyBrain").rglob("*")):
        if path.is_file():
            found[str(path.relative_to(english_vault))] = _japanese_lines(path.read_text(encoding="utf-8"))
    for rel in NOTES:
        text = (english_vault / rel).read_text(encoding="utf-8")
        found[rel] = _japanese_lines(text)
    found["git log"] = _japanese_lines(_git(english_vault, "log", "--format=%B"))
    found["discord"] = _japanese_lines("\n".join(p["content"] for p in sent))
    found = {name: lines for name, lines in found.items() if lines}
    assert not found, found

    assert sent and sent[0]["content"].startswith("**Dream Report ")
    assert any("<!-- nightlybrain:start -->\n## Related notes" in (english_vault / r).read_text() for r in NOTES)
    assert all("SECRET-EN-9917" not in p for p in fake.prompts)
    assert (english_vault / "_NightlyBrain" / "groups" / "Groups.md").is_file()
    assert not (english_vault / "_NightlyBrain" / "groups" / "グループ一覧.md").exists()


def test_switching_language_rewrites_ai_text_in_the_new_language(english_vault: Path) -> None:
    config_file = english_vault / ".nightlybrain" / "config.yaml"
    config_file.write_text(config_file.read_text().replace('language: "en"', 'language: "ja"'))
    fake = FakeCodex()
    run_cycle(english_vault, load_config(english_vault), run=fake, commit=False)
    assert {r.card.prompt for r in load_records(english_vault).values()} == {"cards-v2"}
    assert plan_index(english_vault, load_config(english_vault)).to_card == []

    config_file.write_text(config_file.read_text().replace('language: "ja"', 'language: "en"'))
    plan = plan_index(english_vault, load_config(english_vault))
    assert len(plan.to_card) == len(plan.eligible) and plan.to_name  # 英語で書き直す
    run_cycle(english_vault, load_config(english_vault), run=EnglishFake(), commit=False)
    assert {r.card.prompt for r in load_records(english_vault).values()} == {"cards-v2-en"}
    assert plan_index(english_vault, load_config(english_vault)).to_card == []


def test_help_follows_the_vault_language(english_vault: Path) -> None:
    env = {**os.environ, "NIGHTLYBRAIN_VAULT": str(english_vault), "COLUMNS": "200"}
    out = subprocess.run(
        [sys.executable, "-m", "nightlybrain", "--help"], capture_output=True, text=True, env=env, check=True
    ).stdout
    assert "sleep" in out and not _japanese_lines(out), out


def test_init_writes_an_english_config(tmp_path: Path) -> None:
    result = CliRunner().invoke(cli.app, ["init", str(tmp_path), "--language", "en"])
    assert result.exit_code == 0, result.output
    config = (tmp_path / ".nightlybrain" / "config.yaml").read_text(encoding="utf-8")
    assert 'language: "en"' in config and not _japanese_lines(config) and not _japanese_lines(result.output)
    assert load_config(tmp_path).language == "en"
    (tmp_path / "x").mkdir()
    result = CliRunner().invoke(cli.app, ["init", str(tmp_path / "x"), "--language", "fr"])
    assert result.exit_code == 1
