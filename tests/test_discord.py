"""Dream Report の要点を Discord に送る。本物の Discord には送らず、送る関数を差し替えて確かめる。"""

import json
import urllib.error
from datetime import date
from pathlib import Path

import pytest
from conftest import HOST
from typer.testing import CliRunner

from nightlybrain import cli, discord
from nightlybrain.ai import redact
from nightlybrain.discord import DiscordError, digest, discord_text, load_webhook, pack, save_webhook, send

URL = "https://discord.com/api/webhooks/123456789/AbCdEf-ghIJ_kl"


@pytest.fixture(autouse=True)
def config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "config-home"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    return home


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(discord, "http_post", lambda url, payload: sent.append((url, payload)))
    monkeypatch.setattr(discord.time, "sleep", lambda _s: None)
    return sent


def test_webhook_is_saved_outside_the_vault_for_the_owner_only(config_home: Path) -> None:
    path = save_webhook(URL + "\n")
    assert path == config_home / "nightlybrain" / "discord_webhook"
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert load_webhook() == URL
    path.chmod(0o644)
    with pytest.raises(DiscordError, match="chmod 600"):
        load_webhook()


@pytest.mark.parametrize(
    "url",
    ["http://discord.com/api/webhooks/1/x", "https://example.com/api/webhooks/1/x", "https://discord.com/api/x", ""],
)
def test_only_discord_webhook_urls_are_accepted(url: str) -> None:
    with pytest.raises(DiscordError):
        save_webhook(url)


def test_webhook_urls_are_redacted_in_errors() -> None:
    assert "AbCdEf" not in redact(f"<urlopen error {URL}?wait=true>") and "[伏せ字]" in redact(URL)


def test_text_does_not_ping_or_format() -> None:
    assert discord_text("**太字** ||秘密|| <@123> > 引用 # 見出し [x](y)") == (
        "\\*\\*太字\\*\\* \\|\\|秘密\\|\\| \\<@123\\> \\> 引用 \\# 見出し \\[x\\](y)"
    )
    assert discord_text("snake_case と _斜体_") == "snake_case と \\_斜体\\_"


def _run(discoveries: list[dict], **extra) -> dict:
    return {
        "started": "2026-12-18T03:00:00",
        "finished": "2026-12-18T03:01:00",
        "command": "sleep",
        "changes": {"added": ["a.md"], "changed": [], "removed": [], "renamed": {}},
        "events": [],
        "discoveries": discoveries,
        **extra,
    }


def _bridge(i: int, path: str = "Mix/橋.md") -> dict:
    return {
        "id": f"d{i}",
        "kind": "bridge",
        "notes": [path],
        "via": ["Rust/所有権.md"],
        "groups": [{"id": "g001", "name": "Rust"}, {"id": "g002", "name": "SQLi"}],
        "fact": "事実",
        "quote": "所有権で入力を閉じ込める",
        "story": f"『橋』が『Rust』と『SQLi』をつないでいます。（{i}）",
    }


def test_digest_sends_the_intro_and_stories_but_not_private_notes() -> None:
    allowed = {"Mix/橋.md", "Rust/所有権.md"}
    blocks = digest(date(2026, 12, 18), [_run([_bridge(1), _bridge(2, "Private/秘密.md")])], {}, allowed)
    text = "\n".join(blocks)
    assert text.startswith("**Dream Report 2026-12-18**\n夜のあいだに、新しいメモ 1 件を読みました。")
    assert "気づいたことが 1 件あります。" in text and "**橋渡し**\n『橋』が" in text
    assert "（2）" not in text and "秘密" not in text  # 対象外のメモが出てくる発見は送らない
    assert "a.md" not in text  # メモの一覧は送らない


