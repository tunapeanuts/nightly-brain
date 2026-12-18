import json

import pytest

from nightlybrain.ai import AIError, Card, Related, claude_events, clean, make_runner, parse_events, redact, short_ids
from nightlybrain.analyze import Group, diff_links, find_clusters, link_pairs, track_groups
from nightlybrain.store import NoteRecord


def _events(*items: dict) -> str:
    lines = [{"type": "thread.started"}]
    lines += [{"type": "item.completed", "item": item} for item in items]
    lines.append({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 1}})
    return "\n".join(json.dumps(x) for x in lines)


def test_parse_events_accepts_messages_and_known_warning() -> None:
    warning = {"type": "error", "message": "Code Mode is unavailable because code-mode host is disabled. ..."}
    usage = parse_events(_events(warning, {"type": "agent_message", "text": "{}"}))
    assert usage == {"input_tokens": 5, "output_tokens": 1}


@pytest.mark.parametrize("item_type", ["command_execution", "mcp_tool_call", "web_search", "file_change"])
def test_parse_events_rejects_tool_use(item_type: str) -> None:
    with pytest.raises(AIError):
        parse_events(_events({"type": item_type}))


def test_parse_events_rejects_other_errors() -> None:
    with pytest.raises(AIError):
        parse_events(_events({"type": "error", "message": "something else"}))


@pytest.mark.parametrize(
    "secret",
    [
        "sk-proj-AbCdEf0123456789xyz",
        "Bearer abc.DEF-123_xyz",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJl",
        'api_key="plain-value-123"',
        "refresh_token: r1-abcdef",
    ],
)
def test_secrets_are_redacted(secret: str) -> None:
    text = redact(f"401 Unauthorized ({secret}) rate limited")
    assert "[伏せ字]" in text and text.endswith(") rate limited")
    for part in ("sk-proj-AbCd", "abc.DEF", "eyJhbGci", "plain-value", "r1-abcdef"):
        assert part not in text


def test_codex_failure_message_hides_secrets(tmp_path) -> None:
    """codex が失敗したときの説明は記録に残るので、鍵やトークンに見える部分を伏せる。"""
    script = tmp_path / "codex"
    script.write_text(
        "#!/bin/sh\ncat >/dev/null\necho 'invalid key sk-proj-AbCdEf0123456789xyz for request' >&2\nexit 1\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    with pytest.raises(AIError) as info:
        make_runner("codex", str(script))("プロンプト", {"type": "object"})
    assert "sk-proj" not in str(info.value) and "invalid key [伏せ字] for request" in str(info.value)


def _claude(*events: dict, tools: list[str] | None = None, output: dict | None = None) -> str:
    """Claude Code の stream-json の出力。"""
    lines = [
        {
            "type": "system",
            "subtype": "init",
            "tools": ["StructuredOutput"] if tools is None else tools,
            "mcp_servers": [],
        },
        *events,
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": {"cards": []} if output is None else output,
            "usage": {
                "input_tokens": 2,
                "cache_creation_input_tokens": 30,
                "cache_read_input_tokens": 100,
                "output_tokens": 7,
            },
        },
    ]
    return "\n".join(json.dumps(x) for x in lines)


def _assistant(*blocks: dict) -> dict:
    return {"type": "assistant", "message": {"content": list(blocks)}}


def test_claude_events_return_the_structured_output() -> None:
    answer = _assistant({"type": "thinking", "thinking": "..."}, {"type": "tool_use", "name": "StructuredOutput"})
    output, usage = claude_events(_claude(answer, output={"cards": [1]}))
    assert output == {"cards": [1]}
    assert usage == {"input_tokens": 132, "cached_input_tokens": 100, "output_tokens": 7}


@pytest.mark.parametrize(
    "stdout",
    [
        _claude(_assistant({"type": "tool_use", "name": "Bash"})),
        _claude(_assistant({"type": "server_tool_use", "name": "web_search"})),
        _claude(tools=["StructuredOutput", "Read"]),
        _claude({"type": "system", "subtype": "hook_started", "hook_name": "SessionStart:startup"}),
    ],
    ids=["bash", "web", "tool-left-on", "hook"],
)
def test_claude_events_reject_tools_and_hooks(stdout: str) -> None:
    with pytest.raises(AIError):
        claude_events(stdout)


