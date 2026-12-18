"""定期実行。毎日決まった時刻のあとに 1 回だけ sleep を実行する判定と、Task Scheduler への登録。

Windows の Task Scheduler が 1 時間ごとに `nightlybrain sleep --if-due` を起動し、その晩の分が済んでいれば
何もしない。PC が止まっていたあいだの起動は、起動できるようになったときに 1 回だけ行われる（スリープ明け）。
登録は、今は WSL でだけ行える。
"""

from __future__ import annotations

import getpass
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from .lang import count, tr
from .store import LOCAL_DIR, local_dir, state_dir

COUNTED_COMMANDS = ("sleep", "index")  # その晩の分として数える実行
MAX_ATTEMPTS = 3  # AI の呼び出しに失敗した晩に試す回数の上限（スリープ明けで通信がまだない、など）
TASK_FOLDER = "NightlyBrain"
SCRIPT_FILE = "schedule.sh"
LOG_FILE = "schedule.log"
CHECK_FILE = "last-check"
LOG_MAX_BYTES = 1_000_000
SCHTASKS_FALLBACK = "/mnt/c/Windows/System32/schtasks.exe"
CONHOST = "/mnt/c/Windows/System32/conhost.exe"


class ScheduleError(RuntimeError):
    pass


# ---- 実行するかどうか --------------------------------------------------------


def window_start(now: datetime, at: time) -> datetime:
    """now 以前で最も新しい、実行時刻の時点。ここから次の同じ時刻までが「その晩」。"""
    point = datetime.combine(now.date(), at)
    return point if point <= now else point - timedelta(days=1)


def halted(history: dict) -> bool:
    if "halted" in history:
        return bool(history["halted"])
    return any(c.get("error") for c in history.get("calls", []))  # halted を記録する前の履歴


@dataclass
class Due:
    due: bool
    since: datetime  # その晩の始まり
    max_calls: int  # その晩に残っている AI の呼び出し回数
    reason: str  # 実行しない理由


def check_due(histories: list[dict], now: datetime, at: time, limit: int) -> Due:
    """その晩の分が済んでいなければ実行する。

    済んだとみなすのは、その晩に sleep か index が AI の失敗なしに終わったとき。失敗した晩は、呼び出し回数の
    上限の残りで、合わせて MAX_ATTEMPTS 回まで試す。
    """
    since = window_start(now, at)
    runs = [
        h for h in histories if h.get("command") in COUNTED_COMMANDS and datetime.fromisoformat(h["started"]) >= since
    ]
    remaining = max(limit - sum(len(h.get("calls", [])) for h in runs), 0)
    if any(not halted(h) for h in runs):
        return Due(False, since, remaining, tr("この晩の分は済んでいます", "Tonight's run is already done"))
    if len(runs) >= MAX_ATTEMPTS:
        reason = tr(
            f"AI の呼び出しに {len(runs)} 回失敗したので、次の晩に回します",
            f"AI calls failed {count(len(runs), 'time')}; postponed to the next night",
        )
        return Due(False, since, remaining, reason)
    if runs and remaining == 0:
        return Due(
            False,
            since,
            remaining,
            tr("この晩の呼び出し回数の上限に達しました", "Reached the nightly limit on AI calls"),
        )
    return Due(True, since, remaining, "")


def mark_checked(vault: Path, now: datetime) -> None:
    """定期実行で起動されたことを記録する（`schedule status` で、起動が続いているかを見るため）。"""
    (local_dir(vault) / CHECK_FILE).write_text(now.isoformat(timespec="seconds") + "\n", encoding="utf-8")


def last_checked(vault: Path) -> str | None:
    path = state_dir(vault) / LOCAL_DIR / CHECK_FILE
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


# ---- Task Scheduler（WSL から登録する） -------------------------------------


def task_name(vault: Path) -> str:
    """Vault ごとのタスク名。同じ名前の Vault が別の場所にあっても重ならないよう、パスの指紋を付ける。"""
    base = re.sub(r"[^0-9A-Za-z._-]+", "-", vault.name).strip("-.") or "vault"
    digest = hashlib.sha256(str(vault).encode("utf-8")).hexdigest()[:6]
    return f"\\{TASK_FOLDER}\\{base}-{digest}"


def _schtasks() -> str:
    if not os.environ.get("WSL_DISTRO_NAME"):
        raise ScheduleError(
            tr(
                "定期実行の登録は、今は WSL でだけ行えます（Windows の Task Scheduler に登録します）。",
                "For now, the scheduled run can only be registered from WSL (in Windows Task Scheduler).",
            )
        )
    path = shutil.which("schtasks.exe") or SCHTASKS_FALLBACK
    if not Path(path).exists():
        raise ScheduleError(
            tr(
                "schtasks.exe が見つかりません。WSL から Windows のコマンドを呼べるか確かめてください。",
                "schtasks.exe was not found. Check that Windows commands can be run from WSL.",
            )
        )
    return path


def _decode(data: bytes) -> str:
    """Windows のコマンドの出力（日本語の Windows では cp932）を文字列にする。"""
    for encoding in ("utf-8", "cp932"):
        try:
            return data.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip()


