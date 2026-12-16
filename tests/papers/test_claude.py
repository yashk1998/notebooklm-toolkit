import os
import unittest
from unittest import mock

from pydantic import BaseModel

from notebooklm.papers import claude


class Answer(BaseModel):
    ok: bool


def _env(**values):
    return mock.patch.dict(os.environ, values, clear=True)


class MakeClientTests(unittest.TestCase):
    def test_make_client_requires_workspace(self):
        with _env(ANTHROPIC_API_KEY="sk-test"):
            with self.assertRaises(RuntimeError) as ctx:
                claude.make_client()
        self.assertIn("ANTHROPIC_WORKSPACE_ID", str(ctx.exception))

    def test_make_client_requires_api_key(self):
        with _env(ANTHROPIC_WORKSPACE_ID="wrkspc_test"):
            with self.assertRaises(RuntimeError) as ctx:
                claude.make_client()
        self.assertIn("ANTHROPIC_API_KEY", str(ctx.exception))

    def test_make_client_sends_workspace_header(self):
        with _env(ANTHROPIC_API_KEY="sk-test", ANTHROPIC_WORKSPACE_ID="wrkspc_test"):
            client = claude.make_client()
        self.assertEqual(client.default_headers["anthropic-workspace-id"], "wrkspc_test")


class _FakeStream:
    def __init__(self, message):
        self._message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self._message


def _message(stop_reason="end_turn", parsed=None):
    block = mock.Mock(type="text", parsed_output=parsed)
    return mock.Mock(stop_reason=stop_reason, content=[mock.Mock(type="thinking"), block])


class StructuredTests(unittest.TestCase):
    def _run(self, message, **kwargs):
        client = mock.Mock()
        client.beta.messages.stream.return_value = _FakeStream(message)
        with mock.patch.object(claude, "make_client", return_value=client):
            result = claude.structured(Answer, "sys", "usr", **kwargs)
        return result, client.beta.messages.stream.call_args.kwargs

    def test_returns_parsed_model_with_expected_request(self):
        result, sent = self._run(_message(parsed=Answer(ok=True)))
        self.assertEqual(result, Answer(ok=True))
        self.assertEqual(sent["model"], "claude-opus-5-5")
        self.assertEqual(sent["system"], "sys")
        self.assertEqual(sent["messages"], [{"role": "user", "content": "usr"}])
        self.assertIs(sent["output_format"], Answer)
        self.assertEqual(sent["output_config"], {"effort": "high"})
        self.assertEqual(sent["fallbacks"], "default")
        self.assertEqual(sent["betas"], ["server-side-fallback-2026-07-01"])
        self.assertNotIn("tools", sent)
        self.assertNotIn("thinking", sent)

    def test_passes_tools_and_effort_through(self):
        tools = [{"type": "web_search_20250305", "name": "web_search"}]
        _, sent = self._run(_message(parsed=Answer(ok=True)), tools=tools, effort="medium")
        self.assertEqual(sent["tools"], tools)
        self.assertEqual(sent["output_config"], {"effort": "medium"})

    def test_refusal_after_fallbacks_raises(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run(_message(stop_reason="refusal"))
        self.assertIn("refus", str(ctx.exception).lower())

    def test_missing_parsed_output_raises(self):
        with self.assertRaises(RuntimeError):
            self._run(_message(parsed=None))


if __name__ == "__main__":
    unittest.main()
