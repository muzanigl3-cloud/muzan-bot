# BGMI Tournament Bot

A Discord bot that runs BGMI tournaments from screenshots: slot lists, Gemini Vision parsing of
match results, admin verification, live standings and Excel export.

## How it works

```
 player ── /result submit ──▶ validate image ──▶ duplicate check ──▶ Gemini Vision ──▶ fuzzy-match
 (screenshot)                 (size, format)     (SHA-256 + dHash)    (JSON, validated)  to slot list
                                                                                              │
 results channel ◀── live standings ◀── points + DB ◀── ✅ Approve ◀── admin review channel ◀─┘
 (one auto-edited message)                              ✏️ Edit / ✖️ Reject   (embed + screenshot)
```

Nothing reaches the standings until an admin approves it. The bot never trusts the model blindly:
rows are re-validated (duplicate ranks, unmatched teams, implausible kill totals), near-identical
re-uploads are blocked, and every approval is recorded with the reviewer's ID.

## Setup

1. Create a bot at the [Discord Developer Portal](https://discord.com/developers/applications). No privileged intents are needed.
   Invite it with the `bot` and `applications.commands` scopes and the permissions
   *View Channels, Send Messages, Embed Links, Attach Files*.
2. Get a Gemini API key from [Google AI Studio](https://aistudio.google.com/).
3. ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env      # fill in DISCORD_TOKEN and GEMINI_API_KEY
   python main.py
   ```
4. In Discord, create a private **#review** channel for admins and run `/tournament create`.

## Commands

| Command | Who | What it does |
|---|---|---|
| `/tournament create` | admin | New tournament: name, review channel, results channel, slots, points |
| `/tournament info` · `points` · `close` · `reopen` | admin (info: anyone) | Settings, points system, open/close submissions |
| `/slots add` · `remove` · `clear` | admin | Manual slot list management |
| `/slots import <screenshot>` | admin | Read the slot list from an image; preview, then **Save slots** |
| `/slots show` | anyone | Show the slot list |
| `/result submit <match> <screenshot>` | anyone | Submit a result screenshot for verification |
| `/result status` | anyone | Matches with verified results / pending / rejected |
| `/result pending` · `remove` | admin | Review queue with links; delete one team's result |
| `/leaderboard [match]` | anyone | Overall standings or a single match |
| `/export` | admin | Excel workbook (also archived in `data/exports/`) |

**Admins** are anyone with *Manage Server*, the role named by `ADMIN_ROLE_NAME`, or a user listed in `ADMIN_USER_IDS`.

### Reviewing a submission

Each submission appears in the review channel as an embed (parsed table next to the original screenshot):

- **✅ Approve**: blocked until every row is matched to a slot and the sheet is consistent.
- **✏️ Edit**: opens a text box with one line per team, `rank | kills | slot | name`. Fix a number, put a slot
  number in the 3rd column to force a match (`?` = match by name), or delete a line to drop that row.
- **✖️ Reject**: asks for a reason and DMs it to the submitter.

If a scoreboard needs scrolling, submit several screenshots for the same match. Each covers different teams,
and the bot refuses to give two teams the same placement in one match.

## Scoring

Default placement points: `#1=15, #2=12, #3=10, #4=8, #5=6, #6=4, #7=2, #8=1`, 1 point per kill. Change them with
`/tournament points` (e.g. `1=20,2=14,3=10`). Points are fixed at approval time, so changing the table never
silently rewrites earlier matches. Tie-break: total → wins → placement points → kills → slot number.

## Excel export

`Leaderboard` (podium highlighted) · `Match Matrix` (team × match) · `Match Results` (flat, filterable) ·
`Slot List` · `Audit Log` (who submitted / approved what, when) · `Info`.

## Project layout

```
main.py / bot.py        entry point, bot wiring, error handling, live leaderboard
config.py               settings from .env
database.py             SQLite (stdlib), atomic approvals
cogs/                   tournament, slots, results, standings  (slash commands)
ui/                     persistent Approve/Edit/Reject view, slot-import confirmation
services/               gemini_vision, images, matching, validators, scoring, excel_export
utils/                  permission checks, embeds
tests/                  pytest suite for all non-Discord logic
```

## Tests

```bash
python -m pytest tests -q
```

Covers scoring, fuzzy matching, validation, the database approval flow, image hashing, the Gemini wrapper
(with a fake client, including retries and malformed JSON) and the Excel output.

## Notes and limits

- **Screenshot trust.** Duplicate detection and admin review catch honest mistakes and lazy re-uploads, but
  can't prove a screenshot isn't edited. Keep the human review step for prize-money events.
- **Gemini model IDs get retired.** The default is `gemini-3.5-flash`; set `GEMINI_MODEL` if it changes.
- **Vision accuracy depends on the screenshot.** Stylised fonts and cropped images lower confidence; the bot
  flags those rows and the admin fixes them with ✏️ Edit.
- **Backups.** Everything lives in `data/` (SQLite DB, archived screenshots, exports).