def _run(*args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(args, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        name = Path(args[0]).name
        raise ScheduleError(tr(f"{name} を実行できませんでした: {exc}", f"Could not run {name}: {exc}")) from exc


def _windows_path(path: Path) -> str:
    result = _run("wslpath", "-w", str(path))
    if result.returncode != 0:
        raise ScheduleError(
            tr(f"Windows のパスに変換できませんでした: {path}", f"Could not convert to a Windows path: {path}")
        )
    return _decode(result.stdout)


def render_script(vault: Path, python: str, env: dict[str, str]) -> str:
    """Task Scheduler から起動される入口。起動時の環境は最小限なので、登録したときの PATH などを持たせる。"""
    log = state_dir(vault) / LOCAL_DIR / LOG_FILE
    q = shlex.quote
    lines = [
        "#!/bin/bash",
        tr(
            "# NightlyBrain の定期実行の入口。`nightlybrain schedule enable` が作る。この端末専用（git の対象外）。",
            "# Entry point for the NightlyBrain scheduled run. Created by `nightlybrain schedule enable`."
            " For this host machine only (not tracked by git).",
        ),
        *(
            f"export {k}={q(env[k])}"
            for k in ("PATH", "HOME", "LANG", "XDG_CONFIG_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR")
            if env.get(k)
        ),
        f"log={q(str(log))}",
        f'if [ -f "$log" ] && [ "$(stat -c %s "$log")" -gt {LOG_MAX_BYTES} ]; then mv -f "$log" "$log.1"; fi',
        f"cd {q(str(vault))} || exit 1",
        f'exec {q(python)} -m nightlybrain sleep --if-due --vault {q(str(vault))} >>"$log" 2>&1',
    ]
    return "\n".join(lines) + "\n"


def render_task(vault: Path, at: time, conhost: str, distro: str, user: str, script: Path) -> str:
    """Task Scheduler のタスクの定義。実行時刻の 1 分後から 1 時間ごとに起動する。

    conhost.exe --headless を挟んで、起動のたびにコンソールの窓が開かないようにする。逃した起動は、起動
    できるようになったときに 1 回だけ行う。バッテリーでも動かす。PC を起こしはしない。
    """
    if re.search(r'["%\s]', script.as_posix()) or re.search(r'["%\s]', distro + user):
        raise ScheduleError(
            tr(
                f'空白や " や % を含むパスでは登録できません: {script}',
                f'Cannot register a path that contains spaces, " or %: {script}',
            )
        )
    first = datetime.combine(datetime.now().date(), at) + timedelta(minutes=1)
    arguments = f"--headless wsl.exe -d {distro} -u {user} --exec /bin/bash {script.as_posix()}"
    description = tr(
        f"NightlyBrain: {vault} を毎晩整理する（nightlybrain schedule で管理）",
        f"NightlyBrain: organizes {vault} every night (managed by nightlybrain schedule)",
    )
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(description)}</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{first:%Y-%m-%dT%H:%M:%S}</StartBoundary>
      <Repetition>
        <Interval>PT1H</Interval>
        <Duration>P1D</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
      <Enabled>true</Enabled>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <WakeToRun>false</WakeToRun>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(conhost)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def enable(vault: Path, at: time) -> str:
    """入口のスクリプトを書き、タスクを登録する（同じ名前のタスクは置き換える）。タスク名を返す。"""
    schtasks = _schtasks()
    local = local_dir(vault)
    script = local / SCRIPT_FILE
    script.write_text(render_script(vault, sys.executable, dict(os.environ)), encoding="utf-8")
    xml = render_task(vault, at, _windows_path(Path(CONHOST)), os.environ["WSL_DISTRO_NAME"], getpass.getuser(), script)
    definition = local / "task.xml.tmp"
    definition.write_bytes(xml.encode("utf-16"))  # schtasks は UTF-16 の定義を読む
    try:
        name = task_name(vault)
        result = _run(schtasks, "/Create", "/TN", name, "/XML", _windows_path(definition), "/F")
        if result.returncode != 0:
            detail = _decode(result.stdout + result.stderr)
            raise ScheduleError(tr(f"タスクを登録できませんでした: {detail}", f"Could not register the task: {detail}"))
    finally:
        definition.unlink(missing_ok=True)
    return name


def disable(vault: Path) -> bool:
    """タスクを消し、入口のスクリプトを消す。タスクがあれば True を返す。ログは残す。"""
    schtasks = _schtasks()
    name = task_name(vault)
    existed = _run(schtasks, "/Query", "/TN", name).returncode == 0
    if existed:
        result = _run(schtasks, "/Delete", "/TN", name, "/F")
        if result.returncode != 0:
            detail = _decode(result.stdout + result.stderr)
            raise ScheduleError(tr(f"タスクを消せませんでした: {detail}", f"Could not delete the task: {detail}"))
    (state_dir(vault) / LOCAL_DIR / SCRIPT_FILE).unlink(missing_ok=True)
    return existed


def registered(vault: Path) -> bool:
    """タスクが登録されているか。出力は Windows の言語で変わるので、終了コードだけを見る。"""
    return _run(_schtasks(), "/Query", "/TN", task_name(vault)).returncode == 0


def log_tail(vault: Path, lines: int) -> list[str]:
    path = state_dir(vault) / LOCAL_DIR / LOG_FILE
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
