import unittest

from notebooklm.gemini import generate_with_fallback


class _Err(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"{code} {msg}")
        self.code = code


class _Models:
    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls = []

    def generate_content(self, model, contents, config=None):
        self.calls.append(model)
        result = self.outcomes[model].pop(0) if isinstance(self.outcomes[model], list) else self.outcomes[model]
        if isinstance(result, Exception):
            raise result
        return result


class _Client:
    def __init__(self, outcomes):
        self.models = _Models(outcomes)


class GeminiFallbackTests(unittest.TestCase):
    def test_skips_overloaded_and_exhausted_models(self):
        client = _Client({"a": _Err(503, "UNAVAILABLE"), "b": _Err(429, "RESOURCE_EXHAUSTED"), "c": "ok"})
        response, used = generate_with_fallback(client, "hi", models=["a", "b", "c"], rounds=1)
        self.assertEqual((response, used), ("ok", "c"))

    def test_retries_chain_after_pause(self):
        client = _Client({"a": [_Err(503), "ok"]})
        response, used = generate_with_fallback(client, "hi", models=["a"], rounds=2, wait_seconds=0)
        self.assertEqual((response, used), ("ok", "a"))
        self.assertEqual(client.models.calls, ["a", "a"])

    def test_non_retryable_error_raises_immediately(self):
        client = _Client({"a": _Err(400, "INVALID_ARGUMENT"), "b": "ok"})
        with self.assertRaises(_Err):
            generate_with_fallback(client, "hi", models=["a", "b"], rounds=1)
        self.assertEqual(client.models.calls, ["a"])

    def test_raises_when_every_model_fails(self):
        client = _Client({"a": _Err(503)})
        with self.assertRaises(RuntimeError):
            generate_with_fallback(client, "hi", models=["a"], rounds=2, wait_seconds=0)


if __name__ == "__main__":
    unittest.main()
