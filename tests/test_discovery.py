"""発見（Phase 6）: 橋渡しと再発見。候補はプログラムが選び、codex（の偽物）が確かめ、引用を照合する。"""

import os
from datetime import date, datetime
from pathlib import Path

import pytest
from conftest import HOST, write_vault
from markdown_it import MarkdownIt
from typer.testing import CliRunner

from nightlybrain import cli
from nightlybrain.config import load_config
from nightlybrain.discovery import ANALOGY_PROMPT_VERSION, quote_found, stale_first, story_ok
from nightlybrain.pipeline import run_cycle
from nightlybrain.report import render_discoveries, report_path
from nightlybrain.store import load_discoveries, load_histories, load_records, save_discoveries, save_records

BRIDGE = "Mix/ゼロ知識証明と所有権.md"
BRIDGE_NOTES = {
    "Rust/所有権.md": "# 所有権\nRust の値には所有者が 1 つだけある。#rust #ownership\n",
    "Rust/借用.md": "# 借用\n参照は所有権を移さずに値を借りる。#rust #ownership\n",
    "Rust/ライフタイム.md": "# ライフタイム\n参照が有効な範囲をコンパイラが確かめる。#rust #ownership\n",
    "Sec/SQLi.md": "# SQLi\n文字列連結で SQL を組み立てると危険になる。#sqli #security\n",
    "Sec/UNION.md": "# UNION\nUNION ベースの SQLi で列を列挙する手順。#sqli #security\n",
    "Sec/プレースホルダ.md": "# プレースホルダ\nプレースホルダで SQLi を防ぐ方法をまとめた。#sqli #security\n",
    BRIDGE: "# 橋渡し\n所有権の考え方で、入力の検証を型に閉じ込めて SQLi を防げそうだ。#rust #sqli\n",
    "Private/秘密.md": "# 秘密\nSECRET-BRIDGE-5521 は送ってはいけない。#rust #sqli\n",
}


@pytest.fixture
def bridge_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for target in ("nightlybrain.config", "nightlybrain.store", "nightlybrain.cli"):
        monkeypatch.setattr(f"{target}.current_host", lambda: HOST)
    return write_vault(tmp_path / "vault", BRIDGE_NOTES)


def _run(vault: Path, fake, **kwargs):
    return run_cycle(vault, load_config(vault), run=fake, **kwargs)


def _discovery_prompts(fake) -> list[str]:
    return [p for p in fake.prompts if "<candidate " in p]


def test_bridge_is_found_checked_and_reported_once(bridge_vault: Path, fake) -> None:
    result = _run(bridge_vault, fake)
    assert [(d["kind"], d["notes"]) for d in result.discoveries] == [("bridge", [BRIDGE])]
    item = result.discoveries[0]
    assert item["id"] == "d1" and len(item["groups"]) == 2 and item["prompt"] == "bridge-v4"
    assert {p.split("/")[0] for p in item["via"]} == {"Rust", "Sec"}  # 両方の分野のメモを通してつながる
    assert quote_found(item["quote"], BRIDGE_NOTES[BRIDGE])
    report = report_path(bridge_vault, date.today()).read_text(encoding="utf-8")
    assert "## 発見" in report and "### 橋渡し" in report
    assert report.index("## 発見") < report.index("## 夜のあいだの変化") < report.index("## 詳しい記録")  # 発見を先に
    # 発見は、見出しや箇条書きでなく文章で書く。題名はメモへのリンクにする
    story = load_discoveries(bridge_vault)["items"][0]["story"]
    assert story.startswith("最近の『") and "』には「" in story
    assert "最近の『[" in report and "事実:" not in report and "仮説" not in report
    listing = (bridge_vault / "_NightlyBrain" / "discoveries" / "発見一覧.md").read_text(encoding="utf-8")
    assert "ゼロ知識証明と所有権" in listing
    # 観点ごとに分けて出す。まだ発見のない観点も、見出しは出す
    assert listing.index("## 再発見（0 件）") < listing.index("## 橋渡し（1 件）") < listing.index("## 類推（0 件）")
    assert "まだありません。" in listing
    assert "SECRET-BRIDGE-5521" not in "\n".join(fake.prompts)
    calls = fake.calls
    result = _run(bridge_vault, fake)
    assert fake.calls == calls and result.discoveries == []  # 確かめた候補は送り直さない


