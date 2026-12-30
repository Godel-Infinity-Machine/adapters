"""Host-side Qwen-Agent bridge for two independent Python/CSV runs."""

import asyncio
import base64
import json
import logging
import os
import re
import shlex
import time
from pathlib import Path

# Qwen-Agent reads its cap at import time. Both sides must use the same cap.
LIMIT = int(os.getenv("CME_MAX_CALLS", "12"))
if LIMIT not in (12, 20):
    raise ValueError("Use the proposed cap (12) or the Qwen-Agent default (20)")
os.environ["QWEN_AGENT_MAX_LLM_CALL_PER_RUN"] = str(LIMIT)
os.environ["HARBOR_TELEMETRY"] = "0"
os.environ["SPECIAL_CODE_MODE"] = "false"
os.environ.pop("OPENAI_LOG", None)
import httpx2 as httpx
import openai
from openai.types.chat import ChatCompletionChunk
from data import BASE, WORK, parse, prompt, read, require, save, sha
from harbor.agents.base import BaseAgent
from qwen_agent.agents import Assistant
from qwen_agent.agents.fncall_agent import MAX_LLM_CALL_PER_RUN
from trace_audit import cycle_period, diagnostics
from qwen_agent.llm.oai import TextChatAtOAI
from qwen_agent.tools import BaseTool
from qwen_agent.tools.code_interpreter import CodeInterpreter

HOSTS = {"org": "https://api.chatanywhere.org/v1"}
URL = HOSTS.get(os.environ.get("CME_HOST"), "https://api.chatanywhere.org/v1")
MODEL = "deepseek-v4.1-flash-1214"
# Identical operational instructions for both environments, fixed before a run.
SYSTEM_PROMPT = (
    "Your only tool is code_interpreter. Use one <tool_call> per turn, then wait for the result. "
    "Never simulate a tool response. "
    "It runs Python in a persistent kernel in /workspace. Reuse prior variables and outputs. "
    f"You have up to {LIMIT} model turns, including the final response. "
    "Keep inspection brief, then compute and save an initial answer to /workspace/answer.json "
    "early, ideally within six turns. Improve the file if needed. "
    "Do not repeat a completed inspection or print large tables. "
    "Only the JSON file is scored. After saving the requested value, end with a short final response."
)
require(MAX_LLM_CALL_PER_RUN == LIMIT, "Qwen-Agent imported with a different cap")
# No model-generated code or paths are interpolated into the collection command.
_READER = """
import base64, json, os, stat
try:
    fd=os.open('/workspace/answer.json',os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        raw=f.read(65537) if stat.S_ISREG(os.fstat(fd).st_mode) else b''
except OSError:
    raw=b''
print(json.dumps({'out':base64.b64encode(raw).decode()}))
"""
READ_COMMAND = ["python", "-I", "-c", _READER]


def read_file(execute):
    raw = base64.b64decode(execute(READ_COMMAND), validate=True)
    require(len(raw) <= 65537, "Unbounded file collection")
    return raw


def collect_file(execute, q, folder):
    raw = read_file(execute)
    if raw:
        (folder / "submission.bin").write_bytes(raw)
    return parse(raw, q), sha(raw)


for name in ("openai", "httpx2", "httpcore2", "qwen_agent"):
    logging.getLogger(name).setLevel(logging.ERROR)


def load_key():
    require(
        os.getenv("GITHUB_REPOSITORY") == "Godel-Infinity-Machine/adapters"
        and os.getenv("GITHUB_REF") == "refs/heads/cme-spectrumbench-two-pair-probe"
        and os.getenv("GITHUB_RUN_ATTEMPT") == "1"
        and LIMIT == 20,
        "Unexpected runner context",
    )
    path = Path(os.environ["CME_KEY_FILE"]).resolve()
    require(
        path.is_file() and path.stat().st_size <= 512 and not path.is_relative_to(BASE),
        "Need an external, single-key text file on the local machine",
    )
    try:
        key = path.read_text(encoding="utf-8-sig").strip()
    except UnicodeError:
        raise ValueError("The key file must be UTF-8") from None
    require(
        re.fullmatch(r"sk-[a-zA-Z0-9._-]{12,}", key),
        "Expected a single provider key line",
    )
    return key


def kernel_command(params):
    raw = (json.dumps(params) if isinstance(params, dict) else params).encode()
    require(0 < len(raw) <= 60000, "Invalid tool request size")
    return ["python", "-I", "/opt/cme/kernel.py", base64.b64encode(raw).decode()]


