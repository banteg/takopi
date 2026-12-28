from unittest.mock import MagicMock, Mock

import pytest

from takopi.model import ResumeToken
from takopi.runner import active_transport
from takopi.runner_bridge import run_runner_with_cancel
from takopi.runners.claude import ClaudeRunner
from takopi.runners.codex import AppServerCodexRunner, CodexRunner
from takopi.runners.mock import MockRunner
from takopi.runners.opencode import OpenCodeRunner, OpenCodeStreamState
from takopi.runners.pi import ENGINE as PI_ENGINE, PiRunner, PiStreamState
from takopi.runners.run_options import EngineRunOptions, apply_run_options


def test_codex_run_options_override_model_and_reasoning() -> None:
    runner = CodexRunner(codex_cmd="codex", extra_args=["-c", "notify=[]"])
    state = runner.new_state("hi", None)
    with apply_run_options(EngineRunOptions(model="gpt-4.1-mini", reasoning="low")):
        args = runner.build_args("hi", None, state=state)

    assert args == [
        "-c",
        "notify=[]",
        "--model",
        "gpt-4.1-mini",
        "-c",
        "model_reasoning_effort=low",
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--color=never",
        "-",
    ]


def test_claude_run_options_override_model() -> None:
    runner = ClaudeRunner(claude_cmd="claude", model="claude-sonnet")
    with apply_run_options(EngineRunOptions(model="claude-opus")):
        args = runner.build_args("hi", None, state=None)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "claude-opus"


def test_claude_run_options_override_reasoning() -> None:
    runner = ClaudeRunner(claude_cmd="claude")
    with apply_run_options(EngineRunOptions(reasoning="xhigh")):
        args = runner.build_args("hi", None, state=None)

    assert "--effort" in args
    assert args[args.index("--effort") + 1] == "xhigh"
    assert "--settings" in args
    assert args[args.index("--settings") + 1] == '{"alwaysThinkingEnabled":true}'


def test_opencode_run_options_override_model() -> None:
    runner = OpenCodeRunner(opencode_cmd="opencode", model="claude-sonnet")
    state = OpenCodeStreamState()
    with apply_run_options(EngineRunOptions(model="gpt-4o-mini")):
        args = runner.build_args("hi", None, state=state)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "gpt-4o-mini"


def test_pi_run_options_override_model() -> None:
    runner = PiRunner(extra_args=[], model="pi-default", provider=None)
    state = PiStreamState(resume=ResumeToken(engine=PI_ENGINE, value="sess.jsonl"))
    with apply_run_options(EngineRunOptions(model="pi-override")):
        args = runner.build_args("hi", None, state=state)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "pi-override"


def test_pi_run_options_override_reasoning() -> None:
    runner = PiRunner(extra_args=[], model=None, provider=None)
    state = PiStreamState(resume=ResumeToken(engine=PI_ENGINE, value="sess.jsonl"))
    with apply_run_options(EngineRunOptions(reasoning="high")):
        args = runner.build_args("hi", None, state=state)

    assert "--thinking" in args
    thinking_idx = args.index("--thinking") + 1
    assert args[thinking_idx] == "high"


@pytest.mark.anyio
@pytest.mark.parametrize("channel", ["telegram", "wire", None, "bad\nid"])
@pytest.mark.parametrize(
    "runner",
    [
        CodexRunner(codex_cmd="codex", extra_args=[]),
        AppServerCodexRunner(codex_cmd="codex", extra_args=[]),
        PiRunner(extra_args=[], model=None, provider=None),
        ClaudeRunner(claude_cmd="claude"),
        OpenCodeRunner(),
        MockRunner(engine="plugin"),
    ],
)
async def test_transport_hint_only_on_session_start(monkeypatch, runner, channel):
    run = MagicMock()
    method = "run" if isinstance(runner, MockRunner) else "run_impl"
    monkeypatch.setattr(type(runner), method, run)
    token = active_transport.set(channel)
    try:
        for resume in (None, ResumeToken(engine=runner.engine, value="session")):
            await run_runner_with_cancel(
                runner,
                prompt="hello",
                resume_token=resume,
                edits=Mock(),
                running_task=None,
                on_thread_known=None,
            )
    finally:
        active_transport.reset(token)
    prefix = f"[takopi channel={channel}]\n" if channel in ("telegram", "wire") else ""
    assert [call.args[0] for call in run.call_args_list] == [prefix + "hello", "hello"]
