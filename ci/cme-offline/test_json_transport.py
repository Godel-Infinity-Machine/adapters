"""Exercise the non-streaming transport with synthetic responses, never a live client."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import bridge


class TestTransport(unittest.TestCase):
    def check_case(self, side, case):
        requests = []
        executed = []

        def serve(req):
            body = json.loads(req.content)
            self.assertIs(body["stream"], False)
            self.assertNotIn("stream_options", body)
            self.assertEqual(body["model"], bridge.MODEL)
            self.assertEqual(body["temperature"], 0)
            self.assertEqual(body["thinking"]["type"], "disabled")
            self.assertTrue(body["tools"])
            self.assertEqual(body["messages"][0]["content"], bridge.SYSTEM_PROMPT)
            self.assertEqual(sum(m["role"] == "user" for m in body["messages"]), 1)
            i = len(requests)
            self.assertLess(i, bridge.LIMIT)
            if i and case == "cap":
                self.assertIn(
                    f"{bridge.LIMIT - i} model turns left",
                    body["messages"][-1]["content"],
                )
                if i >= 4:
                    self.assertIn("best answer", body["messages"][-1]["content"])
            requests.append(body)
            finish = "stop"
            msg = dict(role="assistant", content=None)
            if case == "empty":
                self.assertEqual(i, 0)
            elif case == "normal" and i == 1:
                obs = [m for m in body["messages"] if m["role"] == "tool"]
                self.assertEqual([m["tool_call_id"] for m in obs], ["a0", "b0"])
                self.assertEqual(
                    [m["content"].split("\n\n")[0] for m in obs], ["ok1", "ok2"]
                )
                self.assertIn("answer.json is nonempty", obs[-1]["content"])
                self.assertIn(
                    f"{bridge.LIMIT - 1} model turns left", obs[-1]["content"]
                )
                msg["content"] = "complete"
            else:
                finish = "tool_calls"
                msg["content"] = "Python"
                msg["tool_calls"] = [
                    dict(
                        id=f"{name}{i}",
                        type="function",
                        function=dict(
                            name="code_interpreter",
                            arguments=json.dumps(dict(code=f"print({i},'{name}')")),
                        ),
                    )
                    for name in ("ab" if case == "normal" else "a")
                ]
            return bridge.httpx.Response(
                200,
                json=dict(
                    id="fixture",
                    model=bridge.MODEL,
                    object="chat.completion",
                    created=1,
                    choices=[dict(index=0, message=msg, finish_reason=finish)],
                    usage=dict(prompt_tokens=50, completion_tokens=10, total_tokens=60),
                ),
            )

        def execute(cmd):
            if cmd == bridge.READ_COMMAND:
                return (
                    base64.b64encode(b"[1,-0.2,3]").decode()
                    if case == "normal" and len(executed) == 2
                    else ""
                )
            executed.append(cmd)
            return f"ok{len(executed)}"

        cfg = dict(
            stage="mock",
            nonstream_fixture=True,
            probe=True,
            q="q126",
            side=side,
            url=bridge.URL,
            model=bridge.MODEL,
        )
        with (
            patch.object(bridge, "fixture", serve),
            tempfile.TemporaryDirectory() as td,
        ):
            p = Path(td)
            if case == "empty":
                with self.assertRaises(bridge.PilotPaused):
                    bridge.infer(cfg, execute, p)
                self.assertEqual(bridge.read(p / "pause.json")["reason"], "empty_stop")
                self.assertFalse((p / "answer.json").exists())
                self.assertEqual(len(requests), 1)
            else:
                row = bridge.infer(cfg, execute, p)
                self.assertTrue(
                    all(
                        i["transport"] == "json" and i["output_tokens"] == 10
                        for i in row["usage"]
                    )
                )
                self.assertEqual(row["natural_stop"], case == "normal")
                self.assertEqual(row["turn_limit"], case == "cap")
                self.assertEqual(
                    row["answer"], [1, -0.2, 3] if case == "normal" else None
                )
                self.assertEqual(len(requests), 2 if case == "normal" else bridge.LIMIT)
        return requests

    def test_nous(self):
        for case in ("stop", "empty", "repeat", "cap", "dsml", "recover", "reject"):
            with self.subTest(case=case):
                self.assertEqual(self.nous("original", case), self.nous("harbor", case))

    def nous(self, side, case):
        seen = []
        done = []

        def server(req):
            body = json.loads(req.content)
            self.assertNotIn("tools", body)
            self.assertFalse(body["stream"])
            i = len(seen)
            seen.append(body)
            msgs = body["messages"]
            self.assertIn("<tools>", msgs[0]["content"])
            if i:
                self.assertEqual(msgs[-1]["role"], "user")
                self.assertIn("<tool_response>", msgs[-1]["content"])
                self.assertIn(
                    f"{bridge.LIMIT - i} model turns left", msgs[-1]["content"]
                )
                if case == "repeat" and i == 2:
                    self.assertIn("identical", msgs[-1]["content"])
            if case in ("recover", "reject") and i == 1:
                self.assertIn("Tool request rejected", msgs[-1]["content"])
                self.assertFalse(done)
            if case == "reject" or (case == "recover" and i == 0):
                content = '<｜DSML｜ calls><｜DSML｜ invoke name="other">wrong</｜DSML｜ invoke></｜DSML｜ calls>'
            elif case == "empty":
                content = ""
            elif case == "recover" and i == 3:
                content = "finished"
            elif case in ("stop", "dsml") and i == 2:
                content = "done"
            else:
                fc = {
                    "name": "code_interpreter",
                    "arguments": {
                        "code": "print(0)" if case == "repeat" else f"print({i})"
                    },
                }
                content = (
                    "Running Python.\n<tool_call>\n" + json.dumps(fc) + "\n</tool_call>"
                )
            if case == "dsml" and i < 2:
                content = (
                    'Testing.\n<｜DSML｜ calls>\n<｜DSML｜ invoke name="code_interpreter">\n'
                    '<｜DSML｜ parameter name="code" string="true">'
                    + f"print({i})\n"
                    + "</｜DSML｜ parameter>\n"
                    "</｜DSML｜ invoke>\n</｜DSML｜ calls>"
                )
            return bridge.httpx.Response(
                200,
                json=dict(
                    id="fixture",
                    model=bridge.MODEL,
                    object="chat.completion",
                    created=1,
                    choices=[
                        dict(
                            index=0,
                            message=dict(role="assistant", content=content),
                            finish_reason="stop",
                        )
                    ],
                    usage=dict(prompt_tokens=40, completion_tokens=12, total_tokens=52),
                ),
            )

        def execute(cmd):
            if cmd == bridge.READ_COMMAND:
                return (
                    base64.b64encode(b"[1,-0.2,3]").decode()
                    if case in ("stop", "dsml", "recover") and len(done) == 2
                    else ""
                )
            done.append(cmd)
            return "repeat" if case == "repeat" else f"done{len(done)}"

        cfg = dict(
            stage="mock",
            nous_fixture=True,
            probe=True,
            q="q126",
            side=side,
            url=bridge.URL,
            model=bridge.MODEL,
        )
        with (
            patch.object(bridge, "fixture", server),
            tempfile.TemporaryDirectory() as td,
        ):
            p = Path(td)
            if case in ("empty", "repeat", "reject"):
                with self.assertRaises(bridge.PilotPaused):
                    bridge.infer(cfg, execute, p)
                self.assertEqual(
                    bridge.read(p / "pause.json")["reason"],
                    "empty_stop"
                    if case == "empty"
                    else "unsupported_tool_frame"
                    if case == "reject"
                    else "suspected_repetition",
                )
                self.assertEqual(len(seen), 1 if case == "empty" else 3)
                if case == "reject":
                    self.assertFalse(done)
            else:
                row = bridge.infer(cfg, execute, p)
                self.assertTrue(
                    all(
                        x["tool_protocol"] == "nous" and x["transport"] == "json"
                        for x in row["usage"]
                    )
                )
                self.assertEqual(
                    row["natural_stop"], case in ("stop", "dsml", "recover")
                )
                self.assertEqual(row["turn_limit"], case == "cap")
                self.assertEqual(
                    len(done),
                    2 if case in ("stop", "dsml", "recover") else bridge.LIMIT,
                )
                self.assertEqual(
                    row["answer"],
                    [1, -0.2, 3] if case in ("stop", "dsml", "recover") else None,
                )
                if case == "recover":
                    self.assertTrue(row["usage"][0]["rejected_frame"])
                    self.assertEqual(len(seen), 4)
                    self.assertEqual(len(done), 2)
                else:
                    self.assertEqual(
                        row["usage"][0]["tool_names"], ["code_interpreter"]
                    )
        return seen

    def test_dsml_rejects_other_frames(self):
        example = (
            '<｜DSML｜ calls><｜DSML｜ invoke name="code_interpreter">'
            '<｜DSML｜ parameter name="code" string="true">print(1)</｜DSML｜ parameter>'
            "</｜DSML｜ invoke></｜DSML｜ calls>"
        )
        for bad in [
            example + example,
            example[:-1],
            example.replace("code_interpreter", "other"),
            example.replace('string="true"', 'string="false"'),
            example + "tail",
        ]:
            with self.assertRaises(ValueError):
                bridge.dsml_to_nous(bad)
        self.assertEqual(bridge.dsml_to_nous("done"), ("done", None))

    def test_notebook(self):
        for mode in ("submit", "nofile", "empty", "repeat", "cap", "program"):
            histories = []
            for side in ("original", "harbor"):
                sent = []
                executed = []

                def server(req):
                    body = json.loads(req.content)
                    self.assertNotIn("tools", body)
                    self.assertFalse(body["stream"])
                    i = len(sent)
                    sent.append(body)
                    if i:
                        self.assertIn("Runner", body["messages"][-1]["content"])
                        self.assertEqual(len(body["messages"]), 2)
                        self.assertEqual(
                            body["messages"][0]["content"], bridge.PROGRAM_SYSTEM
                        )
                    content = (
                        "```python\nprint("
                        + str(0 if mode == "repeat" else i)
                        + ")\n```"
                    )
                    if mode == "empty":
                        content = ""
                    if i and mode in ("submit", "nofile"):
                        content = "DONE"
                    return bridge.httpx.Response(
                        200,
                        json=dict(
                            id="fixture",
                            model=bridge.MODEL,
                            object="chat.completion",
                            created=1,
                            choices=[
                                dict(
                                    index=0,
                                    message=dict(role="assistant", content=content),
                                    finish_reason="stop",
                                )
                            ],
                            usage=dict(
                                prompt_tokens=40, completion_tokens=12, total_tokens=52
                            ),
                        ),
                    )

                def execute(cmd):
                    if cmd == bridge.READ_COMMAND:
                        return (
                            base64.b64encode(b"[1,-0.2,3]").decode()
                            if (mode == "submit" and executed)
                            or (mode == "program" and len(executed) >= 2)
                            else ""
                        )
                    executed.append(cmd)
                    return "obs" if mode == "repeat" else str(len(executed))

                cfg = dict(
                    stage="mock",
                    q="q126",
                    side=side,
                    url=bridge.URL,
                    model=bridge.MODEL,
                )
                with tempfile.TemporaryDirectory() as td:
                    p = Path(td)
                    if mode in ("empty", "repeat"):
                        with self.assertRaises(bridge.PilotPaused):
                            bridge.notebook(cfg, execute, p, server)
                        self.assertEqual(len(sent), 1 if mode == "empty" else 3)
                    else:
                        row = bridge.notebook(cfg, execute, p, server)
                        self.assertEqual(
                            row["answer"],
                            [1, -0.2, 3] if mode in ("submit", "program") else None,
                        )
                        self.assertEqual(row["natural_stop"], mode != "cap")
                        self.assertEqual(
                            len(sent),
                            20 if mode == "cap" else 1 if mode == "submit" else 2,
                        )
                histories.append(sent)
            self.assertEqual(*histories)
        self.assertIsNone(bridge.extract_cell("no code"))
        self.assertIsNone(
            bridge.extract_cell("```python\nprint(1)\n```\n```python\nprint(2)\n```")
        )

    def test_notices(self):
        notice = bridge.tool_status(6, False, [{"output": "sample"}], "sample")
        self.assertIn("identical", notice)
        self.assertIn("best answer", notice)
        self.assertNotIn(
            "identical", bridge.tool_status(7, True, [{"output": "sample"}], "other")
        )
        self.assertNotIn(
            "best answer", bridge.tool_status(7, True, [{"output": "sample"}], "other")
        )

    def test_pair(self):
        for case in ("normal", "empty", "cap"):
            with self.subTest(case=case):
                self.assertEqual(
                    self.check_case("original", case), self.check_case("harbor", case)
                )


if __name__ == "__main__":
    unittest.main()