def test_claude_runner_sends_the_prompt_without_tools(tmp_path, monkeypatch) -> None:
    """偽の claude で、渡すフラグ、プロンプト、環境変数を確かめる。"""
    seen = tmp_path / "seen"
    result = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"ok": True}}
    script = tmp_path / "claude"
    script.write_text(
        f"#!/bin/sh\ncat > {seen}.stdin\nprintf '%s\\n' \"$@\" > {seen}.args\nenv > {seen}.env\n"
        f"echo '{json.dumps(result)}'\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/home/a/.claude")
    out = make_runner("claude", str(script))("メモの本文", {"type": "object"})
    assert out.output == {"ok": True}
    args = (tmp_path / "seen.args").read_text(encoding="utf-8").splitlines()
    assert args[args.index("--tools") + 1] == "" and "--safe-mode" in args and "--strict-mcp-config" in args
    assert "メモの本文" not in args and (tmp_path / "seen.stdin").read_text(encoding="utf-8") == "メモの本文"
    env = (tmp_path / "seen.env").read_text(encoding="utf-8")
    assert "CLAUDECODE" not in env and "CLAUDE_CODE_SESSION_ID" not in env and "CLAUDE_CONFIG_DIR=" in env


def test_claude_failure_message_hides_secrets(tmp_path) -> None:
    script = tmp_path / "claude"
    script.write_text(
        "#!/bin/sh\ncat >/dev/null\necho 'bad token sk-ant-oat01-AbCdEf0123456789' >&2\nexit 1\n", encoding="utf-8"
    )
    script.chmod(0o755)
    with pytest.raises(AIError) as info:
        make_runner("claude", str(script))("プロンプト", {"type": "object"})
    assert "sk-ant" not in str(info.value) and "[伏せ字]" in str(info.value)


def test_unknown_provider_is_refused() -> None:
    with pytest.raises(ValueError):
        make_runner("some-ai")


def test_email_addresses_in_ai_text_are_masked() -> None:
    """Claude Code はアカウントのメールアドレスを添えるので、AI が書いた文に紛れ込んでも伏せる。"""
    assert clean("連絡先は someone.name+x@example.co.jp です", 80) == "連絡先は [メールアドレス] です"
    assert clean("Rust の所有権", 80) == "Rust の所有権"


def test_short_ids_are_unique_and_stable() -> None:
    ids = short_ids(["a.md", "b.md"])
    assert len(set(ids.values())) == 2
    assert ids == short_ids(["a.md", "b.md"])


def _record(path: str, related: list[str], concepts: list[str]) -> NoteRecord:
    card = Card("topic", "", concepts, "cards-v2", "codex-default")
    return NoteRecord(path, "h", card, [Related(r, "") for r in related], "links-v1")


def _two_clusters() -> dict[str, NoteRecord]:
    records = {}
    for prefix, concept in (("a", "rust"), ("b", "sqli")):
        paths = [f"{prefix}{i}.md" for i in range(4)]
        for p in paths:
            records[p] = _record(p, [q for q in paths if q != p], [concept])
    records["lonely.md"] = _record("lonely.md", [], ["misc"])
    return records


def _find(records: dict[str, NoteRecord], previous: list[list[str]] = ()) -> list[list[str]]:
    return find_clusters(records, resolution=1.0, seed=0, previous=previous)


def test_clusters_are_deterministic() -> None:
    records = _two_clusters()
    first = _find(records)
    assert first == _find(records)
    assert [sorted(c) for c in first] == [
        [f"a{i}.md" for i in range(4)],
        [f"b{i}.md" for i in range(4)],
        ["lonely.md"],
    ]


def test_previous_partition_is_kept_when_nothing_changes() -> None:
    records = _two_clusters()
    first = _find(records)
    assert _find(records, first) == first


def _clusters(**groups: str) -> dict[str, list[str]]:
    """g001="a0 a1 a2" のような指定から、メンバーの一覧を作る。"""
    return {gid: [f"{m}.md" for m in spec.split()] for gid, spec in groups.items()}


def _records_for(*member_lists: list[str]) -> dict[str, NoteRecord]:
    return {p: _record(p, [], [p[0]]) for members in member_lists for p in members}


