"""Qwen-Agent's default text-tool path. Private diagnoses only, no formal batch."""

import json
import os
import time
from pathlib import Path
import re
import importlib.metadata
import bridge
from bridge import (
    PilotPaused,
    Relay,
    Assistant,
    TextChatAtOAI,
    ChatCompletionChunk,
    openai,
    httpx,
)
from data import prompt, save, require, sha, BASE, SMOKE
from trace_audit import cycle_period, diagnostics
import faults
from private_record import Recorder
from wording import VARIANT

PAPER = "qwen/qwen3-235b-a22b-thinking-2507"
RECENT = "qwen3.5-397b-a17b"
TARGETS = {
    PAPER: "https://openrouter.ai/api/v1",
    RECENT: "https://api.chatanywhere.org/v1",
}
TOKENS = 16384
DISABLED = "Only the Q12 GitHub Actions diagnostic can use a live key"


def decode(choice):
    if choice.finish_reason == "length":
        return None, "output_limit"
    if choice.finish_reason == "content_filter":
        return None, "content_filter"
    msg = choice.message
    if msg.tool_calls or msg.function_call or choice.finish_reason == "tool_calls":
        return None, "unexpected_native_tools"
    if choice.finish_reason != "stop" or msg.role != "assistant" or msg.refusal:
        return None, "unexpected_finish"
    visible = (msg.content or "").strip()
    if not visible:
        return None, "empty_stop"
    if re.search(r"</?think>", visible, flags=re.I):
        return None, "inline_thinking"
    # The default Nous parser expects tool markup in text. Reject incomplete
    # or unregistered calls before any code reaches the interpreter.
    calls = re.findall(r"<tool_call>(.*?)</tool_call>", visible, re.S)
    if visible.count("<tool_call") != len(calls) or visible.count("</tool_call") != len(
        calls
    ):
        return None, "broken_tool_markup"
    for raw in calls:
        try:
            call = json.loads(raw)
            if not isinstance(call, dict) or call.get("name") != Relay.name:
                return None, "invalid_tool"
            args = call.get("arguments")
            if (
                not isinstance(args, dict)
                or not isinstance(args.get("code"), str)
                or not args["code"].strip()
            ):
                return None, "invalid_arguments"
        except (ValueError, RecursionError):
            return None, "invalid_arguments"
    return visible, None


