"""Offline tests for Qwen-Agent stopping, repeated requests and explicit smoke review."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from run import check_smoke
from trace_audit import diagnostics


class TurnTests(unittest.TestCase):
    def test_tool_runs(self):
        a = dict(params={"code": "print(1)"}, output="1")
        b = dict(params='{"code": "print(1)"}', output="2")
        c = dict(params={"code": "print(2)"}, output="1")
        self.assertEqual(
            diagnostics([a, a, a, b, c]),
            dict(same_args_run=4, same_args_and_output_run=3, distinct_tool_inputs=2),
        )
        self.assertEqual(diagnostics([])["same_args_run"], 0)
        self.assertEqual(diagnostics([a, c, a, c])["same_args_run"], 1)

    def test_smoke(self):
        clean = dict(
            natural_stops={"harbor": 5, "original": 5},
            truncated_trials=[],
            invalid_submissions=[],
            cap_hits=[],
            repeated_calls=[],
        )
        check_smoke(clean, False)
        for name in (
            "truncated_trials",
            "invalid_submissions",
            "cap_hits",
            "repeated_calls",
        ):
            flagged = dict(clean, **{name: ["synthetic"]})
            with self.assertRaises(ValueError):
                check_smoke(flagged, False)
            check_smoke(flagged, True)
        with self.assertRaises(ValueError):
            check_smoke(dict(clean, natural_stops={"original": 0, "harbor": 5}), True)

    def test_cap_and_natural_stops(self):
        for side in ("harbor", "original"):
            for stop in (2, bridge.LIMIT, None):
                calls = []

                def server(req):
                    body = json.loads(req.content)
                    calls.append(body)
                    self.assertEqual(
                        body["tools"][0]["function"]["name"], "code_interpreter"
                    )
                    messages = body["messages"]
                    self.assertEqual([m["role"] for m in messages].count("user"), 1)
                    tools = [m for m in messages if m["role"] == "tool"]
                    self.assertEqual(len(tools), len(calls) - 1)
                    for i, tool in enumerate(tools):
                        self.assertEqual(tool["tool_call_id"], f"id-{i + 1}")
                        self.assertIn("same output", tool["content"])
                    done = len(calls) == stop
                    delta = {"role": "assistant"}
                    if done:
                        delta["content"] = "finished"
                    else:
                        delta["tool_calls"] = [
                            dict(
                                index=0,
                                id=f"id-{len(calls)}",
                                type="function",
                                function=dict(
                                    name="code_interpreter",
                                    arguments=json.dumps({"code": "print(0)"}),
                                ),
                            )
                        ]
                    base = dict(
                        id="offline",
                        model=bridge.MODEL,
                        created=1,
                        object="chat.completion.chunk",
                    )
                    chunks = [
                        dict(
                            base,
                            choices=[dict(index=0, delta=delta, finish_reason=None)],
                        ),
                        dict(
                            base,
                            choices=[
                                dict(
                                    index=0,
                                    delta={},
                                    finish_reason="stop" if done else "tool_calls",
                                )
                            ],
                        ),
                        dict(
                            base,
                            choices=[],
                            usage=dict(
                                prompt_tokens=10, completion_tokens=1, total_tokens=11
                            ),
                        ),
                    ]
                    return bridge.httpx.Response(
                        200,
                        headers={"content-type": "text/event-stream"},
                        text="".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
                        + "data: [DONE]\n\n",
                    )

                def execute(cmd):
                    if cmd == bridge.READ_COMMAND:
                        return base64.b64encode(b"[1e-1,-0.2,-0.3]").decode()
                    return "same output"

                cfg = dict(
                    stage="mock",
                    model=bridge.MODEL,
                    q="q126",
                    side=side,
                    url=bridge.URL,
                )
                with (
                    self.subTest(side=side, stop=stop),
                    tempfile.TemporaryDirectory() as tmp,
                    patch.object(bridge, "fixture", server),
                ):
                    receipt = bridge.infer(cfg, execute, Path(tmp))
                    self.assertEqual(len(calls), stop or bridge.LIMIT)
                    self.assertEqual(receipt["turn_limit"], stop is None)
                    self.assertEqual(receipt["reached_cap"], stop != 2)
                    self.assertEqual(receipt["natural_stop"], stop is not None)
                    self.assertEqual(
                        receipt["same_args_run"], bridge.LIMIT if not stop else stop - 1
                    )
                    self.assertEqual(receipt["answer"], [0.1, -0.2, -0.3])
                    self.assertTrue(all(not u["final_only"] for u in receipt["usage"]))


if __name__ == "__main__":
    unittest.main()