def test_first_tracking_numbers_groups_by_size() -> None:
    clusters = [["b0.md", "b1.md", "b2.md", "b3.md"], ["a0.md", "a1.md", "a2.md"]]
    groups, events, next_id = track_groups([], clusters, _records_for(*clusters), 1)
    assert [(g.id, g.center) for g in groups] == [("g001", "b0.md"), ("g002", "a0.md")]
    assert [e["type"] for e in events] == ["CREATED", "CREATED"]
    assert next_id == 3


def test_tracking_keeps_ids_and_reports_events() -> None:
    old = _clusters(
        g001="a0 a1 a2 a3",  # 1 件増える → UPDATED、名前は保つ
        g002="b0 b1 b2 b3 b4 b5",  # 半分に分かれる → SPLIT
        g003="c0 c1 c2",  # なくなる → REMOVED
        g004="x0 x1 x2",  # g005 とまとまる → MERGED
        g005="y0 y1 y2",
    )
    previous = [Group(gid, f"name-{gid}", ms[0], ms) for gid, ms in old.items()]
    clusters = [
        ["x0.md", "x1.md", "x2.md", "y0.md", "y1.md", "y2.md"],
        ["a0.md", "a1.md", "a2.md", "a3.md", "a4.md"],
        ["b0.md", "b1.md", "b2.md"],
        ["b3.md", "b4.md", "b5.md"],
        ["c0.md", "d0.md", "d1.md", "d2.md"],  # 新しいまとまり（c0 だけ g003 から）
    ]
    groups, events, next_id = track_groups(previous, clusters, _records_for(*clusters), 6)
    by_id = {g.id: g for g in groups}
    assert by_id["g001"].name == "name-g001" and "a4.md" in by_id["g001"].members
    assert set(by_id["g002"].members) == {"b0.md", "b1.md", "b2.md"}
    assert set(by_id["g004"].members) == {f"{p}{i}.md" for p in "xy" for i in range(3)}  # 係数が同じなら若い ID
    assert by_id["g004"].name != "name-g004"  # 係数 0.5 < 0.7 なので名前を付け直す
    assert "g003" not in by_id and "g005" not in by_id
    assert set(by_id["g006"].members) == {"b3.md", "b4.md", "b5.md"}
    assert set(by_id["g007"].members) == {"c0.md", "d0.md", "d1.md", "d2.md"}
    assert next_id == 8

    kinds = {(e["type"], e["group"]) for e in events}
    assert kinds == {
        ("UPDATED", "g001"),
        ("SPLIT", "g002"),
        ("REMOVED", "g003"),
        ("MERGED", "g004"),
        ("CREATED", "g007"),
    }
    split = next(e for e in events if e["type"] == "SPLIT")
    assert [x["group"] for x in split["into"]] == ["g002", "g006"]
    merged = next(e for e in events if e["type"] == "MERGED")
    assert [x["group"] for x in merged["from"]] == ["g004", "g005"]
    removed = next(e for e in events if e["type"] == "REMOVED")
    assert removed["destinations"] == {"g007": 1}
    updated = next(e for e in events if e["type"] == "UPDATED")
    assert updated["added"] == ["a4.md"] and updated["removed"] == []


def test_unchanged_groups_produce_no_events() -> None:
    clusters = [["a0.md", "a1.md", "a2.md"]]
    previous = [Group("g003", "keep", "a0.md", ["a0.md", "a1.md", "a2.md"])]
    groups, events, next_id = track_groups(previous, clusters, _records_for(*clusters), 9)
    assert groups == previous and events == [] and next_id == 9


def test_removed_ids_are_never_reused() -> None:
    previous = [Group("g001", "old", "a0.md", ["a0.md", "a1.md", "a2.md"])]
    clusters = [["z0.md", "z1.md", "z2.md"]]
    groups, _events, next_id = track_groups(previous, clusters, _records_for(*clusters), 2)
    assert [g.id for g in groups] == ["g002"] and next_id == 3


def test_links_are_undirected_and_diffed() -> None:
    before = link_pairs({"a.md": _record("a.md", ["b.md", "c.md"], []), "b.md": _record("b.md", ["a.md"], [])})
    assert set(before) == {("a.md", "b.md"), ("a.md", "c.md")}
    after = link_pairs({"a.md": _record("a.md", ["b.md"], []), "d.md": _record("d.md", ["a.md"], [])})
    events = diff_links(before, after)
    assert [(e["type"], e["a"], e["b"]) for e in events] == [
        ("LINK_ADDED", "a.md", "d.md"),
        ("LINK_REMOVED", "a.md", "c.md"),
    ]
