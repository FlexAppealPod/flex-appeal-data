"""Toilet Bowl (losers bracket, loser advances) games for data/all_time_stats.json.

Only games on the Toilet Bowl path count: the games whose loser (lower score) advances
toward the Toilet Bowl final. Side consolation games inside the losers bracket (Sleeper
p = 3 / p = 5 games between teams knocked off that path, and the 2022 ESPN game between
the two teams that won their first consolation round on points) are not Toilet Bowl games.

The Toilet Bowl champion of a season is the team that LOSES the Toilet Bowl final on points
(Bylaws: the loser advances; the final's loser is the last-place "Toilet Bowl Champ").

Toilet Bowl games never count toward regular-season, championship-bracket, placement,
overall career or H2H numbers. This module only feeds career[].toilet_bowl and the
top-level toilet_bowl_champions list in all_time_stats.json. Stdlib only.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ESPN_2022_GAMES = ROOT / "data" / "sources" / "espn_2022_games.json"


def _weeks_label(weeks: list[int]) -> str:
    return str(weeks[0]) if len(weeks) == 1 else f"{weeks[0]}-{weeks[-1]}"


def sleeper_path_games(losers_bracket: list[dict]) -> list[dict]:
    """Losers-bracket entries on the Toilet Bowl path: the p = 1 final plus every earlier game
    whose Sleeper winner (the lower score, which advances) feeds a later path game."""
    lb = losers_bracket or []
    by_m = {g["m"]: g for g in lb}
    path = {g["m"] for g in lb if g.get("p") == 1}
    changed = True
    while changed:
        changed = False
        for g in lb:
            if g["m"] not in path:
                continue
            for key in ("t1_from", "t2_from"):
                src = (g.get(key) or {}).get("w")
                if src in by_m and src not in path:
                    path.add(src)
                    changed = True
            # Some seasons omit t*_from on the round after the opening round: a team that
            # Sleeper marks as the winner (advancer) of an earlier game is on the path too.
            for prev in lb:
                if prev["r"] < g["r"] and prev.get("w") is not None and prev.get("w") in (g.get("t1"), g.get("t2")):
                    if prev.get("p") is None and prev["m"] not in path:
                        path.add(prev["m"])
                        changed = True
    return [g for g in lb if g["m"] in path]


def sleeper_toilet_bowl_games(season, losers_bracket, settings, rounds, matchups_by_week, completed_through,
                              manager_of) -> list[dict]:
    """Completed Toilet Bowl path games for one Sleeper season.

    matchups_by_week: week -> list of Sleeper matchup rows (scores already override-adjusted).
    manager_of(roster_id, week) -> manager id. A round counts only when all its weeks are complete.
    """
    lb = losers_bracket or []
    out = []
    n_rounds = max([g["r"] for g in lb] or [0])
    for g in sleeper_path_games(lb):
        weeks = rounds.get(g["r"], [])
        if not weeks or max(weeks) > completed_through or g.get("t1") is None or g.get("t2") is None:
            continue
        pts = {}
        for rid in (g["t1"], g["t2"]):
            total = 0.0
            for w in weeks:
                row = next((m for m in matchups_by_week.get(w, []) if m["roster_id"] == rid), None)
                if row is None:
                    total = None
                    break
                total += float(row.get("points") or 0)
            pts[rid] = None if total is None else round(total, 2)
        if pts[g["t1"]] is None or pts[g["t2"]] is None:
            continue
        is_final = g.get("p") == 1 and g["r"] == n_rounds
        label = "Toilet Bowl Final" if is_final else f"Toilet Bowl Round {g['r']}"
        out.append({
            "season": str(season), "round": label, "round_no": g["r"], "weeks": _weeks_label(weeks),
            "n_weeks": len(weeks), "is_final": is_final,
            "a": manager_of(g["t1"], weeks[0]), "b": manager_of(g["t2"], weeks[0]),
            "a_pts": pts[g["t1"]], "b_pts": pts[g["t2"]],
        })
    return out


def espn_2022_toilet_bowl_games() -> list[dict]:
    """Completed 2022 Toilet Bowl path games from the processed ESPN consolation ladder.

    2022 had two 2-week consolation rounds (Weeks 14-15, 16-17) among the four teams that
    missed the playoffs. Loser advances: the Round 2 game between the two teams that lost
    Round 1 on points is the Toilet Bowl final; the other Round 2 game is side consolation.
    Scores are ESPN matchup totals, the same figures used for 2022 playoff games.
    """
    if not ESPN_2022_GAMES.exists():
        return []
    sd = json.loads(ESPN_2022_GAMES.read_text())
    games = [g for g in sd.get("excluded_consolation_games", []) if g.get("tier") == "LOSERS_CONSOLATION_LADDER"]
    if not games:
        return []
    periods = sorted({g["weeks"] for g in games}, key=lambda s: int(s.split("-")[0]))
    r1 = [g for g in games if g["weeks"] == periods[0]]
    later = [g for g in games if g["weeks"] != periods[0]]
    r1_losers = {g["a"] if g["a_pts"] < g["b_pts"] else g["b"] for g in r1}
    out = []
    for g in r1:
        out.append({"season": "2022", "round": "Toilet Bowl Round 1", "round_no": 1, "weeks": g["weeks"],
                    "n_weeks": 2, "is_final": False, "a": g["a"], "b": g["b"],
                    "a_pts": round(g["a_pts"], 2), "b_pts": round(g["b_pts"], 2)})
    for i, weeks in enumerate(periods[1:], start=2):
        for g in [x for x in later if x["weeks"] == weeks]:
            if g["a"] in r1_losers and g["b"] in r1_losers:
                final = i == len(periods)
                out.append({"season": "2022", "round": "Toilet Bowl Final" if final else f"Toilet Bowl Round {i}",
                            "round_no": i, "weeks": g["weeks"], "n_weeks": 2, "is_final": final,
                            "a": g["a"], "b": g["b"], "a_pts": round(g["a_pts"], 2), "b_pts": round(g["b_pts"], 2)})
    return out
