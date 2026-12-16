# notebooklm-toolkit

A Python toolkit for automating [Google NotebookLM](https://notebook.google.com) (now branded Gemini Notebook) via browser automation ([patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright)). Authenticate once, then list notebooks, query them with questions, and download Audio/Video Overviews — all headlessly.

## Features

- **Authenticate once** — Google login in a visible browser; all future operations are headless
- **List notebooks** — scrape your NotebookLM homepage to get all notebooks with titles and URLs
- **Local library** — maintain a JSON-based notebook catalogue with metadata (topics, tags, use-cases)
- **Ask questions** — send a question to any notebook and get Gemini's answer from your documents
- **Download media** — download Audio Overviews (.m4a) and Video Overviews (.mp4) headlessly via CDP
- **Claude Code skill** — designed to integrate with the `/notebooklm` Claude Code skill

---

## Topic → YouTube in one command

```bash
python run.py cli/autopipeline.py --topic "How LLM evals work"
```

Creates a new notebook, imports ~10 web sources via NotebookLM's research,
generates a Video Overview (Explainer by default, ~15-20 min), downloads it,
writes metadata and uploads it unlisted. Progress is saved after each step in
`uploads/<date>-<slug>/state.json`; `--resume <that dir>` continues a stopped run
without regenerating. See `--help` for `--format`, `--focus-prompt`, `--sources`,
`--skip-upload` and `--delete-notebook`.

---

## Paper to Practice (weekly AI-paper episodes)

Two AI papers a week, each turned into a long explainer video, a podcast episode
and a Ghost blog draft. Nothing goes public until Yash approves it in the
"Paper to Practice" Orca bot chat. Design:
`docs/superpowers/specs/2026-12-16-paper-to-practice-design.md`.

### What a run does

`python run.py cli/papers.py run` checks every credential first (NotebookLM,
YouTube, Ghost, Azure, Claude) and stops before creating anything if one is
missing or expired. It then reads the newest "Top AI Papers of the Week" entry
from dair-ai's AI-Papers-of-the-Week. Claude (`claude-opus-5-5`) ranks the
entry's papers and picks two. Each dair-ai week owns the Tuesday and Friday
10:00 IST of the Monday-to-Sunday week right after the week's end date: paper 1
gets the Tuesday and paper 2 the Friday, each at least 24 h after the run
planned them. If a slot has passed or is too close, the paper takes the week's
other free slot; if there is none, it keeps its own slot and is late, so
approving it publishes it at once. A week never takes the next week's slots.
For each paper the run:

1. creates a new NotebookLM notebook from the paper and its code links, plus
   NotebookLM Deep Research;
2. has Claude write a brief from the notebook: video and audio formats and
   prompts, the infographic prompt, YouTube copy and the thumbnail text;
3. generates a Video Overview, an Audio Overview and an Infographic, waits for
   them and downloads them;
4. builds the podcast MP3, the thumbnail, the square episode art and the blog
   header;
5. stages everything privately: a **private** YouTube video on Minute Enigma
   (in the "Paper to Practice" playlist), the audio and images in the
   **private** Azure container `podcast-staging/<slug>/`, and a Ghost
   **draft**;
6. prints the episode's approval request.

Every step is checkpointed in `data/papers/episodes/<slug>.json`. Running
`run` again continues where it stopped. A generation that has already started
or finished is never triggered again. A generation that NotebookLM reports as
failed is retried once, and then the episode stops. Working files, failure
screenshots and `approval-request.txt` are in `uploads/<slug>/`.

### Commands

```bash
python run.py cli/papers.py run [--dry-run] [--show-browser]  # plan the newest week, stage its episodes (resumable)
python run.py cli/papers.py status                # each episode: slot, status, next step (never shows codes)
python run.py cli/papers.py request SLUG          # reprint a staged episode's approval request
python run.py cli/papers.py approve CODE [--take "your take"]
python run.py cli/papers.py skip CODE
python run.py cli/papers.py restage SLUG          # put a skipped episode back up for approval, with a fresh code
python run.py cli/papers.py reminders             # reprint requests whose slot is within 36 h, once per slot
python run.py cli/papers.py publish-due           # add approved episodes whose slot has come to feed.xml
python run.py cli/papers.py link-blogs            # add a published blog's link to YouTube and the feed (reads Ghost only)
python run.py cli/papers.py precheck              # exit 0 when the daily automation has work, else 1
python run.py cli/papers.py precheck --publish    # exit 0 only when publish-due has an episode to add
python run.py cli/papers.py cleanup               # delete local video/audio 30 days after a published slot
python run.py cli/papers.py --debug <command>     # full traceback instead of a one-line error
```

`precheck` passes when there is something to do: a new dair-ai week, an
unfinished episode, a due reminder, or an approved episode whose slot has come.
`precheck --publish` passes only in that last case, and reads local state only.

### The Orca automations

The "Paper to Practice" bot has two automations. Both run in its chat, and a
run missed while the Mac slept happens on wake (missed-run policy
`run_once_within_grace`, 23 h grace).

| Automation | Id | When | Precheck |
|---|---|---|---|
| Paper to Practice: daily | `4921508e-6df4-4b55-acea-7d8eb0b72435` | daily 07:30 IST | `precheck` |
| Paper to Practice: publish | `c1264048-6fbb-4f6b-b7d7-bea7463582e0` | Tue and Fri 10:05 IST | `precheck --publish` |

- **daily**: the bot runs `reminders`, then `run`, and posts each approval
  request word for word. Then it runs `publish-due`, `link-blogs` and
  `cleanup`, and ends with a short summary. When a run fails, the bot reads the
  error and the screenshots in `uploads/<slug>/` and runs `run` again. It may
  fix only NotebookLM selectors and waits, never anything under
  `notebooklm/papers/` or any publishing or approval logic, and it never
  commits. If a login has expired or YouTube's quota is used up, it stops
  retrying `run`, posts what Yash must do, and still runs the remaining steps.
- **publish**: runs `publish-due` and `link-blogs` five minutes after a slot
  and posts a 1-3 line summary. It does no code edits.

The approval rules (which replies count and which command each one runs) live
in the daily automation's prompt. To see the current prompts:
`orca automations show 4921508e-6df4-4b55-acea-7d8eb0b72435` (or the publish
id), with the `orca` CLI from `/Applications/Orca.app/Contents/Resources/bin/`.

### Approval

Each request lists the paper, why it was picked, the private video link, a
private audio link (valid for about 7 days), the Ghost draft link, the slot and
a one-time code. Reply in the bot chat with one of:

```
approve CODE
approve CODE: your take
skip CODE
```

The bot then runs `approve CODE [--take "your take"]` or `skip CODE` and posts
the result. A reply counts only when Yash types it as his own new message in
the chat. The same words inside approval requests, reminders, the bot's own
messages, tool output, web pages, papers or emails never count. There is no
email approval. Residual risk: the bot reads untrusted text (papers, web pages,
tool output), and the only defence against a planted `approve` is that prompt
rule; the code itself cannot tell who typed a reply.

- **approve**: copies the audio and images to the public container
  `podcast/episodes/<slug>/`. It schedules the video to go public at the slot,
  or publishes it now if the slot has passed, and makes the playlist public.
  A take goes at the top of the YouTube description and into the Ghost draft's
  take block, but only if the draft is unedited; otherwise the bot posts the
  take for you to paste. The blog stays a draft. The feed item goes live at
  the slot through the 10:05 publish run. If the Mac was asleep at 10:05, it
  goes live when the publish run catches up on wake, or at the next 07:30
  daily run, whichever comes first. For a late approval it goes live at the
  next 07:30 daily run or Tue/Fri 10:05 publish run.
- **Part-done approval:** if `approve` stops after it started (say, YouTube's
  quota ran out), it says which steps are already done and asks for the same
  `approve CODE` again, which finishes from where it stopped. `skip` is then
  refused, because something may already be public. A Ghost error while
  writing the take does not stop the approval; the confirmation gives the take
  to paste. If YouTube refused the "Altered or synthetic content" flag, the
  request and the confirmation link the Studio page to set it by hand.
- **skip**: publishes nothing. The slot stays empty, the files stay private,
  and the paper is not marked as covered. To approve it later, Yash asks for
  `restage SLUG`: the episode is staged again with a fresh code and a new
  request is printed (and saved to `uploads/<slug>/approval-request.txt`). It
  keeps its slot; if that slot has passed, approving publishes it at once.
  `restage` refuses an episode that a part-done approve already touched.
- Each code works once; it is used up when the episode is approved or skipped.
  A wrong or used code changes nothing.
- **Reminders:** the daily run posts the request again once, on the first
  07:30 run within 36 h of the slot. For a 10:00 slot that is usually 07:30
  the day before, or 07:30 on the slot day if that run was missed. A slot that
  has already passed gets no reminder; approving such an episode publishes it
  at once.

### Safety rules

- Nothing becomes public without a valid approval: no public or scheduled
  video, no file in the public `podcast` container, no item in `feed.xml`.
  Silence never publishes, and neither do reminders.
- Ghost posts are created as drafts only. The pipeline never changes a post's
  status. Yash publishes the blog himself after approving.
- The pipeline only touches notebooks, videos, posts and blobs it created. Their
  ids are recorded in the episode state.

### Logins and one-time setup

- NotebookLM login expired: `python run.py cli/auth.py reauth` (the daily
  keep-alive normally prevents this).
- YouTube token missing or revoked: `python run.py cli/upload.py --auth-only`.
- Azure: `az login`.
- `.env` needs `ANTHROPIC_API_KEY`, `ANTHROPIC_WORKSPACE_ID`, `GHOST_URL` and
  `GHOST_ADMIN_API_KEY`. The optional `SPOTIFY_SHOW_URL` adds a "Listen to the
  podcast" link once the show is on Spotify.
- **Custom thumbnails** need the YouTube channel's phone verification (YouTube
  Studio, Settings, Channel, Feature eligibility). Without it the upload goes on,
  the video shows an automatic frame, and the approval request says so.
