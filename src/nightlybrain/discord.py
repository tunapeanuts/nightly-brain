"""Dream Report の要点を、Discord のチャンネルに Webhook で送る。Discord にデータを送るのは、このモジュールだけ。

- 送るのは、書き出しの文章（読んだメモの数、つながりの増減、気づいたことの数）、保留、発見の文章だけ。
  メモの一覧や本文は送らない。出てくるメモが今の対象（local_only でない）でない発見は送らない。
- Webhook の URL は秘密なので、Vault（config.yaml や git）には置かない。この端末の設定フォルダに、
  持ち主だけが読める権限で保存する。URL は Discord の Webhook の形のものだけを受け付ける。
- メンションで人を呼ばない（allowed_mentions）。URL のプレビューを出さない（flags）。
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path

from . import __version__
from .ai import redact
from .discovery import item_paths
from .report import KINDS, intro_sentence, net_links, pending_line, story_text, unique

WEBHOOK = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/\d+/[\w-]+$")
MESSAGE_MAX_CHARS = 1900  # Discord の上限は 2000 字。余裕を持たせる
MAX_MESSAGES = 5  # 1 回に送るメッセージの上限。超えた発見は、件数だけ知らせる
SUPPRESS_EMBEDS = 1 << 2
USER_AGENT = f"NightlyBrain/{__version__}"

Post = Callable[[str, dict], None]


class DiscordError(RuntimeError):
    pass


# ---- Webhook の URL ----------------------------------------------------------


def secret_path() -> Path:
    """Webhook の URL を保存するファイル（Vault の外）。"""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "nightlybrain" / "discord_webhook"


def save_webhook(url: str) -> Path:
    url = url.strip()
    if not WEBHOOK.match(url):
        raise DiscordError("Discord の Webhook の URL（https://discord.com/api/webhooks/...）ではありません")
    path = secret_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(url + "\n")
    path.chmod(0o600)
    return path


def load_webhook() -> str | None:
    """保存した URL。ないときは None。持ち主以外も読める権限なら、使わずにエラーにする。"""
    path = secret_path()
    if not path.is_file():
        return None
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise DiscordError(f"{path} を持ち主以外も読めます。`chmod 600 {path}` を実行してください")
    url = path.read_text(encoding="utf-8").strip()
    if not WEBHOOK.match(url):
        raise DiscordError(f"{path} の中身が Discord の Webhook の URL ではありません")
    return url


def remove_webhook() -> bool:
    path = secret_path()
    if path.is_file():
        path.unlink()
        return True
    return False


# ---- 送る文章 ----------------------------------------------------------------

_MARKUP = re.compile(r"([\\`*~|>#\[\]<])|(?<![^\W_])_|_(?![^\W_])")


def discord_text(value: str) -> str:
    """Discord の書式（強調、取り消し線、ネタバレ、引用、見出し、リンク、メンション）として読まれないよう打ち消す。"""
    return _MARKUP.sub(lambda m: "\\" + m.group(0), " ".join(str(value).split()))


def digest(day: date, runs: Sequence[dict], stories: Mapping[str, str], allowed: set[str]) -> list[str]:
    """Discord に送る段落。allowed は今の対象のメモのパスで、ほかのメモが出てくる発見は送らない。"""
    added = unique([p for r in runs for p in r.get("changes", {}).get("added", [])])
    changed = [p for p in unique([p for r in runs for p in r.get("changes", {}).get("changed", [])]) if p not in added]
    link_added, link_removed = net_links(runs)
    found = [
        {**x, "story": stories.get(x["id"], x.get("story"))}
        for r in runs
        for x in r.get("discoveries", [])
        if all(p in allowed for p in item_paths(x))
    ]
    intro = intro_sentence(len(added), len(changed), len(link_added), len(link_removed), len(found))
    blocks = [f"**Dream Report {day.isoformat()}**\n{intro}"]
    if pending := pending_line(runs[-1]):
        blocks.append(pending)
    for kind, (label, _about) in KINDS.items():
        mine = [x for x in found if x["kind"] == kind]
        for i, item in enumerate(mine):
            head = f"**{label}**\n" if i == 0 else ""
            blocks.append(head + discord_text(story_text(item)))
    if found:
        blocks.append("-# 文章は AI が書いています。「」の中は、メモからそのまま引いた言葉です。")
    return blocks


def pack(blocks: Sequence[str], day: date) -> list[str]:
    """段落を、Discord の 1 メッセージに収まる大きさにまとめる。多すぎる分は、件数だけ知らせる。"""
    messages: list[str] = []
    current = ""
    for block in blocks:
        block = block[:MESSAGE_MAX_CHARS]
        if current and len(current) + 2 + len(block) > MESSAGE_MAX_CHARS:
            if len(messages) == MAX_MESSAGES - 1:
                rest = f"続きは、ローカルのレポート（NB-{day.isoformat()}.md）にあります。"
                messages.append(f"{current}\n\n{rest}")  # MESSAGE_MAX_CHARS に余裕があるので 2000 字に収まる
                return messages
            messages.append(current)
            current = ""
        current = f"{current}\n\n{block}" if current else block
    if current:
        messages.append(current)
    return messages


# ---- 送る --------------------------------------------------------------------


def http_post(url: str, payload: dict) -> None:
    """Webhook に 1 メッセージを送る。混み合っているときは、言われた時間だけ待って 2 回まで送り直す。"""
    body = json.dumps(payload).encode("utf-8")
    for _ in range(3):
        request = urllib.request.Request(
            url + "?wait=true",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(request, timeout=30):
                return
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                try:
                    wait = float(json.loads(exc.read().decode("utf-8")).get("retry_after", 1))
                except (ValueError, AttributeError):
                    wait = 1.0
                time.sleep(min(wait, 30))
                continue
            raise DiscordError(f"Discord が {exc.code} を返しました: {redact(exc.reason or '')}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DiscordError(f"Discord に送れませんでした: {redact(str(exc))}") from exc
    raise DiscordError("Discord が混み合っていて送れませんでした")


def send(messages: Sequence[str], url: str | None = None, post: Post | None = None) -> int:
    """メッセージを順に送る。返すのは送った数。"""
    post = post or http_post
    url = url or load_webhook()
    if url is None:
        raise DiscordError("Webhook の URL がありません。`nightlybrain discord set` で設定してください")
    for i, content in enumerate(messages):
        if i:
            time.sleep(0.5)
        post(
            url,
            {
                "content": content,
                "username": "NightlyBrain",
                "allowed_mentions": {"parse": []},  # @everyone などで人を呼ばない
                "flags": SUPPRESS_EMBEDS,  # 引用の中の URL のプレビューを出さない
            },
        )
    return len(messages)
