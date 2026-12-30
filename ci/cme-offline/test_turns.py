"""Offline tests for Qwen-Agent stopping, repeated requests and explicit smoke review."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from run import check_smoke, trial
from trace_audit import diagnostics, cycle_period


class TurnTests(unittest.TestCase):
    def test_tool_runs(self):
        a = dict(params={"code": "print(1)"}, output="1")
        b = dict(params='{"code": "print(1)"}', output="2")
        c = dict(params={"code": "print(2)"}, output="1")
        self.assertEqual(
            diagnostics([a, a, a, b, c]),
            dict(
                same_args_run=4,
                same_args_and_output_run=3,
                distinct_tool_inputs=2,
                cycle_period=1,
            ),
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
            suspected_cycles=[],
        )
        check_smoke(clean, False)
        for flag in (True, False):
            with self.assertRaises(ValueError):
                check_smoke(dict(clean, suspected_cycles=["synthetic"]), flag)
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

    def test_feedback_mismatch(self):
        req = dict(
            role="assistant",
            tool_calls=[dict(id="a", function=dict(name="code_interpreter"))],
        )
        reply = dict(role="tool", tool_call_id="a", content="ok")
        tools = [dict(output="ok")]
        self.assertTrue(bridge.feedback_matches([req, reply], tools))
        for bad in (
            [],
            [req],
            [req, dict(reply, content="")],
            [req, dict(reply, tool_call_id="b")],
        ):
            self.assertFalse(bridge.feedback_matches(bad, tools))

        # Keep the actual agent and mock stream. Inject a transport fault on
        # the client side before a second request can be sent.
        def execute(cmd):
            return "" if cmd == bridge.READ_COMMAND else "CMECOUNT 2"

        cfg = dict(
            stage="mock",
            probe=True,
            model=bridge.MODEL,
            q="q126",
            side="original",
            url=bridge.URL,
        )
        normalize = bridge.normalized

        def drop(messages):
            return [m for m in normalize(messages) if m["role"] != "tool"]

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(bridge, "normalized", drop),
        ):
            path = Path(tmp)
            with self.assertRaises(bridge.PilotPaused):
                bridge.infer(cfg, execute, path)
            self.assertEqual(
                bridge.read(path / "pause.json")["reason"], "feedback_mismatch"
            )
            self.assertEqual(len(bridge.read(path / "usage.json")), 1)

    def test_empty_stop_never_reissues(self):
        for side in ("original", "harbor"):
            for end, expected in [
                ("stop", "empty_stop"),
                ("length", "empty_stream"),
                ("tool_calls", "empty_stream"),
            ]:
                seen = []

                def server(req):
                    body = json.loads(req.content)
                    seen.append(body)
                    self.assertEqual(
                        [
                            m["content"]
                            for m in body["messages"]
                            if m["role"] == "system"
                        ],
                        [bridge.SYSTEM_PROMPT],
                    )
                    self.assertEqual(len(seen), 1)
                    base = dict(
                        id="offline",
                        model=bridge.MODEL,
                        created=1,
                        object="chat.completion.chunk",
                    )
                    chunks = [
                        dict(
                            base,
                            choices=[
                                dict(
                                    index=0,
                                    delta=dict(role="assistant", content=""),
                                    finish_reason=None,
                                )
                            ],
                        ),
                        dict(
                            base, choices=[dict(index=0, delta={}, finish_reason=end)]
                        ),
                        dict(
                            base,
                            choices=[],
                            usage=dict(
                                prompt_tokens=3458,
                                completion_tokens=143,
                                total_tokens=3601,
                            ),
                        ),
                    ]
                    return bridge.httpx.Response(
                        200,
                        headers={"content-type": "text/event-stream"},
                        text="".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
                        + "data: [DONE]\n\n",
                    )

                def execute(cmd):
                    self.assertEqual(cmd, bridge.READ_COMMAND)
                    return base64.b64encode(b"[1,2,3]").decode()

                with (
                    tempfile.TemporaryDirectory() as tmp,
                    patch.object(bridge, "fixture", server),
                ):
                    p = Path(tmp)
                    cfg = dict(
                        stage="mock",
                        q="q126",
                        side=side,
                        url=bridge.URL,
                        model=bridge.MODEL,
                    )
                    with self.assertRaises(bridge.PilotPaused):
                        bridge.infer(cfg, execute, p)
                    self.assertEqual(bridge.read(p / "pause.json")["reason"], expected)
                    self.assertEqual(len(seen), 1)
                    self.assertFalse((p / "answer.json").exists())
                    self.assertEqual((p / "partial.bin").read_bytes(), b"[1,2,3]")
                    usage = bridge.read(p / "usage.json")
                    self.assertEqual(len(usage), 1)
                    self.assertEqual(usage[0]["visible_chars"], 0)
                    self.assertEqual(usage[0]["output_tokens"], 143)
                    self.assertEqual(usage[0]["finish"], end)

    def test_group_whole_turns(self):
        a = dict(params={"code": "x"}, output="1")
        b = dict(params='{"code":"y"}', output="1")
        self.assertEqual(cycle_period([a, b] * 3), 2)
        self.assertEqual(cycle_period([a, b, b] * 3), 3)
        self.assertEqual(cycle_period([a, b, a, b]), 0)
        self.assertEqual(cycle_period([dict(a, request_no=1)] * 4), 0)
        self.assertEqual(
            cycle_period([dict(t, request_no=r) for r in range(1, 4) for t in [a, b]]),
            1,
        )
        self.assertEqual(cycle_period([dict(a, request_no=r) for r in (1, 3, 4)]), 0)
        self.assertEqual(cycle_period([dict(a, file_sha=i) for i in "123"]), 0)

    def test_mock_docker_fixture(self):
        def execute(cmd):
            return "" if cmd == bridge.READ_COMMAND else "CMECOUNT 2"

        for side in ("original", "harbor"):
            cfg = dict(
                stage="mock",
                fixture="repeat",
                model=bridge.MODEL,
                q="q126",
                side=side,
                url=bridge.URL,
            )
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(bridge.PilotPaused):
                    bridge.infer(cfg, execute, Path(tmp))
                self.assertEqual(len(bridge.read(Path(tmp) / "usage.json")), 3)

    def test_cycle_or_progress(self):
        # Fragment the tool arguments across streamed deltas. Token counts are
        # identical in every fixture, even as code, state and outputs vary.
        for side in ("original", "harbor"):
            for pattern, cause, period in (
                ("AAA", "unchanged", 1),
                ("ABABAB", "unchanged", 2),
                ("ABCABCABC", "unchanged", 3),
                ("AAAA", "new output", 0),
                ("AAAA", "file evolving", 0),
                ("ABCD", "unchanged", 0),
                ("AABBAA", "unchanged", 0),
            ):
                seen = []
                executed = []

                def execute(cmd):
                    if cmd == bridge.READ_COMMAND:
                        value = len(executed) if cause == "file evolving" else 1
                        return base64.b64encode(
                            json.dumps([value, -2, -3]).encode()
                        ).decode()
                    code = json.loads(base64.b64decode(cmd[-1]))["code"]
                    self.assertEqual(code, f'print("{pattern[len(executed)]}")')
                    executed.append(code)
                    return str(len(executed)) if cause == "new output" else "constant"

                def server(req):
                    body = json.loads(req.content)
                    n = len(seen)
                    seen.append(body)
                    msgs = body["messages"]
                    tools = [m for m in msgs if m["role"] == "tool"]
                    self.assertEqual(len(tools), n)
                    self.assertEqual([m["role"] for m in msgs].count("user"), 1)
                    self.assertIn("tools", body)
                    if n:
                        self.assertEqual(tools[-1]["tool_call_id"], f"id{n - 1}")
                        self.assertEqual(
                            tools[-1]["content"],
                            str(n) if cause == "new output" else "constant",
                        )

                    def event(delta, finish=None):
                        return dict(
                            id="evt",
                            model=bridge.MODEL,
                            created=1,
                            object="chat.completion.chunk",
                            choices=[dict(index=0, delta=delta, finish_reason=finish)],
                        )

                    if n < len(pattern):
                        code = json.dumps({"code": f'print("{pattern[n]}")'})
                        chunks = [
                            event(
                                dict(
                                    role="assistant",
                                    tool_calls=[
                                        dict(
                                            index=0,
                                            id=f"id{n}",
                                            type="function",
                                            function=dict(
                                                name="code_interpreter",
                                                arguments=code[:5],
                                            ),
                                        )
                                    ],
                                )
                            ),
                            event(
                                dict(
                                    tool_calls=[
                                        dict(index=0, function=dict(arguments=code[5:]))
                                    ]
                                )
                            ),
                            event({}, "tool_calls"),
                        ]
                    else:
                        chunks = [
                            event(dict(role="assistant", content="done")),
                            event({}, "stop"),
                        ]
                    chunks.append(
                        dict(
                            id="evt",
                            model=bridge.MODEL,
                            created=1,
                            object="chat.completion.chunk",
                            choices=[],
                            usage=dict(
                                prompt_tokens=42, completion_tokens=10, total_tokens=52
                            ),
                        )
                    )
                    return bridge.httpx.Response(
                        200,
                        headers={"content-type": "text/event-stream"},
                        text="".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
                        + "data: [DONE]\n\n",
                    )

                with (
                    self.subTest(side=side, pattern=pattern, cause=cause),
                    tempfile.TemporaryDirectory() as tmp,
                    patch.object(bridge, "fixture", server),
                ):
                    path = Path(tmp)
                    cfg = dict(
                        stage="mock",
                        probe=True,
                        side=side,
                        q="q126",
                        url=bridge.URL,
                        model=bridge.MODEL,
                    )
                    if period:
                        with self.assertRaises(bridge.PilotPaused):
                            bridge.infer(cfg, execute, path)
                        marker = bridge.read(path / "pause.json")
                        self.assertEqual(marker["cycle_period"], period)
                        self.assertEqual(marker["request_count"], len(pattern))
                        self.assertTrue((path / "partial.bin").exists())
                        self.assertFalse((path / "answer.json").exists())
                        self.assertFalse((path / "row.json").exists())
                        with self.assertRaises(bridge.PilotPaused):
                            trial(cfg, path)
                    else:
                        receipt = bridge.infer(cfg, execute, path)
                        self.assertTrue(receipt["natural_stop"])
                        self.assertEqual(receipt["cycle_period"], 0)
                        self.assertFalse((path / "pause.json").exists())
                    self.assertEqual(len(executed), len(pattern))
                    self.assertEqual(len(seen), len(pattern) + int(not period))
                    self.assertEqual(len(bridge.read(path / "usage.json")), len(seen))
                    self.assertEqual(
                        len(bridge.read(path / "trace.json")["tool_trace"]),
                        len(pattern),
                    )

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
                    self.assertEqual(receipt["cycle_period"], 0 if stop == 2 else 1)
                    self.assertEqual(receipt["reached_cap"], stop != 2)
                    self.assertEqual(receipt["natural_stop"], stop is not None)
                    self.assertEqual(
                        receipt["same_args_run"], bridge.LIMIT if not stop else stop - 1
                    )
                    self.assertEqual(receipt["answer"], [0.1, -0.2, -0.3])
                    self.assertTrue(all(not u["final_only"] for u in receipt["usage"]))


if __name__ == "__main__":
    unittest.main()
