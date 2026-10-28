"""Tests for reading a headless Claude run's event stream. No Claude sessions are started."""

import json
from pathlib import Path

from unittest.mock import MagicMock, patch

from src.claude_runner import child_environment, find_claude, parse_stream, run_claude


def assistant(*blocks) -> str:
    return json.dumps({"type": "assistant", "message": {"content": list(blocks)}})


def tool(name: str) -> dict:
    return {"type": "tool_use", "name": name, "input": {}}


TEXT = {"type": "text", "text": "thinking out loud"}


def result(**overrides) -> str:
    event = {
        "type": "result", "subtype": "success", "is_error": False,
        "result": "## Analysis\n---\nGAME: A at B\n---", "num_turns": 22,
        "duration_ms": 98000, "total_cost_usd": 0.74,
        "usage": {"output_tokens": 7731},
        "modelUsage": {
            "claude-opus-5-5": {"outputTokens": 7000},
            "claude-haiku-4-5-20251001": {"outputTokens": 731},
        },
    }
    event.update(overrides)
    return json.dumps(event)


def test_counts_searches_and_fetches_from_the_stream():
    stream = [
        json.dumps({"type": "system", "subtype": "init"}),
        assistant(tool("WebSearch")),
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result"}]}}),
        assistant(TEXT, tool("WebSearch"), tool("WebFetch")),
        assistant(tool("WebFetch")),
        assistant(tool("WebFetch")),
        result(),
    ]
    run = parse_stream(stream)
    assert run.ok is True
    assert (run.searches, run.fetches, run.research_calls) == (2, 3, 5)
    assert run.other_tools == {}
    assert run.num_turns == 22
    assert run.duration_seconds == 98.0
    assert run.cost_usd == 0.74
    assert run.text.startswith("## Analysis")


def test_model_comes_from_the_session_not_from_who_wrote_the_most():
    """
    Found in the first live run: the helper model that summarizes fetched pages
    wrote slightly more output than the main model in two deep dives, and those
    picks were labelled with the helper's name.
    """
    init = json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-5"})
    helper_wrote_more = result(modelUsage={
        "claude-opus-5-5": {"outputTokens": 7361},
        "claude-haiku-4-5-20251001": {"outputTokens": 7574},
    })
    assert parse_stream([init, helper_wrote_more]).model == "claude-opus-5-5"
    # Even without the start-of-session event, the helper is not chosen
    assert parse_stream([helper_wrote_more]).model == "claude-opus-5-5"


def test_a_run_with_no_tool_calls_reports_zero_research():
    run = parse_stream([assistant(TEXT), result()])
    assert run.ok is True
    assert run.research_calls == 0


def test_unexpected_tools_are_recorded_separately():
    run = parse_stream([assistant(tool("Bash")), result()])
    assert run.other_tools == {"Bash": 1}
    assert run.research_calls == 0


def test_turn_limit_is_a_failure():
    run = parse_stream([assistant(tool("WebSearch")), result(subtype="error_max_turns", result=None)])
    assert run.ok is False
    assert "turn limit" in run.error
    assert run.searches == 1


def test_sign_in_failure_tells_you_what_to_do():
    run = parse_stream([result(is_error=True, result="Invalid API key · Please run /login")])
    assert run.ok is False
    assert "claude setup-token" in run.error


def test_usage_limit_is_named():
    run = parse_stream([result(is_error=True, result="Claude usage limit reached. Resets at 9pm.")])
    assert "usage limit" in run.error.lower()


def test_stream_without_a_result_is_a_failure():
    run = parse_stream([assistant(tool("WebSearch")), "not json at all", ""])
    assert run.ok is False
    assert "without a final result" in run.error


def test_empty_answer_is_a_failure():
    run = parse_stream([result(result="   ")])
    assert run.ok is False
    assert "no text" in run.error


# ─── How the headless run is started ─────────────────────────────────


def test_api_keys_are_removed_and_the_subscription_token_is_kept(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api-should-not-be-used")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "also-not-used")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-subscription")
    env = child_environment()
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat-subscription"


