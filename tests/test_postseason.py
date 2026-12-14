"""Postseason (bowls and the CFP, from the 2026 postseason): categories, what a run analyzes, wording, re-runs, labels."""

from datetime import date, datetime, timedelta, timezone

from src import line_path as lp
from src import postseason as post
from src.pass_outcomes import main_timing
from src.self_improving import prompts as P
from src.self_improving import reruns as R

NOW = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)          # Sun Dec 13, 11:00 PM ET


def espn(home, away, kickoff, notes, game_type="Bowl Game"):
    team = lambda loc, mascot: {"name": f"{loc} {mascot}", "location": loc, "mascot": mascot}
    return {"home": team(*home), "away": team(*away), "kickoff": kickoff, "notes": [notes], "game_type": game_type}


def odds(gid, home, away, kickoff):
    return {"id": gid, "home_team": home, "away_team": away, "commence_time": kickoff.isoformat(), "bookmakers": []}


def test_categories_cfp_wins_over_bowl():
    assert post.category_of(["College Football Playoff Quarterfinal at the Rose Bowl Game"], "Major Bowl") == "cfp"
    assert post.category_of(["Valero Alamo Bowl"], "Bowl Game") == "bowl"
    assert post.category_of(["SEC Championship"], "Conference Championship") == "championship"
    assert post.category_of([], "STD", "Army Black Knights", "Navy Midshipmen") == "army_navy"
    assert post.category_of([], "STD") == "regular"
    assert post.cfp_round(["College Football Playoff Semifinal at the Allstate Sugar Bowl"]) == "semifinal"


def schedule():
    k = lambda h: NOW + timedelta(hours=h)
    return (
        [espn(("Tulsa", "Golden Hurricane"), ("Kennesaw State", "Owls"), k(42), "IS4S Salute to Veterans Bowl"),
         espn(("Florida Atlantic", "Owls"), ("UConn", "Huskies"), k(103), "Boca Raton Bowl"),
         espn(("BYU", "Cougars"), ("Indiana", "Hoosiers"), k(112), "College Football Playoff First Round Game", "STD"),
         espn(("Utah", "Utes"), ("Ohio", "Bobcats"), k(400), "College Football Playoff Quarterfinal at the Fiesta Bowl"),
         espn(("Toledo", "Rockets"), ("Buffalo", "Bulls"), k(1), "Some Bowl")],
        [odds("bowl1", "Tulsa Golden Hurricane", "Kennesaw State Owls", k(42)),
         odds("bowl2", "Florida Atlantic Owls", "UConn Huskies", k(103)),
         odds("cfp1", "BYU Cougars", "Indiana Hoosiers", k(112)),
         odds("cfp2", "Utah Utes", "Ohio Bobcats", k(400)),
         odds("soon", "Toledo Rockets", "Buffalo Bulls", k(1)),
         odds("reg", "Navy Midshipmen", "Army Black Knights", k(20))])


def test_a_run_takes_bowls_within_4_days_and_cfp_rounds_from_their_dates():
    sched, board = schedule()
    sel = post.select_games(board, sched, NOW, analyzed=set())
    assert [g["id"] for g in sel.games] == ["bowl1", "cfp1"]          # Dec 13: first round due, quarterfinal not yet
    assert sel.info["cfp2"].cfp_round == "quarterfinal"
    assert any("quarterfinal" in w and "Dec 20" in w for w in sel.waiting)
    assert any("within 2 hours" in w for w in sel.waiting)            # the game starting in an hour is left alone
    # A game this arm already analyzed is never analyzed again; with every CFP round open, the quarterfinal joins
    later = post.select_games(board, sched, NOW, analyzed={"bowl1"}, include_cfp_now=True)
    assert [g["id"] for g in later.games] == ["cfp1", "cfp2"]
    dates = dict(post.CFP_RUN_DATES, quarterfinal=date(2026, 12, 13))
    assert "cfp2" in [g["id"] for g in post.select_games(board, sched, NOW, set(), cfp_dates=dates).games]


