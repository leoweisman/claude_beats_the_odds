"""
Run Claude without a person at the keyboard ("headless").

The scheduled weekly job uses this to do the scan and the deep dives:
it starts `claude -p` (Claude Code's print mode) with a prompt, lets it
research on the web, and gets the finished analysis text back.

Safety limits on every run:
  - Tools: web search and web fetch ONLY. No file access, no shell.
  - An explicit effort level when one is given (deep dives use xhigh), so a
    Claude Code update can't silently change how hard the analysis thinks.
  - A cap on the number of turns (`max_turns`).
  - A time limit.
  - It runs in an empty temporary folder outside the project, so the
    project's CLAUDE.md and files are not loaded.

The run's output is read as a stream of events, which lets us count how
many web searches and page fetches Claude actually made. A deep dive
that did no research can then be caught and flagged.

Sign-in: Claude Code uses the login on this computer. For scheduled
jobs, a long-lived token from `claude setup-token` is passed in through
the CLAUDE_CODE_OAUTH_TOKEN environment variable (see weekly job).
"""

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

# The only tools a headless run may use
ALLOWED_TOOLS = "WebSearch,WebFetch"

DEFAULT_MODEL = "claude-opus-5-5"
# Effort level for deep dives (low, medium, high, xhigh, max). Set explicitly
# rather than left to Claude Code's default, which could change with an update.
# Can be changed in config.yaml: analysis.deep_dive_effort.
DEFAULT_DEEP_DIVE_EFFORT = "xhigh"
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_MAX_TURNS = 60
DEFAULT_TIMEOUT_MINUTES = 40

# Settings that would make Claude Code bill an API account instead of using
# the subscription sign-in. They are removed from the headless run's environment.
API_BILLING_VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

# Where `claude` is usually installed; scheduled jobs don't inherit your shell's PATH
FALLBACK_CLAUDE_PATHS = [
    Path.home() / ".local" / "bin" / "claude",
    Path("/opt/homebrew/bin/claude"),
    Path("/usr/local/bin/claude"),
]


@dataclass
class ClaudeRun:
    """The outcome of one headless Claude run."""

    ok: bool = False                 # True only if Claude finished normally
    text: str = ""                   # The final analysis text
    # Every text block Claude wrote, in order. Differs from `text` when an answer
    # hit the output limit and Claude Code continued it in a second message
    # (`text` then holds only the continuation)
    all_text: str = ""
    error: str = ""                  # Why it failed (empty when ok)
    searches: int = 0                # Web searches actually made
    fetches: int = 0                 # Web pages actually fetched
    other_tools: dict[str, int] = field(default_factory=dict)  # Should stay empty
    num_turns: int = 0
    duration_seconds: float = 0.0
    cost_usd: float = 0.0            # At API list prices (not billed on a subscription)
    output_tokens: int = 0
    model: str = ""                  # Main model that did the analysis
    effort: str = "default"          # Effort level requested ('default' = Claude Code's own)
    claude_code_version: str = ""    # Claude Code version that ran the session

    @property
    def research_calls(self) -> int:
        """Total web lookups (searches plus page fetches)."""
        return self.searches + self.fetches

    @property
    def cfbd_lookups(self) -> int:
        """Calls to the CFBD lookup tool (Self-Improving deep dives only)."""
        return sum(n for name, n in self.other_tools.items() if name.startswith("mcp__cfbd__"))


def find_claude(configured: str = "") -> Optional[str]:
    """
    Find the `claude` program.

    Args:
        configured: An explicit path from config, if any.

    Returns:
        Path to the program, or None if it can't be found.
    """
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("claude")
    if found:
        return found
    for path in FALLBACK_CLAUDE_PATHS:
        if path.exists():
            return str(path)
    return None


def child_environment() -> dict[str, str]:
    """
    The environment for the headless run.

    A copy of this process's environment (which includes the subscription
    token, CLAUDE_CODE_OAUTH_TOKEN, once the job has loaded .env) with any
    API-key settings removed, so the run can only use the subscription.
    """
    env = os.environ.copy()
    for name in API_BILLING_VARIABLES:
        env.pop(name, None)
    return env


def parse_stream(lines: Iterable[str]) -> ClaudeRun:
    """
    Turn the event stream from `claude -p --output-format stream-json` into a ClaudeRun.

    Args:
        lines: The run's output, one JSON event per line.

    Returns:
        ClaudeRun with the final text, tool-call counts, and usage. If the
        stream has no final result event, ok is False and error says so.
    """
    run = ClaudeRun()
    saw_result = False

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue  # not a JSON event (e.g. a stray warning line)

        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            # The model the session runs on — this is the one doing the analysis
            run.model = event.get("model") or run.model
            run.claude_code_version = event.get("claude_code_version") or run.claude_code_version

        elif kind == "assistant":
            # Count each tool call Claude made
            for block in (event.get("message") or {}).get("content") or []:
                if block.get("type") == "text":
                    run.all_text += block.get("text") or ""
                if block.get("type") != "tool_use":
                    continue
                name = block.get("name", "")
                if name == "WebSearch":
                    run.searches += 1
                elif name == "WebFetch":
                    run.fetches += 1
                else:
                    run.other_tools[name] = run.other_tools.get(name, 0) + 1

        elif kind == "result":
            saw_result = True
            run.text = event.get("result") or ""
            run.num_turns = event.get("num_turns") or 0
            run.duration_seconds = (event.get("duration_ms") or 0) / 1000.0
            run.cost_usd = event.get("total_cost_usd") or 0.0
            run.output_tokens = (event.get("usage") or {}).get("output_tokens") or 0
            # Fall back to usage only if the stream had no start-of-session event.
            # (A small helper model summarizes fetched pages and can write more
            # output than the main model, so "most output" is not a safe guide.)
            run.model = run.model or _main_model(event.get("modelUsage") or {})

            subtype = event.get("subtype", "")
            if event.get("is_error") or subtype != "success":
                run.error = _describe_failure(subtype, run.text)
            elif not run.text.strip():
                run.error = "Claude finished but returned no text"
            else:
                run.ok = True

    if not saw_result and not run.error:
        run.error = "Claude's output ended without a final result (it may have crashed or been cut off)"
    return run


