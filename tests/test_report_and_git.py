import json
import subprocess
from datetime import date
from pathlib import Path

from markdown_it import MarkdownIt

from nightlybrain.ai import KNOWN_STARTUP_WARNING, AIError, event_errors
from nightlybrain.config import load_config
from nightlybrain.pipeline import run_cycle
from nightlybrain.report import note_link, report_path, text
from nightlybrain.store import commit_state


def _run(vault: Path, fake, **kwargs):
    return run_cycle(vault, load_config(vault), run=fake, **kwargs)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _git_init(repo: Path) -> None:
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.quotePath", "false")


def test_text_neutralizes_markdown_and_html() -> None:
    raw = "[x](javascript:alert(1)) <img src=x onerror=alert(1)> ![[秘密]] **太字** `code`\n# 見出し"
    html = MarkdownIt("commonmark").render(text(raw))
    for tag in ("<a", "<img", "<strong", "<code", "<h1"):
        assert tag not in html
    assert html.startswith("<p>") and html.count("<p>") == 1


def test_text_keeps_plain_symbols_readable() -> None:
    """強調やリンクにならない記号は、打ち消さずにそのまま出す。"""
    assert text("Human_perception_of_audio") == "Human_perception_of_audio"
    assert text("読書メモ_ウォール街") == "読書メモ_ウォール街"
    assert text("__init__") == "\\_\\_init\\_\\_"  # そのままだと太字になる
    assert text("a = b、50%、{x}、R&D、C#") == "a = b、50%、{x}、R&D、C\\#"
    assert text("==強調== %%隠す%% &amp; _a_ $x$") == "\\=\\=強調\\=\\= \\%\\%隠す\\%\\% \\&amp; \\_a\\_ \\$x\\$"
    html = MarkdownIt("commonmark").render(text("snake_case と _強調_ と __init__ と メモ_の_題名 と &lt;b&gt;"))
    assert "<em>" not in html and "&lt;b&gt;" not in html.replace("&amp;lt;b&amp;gt;", "")


def test_links_added_and_removed_on_the_same_day_cancel_out() -> None:
    from nightlybrain.report import render

    def run(started: str, events: list[dict]) -> dict:
        return {
            "started": started,
            "finished": started,
            "command": "sleep",
            "notes": 2,
            "eligible": 2,
            "groups": 1,
            "events": events,
            "calls": [],
        }

    add = {"type": "LINK_ADDED", "a": "a.md", "b": "b.md", "reason": "r"}
    remove = {"type": "LINK_REMOVED", "a": "a.md", "b": "b.md"}
    md = render(date(2026, 12, 18), [run("2026-12-18T03:00:00", [add]), run("2026-12-18T04:00:00", [remove])])
    assert "つながり" not in md


def test_note_link_is_relative_and_encoded() -> None:
    assert note_link("Inbox/a b (1).md") == "[a b (1)](../../Inbox/a%20b%20%281%29.md)"
    assert note_link("ノート.md") == "[ノート](../../ノート.md)"
    html = MarkdownIt("commonmark").render(note_link("Inbox/a b (1).md"))
    assert 'href="../../Inbox/a%20b%20%281%29.md"' in html


def test_report_is_written_with_json(vault: Path, fake) -> None:
    result = _run(vault, fake, command="sleep", max_calls=10)
    path = report_path(vault, date.today())
    assert result.report == path
    # 同じ日付の名前の日記と重ならない
    assert path.name == f"NB-{date.today().isoformat()}.md"
    md = path.read_text(encoding="utf-8")
    assert md.startswith(f"# Dream Report {date.today().isoformat()}")
    assert "sleep: AI" in md and "新しいメモ 7 件" in md
    assert "secret" not in md and "Private" not in md
    data = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["runs"][0]["run_id"] == result.run_id


def test_same_day_runs_share_one_report(vault: Path, fake) -> None:
    _run(vault, fake, command="index")
    _run(vault, fake, command="sleep")
    md = report_path(vault, date.today()).read_text(encoding="utf-8")
    assert md.count("# Dream Report") == 1 and md.count("## 発見") <= 1 and md.count("## 実行の記録") == 1
    assert " index: AI " in md and " sleep: AI " in md  # 実行ごとの記録は 1 行ずつ
    assert "新しいメモ 7 件" in md  # 2 回目の実行で同じメモを数え直さない


def test_report_shows_deferred_work(vault: Path, fake) -> None:
    _run(vault, fake, command="sleep", max_calls=1)
    md = report_path(vault, date.today()).read_text(encoding="utf-8")
    assert "上限（1 回）" in md


def test_commit_includes_only_nightlybrain_files(vault: Path, fake) -> None:
    _git_init(vault)
    _git(vault, "add", "Rust")
    _git(vault, "commit", "--quiet", "-m", "notes")
    (vault / "Rust/所有権.md").write_text("# 所有権\n利用者がステージした変更。#rust\n", encoding="utf-8")
    _git(vault, "add", "Rust/所有権.md")

    result = _run(vault, fake, command="sleep")
    assert result.commit and result.commit_error is None
    assert _git(vault, "log", "-1", "--format=%s").startswith("nightlybrain: sleep ")
    files = _git(vault, "show", "--name-only", "--format=", "HEAD").split()
    assert files and all(f.startswith((".nightlybrain/", "_NightlyBrain/")) for f in files)
    assert ".nightlybrain/lock" not in files
    assert _git(vault, "diff", "--cached", "--name-only").split() == ["Rust/所有権.md"]  # 利用者のステージは残る

    again = _run(vault, fake, command="sleep")  # 変更がなくても履歴とレポートは増える
    assert again.commit and again.commit != result.commit


def test_no_commit_outside_a_vault_repository(tmp_path: Path, vault: Path, fake) -> None:
    assert commit_state(vault, "x") is None  # git の管理下にない
    _git_init(tmp_path)  # Vault を含む、もっと大きなリポジトリ
    result = _run(vault, fake)
    assert result.commit is None
    assert subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], capture_output=True).returncode != 0


def test_report_lists_failed_calls(vault: Path, fake) -> None:
    def failing(prompt: str, schema: dict):
        raise AIError("テスト用の失敗 <b>")

    result = _run(vault, failing, command="sleep")
    assert len(result.calls) == 1 and result.calls[0].error and result.halted  # 失敗したら、それ以上呼ばない
    md = report_path(vault, date.today()).read_text(encoding="utf-8")
    assert "  - エラー: cards（7 件）: テスト用の失敗 \\<b\\>" in md
    assert "AI の呼び出しに失敗したため、メモ 7 件を次回に回した" in md


def test_event_errors_are_extracted() -> None:
    stdout = "\n".join(
        json.dumps(e)
        for e in [
            {"type": "item.completed", "item": {"type": "error", "message": KNOWN_STARTUP_WARNING + ". x"}},
            {"type": "error", "message": "rate limited"},
            {"type": "turn.failed", "error": {"message": "rate limited"}},
        ]
    )
    assert event_errors(stdout) == "rate limited"
