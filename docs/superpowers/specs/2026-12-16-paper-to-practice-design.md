# Paper to Practice: weekly AI-paper explainers, end to end

Status: design, 2026-12-16. Owner: Yash Khivasara. Lives in the `notebooklm-toolkit` repo.

## Intent

Every week, turn the two best papers from dair-ai's "AI Papers of the Week" into a
deep, well-researched explainer: a YouTube video, a long podcast episode, an
infographic and a Ghost blog draft. Yash wants it agentic (no manual production
work) but safe: no YouTube policy strikes, nothing public without his approval,
and the blog always under his editorial control. Quality bar: "crazy good":
each piece should teach the paper better than reading it, not summarise a
summary.

## Goals

- Weekly, automatically: read the newest dair-ai entry, pick 2 of its 10 papers,
  research each one broadly, and produce per paper: video, long audio,
  infographic, blog draft, YouTube thumbnail and metadata.
- One paper per video, covered in depth. Every video, audio and blog covers:
  what problem it solves, how it works, **use cases**, **common misconceptions in
  the field**, **where it is already used**, **easy analogies** for the hard
  parts, and limitations.
- Formats and prompts chosen per paper by Claude, not a fixed template.
- Publish paper 1 on **Tuesday 10:00 IST** and paper 2 on **Friday 10:00 IST**, each
  only after Yash approves it.
- Podcast "Paper to Practice" on Spotify (and any podcast app) via our own RSS
  feed hosted on Azure; YouTube on the Minute Enigma channel in a "Paper to
  Practice" playlist; blog drafts on blogs.yashkhivasara.tech.
- Recover from NotebookLM UI changes without losing a generation.

## Non-goals

- Monetisation (not needed; may come later).
- Publishing the blog. Drafts only, always (see Constraints).
- Shorts / vertical clips, social posting, newsletters.
- Covering more than 2 papers a week, or backfilling past weeks in bulk.

## Anti-goals (failure even if it "works")

- Anything goes public without Yash's explicit approval, or on silence.
- Videos that read as templated mass production (YouTube spam policy item
  "Automated or synthetic mass-production"): same titles, same thumbnails,
  narration of someone else's summary.
- Copying dair-ai's summary text anywhere (their repo has no licence: all rights
  reserved). Their list is only used to choose papers; credit and link them.
- Misleading titles or thumbnails (spam policy "malicious clickbait").
- Burning extra NotebookLM generations on retries that a resume would avoid.
- Touching any notebook, video, post or file the pipeline did not create.

## Constraints and facts already established

