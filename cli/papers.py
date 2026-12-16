#!/usr/bin/env python3
"""Paper to Practice: the weekly paper-to-episode pipeline and its approval commands.

    python run.py cli/papers.py run [--dry-run] [--show-browser]
    python run.py cli/papers.py status
    python run.py cli/papers.py request SLUG          # reprint an approval request
    python run.py cli/papers.py approve CODE [--take "your take"]
    python run.py cli/papers.py skip CODE
    python run.py cli/papers.py restage SLUG          # a skipped episode, back up for approval
    python run.py cli/papers.py publish-due
    python run.py cli/papers.py link-blogs
    python run.py cli/papers.py reminders             # reprint requests whose slot is within 36 h
    python run.py cli/papers.py precheck              # exit 0 when there is work, else 1
    python run.py cli/papers.py precheck --publish    # exit 0 when publish-due has an episode to add
    python run.py cli/papers.py cleanup
    python run.py cli/papers.py --debug <command>     # show full tracebacks on errors

``run`` checks credentials (NotebookLM, YouTube, Ghost, Azure, Claude) first, then
reads the newest dair-ai week, picks two papers and stages each episode
(private video, private audio, Ghost draft), then prints its approval request.
Progress is saved after every step; running it again continues where it stopped.
Nothing is published until ``approve`` gets a valid code. Errors go to stderr as one
line (exit 1); ``--debug`` or ``PAPERS_DEBUG=1`` adds the traceback.
"""

import argparse
import os
import sys
import traceback
from datetime import datetime

from notebooklm.papers import approval, pipeline, state
from notebooklm.papers.schedule import IST


def _now() -> datetime:
    return datetime.now(IST)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _one_line(error: BaseException) -> str:
    first = (str(error).strip().splitlines() or [""])[0]
    return f"{type(error).__name__}: {first}" if first else type(error).__name__


def _run(args) -> int:
    try:
        episodes = pipeline.run_week(_now(), headless=not args.show_browser, dry_run=args.dry_run)
    except pipeline.PreflightError as error:
        for problem in error.problems:
            _err(problem)
        _err("Nothing was created; fix the above, then run again.")
        return 1
    except pipeline.PipelineError as error:
        _err(f"Pipeline stopped: {error}")
        _err("Fix the cause, then run again: python run.py cli/papers.py run")
        return 1
    if not args.dry_run:
        for ep in episodes:
            print(f"{ep.slug}: {ep.status}")
    return 0


def _status(args) -> int:
    episodes = state.all_episodes()
    if not episodes:
        print("No episodes yet.")
        return 0
    for ep in episodes:
        slot = approval._slot_text(pipeline._slot(ep))
        print(f"{ep.slug}  {ep.status:<9}  {slot}  next: {pipeline.next_step(ep)}")
    return 0


def _load(slug: str):
    """The episode for ``slug``, or None after printing why (bad slug, no such episode)."""
    try:
        return state.load_episode(slug)
    except ValueError as error:
        _err(str(error))
    except FileNotFoundError:
        _err(f"No episode {slug!r}.")
    return None


def _request(args) -> int:
    ep = _load(args.slug)
    if ep is None:
        return 1
    if ep.status != "staged":
        _err(f"{ep.slug} is {ep.status}, not awaiting approval; there is no request to send.")
        return 1
    print(pipeline.send_request(ep))
    return 0


def _answer(text: str) -> int:
    print(text)
    return 1 if text.startswith(approval.REFUSED) else 0


def _approve(args) -> int:
    try:
        return _answer(pipeline.approval.approve(args.code, args.take, _now()))
    except approval.ApprovalIncomplete as error:
        print(f"Approval not finished: {error}")  # stdout, like a refusal: the bot relays it
        return 1


def _skip(args) -> int:
    return _answer(pipeline.approval.skip(args.code))


def _restage(args) -> int:
    result = approval.restage(args.slug, _now())
    if isinstance(result, str):
        return _answer(result)
    late = " Its slot has passed, so approving publishes it at once." if pipeline._slot(result) <= _now() else ""
    print(f"Restaged {result.slug} with a fresh code.{late}\n")
    print(pipeline.send_request(result))
    return 0


def _publish_due(args) -> int:
    published = pipeline.publish_due(_now())
    print("Published: " + ", ".join(published) if published else "Nothing due.")
    return 0


def _link_blogs(args) -> int:
    linked = pipeline.link_blogs(_now())
    print("Linked blogs: " + ", ".join(linked) if linked else "No newly published blog posts.")
    return 0


def _precheck(args) -> int:
    if args.publish:
        return 0 if pipeline.has_publish_work(_now()) else 1
    return 0 if pipeline.has_work(_now()) else 1


def _reminders(args) -> int:
    texts, errors = pipeline.send_reminders(_now())
    if texts:
        print("\n\n".join(texts))
    elif not errors:
        print("No reminders due.")
    for line in errors:
        _err(f"reminder not sent (retried next run): {line}")
    return 1 if errors else 0


def _cleanup(args) -> int:
    removed = pipeline.cleanup_local(_now())
    for path in removed:
        print(f"deleted {path}")
    if not removed:
        print("Nothing to clean up.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Paper to Practice weekly pipeline")
    parser.add_argument("--debug", action="store_true", help="Show full tracebacks on errors")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Plan the newest week and stage its episodes (resumable)")
    run.add_argument("--dry-run", action="store_true", help="Plan and print only; create nothing")
    run.add_argument("--show-browser", action="store_true")
    run.set_defaults(fn=_run)

    sub.add_parser("status", help="List episodes with slot, status and next step").set_defaults(fn=_status)

    req = sub.add_parser("request", help="Reprint an episode's approval request")
    req.add_argument("slug")
    req.set_defaults(fn=_request)

    appr = sub.add_parser("approve", help="Approve a staged episode by its code")
    appr.add_argument("code")
    appr.add_argument("--take", help="Your take, added to the YouTube description and the draft")
    appr.set_defaults(fn=_approve)

    skip = sub.add_parser("skip", help="Skip a staged episode by its code")
    skip.add_argument("code")
    skip.set_defaults(fn=_skip)

    restage = sub.add_parser("restage", help="Put a skipped episode back up for approval (fresh code)")
    restage.add_argument("slug")
    restage.set_defaults(fn=_restage)

    sub.add_parser("publish-due", help="Add approved episodes whose slot has come to the feed") \
        .set_defaults(fn=_publish_due)
    sub.add_parser("link-blogs", help="Link newly published blog posts (read-only on Ghost)") \
        .set_defaults(fn=_link_blogs)
    sub.add_parser("reminders", help="Reprint approval requests whose slot is within 36 h (once per slot)") \
        .set_defaults(fn=_reminders)
    pre = sub.add_parser("precheck", help="Exit 0 when the daily automation has work, else 1")
    pre.add_argument("--publish", action="store_true",
                     help="Only: an approved episode's slot has come and publish-due has not added it yet")
    pre.set_defaults(fn=_precheck)
    sub.add_parser("cleanup", help="Delete local media 30 days after publication").set_defaults(fn=_cleanup)

    args = parser.parse_args()
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        _err("Interrupted; run the command again to continue where it stopped.")
        return 130
    except Exception as error:
        if args.debug or os.getenv("PAPERS_DEBUG"):
            traceback.print_exc()
        _err(f"error: {_one_line(error)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
