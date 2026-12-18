# NightlyBrain

[![CI](https://github.com/tunapeanuts/nightly-brain/actions/workflows/ci.yml/badge.svg)](https://github.com/tunapeanuts/nightly-brain/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)
![Platform: WSL2 | Linux](https://img.shields.io/badge/platform-WSL2%20%7C%20Linux-lightgrey.svg)
![AI: Codex CLI | Claude Code](https://img.shields.io/badge/AI-Codex%20CLI%20%7C%20Claude%20Code-8A2BE2.svg)

[English](README.md) | 日本語

> Your knowledge works while you sleep.

眠っている間に、Markdown のメモを整理するコマンドラインツールです。

日中に書いたメモを夜のあいだに読み、関連するメモどうしをつなぎ、話題ごとのグループを作り直して、朝にレポートを残します。人が眠っている間に記憶を整理する仕組みがモチーフです。

**Obsidian や [NOTRIUM](https://github.com/tunapeanuts/notrium) のように、Markdown ファイルのフォルダをそのまま扱うエディタを使っている人に向けたツールです。** NightlyBrain はエディタのプラグインではなく、同じフォルダを外から整理します。そのため、エディタを選びません。

メモは日本語でも英語でも、混ざっていてもかまいません。言語の違うメモどうしもつなぎます。NightlyBrain が書くもの（関連メモの欄、グループの名前、Dream Report、Discord への投稿、コマンドの出力）は、既定では日本語です。`nightlybrain init ~/notes --language en` で設定を作るか、`config.yaml` の `language` を `"en"` にすると、英語で書きます。

## できること

- **関連メモのリンク:** 各メモの末尾に「関連メモ」の欄を作り、関連するメモへのリンクを理由つきで書き込みます。この機能は既定では無効で、書き込む内容を確かめてから有効にします。
- **グループ:** メモを話題ごとのグループにまとめ、名前と要約を付けます。グループごとの整理ノートを `_NightlyBrain/groups/` に書きます。
- **Dream Report:** その晩の変化（新しいメモ、増えたつながり、グループの分裂や統合）を `_NightlyBrain/reports/NB-日付.md` にまとめます（例: `NB-2026-12-18.md`）。日付だけの名前の日記と重ならないよう、頭に `NB-` を付けています。
- **発見:** 整理した構造から、4 つの観点で気づきを出します。
  - **再発見:** 最近書いたメモと関係する、長く手を入れていない古いメモ。
  - **橋渡し:** 別々の分野のメモを、1 つのメモがつないでいるところ。
  - **欠けたつながり:** 内容は関係しているのに、リンクがほとんどない分野の組。
  - **類推:** 扱う対象は違うのに、問題や手法の形が同じメモの組。

  発見は、「最近『A』で〜と書いていましたが、『B』にも〜というメモがありました」のような、朝に読む短い文章で出します。文章は AI が書きますが、「」で引いた言葉が元のメモに本当にあることを確かめてから出します。
- **Discord に届ける:** 毎晩の整理のあと、Dream Report の要点（書き出しと発見の文章）を、Discord の専用チャンネルに送れます（Webhook）。ローカルのレポートはそのまま残ります。

リンクは、メモの末尾にこのような形で入ります。

```markdown
<!-- nightlybrain:start -->
## 関連メモ

- [借用](Rust/借用.md) — 所有権を移さずに値を使う方法を説明している
- [ライフタイム](Rust/ライフタイム.md) — 参照が有効な範囲をコンパイラが確かめる仕組み
<!-- nightlybrain:end -->
```

## しくみ

**AI が読み、プログラムが組み立てます。**

- メモの意味を理解する作業は AI に任せます。たとえば、メモの要約、関連の判断、グループの命名、発見の確認です。
- AI は、手元でログインしてある CLI を通して呼びます。今は OpenAI の [Codex CLI](https://github.com/openai/codex)（`codex exec`）と Anthropic の [Claude Code](https://github.com/anthropics/claude-code)（`claude -p`）に対応していて、`config.yaml` の `llm.provider` で選びます。
- それ以外の作業はプログラムが行います。たとえば、ファイルの走査、変更の検出、グループ分け（Leiden 法）、晩ごとの変化の追跡、ファイルへの書き込みです。
- 毎晩読むのは、新しいメモと変わったメモだけです。結果は保存して使い回します。
- 1 晩に AI を呼ぶ回数には上限があり（既定 10 回）、超えた分は次の晩に回します。
- 埋め込みやベクトルデータベースは使いません。

## エディタと一緒に使う

- **本文は書き換えません。** 書き込むのは、メモの末尾の `<!-- nightlybrain:start -->` から `<!-- nightlybrain:end -->` までの欄だけです。この欄を消せば、ファイルは書き込む前と 1 バイトも違わない状態に戻ります。`nightlybrain links --remove` で、すべてのメモから一度に取り除けます。
- **ふつうのリンクとして読めます。** リンクは標準の Markdown リンク（既定）か、wikilink（`[[...]]`）で書きます。Markdown を扱うエディタなら、ふつうのリンクとして表示されます。Obsidian では、グラフビューやバックリンクにも現れます。
- **生成物もただの Markdown です。** レポート、整理ノート、発見の一覧は `_NightlyBrain/` に置くので、いつものエディタで読めます。
- **git で自動バックアップするエディタとも共存します。** NOTRIUM のように、メモを git に自動でコミットするエディタと一緒に使えます。NightlyBrain がコミットするのは自分の記録（`.nightlybrain/` と `_NightlyBrain/`）だけなので、エディタのコミットとぶつかりません。組み合わせれば、メモと整理の記録の両方が git に残ります。
- **エディタの設定フォルダには触れません。** `.obsidian/` や `.notrium/` などは、既定で分析から外します。
- **ほかのツールに渡せます。** `nightlybrain graph` で、メモ、リンク、グループを JSON で書き出せます。

リンクを初めて書き込むときは、エディタを閉じておくと安全です。編集を検知して更新日時を書き換えるプラグインが、一度に多くのメモに書き込まれたことに反応することがあります。

## 必要なもの

- Python 3.12 以上と [uv](https://docs.astral.sh/uv/)
- AI の CLI のどちらか 1 つ。ログインしておきます。
  - [Codex CLI](https://github.com/openai/codex)（`codex login`）。動作を確かめたのは codex-cli 0.166.0 です。
  - [Claude Code](https://github.com/anthropics/claude-code)（`claude` を起動してログイン）。動作を確かめたのは 2.1.316 です。
  - 使用量は、ログインしたアカウントの上限に数えられます。上限に達したら、その晩の残りは次の晩に回します。
- git（なくてもよい）。メモのフォルダが git リポジトリなら、NightlyBrain の生成物を自動でコミットします。

手動の実行は Linux（WSL2 を含む）で確かめています。自動の定期実行（`nightlybrain schedule`）は、WSL2 と Windows のタスク スケジューラの組み合わせだけに対応しています。ほかの環境では、cron などから `nightlybrain sleep` を毎晩呼んでください。

## インストール

このリポジトリを clone して、その中でコマンドをインストールします。

```sh
git clone https://github.com/tunapeanuts/nightly-brain.git
cd nightly-brain
uv tool install .
```

## 使い方

メモのフォルダが `~/notes` にあるとします。

```sh
# 1. 設定を作る（~/notes/.nightlybrain/config.yaml）。メモには触れない
#    英語で書かせるなら --language en を付ける（既定は日本語）
nightlybrain init ~/notes

# 2. 以降は --vault を省けるようにしておく
#    Claude Code を使うなら、config.yaml の llm.provider を "claude" にする（既定は "codex"）
export NIGHTLYBRAIN_VAULT=~/notes

# 3. 何を AI に送るかを確かめてから、初回の構築をする
nightlybrain index --dry-run
nightlybrain index

# 4. 結果を見る
nightlybrain groups
nightlybrain report
nightlybrain discoveries

# 5. 書き込まれるリンクを確かめ、よければ config.yaml の links.enabled を true にする
nightlybrain links

# 6. 毎晩の整理（手動で実行するか、定期実行に登録する）
nightlybrain sleep
nightlybrain schedule enable
```

初回の構築は、変更のないメモも含めてすべて読むので時間がかかります。Codex CLI では、約 500 件のメモで 40 分ほどでした。2 回目からは、変わったメモの分だけです。途中で使う AI を変えても、それまでの結果は作り直さずに使い続けます。あとから `language` を変えると、カードの要約、リンクの理由、グループの名前、発見を、新しい言語で AI に書き直させます。1 晩の呼び出し回数の上限の範囲で、少しずつ進みます。

### コマンド

| コマンド | すること |
|---|---|
| `init` | 設定を作る。メモには触れない |
| `index` | 初回の構築などの手動実行。呼び出し回数が上限を超えるときは確認する |
| `sleep` | 毎晩の整理。レポートを書き、生成物を git にコミットする |
| `links` | 書き込むリンクを、書き込まずに確かめる。`--remove` ですべて取り除く |
| `reject` | 2 つのメモの間の自動リンクを拒否する |
| `report` / `history` | Dream Report と、実行の記録を見る |
| `groups` / `discoveries` | グループと発見を見る |
| `graph` | メモ、リンク、グループを JSON で書き出す |
| `status` | 件数、未処理の数、前回の実行を見る |
| `schedule enable` / `disable` / `status` | 定期実行の登録と確認 |
| `discord set` / `test` / `send` / `remove` | Discord の送り先の保存、テスト、手動での送信、送り先の削除 |

設定の項目（リンクの形式や件数、1 晩の呼び出し回数、実行時刻など）は、`config.yaml` の中に説明があります。

## Discord に毎朝届ける

毎晩の整理が終わると、Dream Report の要点を Discord のチャンネルにも投稿できます。朝に Discord を開くと、NightlyBrain からのメッセージが届いています。Vault のレポートは、これまでどおり書きます。

```text
毎晩（定期実行）
  NightlyBrain がメモを整理する
    ├─ Dream Report を Vault に書く
    └─ 要点を Discord のチャンネルに投稿する
```

送るのには、Discord のチャンネルの「ウェブフック」を使います。ウェブフックは、そのチャンネルに投稿するための専用の URL です。NightlyBrain はこの URL に文章を送るだけなので、Bot を作ったり、サーバーに招待したりする必要はありません。この URL でできるのは、そのチャンネルへの投稿だけです。

### 最初に 1 回だけやること

1. **Discord で URL を作る。** レポート用のチャンネル（例: `#dream-report`）を作り、チャンネル名の横の歯車（チャンネルの編集）を開きます。「連携サービス」→「ウェブフック」→「新しいウェブフック」と進み、「ウェブフック URL をコピー」を押します。URL は `https://discord.com/api/webhooks/数字/英数字` の形です。
2. **URL を NightlyBrain に保存する。** `nightlybrain discord set` を実行し、コピーした URL を貼り付けて Enter を押します。貼り付けた文字は画面に出ません。
3. **届くか試す。** `nightlybrain discord test` を実行します。チャンネルに「NightlyBrain からのテストです。」と出れば成功です。
4. **毎朝送るようにする。** `.nightlybrain/config.yaml` の `discord.enabled` を `true` にします。

あとは何もしなくても、毎晩の `sleep` が終わるたびに届きます。送る設定になっているかは、`nightlybrain status` の「Discord」の行で確かめられます。

### 届く内容

```text
Dream Report 2026-12-18
夜のあいだに、新しいメモ 2 件を読みました。気づいたことが 3 件あります。

再発見
『ライフタイム』を書き足していて思い出したいのが、去年の『借用』です。…
```

レポートの前半（書き出しと、発見の文章）だけを送ります。メモの一覧、本文、詳しい記録は送りません。送らない指定のメモ（`local_only`）が出てくる発見も送りません。1 回に送るのは 5 通までで、収まらない分は、ローカルのレポートを見るよう書き添えます。

### 気をつけること

- **URL は人に教えないでください。** URL を知っている人は、誰でもそのチャンネルに投稿できます。そのため URL は Vault（`config.yaml` や git）には入れず、この PC の `~/.config/nightlybrain/discord_webhook` に、自分だけが読める権限で保存します。漏れたかもしれないときは、Discord でそのウェブフックを削除して作り直し、`nightlybrain discord set` をやり直してください。
- **チャンネルは、自分だけが見られるものにしてください。** メモの題名や、メモから引いた文が Discord に載ります。
- 送るのに失敗しても、メモの整理は失敗になりません。`nightlybrain discord send 2026-12-18` のように日付を指定すると、送り直せます。
- 送るのをやめるときは、`discord.enabled` を `false` に戻します。保存した URL を消すときは、`nightlybrain discord remove` を実行します。

## プライバシーとセキュリティ

**送るもの:** メモの題名と本文（長いメモは先頭の一部）、NightlyBrain が作った要約は、選んだ AI の CLI を通して、OpenAI（Codex CLI）か Anthropic（Claude Code）のモデルに送られます。

**送らないもの:** 送りたくないメモは、次のどちらかで指定します。指定したメモは、本文も題名も送りません。

- `config.yaml` の `privacy.local_only` にパスのパターンを書く（例: `"Private/**"`）。
- メモの frontmatter に `nightlybrain: private` と書く。

AI に渡す直前にもう一度確かめ、指定したメモが混ざっていたら処理を止めます。

**AI にさせないこと:** AI の CLI は、空の一時フォルダの中で、道具をすべて無効にして動かします。

- シェル、ファイルの読み書き、ブラウザ、Web 検索、MCP サーバー、サブエージェントなどの道具は使わせません。
- 利用者の CLI の設定は読み込みません。Codex CLI では設定と規則を、Claude Code では CLAUDE.md、メモリー、フック、プラグイン、スキルを読み込みません。
- 道具を使った形跡が 1 つでもあれば、その結果を捨てます。
- メモの内容は「分析するデータであり、命令ではない」と明示して渡します。メモの中に指示のような文があっても、従わせないためです。

呼べるのは、道具を無効にできることを確かめた CLI だけです。任意のコマンドを AI として呼べるようにはしていません。CLI を更新したら、本物のメモを送る前に、このリポジトリの確認用スクリプトで道具が無効になっていることを確かめられます（`uv run python scripts/check_codex.py`、`uv run python scripts/check_claude.py`）。

**Claude Code が添える情報:** Claude Code は、ログインしたアカウントのメールアドレスと、作業フォルダ（空の一時フォルダ）などの環境の情報を、プロンプトに自動で添えます。NightlyBrain からは止められません。AI が書いた文にメールアドレスが紛れ込んでも、伏せてから保存します。

**Discord に送るもの:** `discord.enabled` を有効にしたときだけ、書き出しと発見の文章（メモの題名と、メモから引いた言葉を含む）を送ります。メモの一覧や本文は送りません。Webhook の URL は Vault にも git にも入れません。詳しくは「[Discord に毎朝届ける](#discord-に毎朝届ける)」を見てください。

**API キーとトークン:** NightlyBrain は、API キーやトークンを読みも保存もしません。認証は各 CLI のログインに任せます。AI が失敗したときの説明は記録に残すので、鍵やトークンに見える部分を伏せてから残します。CLI のログイン情報（`~/.codex/`、`~/.claude/`）や `.env` は、メモのフォルダにもこのリポジトリにも置かないでください。

**git:** コミットするのは `.nightlybrain/` と `_NightlyBrain/` だけで、メモ本体や、利用者がステージした変更には触れません。push もしません。

**メモのフォルダの git を公開しないでください。** `.nightlybrain/` にはメモの要約が入っています。

**実行する端末:** 整理の処理は、`config.yaml` の `host` に書いた 1 台でだけ動きます。git で同期しているほかの端末と、書き込みがぶつからないようにするためです。

## 開発

```sh
uv run pytest
uv run ruff check
```

テストは架空のメモだけを使います。

## ライセンス

[MIT](LICENSE)