def test_unverified_quote_is_not_reported(bridge_vault: Path, fake) -> None:
    fake.quote = "メモのどこにも書かれていない、それらしい文"
    result = _run(bridge_vault, fake)
    assert result.discoveries == []
    (history,) = load_histories(bridge_vault)
    assert history["unverified"] == 1
    checked = load_discoveries(bridge_vault)["checked"]
    assert len(checked) == 1 and checked[0][:2] == ["bridge", BRIDGE]
    assert not (bridge_vault / "_NightlyBrain" / "discoveries").exists()


@pytest.mark.parametrize("via", [[], ["m1"], ["m1", "m2"], ["m99", "m98"]])
def test_bridge_must_name_notes_in_two_groups(bridge_vault: Path, fake, via: list[str]) -> None:
    fake.via = via  # m1、m2 は同じグループ、m99 などは存在しない
    result = _run(bridge_vault, fake)
    assert result.discoveries == []
    assert load_histories(bridge_vault)[0]["unverified"] == 1


def test_new_prompt_version_rejudges_and_replaces_old_result(bridge_vault: Path, fake) -> None:
    _run(bridge_vault, fake)
    data = load_discoveries(bridge_vault)
    data["checked"][0][-1] = "bridge-v1"  # 古い版で確かめたことにする
    data["items"][0]["prompt"] = "bridge-v1"
    save_discoveries(bridge_vault, data)
    fake.keep = False
    before = len(_discovery_prompts(fake))
    _run(bridge_vault, fake)
    assert len(_discovery_prompts(fake)) == before + 1
    data = load_discoveries(bridge_vault)
    assert data["items"] == []  # 新しい版で残さなかったので、古い版の結果も消える
    assert data["checked"] == [["bridge", BRIDGE, data["checked"][0][2], "bridge-v4"]]
    _run(bridge_vault, fake)
    assert len(_discovery_prompts(fake)) == before + 1


def test_rejected_candidate_is_not_reported(bridge_vault: Path, fake) -> None:
    fake.keep = False
    result = _run(bridge_vault, fake)
    assert result.discoveries == [] and len(_discovery_prompts(fake)) == 1
    assert len(load_discoveries(bridge_vault)["checked"]) == 1


def test_discovery_waits_for_budget_without_deferring(bridge_vault: Path, fake) -> None:
    result = _run(bridge_vault, fake, max_calls=3)  # カード、関連付け、命名で 1 回ずつ使い切る
    assert result.discoveries == [] and not result.deferred and _discovery_prompts(fake) == []
    result = _run(bridge_vault, fake, max_calls=3)
    assert len(result.discoveries) == 1


def test_renamed_bridge_keeps_its_discovery(bridge_vault: Path, fake) -> None:
    _run(bridge_vault, fake)
    (bridge_vault / BRIDGE).rename(bridge_vault / "Mix/改名.md")
    calls = fake.calls
    _run(bridge_vault, fake)
    data = load_discoveries(bridge_vault)
    assert data["items"][0]["notes"] == ["Mix/改名.md"] and data["checked"][0][1] == "Mix/改名.md"
    assert fake.calls == calls


def _age(vault: Path, path: str, day: str) -> None:
    records = load_records(vault)
    records[path].changed = day
    save_records(vault, records)