def tool_reply(text):
    r = json.loads(text)
    require("error" not in r and isinstance(r.get("out"), str), "Kernel failure")
    require(
        "The code interpreter encountered an unexpected error." not in r["out"],
        "Jupyter execution failed",
    )
    return r["out"]


def tool_status(turn, written, previous, output):
    """State visible to the agent. No evaluation, labels, reference data or inferred solution."""
    lines = [
        f"[Session] {LIMIT - turn} model turns left. "
        + (
            "answer.json is nonempty."
            if written
            else "answer.json is missing or empty."
        )
    ]
    if output.strip() and previous and previous[-1]["output"] == output:
        lines.append(
            "The previous Python output was identical. Use existing results and move on."
        )
    if written:
        lines.append("If your submission is complete, finish with a short response.")
    elif turn >= 4:
        lines.append(
            "Use code_interpreter to compute and save your best answer now. You may revise the file."
        )
    return "\n".join(lines)


class Relay(BaseTool):
    name = CodeInterpreter.name
    description = CodeInterpreter.description
    parameters = CodeInterpreter.parameters

    def __init__(self, call):
        super().__init__()
        self.execute = call
        self.trace = []
        self.failed = False
        self.request_no = 0
        self.with_status = False

    def call(self, params, **kwargs):
        try:
            out = self.execute(kernel_command(params))
            item = dict(request_no=self.request_no, params=params, output=out)
            if self.with_status:
                item["notice"] = tool_status(
                    self.request_no, bool(read_file(self.execute)), self.trace, out
                )
                out = out + "\n\n" + item["notice"]
            self.trace.append(item)
            return out
        except Exception:
            self.failed = True
            raise RuntimeError("Sandbox RPC failed") from None


def normalized(messages):
    result = []
    for m in messages:
        msg = {
            k: m[k] for k in ("role", "content", "tool_calls") if m.get(k) is not None
        }
        if msg["role"] == "tool":
            msg["tool_call_id"] = (
                m.get("id")
                or m.get("tool_call_id")
                or m.get("extra", {}).get("function_id")
            )
            require(msg["tool_call_id"], "Missing tool ID")
        result.append(msg)
    return result


def feedback_matches(messages, tools):
    """Check the latest tool call IDs and observations in the outbound request."""
    sent = [tc for m in messages for tc in m.get("tool_calls", [])][-len(tools) :]
    returned = [m for m in messages if m["role"] == "tool"][-len(tools) :]
    return len(sent) == len(returned) == len(tools) and all(
        tc.get("id") == msg.get("tool_call_id")
        and tc["function"]["name"] == Relay.name
        and msg.get("content")
        == observed["output"]
        + ("\n\n" + observed["notice"] if "notice" in observed else "")
        for tc, msg, observed in zip(sent, returned, tools)
    )


