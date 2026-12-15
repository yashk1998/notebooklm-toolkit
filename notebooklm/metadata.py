"""Generate YouTube + blog metadata.

Flow:
    1. NotebookLM extracts source-grounded raw material (key claims, all source citations,
       suggested chapter outline, audience hook).
    2. Gemini structures that into the JSON schema we need for upload.

This split is necessary because NotebookLM ignores JSON-format instructions and only
answers source-grounded prose, while Gemini reliably returns structured JSON but does
not have access to the notebook sources.
"""

import json
import os
import re
from typing import Dict, Optional

from notebooklm.query import ask_notebooklm


_EXTRACTION_PROMPT = """You are preparing material for a YouTube content creator on the topic:

    {topic}

From the sources in this notebook, extract the following — use ONLY information present in the sources, never invent:

1. KEY CLAIMS — 4 to 8 bullets. The central technical claims, results, or arguments. Be specific (numbers, model names, dataset names).

2. CITED SOURCES — for every paper, blog post, repo, or document referenced in the notebook, list:
     - Title
     - Authors / org (if mentioned)
     - URL or arXiv ID or DOI (if mentioned)
   If no URL is available for a source, write "no URL in notebook".

3. CHAPTERS — propose 5 to 8 natural chapter divisions for a 8-12 minute video covering this material. Format as "MM:SS  Section Title" (best-effort timestamps starting at 00:00).

4. STAKES — in 2 to 3 sentences, why a mid-to-senior ML engineer should care about this work. What's the practical implication, what's surprising, what's at stake.

5. SUMMARY — a 4-6 sentence prose summary suitable for a blog post intro.

Use plain text with clear section headers. Do not output JSON.
"""


_STRUCTURING_PROMPT = """You are a YouTube content strategist for a channel on LLM evaluation,
agent harnesses, and production LLM infrastructure. The audience is mid-to-senior ML/AI
engineers and founders.

A NotebookLM-generated Video Overview was produced for the topic:

    {topic}

Below is source-grounded material extracted from the notebook the video was built from.
Use ONLY this material — do not invent claims, URLs, or numbers.

----- NOTEBOOK MATERIAL -----
{material}
----- END NOTEBOOK MATERIAL -----

Produce a single JSON object matching the provided schema. Constraints:

- title: <= 95 chars, no clickbait, no all-caps, includes the topic keyword naturally.
- description: <= 4500 chars. Opens with a one-sentence summary of what the video covers.
  3-6 short paragraphs. Includes a "References" section listing every source from the
  notebook material above (title + URL on one line each). Ends with a CTA line that
  contains the literal text "{{NEWSLETTER_LINK}}" exactly once (do not invent a URL).
- tags: 12-20 short strings, no '#', no spaces inside tags.
- chapters: array of {{"timestamp": "MM:SS", "title": "..."}}; first chapter MUST be at
  "00:00" titled "Intro".
- thumbnail_prompt: 2-3 sentences describing a thumbnail for a designer — include a
  4-6 word headline, 2-3 visual elements, and a color palette.
- blog_summary: <= 1200 chars, markdown, 2-3 paragraphs. Reads as a short blog intro
  that contextualizes the video; will sit above an embedded YouTube player on Ghost.
- altered_content: always true (NotebookLM-generated video).
"""


_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "description": {"type": "STRING"},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "chapters": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "timestamp": {"type": "STRING"},
                    "title": {"type": "STRING"},
                },
                "required": ["timestamp", "title"],
            },
        },
        "thumbnail_prompt": {"type": "STRING"},
        "blog_summary": {"type": "STRING"},
        "altered_content": {"type": "BOOLEAN"},
    },
    "required": ["title", "description", "tags", "chapters", "thumbnail_prompt", "blog_summary", "altered_content"],
}


def _strip_notebooklm_chrome(text: str) -> str:
    text = re.sub(r"\n\nEXTREMELY IMPORTANT.*$", "", text, flags=re.DOTALL).strip()
    return text


def _structure_with_gemini(topic: str, material: str, model: Optional[str] = None) -> Optional[Dict]:
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("  GEMINI_API_KEY not set; skipping structuring step.")
        return None

    try:
        from google import genai
        from google.genai import types

        from notebooklm.gemini import generate_with_fallback
    except ImportError:
        print("  google-genai not installed; run: pip install google-genai")
        return None

    # 120s cap: an overloaded model can otherwise hang the run indefinitely.
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=120_000))
    prompt = _STRUCTURING_PROMPT.format(topic=topic, material=material)
    try:
        response, used = generate_with_fallback(
            client,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_SCHEMA,
                temperature=0.3,
            ),
            models=[model] if model else None,
        )
        print(f"  Structured with {used}")
    except Exception as e:
        print(f"  Gemini API error: {e}")
        return None

    text = (response.text or "").strip()
    if not text:
        print("  Gemini returned empty response.")
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        print(f"  Gemini returned non-JSON despite schema constraint: {e}")
        return None


def generate_youtube_metadata(
    notebook_url: str,
    topic: str,
    headless: bool = True,
) -> Optional[Dict]:
    """Extract source-grounded material from NotebookLM, then structure with Gemini.

    Returns a dict with the schema fields, or {"_raw": <text>} on partial failure,
    or None on total failure.
    """
    print(f"  [1/2] Extracting source-grounded material from NotebookLM...")
    extraction = ask_notebooklm(
        question=_EXTRACTION_PROMPT.format(topic=topic),
        notebook_url=notebook_url,
        headless=headless,
    )
    if not extraction:
        print("  NotebookLM extraction returned nothing.")
        return None

    material = _strip_notebooklm_chrome(extraction)

    print(f"  [2/2] Structuring metadata via Gemini ({len(material)} chars input)...")
    structured = _structure_with_gemini(topic=topic, material=material)
    if structured:
        return structured

    print("  Falling back to raw extraction; metadata files will not be fully populated.")
    return {"_raw": material}
