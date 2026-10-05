"""Tests for the Self-Improving CFBD lookup tool (MCP server). CFBD is faked — no API calls."""

import io
import json

from src.self_improving.cfbd_tool import TOOLS, CFBDTool, Server, mcp_config

FBS = [{"school": s} for s in ("Miami", "Miami (OH)", "LSU", "Iowa State", "Kansas State")]
GAMES = [{"id": 10, "week": 5, "completed": True, "homeTeam": "LSU", "awayTeam": "McNeese", "homePoints": 63, "awayPoints": 14},
         {"id": 11, "week": 6, "completed": False, "homeTeam": "Kentucky", "awayTeam": "LSU"}]
DRIVES = [{"gameId": 10, "driveNumber": 1, "offense": "LSU", "startPeriod": 1, "startYardsToGoal": 75, "endYardsToGoal": 0,
           "plays": 8, "yards": 75, "elapsed": {"minutes": 3, "seconds": 5}, "driveResult": "TD",
           "endOffenseScore": 7, "endDefenseScore": 0}]


class FakeCFBD:
    def __init__(self):
        self.calls_made = 0

    def get(self, path, use_cache=True, **params):
        self.calls_made += 1
        return {"/teams/fbs": FBS, "/games": GAMES, "/drives": DRIVES}.get(path, [])


def server(cap=15, log=None):
    return Server(CFBDTool(FakeCFBD(), 2026), cap, log)


def test_team_names_resolve_and_ambiguous_ones_are_refused():
    tool = CFBDTool(FakeCFBD(), 2026)
    assert tool.school("Miami") == "Miami"                    # exact name wins over Miami (OH)
    assert tool.school("Miami (OH) RedHawks") == "Miami (OH)"
    assert tool.school("LSU Tigers") == "LSU"
    text, error = server().call("team_drives", {"team": "State", "week": 5})
    assert error and "exactly one" in text


def test_drives_for_a_played_game():
    text, error = server().call("team_drives", {"team": "LSU", "week": 5})
    assert not error
    assert "McNeese 14 at LSU 63" in text and "| TD | 7-0" in text


def test_unplayed_and_missing_weeks_are_refused():
    s = server()
    assert "hasn't been played" in s.call("team_drives", {"team": "LSU", "week": 6})[0]
    assert "no game in week 9" in s.call("team_drives", {"team": "LSU", "week": 9})[0]


def test_cap_refuses_further_lookups_and_everything_is_logged(tmp_path):
    log = tmp_path / "lookups.jsonl"
    s = server(cap=1, log=log)
    assert s.call("team_drives", {"team": "LSU", "week": 5})[1] is False
    text, error = s.call("team_drives", {"team": "LSU", "week": 5})
    assert error and "limit reached" in text
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert entries[0]["tool"] == "team_drives" and entries[0]["lookup_number"] == 1
    assert entries[1]["refused"] == "limit reached"


def test_unknown_tool_and_bad_arguments_are_errors_not_crashes():
    s = server()
    assert s.call("delete_everything", {})[1] is True
    text, error = s.call("team_drives", {"team": "LSU"})
    assert error and "Bad arguments" in text


def test_mcp_protocol_round_trip():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "team_drives", "arguments": {"team": "LSU", "week": 5}}},
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
    ]
    out = io.StringIO()
    server().serve(io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4]          # no reply to the notification
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert [t["name"] for t in replies[1]["result"]["tools"]] == [t["name"] for t in TOOLS]
    assert replies[2]["result"]["isError"] is False
    assert replies[3]["error"]["code"] == -32601


def test_config_starts_this_server_with_its_cap_and_log(tmp_path):
    config = mcp_config(2026, 15, tmp_path / "log.jsonl")["mcpServers"]["cfbd"]
    assert config["args"][0].endswith("cfbd_tool.py")
    assert config["args"][1:5] == ["--season", "2026", "--cap", "15"]
    assert "CFBD_API_KEY" not in json.dumps(config)            # the key is never written into the config
