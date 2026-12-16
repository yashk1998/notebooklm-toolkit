import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notebooklm.autopipeline import (
    RunConfig,
    RunState,
    fallback_metadata,
    new_bundle_dir,
    notebook_title_for,
    run,
)

NB = "https://notebook.google.com/notebook/abc-123"


def _fake_download(cfg, state, bundle_dir):
    (bundle_dir / "video.mp4").write_bytes(b"x")
    state.video_title = "Engine of AI: LLMs Demystified"
    return bundle_dir / "video.mp4"


class ConfigTests(unittest.TestCase):
    def test_rejects_unknown_format_and_empty_url_mode(self):
        with self.assertRaises(ValueError):
            RunConfig(topic="x", video_format="Vertical").validate()
        with self.assertRaises(ValueError):
            RunConfig(topic="x", source_mode="urls").validate()
        with self.assertRaises(ValueError):
            RunConfig(topic="   ").validate()

    def test_bundle_dir_never_reuses_an_existing_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = RunConfig(topic="How LLM evals work", output_dir=tmp)
            first = new_bundle_dir(cfg)
            first.mkdir(parents=True)
            self.assertNotEqual(first, new_bundle_dir(cfg))

    def test_notebook_title_is_collapsed_and_capped(self):
        self.assertEqual(notebook_title_for("  How   LLM\nevals work "), "How LLM evals work")
        self.assertEqual(len(notebook_title_for("x" * 300)), 100)


class FallbackMetadataTests(unittest.TestCase):
    def test_uses_video_title_and_discloses_ai_generation(self):
        meta = fallback_metadata("How LLM evals work", "Engine of AI: LLMs Demystified", "Key claims...")
        self.assertEqual(meta["title"], "Engine of AI: LLMs Demystified")
        self.assertIn("Key claims", meta["description"])
        self.assertIn("AI-generated", meta["description"])
        self.assertLessEqual(len(meta["description"]), 5000)
        self.assertIn("llm", meta["tags"])
        self.assertNotIn("how", meta["tags"])

    def test_falls_back_to_topic_without_video_title(self):
        self.assertEqual(fallback_metadata("Topic here", None, "")["title"], "Topic here")


class RunTests(unittest.TestCase):
    def _run(self, cfg, bundle_dir, metadata):
        with patch("notebooklm.autopipeline.preflight"), \
             patch("notebooklm.autopipeline._notebook_steps") as steps, \
             patch("notebooklm.generation.wait_for_video_overview", return_value=True) as wait, \
             patch("notebooklm.autopipeline._download_video", side_effect=_fake_download) as download, \
             patch("notebooklm.metadata.generate_youtube_metadata", return_value=metadata), \
             patch("notebooklm.youtube.upload_video", return_value="VID123") as upload:
            state = run(cfg, bundle_dir)
        return state, steps, wait, download, upload

    def test_resume_skips_completed_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "b"
            cfg = RunConfig(topic="How LLM evals work")
            RunState(
                config={}, completed=["create", "sources", "trigger", "wait"], notebook_url=NB,
                notebook_title="How LLM evals work",
            ).save(bundle)
            state, steps, wait, download, upload = self._run(cfg, bundle, {"_raw": "material"})
            steps.assert_not_called()
            wait.assert_not_called()
            download.assert_called_once()
            upload.assert_called_once()
            self.assertEqual(state.video_id, "VID123")
            self.assertEqual(RunState.load(bundle).completed[-1], "cleanup")

    def test_gemini_failure_still_produces_uploadable_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "b"
            RunState(config={}, completed=["create", "sources", "trigger", "wait"], notebook_url=NB).save(bundle)
            self._run(RunConfig(topic="How LLM evals work"), bundle, {"_raw": "material"})
            self.assertEqual((bundle / "title.txt").read_text().strip(), "Engine of AI: LLMs Demystified")

    def test_skip_upload_never_calls_youtube(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "b"
            RunState(config={}, completed=["create", "sources", "trigger", "wait"], notebook_url=NB).save(bundle)
            cfg = RunConfig(topic="t", upload=False)
            _, _, _, _, upload = self._run(cfg, bundle, {"title": "T", "description": "D", "tags": []})
            upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