def test_claude_is_called_by_full_path_with_web_only_tools(monkeypatch, tmp_path):
    fake_claude = tmp_path / "claude"
    fake_claude.write_text("#!/bin/sh\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api-should-not-be-used")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-subscription")
    completed = MagicMock(stdout=result(), stderr="")

    with patch("src.claude_runner.subprocess.run", return_value=completed) as mocked:
        run = run_claude("prompt", claude_path=str(fake_claude), max_turns=7)

    command = mocked.call_args.args[0]
    kwargs = mocked.call_args.kwargs
    assert run.ok is True
    assert command[0] == str(fake_claude) and command[0].startswith("/")     # absolute path
    assert command[command.index("--tools") + 1] == "WebSearch,WebFetch"
    assert command[command.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert command[command.index("--max-turns") + 1] == "7"
    assert "--strict-mcp-config" in command
    assert "ANTHROPIC_API_KEY" not in kwargs["env"]
    assert kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat-subscription"
    assert kwargs["input"] == "prompt"


def test_claude_is_found_without_it_being_on_the_path(monkeypatch, tmp_path):
    """launchd jobs don't have ~/.local/bin on PATH; the known install locations are checked."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    installed = tmp_path / "claude"
    installed.write_text("")
    with patch("src.claude_runner.FALLBACK_CLAUDE_PATHS", [tmp_path / "missing", installed]):
        assert find_claude() == str(installed)
    with patch("src.claude_runner.FALLBACK_CLAUDE_PATHS", [tmp_path / "missing"]):
        assert find_claude() is None


class TestEffortAndVersion:
    INIT = json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-5",
                       "claude_code_version": "2.1.288"})

    def run(self, tmp_path, **kw):
        fake_claude = tmp_path / "claude"
        fake_claude.write_text("#!/bin/sh\n")
        completed = MagicMock(stdout=self.INIT + "\n" + result(), stderr="")
        with patch("src.claude_runner.subprocess.run", return_value=completed) as mocked:
            run = run_claude("prompt", claude_path=str(fake_claude), **kw)
        return run, (mocked.call_args.args[0] if mocked.called else None)

    def test_effort_is_passed_and_recorded_with_the_version(self, tmp_path):
        run, command = self.run(tmp_path, effort="xhigh")
        assert command[command.index("--effort") + 1] == "xhigh"
        assert (run.effort, run.claude_code_version) == ("xhigh", "2.1.288")

    def test_no_effort_means_claude_codes_default(self, tmp_path):
        run, command = self.run(tmp_path)
        assert "--effort" not in command and run.effort == "default"

    def test_unknown_effort_is_refused_before_starting_claude(self, tmp_path):
        run, command = self.run(tmp_path, effort="extreme")
        assert command is None and run.ok is False and "Unknown effort level" in run.error


def test_deep_dives_default_to_xhigh():
    from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT
    assert DEFAULT_DEEP_DIVE_EFFORT == "xhigh"


class TestLookupTool:
    """The Self-Improving arm's CFBD tool is attached only when asked for."""

    def run(self, tmp_path, **kw):
        fake_claude = tmp_path / "claude"
        fake_claude.write_text("#!/bin/sh\n")
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            if "--mcp-config" in command:   # read the config before the temp folder is removed
                seen["config"] = json.loads(Path(command[command.index("--mcp-config") + 1]).read_text())
            return MagicMock(stdout=result(), stderr="")

        with patch("src.claude_runner.subprocess.run", side_effect=fake_run):
            run_claude("prompt", claude_path=str(fake_claude), **kw)
        return seen

    def test_without_a_config_nothing_changes(self, tmp_path):
        seen = self.run(tmp_path)
        assert "--mcp-config" not in seen["command"]
        assert seen["command"][seen["command"].index("--allowedTools") + 1] == "WebSearch,WebFetch"

    def test_with_a_config_its_server_is_allowed_and_built_in_tools_stay_web_only(self, tmp_path):
        config = {"mcpServers": {"cfbd": {"type": "stdio", "command": "python", "args": ["tool.py"]}}}
        seen = self.run(tmp_path, mcp_config=config)
        command = seen["command"]
        assert seen["config"] == config
        assert command[command.index("--allowedTools") + 1] == "WebSearch,WebFetch,mcp__cfbd"
        assert command[command.index("--tools") + 1] == "WebSearch,WebFetch"
        assert "--strict-mcp-config" in command


def test_cfbd_lookups_are_counted_from_the_stream():
    lines = [assistant(tool("mcp__cfbd__team_drives"), tool("mcp__cfbd__team_drives"), tool("WebSearch")), result()]
    run = parse_stream(lines)
    assert run.cfbd_lookups == 2 and run.searches == 1


def test_an_answer_continued_after_the_output_limit_is_kept_whole():
    """Claude Code continues a cut-off answer in a new message; the result event holds only the last part."""
    import json
    first = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "LESSONS\n**1. A"}]}})
    nudge = json.dumps({"type": "user", "message": {"content": [{"type": "text", "text": "Output token limit hit."}]}})
    second = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": " lesson.**\nEND_LESSONS"}]}})
    result = json.dumps({"type": "result", "subtype": "success", "result": " lesson.**\nEND_LESSONS"})
    run = parse_stream([first, nudge, second, result])
    assert run.text == " lesson.**\nEND_LESSONS"
    assert run.all_text == "LESSONS\n**1. A lesson.**\nEND_LESSONS"
