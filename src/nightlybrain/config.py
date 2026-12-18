"""設定ファイル（.nightlybrain/config.yaml）の読み書きと検証。"""

from __future__ import annotations

import fnmatch
import os
import socket
from datetime import time as dtime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

STATE_DIR = ".nightlybrain"  # NightlyBrain の状態（git で同期する）
OUTPUT_DIR = "_NightlyBrain"  # 利用者が読む生成物
CONFIG_FILE = "config.yaml"

DEFAULT_EXCLUDE = [
    ".git/**",
    ".obsidian/**",
    ".notrium/**",
    ".nightlybrain/**",
    "_NightlyBrain/**",
    "_Configs/**",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VaultConfig(_Model):
    exclude: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDE))


class PrivacyConfig(_Model):
    local_only: list[str] = Field(default_factory=list)


class LLMConfig(_Model):
    provider: Literal["codex", "claude"] = "codex"  # 使う AI の CLI。codex（Codex CLI）か claude（Claude Code）
    command: str | None = None  # CLI の場所。None なら provider と同じ名前のコマンド
    model: str | None = None

    @property
    def model_label(self) -> str:
        return self.model or f"{self.provider}-default"


class LinksConfig(_Model):
    enabled: bool = False
    format: Literal["markdown", "wikilink"] = "markdown"
    max_per_note: int = Field(default=5, ge=1, le=20)
    max_per_log: int = Field(default=8, ge=1, le=20)  # 日記（log）と目次（index）のメモ
    heading: str = Field(default="関連メモ", pattern=r"^[^#\s][^\r\n]{0,39}$")  # 管理領域の見出し（## のあと）


class GroupsConfig(_Model):
    min_size: int = Field(default=3, ge=2)
    resolution: float = Field(default=1.0, gt=0)
    seed: int = 0


class BudgetConfig(_Model):
    max_calls_per_night: int = Field(default=10, ge=0)


class DiscordConfig(_Model):
    enabled: bool = False  # 毎晩の sleep のあと、Dream Report の要点を Discord に送る


class ScheduleConfig(_Model):
    time: str = Field(default="03:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")

    @property
    def at(self) -> dtime:
        hour, minute = self.time.split(":")
        return dtime(int(hour), int(minute))


class Config(_Model):
    host: str | None = None
    vault: VaultConfig = Field(default_factory=VaultConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    links: LinksConfig = Field(default_factory=LinksConfig)
    groups: GroupsConfig = Field(default_factory=GroupsConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    discord: DiscordConfig = Field(default_factory=DiscordConfig)


TEMPLATE = """\
# NightlyBrain の設定
# 実行する端末の名前。この端末以外では、整理の処理（index、sleep）を実行しない。
host: "{host}"

vault:
  # 分析から外すパス（Vault からの相対パス。* はフォルダをまたいで一致する）
  exclude:
{exclude}

privacy:
  # AI に送らないメモ（例: "Private/**"）。本文もタイトルも送らない。
  # メモの frontmatter に `nightlybrain: private` と書いても同じ扱いになる。
  local_only: []

llm:
  provider: "codex"    # 使う AI。"codex"（Codex CLI）か "claude"（Claude Code）
  command: null        # CLI の場所。null なら provider と同じ名前のコマンド
  model: null          # null なら、その CLI の既定のモデル

links:
  enabled: false       # メモの末尾の管理領域に、関連するメモへのリンクを書き込む。先に `nightlybrain links` で確かめる
  format: "markdown"   # または "wikilink"
  max_per_note: 5
  max_per_log: 8       # 日記と目次のメモ。いくつもの話題が書かれているので、話題ごとに選ぶ
  heading: "関連メモ"  # 管理領域の見出し

groups:
  min_size: 3
  resolution: 1.0
  seed: 0

budget:
  max_calls_per_night: 10  # 1 晩に AI を呼ぶ回数の上限。超えた分は次の晩に回す

schedule:
  # 定期実行（`nightlybrain schedule enable` で登録する）は、毎日この時刻のあと最初の起動で sleep を実行する。
  # 変えたら `nightlybrain schedule enable` をもう一度実行する
  time: "03:00"

discord:
  # 毎晩の sleep のあと、Dream Report の要点（書き出しと発見の文章）を Discord のチャンネルに送る。
  # 送り先の Webhook の URL は秘密なので、ここには書かない。`nightlybrain discord set` で、この端末にだけ保存する
  enabled: false
"""


def current_host() -> str:
    return socket.gethostname()


def config_path(vault: Path) -> Path:
    return vault / STATE_DIR / CONFIG_FILE


def render_default_config(host: str) -> str:
    exclude = "\n".join(f'    - "{p}"' for p in DEFAULT_EXCLUDE)
    return TEMPLATE.format(host=host, exclude=exclude)


def load_config(vault: Path) -> Config:
    data = yaml.safe_load(config_path(vault).read_text(encoding="utf-8")) or {}
    return Config.model_validate(data)


def find_vault(explicit: Path | None = None) -> Path | None:
    """明示されたパス、環境変数 NIGHTLYBRAIN_VAULT、現在のディレクトリから上へ、の順に探す。"""
    if explicit is not None:
        return explicit.expanduser().resolve()
    env = os.environ.get("NIGHTLYBRAIN_VAULT")
    if env:
        return Path(env).expanduser().resolve()
    here = Path.cwd().resolve()
    for d in (here, *here.parents):
        if config_path(d).is_file():
            return d
    return None


def matches(path: str, patterns: list[str]) -> bool:
    """Vault からの相対パス（/ 区切り）がパターンのどれかに一致するか。"""
    for pattern in patterns:
        if pattern.endswith("/"):
            pattern += "**"
        if fnmatch.fnmatchcase(path, pattern):
            return True
        # "Dir/**" は "Dir" 直下のファイルにも一致させる
        if pattern.endswith("/**") and path.startswith(pattern[:-2]):
            return True
    return False
