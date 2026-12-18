# NightlyBrain

[![CI](https://github.com/tunapeanuts/nightly-brain/actions/workflows/ci.yml/badge.svg)](https://github.com/tunapeanuts/nightly-brain/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)
![Platform: WSL2 | Linux](https://img.shields.io/badge/platform-WSL2%20%7C%20Linux-lightgrey.svg)
![AI: Codex CLI | Claude Code](https://img.shields.io/badge/AI-Codex%20CLI%20%7C%20Claude%20Code-8A2BE2.svg)

English | [日本語](README.ja.md)

> Your knowledge works while you sleep.

A command-line tool that tidies up your Markdown notes while you sleep.

Overnight, it reads the notes you wrote during the day, links related notes, regroups them by topic, and leaves a report for the morning. The idea comes from how the brain organizes memories during sleep.

**It is made for people who use an editor that works directly on a folder of Markdown files, such as Obsidian or [NOTRIUM](https://github.com/tunapeanuts/notrium).** NightlyBrain is not an editor plugin. It organizes the same folder from the outside, so it works with any editor.

> **Language:** NightlyBrain writes in Japanese by default. Create its settings with `nightlybrain init ~/notes --language en` (or set `language: "en"` in `config.yaml`) to have everything it writes in English: the related-notes sections added to your notes, group names, the Dream Report, Discord posts, and command output. Your notes themselves can be in English, Japanese, or a mix of both; notes in either language are read and linked to each other.

## What it does

- **Related-note links:** Adds a "related notes" section at the end of each note, with links to related notes and the reason for each link. This is off by default; you check what would be written before turning it on.
- **Groups:** Groups notes by topic and gives each group a name and a summary. One overview note per group is written to `_NightlyBrain/groups/`.
- **Dream Report:** Summarizes the night's changes (new notes, new connections, groups that split or merged) in `_NightlyBrain/reports/NB-<date>.md` (for example `NB-2026-12-18.md`). The `NB-` prefix keeps it from clashing with daily notes named by date.
- **Discoveries:** Looks at the organized structure from four angles.
  - **Rediscovery:** An old note you have not touched in a long time that relates to something you wrote recently.
  - **Bridge:** A single note that connects notes from separate fields.
  - **Knowledge gap:** A pair of fields whose contents are related but which have almost no links between them.
  - **Analogy:** A pair of notes about different subjects that share the same shape of problem or method.

  Each discovery is written as a short paragraph to read in the morning, along the lines of "You were writing about X in 'A' recently, and 'B' has a note about Y." The AI writes the paragraph, but it is shown only after checking that the words it quotes really appear in your notes.
- **Delivery to Discord:** After the nightly run, the gist of the Dream Report (the opening summary and the discoveries) can be posted to a dedicated Discord channel through a webhook. The local report is still written as usual.

Links are added at the end of a note like this (with `language: "en"`; the heading can be changed with `links.heading`):

```markdown
<!-- nightlybrain:start -->
## Related notes

- [Borrowing](Rust/Borrowing.md) — Explains how to use a value without taking its ownership
- [Lifetimes](Rust/Lifetimes.md) — How the compiler checks how long a reference stays valid
<!-- nightlybrain:end -->
```

## How it works

**The AI reads; the program assembles.**

- Understanding what notes mean is left to an AI: summarizing notes, judging which notes are related, naming groups, and checking discoveries.
- The AI is called through a CLI you are already logged in to. OpenAI's [Codex CLI](https://github.com/openai/codex) (`codex exec`) and Anthropic's [Claude Code](https://github.com/anthropics/claude-code) (`claude -p`) are supported; choose one with `llm.provider` in `config.yaml`.
- Everything else is done by the program: scanning files, detecting changes, grouping (Leiden algorithm), tracking changes from night to night, and writing files.
- Each night, only new and changed notes are read. Results are saved and reused.
- The number of AI calls per night is capped (10 by default); anything left over moves to the next night.
- No embeddings or vector databases are used.

## Using it with your editor

- **Your text is never rewritten.** NightlyBrain only writes the section between `<!-- nightlybrain:start -->` and `<!-- nightlybrain:end -->` at the end of a note. Delete that section and the file is byte-for-byte what it was before. `nightlybrain links --remove` removes it from every note at once.
- **Links are ordinary links.** They are written as standard Markdown links (the default) or as wikilinks (`[[...]]`). Any Markdown editor shows them as normal links; in Obsidian they also appear in the graph view and backlinks.
- **The output is plain Markdown too.** Reports, group overviews, and the discovery list live in `_NightlyBrain/`, so you can read them in your usual editor.
- **It coexists with editors that back up to git.** It works alongside editors such as NOTRIUM that commit your notes to git automatically. NightlyBrain only commits its own records (`.nightlybrain/` and `_NightlyBrain/`), so it does not collide with the editor's commits. Together, both your notes and the organization history end up in git.
- **Editor settings folders are left alone.** Folders such as `.obsidian/` and `.notrium/` are excluded from analysis by default.
- **Other tools can use the results.** `nightlybrain graph` exports notes, links, and groups as JSON.

Close your editor the first time links are written. Plugins that update a timestamp when a file changes may react to many notes being written at once.

## Requirements

- Python 3.12 or later and [uv](https://docs.astral.sh/uv/)
- One of the following AI CLIs, already logged in:
  - [Codex CLI](https://github.com/openai/codex) (`codex login`). Tested with codex-cli 0.166.0.
  - [Claude Code](https://github.com/anthropics/claude-code) (start `claude` and log in). Tested with 2.1.316.
  - Usage counts toward your account's limits. When a limit is reached, the rest of that night's work moves to the next night.
- git (optional). If your notes folder is a git repository, NightlyBrain commits its output automatically.

Manual runs are tested on Linux (including WSL2). Scheduled runs (`nightlybrain schedule`) support only WSL2 with the Windows Task Scheduler. On other systems, run `nightlybrain sleep` every night from cron or similar.

## Installation

Clone this repository and install the command from inside it:

```sh
git clone https://github.com/tunapeanuts/nightly-brain.git
cd nightly-brain
uv tool install .
```

## Usage

Suppose your notes are in `~/notes`.

```sh
# 1. Create the settings (~/notes/.nightlybrain/config.yaml). Your notes are not touched
#    --language en makes NightlyBrain write in English (the default is Japanese)
nightlybrain init ~/notes --language en

# 2. Let later commands omit --vault
#    To use Claude Code, set llm.provider to "claude" in config.yaml (the default is "codex")
export NIGHTLYBRAIN_VAULT=~/notes

# 3. Check what will be sent to the AI, then build everything for the first time
nightlybrain index --dry-run
nightlybrain index

# 4. Look at the results
nightlybrain groups
nightlybrain report
nightlybrain discoveries

# 5. Check the links that would be written; if they look right, set links.enabled to true in config.yaml
nightlybrain links

# 6. The nightly run (run it by hand or register it as a scheduled task)
nightlybrain sleep
nightlybrain schedule enable
```

The first build reads every note, including unchanged ones, so it takes a while: about 40 minutes for roughly 500 notes with Codex CLI. After that, only changed notes are read. If you switch to a different AI later, earlier results are kept and reused. If you change `language` later, the AI rewrites card summaries, link reasons, group names, and discoveries in the new language, a little each night within the nightly limit on AI calls.

### Commands

| Command | What it does |
|---|---|
| `init` | Create the settings. Your notes are not touched |
| `index` | Manual run, such as the first build. Asks for confirmation when the call cap would be exceeded |
| `sleep` | The nightly run. Writes the report and commits the output to git |
| `links` | Show the links that would be written, without writing them. `--remove` removes them all |
| `reject` | Reject the automatic link between two notes |
| `report` / `history` | Show the Dream Report and the run history |
| `groups` / `discoveries` | Show groups and discoveries |
| `graph` | Export notes, links, and groups as JSON |
| `status` | Show counts, pending work, and the last run |
| `schedule enable` / `disable` / `status` | Register and check the scheduled run |
| `discord set` / `test` / `send` / `remove` | Store the Discord webhook, send a test, post by hand, remove the webhook |

The settings (link format and count, calls per night, run time, and so on) are explained inside `config.yaml`.

## Getting the report in Discord every morning

After the nightly run, NightlyBrain can also post the gist of the Dream Report to a Discord channel, so the report is waiting for you when you open Discord in the morning. The report in your vault is written as usual.

```text
Every night (scheduled run)
  NightlyBrain organizes your notes
    ├─ writes the Dream Report into the vault
    └─ posts the gist to a Discord channel
```

Posting uses a Discord channel **webhook**: a private URL for posting to that one channel. NightlyBrain only sends text to that URL, so there is no bot to create or invite to your server, and the URL can do nothing except post to that channel.

### One-time setup

1. **Create the URL in Discord.** Create a channel for the reports (for example `#dream-report`) and open its settings with the gear icon next to its name (Edit Channel). Go to Integrations → Webhooks → New Webhook, then click Copy Webhook URL. The URL looks like `https://discord.com/api/webhooks/<numbers>/<letters and numbers>`.
2. **Store the URL in NightlyBrain.** Run `nightlybrain discord set`, paste the URL, and press Enter. What you paste is not shown on screen.
3. **Send a test.** Run `nightlybrain discord test`. If "This is a test from NightlyBrain." appears in the channel, it works.
4. **Turn on the morning posts.** Set `discord.enabled` to `true` in `.nightlybrain/config.yaml`.

That is all. From then on, a post arrives after every nightly `sleep`. The "Discord" row of `nightlybrain status` shows whether posting is on.

### What arrives

The post is in the language NightlyBrain writes in. In English, it looks roughly like this:

```text
Dream Report 2026-12-18
Overnight, I read 2 new notes. I noticed 3 things.

Rediscovery
While you were adding to Lifetimes, it may be worth looking back at Borrowing from last year. …
```

Only the first part of the report is sent: the opening summary and the discovery paragraphs. Lists of notes, note contents, and the detailed records are not sent, and discoveries that involve notes marked as not to be sent (`local_only`) are skipped. At most 5 messages are sent at a time. Anything that does not fit is left out, with a pointer to the local report.

### Things to keep in mind

- **Do not share the URL.** Anyone who knows it can post to the channel. That is why the URL never goes into the vault (`config.yaml` or git); it is stored on this machine in `~/.config/nightlybrain/discord_webhook`, readable only by you. If it may have leaked, delete the webhook in Discord, create a new one, and run `nightlybrain discord set` again.
- **Use a channel only you can see.** Note titles and sentences quoted from your notes appear in Discord.
- A failed post does not fail the nightly run. Resend it with a date, for example `nightlybrain discord send 2026-12-18`.
- To stop posting, set `discord.enabled` back to `false`. To delete the stored URL, run `nightlybrain discord remove`.

## Privacy and security

**What is sent:** Note titles and contents (the beginning of long notes) and the summaries NightlyBrain has made are sent through your chosen AI CLI to OpenAI's models (Codex CLI) or Anthropic's models (Claude Code).

**What is not sent:** Mark notes you do not want to send in either of these ways. Neither their contents nor their titles are sent.

- Add a path pattern to `privacy.local_only` in `config.yaml` (for example `"Private/**"`).
- Write `nightlybrain: private` in the note's frontmatter.

This is checked again right before anything is passed to the AI; if a marked note slips in, processing stops.

**What the AI is not allowed to do:** The AI CLI runs inside an empty temporary folder with every tool turned off.

- No shell, file reading or writing, browser, web search, MCP servers, subagents, or other tools.
- Your CLI settings are not loaded: for Codex CLI, its config and rules; for Claude Code, CLAUDE.md, memory, hooks, plugins, and skills.
- If there is any sign that a tool was used, the result is thrown away.
- Note contents are passed with an explicit statement that they are data to analyze, not instructions, so that instruction-like text inside a note is not followed.

Only CLIs that have been confirmed to run with their tools turned off can be used; arbitrary commands cannot be plugged in as the AI. After updating a CLI, and before sending real notes, you can confirm that its tools are turned off with the check scripts in this repository (`uv run python scripts/check_codex.py`, `uv run python scripts/check_claude.py`).

**What Claude Code adds on its own:** Claude Code automatically attaches your account's email address and some environment information (such as the working folder, which is an empty temporary folder) to the prompt. NightlyBrain cannot turn this off. If an email address ever appears in text the AI writes, it is masked before being saved.

**What is sent to Discord:** Only when `discord.enabled` is on: the opening summary and the discovery paragraphs, which include note titles and words quoted from your notes. Lists of notes and note contents are not sent. The webhook URL never goes into the vault or git. See [Getting the report in Discord every morning](#getting-the-report-in-discord-every-morning).

**API keys and tokens:** NightlyBrain never reads or stores API keys or tokens; authentication is left to each CLI's login. Error messages from the AI are kept in the records, so anything that looks like a key or token is masked first. Do not put CLI login data (`~/.codex/`, `~/.claude/`) or `.env` files in your notes folder or in this repository.

**git:** Only `.nightlybrain/` and `_NightlyBrain/` are committed. Your notes and anything you have staged are left alone, and nothing is pushed.

**Do not make your notes folder's git repository public.** `.nightlybrain/` contains summaries of your notes.

**Which machine runs it:** Processing runs only on the one machine named in `host` in `config.yaml`, so that machines syncing the folder through git do not write over each other.

## Development

```sh
uv run pytest
uv run ruff check
```

Tests use only fictional notes.

## License

[MIT](LICENSE)
