import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from notebooklm.papers import approval, feed, state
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

        self.flag_rejected = False  # YouTube refuses the synthetic-media flag on the status update

        def schedule(vid, at, on_flag_rejected=None):
            self.log.append(("schedule_publish", (vid, at), {}))
            if "schedule_publish" in self.fail:
                raise self.fail["schedule_publish"]
            if self.flag_rejected and on_flag_rejected is not None:
                on_flag_rejected()
            return self.schedule_result

        self.promote_fail_at = 0  # index of the first copy that fails when "promote" is in self.fail

        def promote(slug, names, on_copied=None):
            self.log.append(("promote", (slug, list(names)), {}))
            urls = {}
            for index, n in enumerate(names):
                if "promote" in self.fail and index >= self.promote_fail_at:
                    raise self.fail["promote"]
                urls[n] = f"https://pub.example/podcast/episodes/{slug}/{n}"
                if on_copied is not None:
                    on_copied(n, urls[n])
            return urls

        self.link_hours = []
        patches = [
            mock.patch.object(state, "PAPERS_DIR", Path(tmp.name)),
            mock.patch.object(approval.storage, "promote", promote),
            mock.patch.object(approval.storage, "staging_link", self._staging_link),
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

    def _staging_link(self, blob, hours=96):
        self.link_hours.append(hours)
        return f"https://stage.example/{blob}?sig=abc"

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


class UniqueCodeTests(ApprovalBase):
    def test_avoids_existing_codes_case_insensitively(self):
        codes = iter(["abc234", "ABC234", "XYZ789"])
        with mock.patch.object(approval, "new_code", side_effect=lambda: next(codes).upper()):
            self.assertEqual(approval.new_unique_code(["ABC234", None]), "XYZ789")

    def test_default_checks_every_saved_episode(self):
        self.save(slug="2026-12-18-a", approval_code="AAAAAA")
        self.save(slug="2026-12-18-b", approval_code="BBBBBB", status="skipped")
        codes = iter(["AAAAAA", "BBBBBB", "CCCCCC"])
        with mock.patch.object(approval, "new_code", side_effect=lambda: next(codes)):
            self.assertEqual(approval.new_unique_code(), "CCCCCC")

    def test_code_shared_by_two_episodes_is_refused_for_approve_and_skip(self):
        self.save(slug="2026-12-18-a")
        self.save(slug="2026-12-22-b")
        for out in (approval.approve(CODE, None, BEFORE), approval.skip(CODE)):
            self.assertTrue(out.startswith(approval.REFUSED), out)
            self.assertIn("more than one episode", out)
        self.assertEqual(self.log, [])
        self.assertEqual({e.status for e in state.all_episodes()}, {"staged"})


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

    def test_audio_link_uses_the_longest_lifetime(self):
        approval.request_text(make_ep())
        self.assertEqual(self.link_hours, [approval.storage.MAX_SAS_HOURS])
        self.assertEqual(approval.storage.MAX_SAS_HOURS, 167)
        text = approval.request_text(make_ep())
        self.assertIn("167 hours", text)
        self.assertNotIn("4 days", text)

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


class PartDoneRequestTests(ApprovalBase):
    def test_request_after_a_part_done_approve_does_not_say_nothing_is_published(self):
        self.save(completed=[approval.MARK_PROMOTING, approval.MARK_PROMOTED],
                  public_blobs={"audio.mp3": "https://pub.example/a"})
        text = approval.request_text(load_episode("2026-12-22-some-paper"))
        self.assertNotIn("Nothing is published", text)
        self.assertIn("only part done", text)
        self.assertIn("audio.mp3 is already in the public podcast container", text)
        self.assertIn(f"approve {CODE} again to finish", text)

    def test_clean_request_still_says_nothing_is_published(self):
        self.save()
        self.assertIn("Nothing is published", approval.request_text(load_episode("2026-12-22-some-paper")))

    def test_clean_request_warns_about_the_draft_audio_only_as_the_draft_has_no_video(self):
        self.save()
        text = approval.request_text(load_episode("2026-12-22-some-paper"))
        self.assertIn("the draft's audio player stays broken until then", text)
        self.assertNotIn("the draft's video", text)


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

    def test_take_is_measured_in_utf8_bytes(self):
        self.save()
        take = "\u201cWorth it\u201d\u2014really. " * 210  # under 5,000 chars, over 5,000 bytes with the base
        self.assertLess(len(take + "\n\n" + BASE_DESC), 5000)
        out = approval.approve(CODE, take, BEFORE)
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertIn("bytes", out)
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
        self.assertIn("feed item goes live at the slot through the 10:05 publish run", out)
        self.assertIn("next 07:30 daily run if the Mac was asleep", out)

    def test_late_approval_publishes_now(self):
        self.save()
        out = approval.approve(CODE, None, AFTER)
        at = self.call("schedule_publish")[0][0][1]
        self.assertLessEqual(at, AFTER)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertIn("now", out.lower())
        self.assertIn("feed item goes live on the next publish run", out)
        self.assertIn("07:30 daily run", out)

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

    def test_late_approval_is_in_the_next_feed(self):
        self.save(mp3_bytes=1234, duration_s=600.0)
        approval.approve(CODE, None, AFTER)
        xml = feed.build_feed([load_episode("2026-12-22-some-paper")], AFTER)
        guids = [g.text for g in ET.fromstring(xml).iter("guid")]
        self.assertEqual(guids, ["2026-12-22-some-paper"])

    def test_approval_before_the_slot_is_not_in_the_feed_until_the_slot(self):
        self.save()
        approval.approve(CODE, None, BEFORE)
        ep = load_episode("2026-12-22-some-paper")
        self.assertEqual(list(ET.fromstring(feed.build_feed([ep], BEFORE)).iter("guid")), [])
        self.assertEqual([g.text for g in ET.fromstring(feed.build_feed([ep], AFTER)).iter("guid")], [ep.slug])

    def test_short_take_is_not_mistaken_for_the_existing_description(self):
        self.save()
        approval.approve(CODE, "How", BEFORE)  # the description itself starts with "How"
        self.assertEqual(self.desc, "How\n\n" + BASE_DESC)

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

    def test_ghost_failure_does_not_block_the_approval(self):
        self.ghost.error = GhostError("down")
        self.save()
        out = approval.approve(CODE, "Worth a read.", BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertIn("Not written to Ghost", out)
        self.assertIn("GhostError: down", out)
        self.assertIn("paste it into the draft yourself", out)
        self.assertTrue(out.rstrip().endswith("Worth a read."), out)
        self.assertEqual(self.desc.count("Worth a read."), 1)

    def test_failure_after_a_side_effect_names_what_is_done_and_how_to_finish(self):
        self.fail["schedule_publish"] = RuntimeError("quota exceeded\nmore detail")
        self.save()
        with self.assertRaises(approval.ApprovalIncomplete) as caught:
            approval.approve(CODE, "t", BEFORE)
        msg = str(caught.exception)
        self.assertEqual(len(msg.splitlines()), 1, msg)  # the CLI shows one line
        self.assertIn("RuntimeError: quota exceeded", msg)
        self.assertIn("already in the public podcast container", msg)
        self.assertIn("may already be scheduled or public", msg)
        self.assertIn(f"send approve {CODE} again to finish", msg)

    def test_resume_failing_in_validation_still_says_what_is_done(self):
        self.fail["schedule_publish"] = RuntimeError("quota")
        self.save()
        with self.assertRaises(approval.ApprovalIncomplete):
            approval.approve(CODE, "t", BEFORE)
        del self.fail["schedule_publish"]
        for failing in ("get_description", "ghost_client"):
            with self.subTest(failing=failing):
                if failing == "get_description":
                    patch = mock.patch.object(approval.yt, "get_description",
                                              side_effect=RuntimeError("YouTube down"))
                else:
                    patch = mock.patch.object(approval, "_ghost_client",
                                              side_effect=RuntimeError("GHOST_URL is not set"))
                with patch, self.assertRaises(approval.ApprovalIncomplete) as caught:
                    approval.approve(CODE, "t", BEFORE)
                msg = str(caught.exception)
                self.assertIn("already in the public podcast container", msg)
                self.assertIn(f"send approve {CODE} again to finish", msg)

    def test_clean_episode_failing_in_validation_raises_the_plain_error(self):
        self.save()
        with mock.patch.object(approval.yt, "get_description", side_effect=RuntimeError("YouTube down")):
            with self.assertRaises(RuntimeError) as caught:
                approval.approve(CODE, "t", BEFORE)
        self.assertNotIsInstance(caught.exception, approval.ApprovalIncomplete)

    def test_failure_with_nothing_public_says_so(self):
        self.fail["promote"] = approval.storage.NothingPromoted("staged file not found")
        self.save()
        with self.assertRaises(approval.ApprovalIncomplete) as caught:
            approval.approve(CODE, None, BEFORE)
        msg = str(caught.exception)
        self.assertIn("Nothing was made public", msg)
        self.assertIn(f"approve {CODE}", msg)

    def test_resume_with_a_different_take_leaves_exactly_the_new_one(self):
        self.fail["schedule_publish"] = RuntimeError("quota")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "Take A.", BEFORE)
        self.assertEqual(self.desc, "Take A.\n\n" + BASE_DESC)
        self.assertEqual(load_episode("2026-12-22-some-paper").take, "Take A.")  # saved once it was applied
        del self.fail["schedule_publish"]
        approval.approve(CODE, "Take B.", BEFORE)
        self.assertEqual(self.desc, "Take B.\n\n" + BASE_DESC)
        self.assertNotIn("Take A.", self.desc)
        self.assertEqual(self.ghost.calls[-1][3], "Take B.")
        self.assertEqual(load_episode("2026-12-22-some-paper").take, "Take B.")

    def test_take_already_at_the_top_after_a_crash_is_not_prepended_again(self):
        # A crash after update_description but before the save left the take in YouTube
        # while ep.take stayed unset.
        self.desc = "Take A.\n\n" + BASE_DESC
        self.save()
        out = approval.approve(CODE, "Take A.", BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(self.desc, "Take A.\n\n" + BASE_DESC)
        self.assertEqual(self.call("update_description"), [])
        self.assertEqual(load_episode("2026-12-22-some-paper").take, "Take A.")

    def test_take_matching_only_the_start_of_the_first_paragraph_is_still_prepended(self):
        self.desc = "Take A. and more of the summary.\n\n" + BASE_DESC
        self.save()
        approval.approve(CODE, "Take A.", BEFORE)
        self.assertTrue(self.desc.startswith("Take A.\n\nTake A. and more"), self.desc)

    def test_take_is_not_saved_when_the_description_update_fails(self):
        self.fail["update_description"] = RuntimeError("quota")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "Take A.", BEFORE)
        self.assertIsNone(load_episode("2026-12-22-some-paper").take)
        self.assertEqual(self.desc, BASE_DESC)

    def test_progress_markers_are_recorded_per_step(self):
        self.save()
        approval.approve(CODE, "t", BEFORE)
        self.assertEqual(load_episode("2026-12-22-some-paper").completed,
                         [approval.MARK_PROMOTING, approval.MARK_PROMOTED, approval.MARK_DESCRIPTION,
                          approval.MARK_SCHEDULING, approval.MARK_SCHEDULED, approval.MARK_PLAYLIST])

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

    def test_skip_after_a_part_done_approve_is_refused(self):
        cases = {
            "schedule_publish": "already in the public podcast container",
            "ensure_playlist": "already scheduled or public",
            "set_playlist_privacy": "already scheduled or public",
        }
        for failing, needle in cases.items():
            with self.subTest(failing=failing):
                self.fail = {failing: RuntimeError("boom")}
                self.save()
                with self.assertRaises(RuntimeError):
                    approval.approve(CODE, "t", BEFORE)
                self.log.clear()
                out = approval.skip(CODE)
                self.assertTrue(out.startswith(approval.REFUSED), out)
                self.assertIn(needle, out)
                self.assertIn(f"approve {CODE}", out)
                self.assertNotIn("Nothing was published", out)
                self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")
                self.assertEqual(self.log, [])

    def test_skip_after_a_ghost_failure_is_refused_because_the_approval_finished(self):
        self.ghost.error = GhostError("down")
        self.save()
        approval.approve(CODE, "t", BEFORE)  # Ghost failing does not stop the approval
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")
        self.assertIn("already approved/skipped", approval.skip(CODE))

    def test_skip_is_still_allowed_when_approve_failed_before_anything_public(self):
        self.fail["promote"] = approval.storage.NothingPromoted("staged file not found")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "t", BEFORE)
        self.assertNotIn(approval.MARK_PROMOTING, load_episode("2026-12-22-some-paper").completed)
        out = approval.skip(CODE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "skipped")

    def test_a_later_nothing_promoted_keeps_an_earlier_runs_promote_intent(self):
        # Run 1: the copy may have started (unknown state). Run 2 fails before copying
        # (say, az login expired): it proves only that run 2 touched nothing.
        self.fail["promote"] = RuntimeError("killed during the copy wait")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, None, BEFORE)
        self.fail["promote"] = approval.storage.NothingPromoted("az login expired")
        with self.assertRaises(approval.ApprovalIncomplete) as caught:
            approval.approve(CODE, None, BEFORE)
        self.assertIn(approval.MARK_PROMOTING, load_episode("2026-12-22-some-paper").completed)
        self.assertNotIn("Nothing was made public", str(caught.exception))
        self.assertIn("may already be public", str(caught.exception))
        out = approval.skip(CODE)
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")

    def test_skip_is_refused_when_the_first_copy_failed_in_an_unknown_state(self):
        self.fail["promote"] = RuntimeError("connection reset during copy")
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "t", BEFORE)
        out = approval.skip(CODE)
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertIn("may already be public", out)

    def test_skip_after_approve_refused(self):
        self.save()
        approval.approve(CODE, None, BEFORE)
        out = approval.skip(CODE)
        self.assertIn("already approved/skipped", out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "approved")


