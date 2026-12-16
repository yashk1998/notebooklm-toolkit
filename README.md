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
│   └── youtube.py       # OAuth + resumable YouTube upload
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