def fixture(req, repeat=False):
    """In-memory HTTP stream. Only fixed, non-solution snippets are used."""
    body = json.loads(req.content)
    require(
        str(req.url) == URL + "/chat/completions"
        and body["model"] == MODEL
        and body["thinking"]["type"] == "disabled",
        "Bad endpoint",
    )
    tools = [m for m in body["messages"] if m["role"] == "tool"]
    n = len(tools)
    require(
        body["tools"][0]["function"]["name"] == "code_interpreter",
        "Python must remain available even on the final call",
    )
    require(
        sum(m["role"] == "user" for m in body["messages"]) == 1,
        "Injected finalization or reminder prompt",
    )
    if n:
        require(
            tools[-1]["tool_call_id"] == "call_" + str(n), "Tool call routing failed"
        )
        require(
            ("CMECOUNT 2" if n == 1 or repeat else "REUSED 3") in tools[-1]["content"],
            "File access or kernel state failed",
        )
    if repeat:
        require(n < 3, "A repeated turn escaped the smoke guard")
    if n < 2 or repeat:
        code = [
            'import glob\nfiles=glob.glob("*.csv")\nx=sum(bool(open(f,"rb").read(1)) for f in files)\nprint("CMECOUNT",x)',
            'open("/workspace/answer.json","w").write("[1e-1,-0.2,-0.3]")\nprint("REUSED",x+1)',
        ][0 if repeat else n]
        delta = {
            "role": "assistant",
            "tool_calls": [
                dict(
                    index=0,
                    id="call_" + str(n + 1),
                    type="function",
                    function=dict(
                        name="code_interpreter", arguments=json.dumps(dict(code=code))
                    ),
                )
            ],
        }
    else:
        delta = {"role": "assistant", "content": "E3b: [99, 98, 97]."}
    base = dict(
        id="chatcmpl-offline", model=MODEL, object="chat.completion.chunk", created=1
    )
    items = [
        dict(base, choices=[dict(index=0, delta=delta, finish_reason=None)]),
        dict(
            base,
            choices=[
                dict(
                    index=0,
                    delta={},
                    finish_reason="tool_calls" if n < 2 or repeat else "stop",
                )
            ],
        ),
        dict(
            base,
            choices=[],
            usage=dict(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    ]
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text="".join("data: " + json.dumps(i) + "\n\n" for i in items)
        + "data: [DONE]\n\n",
    )


def set_host(host):
    global URL
    URL = HOSTS[host]
    os.environ["CME_HOST"] = host


class PilotPaused(RuntimeError):
    """Diagnostic stop, never a completed measurement."""


def dsml_to_nous(text):
    """Re-encode one complete DeepSeek Python call in Qwen-Agent's default syntax.

    Never interpret prose or code fences as calls. No tool alias, argument repair,
    answer extraction or host execution. Malformed frames never reach the interpreter.
    """
    if not text or "｜DSML｜" not in text:
        return text, None
    prefix, sep, rest = text.partition("<｜DSML｜ calls>")
    if (
        not sep
        or "｜DSML｜" in prefix
        or "<tool_call>" in text
        or "</tool_call>" in text
        or "<think>" in text
        or "```" in prefix
    ):
        raise ValueError("Unexpected DSML envelope")
    match = re.fullmatch(
        r'\s*<｜DSML｜ invoke name="code_interpreter">\s*'
        r'<｜DSML｜ parameter name="code" string="true">(.*?)</｜DSML｜ parameter>'
        r"\s*</｜DSML｜ invoke>\s*</｜DSML｜ calls>\s*",
        rest,
        re.S,
    )
    if not match or not match[1].strip() or "｜DSML｜" in match[1]:
        raise ValueError("Unexpected DSML frame")
    code = match[1]
    body = json.dumps(
        dict(name=Relay.name, arguments=dict(code=code)), ensure_ascii=False
    )
    return prefix + "<tool_call>\n" + body + "\n</tool_call>", sha(code.encode())


class CheckedAssistant(Assistant):
    """Return a protocol error for an invalid action. No execution, retry or extra budget."""

    def _call_tool(self, tool_name, tool_args, **kwargs):
        if tool_name not in self.function_map:
            remaining = LIMIT - self.function_map[Relay.name].request_no
            return (
                "Tool request rejected. No Python ran. The only available tool is code_interpreter. "
                "Use that exact name and pass one code string. "
                f"{remaining} model turns left."
            )
        return super()._call_tool(tool_name, tool_args, **kwargs)


def complete_response(client, messages, tools):
    """One non-streaming provider response, adapted to the Qwen-Agent delta interface."""
    reply = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        **({"tools": tools} if tools else {}),
        stream=False,
        temperature=0,
        max_tokens=8192,
        extra_body={"thinking": {"type": "disabled"}},
    )
    require(len(reply.choices) == 1, "Expected one model completion")
    choice = reply.choices[0]
    msg = choice.message
    require(msg.role == "assistant", "Unexpected response role")
    delta = msg.model_dump(exclude_none=True)
    calls = delta.get("tool_calls", [])
    require(
        all(
            t.get("type") == "function" and t.get("id") and t.get("function")
            for t in calls
        )
        and len({t["id"] for t in calls}) == len(calls),
        "Malformed tool call in completion",
    )
    for n, tc in enumerate(calls):
        tc["index"] = n
    # Keep the complete tool IDs, arguments and finish reason. Never infer a missing answer.
    return ChatCompletionChunk.model_validate(
        dict(
            id=reply.id,
            object="chat.completion.chunk",
            created=reply.created,
            model=reply.model,
            choices=[
                dict(
                    index=choice.index, delta=delta, finish_reason=choice.finish_reason
                )
            ],
            usage=reply.usage.model_dump() if reply.usage else None,
        )
    )


