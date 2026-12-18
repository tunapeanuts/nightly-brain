"""定期実行の判定、入口のスクリプト、タスクの定義。本物の schtasks.exe は呼ばない。"""

import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nightlybrain import cli, schedule
from nightlybrain.schedule import ScheduleError, check_due, render_script, render_task, task_name, window_start
from nightlybrain.store import load_histories

runner = CliRunner()
AT = time(3, 0)


def run(started: str, *, command: str = "sleep", calls: int = 1, error: bool = False, halted=None) -> dict:
    h = {
        "command": command,
        "started": started,
        "calls": [{"error": "usage limit" if error and i == calls - 1 else None} for i in range(calls)],
    }
    if halted is not None:
        h["halted"] = halted
    return h


def test_window_starts_at_the_latest_scheduled_time() -> None:
    assert window_start(datetime(2026, 12, 18, 2, 59), AT) == datetime(2026, 12, 17, 3, 0)
    assert window_start(datetime(2026, 12, 18, 3, 0), AT) == datetime(2026, 12, 18, 3, 0)
    assert window_start(datetime(2026, 12, 18, 23, 0), AT) == datetime(2026, 12, 18, 3, 0)


def test_due_once_per_night() -> None:
    now = datetime(2026, 12, 18, 9, 0)
    due = check_due([], now, AT, 10)
    assert due.due and due.max_calls == 10
    # 前の晩の実行は数えない
    assert check_due([run("2026-12-18T02:59:00", halted=False)], now, AT, 10).due
    # その晩に済んでいれば実行しない（手動の sleep や index も数える）
    assert not check_due([run("2026-12-18T03:01:00", halted=False)], now, AT, 10).due
    assert not check_due([run("2026-12-18T08:00:00", command="index", calls=40, halted=False)], now, AT, 10).due
    # ほかのコマンドは数えない
    assert check_due([run("2026-12-18T04:00:00", command="links", halted=False)], now, AT, 10).due


def test_failed_night_retries_within_budget_and_attempts() -> None:
    now = datetime(2026, 12, 18, 9, 0)
    failed = run("2026-12-18T03:01:00", calls=3, error=True, halted=True)
    due = check_due([failed], now, AT, 10)
    assert due.due and due.max_calls == 7
    # halted を記録する前の履歴は、呼び出しの失敗から判断する
    assert check_due([run("2026-12-18T03:01:00", calls=2, error=True)], now, AT, 10).due
    assert not check_due([run("2026-12-18T03:01:00", calls=2)], now, AT, 10).due
    # 試す回数の上限
    three = [run(f"2026-12-18T0{h}:01:00", error=True, halted=True) for h in (3, 4, 5)]
    assert "次の晩" in check_due(three, now, AT, 10).reason
    # 呼び出し回数の上限
    spent = run("2026-12-18T03:01:00", calls=10, error=True, halted=True)
    assert not check_due([spent], now, AT, 10).due


