import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from notebooklm.papers import state
from notebooklm.papers.state import (
    BrowserBusy,
    BrowserLock,
    EpisodeState,
    WeekState,
    all_episodes,
    covered_titles,
    load_episode,
    load_week,
    save_episode,
    save_week,
)

REPO = Path(__file__).resolve().parents[2]


def make_episode(slug="2026-12-22-some-paper", status="planned", title="Some Paper", **kw):
    return EpisodeState(
        slug=slug,
        week_id="2026-W51",
        paper_title=title,
        paper_url="https://example.com/paper",
        slot_iso="2026-12-22T10:00:00+05:30",
        status=status,
        completed=[],
        **kw,
    )


class TempDataDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        for name, value in (("DATA_DIR", self.data_dir), ("PAPERS_DIR", self.data_dir / "papers")):
            p = mock.patch.object(state, name, value)
            p.start()
            self.addCleanup(p.stop)


class EpisodeStateTests(TempDataDirCase):
    def test_round_trip(self):
        ep = make_episode(
            status="staged",
            notebook_url="https://notebooklm.google.com/notebook/abc",
            video_id="vid1",
            blog_url="https://blog.example.com/p/some-paper/",
            staged_blobs={"mp3": "podcast-staging/x.mp3"},
            approval_code="1234",
            mp3_bytes=1000,
            duration_s=61.5,
            failures={"video": 1},
            take="My own words.",
            why_picked="Teaches tool use well.",
        )
        ep.completed.append("brief")
        save_episode(ep)
        self.assertEqual(load_episode(ep.slug), ep)
        self.assertTrue((self.data_dir / "papers" / "episodes" / f"{ep.slug}.json").exists())

    def test_defaults(self):
        ep = make_episode()
        self.assertIsNone(ep.notebook_url)
        self.assertIsNone(ep.blog_url)
        self.assertEqual(ep.staged_blobs, {})
        self.assertEqual(ep.public_blobs, {})
        self.assertEqual(ep.failures, {})
        # mutable defaults are not shared between instances
        ep.failures["x"] = 1
        self.assertEqual(make_episode().failures, {})

    def test_load_tolerates_missing_optional_and_unknown_fields(self):
        path = self.data_dir / "papers" / "episodes" / "old.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            '{"slug": "old", "week_id": "w", "paper_title": "t", "paper_url": "u",'
            ' "slot_iso": "s", "status": "planned", "completed": [], "future_field": 1}'
        )
        ep = load_episode("old")
        self.assertEqual(ep.slug, "old")
        self.assertIsNone(ep.video_id)
        self.assertEqual(ep.public_blobs, {})

    def test_atomic_write_leaves_no_partial_file_when_write_raises(self):
        ep = make_episode()
        save_episode(ep)
        path = self.data_dir / "papers" / "episodes" / f"{ep.slug}.json"
        before = path.read_text()

        changed = make_episode(status="staged")
        with mock.patch.object(state.json, "dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                save_episode(changed)

        self.assertEqual(path.read_text(), before)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), [path.name])

    def test_atomic_write_new_file_leaves_nothing_on_failure(self):
        ep = make_episode()
        with mock.patch.object(state.json, "dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                save_episode(ep)
        episodes_dir = self.data_dir / "papers" / "episodes"
        self.assertEqual(list(episodes_dir.iterdir()) if episodes_dir.exists() else [], [])


class WeekAndRegistryTests(TempDataDirCase):
    def test_week_round_trip(self):
        wk = WeekState(
            week_id="2026-W51",
            selected_slugs=["a", "b"],
            covered_titles=["T1"],
            completed=["select"],
        )
        save_week(wk)
        self.assertEqual(load_week("2026-W51"), wk)
        self.assertTrue((self.data_dir / "papers" / "weeks" / "2026-W51.json").exists())

    def test_all_episodes_empty_and_sorted(self):
        self.assertEqual(all_episodes(), [])
        save_episode(make_episode(slug="b-paper", title="B"))
        save_episode(make_episode(slug="a-paper", title="A"))
        self.assertEqual([e.slug for e in all_episodes()], ["a-paper", "b-paper"])

    def test_slugs_outside_lowercase_digits_and_hyphens_are_refused(self):
        for bad in ("../etc", "a/b", "..", "", "A-paper", "a.b", "a_b", "a b", "/abs"):
            with self.subTest(slug=bad):
                with self.assertRaises(ValueError):
                    load_episode(bad)
                with self.assertRaises(ValueError):
                    save_episode(make_episode(slug=bad))
        self.assertFalse(any(self.data_dir.rglob("*.json")))

    def test_valid_slug_is_accepted(self):
        state.validate_slug("2026-12-22-coding-agents-break-rules")

    def test_one_unreadable_episode_file_is_skipped_with_a_warning(self):
        save_episode(make_episode(slug="a-paper", title="A"))
        episodes = self.data_dir / "papers" / "episodes"
        (episodes / "b-broken.json").write_text("{not json", encoding="utf-8")
        (episodes / "c-missing-fields.json").write_text('{"slug": "c-missing-fields"}', encoding="utf-8")
        (episodes / "Bad Name.json").write_text("{}", encoding="utf-8")
        save_episode(make_episode(slug="d-paper", title="D"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            found = all_episodes()
        self.assertEqual([e.slug for e in found], ["a-paper", "d-paper"])
        for name in ("b-broken.json", "c-missing-fields.json", "Bad Name.json"):
            self.assertIn(name, err.getvalue())

    def test_covered_titles_aggregates_staged_approved_published(self):
        for slug, status, title in [
            ("p1", "planned", "Planned"),
            ("p2", "staged", "Staged"),
            ("p3", "approved", "Approved"),
            ("p4", "published", "Published"),
            ("p5", "skipped", "Skipped"),
            ("p6", "failed", "Failed"),
        ]:
            save_episode(make_episode(slug=slug, status=status, title=title))
        self.assertEqual(sorted(covered_titles()), ["Approved", "Published", "Staged"])


class BrowserLockTests(TempDataDirCase):
    def _hold_in_subprocess(self):
        code = (
            "import sys, time\n"
            "from notebooklm.papers.state import BrowserLock\n"
            "with BrowserLock(blocking=True):\n"
            "    print('locked', flush=True)\n"
            "    sys.stdin.readline()\n"
        )
        env = dict(os.environ, DATA_DIR=str(self.data_dir), PYTHONPATH=str(REPO))
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
            cwd=REPO,
        )
        self.addCleanup(proc.wait)
        self.addCleanup(lambda: proc.stdin.close())
        self.assertEqual(proc.stdout.readline().strip(), "locked")
        return proc

    def test_nonblocking_raises_busy_while_another_process_holds_it(self):
        proc = self._hold_in_subprocess()
        with self.assertRaises(BrowserBusy):
            with BrowserLock(blocking=False):
                self.fail("lock should not have been acquired")
        proc.stdin.close()
        proc.wait(timeout=10)
        # once the holder exits, the lock is free again (lock file still on disk)
        self.assertTrue((self.data_dir / "browser.lock").exists())
        with BrowserLock(blocking=False):
            pass

    def test_blocking_waits_until_released(self):
        proc = self._hold_in_subprocess()
        start = time.monotonic()
        proc.stdin.write("\n")
        proc.stdin.flush()
        with BrowserLock(blocking=True):
            waited = time.monotonic() - start
        self.assertLess(waited, 10)

    def test_released_on_exit_and_on_exception(self):
        with BrowserLock(blocking=False):
            pass
        with BrowserLock(blocking=False):
            pass
        with self.assertRaises(RuntimeError):
            with BrowserLock(blocking=False):
                raise RuntimeError("boom")
        with BrowserLock(blocking=False):
            pass

    def test_same_process_second_lock_is_busy(self):
        with BrowserLock(blocking=False):
            with self.assertRaises(BrowserBusy):
                with BrowserLock(blocking=False):
                    pass

    def test_creates_data_dir_if_missing(self):
        nested = self.data_dir / "nested"
        with mock.patch.object(state, "DATA_DIR", nested):
            with BrowserLock(blocking=False):
                self.assertTrue((nested / "browser.lock").exists())


if __name__ == "__main__":
    unittest.main()