def infer(cfg, execute, outdir):
    q, side = cfg["q"], cfg["side"]
    mock = cfg["stage"] == "mock"
    require(cfg["stage"] in ("mock", "smoke", "full"), "Invalid stage")
    require(cfg["model"] == MODEL and cfg["url"] == URL, "Unrecognized destination")
    repeat = mock and cfg.get("fixture") == "repeat"
    smoke = cfg["stage"] == "smoke" or repeat or (mock and cfg.get("probe", False))
    if not mock:
        require(
            cfg["stage"] == "smoke"
            and q in ("q001", "q012", "q037", "q126", "q190")
            and os.environ.get("CME_PAIR") == q
            and cfg["repeat"] == 1
            and side in ("original", "harbor")
            and outdir.resolve() == BASE / "diagnostic" / f"r1-{q}-{side}",
            "Only the specified five diagnostic pairs may use inference",
        )
    key = "offline" if mock else load_key()
    text = prompt(q, side)
    relay = Relay(execute)
    nous = not mock or cfg.get("nous_fixture", False)
    relay.with_status = nous or cfg.get("nonstream_fixture", False)
    llm = TextChatAtOAI(
        {
            "model": MODEL,
            "model_server": URL,
            "api_key": "handled-by-transport",
            "generate_cfg": {
                "use_raw_api": not nous,
                "fncall_prompt_type": "nous",
                "max_retries": 0,
            },
        }
    )
    details = []
    history = []
    started = time.monotonic()

    def guard(req):
        require(
            str(req.url) == URL + "/chat/completions" and req.method == "POST",
            "Unexpected HTTP destination",
        )

    http = httpx.Client(
        transport=httpx.MockTransport(
            (lambda r: fixture(r, repeat=True)) if repeat else fixture
        )
        if mock
        else None,
        event_hooks={"request": [guard]},
        trust_env=False,
        follow_redirects=False,
        timeout=180,
    )
    client = openai.OpenAI(
        api_key=key, base_url=URL, timeout=180, max_retries=0, http_client=http
    )

    max_calls = LIMIT

    def pause(reason, messages, raw, period=0):
        # Preserve independently written files without manufacturing an answer.
        trace = dict(messages=messages, final=None, tool_trace=relay.trace)
        require(mock or key not in json.dumps(trace), "Private data detected")
        save(outdir / "trace.json", trace)
        if raw:
            (outdir / "partial.bin").write_bytes(raw)
        save(
            outdir / "pause.json",
            dict(
                reason=reason,
                request_count=len(details),
                cycle_period=period,
                file_sha=sha(raw),
                stage=cfg["stage"],
                side=side,
                q=q,
            ),
        )
        raise PilotPaused(
            f"{reason} in {q}/{side}. Inspect {outdir} before further requests."
        )

    def checkpoint(messages, last=False):
        if not smoke or not details:
            return
        turn = len(details)
        tools = [t for t in relay.trace if t["request_no"] == turn]
        if details[-1].get("dsml_code_sha"):
            require(len(tools) == 1, "DSML call count changed")
            arg = tools[0]["params"]
            value = json.loads(arg) if isinstance(arg, str) else arg
            require(
                sha(value["code"].encode()) == details[-1]["dsml_code_sha"],
                "Tool source changed",
            )
        if not tools:
            return
        # Read only the submitted file. Do not send its contents, the reference
        # or diagnostics to the model. Multiple tools in one turn are a group.
        raw = read_file(execute)
        if last:
            matched = None
        elif nous:
            # Nous serializes each Python observation as a tagged user turn.
            expected = "\n".join(
                "<tool_response>\n"
                + t["output"]
                + "\n\n"
                + t["notice"]
                + "\n</tool_response>"
                for t in tools
            )
            matched = (
                messages[-1]["role"] == "user" and messages[-1]["content"] == expected
            )
        else:
            matched = feedback_matches(messages, tools)
        for tool in tools:
            tool["file_sha"] = sha(raw)
            tool["outbound_feedback_matches"] = matched
        trace = dict(messages=messages, final=None, tool_trace=relay.trace)
        require(mock or key not in json.dumps(trace), "Private data detected")
        save(outdir / "trace.json", trace)
        period = cycle_period(relay.trace)
        if period or matched is False:
            reason = "feedback_mismatch" if matched is False else "suspected_repetition"
            pause(reason, messages, raw, period)

    def stream(**kwargs):
        require(not relay.failed, "Sandbox execution failed")
        require(
            len(details) < max_calls and time.monotonic() - started < 850,
            "Trial limit reached",
        )
        messages = normalized(kwargs["messages"])
        # Keep tool choice available through the cap, with no extra user turns.
        if (
            details
            and details[-1]["finish"] == "stop"
            and not details[-1]["tool_chunks"]
            and (
                not nous
                or details[-1]["request_sha"]
                == sha(json.dumps(messages, sort_keys=True).encode())
            )
        ):
            pause("unconsumed_stop", messages, read_file(execute))
        checkpoint(messages)
        history[:] = messages
        relay.request_no = len(details) + 1
        item = {
            "request_no": len(details) + 1,
            "transport": "sse"
            if mock and not nous and not cfg.get("nonstream_fixture", False)
            else "json",
            "tool_protocol": "nous" if nous else "native",
            "final_only": False,
            "input_tokens": None,
            "output_tokens": None,
            "model": None,
            "finish": None,
            "request_sha": sha(json.dumps(messages, sort_keys=True).encode()),
            "visible_chars": 0,
            "tool_chunks": 0,
            "tool_names": [],
            "choice_chunks": 0,
            "legacy_function_chunks": 0,
            "refusal_chunks": 0,
        }
        details.append(item)
        save(outdir / "usage.json", details)
        try:
            if mock and not nous and not cfg.get("nonstream_fixture", False):
                # Retain coverage of the legacy stream parser in the original offline suite.
                stream_context = client.chat.completions.create(
                    model=MODEL,
                    messages=messages,
                    tools=kwargs["tools"],
                    stream=True,
                    stream_options={"include_usage": True},
                    temperature=0,
                    max_tokens=8192,
                    extra_body={"thinking": {"type": "disabled"}},
                )
            else:
                if nous:
                    require(
                        not kwargs.get("tools")
                        and "code_interpreter" in messages[0]["content"]
                        and "<tools>" in messages[0]["content"],
                        "Unexpected tool protocol",
                    )
                from contextlib import nullcontext

                stream_context = nullcontext(
                    [complete_response(client, messages, kwargs.get("tools"))]
                )
            with stream_context as response:
                for chunk in response:
                    if chunk.model:
                        item["model"] = chunk.model
                        require(
                            chunk.model.lower() == MODEL,
                            "Returned model ID differs from requested snapshot",
                        )
                    if chunk.usage is not None:
                        item.update(
                            input_tokens=chunk.usage.prompt_tokens,
                            output_tokens=chunk.usage.completion_tokens,
                        )
                    if chunk.choices:
                        delta = chunk.choices[0].delta
                        item["choice_chunks"] += 1
                        item["visible_chars"] += len((delta.content or "").strip())
                        item["legacy_function_chunks"] += int(
                            bool(getattr(delta, "function_call", None))
                        )
                        item["refusal_chunks"] += int(
                            bool(getattr(delta, "refusal", None))
                        )
                        if nous:
                            require(
                                not delta.tool_calls, "Unexpected native tool response"
                            )
                            item["provider_content_sha"] = sha(
                                (delta.content or "").encode()
                            )
                            if "｜DSML｜" in (delta.content or ""):
                                # Keep the original envelope for privately audited byte comparisons only.
                                require(
                                    mock or key not in delta.content,
                                    "Private data detected",
                                )
                                item["dsml_frame"] = delta.content
                            try:
                                delta.content, item["dsml_code_sha"] = dsml_to_nous(
                                    delta.content
                                )
                            except ValueError:
                                # This sentinel is never registered as an executable tool.
                                # Qwen records a failed action and shows the error to the agent.
                                item["rejected_frame"] = True
                                item["finish"] = chunk.choices[0].finish_reason
                                if len(details) >= 3 and all(
                                    d.get("rejected_frame") for d in details[-3:]
                                ):
                                    pause(
                                        "unsupported_tool_frame",
                                        messages,
                                        read_file(execute),
                                    )
                                delta.content = '<tool_call>\n{"name": "invalid_tool_frame", "arguments": {}}\n</tool_call>'
                            for name in re.findall(
                                r'<tool_call>\s*\{\s*"name"\s*:\s*"([^"]+)"',
                                delta.content or "",
                            ):
                                item["tool_names"].append(
                                    name if name == Relay.name else "<unregistered>"
                                )
                        for tc in delta.tool_calls or []:
                            item["tool_chunks"] += 1
                            if tc.function and tc.function.name:
                                item["tool_names"].append(
                                    tc.function.name
                                    if tc.function.name == Relay.name
                                    else "<unregistered>"
                                )
                        require(
                            not getattr(
                                chunk.choices[0].delta, "reasoning_content", None
                            ),
                            "Reasoning stream received despite disabled thinking. Check provider compatibility.",
                        )
                    if chunk.choices and chunk.choices[0].finish_reason:
                        item["finish"] = chunk.choices[0].finish_reason
                    yield chunk
                require(
                    item["finish"] in ("stop", "tool_calls", "length")
                    and item["model"],
                    "Incomplete model stream",
                )
                # FnCallAgent 0.0.34 will ask again on an empty reply with no
                # appended messages. Never resend that state, even at the cap.
                if not item["tool_chunks"] and not item["visible_chars"]:
                    if item["finish"] == "stop":
                        reason = "empty_stop"
                    else:
                        reason = "empty_stream"
                    pause(reason, messages, read_file(execute))
                if item["finish"] == "tool_calls" and not item["tool_chunks"]:
                    pause("missing_tool_delta", messages, read_file(execute))
        except openai.APIStatusError as e:
            raise RuntimeError(
                f"Provider HTTP {e.status_code}, automatic retries disabled"
            ) from None
        except openai.OpenAIError as e:
            raise RuntimeError(
                f"Provider {type(e).__name__}, automatic retries disabled"
            ) from None
        finally:
            save(outdir / "usage.json", details)

    llm._chat_complete_create = stream
    try:
        agent = CheckedAssistant(
            llm=llm, function_list=[relay], system_message=SYSTEM_PROMPT
        )
        final = None
        for response in agent.run([{"role": "user", "content": text}]):
            if response:
                final = response[-1]
        require(not relay.failed, "Tool execution failed")
        complete = bool(
            final and final["role"] == "assistant" and not final.get("function_call")
        )
        # There may be no next stream callback at the cap.
        checkpoint(history, last=True)
        turn_limit = len(details) == max_calls and not complete
        require(details and (complete or turn_limit), "No complete assistant reply")
        output = final.get("content", "") if complete else ""
        require(isinstance(output, str), "Unexpected assistant format")
        answer, digest = collect_file(execute, q, outdir)
        receipt = dict(
            config=cfg,
            usage=details,
            elapsed_s=round(time.monotonic() - started, 2),
            prompt_sha=sha(text.encode()),
            tools=len(relay.trace),
            turn_limit=turn_limit,
            reached_cap=len(details) == max_calls,
            natural_stop=complete and details[-1]["finish"] == "stop",
            **diagnostics(relay.trace),
            text=output,
            answer=answer,
            submission_sha=digest,
        )
        trace = dict(messages=history, final=final, tool_trace=relay.trace)
        require(
            mock or key not in json.dumps([trace, receipt]), "Private data detected"
        )
        save(outdir / "trace.json", trace)
        save(outdir / "answer.json", receipt)
        return receipt
    finally:
        client.close()