def _main_model(model_usage: dict) -> str:
    """Fallback guess at the analysis model: the non-helper model with the most output."""
    if not model_usage:
        return ""
    candidates = [name for name in model_usage if "haiku" not in name] or list(model_usage)
    return max(candidates, key=lambda name: model_usage[name].get("outputTokens", 0))


def _describe_failure(subtype: str, text: str) -> str:
    """Explain a failed run in plain language."""
    if subtype == "error_max_turns":
        return "Claude hit the turn limit before finishing its analysis"
    detail = text.strip().splitlines()[0][:200] if text.strip() else ""
    lowered = detail.lower()
    if "login" in lowered or "auth" in lowered or "token" in lowered or "401" in lowered:
        return f"Claude could not sign in — the saved token may have expired; run `claude setup-token` again ({detail})"
    if "limit" in lowered:
        return f"Claude usage limit reached ({detail})"
    return f"Claude run failed ({subtype or 'unknown reason'}){': ' + detail if detail else ''}"


def run_claude(
    prompt: str,
    model: str = DEFAULT_MODEL,
    max_turns: int = DEFAULT_MAX_TURNS,
    timeout_minutes: int = DEFAULT_TIMEOUT_MINUTES,
    claude_path: str = "",
    save_stream_to: Path | None = None,
    effort: str = "",
    mcp_config: dict | None = None,
) -> ClaudeRun:
    """
    Run one headless Claude session with web-only tools and return the result.

    Never raises for an ordinary failure (timeout, turn limit, sign-in
    problem): the returned ClaudeRun has ok=False and an error message.

    Args:
        prompt: The full prompt text.
        model: Model ID to use.
        max_turns: Cap on turns (each web lookup is a turn).
        timeout_minutes: Give up after this long.
        claude_path: Explicit path to the `claude` program (optional).
        save_stream_to: If given, the raw event stream is saved to this
            file as a record of what Claude did.
        effort: Effort level to request (low, medium, high, xhigh, max).
            Empty means Claude Code's own default, recorded as 'default'.
        mcp_config: Self-Improving deep dives only: an MCP server config
            (the CFBD lookup tool) to attach. Its tools are allowed in
            addition to web search and fetch. The Control never passes this.

    Returns:
        ClaudeRun.
    """
    program = find_claude(claude_path)
    if program is None:
        return ClaudeRun(error="Could not find the `claude` program. Is Claude Code installed?")

    command = [
        program, "-p",
        "--model", model,
        "--max-turns", str(max_turns),
        "--output-format", "stream-json", "--verbose",
        "--tools", ALLOWED_TOOLS,
        "--allowedTools", ALLOWED_TOOLS,
        "--strict-mcp-config",          # don't load any connected services
    ]
    if effort:
        if effort not in VALID_EFFORTS:
            return ClaudeRun(error=f"Unknown effort level '{effort}' (use one of: {', '.join(VALID_EFFORTS)}).")
        command += ["--effort", effort]

    # An empty folder outside the project: no CLAUDE.md, nothing to read
    with tempfile.TemporaryDirectory(prefix="cfb-agent-claude-") as workdir:
        if mcp_config:
            config_path = Path(workdir) / "mcp.json"
            config_path.write_text(json.dumps(mcp_config))
            servers = ",".join(f"mcp__{name}" for name in mcp_config.get("mcpServers", {}))
            allowed = command.index("--allowedTools") + 1
            command[allowed] = f"{ALLOWED_TOOLS},{servers}"
            command += ["--mcp-config", str(config_path)]
        try:
            completed = subprocess.run(
                command,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=workdir,
                timeout=timeout_minutes * 60,
                env=child_environment(),
            )
            stdout, stderr = completed.stdout, completed.stderr
            timed_out = False
        except subprocess.TimeoutExpired as e:
            stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            stderr = ""
            timed_out = True
        except OSError as e:
            return ClaudeRun(error=f"Could not start Claude: {e}")

    if save_stream_to is not None:
        try:
            save_stream_to.parent.mkdir(parents=True, exist_ok=True)
            save_stream_to.write_text(stdout)
        except OSError as e:
            logger.warning("Could not save Claude's output stream: %s", e)

    run = parse_stream(stdout.splitlines())
    run.effort = effort or "default"
    if timed_out:
        run.ok = False
        run.error = f"Claude did not finish within {timeout_minutes} minutes"
    elif not run.ok and "ended without a final result" in run.error and stderr.strip():
        run.error = f"Claude failed to run: {stderr.strip().splitlines()[-1][:200]}"

    if run.ok:
        logger.info(
            "Claude run finished: %d turns, %d searches, %d fetches, %.0fs",
            run.num_turns, run.searches, run.fetches, run.duration_seconds,
        )
    else:
        logger.error("Claude run failed: %s", run.error)
    return run