def test_changed_date_follows_the_body(vault: Path, fake) -> None:
    old = datetime(2025, 1, 2, 12, 0).timestamp()
    os.utime(vault / "Algo/LIS.md", (old, old))
    _run(vault, fake)
    records = load_records(vault)
    assert records["Algo/LIS.md"].changed == "2025-01-02"  # 初めて見たメモは、ファイルの更新日時
    assert records["Rust/所有権.md"].changed == date.today().isoformat()
    (vault / "Algo/LIS.md").write_text("# LIS\nO(N log N) の解法も書いた。#dp #algorithm\n", encoding="utf-8")
    os.utime(vault / "Algo/LIS.md", (old, old))  # 更新日時ではなく、本文の変化で決める
    _run(vault, fake)
    assert load_records(vault)["Algo/LIS.md"].changed == date.today().isoformat()


def test_recent_note_rediscovers_an_old_linked_note(vault: Path, fake) -> None:
    _run(vault, fake)
    _age(vault, "Rust/borrowing.md", "2025-01-01")
    (vault / "Rust/所有権.md").write_text(
        "# 所有権\nRust の値には所有者が 1 つだけある。今日はムーブを復習した。#rust #ownership\n", encoding="utf-8"
    )
    result = _run(vault, fake)
    pairs = {tuple(d["notes"]) for d in result.discoveries if d["kind"] == "rediscovery"}
    assert ("Rust/所有権.md", "Rust/borrowing.md") in pairs
    assert ("Daily/2026-12-01.md", "Rust/borrowing.md") in pairs  # 日記も最近のメモになる
    item = next(d for d in result.discoveries if d["notes"] == ["Rust/所有権.md", "Rust/borrowing.md"])
    assert item["old_changed"] == "2025-01-01"
    assert quote_found(item["quote"], (vault / "Rust/borrowing.md").read_text(encoding="utf-8"))
    (prompt,) = _discovery_prompts(fake)
    assert "今日はムーブを復習した" in prompt and "<old>" in prompt


def test_manually_linked_old_note_is_not_rediscovered(vault: Path, fake) -> None:
    _run(vault, fake)
    _age(vault, "Rust/borrowing.md", "2025-01-01")
    (vault / "Rust/所有権.md").write_text(
        "# 所有権\n[借用](borrowing.md) も見る。今日はムーブを復習した。#rust #ownership\n", encoding="utf-8"
    )
    result = _run(vault, fake)
    pairs = {tuple(d["notes"]) for d in result.discoveries}
    assert ("Rust/所有権.md", "Rust/borrowing.md") not in pairs


def test_quote_matching_ignores_spacing_and_markup() -> None:
    body = "# 見出し\n**所有権** は  Rust の\n中心にある。"
    assert quote_found("所有権は Rust の中心にある。", body)
    assert not quote_found("所有権は Go の中心にある。", body)
    assert not quote_found("ある。", body)  # 短すぎる引用は根拠にしない


def test_discoveries_are_escaped_in_markdown(bridge_vault: Path, fake) -> None:
    _run(bridge_vault, fake)
    data = load_discoveries(bridge_vault)
    data["items"][0]["fact"] = "[x](javascript:alert(1)) <img src=x onerror=alert(1)>"
    data["items"][0]["groups"][0]["name"] = "![[秘密]] **名前**"
    html = MarkdownIt("commonmark").render(render_discoveries(data["items"], {BRIDGE}))
    assert '<a href="javascript' not in html and "<img" not in html and "<strong>名前" not in html
    assert "（今はない）" in render_discoveries(data["items"], set())


def test_cli_lists_discoveries(bridge_vault: Path, fake) -> None:
    runner = CliRunner()
    result = runner.invoke(cli.app, ["discoveries", "--vault", str(bridge_vault)])
    assert result.exit_code == 0 and "まだありません" in result.output
    _run(bridge_vault, fake)
    result = runner.invoke(cli.app, ["discoveries", "--vault", str(bridge_vault)])
    assert result.exit_code == 0 and "■ 橋渡し（1 件）" in result.output
    assert "』には「" in result.output and "事実:" not in result.output  # 発見は文章で出す
    assert "■ 類推（0 件）" in result.output