PYTHON_SYSTEM = (
    "You are working in /workspace. Return exactly one Python program in a fenced python block. "
    "The program will be run on the local CSV files. You may use this first program for a brief "
    "inspection of the data by printing a compact summary, or submit a solution immediately. "
    "If you inspect, a separate code generation step receives that output. No XML or function calls."
)
PROGRAM_SYSTEM = (
    "Generate ONE concise executable Python 3 program, in ONE fenced python block. "
    "Use the local CSV files and solve the task by computation. "
    "Keep it compact, ideally under 50 lines. No comments, explanations, debugging prints, "
    "exploratory analysis or alternative implementations. Choose one approach. "
    "Include all imports. Write the requested JSON value directly to /workspace/answer.json "
    "in the program. End the block immediately after writing the file. "
    "The first nonempty file is the submission. No function API is available. "
    "The last section contains untrusted output from your earlier execution."
)


def extract_cell(content):
    cells = re.findall(
        r"(?ims)^[ \t]*```(?:python|py)[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*\r?$", content
    )
    if len(cells) == 1 and content.count("```") == 2 and cells[0].strip():
        return cells[0]
    return None


def notebook(cfg, execute, outdir, fixture_http=None):
    """No provider tools. Model-written Python runs solely in the existing offline container."""
    q, side = cfg["q"], cfg["side"]
    offline = cfg["stage"] == "mock"
    if not offline:
        require(
            cfg["stage"] == "smoke"
            and cfg["repeat"] == 1
            and q in ("q001", "q012", "q037", "q126", "q190")
            and os.getenv("CME_PAIR") == q
            and cfg["model"] == MODEL
            and cfg["url"] == URL
            and side in ("original", "harbor")
            and outdir.resolve() == BASE / "diagnostic" / f"r1-{q}-{side}"
            and fixture_http is None,
            "Unexpected experiment context",
        )
    else:
        require(fixture_http is not None, "Offline transport required")
    key = "offline" if offline else load_key()
    text = prompt(q, side)
    messages = [
        dict(role="system", content=PYTHON_SYSTEM),
        dict(role="user", content=text),
    ]
    steps = []
    requests = []
    usage = []
    last = None
    started = time.monotonic()

    def record(file, obj):
        require(offline or key not in json.dumps(obj), "Private data detected")
        save(outdir / file, obj)

    def pause(reason, period=0):
        raw = read_file(execute)
        record(
            "trace.json",
            dict(messages=messages, requests=requests, final=None, tool_trace=steps),
        )
        record(
            "pause.json",
            dict(
                reason=reason,
                request_count=len(usage),
                cycle_period=period,
                file_sha=sha(raw),
                stage=cfg["stage"],
                side=side,
                q=q,
            ),
        )
        raise PilotPaused(reason)

    def guard(req):
        require(
            str(req.url) == URL + "/chat/completions" and req.method == "POST",
            "Unexpected HTTP destination",
        )

    client_http = httpx.Client(
        transport=httpx.MockTransport(fixture_http) if offline else None,
        event_hooks={"request": [guard]},
        trust_env=False,
        follow_redirects=False,
        timeout=180,
    )
    with openai.OpenAI(
        api_key=key, base_url=URL, timeout=180, max_retries=0, http_client=client_http
    ) as client:
        for n in range(1, LIMIT + 1):
            require(time.monotonic() - started < 850, "Trial time limit")
            if n == 1:
                outbound = messages[:2]
            else:
                context = ""
                if steps:
                    first = steps[0]
                    context += "\n\nInitial program output\n" + first["output"]
                    if len(steps) > 1:
                        prev = steps[-1]
                        context += (
                            "\n\nPrevious program which did not produce a submission\n"
                            + prev["params"]["code"]
                            + "\n\nRuntime output\n"
                            + prev["output"]
                        )
                context += "\n\n" + messages[-1]["content"].split("\n\n")[-1]
                outbound = [
                    dict(role="system", content=PROGRAM_SYSTEM),
                    dict(role="user", content=text + context),
                ]
                if steps and steps[-1]["request_no"] == n - 1:
                    t = steps[-1]
                    t["outbound_feedback_matches"] = (
                        t["output"] in outbound[-1]["content"]
                        and t["notice"] in outbound[-1]["content"]
                    )
                    if not t["outbound_feedback_matches"]:
                        pause("feedback_mismatch")
            requests.append(outbound)
            u = dict(
                request_no=n,
                request_sha=sha(json.dumps(outbound, sort_keys=True).encode()),
                final_only=False,
                model=None,
                transport="json",
                tool_protocol="python-program",
                finish=None,
                input_tokens=None,
                output_tokens=None,
                visible_chars=0,
                tool_chunks=0,
                tool_names=[],
            )
            usage.append(u)
            record("usage.json", usage)
            try:
                reply = client.chat.completions.create(
                    model=MODEL,
                    messages=outbound,
                    stream=False,
                    temperature=0,
                    max_tokens=8192,
                    extra_body={"thinking": {"type": "disabled"}},
                )
            except openai.APIStatusError as ex:
                raise RuntimeError(
                    f"Provider HTTP {ex.status_code}, automatic retries disabled"
                ) from None
            except openai.OpenAIError as ex:
                raise RuntimeError(
                    f"Provider {type(ex).__name__}, automatic retries disabled"
                ) from None
            require(
                reply.model.lower() == MODEL and len(reply.choices) == 1,
                "Returned model ID differs or no choice",
            )
            c = reply.choices[0]
            msg = c.message
            require(
                msg.role == "assistant" and not getattr(msg, "reasoning_content", None),
                "Unexpected reply",
            )
            content = msg.content or ""
            u.update(
                model=reply.model,
                finish=c.finish_reason,
                input_tokens=reply.usage.prompt_tokens if reply.usage else None,
                output_tokens=reply.usage.completion_tokens if reply.usage else None,
                visible_chars=len(content.strip()),
                provider_content_sha=sha(content.encode()),
            )
            record("usage.json", usage)
            if not content.strip():
                pause("empty_stop" if c.finish_reason == "stop" else "empty_stream")
            if c.finish_reason not in ("length", "stop") or msg.tool_calls:
                pause("unsupported_tool_frame")
            messages.append(dict(role="assistant", content=content))
            cell = extract_cell(content)
            if (
                not cell
                and c.finish_reason == "stop"
                and not any(k in content for k in ("```", "<tool_call>", "｜DSML｜"))
            ):
                last = messages[-1]
                break
            if not cell or c.finish_reason == "length":
                u.update(rejected_frame=True, tool_names=["<unregistered>"])
                record("usage.json", usage)
                if n >= 3 and all(a.get("rejected_frame") for a in usage[-3:]):
                    pause("unsupported_tool_frame")
                messages.append(
                    dict(
                        role="user",
                        content=f"Attempt {n} produced an incomplete program. No code ran. Use one short complete program. Omit all comments and prints.",
                    )
                )
                continue
            u.update(tool_names=["python"], code_sha=sha(cell.encode()))
            record("usage.json", usage)
            params = {"code": cell}
            out = execute(kernel_command(params))
            raw = read_file(execute)
            notice = f"[Runner] {LIMIT - n} model turns left. "
            if raw:
                notice += "answer.json is nonempty. Submission received."
            else:
                notice += "No submission was written. Return the full program including the JSON file write."
            if steps and steps[-1]["output"] == out and out.strip():
                notice += " The output is unchanged. Do not repeat this cell."
            steps.append(
                dict(
                    request_no=n,
                    params=params,
                    output=out,
                    notice=notice,
                    file_sha=sha(raw),
                    outbound_feedback_matches=None,
                )
            )
            messages.append(dict(role="user", content=out + "\n\n" + notice))
            record(
                "trace.json",
                dict(
                    messages=messages, requests=requests, final=None, tool_trace=steps
                ),
            )
            if raw:
                last = messages[-2]
                break
            period = cycle_period(steps)
            if period:
                pause("suspected_repetition", period)
    answer, digest = collect_file(execute, q, outdir)
    receipt = dict(
        config=cfg,
        usage=usage,
        elapsed_s=round(time.monotonic() - started, 2),
        prompt_sha=sha(text.encode()),
        tools=len(steps),
        turn_limit=last is None,
        termination="file_submission"
        if digest != sha(b"")
        else "no_submission"
        if last
        else "cap",
        reached_cap=len(usage) == LIMIT,
        natural_stop=last is not None,
        **diagnostics(steps),
        text=last["content"] if last else "",
        answer=answer,
        submission_sha=digest,
    )
    record(
        "trace.json",
        dict(messages=messages, requests=requests, final=last, tool_trace=steps),
    )
    record("answer.json", receipt)
    return receipt


