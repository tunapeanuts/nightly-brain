"""英語で書き出すレポート、整理ノート、発見の一覧、Discord の文章。データは架空のもの。"""

import re
from datetime import date
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from nightlybrain import discord
from nightlybrain.ai import NAMES_PROMPT_VERSION, Card
from nightlybrain.analyze import Group
from nightlybrain.discord import DiscordError, digest, pack, save_webhook, send
from nightlybrain.lang import set_language, versioned
from nightlybrain.report import (
    discovery_lines,
    intro_sentence,
    pending_line,
    render,
    render_discoveries,
    render_group,
    render_group_index,
    story_text,
    write_discovery_notes,
    write_group_notes,
)
from nightlybrain.store import NoteRecord

JAPANESE = re.compile(r"[ぁ-んァ-ヶ一-龠]")
JAPANESE_MARKS = re.compile(r"[『』「」（）、。]")  # 日本語の文に使う記号。英語の出力に残ってはいけない
DAY = date(2026, 12, 18)
EVIL = "Evil/[x](javascript:alert(1)).md"


@pytest.fixture(autouse=True)
def english(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    set_language("en")


def _assert_english(value: str) -> None:
    assert not JAPANESE.search(value), JAPANESE.search(value)
    assert not JAPANESE_MARKS.search(value), JAPANESE_MARKS.search(value)


def _items() -> list[dict]:
    return [
        {
            "id": "d1",
            "date": "2026-12-17",
            "kind": "rediscovery",
            "notes": ["Rust/Lifetimes.md", "Rust/Borrowing.md"],
            "old_changed": "2025-01-02",
            "fact": "Both notes explain how references stay valid",
            "quote": "A reference must never outlive its owner",
            "idea": "Comparing the two might be worthwhile",
        },
        {
            "id": "d2",
            "date": "2026-12-18",
            "kind": "bridge",
            "notes": ["Mix/Sandboxing.md"],
            "via": ["Rust/Ownership.md", "Security/SQL injection.md"],
            "groups": [{"id": "g001", "name": "Rust"}, {"id": "g002", "name": "Web security"}],
            "fact": "The note uses ownership to reason about untrusted input.",
            "quote": "Ownership keeps untrusted input contained",
            "story": "『Sandboxing』 connects 『Rust』 and 『Web security』: it says 「keeps untrusted input」.",
        },
        {
            "id": "d3",
            "date": "2026-12-18",
            "kind": "gap",
            "notes": ["Algo/Knapsack.md", "Life/Budget.md"],
            "quotes": ["maximize value under a weight limit", "spend within a monthly limit"],
            "groups": [{"id": "g003", "name": "Algorithms"}, {"id": "g004", "name": "Money"}],
            "links": 1,
            "fact": "Both are about choosing under a limit.",
            "idea": "A link between them could help.",
        },
        {
            "id": "d4",
            "date": "2026-12-18",
            "kind": "analogy",
            "notes": ["Algo/Gradient descent.md", "Life/Habits.md"],
            "quotes": ["take small steps downhill", "improve a little every day"],
            "groups": [{"id": "g003", "name": "Algorithms"}, {"id": "g005", "name": "Life"}],
            "structure": "small repeated updates that converge",
            "fact": "Both improve step by step.",
        },
    ]


def _runs() -> list[dict]:
    first = {
        "started": "2026-12-18T03:00:00",
        "finished": "2026-12-18T03:01:15",
        "command": "index",
        "changes": {
            "added": [f"Inbox/idea {i}.md" for i in range(32)],
            "changed": ["Rust/Lifetimes.md"],
            "removed": ["Old/gone.md"],
            "renamed": {"Old/before.md": "New/after.md"},
        },
        "events": [
            {"type": "CREATED", "group": "g010", "name": "Cooking", "size": 3, "sources": {"g001": 2, "g002": 1}},
            {"type": "REMOVED", "group": "g003", "name": "Drafts", "size": 4, "destinations": {"g010": 3}},
            {
                "type": "SPLIT",
                "group": "g004",
                "name": "Misc",
                "size": 5,
                "into": [{"group": "g012", "name": "Tea", "size": 2}, {"group": "g013", "name": "Coffee", "size": 3}],
            },
            {
                "type": "MERGED",
                "group": "g014",
                "name": "Travel",
                "size": 6,
                "from": [{"group": "g005", "name": "Trains", "size": 3}, {"group": "g006", "name": "Maps", "size": 3}],
            },
            {
                "type": "UPDATED",
                "group": "g001",
                "name": "Rust",
                "size": 9,
                "previous_name": "Rust basics",
                "added": [f"Rust/{i}.md" for i in range(12)],
                "removed": ["Rust/old.md"],
            },
            {"type": "LINK_ADDED", "a": "a.md", "b": "b.md", "reason": "Both describe caching"},
            {"type": "LINK_REMOVED", "a": "c.md", "b": "d.md"},
        ],
        "discoveries": _items()[:2],
        "unverified": 1,
        "calls": [
            {"task": "cards", "items": 3, "usage": {"input_tokens": 12345, "output_tokens": 678}},
            {"task": "links", "items": 1, "usage": {}, "error": "timed out"},
        ],
        "link_writes": [{"path": "a.md", "action": "added"}, {"path": "b.md", "action": "removed"}],
        "notes": 50,
        "eligible": 48,
        "groups": 7,
    }
    second = {
        "started": "2026-12-18T04:00:00",
        "finished": "2026-12-18T04:00:30",
        "command": "sleep",
        "changes": {"added": [], "changed": ["Life/Budget.md"], "removed": [], "renamed": {}},
        "events": [],
        "discoveries": _items()[2:],
        "calls": [],
        "link_skips": [{"path": "e.md", "reason": "the file is read-only"}],
        "pending": 3,
        "unnamed": 1,
        "deferred": True,
        "max_calls": 10,
        "notes": 51,
        "eligible": 49,
        "groups": 7,
    }
    return [first, second]


def test_dream_report_is_in_english() -> None:
    md = render(DAY, _runs())
    _assert_english(md)
    assert md.startswith("# Dream Report 2026-12-18\n")
    assert "Overnight, I read 32 new notes and 2 changed notes." in md
    assert "I found 1 new link between notes, and 1 link went away. I noticed 4 things." in md
    assert "nightly limit on AI calls (10)" in md and "3 notes and 1 group" in md
    for heading in ("## Discoveries", "### Rediscovery", "### Knowledge gap", "## Changes overnight", "## Details"):
        assert f"\n{heading}\n" in md
    assert "I left out 1 discovery because I couldn't find its quote in your notes." in md
    assert ", and 2 more." in md  # 新しいメモの一覧は MAX_ITEMS 件まで
    assert "Groups g005 *Trains* (3 notes) and g006 *Maps* (3 notes) merged into g014 *Travel* (6 notes)." in md
    assert "g001 *Rust* (9 notes, formerly *Rust basics*): joined " in md
    assert "- 03:00 index: 2 AI calls (12,345 input / 678 output tokens), 1 min 15 s" in md
    assert "- 04:00 sleep: 0 AI calls, 30 s" in md


def test_short_sentences_use_singular_and_plural() -> None:
    assert intro_sentence(1, 0, 0, 0, 1) == "Overnight, I read 1 new note. I noticed 1 thing."
    assert (
        intro_sentence(0, 0, 0, 2, 0)
        == "There were no new or changed notes overnight. 2 links between notes went away."
    )
    assert pending_line({"unnamed": 2}) == "Postponed to the next night: 2 groups still waiting to be processed."
    assert (
        pending_line({"halted": True, "pending": 1})
        == "Postponed to the next night: 1 note, because an AI call failed."
    )
    assert pending_line({}) is None
    assert "but there is only 1 link between their notes." in story_text(_items()[2])
    assert "but there are no links between their notes." in story_text({**_items()[2], "links": 0})


def test_group_notes_and_index_are_in_english() -> None:
    card = Card("topic", "How ownership works", ["rust", "ownership"], "cards-v1", "model")
    records = {p: NoteRecord(p, "hash", card) for p in ("Rust/Ownership.md", "Rust/Borrowing.md")}
    named = Group(
        "g001",
        "Rust ownership",
        "Rust/Ownership.md",
        sorted(records),
        "Notes on Rust.",
        versioned(NAMES_PROMPT_VERSION),
    )
    provisional = Group("g002", "rust / ownership", "Rust/Borrowing.md", ["Rust/Borrowing.md"])
    for md in (
        render_group(named, records),
        render_group(provisional, records),
        render_group_index([named, provisional]),
    ):
        _assert_english(md)
    assert "- Group g001, 2 notes\n" in render_group(named, records)
    assert "provisional name" in render_group(provisional, records)
    assert "(1 note)" in render_group_index([named, provisional])


def test_discoveries_list_is_in_english() -> None:
    items = _items()
    md = render_discoveries(items, {"Rust/Lifetimes.md", "Mix/Sandboxing.md", "Rust/Ownership.md"})
    _assert_english(md)
    assert "## Bridge (1)" in md and "## Analogy (1)" in md
    assert "*Rust/Borrowing.md* (no longer exists)" in md  # 今はないメモはリンクにしない
    one = render_discoveries(items[:1], set())
    _assert_english(one)
    assert one.count("None yet.") == 3


@pytest.mark.parametrize("index", range(4))
def test_program_made_stories_are_in_english(index: int) -> None:
    item = _items()[index]
    item.pop("story", None)
    _assert_english("\n".join(discovery_lines(item)))
    _assert_english(story_text(item))
    _assert_english(discord._story(item))


def test_story_marks_are_converted() -> None:
    item = {
        **_items()[1],
        "quote": "「所有権」で入力を閉じ込める",  # 日本語のメモからの引用（わざと日本語にする）
        "story": "Lately 『Sandboxing』 links 『Rust』 and 『Web security』. It says 「「所有権」で入力を閉じ込める」. "
        "See 『Sandboxing』 again.",
    }
    (markdown,) = [x for x in discovery_lines(item) if x]
    assert markdown == (
        "Lately *[Sandboxing](../../Mix/Sandboxing.md)* links *Rust* and *Web security*. "
        "It says “「所有権」で入力を閉じ込める”. See *Sandboxing* again."
    )
    assert story_text(item) == (
        "Lately ‘Sandboxing’ links ‘Rust’ and ‘Web security’. It says “「所有権」で入力を閉じ込める”. "
        "See ‘Sandboxing’ again."
    )
    assert discord._story(item) == (
        "Lately *Sandboxing* links *Rust* and *Web security*. It says “「所有権」で入力を閉じ込める”. "
        "See *Sandboxing* again."
    )
    html = MarkdownIt("commonmark").render(markdown)
    assert '<em><a href="../../Mix/Sandboxing.md">Sandboxing</a></em>' in html


def test_malicious_titles_are_escaped_in_english() -> None:
    story = "『[x](javascript:alert(1))』 connects 『**Rust**』 and 『Web security』, "
    story += "saying 「<img src=x onerror=alert(1)>」."
    item = {
        **_items()[1],
        "notes": [EVIL],
        "groups": [{"id": "g001", "name": "**Rust**"}, {"id": "g002", "name": "Web security"}],
        "quote": "<img src=x onerror=alert(1)>",
        "story": story,
    }
    plain = {k: v for k, v in item.items() if k != "story"}
    for x in (item, plain):
        for existing in (None, set()):
            html = MarkdownIt("commonmark").render("\n".join(discovery_lines(x, existing)))
            hrefs = re.findall(r'href="([^"]*)"', html)
            assert all(h.startswith("../../") for h in hrefs)  # リンクは記録にあるメモへの相対パスだけ
            assert ("../../Evil/%5Bx%5D%28javascript:alert%281%29%29.md" in hrefs) == (existing is None)
            assert "<img" not in html and "<strong>" not in html
        (markdown,) = [line for line in discovery_lines(x) if line]
        assert "*[\\[x\\](javascript:alert(1))](../../Evil/%5Bx%5D%28javascript:alert%281%29%29.md)*" in markdown
        text = discord._story(x)
        assert "*\\[x\\](javascript:alert(1))*" in text and "\\*\\*Rust\\*\\*" in text and "\\<img" in text


def test_discord_digest_and_messages_are_in_english() -> None:
    allowed = {p for x in _items() for p in [*x["notes"], *x.get("via", [])]}
    blocks = digest(DAY, _runs(), {}, allowed)
    for block in blocks:
        _assert_english(block)
    assert blocks[0] == (
        "**Dream Report 2026-12-18**\nOvernight, I read 32 new notes and 2 changed notes. "
        "I found 1 new link between notes, and 1 link went away. I noticed 4 things."
    )
    assert "**Bridge**\n*Sandboxing* connects *Rust* and *Web security*: it says “keeps untrusted input”." in blocks
    messages = pack(["x" * 800] * 20, DAY)
    assert messages[-1].endswith("The rest is in the local report (NB-2026-12-18.md).")
    with pytest.raises(DiscordError) as bad:
        save_webhook("https://example.com/api/webhooks/1/x")
    with pytest.raises(DiscordError) as missing:
        send(["x"])
    for exc in (bad.value, missing.value):
        _assert_english(str(exc))
    assert "nightlybrain discord set" in str(missing.value)


def _group(gid: str, name: str) -> Group:
    return Group(gid, name, "Rust/Ownership.md", ["Rust/Ownership.md"], "", None)


def test_index_files_follow_the_language(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    groups_dir = vault / "_NightlyBrain" / "groups"
    found_dir = vault / "_NightlyBrain" / "discoveries"
    records: dict[str, NoteRecord] = {}
    # 利用者のファイル。同じ名前でも、別のフォルダにあるものや一覧でないものは消さない
    for path in (vault / "Groups.md", vault / "グループ一覧.md", groups_dir / "my notes.md", found_dir / "mine.md"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("mine", encoding="utf-8")

    set_language("ja")
    write_group_notes(vault, [_group("g001", "Rust"), _group("g002", "Tea")], records)
    write_discovery_notes(vault, _items(), set())
    assert (groups_dir / "グループ一覧.md").is_file() and (found_dir / "発見一覧.md").is_file()

    set_language("en")
    write_group_notes(vault, [_group("g001", "Rust")], records)
    write_discovery_notes(vault, _items(), set())
    assert sorted(p.name for p in groups_dir.iterdir()) == ["Groups.md", "g001 Rust.md", "my notes.md"]
    assert sorted(p.name for p in found_dir.iterdir()) == ["Discoveries.md", "mine.md"]
    _assert_english((groups_dir / "Groups.md").read_text(encoding="utf-8"))

    set_language("ja")
    write_group_notes(vault, [_group("g001", "Rust")], records)
    write_discovery_notes(vault, _items(), set())
    assert sorted(p.name for p in groups_dir.iterdir()) == ["g001 Rust.md", "my notes.md", "グループ一覧.md"]
    assert sorted(p.name for p in found_dir.iterdir()) == ["mine.md", "発見一覧.md"]
    for path in (vault / "Groups.md", vault / "グループ一覧.md", groups_dir / "my notes.md", found_dir / "mine.md"):
        assert path.read_text(encoding="utf-8") == "mine"


def test_a_folder_with_the_other_index_name_is_left_alone(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    folder = vault / "_NightlyBrain" / "groups" / "グループ一覧.md"
    folder.mkdir(parents=True)
    write_group_notes(vault, [_group("g001", "Rust")], {})
    assert folder.is_dir() and (folder.parent / "Groups.md").is_file()
