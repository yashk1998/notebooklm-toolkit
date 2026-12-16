"""Pick the two best papers of a dair-ai week for Paper to Practice.

Claude ranks all entries and chooses two; deterministic checks then guard the
result. ``select_papers`` is pure: callers pass ``covered`` (see
``state.covered_titles``) and save the outcome themselves. dair-ai summaries
go to Claude as input only and are never copied into the output.
"""

import re

from pydantic import BaseModel

from notebooklm.papers.claude import structured
from notebooklm.papers.dair import Week, paper_url

WEB_SEARCH_TOOL = {"type": "web_search_20260318", "name": "web_search", "max_uses": 10}

SELECTION_SYSTEM = """\
You choose the two best papers from one week of dair-ai's "AI Papers of the \
Week" for "Paper to Practice", a video and podcast series that explains a \
paper deeply and shows how to use it when building with AI.

You get the week's entries (rank, title, short summary, links) and a list of \
papers already covered. You may use web search to gauge how much outside \
coverage a paper has and to find a canonical paper URL or code/project URLs.

Judge every entry against these criteria, in this order of importance:
1. Clearly about AI (models, training, agents, evaluation, systems), not \
tangential.
2. Substantial enough for a deep explainer, not a thin or incremental result.
3. Well covered elsewhere (blogs, code, talks, discussion) so there is \
research material to draw on.
4. Genuinely needs explaining: the idea is non-obvious, not self-explanatory.
5. Broad relevance to people building with AI.
6. Not a near-duplicate of anything already covered.
7. Prefer two papers that differ in topic, each with its own distinct angle.

Output:
- rankings: one entry for every paper of the week, best first, with its \
original title, a one-line reason of your own (never paste the summary), and \
chosen=true only for the two picks.
- chosen: exactly 2 papers, each with its title exactly as given in the week \
list, its canonical paper URL (arXiv abs page preferred; otherwise the best \
paper, blog or PDF URL from the entry's links or one you found), code or \
project URLs if any, and a one-sentence angle saying what this episode will \
focus on, different from the other pick's.
Never choose a paper from the already-covered list. Write every reason and \
angle in your own words.
"""


class Ranked(BaseModel):
    rank: int
    title: str
    reason: str
    chosen: bool


class Chosen(BaseModel):
    title: str
    paper_url: str
    code_urls: list[str]
    angle: str


class Selection(BaseModel):
    rankings: list[Ranked]
    chosen: list[Chosen]


def _norm(title: str) -> str:
    return re.sub(r"\s+", " ", title).strip().casefold()


def _is_http_url(url: str) -> bool:
    return bool(re.match(r"https?://\S+$", (url or "").strip()))


def _user_prompt(week: Week, covered: list[str]) -> str:
    lines = [f"Week: {week.title} ({week.id})", "", "Entries:"]
    for entry in week.papers:
        lines.append(f"\n{entry.rank}. {entry.title}")
        lines.append(f"   Summary: {entry.summary}")
        known = paper_url(entry)
        lines.append(f"   Paper URL: {known or 'none listed (search for one)'}")
        for label, url in entry.links.items():
            lines.append(f"   Link ({label}): {url}")
    lines += ["", "Already covered (do not choose these):"]
    lines += [f"- {t}" for t in covered] or ["- (none yet)"]
    return "\n".join(lines)


def _violations(selection: Selection, week: Week, covered: list[str]) -> list[str]:
    problems: list[str] = []
    chosen = selection.chosen
    if len(chosen) != 2:
        problems.append(f"chose {len(chosen)} papers; choose exactly 2")
    week_titles = {_norm(p.title) for p in week.papers}
    covered_norm = {_norm(t) for t in covered}
    for pick in chosen:
        key = _norm(pick.title)
        if key not in week_titles:
            problems.append(
                f'"{pick.title}" is not a paper of this week; '
                "use a title exactly as listed"
            )
        if key in covered_norm:
            problems.append(f'"{pick.title}" is already covered; pick another')
        if not _is_http_url(pick.paper_url):
            problems.append(
                f'"{pick.title}" has no usable paper URL (needs an http(s) URL; '
                "search for the canonical one if the entry lists none)"
            )
        if not pick.angle.strip():
            problems.append(f'"{pick.title}" needs a one-sentence angle')
    if len(chosen) == 2:
        a, b = chosen
        if _norm(a.title) == _norm(b.title) or a.paper_url.strip() == b.paper_url.strip():
            problems.append("the two picks must be distinct papers on distinct topics")
        elif _norm(a.angle) == _norm(b.angle):
            problems.append("the two picks must have distinct angles")
    return problems


def select_papers(week: Week, covered: list[str]) -> Selection:
    """Ask Claude for the 2 best papers; validate; re-ask once on a violation.

    Raises ``ValueError`` if the second answer still violates a rule.
    """
    user = _user_prompt(week, covered)
    selection = structured(Selection, SELECTION_SYSTEM, user, tools=[WEB_SEARCH_TOOL])
    problems = _violations(selection, week, covered)
    if not problems:
        return selection

    retry = (
        f"{user}\n\nYour previous answer was rejected:\n"
        + "\n".join(f"- {p}" for p in problems)
        + "\n\nPrevious answer:\n"
        + selection.model_dump_json()
        + "\n\nAnswer again with the same output format, fixing every problem above."
    )
    selection = structured(Selection, SELECTION_SYSTEM, retry, tools=[WEB_SEARCH_TOOL])
    problems = _violations(selection, week, covered)
    if problems:
        raise ValueError("paper selection rejected after retry: " + "; ".join(problems))
    return selection