if __name__ == "__main__":
    unittest.main()


class PartialPromoteTests(ApprovalBase):
    """A promote that fails part way must leave a record of what is already public."""

    def test_second_copy_failing_records_the_first_and_skip_refuses_naming_it(self):
        self.fail["promote"] = RuntimeError("copy 2 failed")
        self.promote_fail_at = 1
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "t", BEFORE)
        ep = load_episode("2026-12-22-some-paper")
        self.assertEqual(ep.status, "staged")
        self.assertEqual(list(ep.public_blobs), ["audio.mp3"])
        self.assertIn(approval.MARK_PROMOTING, ep.completed)
        self.assertNotIn(approval.MARK_PROMOTED, ep.completed)
        out = approval.skip(CODE)
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertIn("audio.mp3", out)
        self.assertIn("public podcast container", out)
        self.assertIn(f"approve {CODE}", out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")

    def test_rerun_after_a_partial_promote_finishes_it(self):
        self.fail["promote"] = RuntimeError("copy 2 failed")
        self.promote_fail_at = 1
        self.save()
        with self.assertRaises(RuntimeError):
            approval.approve(CODE, "t", BEFORE)
        del self.fail["promote"]
        out = approval.approve(CODE, "t", BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        ep = load_episode("2026-12-22-some-paper")
        self.assertEqual(len(ep.public_blobs), 4)
        self.assertEqual(ep.status, "approved")

    def test_promote_intent_alone_blocks_skip(self):
        # A crash inside the first copy: nothing recorded yet, but a file may be public.
        self.save(completed=[approval.MARK_PROMOTING])
        out = approval.skip(CODE)
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertIn("may already be public", out)
        self.assertEqual(load_episode("2026-12-22-some-paper").status, "staged")

    def test_schedule_intent_alone_blocks_skip(self):
        # A crash right after schedule_publish returned, before its marker was saved.
        self.save(completed=[approval.MARK_PROMOTING, approval.MARK_PROMOTED, approval.MARK_SCHEDULING],
                  public_blobs={"audio.mp3": "https://pub.example/a"})
        out = approval.skip(CODE)
        self.assertTrue(out.startswith(approval.REFUSED), out)
        self.assertIn("may already be scheduled or public", out)

    def test_intent_is_saved_before_schedule_publish_runs(self):
        seen = []
        original = approval.yt.schedule_publish

        def spy(vid, at, **kw):
            seen.append(list(load_episode("2026-12-22-some-paper").completed))
            return original(vid, at, **kw)

        self.save()
        with mock.patch.object(approval.yt, "schedule_publish", spy):
            approval.approve(CODE, None, BEFORE)
        self.assertIn(approval.MARK_SCHEDULING, seen[0])
        self.assertNotIn(approval.MARK_SCHEDULED, seen[0])


class SyntheticFlagTests(ApprovalBase):
    def test_request_names_a_flag_youtube_refused_at_upload(self):
        self.save(failures={"synthetic_flag": 1})
        text = approval.request_text(load_episode("2026-12-22-some-paper"))
        self.assertIn("Altered or synthetic content", text)
        self.assertIn("https://studio.youtube.com/video/vid1/edit", text)

    def test_clean_request_has_no_flag_note(self):
        self.save()
        self.assertNotIn("synthetic content", approval.request_text(load_episode("2026-12-22-some-paper")))

    def test_flag_refused_while_scheduling_is_recorded_and_in_the_confirmation(self):
        self.flag_rejected = True
        self.save()
        out = approval.approve(CODE, None, BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)
        self.assertEqual(load_episode("2026-12-22-some-paper").failures.get("synthetic_flag"), 1)
        self.assertIn("Altered or synthetic content", out)
        self.assertIn("https://studio.youtube.com/video/vid1/edit", out)

    def test_confirmation_has_no_flag_note_when_youtube_kept_it(self):
        self.save()
        self.assertNotIn("synthetic content", approval.approve(CODE, None, BEFORE))


class RestageTests(ApprovalBase):
    SLUG = "2026-12-22-some-paper"

    def test_restage_a_skipped_episode_with_a_fresh_code(self):
        self.save(status="skipped", completed=["request", f"reminder:{SLOT.isoformat()}"])
        with mock.patch.object(approval, "new_code", return_value="NEW234"):
            ep = approval.restage(self.SLUG, BEFORE)
        self.assertIsInstance(ep, EpisodeState)
        saved = load_episode(self.SLUG)
        self.assertEqual((saved.status, saved.approval_code), ("staged", "NEW234"))
        self.assertEqual(saved.slot_iso, SLOT.isoformat())  # future slot kept
        self.assertNotIn(f"reminder:{SLOT.isoformat()}", saved.completed)  # reminded again
        self.assertEqual(self.log, [])  # nothing external is touched

    def test_restage_keeps_a_passed_slot_so_the_episode_is_late(self):
        self.save(status="skipped")
        ep = approval.restage(self.SLUG, AFTER)
        self.assertEqual(ep.slot_iso, SLOT.isoformat())
        self.assertLessEqual(datetime.fromisoformat(ep.slot_iso), AFTER)

    def test_the_old_code_stays_spent_and_the_new_one_approves(self):
        self.save(status="skipped")
        with mock.patch.object(approval, "new_code", side_effect=["NEW234"]):
            approval.restage(self.SLUG, BEFORE)
        self.assertTrue(approval.approve(CODE, None, BEFORE).startswith(approval.REFUSED))
        out = approval.approve("NEW234", None, BEFORE)
        self.assertFalse(out.startswith(approval.REFUSED), out)

    def test_refused_unless_skipped(self):
        for status in ("planned", "staged", "approved", "published", "failed"):
            with self.subTest(status=status):
                self.save(status=status)
                out = approval.restage(self.SLUG, BEFORE)
                self.assertTrue(out.startswith(approval.REFUSED), out)
                self.assertIn(status, out)
                self.assertEqual(load_episode(self.SLUG).status, status)

    def test_refused_with_an_approve_marker_or_public_files(self):
        for kw in ({"completed": [approval.MARK_PROMOTING]},
                   {"public_blobs": {"audio.mp3": "https://pub.example/a"}}):
            with self.subTest(kw=kw):
                self.save(status="skipped", **kw)
                out = approval.restage(self.SLUG, BEFORE)
                self.assertTrue(out.startswith(approval.REFUSED), out)
                self.assertEqual(load_episode(self.SLUG).status, "skipped")

    def test_refused_for_a_bad_or_unknown_slug(self):
        for slug in ("../x", "2026-12-22-nope"):
            with self.subTest(slug=slug):
                self.assertTrue(approval.restage(slug, BEFORE).startswith(approval.REFUSED))


class ApprovedAtTests(ApprovalBase):
    def test_approve_records_when_it_was_approved(self):
        self.save()
        approval.approve(CODE, None, AFTER)
        self.assertEqual(load_episode("2026-12-22-some-paper").approved_at, AFTER.isoformat())

    def test_old_state_files_without_approved_at_still_load(self):
        self.save()
        path = state.PAPERS_DIR / "episodes" / "2026-12-22-some-paper.json"
        data = json.loads(path.read_text())
        data.pop("approved_at", None)
        path.write_text(json.dumps(data))
        self.assertIsNone(load_episode("2026-12-22-some-paper").approved_at)
