"""A local Codex bridge proposal. Offline by default. No PR, CI or publishing operations."""

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

os.environ.update(HARBOR_TELEMETRY="0", LITELLM_LOCAL_MODEL_COST_MAP="True")
import data as d
from prepare import verify
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.codex import Codex
from harbor.environments.factory import EnvironmentFactory
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import (
    EnvironmentConfig as SandboxConfig,
    NetworkPolicy,
    NetworkMode,
)
from harbor.models.trial.config import (
    AgentConfig,
    EnvironmentConfig,
    TaskConfig,
    TrialConfig,
)
from harbor.models.trial.paths import TrialPaths, EnvironmentPaths
from harbor.trial.artifact_handler import ArtifactHandler
from harbor.trial.hooks import TrialEvent
from harbor.trial.network_policy import add_inference_hosts, inference_endpoint_host
from harbor.trial.trial import Trial

MODEL = "deepseek-flash"
PIN = "0.177.4"
HARBOR = "974b8743b00bfc78c0d733748bd516eb9d56d9de"
OUTPUT = "/workspace/answer.json"
TIMEOUT = int(os.environ["CME_LIMIT"])
require_limit = {1800}
if TIMEOUT not in require_limit: raise ValueError("Invalid timing window")
SIDES = ("original", "harbor")
KEY = "CME_PROXY_TOKEN"
require = d.require


def model_config(endpoint):
    u = urlsplit(endpoint)
    from ipaddress import ip_address
    require(u.scheme=="http" and ip_address(u.hostname).is_private and u.port==8765
            and u.path=="/v1" and not (u.username or u.password or u.query or u.fragment),
            "Expected the private host relay")
    return AgentConfig(
        name="codex",
        model_name="openai/" + MODEL,
        base_url=endpoint,
        model_api_key_name=KEY,
        override_timeout_sec=TIMEOUT,
        kwargs={"version": PIN, "skip_install": True, "web_search": "disabled",
                "config":{"model_catalog_json":"/opt/flash.json", "model_reasoning_effort":"high",
                          "agents":{"enabled":False},"check_for_update_on_startup":False, "model_provider":"cme","model_providers":{"cme":{
                    "name":"CME", "base_url":endpoint, "env_key":"OPENAI_API_KEY",
                    "wire_api":"responses","request_max_retries":0,"stream_max_retries":0,
                    "supports_websockets":False}},"features":{"view_image":False},
                    "feedback":{"enabled":False}}},
    )


def settings(agent, endpoint):
    require(type(agent) is Codex and agent.version() == PIN, "Need stock pinned Codex")
    require(
        agent._resolved_model_name() == MODEL
        and agent._resolved_base_url() == endpoint,
        "Connection mismatch",
    )
    require(
        agent.model_connection.inference_base_url == endpoint, "Wrong inference route"
    )
    require(agent.options.web_search == "disabled", "Search must be off")
    return (
        agent.version(),
        agent._resolved_model_name(),
        agent.build_cli_flags(),
        agent._build_effective_config(endpoint),
    )


def original_setup(q, root, name, endpoint):
    """Use the standard Codex installer/executable on a separate, upstream CSV environment.
    The Original side uses neither Harbor Trial nor the generated Harbor task to run the agent.
    """
    paths = TrialPaths(trial_dir=root / name)
    paths.mkdir()
    agent = AgentFactory.create_agent_from_config(
        model_config(endpoint), logs_dir=paths.agent_dir
    )
    agent.session_id = name + "__agent"
    agent.context_id = uuid4()
    setup = NetworkPolicy(network_mode=NetworkMode.PUBLIC)
    restricted = add_inference_hosts(
        NetworkPolicy(network_mode=NetworkMode.NO_NETWORK),
        [inference_endpoint_host(endpoint)],
    )
    env = EnvironmentFactory.create_environment_from_config(
        config=EnvironmentConfig(type="docker"),
        environment_dir=d.WORK / "original" / q,
        environment_name=q,
        session_id=name + "__env",
        trial_paths=paths,
        task_env_config=SandboxConfig(build_timeout_sec=600, network_mode="public"),
        network_policy=setup,
        phase_network_policies=[restricted],
    )
    env.context_id = agent.context_id
    require(env.capabilities.dynamic_network_policy, "Docker phase switching required")
    env.validate_network_policy_support(restricted)
    return paths, agent, env, restricted


async def harbor_setup(q, root, name, endpoint):
    cfg = TrialConfig(
        task=TaskConfig(path=d.WORK / "harbor" / q),
        agent=model_config(endpoint),
        environment=EnvironmentConfig(type="docker"),
        trials_dir=root,
        trial_name=name,
    )
    trial = await Trial.create(cfg)
    plan = trial._network_plan()
    require(
        trial.agent_timeout_sec == TIMEOUT
        and trial.agent_environment.capabilities.dynamic_network_policy,
        "Unsupported runtime",
    )
    require(
        plan.agent_env_baseline.network_mode == NetworkMode.PUBLIC
        and plan.agent_phase.network_mode == NetworkMode.ALLOWLIST
        and plan.agent_phase.allowed_hosts == [inference_endpoint_host(endpoint)]
        and plan.verifier_env_baseline is not None
        and plan.verifier_phase.network_mode == NetworkMode.NO_NETWORK,
        "Unexpected phase networks",
    )
    require(
        trial.task.instruction == d.prompt(q, "original"), "Prompt differs at dispatch"
    )
    return trial


