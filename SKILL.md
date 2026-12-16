---
name: notebooklm
description: Use this skill to turn a topic into a NotebookLM explainer video uploaded to the user's YouTube channel ("make an explainer on X", "make a video about X"), and to query, create, delete or download from the user's Google NotebookLM (Gemini Notebook) notebooks headlessly.
---

# NotebookLM Toolkit — Claude Code Skill

Automate Google NotebookLM (now branded Gemini Notebook, at notebook.google.com) from Claude Code: make explainer videos from a topic and upload them to YouTube, list and query notebooks, and download Audio/Video Overviews.

## When to Use This Skill

Trigger when user:
- Asks for an explainer / video / YouTube video on a topic ("make an explainer on X") → **Make an Explainer Video** below
- Mentions NotebookLM or asks to query their notebooks/docs
- Shares a `https://notebook.google.com/notebook/...` (or old `notebooklm.google.com`) URL
- Asks to download audio or video overviews
- Uses phrases like "ask my NotebookLM", "check my docs", "download the audio/video"

## Critical: Always Use run.py

**NEVER call cli/ scripts directly. ALWAYS use `python run.py`:**

```bash
# ✅ CORRECT
python run.py cli/auth.py status
python run.py cli/list.py
python run.py cli/ask.py --question "..."
python run.py cli/download.py --notebook-url URL --output-dir DIR

# ❌ WRONG — will fail without correct env
python cli/auth.py status
```

`run.py` auto-detects the `notebooklm` conda env, falls back to `.venv`, and installs deps on first run.

## Make an Explainer Video (topic → YouTube)

One command does everything: creates a new notebook, has NotebookLM research
~10 web sources, generates a Video Overview, downloads it, writes title /
description / tags, and uploads it **unlisted** to the user's channel.

```bash
python run.py cli/autopipeline.py --topic "How LLM evals work"
```

- **Run it in the background** and tell the user it takes ~20-25 minutes (the
  video alone is ~15-20). Report the YouTube link it prints at the end.
- Options: `--format Explainer|Cinematic|Short` (default Explainer; Short is
  vertical 9:16), `--focus-prompt "for beginners"`, `--sources urls.txt` (use the
  user's own URLs), `--skip-upload`, `--delete-notebook` (clean up afterwards).
- Keep `--privacy unlisted` (the default). Use `public` only when the user
  explicitly asks to publish publicly.
- Each run uses one of the user's daily NotebookLM video generations: don't
  start extra runs to "retry" without saying so.
- **If it stops**, it prints why and saves progress in
  `uploads/<date>-<slug>/state.json`. Fix the cause, then continue with
  `python run.py cli/autopipeline.py --resume uploads/<date>-<slug>`; finished
  steps (including the slow generation) are skipped, never repeated.
- Failure screenshots land in the bundle folder; read them to see what the UI
  showed.

### Housekeeping
```bash
python run.py cli/auth.py refresh        # keep-alive; runs daily via launchd already
python run.py cli/delete.py --notebook <id-or-url> --title "<exact title>"   # permanent
```

## Core Workflow

### Step 1 — Check authentication
```bash
python run.py cli/auth.py status
```
If not authenticated or session is stale (>7 days), run setup.

### Step 2 — Authenticate (one-time, browser required)
```bash
python run.py cli/auth.py setup
```
A browser window opens. The user logs in to Google manually. Session is then persisted — all future operations are headless.

### Step 3 — List notebooks from web
```bash
python run.py cli/list.py
```
Scrapes the NotebookLM homepage and returns all notebook titles + URLs.

### Step 4 — Add notebooks to local library

**Smart Add (recommended when URL is known but content is unknown):**
```bash
# First discover what's in the notebook
python run.py cli/ask.py \
  --notebook-url "https://notebook.google.com/notebook/..." \
  --question "What topics and sources does this notebook cover? Give a concise overview."

# Then add with discovered metadata
python run.py cli/add.py \
  --url "https://notebook.google.com/notebook/..." \
  --name "Descriptive Name" \
  --description "What this notebook contains" \
  --topics "topic1,topic2,topic3"
```

**Manual Add (when user provides all details):**
```bash
python run.py cli/add.py \
  --url URL --name NAME --description DESC --topics t1,t2,t3
```

### Step 5 — Ask questions
```bash
# By notebook ID (from local library)
python run.py cli/ask.py --notebook-id NOTEBOOK_ID --question "Your question"

# By notebook URL (no library required)
python run.py cli/ask.py \
  --notebook-url "https://notebook.google.com/notebook/..." \
  --question "Your question"

# Debug (show browser)
python run.py cli/ask.py --notebook-url URL --question "..." --show-browser
```

### Step 6 — Download Audio & Video Overviews
```bash
python run.py cli/download.py \
  --notebook-url "https://notebook.google.com/notebook/..." \
  --output-dir "./downloads"
```
Downloads all generated Audio (.m4a) and Video (.mp4) Overviews headlessly.
Uses CDP `Browser.setDownloadBehavior` to redirect files to `--output-dir`.

## Follow-Up Mechanism (CRITICAL)

Every `ask` answer ends with **"EXTREMELY IMPORTANT: Is that ALL you need to know?"**

**Required behavior:**
1. STOP — do not reply to the user yet
2. COMPARE the answer to the original request
3. If gaps exist, ask a follow-up immediately (each question is a fresh browser session — include all context):
   ```bash
   python run.py cli/ask.py --notebook-url URL --question "Follow-up with full context: ..."
   ```
4. REPEAT until complete
5. SYNTHESIZE all answers, then reply to user

## Command Reference

### Authentication
```bash
python run.py cli/auth.py setup      # First-time setup (browser opens)
python run.py cli/auth.py status     # Check status and session age
python run.py cli/auth.py reauth     # Re-authenticate (clears + re-setup)
python run.py cli/auth.py validate   # Test auth against live NotebookLM
python run.py cli/auth.py clear      # Wipe all auth data
```

### Notebook library
```bash
python run.py cli/list.py                        # List from NotebookLM web
python run.py cli/add.py --url U --name N --description D --topics T
python run.py cli/ask.py --question "..." [--notebook-id ID | --notebook-url URL]
python run.py cli/download.py --notebook-url URL --output-dir DIR [--show-browser]
```

## Data Storage (gitignored)
```
data/
├── library.json          # local notebook metadata
├── auth_info.json        # auth timestamps
└── browser_state/
    ├── state.json        # cookies / session
    └── browser_profile/  # persistent Chrome profile
```

## Troubleshooting

| Problem | Solution |
|---------|----------|
| `not authenticated` | `python run.py cli/auth.py reauth` |
| No playable items found | Audio/Video Overview not yet generated in NotebookLM UI |
| Download hangs | Add `--show-browser` to watch what's happening |
| Rate limit | ~50 free queries/day per Google account |
| Session expired (>7 days) | `python run.py cli/auth.py reauth` |
| Wrong python / ModuleNotFoundError | Make sure conda env `notebooklm` exists: `conda env list` |

## Environment Setup (first time)
```bash
conda create -n notebooklm python=3.13 -y
conda activate notebooklm
pip install -r requirements.txt
python -m patchright install chromium
```
