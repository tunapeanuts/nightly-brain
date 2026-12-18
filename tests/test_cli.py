import json
from datetime import date
from pathlib import Path

from typer.testing import CliRunner

from nightlybrain import cli
from nightlybrain.config import load_config
from nightlybrain.pipeline import run_cycle

runner = CliRunner()


def test_init_creates_state_without_touching_notes(tmp_path: Path) -> None:
    note = tmp_path / "a.md"
    note.write_text("# A\n本文\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["init", str(tmp_path)])
    assert result.exit_code == 0
    assert (tmp_path / ".nightlybrain" / "config.yaml").is_file()
    assert (tmp_path / ".nightlybrain" / ".gitignore").read_text() == "lock\n*.tmp\nlocal/\n"
    assert note.read_text(encoding="utf-8") == "# A\n本文\n"
    load_config(tmp_path)  # 既定の設定が検証を通る


def test_index_refuses_on_other_host(vault: Path, monkeypatch) -> None:
    monkeypatch.setattr("nightlybrain.cli.current_host", lambda: "another-host")
    result = runner.invoke(cli.app, ["index", "--vault", str(vault), "--dry-run"])
    assert result.exit_code == 1
    assert "実行端末ではありません" in result.output


def test_index_dry_run_lists_notes_to_send(vault: Path) -> None:
    result = runner.invoke(cli.app, ["index", "--vault", str(vault), "--dry-run"])
    assert result.exit_code == 0
    assert "送る: Rust/所有権.md" in result.output
    assert "Private/secret.md" not in result.output


def test_graph_and_status_after_index(vault: Path, fake) -> None:
    run_cycle(vault, load_config(vault), run=fake)
    result = runner.invoke(cli.app, ["graph", "--vault", str(vault)])
    assert result.exit_code == 0
    data = json.loads(result.output)
    kinds = {link["type"] for link in data["links"]}
    assert kinds == {"auto"}
    assert any(n["path"] == "Private/secret.md" and n["summary"] is None for n in data["notes"])
    result = runner.invoke(cli.app, ["status", "--vault", str(vault)])
    assert result.exit_code == 0 and "前回の実行" in result.output


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_sleep_dry_run_changes_nothing(vault: Path) -> None:
    before = _snapshot(vault)
    result = runner.invoke(cli.app, ["sleep", "--vault", str(vault), "--dry-run"])
    assert result.exit_code == 0 and "送る: Rust/所有権.md" in result.output
    assert _snapshot(vault) == before


def test_sleep_then_report_and_history(vault: Path, monkeypatch, fake) -> None:
    monkeypatch.setattr("nightlybrain.pipeline.make_runner", lambda *_args: fake)
    result = runner.invoke(cli.app, ["sleep", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert "レポート:" in result.output
    result = runner.invoke(cli.app, ["report", "--vault", str(vault)])
    assert result.exit_code == 0 and "Dream Report" in result.output
    result = runner.invoke(cli.app, ["report", date.today().isoformat(), "--vault", str(vault)])
    assert result.exit_code == 0 and "Dream Report" in result.output
    result = runner.invoke(cli.app, ["history", "--vault", str(vault)])
    assert result.exit_code == 0 and "sleep" in result.output


def test_report_rejects_bad_date(vault: Path) -> None:
    result = runner.invoke(cli.app, ["report", "2026-13-01", "--vault", str(vault)])
    assert result.exit_code == 1 and "YYYY-MM-DD" in result.output