async def inspect_pair(q, endpoint):
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        paths, agent, env, policy = original_setup(q, root, "orig-" + q, endpoint)
        trial = await harbor_setup(q, root, "adapted-" + q, endpoint)
        try:
            require(
                settings(agent, endpoint) == settings(trial.agent, endpoint),
                "Different native launch settings",
            )
            require(policy == trial._network_plan().agent_phase, "Phase mismatch")
            require(type(env) == type(trial.agent_environment), "Backend mismatch")
            require(
                trial.task.config.environment
                == SandboxConfig(build_timeout_sec=600, network_mode="public"),
                "Task resource mismatch",
            )
        finally:
            trial._close_logger_handler()


async def verify_install(env):
    res=await env.exec(command="codex --version 2>/dev/null")
    require(res.return_code==0 and res.stdout.strip()=="codex-cli "+PIN,"Wrong CLI binary")


async def file_present(env):
    # Post-run observation only. No stdout or file-state feedback reaches the agent.
    res = await env.exec(
        command="if test -e /workspace/answer.json; then echo present; else echo absent; fi",
        user="root",
    )
    require(
        res.return_code == 0 and res.stdout.strip() in ("present", "absent"),
        "Cannot verify submission state",
    )
    return res.stdout.strip() == "present"


async def original(q, root, name, endpoint, observer):
    paths, agent, env, policy = original_setup(q, root, name, endpoint)
    settings(agent, endpoint)
    try:
        await asyncio.wait_for(env.start(force_build=False), timeout=600)
        await env.run_healthcheck()
        with env.scoped_exec_env(agent.extra_env):
            await asyncio.wait_for(agent.setup(environment=env), timeout=600)
            await verify_install(env)
            await env.set_network_policy(policy)
            await agent.set_web_tools_disabled(True, env)
            try:
                await asyncio.wait_for(
                    agent.run(
                        instruction=d.prompt(q, "original"),
                        environment=env,
                        context=AgentContext(),
                    ),
                    timeout=TIMEOUT,
                )
            except Exception:
                observer.at_exit()
                interrupted = paths.trial_dir / "interrupted"
                interrupted.mkdir(exist_ok=True)
                for src,dest in [("/logs/agent/codex.txt", "codex.txt"), (OUTPUT,"answer.json")]:
                    try:
                        if src == OUTPUT and observer.clock["samples"][-1].get("status") not in {"valid","invalid"}:
                            continue
                        await asyncio.wait_for(env.download_file(source_path=src, target_path=interrupted/dest), timeout=12)
                    except Exception as exc:
                        observer.clock[dest+"_recovery_error"]=type(exc).__name__
                raise
        observer.at_exit()
        exists = await file_present(env)
        handler = ArtifactHandler(artifacts=[OUTPUT], logger=logging.getLogger("cme"))
        await handler.download_artifacts(
            env,
            paths.artifacts_dir,
            source_artifacts_dir=EnvironmentPaths().artifacts_dir,
        )
        if not env.is_path_mounted("/logs/agent",paths.agent_dir):
            await env.download_dir(source_dir="/logs/agent", target_dir=paths.agent_dir)
        return exists, None
    finally:
        await env.stop(delete=True)


async def harbor(q, root, name, endpoint, observer):
    trial = await harbor_setup(q, root, name, endpoint)
    settings(trial.agent, endpoint)
    seen = []

    async def post_run(event):
        observer.at_exit()
        await verify_install(trial.agent_environment)
        seen.append(await file_present(trial.agent_environment))

    trial.add_hook(TrialEvent.AGENT_END, post_run)
    result = await trial.run()
    errors = result.recorded_exceptions()
    if errors:
        raise RuntimeError(
            "Harbor error: " + ", ".join(e.exception_type for e in errors)
        )
    require(
        result.reward_valid and len(seen) == 1,
        "Failed or mismatched Harbor run",
    )
    require(
        result.verifier_environment_mode.value == "separate",
        "Expected a separate verifier",
    )
    return seen[0], float(result.verifier_result.rewards["reward"])


def completed(path):
    # Native CLI events are the source of truth, not the shell pipeline status.
    events = []
    for line in path.read_text(errors="replace").splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict):
                events.append(event)
    require(
        any(e.get("type") == "turn.completed" for e in events)
        and not any(e.get("type") in ("turn.failed", "error") for e in events),
        "Missing clean Codex completion",
    )
    return [e.get("usage", {}) for e in events if e.get("type") == "turn.completed"]


def score(q, path, exists, verifier=None):
    require(path.exists() == exists, "Artifact collection failure")
    require(not path.is_symlink(), "Unexpected artifact link")
    raw = b""
    if exists and path.is_file():
        with path.open("rb") as f:
            raw = f.read(65537)
    answer = d.parse(raw, q)
    replay = d.evaluate(q, answer)
    reward = d.score_file(q, path)
    require(
        math.isfinite(reward)
        and 0 <= reward <= 1
        and math.isclose(replay["signed"], reward, abs_tol=1e-12, rel_tol=0),
        "Upstream scorer mismatch",
    )
    if verifier is not None:
        require(
            math.isclose(reward, verifier, abs_tol=1e-12, rel_tol=0),
            "Harbor verifier mismatch",
        )
    return dict(
        valid=answer is not None,
        exists=exists,
        reward=reward,
        upstream_signed=replay["signed"],
        upstream_unmodified=replay["original"],
        verifier=verifier,
        answer_sha=d.sha(raw) if raw else None,
    )


def scrub(message):
    for key in (
        KEY,
        "OPENAI_API_KEY",
        "DAYTONA_API_KEY",
        "DAYTONA_JWT_TOKEN",
        "CODEX_API_KEY",
    ):
        if os.getenv(key):
            message = message.replace(os.environ[key], "[redacted]")
    return re.sub(
        r"(?i)(?:bearer\s+\S+|sk-[\w.-]{10,}|https?://\S+[?]\S+|gh[pousr]_\w{20,})",
        "[redacted]",
        message,
    )


