""".nightlybrain/ の読み書き、ロック、Vault の git へのコミット。

保存するのは、メモから計算し直せないもの（AI の結果、前回のグループ、実行の記録）だけ。
どのファイルも、一時ファイルに書いてから差し替える。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .ai import Card, Related
from .config import OUTPUT_DIR, STATE_DIR, current_host
from .lang import tr

NOTES_FILE = "notes.jsonl"
GROUPS_FILE = "groups.json"
REJECTED_FILE = "rejected.json"
DISCOVERIES_FILE = "discoveries.json"
HISTORY_DIR = "history"
LOCAL_DIR = "local"  # この端末だけのもの（定期実行の入口、ログ）。git の対象外
LOCK_FILE = "lock"
GITIGNORE_LINES = ["lock", "*.tmp", f"{LOCAL_DIR}/"]


@dataclass
class NoteRecord:
    path: str
    body_hash: str
    card: Card
    related: list[Related] = field(default_factory=list)
    links_prompt: str | None = None  # None なら、まだ関連付けていない
    updated: str = ""  # カードか関連先を最後に更新した日（YYYY-MM-DD）
    changed: str = ""  # 本文が最後に変わった日（YYYY-MM-DD）。初めて見たメモはファイルの更新日時。空なら不明

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> NoteRecord:
        return cls(
            path=data["path"],
            body_hash=data["body_hash"],
            card=Card(**data["card"]),
            related=[Related(**r) for r in data.get("related", [])],
            links_prompt=data.get("links_prompt"),
            updated=data.get("updated", ""),
            changed=data.get("changed", ""),
        )


def state_dir(vault: Path) -> Path:
    return vault / STATE_DIR


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def init_state(vault: Path, config_text: str) -> bool:
    """.nightlybrain/ を作る。すでに設定ファイルがあれば何もしないで False を返す。"""
    d = state_dir(vault)
    config = d / "config.yaml"
    if config.exists():
        return False
    atomic_write(config, config_text)
    ensure_gitignore(vault)
    return True


def ensure_gitignore(vault: Path) -> None:
    """.nightlybrain/.gitignore に、git の対象外にするものが書かれているようにする。利用者が足した行は残す。"""
    path = state_dir(vault) / ".gitignore"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    missing = [line for line in GITIGNORE_LINES if line not in lines]
    if missing:
        atomic_write(path, "".join(line + "\n" for line in lines + missing))


def local_dir(vault: Path) -> Path:
    """この端末だけのものを置く場所。git の対象外であることを確かめてから返す。"""
    ensure_gitignore(vault)
    path = state_dir(vault) / LOCAL_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---- notes.jsonl -----------------------------------------------------------


def load_records(vault: Path) -> dict[str, NoteRecord]:
    path = state_dir(vault) / NOTES_FILE
    if not path.exists():
        return {}
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = NoteRecord.from_json(json.loads(line))
            records[record.path] = record
    return records


def save_records(vault: Path, records: dict[str, NoteRecord]) -> None:
    lines = [json.dumps(records[p].to_json(), ensure_ascii=False) for p in sorted(records)]
    atomic_write(state_dir(vault) / NOTES_FILE, "".join(line + "\n" for line in lines))


# ---- groups.json -----------------------------------------------------------


def load_groups(vault: Path) -> dict | None:
    path = state_dir(vault) / GROUPS_FILE
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_groups(vault: Path, data: dict) -> None:
    atomic_write(state_dir(vault) / GROUPS_FILE, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


# ---- rejected.json ---------------------------------------------------------


def pair(a: str, b: str) -> tuple[str, str]:
    """向きのないリンクの組。"""
    return (a, b) if a <= b else (b, a)


def load_rejected(vault: Path) -> set[tuple[str, str]]:
    """利用者が拒否したリンクの組。"""
    path = state_dir(vault) / REJECTED_FILE
    if not path.exists():
        return set()
    return {pair(a, b) for a, b in json.loads(path.read_text(encoding="utf-8"))["pairs"]}


def save_rejected(vault: Path, pairs: set[tuple[str, str]]) -> None:
    data = {"version": 1, "pairs": [list(p) for p in sorted(pairs)]}
    atomic_write(state_dir(vault) / REJECTED_FILE, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


# ---- discoveries.json ------------------------------------------------------


def load_discoveries(vault: Path) -> dict:
    """これまでの発見（items）と、AI に確かめさせた候補（checked。同じ候補を何度も送らないため）。"""
    path = state_dir(vault) / DISCOVERIES_FILE
    if not path.exists():
        return {"version": 1, "next_id": 1, "items": [], "checked": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save_discoveries(vault: Path, data: dict) -> None:
    atomic_write(state_dir(vault) / DISCOVERIES_FILE, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


# ---- history/ --------------------------------------------------------------


def new_run_id(vault: Path, now: datetime) -> str:
    """実行の ID（時刻、ミリ秒まで）。同じ ID の履歴がすでにあれば、1 ミリ秒ずつずらす。ロックの中で呼ぶ。"""
    while True:
        run_id = f"{now:%Y%m%d-%H%M%S}-{now.microsecond // 1000:03d}"
        if not (state_dir(vault) / HISTORY_DIR / f"{run_id}.json").exists():
            return run_id
        now += timedelta(milliseconds=1)


def save_history(vault: Path, run_id: str, data: dict) -> None:
    atomic_write(
        state_dir(vault) / HISTORY_DIR / f"{run_id}.json",
        json.dumps(data, ensure_ascii=False, indent=1) + "\n",
    )


def load_histories(vault: Path, prefix: str = "") -> list[dict]:
    """実行の記録を古い順に返す。prefix（例: "20261218"）で、ID の先頭が一致するものに絞る。"""
    d = state_dir(vault) / HISTORY_DIR
    files = sorted(d.glob(f"{prefix}*.json")) if d.exists() else []
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def latest_history(vault: Path) -> dict | None:
    d = state_dir(vault) / HISTORY_DIR
    files = sorted(d.glob("*.json")) if d.exists() else []
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


# ---- git -------------------------------------------------------------------


class GitError(RuntimeError):
    pass


def commit_state(vault: Path, message: str) -> str | None:
    """NightlyBrain が書いたもの（.nightlybrain/ と _NightlyBrain/）だけを、Vault の git にコミットする。

    メモや、利用者がステージした変更には触れない。Vault が git リポジトリの最上位でない（git で管理
    されていない、またはもっと大きなリポジトリの一部である）か、変更がなければ何もしない。
    コミットしたら短いハッシュを返す。
    """
    if shutil.which("git") is None:
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # GIT_DIR などで行き先を変えさせない

    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(vault), *args], capture_output=True, text=True, timeout=120, check=False, env=env
        )
        if check and result.returncode != 0:
            detail = result.stderr.strip()
            raise GitError(tr(f"git {args[0]} に失敗しました: {detail}", f"git {args[0]} failed: {detail}"))
        return result

    top = git("rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != vault.resolve():
        return None
    paths = [d for d in (STATE_DIR, OUTPUT_DIR) if (vault / d).exists()]
    if not paths:
        return None
    git("add", "--all", "--", *paths)
    if git("diff", "--cached", "--quiet", "--", *paths, check=False).returncode == 0:
        return None
    git("commit", "--quiet", "--message", message, "--only", "--", *paths)
    return git("rev-parse", "--short", "HEAD").stdout.strip()


# ---- ロック ----------------------------------------------------------------


class LockError(RuntimeError):
    pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def lock(vault: Path) -> Iterator[None]:
    """同じ Vault に対する同時実行を防ぐ。同じ端末で、持ち主のプロセスが消えたロックは取り除く。"""
    path = state_dir(vault) / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    host = current_host()
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            owner = path.read_text(encoding="utf-8").split()
            if len(owner) == 2 and owner[1] == host and owner[0].isdigit() and not _alive(int(owner[0])):
                path.unlink(missing_ok=True)
                continue
            raise LockError(tr(f"別の処理が実行中です（{path}）", f"Another run is in progress ({path})")) from None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {host}")
        break
    else:
        raise LockError(tr(f"ロックを取得できませんでした（{path}）", f"Could not acquire the lock ({path})"))
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
