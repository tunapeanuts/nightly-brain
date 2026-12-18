"""発見（Phase 6）: 欠けたつながり（Knowledge Gap）と類推（Analogy）。

リンクのない 2 つのグループ（Rust と SQLi）を使う。codex（の偽物）は、それぞれのグループの最初のメモを証拠に挙げる。
"""

from datetime import date
from pathlib import Path

import pytest
from conftest import HOST, write_vault
from markdown_it import MarkdownIt
from typer.testing import CliRunner

from nightlybrain import cli
from nightlybrain.config import load_config
from nightlybrain.discovery import quote_found
from nightlybrain.pipeline import run_cycle
from nightlybrain.report import render_discoveries, report_path
from nightlybrain.store import load_discoveries, load_histories, save_discoveries

FAR_NOTES = {
    "Rust/所有権.md": "# 所有権\nRust の値には所有者が 1 つだけある。#rust #ownership\n",
    "Rust/借用.md": "# 借用\n参照は所有権を移さずに値を借りる。#rust #ownership\n",
    "Rust/ライフタイム.md": "# ライフタイム\n参照が有効な範囲をコンパイラが確かめる。#rust #ownership\n",
    "Sec/SQLi.md": "# SQLi\n文字列連結で SQL を組み立てると危険になる。#sqli #security\n",
    "Sec/UNION.md": "# UNION\nUNION ベースの SQLi で列を列挙する手順。#sqli #security\n",
    "Sec/プレースホルダ.md": "# プレースホルダ\nプレースホルダで SQLi を防ぐ方法をまとめた。#sqli #security\n",
    "Private/秘密.md": "# 秘密\nSECRET-FAR-8830 は送ってはいけない。#rust #sqli\n",
}


@pytest.fixture
def far_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for target in ("nightlybrain.config", "nightlybrain.store", "nightlybrain.cli"):
        monkeypatch.setattr(f"{target}.current_host", lambda: HOST)
    return write_vault(tmp_path / "vault", FAR_NOTES)


def _run(vault: Path, fake, **kwargs):
    return run_cycle(vault, load_config(vault), run=fake, **kwargs)


def _gap_prompts(fake) -> list[str]:
    return [p for p in fake.prompts if "<pairs>" in p]


def _analogy_prompts(fake) -> list[str]:
    return [p for p in fake.prompts if '<pair id="' in p]


def _by_kind(result) -> dict[str, list[dict]]:
    kinds: dict[str, list[dict]] = {}
    for d in result.discoveries:
        kinds.setdefault(d["kind"], []).append(d)
    return kinds


def test_gap_and_analogy_are_found_with_evidence_from_both_groups(far_vault: Path, fake) -> None:
    result = _run(far_vault, fake)
    kinds = _by_kind(result)
    assert set(kinds) == {"gap", "analogy"}
    for item in (kinds["gap"][0], kinds["analogy"][0]):
        assert len(item["groups"]) == 2
        assert {p.split("/")[0] for p in item["notes"]} == {"Rust", "Sec"}  # 各グループから 1 件ずつ
        for path, quote in zip(item["notes"], item["quotes"], strict=True):
            assert quote_found(quote, FAR_NOTES[path])
    assert kinds["gap"][0]["links"] == 0 and kinds["analogy"][0]["structure"] == "同じ構造"
    assert "SECRET-FAR-8830" not in "\n".join(fake.prompts)
    report = report_path(far_vault, date.today()).read_text(encoding="utf-8")
    assert "### 欠けたつながり" in report and "### 類推" in report
    found = report.split("## 夜のあいだの変化")[0]
    assert "』には「" in found and "g001「" not in found  # 文章で書く。グループの番号は出さない
    # 確かめた組は、もう聞かない
    gaps, analogies = len(_gap_prompts(fake)), len(_analogy_prompts(fake))
    assert (gaps, analogies) == (1, 1)
    _run(far_vault, fake)
    assert (len(_gap_prompts(fake)), len(_analogy_prompts(fake))) == (1, 1)


def test_gap_waits_until_groups_change_when_nothing_is_picked(far_vault: Path, fake) -> None:
    fake.keep = False
    result = _run(far_vault, fake)
    assert result.discoveries == [] and len(_gap_prompts(fake)) == 1
    assert load_discoveries(far_vault).get("gap_waiting")
    _run(far_vault, fake)
    assert len(_gap_prompts(fake)) == 1  # グループが同じなので聞き直さない
    (far_vault / "Rust/ムーブ.md").write_text("# ムーブ\n値を渡すと所有権が移る。#rust #ownership\n", "utf-8")
    _run(far_vault, fake)
    assert len(_gap_prompts(fake)) == 2  # グループの顔ぶれが変わったので、もう一度聞く
    assert len(_analogy_prompts(fake)) == 1  # 類推は、見せた組をすべて確かめたことにする


