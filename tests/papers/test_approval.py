import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from notebooklm.papers import approval, state
from notebooklm.papers.ghost import GhostError
from notebooklm.papers.state import EpisodeState, load_episode, save_episode

IST = timezone(timedelta(hours=5, minutes=30))
SLOT = datetime(2026, 12, 22, 10, 0, tzinfo=IST)
BEFORE = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
AFTER = datetime(2026, 12, 22, 11, 30, tzinfo=IST)
CODE = "K7M2QX"
BASE_DESC = "How the paper works.\n\nAI-generated with NotebookLM.\nPaper selected from DAIR.AI's AI Papers of the Week"


def make_ep(slug="2026-12-22-some-paper", **kw):
    data = dict(
        slug=slug, week_id="2026-W51", paper_title="Some Paper", paper_url="https://arxiv.org/abs/2601.00001",
        slot_iso=SLOT.isoformat(), status="staged", video_id="vid1", ghost_post_id="post1",
        ghost_updated_at="2026-12-21T05:00:00.000Z", approval_code=CODE, mp3_bytes=1234, duration_s=600.0,
        why_picked="A fresh take on tool use that builders can apply today.",
        staged_blobs={n: f"{slug}/{n}" for n in
                      ("audio.mp3", "episode-art.jpg", "infographic.png", "blog-header.jpg")},
    )
    data.update(kw)
    return EpisodeState(**data)


class FakeGhost:
    def __init__(self, result=True, error=None):
        self.result, self.error, self.calls = result, error, []

    def fill_take_if_unchanged(self, post_id, stored_updated_at, take):
        self.calls.append(("fill", post_id, stored_updated_at, take))
        if self.error:
            raise self.error
        return self.result


class ApprovalBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = []
        self.desc = BASE_DESC
        self.schedule_result = True
        self.ghost = FakeGhost()
        self.fail = {}

        def step(name, ret=None):
            def fn(*a, **k):
                self.log.append((name, a, k))
                if name in self.fail:
                    raise self.fail[name]
                return ret(*a, **k) if callable(ret) else ret
            return fn

        def update_desc(vid, text):
            self.log.append(("update_description", (vid, text), {}))
            if "update_description" in self.fail:
                raise self.fail["update_description"]
            self.desc = text

        def schedule(vid, at):
            self.log.append(("schedule_publish", (vid, at), {}))
            if "schedule_publish" in self.fail:
                raise self.fail["schedule_publish"]
            return self.schedule_result

        def promote(slug, names):
            self.log.append(("promote", (slug, list(names)), {}))
            if "promote" in self.fail:
                raise self.fail["promote"]
            return {n: f"https://pub.example/podcast/episodes/{slug}/{n}" for n in names}

        patches = [
            mock.patch.object(state, "PAPERS_DIR", Path(tmp.name)),
            mock.patch.object(approval.storage, "promote", promote),
            mock.patch.object(approval.storage, "staging_link",
                              lambda blob, hours=96: f"https://stage.example/{blob}?sig=abc"),
            mock.patch.object(approval.yt, "get_description", step("get_description", lambda v: self.desc)),
            mock.patch.object(approval.yt, "update_description", update_desc),
            mock.patch.object(approval.yt, "schedule_publish", schedule),
            mock.patch.object(approval.yt, "ensure_playlist", step("ensure_playlist", "PL1")),
            mock.patch.object(approval.yt, "set_playlist_privacy", step("set_playlist_privacy")),
            mock.patch.object(approval, "_ghost_client", lambda: self.ghost),
            mock.patch.dict("os.environ", {"GHOST_URL": "https://blog.example.com/"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def names(self):
        return [n for n, _, _ in self.log]

    def call(self, name):
        return [(a, k) for n, a, k in self.log if n == name]

    def save(self, **kw):
        ep = make_ep(**kw)
        save_episode(ep)
        return ep


class CodeTests(unittest.TestCase):
    def test_new_code_shape(self):
        seen = set()
        for _ in range(500):
            c = approval.new_code()
            self.assertEqual(len(c), 6)
            self.assertFalse(set(c) & set("0O1Il"), c)
            self.assertTrue(c.isalnum() and c == c.upper())
            seen.add(c)
        self.assertGreater(len(seen), 490)

    def test_new_code_uses_secrets(self):
        with mock.patch.object(approval.secrets, "choice", side_effect=lambda a: a[0]) as m:
            self.assertEqual(approval.new_code(), "AAAAAA")
        self.assertEqual(m.call_count, 6)


class RequestTextTests(ApprovalBase):
    def test_lists_everything_yash_needs(self):
        text = approval.request_text(make_ep())
        for needle in (
            "Some Paper", "https://arxiv.org/abs/2601.00001",
            "A fresh take on tool use that builders can apply today.",
            "https://www.youtube.com/watch?v=vid1",
            "https://stage.example/2026-12-22-some-paper/audio.mp3?sig=abc",
            "https://blog.example.com/ghost/#/editor/post/post1",
            "Tue 22 Dec 2026, 10:00 IST", CODE,
            "approve K7M2QX", "approve K7M2QX: your take", "skip K7M2QX",
        ):
            self.assertIn(needle, text)
        self.assertRegex(text.lower(), r"publish the blog only after (you )?approv")

    def test_requires_a_code(self):
        with self.assertRaises(ValueError):
            approval.request_text(make_ep(approval_code=None))

    def test_slot_in_ist_from_any_offset(self):
        ep = make_ep(slot_iso=SLOT.astimezone(timezone.utc).isoformat())
        self.assertIn("Tue 22 Dec 2026, 10:00 IST", approval.request_text(ep))

    def test_missing_optional_fields_do_not_crash(self):
        text = approval.request_text(make_ep(why_picked=None, ghost_post_id=None))
        self.assertIn("Some Paper", text)

    def test_never_changes_state_or_publishes(self):
        self.save()
        approval.request_text(load_episode("2026-12-22-some-paper"))
        self.assertEqual(self.names(), [])
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")


class RefusalTests(ApprovalBase):
    def assertRefused(self, out, needle):
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertIn(needle, out)
        self.assertEqual(self.log, [])
        self.assertEqual(self.ghost.calls, [])

    def test_wrong_code(self):
        self.save()
        self.assertRefused(approval.approve("ZZZZZZ", "take", BEFORE), "No staged episode with that code")
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")

    def test_blank_code_never_matches_an_episode_without_a_code(self):
        self.save(approval_code=None)
        for bad in ("", "   ", None):
            self.assertRefused(approval.approve(bad, None, BEFORE), "No staged episode with that code")

    def test_no_episodes_at_all(self):
        self.assertRefused(approval.approve(CODE, None, BEFORE), "No staged episode with that code")

    def test_case_and_whitespace_tolerant(self):
        self.save()
        out = approval.approve("  k7m 2qx\n", None, BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")

    def test_second_approve_is_refused_and_does_nothing(self):
        self.save()
        approval.approve(CODE, "my take", BEFORE)
        self.log.clear()
        self.ghost.calls.clear()
        out = approval.approve(CODE, "another take", BEFORE)
        self.assertRefused(out, "already approved/skipped")

    def test_not_staged_episode_is_refused(self):
        self.save(status="planned")
        self.assertRefused(approval.approve(CODE, None, BEFORE), "not staged")

    def test_picks_the_right_episode_among_several(self):
        self.save(slug="2026-12-18-other", approval_code="AAAAAA", video_id="other")
        self.save()
        approval.approve(CODE, None, BEFORE)
        self.assertEqual(load_episode("2026-12-18-other").status, "staged")
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertEqual(self.call("schedule_publish")[0][0][0], "vid1")

    def test_missing_audio_size_or_duration(self):
        for kw in ({"mp3_bytes": None}, {"duration_s": None}, {"mp3_bytes": 0}):
            with self.subTest(kw=kw):
                self.save(**kw)
                self.assertRefused(approval.approve(CODE, None, BEFORE), "mp3_bytes")

    def test_missing_video(self):
        self.save(video_id=None)
        self.assertRefused(approval.approve(CODE, None, BEFORE), "video")

    def test_missing_required_staged_file(self):
        for name in ("audio.mp3", "episode-art.jpg"):
            with self.subTest(name=name):
                blobs = make_ep().staged_blobs
                del blobs[name]
                self.save(staged_blobs=blobs)
                self.assertRefused(approval.approve(CODE, None, BEFORE), name)

    def test_bad_slot(self):
        self.save(slot_iso="2026-12-22T10:00:00")
        self.assertRefused(approval.approve(CODE, None, BEFORE), "slot")

    def test_take_too_long_for_youtube_description(self):
        self.save()
        out = approval.approve(CODE, "x" * 5000, BEFORE)
        self.assertTrue(out.startswith(approval.REFUSED))
        self.assertIn("too long", out)
        self.assertEqual(self.names(), ["get_description"])  # read only
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")

    def test_naive_now_rejected(self):
        self.save()
        with self.assertRaises(ValueError):
            approval.approve(CODE, None, datetime(2026, 12, 21, 9, 0))
        self.assertEqual(self.log, [])


class ApproveTests(ApprovalBase):
    def test_happy_path_order_and_state(self):
        self.save()
        out = approval.approve(CODE, "Worth a read.", BEFORE)
        order = [n for n in self.names() if n != "get_description"]
        self.assertEqual(order, ["promote", "update_description", "schedule_publish",
                                 "ensure_playlist", "set_playlist_privacy"])
        self.assertEqual(self.ghost.calls[0], ("fill", "post1", "2026-12-21T05:00:00.000Z", "Worth a read."))
        ep = load_episode("2026-12-22-some-paper")
        self.assertEqual(ep.status, "approved")
        self.assertEqual(ep.take, "Worth a read.")
        self.assertEqual(sorted(ep.public_blobs),
                         ["audio.mp3", "blog-header.jpg", "episode-art.jpg", "infographic.png"])
        self.assertEqual(self.call("promote")[0][0][0], "2026-12-22-some-paper")
        self.assertEqual(sorted(self.call("promote")[0][0][1]),
                         ["audio.mp3", "blog-header.jpg", "episode-art.jpg", "infographic.png"])
        self.assertIn("Some Paper", out)
        self.assertIn("Tue 22 Dec 2026, 10:00 IST", out)
        self.assertEqual(self.call("set_playlist_privacy")[0][0], ("PL1", "public"))

    def test_only_existing_files_are_promoted(self):
        blobs = make_ep().staged_blobs
        del blobs["infographic.png"]
        del blobs["blog-header.jpg"]
        self.save(staged_blobs=blobs)
        approval.approve(CODE, None, BEFORE)
        self.assertEqual(sorted(self.call("promote")[0][0][1]), ["audio.mp3", "episode-art.jpg"])

    def test_take_is_prepended_to_youtube_description(self):
        self.save()
        approval.approve(CODE, "Worth a read.", BEFORE)
        self.assertEqual(self.desc, "Worth a read.\n\n" + BASE_DESC)
        self.assertTrue(self.desc.endswith("AI Papers of the Week"))

    def test_angle_brackets_removed_for_youtube_only(self):
        self.save()
        approval.approve(CODE, "a <b>bold</b> claim", BEFORE)
        self.assertNotIn("<", self.desc)
        self.assertNotIn(">", self.desc)
        self.assertEqual(self.ghost.calls[0][3], "a <b>bold</b> claim")

    def test_future_slot_is_scheduled_at_the_slot(self):
        self.save()
        out = approval.approve(CODE, None, BEFORE)
        at = self.call("schedule_publish")[0][0][1]
        self.assertEqual(at, SLOT)
        self.assertIsNotNone(at.tzinfo)
        self.assertIn("scheduled", out.lower())

    def test_late_approval_publishes_now(self):
        self.save()
        out = approval.approve(CODE, None, AFTER)
        at = self.call("schedule_publish")[0][0][1]
        self.assertLessEqual(at, AFTER)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertIn("now", out.lower())
        self.assertIn("publish-due", out)

    def test_no_take_leaves_description_and_ghost_alone(self):
        self.save()
        out = approval.approve(CODE, None, BEFORE)
        self.assertNotIn("update_description", self.names())
        self.assertEqual(self.ghost.calls, [])
        self.assertIn("schedule_publish", self.names())
        self.assertIn("placeholder", out.lower())
        self.assertEqual(load_episode("2026-12-22-some-paper").take, None)

    def test_blank_take_counts_as_no_take(self):
        self.save()
        approval.approve(CODE, "   \n ", BEFORE)
        self.assertEqual(self.ghost.calls, [])
        self.assertNotIn("update_description", self.names())

    def test_ghost_edited_returns_take_to_paste_and_sends_nothing_else(self):
        self.ghost.result = False
        self.save()
        out = approval.approve(CODE, "My own words here.", BEFORE)
        self.assertIn("My own words here.", out)
        self.assertIn("paste", out.lower())
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertEqual(len(self.ghost.calls), 1)  # only the guarded fill; it sent no write

    def test_ghost_filled_does_not_ask_to_paste(self):
        self.save()
        out = approval.approve(CODE, "My own words here.", BEFORE)
        self.assertNotIn("paste", out.lower())

    def test_no_ghost_draft_asks_to_paste_take(self):
        self.save(ghost_post_id=None)
        out = approval.approve(CODE, "My own words here.", BEFORE)
        self.assertIn("My own words here.", out)
        self.assertEqual(self.ghost.calls, [])

    def test_youtube_refusing_publish_at_tells_yash_to_press_publish(self):
        self.schedule_result = False
        self.save()
        out = approval.approve(CODE, None, BEFORE)
        self.assertIn("Studio", out)
        self.assertIn("Publish", out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")

    def test_confirmation_says_blog_stays_draft(self):
        self.save()
        out = approval.approve(CODE, None, BEFORE)
        self.assertIn("draft", out.lower())

    def test_feed_is_left_to_publish_due(self):
        self.assertFalse(hasattr(approval, "feed"))  # approval never imports or writes the feed


class PartialFailureTests(ApprovalBase):
    def test_promote_failure_leaves_everything_untouched(self):
        self.fail["promote"] = RuntimeError("copy failed")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "t", BEFORE)
        self.assertEqual(self.names(), ["get_description", "promote"])
        ep = load_episode("2026-12-22-some-paper")
        self.assertEqual((ep.status, ep.public_blobs), ("staged", {}))
        del self.fail["promote"]
        self.log.clear()
        out = approval.approve(CODE, "t", BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED))
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")

    def test_youtube_failure_saves_public_blobs_and_rerun_resumes(self):
        self.fail["schedule_publish"] = RuntimeError("quota")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "Worth a read.", BEFORE)
        ep = load_episode("2026-12-22-some-paper")
        self.assertEqual(ep.status, "staged")
        self.assertEqual(len(ep.public_blobs), 4)
        self.assertEqual(self.ghost.calls, [])
        del self.fail["schedule_publish"]
        self.log.clear()
        out = approval.approve(CODE, "Worth a read.", BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(self.call("promote"), [])  # already public, not copied again
        self.assertEqual(self.desc.count("Worth a read."), 1)  # not prepended twice
        self.assertEqual(len(self.ghost.calls), 1)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")

    def test_ghost_failure_keeps_code_usable(self):
        self.ghost.error = GhostError("down")
        self.save()
        with self.assertRaises(GhostError):
            approval.approve(CODE, "Worth a read.", BEFORE)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")
        self.ghost.error = None
        out = approval.approve(CODE, "Worth a read.", BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertEqual(self.desc.count("Worth a read."), 1)

    def test_rerun_without_take_reuses_the_saved_take(self):
        self.fail["ensure_playlist"] = RuntimeError("boom")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "Worth a read.", BEFORE)
        del self.fail["ensure_playlist"]
        approval.approve(CODE, None, BEFORE)
        self.assertEqual(self.ghost.calls[-1][3], "Worth a read.")

    def test_ghost_is_the_last_step_so_earlier_failures_never_reach_it(self):
        self.fail["set_playlist_privacy"] = RuntimeError("boom")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "t", BEFORE)
        self.assertEqual(self.ghost.calls, [])

    def test_missing_ghost_credentials_refuse_before_any_side_effect(self):
        self.save()
        with mock.patch.object(approval, "_ghost_client", side_effect=RuntimeError("GHOST_URL is not set")):
            with self.assertRaises(RuntimeError):
                approval.approve(CODE, "t", BEFORE)
        self.assertEqual([n for n in self.names() if n != "get_description"], [])
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")


class SkipTests(ApprovalBase):
    def test_skip_marks_skipped_and_calls_nothing(self):
        self.save()
        out = approval.skip(CODE)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "skipped")
        self.assertEqual(self.log, [])
        self.assertEqual(self.ghost.calls, [])
        self.assertIn("Some Paper", out)
        self.assertFalse(out.startswith(approval.REFUSED))

    def test_skip_is_case_insensitive(self):
        self.save()
        approval.skip(" k7m2qx ")
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "skipped")

    def test_wrong_code(self):
        self.save()
        out = approval.skip("ZZZZZZ")
        self.assertTrue(out.startswith(approval.REFUSED))
        self.assertIn("No staged episode with that code", out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")

    def test_second_skip_refused(self):
        self.save()
        approval.skip(CODE)
        out = approval.skip(CODE)
        self.assertIn("already approved/skipped", out)

    def test_approve_after_skip_refused(self):
        self.save()
        approval.skip(CODE)
        out = approval.approve(CODE, "t", BEFORE)
        self.assertIn("already approved/skipped", out)
        self.assertEqual(self.log, [])

    def test_skip_after_approve_refused(self):
        self.save()
        approval.approve(CODE, None, BEFORE)
        out = approval.skip(CODE)
        self.assertIn("already approved/skipped", out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")


if __name__ == "__main__":
    unittest.main()