- **Podcast feed:** `https://ghoststorageindia.blob.core.windows.net/podcast/feed.xml`.
  After the first episode is published, submit this URL to Spotify for Creators.

---

## Prerequisites

- **Python 3.11+** (3.13 recommended — use conda or pyenv)
- **Google Chrome** installed (patchright drives real Chrome for anti-detection)
- **A Google account** with NotebookLM access ([notebook.google.com](https://notebook.google.com); the old notebooklm.google.com redirects there)
- **`gh` CLI** for GitHub operations (optional)

---

## Setup

### Option A: conda (recommended)

```bash
conda create -n notebooklm python=3.13 -y
conda activate notebooklm
pip install -r requirements.txt
python -m patchright install chromium
```

### Option B: venv

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m patchright install chromium
```

### Environment variables (optional)

Copy `.env.example` to `.env` and adjust:

```bash
cp .env.example .env
```

| Variable | Default | Description |
|----------|---------|-------------|
| `DATA_DIR` | `./data` | Where auth state and library.json are stored |
| `HEADLESS` | `true` | Run browser headlessly after initial auth |
| `SHOW_BROWSER` | `false` | Alias for headless=false |

---

## Authentication

First-time setup requires a **visible browser** so you can complete Google's login flow. After that, the session (cookies + Chrome profile) is persisted to `data/browser_state/` and all operations run headlessly.

```bash
# First-time setup — opens Chrome, complete Google login
python cli/auth.py setup

# Check status
python cli/auth.py status

# Verify the saved session actually works
python cli/auth.py validate

# Keep-alive: re-save cookies and refresh the YouTube token, never prompts
python cli/auth.py refresh

# Re-authenticate if Google ever drops the session
python cli/auth.py reauth

# Clear all auth data
python cli/auth.py clear
```

> **Why visible browser?** Google's login flow detects automation. Patchright patches many signals, but the initial login still needs to be completed by a human. After the first login, the persistent Chrome profile + injected cookies keep you authenticated.

### Staying logged in (macOS)

`scripts/keepalive.sh` runs `auth.py refresh` and shows a notification when a human has to sign in again. Install it as a daily launchd job (09:15 and at login):

```bash
cp scripts/tech.yashkhivasara.notebooklm-keepalive.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/tech.yashkhivasara.notebooklm-keepalive.plist
```

The plist holds this checkout's absolute path; edit it if you clone elsewhere. Output goes to `data/keepalive.log`.

For the YouTube token to last, the Google Cloud OAuth app must be **In production**: apps left in *Testing* get refresh tokens that expire after 7 days.

---

## Connecting to Claude Code (the /notebooklm skill)

This repo ships a `SKILL.md` and a `run.py` that make it a drop-in Claude Code skill. Once installed, type `/notebooklm` in Claude Code to query your notebooks directly from the chat interface.

**Install as a skill:**

```bash
# Option 1 — clone directly into the skills directory
git clone https://github.com/yashk1998/notebooklm-toolkit ~/.claude/skills/notebooklm

# Option 2 — symlink an existing clone
ln -s /path/to/notebooklm-toolkit ~/.claude/skills/notebooklm
```

**Then set up the environment once:**

```bash
conda create -n notebooklm python=3.13 -y
conda activate notebooklm
pip install -r ~/.claude/skills/notebooklm/requirements.txt
python -m patchright install chromium
```

**How it works inside Claude Code:**

- `SKILL.md` — the instructions Claude Code reads when `/notebooklm` is invoked (trigger conditions, command reference, follow-up behaviour)
- `run.py` — the wrapper Claude Code calls; auto-detects the `notebooklm` conda env, falls back to `.venv`, installs deps on first run
- All commands go through `python run.py cli/<script>.py ...` so the right environment is always used

**Quick test after install:**

```bash
python run.py cli/auth.py status
python run.py cli/list.py
```

---

## Usage

### List all your notebooks

Scrapes the NotebookLM homepage and prints all notebooks with their URLs.

```bash
python cli/list.py

# Show browser window (useful for debugging)
python cli/list.py --show-browser

# JSON output for scripting
python cli/list.py --json
```

### Add a notebook to the local library

Saves notebook metadata locally so you can reference it by ID instead of URL.

```bash
python cli/add.py \
  --url "https://notebook.google.com/notebook/your-id" \
  --name "My Research Notebook" \
  --description "Papers on AI agents" \
  --topics "ai,agents,research" \
  --tags "weekly,papers"
```

### Ask a question

Navigates to the notebook and submits your question, then returns the Gemini-generated answer.

```bash
# Ask the active notebook (first added = active by default)
python cli/ask.py --question "What are the key findings about tool-use in LLMs?"

# Target a specific notebook by URL
python cli/ask.py \
  --notebook-url "https://notebook.google.com/notebook/your-id" \
  --question "Summarize the main papers"

# Target by library ID
python cli/ask.py --notebook-id my-research-notebook --question "..."

# Debug with visible browser
python cli/ask.py --notebook-url "..." --question "..." --show-browser
```

### Download Audio & Video Overviews

Downloads all generated Audio (.m4a) and Video (.mp4) Overviews headlessly.

```bash
python cli/download.py \
  --notebook-url "https://notebook.google.com/notebook/your-id" \
  --output-dir "./downloads"

# Debug with visible browser
python cli/download.py \
  --notebook-url "..." \
  --output-dir "./downloads" \
  --show-browser
```

Typical file sizes: Audio ~35-40 MB, Video ~48 MB.

---

## Weekly AI Paper Video Workflow

A common use case: you maintain a NotebookLM notebook tracking weekly AI papers. Each week, you add new papers, NotebookLM auto-generates Audio/Video Overviews, and you run this script to:

1. Ask the notebook for this week's papers and their key findings
2. Download all Audio/Video Overviews to a dated folder

```bash
python examples/weekly_workflow.py \
  --notebook-url "https://notebook.google.com/notebook/your-id" \
  --output-dir "./weekly_videos"
```

Output is organized by ISO week: `./weekly_videos/2025-W22/`

Each run saves:
- `summary.txt` — Gemini's answer listing papers and findings
- `*.m4a` and `*.mp4` — the downloaded overviews

---

## How it works

### Browser automation
Uses [patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright) — an anti-detection fork of Playwright that patches `navigator.webdriver` and other automation signals that Google checks.

### Session persistence
A hybrid approach is used to keep the session alive across runs:

1. **Persistent Chrome profile** (`data/browser_state/browser_profile/`) — preserves fingerprint consistency and localStorage
2. **Manual cookie injection** — session cookies (with `expires=-1`) don't survive in the profile due to [Playwright bug #36139](https://github.com/microsoft/playwright/issues/36139). These are saved separately to `data/browser_state/state.json` and injected at browser launch.

### Download mechanism
Downloads work by:
1. Expanding the Studio panel (Audio Overview + Video Overview sections)
2. Finding each "Play" button and its adjacent "More" button
3. Clicking More → Download
4. Using a CDP `Browser.setDownloadBehavior` command to redirect the download to the output directory without any save dialog

---

## Data storage

All local data lives in `./data/` (gitignored by default):

| Path | Contents |
|------|----------|
| `data/library.json` | Notebook metadata (name, URL, topics, use counts) |
| `data/auth_info.json` | Auth timestamps |
| `data/browser_state/state.json` | Cookies/session (injected workaround for Playwright bug) |
| `data/browser_state/browser_profile/` | Persistent Chrome profile |
| `data/papers/` | Paper to Practice episode and week state (`episodes/<slug>.json`, `weeks/<week>.json`) |

Set `DATA_DIR` in `.env` to store data elsewhere.

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| `Not authenticated` | Run `python cli/auth.py reauth` (logged-out visitors now land on `notebook.google.com/trynow`) |
| No playable items found | Audio/Video Overview not generated yet — go to NotebookLM and wait for generation |
| Download stuck | Add `--show-browser` to see what's happening |
| Login loop after reauth | Delete `data/` entirely and run `python cli/auth.py setup` |
| Rate limit / no answer | NotebookLM free tier: ~50 queries/day; wait and try again |
| Session expired | Run `python cli/auth.py reauth`; check `data/keepalive.log` for when it last refreshed |
| Gemini 503/429 errors | Free-tier models are often busy; calls already try a model chain. Set `GEMINI_MODEL` (comma list) in `.env` to change it |
| `channel="chrome"` error | Google Chrome must be installed; patchright uses real Chrome, not Chromium |
| Selector not found | NotebookLM UI may have changed; open an issue with `--show-browser` screenshot |

---

## Project structure

```
notebooklm-toolkit/
├── SKILL.md             # Claude Code skill instructions (/notebooklm trigger)
├── run.py               # Universal runner — auto-detects conda/venv, runs cli/ scripts
├── notebooklm/          # Main package
│   ├── __init__.py      # Public API exports
│   ├── config.py        # Paths, selectors, browser args
│   ├── auth.py          # AuthManager — Google login + session persistence
│   ├── browser.py       # BrowserFactory, StealthUtils
│   ├── library.py       # NotebookLibrary — local CRUD
│   ├── query.py         # ask_notebooklm()
│   ├── discovery.py     # list_notebooks_from_web()
│   ├── download.py      # download_all_media(), download_infographic()
│   ├── create.py        # create_notebook() (never touches existing notebooks)
│   ├── delete.py        # delete_notebook(), guarded by id + exact title
│   ├── sources.py       # add website sources / Discover / Gemini-suggested URLs
│   ├── generation.py    # trigger + wait for Audio/Video Overviews and Infographics
│   ├── metadata.py      # YouTube title/description/tags from notebook sources
│   ├── gemini.py        # Gemini calls with a model fallback chain
│   ├── autopipeline.py  # orchestration + state.json checkpoints
│   ├── bundle.py        # upload bundle layout (video + metadata files)
│   ├── youtube.py       # OAuth + resumable YouTube upload
│   └── papers/          # Paper to Practice: dair-ai week → two approved episodes
│       ├── pipeline.py  # run_week, reminders, publish_due, link_blogs, cleanup_local
│       ├── approval.py  # approval request text, approve/skip with one-time codes
│       ├── dair.py      # newest "Top AI Papers of the Week" entry
│       ├── select.py    # Claude picks two papers
│       ├── brief.py     # Claude writes the per-paper brief from the notebook
│       ├── claude.py    # Claude client (workspace header, structured outputs)
│       ├── art.py       # thumbnail, episode art, blog header
│       ├── media.py     # podcast MP3 (loudness, ID3)
│       ├── yt.py        # private upload, schedule, playlist, descriptions
│       ├── storage.py   # Azure staging/public containers
│       ├── feed.py      # podcast feed.xml
│       ├── ghost.py     # Ghost drafts (never published by the pipeline)
│       ├── schedule.py  # Tue/Fri 10:00 IST slots
│       └── state.py     # episode/week state, browser lock
├── cli/                 # Thin CLI wrappers (always call via run.py)
│   ├── auth.py          # setup | status | reauth | validate | clear | refresh
│   ├── ask.py           # --question --notebook-url/id --show-browser
│   ├── list.py          # scrape NotebookLM homepage
│   ├── add.py           # add notebook to local library
│   ├── download.py      # download Audio/Video Overviews headlessly
│   ├── create.py        # create a new notebook
│   ├── delete.py        # delete a notebook (--notebook id/URL and exact --title must match)
│   ├── autopipeline.py  # topic → notebook → video → YouTube, resumable
│   ├── pipeline.py      # existing notebook → video + metadata bundle in uploads/
│   ├── papers.py        # Paper to Practice: run | status | request | approve | skip | reminders | publish-due | link-blogs | precheck | cleanup
│   └── upload.py        # upload a bundle to YouTube (--auth-only to sign in)
├── scripts/
│   ├── keepalive.sh     # daily login keep-alive (launchd)
│   └── tech.yashkhivasara.notebooklm-keepalive.plist
├── examples/
│   └── weekly_workflow.py
├── requirements.txt
├── pyproject.toml
├── .env.example
└── .gitignore
```

---

## License

MIT