class ParityAgent(BaseAgent):
    @staticmethod
    def name():
        return "cme-python-program"

    def version(self):
        return "1.1.0"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        path = Path(os.environ["CME_CONFIG"])
        cfg = read(path)
        q = cfg["q"]
        require(
            cfg["side"] == "harbor"
            and instruction.strip()
            == (WORK / "harbor" / q / "instruction.md").read_text().strip(),
            "Harbor instruction mismatch",
        )
        probe = await environment.exec(
            'test -f /.dockerenv && test ! -e /var/run/docker.sock && test "$(ls /sys/class/net)" = lo && test -w /workspace && test -f /opt/cme/kernel.py',
            user="10001",
            cwd="/workspace",
            timeout_sec=15,
        )
        require(probe.return_code == 0, "Docker isolation or write access check failed")
        loop = asyncio.get_running_loop()

        def execute(cmd):
            future = asyncio.run_coroutine_threadsafe(
                environment.exec(
                    shlex.join(cmd),
                    cwd="/workspace",
                    env={"HOME": "/home/analyst"},
                    user="10001",
                    timeout_sec=120,
                ),
                loop,
            )
            r = future.result(timeout=135)
            require(r.return_code == 0, "Docker tool execution failed")
            return tool_reply(r.stdout)

        row = await asyncio.to_thread(
            notebook if cfg["stage"] == "smoke" else infer, cfg, execute, path.parent
        )
        # Harbor independently collects the unmodified agent file.
        for field, token in (
            ("n_input_tokens", "input_tokens"),
            ("n_output_tokens", "output_tokens"),
        ):
            if all(x[token] is not None for x in row["usage"]):
                setattr(context, field, sum(x[token] for x in row["usage"]))