def test_stale_first_rejudges_old_findings_first():
    """プロンプトの版を変えたら、前の版で発見になった候補から確かめ直す。並びはそれ以外は変えない。"""
    data = {
        "items": [
            {"kind": "analogy", "groups": [{"id": "g003"}, {"id": "g001"}], "prompt": "analogy-v0"},
            {"kind": "analogy", "groups": [{"id": "g002"}, {"id": "g004"}], "prompt": ANALOGY_PROMPT_VERSION},
        ]
    }
    pairs = [("g002", "g004"), ("g001", "g002"), ("g001", "g003"), ("g003", "g004")]
    ordered = stale_first(pairs, lambda p: ("analogy", *p), data)
    assert ordered == [("g001", "g003"), ("g002", "g004"), ("g001", "g002"), ("g003", "g004")]


def test_made_up_story_is_not_used(bridge_vault: Path, fake) -> None:
    """文章の中の題名や引用が、発見のメモや引用になければ使わず、記録から組み立てた文章で出す。"""
    fake.story_text = "最近の『どこにもないメモ』には「でっちあげの言葉」とありました。"
    _run(bridge_vault, fake)
    item = load_discoveries(bridge_vault)["items"][0]
    assert "story" not in item and item["story_prompt"] == "story-v1"  # 書き直させない
    report = report_path(bridge_vault, date.today()).read_text(encoding="utf-8")
    assert "どこにもないメモ" not in report and "でっちあげ" not in report
    assert "をつないでいます。" in report and "とあります。" in report
    stories = len([p for p in fake.prompts if "<finding " in p])
    _run(bridge_vault, fake)
    assert len([p for p in fake.prompts if "<finding " in p]) == stories


def test_story_checks_titles_and_quotes() -> None:
    item = {
        "kind": "bridge",
        "notes": ["Mix/橋.md"],
        "via": ["Rust/所有権.md"],
        "groups": [{"id": "g001", "name": "Rust"}],
        "quote": "所有権の考え方で、入力の検証を「型」に閉じ込める",
    }
    assert story_ok("『橋』は『Rust』と『所有権』をつなぎ、「入力の検証を「型」に閉じ込める」と書いています。", item)
    assert story_ok("『橋』には「所有権の考え方で、 入力の検証」とあります。", item)  # 空白の違いは見ない
    assert not story_ok("『橋』と『借用』がつながります。", item)  # 発見にないメモ
    assert not story_ok("『橋』には「入力を必ず検証する」とあります。", item)  # 引用にない言葉
    assert not story_ok("あ" * 401, item)


def test_note_that_became_private_is_not_narrated(bridge_vault: Path, fake) -> None:
    fake.story_text = "書かない"  # 1 回目の文章は捨てる（引用も題名もないので確かめは通る）
    _run(bridge_vault, fake)
    data = load_discoveries(bridge_vault)
    for item in data["items"]:
        item.pop("story_prompt", None)
        item.pop("story", None)
    save_discoveries(bridge_vault, data)
    note = bridge_vault / BRIDGE
    note.write_text("---\nnightlybrain: private\n---\n" + note.read_text(encoding="utf-8"), encoding="utf-8")
    before = len(fake.prompts)
    _run(bridge_vault, fake)
    assert not any("ゼロ知識証明と所有権" in p for p in fake.prompts[before:])  # 題名も送らない


def test_cli_writes_a_sentence_for_discoveries_without_story(bridge_vault: Path, fake) -> None:
    _run(bridge_vault, fake)
    data = load_discoveries(bridge_vault)
    data["items"][0].pop("story")
    save_discoveries(bridge_vault, data)
    result = CliRunner().invoke(cli.app, ["discoveries", "--vault", str(bridge_vault)])
    assert "『ゼロ知識証明と所有権』が、『" in result.output and "をつないでいます。" in result.output
    assert "事実:" not in result.output and "Mix/" not in result.output  # パスでなく題名で呼ぶ
