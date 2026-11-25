#!/usr/bin/env python3
"""
Token usage of each deep dive — CFB Betting Analysis Agent

Reads the saved deep-dive files (no API calls) and prints, for each game:
  - prompt size: characters of the prompt the deep dive was given, and a rough
    token count (characters / 4). Prompts are saved from Week 7, 2026 on.
  - first-turn context: tokens in the session's first request (Claude Code's own
    instructions and tools plus the prompt)
  - peak context: the largest single request, i.e. how full the context window
    got after the web pages, searches and lookups piled up
  - totals for the session: tokens read from cache, written to cache, new input,
    output (and how much of it was thinking), and Claude Code's cost estimate

Usage:
  python scripts/token_usage.py --week 7                      # Control
  python scripts/token_usage.py --week 7 --arm self_improving
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import get_arm


def session_usage(stream: Path) -> dict:
    """Usage figures from one deep dive's saved stream (.jsonl)."""
    first = peak = None
    totals: dict = {}
    for line in stream.read_text().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        usage = message.get("usage")
        if event.get("type") == "assistant" and usage:
            context = (usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
                       + usage.get("cache_creation_input_tokens", 0))
            first = first if first is not None else context
            peak = max(peak or 0, context)
        if event.get("type") == "result":
            u = event.get("usage", {})
            totals = {
                "cache_read": u.get("cache_read_input_tokens", 0),
                "cache_write": u.get("cache_creation_input_tokens", 0),
                "input": u.get("input_tokens", 0),
                "output": u.get("output_tokens", 0),
                "thinking": (u.get("output_tokens_details") or {}).get("thinking_tokens", 0),
                "cost": event.get("total_cost_usd"),
                "turns": event.get("num_turns"),
            }
    return {"first": first, "peak": peak, **totals}


def main() -> int:
    parser = argparse.ArgumentParser(description="Token usage of each deep dive (no API calls).")
    parser.add_argument("--week", type=int, required=True)
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--sport", default="ncaaf")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"])
    args = parser.parse_args()

    folder = get_arm(args.arm).deep_dives_dir / f"{args.sport}_week_{args.week}_{args.season}"
    streams = sorted(p for p in folder.glob("*_attempt*.jsonl"))
    if not streams:
        print(f"No deep-dive transcripts in {folder}")
        return 1

    k = lambda n: "—" if n is None else f"{n / 1000:.1f}k"
    print(f"\n{get_arm(args.arm).label} — Week {args.week}, {args.season} ({len(streams)} deep dive session(s))\n")
    print(f"{'Game':44s} {'Prompt':>14s} {'1st turn':>9s} {'Peak':>7s} {'Output':>7s} {'(think)':>8s} "
          f"{'Cache rd':>9s} {'Turns':>5s} {'Cost':>7s}")
    rows = []
    for stream in streams:
        name = stream.name.rsplit("_attempt", 1)[0]
        prompt_file = folder / f"{name}_prompt.md"
        chars = len(prompt_file.read_text()) if prompt_file.exists() else None
        u = session_usage(stream)
        rows.append(u)
        prompt = f"{chars / 1000:.1f}k ch/~{chars / 4000:.0f}k" if chars else "—"
        cost = f"${u['cost']:.2f}" if u.get("cost") is not None else "—"
        print(f"{name[16:60]:44s} {prompt:>14s} {k(u['first']):>9s} {k(u['peak']):>7s} {k(u.get('output')):>7s} "
              f"{k(u.get('thinking')):>8s} {k(u.get('cache_read')):>9s} {str(u.get('turns') or '—'):>5s} {cost:>7s}")

    peaks = [r["peak"] for r in rows if r["peak"]]
    firsts = [r["first"] for r in rows if r["first"]]
    costs = [r["cost"] for r in rows if r.get("cost") is not None]
    if peaks:
        print(f"\nFirst-turn context: median {k(statistics.median(firsts))}, max {k(max(firsts))}.  "
              f"Peak context: median {k(statistics.median(peaks))}, max {k(max(peaks))}.  "
              f"Cost estimate: ${sum(costs):.2f} total.")
    print("(Prompt tokens are a rough estimate: characters / 4. Peak context is measured against the "
          "model's context window.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
