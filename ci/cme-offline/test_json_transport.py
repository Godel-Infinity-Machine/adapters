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
            self.assertNotIn("temperature", body)
            self.assertEqual(body["reasoning_effort"], "high")
            self.assertEqual(body["thinking"]["type"], "enabled")
            self.assertTrue(body["tools"])
            self.assertEqual(body["messages"][0]["content"], bridge.SYSTEM_PROMPT)
            self.assertEqual(sum(m["role"] == "user" for m in body["messages"]), 1)
            i = len(requests)
            self.assertLess(i, bridge.LIMIT)
            prior = [m for m in body["messages"] if m["role"] == "assistant"]
            self.assertEqual(
                [m["reasoning_content"] for m in prior],
                [f"sentinel_hidden_{n}" for n in range(i)],
            )
            self.assertFalse(
                any(
                    "reasoning_content" in m
                    for m in body["messages"]
                    if m["role"] != "assistant"
                )
            )
            if i and case == "cap":
                self.assertIn(
                    f"{bridge.LIMIT - i} model turns left",
                    body["messages"][-1]["content"],
                )
                if i >= 4:
                    self.assertIn("best answer", body["messages"][-1]["content"])
            requests.append(body)
            finish = "stop"
            msg = dict(
                role="assistant", content=None, reasoning_content=f"sentinel_hidden_{i}"
            )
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
                    usage=dict(
                        prompt_tokens=50,
                        completion_tokens=10,
                        total_tokens=60,
                        completion_tokens_details={"reasoning_tokens": 4},
                    ),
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
            for output in p.glob("*.json"):
                self.assertNotIn("sentinel_hidden", output.read_text())
                self.assertNotIn('"reasoning_content"', output.read_text())
            for i, u in enumerate(bridge.read(p / "usage.json")):
                self.assertTrue(u["thinking_nonempty"])
                self.assertEqual(u["reasoning_tokens"], 4)
                self.assertEqual(u["restored_turns"], i)
        return requests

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