def test_sleep_if_due_runs_once_and_keeps_local_files_out_of_git(vault: Path, monkeypatch, fake) -> None:
    monkeypatch.setattr("nightlybrain.pipeline.make_runner", lambda *_args: fake)
    result = runner.invoke(cli.app, ["sleep", "--if-due", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert "定期実行" in result.output and fake.calls > 0
    calls = fake.calls
    result = runner.invoke(cli.app, ["sleep", "--if-due", "--vault", str(vault)])
    assert result.exit_code == 0 and result.output == ""  # 済んでいれば何も書かない
    assert fake.calls == calls and len(load_histories(vault)) == 1
    assert (vault / ".nightlybrain" / "local" / "last-check").is_file()
    assert "local/" in (vault / ".nightlybrain" / ".gitignore").read_text().splitlines()


def test_gitignore_keeps_user_lines(tmp_path: Path) -> None:
    from nightlybrain.store import ensure_gitignore

    (tmp_path / ".nightlybrain").mkdir()
    (tmp_path / ".nightlybrain" / ".gitignore").write_text("lock\n*.tmp\nmine\n")
    ensure_gitignore(tmp_path)
    ensure_gitignore(tmp_path)
    assert (tmp_path / ".nightlybrain" / ".gitignore").read_text() == "lock\n*.tmp\nmine\nlocal/\n"


def test_script_quotes_paths_and_appends_to_log(tmp_path: Path) -> None:
    vault = tmp_path / "my 'vault'"
    (vault / ".nightlybrain" / "local").mkdir(parents=True)
    fake_python = tmp_path / "fake python"
    fake_python.write_text('#!/bin/bash\necho "args: $*"; echo "cwd: $PWD"; echo "path: $PATH"\n')
    fake_python.chmod(0o755)
    script = vault / ".nightlybrain" / "local" / "schedule.sh"
    env = {"PATH": "/opt/x y/bin:/usr/bin:/bin", "HOME": str(tmp_path), "SECRET": "do-not-copy"}
    script.write_text(render_script(vault, str(fake_python), env))
    assert "SECRET" not in script.read_text()
    for _ in range(2):
        subprocess.run(["/bin/bash", str(script)], check=True, env={"PATH": "/usr/bin:/bin"})
    log = (vault / ".nightlybrain" / "local" / "schedule.log").read_text().splitlines()
    assert log.count(f"args: -m nightlybrain sleep --if-due --vault {vault}") == 2
    assert f"cwd: {vault}" in log and "path: /opt/x y/bin:/usr/bin:/bin" in log


def test_task_definition(tmp_path: Path) -> None:
    script = tmp_path / ".nightlybrain" / "local" / "schedule.sh"
    xml = render_task(tmp_path, time(3, 0), r"C:\Windows\System32\conhost.exe", "Ubuntu", "me", script)
    root = ET.fromstring(xml.encode("utf-16"))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find(".//t:StartBoundary", ns).text.endswith("T03:01:00")
    assert root.find(".//t:Repetition/t:Interval", ns).text == "PT1H"
    assert root.find(".//t:StartWhenAvailable", ns).text == "true"
    assert root.find(".//t:WakeToRun", ns).text == "false"
    assert root.find(".//t:Exec/t:Command", ns).text == r"C:\Windows\System32\conhost.exe"
    args = root.find(".//t:Exec/t:Arguments", ns).text
    assert args == f"--headless wsl.exe -d Ubuntu -u me --exec /bin/bash {script}"
    with pytest.raises(ScheduleError):
        render_task(tmp_path, AT, "conhost.exe", "Ubuntu", "me", Path("/home/me/my vault/x.sh"))


def test_task_name_is_safe_and_per_path() -> None:
    a, b = task_name(Path("/home/a/ノート vault")), task_name(Path("/home/b/ノート vault"))
    assert a.startswith("\\NightlyBrain\\vault-") and a != b
    assert task_name(Path("/home/a/my-notes")).startswith("\\NightlyBrain\\my-notes-")


class FakeWindows:
    """schtasks.exe と wslpath の偽物。"""

    def __init__(self) -> None:
        self.tasks: dict[str, str] = {}
        self.commands: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(args)
        if args[0] == "wslpath":
            return subprocess.CompletedProcess(args, 0, ("C:" + args[2].replace("/", "\\")).encode(), b"")
        op, name = args[1], args[3]
        if op == "/Create":
            xml_path = Path(args[5][2:].replace("\\", "/"))
            self.tasks[name] = xml_path.read_bytes().decode("utf-16")
        elif op == "/Delete":
            self.tasks.pop(name)
        elif name not in self.tasks:
            return subprocess.CompletedProcess(args, 1, b"", "エラー".encode("cp932"))
        return subprocess.CompletedProcess(args, 0, b"", b"")


def test_enable_status_disable(vault: Path, monkeypatch) -> None:
    windows = FakeWindows()
    monkeypatch.setattr(schedule, "_run", windows)
    monkeypatch.setattr(schedule, "_schtasks", lambda: "schtasks.exe")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    result = runner.invoke(cli.app, ["schedule", "enable", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    name = task_name(vault)
    assert "--if-due" in (vault / ".nightlybrain" / "local" / "schedule.sh").read_text()
    assert "schedule.sh" in windows.tasks[name]
    assert not list((vault / ".nightlybrain" / "local").glob("*.tmp"))  # 定義の一時ファイルは消す
    result = runner.invoke(cli.app, ["schedule", "status", "--vault", str(vault)])
    assert result.exit_code == 0 and "あり" in result.output and "まだ" in result.output
    result = runner.invoke(cli.app, ["schedule", "disable", "--vault", str(vault)])
    assert result.exit_code == 0 and name not in windows.tasks
    assert not (vault / ".nightlybrain" / "local" / "schedule.sh").exists()
    result = runner.invoke(cli.app, ["schedule", "disable", "--vault", str(vault)])
    assert "登録されていません" in result.output


def test_schedule_outside_wsl(vault: Path, monkeypatch) -> None:
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(schedule, "_run", lambda *a: pytest.fail("呼んではいけない"))
    result = runner.invoke(cli.app, ["schedule", "enable", "--vault", str(vault)])
    assert result.exit_code == 1 and "WSL" in result.output
    result = runner.invoke(cli.app, ["schedule", "status", "--vault", str(vault)])
    assert result.exit_code == 0 and "WSL" in result.output


def test_main_module_runs() -> None:
    result = subprocess.run([sys.executable, "-m", "nightlybrain", "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "sleep" in result.stdout
