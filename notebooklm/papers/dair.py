"""Weekly paper entries from dair-ai's "AI Papers of the Week" repository.

The README lists weeks newest first, each linking to a section of a year file
(``years/<year>.md#<anchor>``). A section holds a markdown table whose rows
look like ``| N) **Title** - summary <br>● bullet | [Paper](url), [Tweet](url) |``.

The summaries are input for Claude only and must never be copied into any
published output.
"""

import re
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta

import requests

RAW_BASE = "https://raw.githubusercontent.com/dair-ai/AI-Papers-of-the-Week/main"
README_URL = f"{RAW_BASE}/README.md"
TIMEOUT = 30
EXPECTED_PAPERS = 10

_MONTHS = {
    name: number
    for number, name in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"],
        start=1,
    )
}

_README_ITEM = re.compile(r"^\s*[-*]\s+\[(?P<title>[^\]]+)\]\((?P<href>(?:\./)?years/[^)\s]+\.md#[^)\s]+)\)")
_HEADING = re.compile(r"^##\s+(?P<text>.+?)\s*$")
_ROW = re.compile(r"^\|\s*(?P<rank>\d+)\)\s*(?P<body>.*)$")
_TITLE = re.compile(r"\*\*(?P<title>.+?)\*\*")
_LINK = re.compile(r"\[(?P<label>[^\]]+)\]\((?P<url>[^)\s]+)\)")
_BR = re.compile(r"\s*<br\s*/?>\s*", re.IGNORECASE)
_WEEK = re.compile(r"\((?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2})\s*-\s*(?P<end_month>[A-Za-z]+)\s+(?P<end_day>\d{1,2})\)")
_YEAR = re.compile(r"(\d{4})\s*$")


@dataclass
class PaperEntry:
    rank: int
    title: str
    summary: str
    links: dict[str, str] = field(default_factory=dict)


@dataclass
class Week:
    id: str  # ISO start date
    title: str
    papers: list[PaperEntry] = field(default_factory=list)
    end: str | None = None  # ISO end date, read from the heading (see ``week_end``)


def week_end(week: Week) -> date:
    """The week's last day: ``week.end`` when the heading gave it, else six days after the start."""
    if week.end:
        return date.fromisoformat(week.end)
    return date.fromisoformat(week.id) + timedelta(days=6)


def parse_readme(md: str) -> list[tuple[str, str]]:
    """Return ``(title, "years/<year>.md#<anchor>")`` for each week, in README order."""
    items = []
    for line in md.splitlines():
        match = _README_ITEM.match(line)
        if match:
            href = match["href"].removeprefix("./")
            items.append((match["title"].strip(), href))
    return items


def _slug(heading: str) -> str:
    """GitHub heading anchor: lowercase, drop punctuation, spaces to hyphens."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return text.replace(" ", "-")


def _parse_links(cell: str) -> dict[str, str]:
    links: dict[str, str] = {}
    for match in _LINK.finditer(cell):
        links.setdefault(match["label"].strip().lower(), match["url"])
    return links


def _parse_row(line: str) -> PaperEntry | None:
    match = _ROW.match(line.strip())
    if not match:
        return None
    body = match["body"].strip()
    if body.endswith("|"):
        body = body[:-1]
    # The links cell is the last one; titles and summaries may contain pipes.
    text, _, links_cell = body.rpartition("|")
    title = _TITLE.search(text)
    if not title:
        return None
    summary = text[title.end():].strip()
    summary = re.sub(r"^[-–—:]\s*", "", summary)
    summary = _BR.sub("\n", summary).strip()
    return PaperEntry(
        rank=int(match["rank"]),
        title=title["title"].strip(),
        summary=summary,
        links=_parse_links(links_cell),
    )


def _week_id(heading: str, anchor: str) -> str:
    """ISO start date of the week.

    dair-ai files a week that spans New Year under the end year, so for a
    rollover week (start month after end month) the start is the year before.
    """
    return _week_dates(heading, anchor)[0].isoformat()


def _week_dates(heading: str, anchor: str) -> tuple[date, date]:
    """``(start, end)`` of the week named in ``heading`` (the end is in the heading year)."""
    week = _WEEK.search(heading)
    year = _YEAR.search(heading) or _YEAR.search(anchor)
    if not week or not year or week["month"].lower() not in _MONTHS:
        raise ValueError(f"cannot read the week start date from {heading!r}")
    start_month = _MONTHS[week["month"].lower()]
    end_month = _MONTHS.get(week["end_month"].lower())
    if end_month is None:
        raise ValueError(f"cannot read the week end month from {heading!r}")
    start_year = int(year[1]) - 1 if start_month > end_month else int(year[1])
    return (date(start_year, start_month, int(week["day"])),
            date(int(year[1]), end_month, int(week["end_day"])))


def parse_year_file(md: str, anchor: str) -> Week:
    """Parse the section whose heading slug matches ``anchor``.

    ``anchor`` may be a bare fragment or the full README href
    (``years/2026.md#...``). The week id uses the heading year, minus one for a New Year rollover week.
    """
    fragment = anchor.rsplit("#", 1)[-1]
    lines = md.splitlines()
    start = heading = None
    for index, line in enumerate(lines):
        match = _HEADING.match(line)
        if match and _slug(match["text"]) == fragment:
            start, heading = index, match["text"]
            break
    if start is None:
        raise ValueError(f"section {fragment!r} not found in year file")

    papers = []
    for line in lines[start + 1:]:
        if line.strip() == "---" or _HEADING.match(line):
            break
        entry = _parse_row(line)
        if entry:
            papers.append(entry)
    if not papers:
        raise RuntimeError(
            f"no papers parsed from section {fragment!r}; the dair-ai table format may have changed"
        )
    if len(papers) != EXPECTED_PAPERS:
        print(
            f"warning: expected {EXPECTED_PAPERS} papers in section {fragment!r}, "
            f"parsed {len(papers)}",
            file=sys.stderr,
        )
    start, end = _week_dates(heading, fragment)
    return Week(id=start.isoformat(), title=heading, papers=papers, end=end.isoformat())


def paper_url(entry: PaperEntry) -> str | None:
    """Prefer an arxiv.org link, else the ``paper`` link, else ``None``."""
    for url in entry.links.values():
        if "arxiv.org/" in url:
            return url
    return entry.links.get("paper")


def _http_get(url: str) -> str:
    response = requests.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    return response.text


def fetch_latest_week(fetch=_http_get) -> Week:
    """Fetch the newest week. ``fetch(url) -> str`` is injectable for tests."""
    items = parse_readme(fetch(README_URL))
    if not items:
        raise RuntimeError("no weekly entries found in the dair-ai README")
    _, href = items[0]
    year_file, _, _ = href.partition("#")
    return parse_year_file(fetch(f"{RAW_BASE}/{year_file}"), href)