def test_old_gap_findings_go_when_the_new_version_picks_nothing(far_vault: Path, fake) -> None:
    """プロンプトの版を変えて確かめ直し、もう選ぶ組がないと言われたら、前の版の発見で選ばれなかったものを消す。"""
    _run(far_vault, fake)
    data = load_discoveries(far_vault)
    (gap,) = [x for x in data["items"] if x["kind"] == "gap"]
    gap["prompt"] = "gap-v0"
    data["checked"] = [[*k[:-1], "gap-v0"] if k[0] == "gap" else k for k in data["checked"]]
    save_discoveries(far_vault, data)
    fake.keep = False
    _run(far_vault, fake)
    assert len(_gap_prompts(fake)) == 2  # 古い版で確かめた組を、もう一度見せた
    kinds = [x["kind"] for x in load_discoveries(far_vault)["items"]]
    assert kinds == ["analogy"]  # 類推は今の版の発見なので残る


def test_note_ids_in_explanations_become_titles(far_vault: Path, fake) -> None:
    """codex が説明にメモの id を書いても、利用者には題名で見せる。見せていない id はそのまま。"""
    fake.override = {"fact": "n1 は n99 と同じ形をしている", "idea": "n1 を読み返す"}
    result = _run(far_vault, fake)
    assert {d["kind"] for d in result.discoveries} == {"gap", "analogy"}
    for item in result.discoveries:
        title = Path(item["notes"][0]).stem
        assert item["fact"] == f"「{title}」 は n99 と同じ形をしている" and item["idea"] == f"「{title}」 を読み返す"


@pytest.mark.parametrize(
    "override",
    [
        {"note_b": "n1"},  # 両方とも同じグループのメモ
        {"note_a": "n99"},  # 見せていないメモ
        {"quote_b": "メモのどこにも書かれていない、それらしい文"},
        {"fact": ""},
    ],
)
def test_evidence_must_be_checkable(far_vault: Path, fake, override: dict) -> None:
    fake.override = override
    result = _run(far_vault, fake)
    assert result.discoveries == []
    assert load_histories(far_vault)[0]["unverified"] == 2  # 欠けたつながりと類推の両方
    checked = {k[0] for k in load_discoveries(far_vault)["checked"]}
    assert checked == {"gap", "analogy"}  # 選んだ組は、確かめられなくても聞き直さない


def test_gap_outside_offered_pairs_is_ignored(far_vault: Path, fake) -> None:
    fake.prompts.clear()
    fake.override = {}
    original = fake._pairs

    def wrong_pair(prompt: str, schema: dict) -> dict:
        out = original(prompt, schema)
        for gap in out.get("gaps", []):
            gap["b"] = "g999"
        return out

    fake._pairs = wrong_pair
    result = _run(far_vault, fake)
    assert [d["kind"] for d in result.discoveries] == ["analogy"]
    assert "gap" not in {k[0] for k in load_discoveries(far_vault)["checked"]}


def test_pair_discoveries_are_escaped(far_vault: Path, fake) -> None:
    _run(far_vault, fake)
    items = load_discoveries(far_vault)["items"]
    for item in items:
        item["groups"][0]["name"] = "![[秘密]] **名前** <img src=x onerror=alert(1)>"
        item["fact"] = "[x](javascript:alert(1))"
        if item["kind"] == "analogy":
            item["structure"] = "<script>alert(1)</script>"
    html = MarkdownIt("commonmark").render(render_discoveries(items, set(FAR_NOTES)))
    assert "<img" not in html and "<script" not in html and '<a href="javascript' not in html
    assert "<strong>名前" not in html


def test_cli_lists_gap_and_analogy(far_vault: Path, fake) -> None:
    _run(far_vault, fake)
    result = CliRunner().invoke(cli.app, ["discoveries", "--vault", str(far_vault)])
    assert result.exit_code == 0 and "■ 欠けたつながり（1 件）" in result.output and "■ 類推（1 件）" in result.output
    assert result.output.count("』には「") == 2 and "根拠:" not in result.output  # 発見は文章で出す