def test_long_digest_is_split_and_capped() -> None:
    blocks = ["x" * 800] * 20
    messages = pack(blocks, date(2026, 12, 18))
    assert len(messages) == discord.MAX_MESSAGES and all(len(m) <= 2000 for m in messages)
    assert messages[-1].endswith("続きは、ローカルのレポート（NB-2026-12-18.md）にあります。")
    assert pack(["a", "b"], date(2026, 12, 18)) == ["a\n\nb"]


def test_send_never_pings(posted) -> None:
    save_webhook(URL)
    assert send(["1", "2"]) == 2
    assert [p["content"] for _, p in posted] == ["1", "2"]
    for url, payload in posted:
        assert url == URL and payload["allowed_mentions"] == {"parse": []} and payload["flags"] == 4


def test_send_without_webhook_fails() -> None:
    with pytest.raises(DiscordError, match="discord set"):
        send(["1"])


def test_http_errors_do_not_leak_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(request, timeout):
        raise urllib.error.URLError(f"cannot reach {request.full_url}")

    monkeypatch.setattr(discord.urllib.request, "urlopen", fail)
    with pytest.raises(DiscordError) as info:
        discord.http_post(URL, {"content": "x"})
    assert "AbCdEf" not in str(info.value)


def test_rate_limit_is_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen(request, timeout):
        calls.append(json.loads(request.data))
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many", {}, _Body(b'{"retry_after": 0.01}'))
        return Response()

    monkeypatch.setattr(discord.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(discord.time, "sleep", lambda _s: None)
    discord.http_post(URL, {"content": "x"})
    assert len(calls) == 2


class _Body:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self, *args) -> bytes:
        return self.data

    def close(self) -> None:
        pass


# ---- コマンド ----------------------------------------------------------------

runner = CliRunner()


def _enable(vault: Path) -> None:
    """config.yaml の discord.enabled を true にする（discord は設定の最後の節）。"""
    config = vault / ".nightlybrain" / "config.yaml"
    head, tail = config.read_text(encoding="utf-8").rsplit("  enabled: false", 1)
    config.write_text(head + "  enabled: true" + tail, encoding="utf-8")


def test_set_keeps_the_url_out_of_the_vault(vault: Path, config_home: Path) -> None:
    result = runner.invoke(cli.app, ["discord", "set"], input=URL + "\n")
    assert result.exit_code == 0, result.output
    assert URL not in result.output
    assert (config_home / "nightlybrain" / "discord_webhook").read_text(encoding="utf-8").strip() == URL
    assert not any("AbCdEf" in p.read_text(encoding="utf-8", errors="ignore") for p in vault.rglob("*") if p.is_file())


def test_sleep_posts_the_report_when_enabled(vault: Path, monkeypatch, fake, posted) -> None:
    monkeypatch.setattr("nightlybrain.pipeline.make_runner", lambda *_args: fake)
    monkeypatch.setattr("nightlybrain.cli.current_host", lambda: HOST)
    save_webhook(URL)
    result = runner.invoke(cli.app, ["sleep", "--vault", str(vault)])
    assert result.exit_code == 0 and posted == []  # 既定では送らない
    _enable(vault)
    result = runner.invoke(cli.app, ["sleep", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert "Discord に送りました" in result.output and len(posted) == 1
    assert posted[0][1]["content"].startswith(f"**Dream Report {date.today().isoformat()}**")
    assert "secret" not in posted[0][1]["content"]
    result = runner.invoke(cli.app, ["discord", "send", "--vault", str(vault)])  # 手で送り直す
    assert result.exit_code == 0 and len(posted) == 2


def test_failed_post_does_not_fail_the_night(vault: Path, monkeypatch, fake) -> None:
    monkeypatch.setattr("nightlybrain.pipeline.make_runner", lambda *_args: fake)
    monkeypatch.setattr("nightlybrain.cli.current_host", lambda: HOST)
    _enable(vault)
    result = runner.invoke(cli.app, ["sleep", "--vault", str(vault)])  # 送り先を設定していない
    assert result.exit_code == 0 and "Discord に送れませんでした" in result.output