def run(cfg, execute, outdir, fixture=None):
    outdir = Path(outdir)
    model = cfg["model"]
    url = TARGETS[model]
    q, side = cfg["q"], cfg["side"]
    mock = fixture is not None
    require(importlib.metadata.version("qwen-agent") == "0.0.34", "Wrong Qwen-Agent")
    require(
        q in SMOKE and side in ("original", "harbor") and cfg["url"] == url,
        "Bad diagnostic",
    )
    require(cfg["stage"] == ("mock" if mock else "qwen-diagnostic"), "Wrong stage")
    require(
        bridge.LIMIT == 20 and VARIANT == cfg["wording"], "Mismatched cap or prompt"
    )
    require(not (outdir / "usage.json").exists(), "No automatic replay")
    if not mock:
        require(
            model == RECENT
            and q in ("q001", "q037")
            and cfg["repeat"] == 1
            and os.environ.get("CME_PRIVATE_PROBE") == q
            and outdir.resolve() == BASE / "private-local" / f"{q}-{side}",
            DISABLED,
        )
        from pair_ci import local_key

        key = local_key()
    else:
        key = "fixture"
    text = prompt(q, side)
    require(prompt(q, "original") == prompt(q, "harbor"), "Unequal prompts")
    recorder = None if mock else Recorder(outdir, execute)
    relay = Relay(execute if mock else recorder.run)
    relay.on_fault = lambda exc: faults.record(outdir, "tool", exc, relay.request_no)
    # No injected save reminder or synthetic final user turn.
    llm = TextChatAtOAI(
        {
            "model": model,
            "model_server": url,
            "api_key": "handled-by-transport",
            "generate_cfg": {"max_retries": 0},
        }
    )
    started = time.monotonic()
    use = []
    position = {"stage": "setup"}

    def guard(req):
        require(
            req.method == "POST" and str(req.url) == url + "/chat/completions",
            "Endpoint mismatch",
        )

    def pause(reason):
        save(
            outdir / "pause.json",
            dict(reason=reason, requests=len(use), q=q, side=side),
        )
        raise PilotPaused(reason)

    def check_previous(messages):
        if not use:
            return
        prev = use[-1]
        if recorder:
            recorder.snapshot(bridge.READ_COMMAND)
        observed = [x for x in relay.trace if x["request_no"] == prev["request_no"]]
        if len(observed) != prev["expected_tools"] or relay.failed:
            pause("tool_dispatch_mismatch")
        if observed:
            digest = sha(bridge.read_file(execute))
            for t in observed:
                t["file_sha"] = digest
            if cycle_period(relay.trace):
                pause("suspected_repetition")
            if messages is not None:
                if messages[-1].get("role") != "user":
                    pause("missing_feedback")
                content = messages[-1]["content"]
                replies = re.findall(
                    r"<tool_response>\s*(.*?)\s*</tool_response>", content, re.S
                )
                if [x.strip() for x in replies] != [
                    x["output"].strip() for x in observed
                ]:
                    pause("feedback_mismatch")
                prev["feedback_verified"] = True
        elif messages is not None:
            pause("unconsumed_stop")

    def create(**kwargs):
        position["stage"] = "history"
        msgs = kwargs["messages"]
        require(
            kwargs["model"] == model
            and not kwargs.get("tools")
            and "<tools>" in msgs[0]["content"]
            and msgs[1]["content"] == text,
            "Wrong Qwen serialization",
        )
        require(
            not any("reasoning_content" in m or "reasoning" in m for m in msgs),
            "Unexpected private field",
        )
        check_previous(msgs)
        require(
            len(use) < bridge.LIMIT and time.monotonic() - started < 850,
            "Budget reached",
        )
        relay.request_no = len(use) + 1
        event = dict(
            request_no=relay.request_no,
            input_tokens=None,
            output_tokens=None,
            request_sha=sha(json.dumps(msgs, sort_keys=True).encode()),
            finish=None,
        )
        use.append(event)
        save(outdir / "usage.json", use)
        position["stage"] = "provider"
        response = client.chat.completions.create(
            model=model, messages=msgs, stream=False, max_tokens=TOKENS
        )
        position["stage"] = "response"
        if recorder and response.choices:
            recorder.reply(event["request_no"], response.choices[0])
        require(
            len(response.choices) == 1 and response.model == model,
            "Unexpected response identity",
        )
        choice = response.choices[0]
        event["finish"] = choice.finish_reason
        event["content_length"] = len(choice.message.content or "")
        event["native_tools"] = len(choice.message.tool_calls or [])
        event["has_reasoning_field"] = any(
            bool(getattr(choice.message, f, None))
            for f in ("reasoning_content", "reasoning")
        )
        if response.usage is not None:
            event.update(
                input_tokens=response.usage.prompt_tokens,
                output_tokens=response.usage.completion_tokens,
            )
            event["reasoning_tokens"] = getattr(
                response.usage.completion_tokens_details, "reasoning_tokens", None
            )
        content, problem = decode(choice)
        if problem:
            pause(problem)
        event["expected_tools"] = content.count("<tool_call>")
        event["visible_chars"] = len(content)
        save(outdir / "usage.json", use)
        position["stage"] = "agent"
        yield ChatCompletionChunk.model_validate(
            dict(
                model=model,
                id=response.id,
                created=response.created,
                object="chat.completion.chunk",
                choices=[
                    dict(
                        index=0,
                        delta=dict(role="assistant", content=content),
                        finish_reason="stop",
                    )
                ],
            )
        )

    llm._chat_complete_create = create
    http = httpx.Client(
        transport=httpx.MockTransport(fixture) if mock else None,
        event_hooks={"request": [guard]},
        trust_env=False,
        follow_redirects=False,
        timeout=180,
    )
    client = openai.OpenAI(
        api_key=key, base_url=url, http_client=http, max_retries=0, timeout=180
    )
    try:
        agent = Assistant(llm=llm, function_list=[relay])
        last = None
        for response in agent.run([{"role": "user", "content": text}]):
            if response:
                last = response[-1]
        require(use and not relay.failed, "Incomplete run")
        check_previous(None)
        natural = bool(
            last
            and last["role"] == "assistant"
            and not last.get("function_call")
            and not use[-1]["expected_tools"]
            and last.get("content", "").strip()
        )
        capped = len(use) == bridge.LIMIT
        if not natural and not capped:
            pause("unresolved_reply")
        position["stage"] = "submission"
        answer, digest = bridge.collect_file(execute, q, outdir)
        record = dict(
            config=cfg,
            usage=use,
            elapsed_s=round(time.monotonic() - started, 3),
            prompt_sha=sha(text.encode()),
            tools=len(relay.trace),
            turn_limit=capped and not natural,
            reached_cap=capped,
            natural_stop=natural,
            answer=answer,
            submission_sha=digest,
            **diagnostics(relay.trace),
        )
        save(outdir / "answer.json", record)
        return record
    except PilotPaused:
        raise
    except Exception as exc:
        faults.record(outdir, position["stage"], exc, len(use))
        if isinstance(exc, openai.APIStatusError):
            save(outdir / "http.json", dict(status=exc.status_code))
        raise RuntimeError("Qwen diagnostic failed. Inspect fault.json.") from None
    finally:
        if recorder:
            recorder.snapshot_on_error(bridge.READ_COMMAND)
        client.close()
        save(outdir / "usage.json", use)
        events = []
        for t in relay.trace:
            errors = re.findall(r"\b([A-Za-z]{1,32}(?:Error|Exception)):", t["output"])
            events.append(
                dict(
                    request=t["request_no"],
                    length=len(t["output"]),
                    output_sha=sha(t["output"].encode()),
                    arg_sha=sha(json.dumps(t["params"], sort_keys=True).encode()),
                    errors=errors[:4],
                    clipped="[tool output truncated]" in t["output"],
                    submitted_at_end_of_turn=bool(
                        t.get("file_sha") and t["file_sha"] != sha(b"")
                    ),
                )
            )
        save(outdir / "tools.json", events)
