"""Tests for provider edge cases. No HTTP or code execution."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import bridge
from data import read
from wording import VARIANT
import paper_transport as p


def choice(content, finish="stop", native=False):
    return SimpleNamespace(
        finish_reason=finish,
        message=SimpleNamespace(
            content=content,
            tool_calls=["x"] if native else None,
            function_call=None,
            role="assistant",
            refusal=None,
        ),
    )


class QwenTests(TestCase):
    def test_valid(self):
        for s in (
            "Done.",
            '<tool_call>{"name":"code_interpreter","arguments":{"code":"a=1"}}</tool_call>',
        ):
            self.assertEqual(p.decode(choice(s)), (s, None))

    def test_invalid(self):
        for msg, reason in [
            (choice("", "length"), "output_limit"),
            (choice("<tool_call>partial", "length"), "output_limit"),
            (choice(""), "empty_stop"),
            (choice("text", native=True), "unexpected_native_tools"),
            (choice("<think>private</think>"), "inline_thinking"),
            (choice("<tool_call>"), "broken_tool_markup"),
            (choice("<tool_call>{}</tool_call>"), "invalid_tool"),
            (
                choice('<tool_call>{"name":"code_interpreter"}</tool_call>'),
                "invalid_arguments",
            ),
        ]:
            self.assertEqual(p.decode(msg), (None, reason))

    def test_refuse_unapproved_endpoint(self):
        cfg = dict(
            stage="qwen-diagnostic",
            q="q037",
            side="original",
            url="https://invalid.example",
            model=p.RECENT,
            wording=VARIANT,
        )
        with self.assertRaises(ValueError):
            p.run(cfg, None, Path("unreachable"))

    def test_no_live_default(self):
        cfg = dict(
            stage="qwen-diagnostic",
            q="q037",
            side="original",
            model=p.RECENT,
            url=p.TARGETS[p.RECENT],
            wording=VARIANT,
            repeat=1,
        )
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ValueError):
            bridge.infer(cfg, None, Path(td))

    def test_failure_never_becomes_submission(self):
        if bridge.LIMIT != 20:
            self.skipTest("Qwen profile fixed to 20 calls")
        for finish, visible, reason in [
            ("length", "<tool_call>", "output_limit"),
            ("stop", "", "empty_stop"),
            ("stop", "<tool_call>", "broken_tool_markup"),
        ]:
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)

                def serve(req):
                    msg = dict(
                        role="assistant",
                        content=visible,
                        reasoning_content="private-marker",
                    )
                    return bridge.httpx.Response(
                        200,
                        json=dict(
                            id="fixture",
                            model=p.RECENT,
                            created=1,
                            object="chat.completion",
                            choices=[dict(index=0, message=msg, finish_reason=finish)],
                        ),
                    )

                cfg = dict(
                    stage="mock",
                    q="q037",
                    side="original",
                    url=p.TARGETS[p.RECENT],
                    model=p.RECENT,
                    wording=VARIANT,
                )
                with self.assertRaises(bridge.PilotPaused):
                    p.run(
                        cfg,
                        lambda cmd: self.fail("No tool may execute"),
                        d,
                        fixture=serve,
                    )
                self.assertEqual(read(d / "pause.json")["reason"], reason)
                self.assertEqual(len(read(d / "usage.json")), 1)
                self.assertFalse((d / "answer.json").exists())
                self.assertNotIn("private-marker", json.dumps(read(d / "usage.json")))

    def test_catalog_no_silent_substitution(self):
        from pair_ci import preflight

        with patch.object(
            bridge.httpx.Client,
            "get",
            return_value=SimpleNamespace(
                status_code=200, json=lambda: {"data": [{"id": "some-other-model"}]}
            ),
        ):
            with self.assertRaises(ValueError):
                preflight("fixture")
