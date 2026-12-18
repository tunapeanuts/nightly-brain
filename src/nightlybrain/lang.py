"""書き出す言語（config.yaml の language）。既定は日本語。

NightlyBrain が書くもの（メモの管理領域、レポート、整理ノート、Discord への投稿、コマンドの出力、AI に書かせる文）を、
日本語か英語にする。言語は 1 回の実行のあいだ変わらないので、モジュールの変数に持つ。

- 日本語の文と英語の文は、tr で並べて書く（文の近くに両方があるほうが、直すときに食い違いにくい）。
- AI に書かせた文は、言語ごとにプロンプトの版を分ける（versioned）。言語を変えると、カードやグループの名前などを、
  新しい言語で書き直させる。日本語の版の名前は、英語に対応する前と同じにする（作り直しを起こさない）。
"""

from __future__ import annotations

from typing import Literal

Language = Literal["ja", "en"]
LANGUAGES: tuple[Language, ...] = ("ja", "en")

_language: Language = "ja"


def set_language(value: str) -> None:
    global _language
    if value not in LANGUAGES:
        raise ValueError(f"unknown language: {value!r}")
    _language = value  # type: ignore[assignment]


def language() -> Language:
    return _language


def is_en() -> bool:
    return _language == "en"


def tr(ja: str, en: str) -> str:
    """今の言語の文を返す。"""
    return en if _language == "en" else ja


def versioned(prompt: str) -> str:
    """AI に書かせた結果に記録する、プロンプトの版。英語では "-en" を付ける。"""
    return f"{prompt}-en" if _language == "en" else prompt


def chars(n: int) -> int:
    """AI に書かせる文の長さの上限（文字数）。英語は同じ内容に日本語の 2.5 倍ほどの文字を使う。"""
    return n * 5 // 2 if _language == "en" else n


def count(n: int, word: str, words: str | None = None) -> str:
    """英語の数と名詞（1 note、2 notes）。"""
    return f"{n} {word if n == 1 else (words or word + 's')}"
