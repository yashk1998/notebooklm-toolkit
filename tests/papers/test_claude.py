import json
import os
import unittest
from unittest import mock

import anthropic
import httpx2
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


def _sse(events):
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
    ).encode()


def _stream_events(blocks, stop_reason, container_id=None):
    """Canned SSE events: blocks is a list of ("thinking"|"text", text)."""
    message = {
        "id": "msg_1", "type": "message", "role": "assistant",
        "model": "claude-opus-5-5", "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    if container_id:
        message["container"] = {
            "id": container_id, "expires_at": "2030-01-01T00:00:00Z",
        }
    events = [{"type": "message_start", "message": message}]
    for i, (kind, text) in enumerate(blocks):
        if kind == "text":
            start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": text}
        else:
            start = {"type": "thinking", "thinking": "", "signature": ""}
            delta = {"type": "thinking_delta", "thinking": text}
        events.append({"type": "content_block_start", "index": i, "content_block": start})
        if text:
            events.append({"type": "content_block_delta", "index": i, "delta": delta})
        events.append({"type": "content_block_stop", "index": i})
    events.append({
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": {"output_tokens": 5},
    })
    events.append({"type": "message_stop"})
    return events


class StructuredTests(unittest.TestCase):
    """structured() driven through the real SDK stream accumulator."""

    def _call(self, blocks, stop_reason="end_turn", **kwargs):
        sent = {}

        def handler(request):
            sent["body"] = json.loads(request.content)
            sent["headers"] = request.headers
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse(_stream_events(blocks, stop_reason)),
            )

        client = anthropic.Anthropic(
            api_key="sk-test",
            default_headers={"anthropic-workspace-id": "wrkspc_test"},
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        with mock.patch.object(claude, "make_client", return_value=client):
            result = claude.structured(Answer, "sys", "usr", **kwargs)
        return result, sent

    def test_returns_validated_model_with_expected_request(self):
        result, sent = self._call([("thinking", ""), ("text", '{"ok": true}')])
        self.assertEqual(result, Answer(ok=True))
        body = sent["body"]
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["system"], "sys")
        self.assertEqual(body["messages"], [{"role": "user", "content": "usr"}])
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(body["output_config"]["effort"], "high")
        fmt = body["output_config"]["format"]
        self.assertEqual(fmt["type"], "json_schema")
        self.assertEqual(fmt["schema"]["required"], ["ok"])
        self.assertNotIn("thinking", body)
        self.assertNotIn("tools", body)
        self.assertEqual(sent["headers"]["anthropic-beta"], "server-side-fallback-2026-07-01")
        self.assertEqual(sent["headers"]["anthropic-workspace-id"], "wrkspc_test")

    def test_passes_tools_and_effort_through(self):
        tools = [{"type": "web_search_20250305", "name": "web_search"}]
        _, sent = self._call(
            [("text", '{"ok": true}')], tools=tools, effort="medium"
        )
        self.assertEqual(sent["body"]["tools"], tools)
        self.assertEqual(sent["body"]["output_config"]["effort"], "medium")

    def test_uses_final_text_block_when_earlier_blocks_are_prose(self):
        result, _ = self._call(
            [("text", "Searching the web first."), ("text", '{"ok": false}')]
        )
        self.assertEqual(result, Answer(ok=False))

    def test_refusal_with_empty_text_raises_runtime_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._call([("text", "")], stop_reason="refusal")
        self.assertIn("refus", str(ctx.exception).lower())

    def test_refusal_with_prose_text_raises_runtime_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._call([("text", "I can't help with that.")], stop_reason="refusal")
        self.assertIn("refus", str(ctx.exception).lower())

    def test_truncated_json_raises_runtime_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._call([("text", '{"ok": tr')], stop_reason="max_tokens")
        self.assertIn("truncated", str(ctx.exception))

    def test_invalid_json_raises_runtime_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._call([("text", "not json")])
        self.assertIn("invalid structured output", str(ctx.exception))

    def test_no_text_block_raises_runtime_error(self):
        with self.assertRaises(RuntimeError):
            self._call([("thinking", "")])


class PauseTurnTests(unittest.TestCase):
    """structured() resumes server-tool turns that stop with pause_turn."""

    TOOLS = [{"type": "web_search_20260318", "name": "web_search"}]

    def _run(self, responses):
        """responses: list of (blocks, stop_reason, container_id) served in order."""
        sent = []

        def handler(request):
            sent.append(json.loads(request.content))
            blocks, stop_reason, container_id = responses[len(sent) - 1]
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse(_stream_events(blocks, stop_reason, container_id)),
            )

        client = anthropic.Anthropic(
            api_key="sk-test",
            default_headers={"anthropic-workspace-id": "wrkspc_test"},
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        with mock.patch.object(claude, "make_client", return_value=client):
            try:
                result = claude.structured(Answer, "sys", "usr", tools=self.TOOLS)
            except RuntimeError as exc:
                return exc, sent
        return result, sent

    def test_resumes_paused_turns_and_carries_container(self):
        result, sent = self._run([
            ([("text", "Searching.")], "pause_turn", "cont_1"),
            ([("text", "Still searching.")], "pause_turn", None),
            ([("text", '{"ok": true}')], "end_turn", None),
        ])
        self.assertEqual(result, Answer(ok=True))
        self.assertEqual(len(sent), 3)
        self.assertNotIn("container", sent[0])
        # Resumes keep the container even when a later response omits it.
        self.assertEqual(sent[1]["container"], "cont_1")
        self.assertEqual(sent[2]["container"], "cont_1")
        # Every paused response is appended unchanged; no "Continue" user turn.
        roles = [m["role"] for m in sent[2]["messages"]]
        self.assertEqual(roles, ["user", "assistant", "assistant"])
        self.assertEqual(sent[1]["messages"][0], {"role": "user", "content": "usr"})
        first = sent[1]["messages"][1]["content"]
        self.assertEqual(first[0]["text"], "Searching.")
        self.assertEqual(sent[2]["messages"][2]["content"][0]["text"], "Still searching.")
        self.assertEqual(sent[2]["tools"], self.TOOLS)

    def test_resume_is_capped(self):
        paused = ([("text", "Searching.")], "pause_turn", None)
        result, sent = self._run([paused] * 10)
        self.assertIsInstance(result, RuntimeError)
        self.assertIn("pause_turn", str(result))
        self.assertEqual(len(sent), 1 + claude.MAX_PAUSE_CONTINUATIONS)


if __name__ == "__main__":
    unittest.main()