def test_the_game_type_note_and_facts():
    p = post.PostseasonGame("g", "bowl", "Valero Alamo Bowl")
    note = post.game_type_note(p, NOW + timedelta(days=3), NOW)
    assert note.startswith("Game type: non-playoff bowl (Valero Alamo Bowl). This analysis runs about 3 days")
    assert "opt-outs, transfer portal, coaching changes" in note
    q = post.PostseasonGame("g", "cfp", "College Football Playoff Quarterfinal at the Rose Bowl Game", "quarterfinal")
    assert post.game_type_note(q, NOW + timedelta(days=12), NOW).startswith(
        "Game type: College Football Playoff, Quarterfinal, at the Rose Bowl Game. This analysis runs about 12 days")
    text = "x\nPOSTSEASON_FACTS\nHEAD_COACH_CHANGE: Wake Forest: yes (Clawson left)\n- OPT_OUTS: Wake 2 (A, B); Miami none found\nEND_POSTSEASON_FACTS\n"
    assert post.parse_facts(text) == {"head_coach_change": "Wake Forest: yes (Clawson left)",
                                      "opt_outs": "Wake 2 (A, B); Miami none found"}
    assert post.parse_facts("no block") == {}


def test_regular_tags_unchanged_and_postseason_wording_only_in_postseason():
    assert P.si_prompt_version("main") == "si-deep-dive-05938496"
    assert P.si_prompt_version("rerun") == "si-deep-dive-070b224a-rerun"
    assert P.si_prompt_version("main", "option_b") == "si-deep-dive-0dfe4682-optionb"
    assert P.si_prompt_version("main", "post").endswith("-post")
    assert P.si_prompt_version("main", "post+option_b").endswith("-post-optionb")
    kw = dict(away_team="A", home_team="H", week=16, season=2026, kickoff="K", odds_table="O", line_movement="M",
              data_pack="D", pack_time="t", fbs_count=138, lessons="L", case_cards="C", allow_defer=True, latest_rerun="X")
    regular = P.build_si_prompt(**kw)
    bowl = P.build_si_prompt(**kw, postseason={"note": "Game type: non-playoff bowl.", "run_timing": "about 3 days before kickoff",
                                               "fallback_text": "24 hours before kickoff", "cfp": False})
    cfp = P.build_si_prompt(**kw, postseason={"note": "Game type: CFP.", "run_timing": "about 6 days before kickoff",
                                              "fallback_text": "24 hours before kickoff", "cfp": True})
    assert "## Game Type" not in regular and "This analysis runs on Tuesday night" in regular
    assert "## Game Type\n\nGame type: non-playoff bowl." in bowl and "POSTSEASON_FACTS" in bowl
    assert "This analysis runs about 3 days before kickoff" in bowl and "Tuesday night" not in bowl
    assert "this week's opening line" not in bowl and "most recent Sunday-noon odds pull" in bowl
    assert "A re-run may be moved twice" not in bowl and "A re-run may be moved twice" in cfp
    assert bowl.index("## Game Type") < bowl.index("## Current Odds")


def test_postseason_reruns_default_to_a_day_before_and_cfp_may_move_twice(tmp_path):
    kickoff = NOW + timedelta(days=5)
    when = R.postseason_fallback(NOW, kickoff)
    assert when == (kickoff - timedelta(hours=24)).astimezone(R.EASTERN).replace(minute=0)
    d = [{"game_id": "c", "bet_type": "spread", "game": "A at H"}, {"game_id": "b", "bet_type": "total", "game": "X at Y"}]
    items, _ = R.schedule_deferrals(d, {"c": kickoff, "b": kickoff}, {}, NOW, 16, 2026, tmp_path,
                                    deferred_in="pre_20261213T2300", postseason={"c": {"cfp": True}, "b": {"cfp": False}})
    by = {i["game_id"]: i for i in items}
    assert by["c"]["max_attempts"] == 3 and by["b"]["max_attempts"] == 2
    assert by["c"]["rerun_at"] == when.isoformat()                      # no RERUN_AT given: the postseason default
    moved, _ = R.schedule_deferrals([dict(d[0])], {"c": kickoff}, {}, NOW, 16, 2026, tmp_path, attempt=2,
                                    deferred_in="rerun_x", moved_from={"c:spread": by["c"]})
    assert moved[0]["attempt"] == 2 and moved[0]["max_attempts"] == 3 and moved[0]["postseason"] == {"cfp": True}


def test_postseason_labels_are_timed_checkpoints_and_main_decisions():
    label = post.postseason_label(NOW)
    assert label == "pre_20261213T2300"
    assert lp.is_rerun_label(label) and lp.is_postseason_label(label) and not lp.is_postseason_label("rerun_20261213T2300")
    assert lp.checkpoint_name(label) == "Run Sun 11:00p"
    assert lp.checkpoint_name("rerun_20261213T2315") == "Re-run Sun 11:15p"
    assert main_timing({"standard": 1, "rerun_x": 2}) == "standard"
    assert main_timing({"pre_20261214T2300": 1, "pre_20261213T2300": 2, "rerun_x": 3}) == "pre_20261213T2300"
    assert main_timing({"rerun_x": 1}) is None