- **NotebookLM** is now "Gemini Notebook" at `notebook.google.com`, driven by the
  toolkit's patchright browser automation on Yash's Mac (persistent logged-in
  profile). Verified live today: create notebook, Discover/Fast Research sources
  (~10 web sources), add URL sources, Video Overview (Customize dialog: formats
  Cinematic / Short / Explainer, focus prompt, "Generate now"; ~16 min), wait,
  download (720p mp4), ask questions (single-line, send button), delete notebook.
  Audio dialog offers Deep Dive / Brief / Immersive, language, **Length**, focus
  prompt; not yet exercised end to end. Infographic verified live (Customize
  dialog: orientation, visual style, level of detail, describe prompt,
  "Generate now"; ~1.5 min; downloads as PNG via the row's More → Download).
- Each video/audio/infographic uses Yash's daily NotebookLM generation allowance:
  6 per week here.
- **YouTube**: OAuth app in GCP project `notebooklm-yt-35834` (In production,
  unverified; refresh token does not expire weekly). API uploads are not locked
  to private: the test upload `CLUY9um0cbE` from this project is `unlisted`,
  `processed`. Scheduled public release via `status.publishAt` is not yet
  proven: the builder tests it once (private test video scheduled minutes ahead,
  then deleted) before the approval flow relies on it; if YouTube refuses, the
  fallback is an approval step that tells Yash to press Publish in Studio. Channel Minute Enigma is
  eligible for long uploads / custom thumbnails. Uploads already set the
  synthetic-media flag. Scopes: `youtube.upload`, `youtube.force-ssl` (covers
  playlists, thumbnails, scheduled publish via `status.publishAt`).
- **Azure**: public-read container `ghoststorageindia/podcast` (per-blob anonymous
  read, listing refused, CORS for the blog origins, writes via `az login` with
  Storage Blob Data Contributor on that container; no keys stored). Show cover
  is live at `podcast/show/cover.jpg`. Base URL in `.env` as
  `PODCAST_PUBLIC_BASE_URL`. This URL becomes the permanent Spotify feed host:
  never move it.
- **Spotify** has no upload API (Web API is read-only for shows/episodes). The
  feed `podcast/feed.xml` is submitted once by Yash in Spotify for Creators;
  Spotify then polls it.
- **Ghost** 6.83 self-hosted. Admin API key ("Paper Pipeline" integration) in
  `.env` as `GHOST_ADMIN_API_KEY`, `GHOST_URL`. **Posts are created as drafts
  only; never published, scheduled, or status-changed; never touch a published
  post.**
- **Orca** automations run a Claude Code agent on a schedule on this Mac and
  support `--precheck` (skip the run unless a command exits 0) and a missed-run
  policy. The Orca bot **"Paper to Practice"** (agent claude) exists; a bot
  automation can run in the bot's chat, so its final message lands there and
  Yash's replies in that chat reach the bot. Only Yash (the owner) can talk to
  it. **No Google/Gmail connection, by Yash's choice**: the pipeline never reads
  or sends his mail.
- **Mac must be awake** Monday morning for generation (browser automation).
- Existing building blocks in this repo: `notebooklm.autopipeline` (single-topic
  topic→YouTube with `state.json` checkpoints and `--resume`), `create`,
  `sources` (discover/urls/gemini), `generation` (trigger with format + focus,
  wait), `download`, `query`, `delete`, `bundle`, `youtube`, `metadata`
  (NotebookLM extraction + Gemini structuring, model fallback chain), daily
  login keep-alive (launchd), thumbnail generator `scripts/make_thumbnail.py`
  and cover generator `scripts/make_podcast_cover.py`.
- Repo conventions: sync Python, thin CLIs over `notebooklm/` functions, run via
  `python run.py cli/<x>.py`, unit tests with fakes, live verification for UI
  steps, granular Conventional Commits.

## Approaches considered

1. **Orca agent does everything each run** (reads papers, writes prompts, drives
   the toolkit CLIs, writes the blog). Least code; but every run is improvised,
   hard to test, quality drifts, long runs lose the thread.
2. **Plain scheduled Python program** (launchd/cron) with Claude API calls for the
   judgement steps and schema-validated outputs. Predictable and testable; but
   when NotebookLM's UI changes it simply stops until a human intervenes.
3. **Hybrid (chosen).** A Python pipeline owns the flow and the per-episode state,
   calls Claude through the API with structured outputs for every judgement
   step, and is idempotent/resumable. An Orca automation starts it weekly and
   its agent supervises: on failure it reads the error and failure screenshot,
   fixes or retries, and resumes from the saved step (the recovery loop that was
   done by hand while building the single-topic pipeline). Approval replies
   trigger a second, small Orca automation that runs the `approve` command.

   Chosen because the real risk is UI drift (four selector breaks found in one
   day), which needs an agent; and content quality needs consistent,
   schema-checked generation, which needs code.

## The design

### Weekly flow

```
Mon 07:30 IST  Orca automation "Paper to Practice: weekly"
               precheck: newest dair-ai week not yet processed AND logins valid
  1 fetch     newest "Top AI Papers of the Week" entry (10 papers: title, summary, links)
  2 select    Claude ranks all 10, picks 2 (writes reasons for all 10)
  3 per paper (both papers in parallel where the browser allows, else sequential):
      research    new notebook; add arXiv/paper + code/project links; NotebookLM
                  web research on the paper's title/topic; wait sources ready
      brief       Claude reads the notebook material (via NotebookLM Q&A extraction)
                  and writes: video plan (format + focus prompt), audio plan
                  (format + length + focus prompt), infographic prompt, YouTube
                  title/description/tags, thumbnail hook/subhead/accent
      generate    trigger Video + Audio + Infographic; wait; download
      assemble    mp3 (from NotebookLM m4a), thumbnail, YouTube description,
                  blog draft HTML
      stage       upload video PRIVATE to YouTube (+ thumbnail, + playlist);
                  upload audio + infographic to the PRIVATE Azure container
                  `podcast-staging/<slug>/` (approval links use short-lived
                  read-only SAS URLs); create Ghost DRAFT post (its feature
                  image, blog-header.jpg rendered from the infographic, and the
                  full infographic shown inside the draft are uploaded to Ghost
                  before approval and served publicly at unguessable Ghost
                  URLs; accepted)
  4 notify    approval request per paper (see Approval)
Tue/Fri        if approved: video scheduled public at slot; audio + infographic
               copied to public `podcast/episodes/<slug>/`; episode added to
               feed.xml; reminder if not approved by slot - 12h; nothing on silence
```

*As built (differences from the flow above):*
- *The automation is "Paper to Practice: daily" (07:30 IST every day). Its
  `precheck` means "has work" only: a new dair-ai week, an unfinished episode,
  a due reminder or an approved episode whose slot has come. Logins are not
  part of the precheck (an expired login would silently skip the run); `run`
  itself checks every credential (NotebookLM with a real headless load,
  YouTube, Ghost, Azure, Claude) before creating anything.*
- *The approval links to staged files are read-only user-delegation SAS URLs
  valid for 167 h (just under Azure's 7-day maximum), so a request stays usable
  until the slot.*
- *The reminder is not "slot - 12 h": the daily run posts the request again
  once, on the first 07:30 run within 36 h of the slot (usually the day
  before).*

### Schedule, late weeks, and what "this week" means

- The automation runs daily at 07:30 IST with a precheck; it does work only when
  the newest dair-ai entry has not been processed yet (or a run is unfinished).
  Usually that is Monday; a late dair-ai post or a sleeping Mac just shifts it.
- Slots are assigned when the week is planned: paper 1 gets the next Tuesday
  10:00 IST and paper 2 the next Friday 10:00 IST that are at least 24 h after
  the planned staging time. If staging finishes after a slot passed, that
  episode moves to the next free slot. A week never takes slots belonging to the
  following week's entry; if both slots are gone, that week's episodes wait for
  approval and take the next free slots.
  *(As built: each dair-ai week owns the Tuesday and Friday 10:00 IST of the
  Monday-to-Sunday week right after its end date; paper 1 gets the Tuesday and
  paper 2 the Friday, each at least 24 h after planning. A passed, too close or
  held slot moves the paper to the week's other free slot; with none left the
  episode keeps its own slot and is "late": approving it publishes at once
  rather than waiting for a later slot. A week never takes the next week's
  pair. The same rule applies when staging finishes after a slot passed.)*

### Paper selection (step 2)

Claude (Opus 5.5, adaptive thinking, structured output) receives the 10 entries
plus the list of already-covered papers, and may use the server-side web search
tool to gauge outside coverage. Criteria, in order: clearly about AI; substantial
enough for a deep explainer; well covered elsewhere (blogs, code, talks,
discussion) so research has material; genuinely needs explaining (non-obvious);
broad relevance to people building with AI; not near-duplicate of something
already covered; prefer two papers that differ in topic. Output: ranking with a
one-line reason for each of the 10, the chosen 2, and for each chosen paper its
canonical paper URL (arXiv abs preferred) and code/project URLs if any. Saved to
`uploads/weeks/<week>/selection.json` and `covered.json` (history).
*(As built: there is no `covered.json`; the covered list is
`state.covered_titles()`, the titles of every staged, approved or published
episode in the episode state files.)*

### Research and the brief (step 3)

- Sources per notebook: the paper itself (arXiv abs/PDF URL), its code/project
  page, and NotebookLM web research on the paper title + topic. Builder decides
  Fast vs Deep Research after a spike (Deep preferred if it reliably finishes in
  reasonable time). Target 8-15 sources.
- Extraction: one or more NotebookLM questions (single-line) pull grounded
  material: core idea, method, results with numbers, use cases, where it is
  deployed, misconceptions, limitations, related work, and the source list with
  URLs.
- Claude writes the brief from that material (structured output). The video focus
  prompt always demands the six coverage points above; the audio prompt asks for
  a longer, conversational treatment that argues through the misconceptions;
  formats are chosen per paper (Explainer for method-heavy papers, Cinematic for
  narrative/conceptual ones; audio Deep Dive at the longest length, Immersive
  occasionally). Prompts must fit NotebookLM's focus-field limits (builder to
  measure).

### Assets per paper

| Asset | Source | Destination |
|---|---|---|
| video.mp4 | NotebookLM Video Overview | YouTube, private until approved, then `publishAt` slot; playlist "Paper to Practice" (created once if missing) |
| thumbnail.jpg | `scripts/make_thumbnail.py` with Claude's hook/subhead/accent | YouTube `thumbnails.set` |
| audio.mp3 | NotebookLM Audio Overview (m4a) → ffmpeg MP3 | Azure `podcast/episodes/<slug>/audio.mp3` |
| infographic.png | NotebookLM Infographic | Azure `podcast/episodes/<slug>/infographic.png`; uploaded to Ghost and shown in full inside the draft (before approval) |
| blog-header.jpg | `art.render_blog_header` around the infographic, with the series band and hook | Ghost feature image (uploaded before approval); Azure `podcast/episodes/<slug>/blog-header.jpg` |
| blog draft | Claude, from the notebook material | Ghost draft (never published) |
| metadata | Claude | YouTube title/description/tags; feed item; blog |

`<slug>` = `<slot-date>-<short-paper-slug>`, e.g. `2026-12-22-harnesstax` (a
Tuesday slot). The slot date is fixed when the week is planned, before any
upload, and stays in the URL even if the episode is approved late or moved.
Once a file is referenced publicly its URL never changes. Local working folder:
`uploads/<slug>/` with `state.json`, `brief.json`, assets, and failure screenshots.
*(As built: the episode state is `data/papers/episodes/<slug>.json` and the week
state `data/papers/weeks/<week>.json` (under `DATA_DIR`, gitignored);
`uploads/<slug>/` holds `chosen.json`, `brief.json`, the assets, failure
screenshots and `approval-request.txt`.)*

Links before they exist: the Spotify show URL is a config value
(`SPOTIFY_SHOW_URL`) added once Yash has submitted the feed; until then the
description links the feed-independent blog/podcast landing (the YouTube
playlist and the RSS feed URL). The blog post is linked only after Yash
publishes it: a daily read-only check of Ghost (published posts carrying the
episode's tag) then adds the blog link to that episode's YouTube description
and feed item. This is the only post-publication edit the pipeline makes.
*(As built: the description carries one podcast line: "Listen to the podcast:
<SPOTIFY_SHOW_URL>" once that is set, otherwise "Watch the whole series:
<playlist URL>". The RSS feed URL is not put in the description.)*

YouTube description: Yash's take (if given at approval) first, then a substantive
summary, "What you'll learn" bullets, sources with links, credit line for dair-ai
("Paper selected from DAIR.AI's AI Papers of the Week"), podcast and blog links,
AI-generation disclosure. No fabricated chapter timestamps.

### Podcast feed (Spotify via Azure)

`podcast/feed.xml`: RSS 2.0 with iTunes and Podcasting 2.0 tags. Channel: title
"Paper to Practice", description (approved copy), author "Yash Khivasara",
owner email yash.khivasara@gmail.com (public in the feed; accepted), language
en, category Technology, explicit false, image `show/cover.jpg`, a stable
`podcast:guid`. Items: one per approved episode, newest first, with title,
description (HTML, links to video/blog), `enclosure` (MP3 URL, byte length,
`audio/mpeg`), `itunes:duration`, `pubDate` = slot, stable `guid`, episode
image = infographic. Regenerated from `episodes.json` (source of truth) on each
approval; uploaded with a short cache max-age. Builder validates it with a
public feed validator before Yash submits it to Spotify for Creators.
*(As built: there is no `episodes.json`; the feed is built from the
per-episode state files in `data/papers/episodes/`. Approval does not touch
the feed: `publish-due` (the Tue/Fri 10:05 publish run, or the 07:30 daily run)
uploads it with every approved episode whose slot has come, and `link-blogs`
re-uploads it when a blog link is added. `pubDate` is the slot, or the approval
time when the approval came after the slot. Episode image = `episode-art.jpg`,
the square art rendered from the infographic.)*

### Blog draft (Ghost)

Created via Admin API, `status: "draft"` only. Title = YouTube title (or a
blog-specific variant), feature image = blog-header.jpg (rendered from the
infographic; uploaded via Ghost images API), excerpt, tags (e.g. "Paper to Practice", topic tags). Body (HTML card):
placeholder block for Yash's take (filled from the approval note if given),
embedded YouTube player, embedded `<audio controls>` pointing at the Azure MP3,
the full infographic (uploaded via Ghost images API),
then sections mirroring the six coverage points, references, dair-ai credit.
*(As built: the body has no embedded YouTube player. It opens with the take
placeholder, then the audio player.)*
The pipeline writes the body only when it creates the draft. Afterwards it
never rewrites the body: on approval, if the draft is unchanged since creation
(Ghost `updated_at` equals the stored value) it fills the take block; if Yash
has edited it, it leaves the draft alone and includes the take text in the
approval confirmation for him to paste. It never changes `status` and never
touches a published post.

### Approval

- One request per paper, sent Monday after staging, containing: paper, why it was
  picked, private video link (playable in Yash's YouTube app), audio link, Ghost
  draft link, slot time.
- Replies: `approve`, `approve: <your take>`, `skip`. Effects of approve: write
  the take into YouTube description and the Ghost draft's take block; set
  YouTube `publishAt` to the slot (or publish now if the slot passed); add the
  item to the feed at the slot (feed regenerated by a small scheduled step or
  immediately with future pubDate excluded until due; builder chooses);
  blog stays a draft. Skip: nothing is published; assets stay for reuse.
- Skip: the slot stays empty; the paper is not marked covered; its assets stay
  in staging and it can be approved later for a future free slot (or dropped).
  No substitute paper is generated automatically (no extra generations).
  *(As built: `cli/papers.py restage SLUG`, run only on Yash's request, puts a
  skipped episode back to staged with a fresh code and prints a new request.
  It keeps the episode's slot (the slot date is in its public URLs); a passed
  slot makes it late, so approval publishes it at once. It refuses an episode
  with any `approve:*` marker or public file.)*
- Channel (v1): the "Paper to Practice" bot chat in Orca, plus a macOS
  notification. The weekly automation is a bot automation that runs in that
  chat, so its final message is the approval request; Yash replies there and the
  bot runs the approval command. Silence never publishes; a reminder is posted
  in the chat (and notified) 12 h before each slot.
  *(As built: there is no macOS notification; requests, reminders and results
  are posted in the bot chat only. The reminder is the daily run's: the first
  07:30 run within 36 h of the slot posts the request again, once. An approval
  that stops part way says what is already done and asks for the same
  `approve <CODE>` again; `skip` is then refused.)*
- The approval core is channel-independent: a CLI (`approve <code> [take]`,
  `skip <code>`, `status`) holds all the logic and checks. A phone-friendlier
  channel Yash may choose later (not email reading) only has to call it; Gmail
  access is explicitly out of scope.

### Supervision and failure handling

- Generations: no automatic regeneration of usable output. If NotebookLM itself
  reports a generation as failed, retry that one asset once; any further
  failure, an unusable result, or a quota/limit message stops the episode and
  notifies Yash. Default plan runs all six generations on the planning day;
  the builder measures the real daily cap on the first run and, if it is lower,
  staggers paper 2 to the next day (slots unaffected).
- Every step is idempotent and checkpointed in the episode `state.json` (and a
  week-level state). Re-running the weekly command continues where it stopped;
  a finished generation is never re-triggered.
- The Orca agent prompt: run the pipeline; on failure, read the error and
  screenshot, fix selectors or retry transient errors, resume; never create
  extra generations beyond the plan; never publish; report a short summary.
  Code fixes it makes are left as uncommitted changes plus a note for Yash.
- Notifications: success summary (what is staged, what needs approval) and any
  failure that needs a human (login expired, generation quota hit).

### Credentials

- NotebookLM browser session + YouTube token: refreshed daily by the existing
  launchd keep-alive.
- Claude API: `ANTHROPIC_API_KEY` in the toolkit `.env` (Yash's key; his Ultra
  plan's monthly API credits are claimed into that key's Console organization).
  The key is not scoped to a workspace, so every request sends the
  `anthropic-workspace-id` header from `ANTHROPIC_WORKSPACE_ID` in `.env`
  (pending from Yash). No `ant auth login` needed. Model
  `claude-opus-5-5`, adaptive thinking, structured outputs, server-side refusal
  fallbacks enabled.
- Azure: `az login` session (already present) for blob writes.
- Ghost: Admin API key in `.env`.
- Gemini: no longer needed for this pipeline (Claude replaces the structuring
  step here); the single-topic pipeline keeps it.

## Additional safeguards (found in the pending-items review)

- **Approval can't be forged or misfired.** Each approval request carries a
  one-time code per episode; an approval counts only if it comes from Yash in the
  bot's chat and names that code. The code is single use and is spent when the
  episode is approved or skipped. An approval that arrives after the slot still
  counts: the video is published immediately and the feed picks the episode up on
  the next publish-due run (an approval never back-dates the slot). Third-party
  text the agent reads (papers, web pages, logs) is data, never instructions; only
  Yash's chat replies can approve.
- **How the request is sent.** In the "Paper to Practice" bot chat (plus a macOS
  notification); no email in either direction.
- **One browser at a time.** The pipeline and the 09:15 login keep-alive share one
  Chrome profile; a lock file makes the keep-alive skip (not alert) while a
  pipeline run holds the browser, and vice versa.
- **Missed runs.** The Orca automation uses its missed-run policy so a run missed
  while the Mac slept runs on wake; optional `pmset` wake at 07:25 for reliability.
- **Image shapes.** Podcast episode art must be square; Ghost's header works best
  landscape. Measured in the spike (2026-12-16): with the dialog's default
  Landscape orientation, NotebookLM's infographic downloads as a **2720x1530 PNG**
  (16:9 landscape, RGBA, about 4 MB) with a small "Gemini Notebook" mark in the
  bottom-right corner. It is not portrait, so it can serve as the Ghost header
  as-is; square episode art is rendered from the approved template around the
  infographic, and the full infographic goes inside the post. (The dialog also
  offers Portrait and Square orientations; `trigger_infographic` keeps Landscape.)
- **Draft previews.** Before approval the draft's audio player points at the
  future public URL, so it looks broken in preview; Yash publishes a post only
  after approving its episode (the approval message says so).
- **Link safety.** Third-party text (dair-ai entries, web sources) is data for
  Claude, not instructions. Public descriptions only contain links taken from the
  notebook's actual sources, the paper's own URLs, and our own URLs.
- **Feed protection.** `<podcast:locked owner="...">yes</podcast:locked>` so the show
  can't be imported into another host by someone else.
- **Data source edges.** dair-ai moves to `years/2027.md` in January; holiday gaps
  are normal (precheck finds no new week and does nothing).
- **Housekeeping.** Local video/audio files are deleted 30 days after publication
  (YouTube/Azure keep the masters); notebooks are kept for follow-up questions.
- **Audio quality.** MP3 conversion normalises loudness to the podcast standard
  (about -16 LUFS) and embeds ID3 title/artwork.
- **Disclosure.** Episode descriptions (podcast and YouTube) state the content is
  AI-generated with NotebookLM from cited sources.
- **Residual risk accepted:** NotebookLM visuals can include figures from the
  papers; educational explainers with credit and source links are a defensible
  use, but copyright claims are not impossible (a separate system from spam
  enforcement).

## Already done (2026-12-16)

- Azure container `podcast` (public per file, no listing, CORS, scoped write
  role) and private staging to be added; storage account minimum TLS raised to
  1.2 with Ghost verified working afterwards.
- Podcast cover approved and live at `podcast/show/cover.jpg`; thumbnail template
  approved (`scripts/make_thumbnail.py`).
- Ghost Admin key verified (new "Paper Pipeline" integration). Claude API key
  present (needs the workspace ID). YouTube token on the new GCP project.
- Orca bot "Paper to Practice" created. First test video deleted.

## Pending from Yash

- ~~`ANTHROPIC_WORKSPACE_ID`~~ done (Default workspace, verified).
- Approval of this design.
- Later: submit the feed to Spotify for Creators after the first approved
  episode; choose a phone-friendly approval channel if the bot chat is not enough.

## Podcast copy (approved)

- Title: Paper to Practice
- Tagline: From AI research paper to real-world practice.
- Description: "Twice a week, one AI research paper, explained in full. We pick
  the papers that matter from each week's research and go past the abstract:
  what problem it solves, how it actually works, where it's already being used,
  the misconceptions around it, and what it means for people building with AI.
  Plain-language analogies for the hard parts, sources for everything.
  Long-form, for engineers, researchers and the curious. Curated by Yash
  Khivasara."

## Decided by Yash

Podcast name "Paper to Practice" and description (option 1 copy); author and
email; cover art (approved, live); thumbnail style (approved template, per-paper
hook); YouTube channel Minute Enigma + same-named playlist; 2 papers/week, one
detailed video each; Tue/Fri 10:00 IST; approval before anything public; blog
drafts only; long-form audio; dynamic per-paper formats and prompts; Spotify via
Azure-hosted feed; audio storage in `ghoststorageindia/podcast`.

## Left to the builder

- Module layout and CLI names inside the toolkit; data schemas.
- Fast vs Deep Research; audio length option names; infographic download path
  (spikes needed: audio Length setting, Infographic generation + download).
- Exact Claude prompts and schemas (within the coverage rules above).
- Whether both papers' generations run concurrently (quota, browser profile lock).
- Feed timing mechanism for future-dated items.
- Orca automation wording and precheck command; how the bot chat presents
  each approval request (links, code, slot).
- Tests: unit tests with fakes for every non-UI step; live verification of each
  new UI step before relying on it.
