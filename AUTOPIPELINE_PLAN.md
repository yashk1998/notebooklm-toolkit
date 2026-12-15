# Plan: Topic → NotebookLM → YouTube, fully automated

## Goal

One command:

```bash
python run.py cli/autopipeline.py --topic "State of LLM eval harnesses in 2026"
```

does: create a **new** NotebookLM notebook (never touches existing ones) → auto-add research sources → trigger **Video Overview and Audio Overview** generation → wait for completion → download both → generate YouTube metadata → upload the video to YouTube.

## Repo context (for the implementing model)

This repo automates Google NotebookLM via **patchright** (anti-detection Playwright fork driving real Chrome with a persistent profile). Read `README.md` and `SKILL.md` first. All CLI scripts MUST be invoked through `python run.py cli/<script>.py ...` — `run.py` resolves the `notebooklm` conda env (fallback `.venv`), installs deps, and injects `PYTHONPATH`.

Key existing modules:

| File | What it does (already works — do not break) |
|---|---|
| `notebooklm/auth.py` | Google login + session persistence (`data/browser_state/`) |
| `notebooklm/browser.py` | `BrowserFactory.launch_persistent_context(p, headless=...)` — the only way to open a browser |
| `notebooklm/discovery.py` | `list_notebooks_from_web()` — scrapes homepage for all notebooks |
| `notebooklm/query.py` | `ask_notebooklm(question, notebook_url, headless)` — ask a question, get Gemini's answer |
| `notebooklm/download.py` | `download_all_media(notebook_url, output_dir, headless, sections=...)` — downloads Audio (.m4a) / Video (.mp4) overviews via CDP `Browser.setDownloadBehavior`; `sections` selects which Studio sections to pull from |
| `notebooklm/generation.py` | `wait_for_video_overview(notebook_url, timeout_seconds, poll_seconds, min_items, headless)` — polls an existing notebook until playable overview items appear (does NOT trigger generation) |
| `notebooklm/metadata.py` | `generate_youtube_metadata(notebook_url, topic, headless)` — two-stage: NotebookLM extracts source-grounded material (prose), then Gemini (`google-genai`, `GEMINI_API_KEY` from `.env`, loaded in `notebooklm/__init__.py`) structures it into JSON (title, description, tags, chapters, thumbnail_prompt, blog_summary) |
| `cli/pipeline.py` | Phase 1: existing-notebook URL + topic → wait → download → metadata → bundle dir `./uploads/YYYY-MM-DD-<slug>/` |
| `notebooklm/youtube.py` + `cli/upload.py` | Phase 2: OAuth (token cached at `data/youtube_token.json`, client secrets at `data/google_oauth_client.json`) + resumable upload with `containsSyntheticMedia` flag. Already authenticated and verified working. |

**What is missing (this plan builds it):** creating a notebook, adding sources, and *triggering* overview generation. Today the user must do those three steps manually in the NotebookLM UI.

## Hard constraints

1. **Never modify existing notebooks.** All new automation operates only on a notebook it created itself in the current run. Enforce programmatically (see safety guard below).
2. Reuse existing modules; do not rewrite auth/browser/download/upload.
3. Keep `cli/pipeline.py` and all current CLIs working standalone.
4. Follow the codebase's existing style: sync playwright API, `time.sleep` pacing, print-based logging, thin CLI wrappers over `notebooklm/` functions.
5. NotebookLM UI selectors are unstable — every new UI interaction needs a multi-strategy selector approach and screenshot-on-failure.

## New work — 4 modules + 1 orchestrator CLI

### 1. `notebooklm/create.py` — notebook creation

- `create_notebook(title: str, headless: bool = True) -> str` — returns the new notebook URL. Optionally accept an already-open `page` to allow reuse of one browser session across create → sources → trigger.
- Flow: goto `https://notebooklm.google.com/` → click "Create new" / "New notebook" button → wait for redirect matching `/notebook/<id>` → rename the notebook to the topic (click title element, select-all, type title, Enter/blur).
- **Safety guard:** before creating, snapshot existing notebook IDs via `list_notebooks_from_web()` (or a lighter in-page scrape). After creation, assert the new URL's ID is not in that snapshot. All subsequent steps receive only this URL.
- Selector strategy (apply this pattern to every new UI interaction in this plan):
  1. `aria-label` exact/regex match (discover real labels during interactive dev with `--show-browser`)
  2. Button text regex (e.g. `/create|new notebook/i`)
  3. Structural fallback (e.g. prominent FAB on the homepage)
  - Log which strategy matched; on total failure, save a screenshot to the bundle dir and raise with a clear message.
- Auth check: if redirected to `accounts.google.com`, abort with "run `python run.py cli/auth.py reauth`".

### 2. `notebooklm/sources.py` — source population (two modes)

**Mode A — NotebookLM "Discover sources" (default):**
- In the new notebook's Sources panel, click "Discover sources", type the topic, submit, wait for suggested sources to load, click "Select all" (or check each), then "Add"/"Import".
- Pros: zero extra dependencies, NotebookLM-curated. Cons: quality varies, most selector-fragile.

**Mode B — explicit URL injection (fallback / `--sources` flag / `--source-mode gemini`):**
- `add_source_url(page, url)`: click "+ Add source" → "Website"/"Link" tab → paste URL → Insert. Loop a provided list with pacing between adds.
- URL list sources:
  - `--sources urls.txt` (one URL per line), or
  - `--source-mode gemini`: ask Gemini (already integrated via `google-genai`; use Google Search grounding if available) to return 6–10 authoritative URLs for the topic (arXiv, official blogs, docs). This gives editorial control over grounding material — deliberate, for YouTube monetization's "human editorial layer" requirement.
