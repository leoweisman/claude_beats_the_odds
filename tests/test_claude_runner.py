"""Tests for reading a headless Claude run's event stream. No Claude sessions are started."""

import json

from src.claude_runner import parse_stream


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


def test_main_model_is_the_one_that_wrote_the_analysis():
    # The small model only summarizes fetched pages
    assert parse_stream([result()]).model == "claude-opus-5-5"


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