- `wait_for_sources_ready(page, min_count, timeout)`: poll the source list until items are processed (no spinners / processing indicators). Generation quality depends on full ingestion — do not trigger overviews before this passes.

### 3. Extend `notebooklm/generation.py` — trigger + wait

- `trigger_video_overview(page)` and `trigger_audio_overview(page)`: in the Studio panel, click the respective "Generate" control. If a customization dialog appears, accept defaults, or type an optional `focus_prompt` into the "What should the AI focus on?" field (exposed as `--focus-prompt`, second editorial-control lever).
- Generalize the existing poller to `wait_for_overviews(notebook_url, min_video=1, min_audio=1, timeout_seconds, poll_seconds, headless)`, counting playable items **per section** (mirror the section parameterization already present in `download.py`). Keep `wait_for_video_overview` as a thin wrapper for backward compatibility.
- Detect failure states while polling (elements containing "failed"/"try again") and report instead of timing out silently.
- Timeouts: video generation can take 10–20+ min → default overall timeout 2400s, poll every 60s, reload page each poll (pattern already implemented in `wait_for_video_overview`).
- Session strategy: one persistent browser session for create → sources → trigger; the long wait/poll phase may reopen fresh sessions per poll cycle as the current code does.

### 4. `cli/autopipeline.py` — the orchestrator

```
Step 0  Pre-flight: NotebookLM auth check; YouTube token file present + loadable
        (fail fast BEFORE spending 20-40 min on generation)
Step 1  Snapshot existing notebook IDs (safety list)
Step 2  create_notebook(topic)                → notebook_url; checkpoint immediately
Step 3  Populate sources (Mode A or B)        → wait_for_sources_ready
Step 4  trigger_video_overview + trigger_audio_overview (with optional --focus-prompt)
Step 5  wait_for_overviews (min_video=1, min_audio=1 unless --no-audio)
Step 6  Download video + audio, generate metadata, write bundle
        → REUSE cli/pipeline.py logic (see refactor note)
Step 7  youtube.upload_video(bundle, privacy=unlisted default)  [skippable]
Step 8  Summary: notebook URL, bundle path, YouTube watch + Studio links
```

- **Checkpointing / resume:** write `state.json` in the bundle dir after every step: `{topic, notebook_url, sources_added, generation_triggered, downloaded, metadata_done, uploaded_video_id, completed_steps: [...]}`. `--resume <bundle-dir>` loads it and skips completed steps. Critical: a selector failure at step 5 must not force re-creating a notebook and burning another generation (free-tier limits).
- CLI flags: `--topic` (required unless `--resume`), `--sources FILE`, `--source-mode discover|gemini|manual` (default `discover`; `manual` requires `--sources`), `--focus-prompt`, `--privacy private|unlisted|public` (default `unlisted`), `--skip-upload`, `--no-audio`, `--wait-timeout` (default 2400), `--show-browser`, `--resume DIR`, `--output-dir` (default `./uploads`).
- **Refactor note:** extract from `cli/pipeline.py::main` into importable functions — `_write_bundle` is already a function; also extract the download-and-classify step (download → pick video/audio by extension) and the metadata step so `autopipeline.py` imports them. `cli/pipeline.py` must keep working exactly as before.

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| NotebookLM UI selectors change/break | Multi-strategy selectors (aria-label → text regex → structural), screenshot-on-failure, `--show-browser`, resume from checkpoint |
| "Discover sources" flow differs by account/tier | Mode B (URL injection) as fallback; Gemini-sourced URL list as robust default |
| Generation very slow or silently fails | 40-min timeout, per-poll logging, failure-state detection, `--resume` |
| Free-tier daily limits (queries/generations) | Fail fast with clear messages; single metadata ask per run (existing design) |
| Google bot detection on typing flows | Patchright + persistent profile (existing); use `page.type(..., delay=...)` for human-like typing in new inputs |
| Accidental modification of existing notebooks | Pre-create snapshot + assert-new-ID guard; every function takes only the created notebook's URL |

## Explicitly out of scope

- n8n / scheduling — the deliverable is a single Python CLI; cron/n8n can call it later.
- Blog publishing (`cli/publish_blog.py`, Phase 4 placeholder) — untouched.
- Thumbnail image generation — `thumbnail_prompt.txt` continues to be produced for manual use.
- Deleting/cleaning notebooks, except the optional test helper below.

## Build order & test plan

1. **`create.py`** standalone: run with `--show-browser`, confirm it creates + renames a notebook and prints its URL. Selector discovery for the real aria-labels/texts happens here in one interactive session; hard-code the discovered strategies.
2. **`sources.py` Mode B first** (URL add — deterministic, easiest to verify), then Mode A (Discover). Verify sources show as processed.
3. **Generation triggers** on the notebook from steps 1–2: trigger both overviews; confirm `wait_for_overviews` sees them appear.
4. **`autopipeline.py` end-to-end** with `--skip-upload` on a throwaway topic; inspect the bundle (video.mp4, audio.m4a, title.txt, description.md, tags.txt, chapters.txt, metadata.json).
5. One full run with `--privacy unlisted`; verify the video in YouTube Studio (title, description, tags, synthetic-media flag).
6. Optional: `cli/delete_notebook.py --url URL` cleanup helper — deletes only with interactive confirmation, intended for test notebooks.

Estimated size: ~500–700 new lines across 4 files plus a small non-breaking refactor of `cli/pipeline.py`. The fragile 20% is selector discovery (steps 1–3), which requires one session with the browser visible.
