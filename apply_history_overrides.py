#!/usr/bin/env python3
"""Merge manual rulings into data/history.json.

build_site_data.py writes Sleeper seasons (2023+) and ESPN 2022 record-list games; run this right after it:

    python3 build_site_data.py && python3 apply_history_overrides.py

1. data/sources/champions_manual.json: keeps the champions schema (season / champion /
   runner_up) and adds co_champions, note and platform.
3. data/sources/display_names.json: Legacy Manager display names (Deion, Jake F, Jared,
   Mike, Anup, Matt F) for every owner/opponent/champion field, and manual co-championships
   counted in career championships. Current managers keep their full names here (the site's
   team pages match history.json to teams.json owners by full name).
2. data/sources/score_overrides.json: official standings totals for weeks where Sleeper's
   matchup data under-counts (2024 Week 7). Rebuilds all_time_high_scores,
   all_time_low_scores, biggest_blowouts and closest_games from the Sleeper history
   team_games.csv with those totals, plus ESPN 2022 (data/sources/espn_2022_games.json)
   and 2026 entries from season_records.json, leaving out consolation
   games (records = regular season + winners bracket incl. 3rd/5th-place games; see
   record_phases.py). Each list entry gets playoff true/false (* = playoff game) and
   moves the
   career H2H W/L for any game whose winner flips. build_site_data.py rewrites
   history.json from scratch every run; the "score_overrides_applied" key marks a file
   that is already patched, so this stays idempotent. finalize_record_lists always
   re-merges 2022 and re-applies playoff flags so a skipped rebuild still keeps them.
4. data/sources/owner_overrides.json: Sleeper (and so the Sleeper history CSVs) credits a roster
   to its CURRENT owner. "season_owners" (whole season, e.g. 2024 roster 11 = Aaron, not Matt
   Atkinson) moves that season's career line (seasons, H2H W/L, PF, playoffs, titles, from
   manager_seasons.csv) to the true owner. "overrides" (mid-season splits, e.g. 2024 roster 2:
   Mike Weeks 1-6, Matt Z from Week 7) moves only the listed regular-season weeks' H2H W/L and PF
   (team_games.csv) and adds the season to the incoming manager; playoffs / finish / titles stay
   with the owner at season end. Both rename owner/opponent in the extremes lists for the affected
   season / weeks. "season_owner_fixes_applied" lists applied fixes so career moves happen once.
Stdlib only.
"""
import csv
import json
import os
from pathlib import Path

import record_phases as RP

ROOT = Path(__file__).resolve().parent
HISTORY = ROOT / "data" / "history.json"
MANUAL = ROOT / "data" / "sources" / "champions_manual.json"
SCORE_OVERRIDES = ROOT / "data" / "sources" / "score_overrides.json"
DISPLAY_NAMES = ROOT / "data" / "sources" / "display_names.json"
OWNER_OVERRIDES = ROOT / "data" / "sources" / "owner_overrides.json"
SEASON_RECORDS = ROOT / "data" / "season_records.json"
_PORTABLE_HISTORY = ROOT / "data" / "sources" / "sleeper_history"
SLEEPER_HISTORY = (
    Path(os.environ["FLEX_HISTORY_DIR"])
    if os.environ.get("FLEX_HISTORY_DIR")
    else (_PORTABLE_HISTORY if _PORTABLE_HISTORY.exists() else Path("/workspace/flex-appeal/sleeper/history"))
)
LIST_LEN = {"all_time_high_scores": 15, "all_time_low_scores": 10, "biggest_blowouts": 15, "closest_games": 15}


def season_2026_record_entries() -> dict[str, list]:
    """2026 pool for all-time lists, from season_records.json.

    Do not take 2026 rows from the already-trimmed all-time lists: a pre-override
    Sleeper score (e.g. 2024 Week 7) can crowd a real 2026 entry off the first
    cut, and it would never come back. Season top-10 lists are enough to fill
    all-time top 10/15 for 2026.
    """
    empty = {k: [] for k in LIST_LEN}
    if not SEASON_RECORDS.exists():
        return empty
    sr = json.loads(SEASON_RECORDS.read_text())
    score = lambda h: RP.record_score_entry(  # noqa: E731
        2026, h["week"], h["owner"], h["points"], h["opponent"], h.get("playoff", False),
    )
    game = lambda h: RP.record_game_entry(  # noqa: E731
        2026, h["week"], h["owner"], h["points"], h["opponent"], h["opponent_points"], h["margin"],
        h.get("playoff", False),
    )
    return {
        "all_time_high_scores": [score(h) for h in sr.get("high_scores", [])],
        "all_time_low_scores": [score(h) for h in sr.get("low_scores", [])],
        "biggest_blowouts": [game(h) for h in sr.get("blowouts", [])],
        "closest_games": [game(h) for h in sr.get("closest_games", [])],
    }


def apply_score_overrides(hist: dict) -> None:
    tg_path = SLEEPER_HISTORY / "team_games.csv"
    if not SCORE_OVERRIDES.exists() or not tg_path.exists():
        return
    if hist.get("score_overrides_applied"):
        print("history.json score overrides already applied")
        return
    ovs = json.loads(SCORE_OVERRIDES.read_text())["overrides"]
    rows = list(csv.DictReader(tg_path.open(newline="", encoding="utf-8")))
    games = []
    for r in rows:
        g = {"season": int(r["season"]), "week": int(r["week"]), "playoff": r["playoff_week"] != "0", "mid": r["matchup_id"],
             "owner": r["manager"], "points": float(r["points"]), "opponent": r["opponent"], "opponent_points": float(r["opp_points"])}
        g["orig_win"] = g["points"] > g["opponent_points"]
        games.append(g)
    applied = []
    for o in ovs:
        hit = False
        for g in games:
            if (g["season"], g["week"], g["mid"]) != (int(o["season"]), int(o["week"]), str(o["matchup_id"])):
                continue
            if abs(g["points"] - o["matchup_points"]) < 0.005:
                g["points"], hit = o["official_points"], True
            elif abs(g["opponent_points"] - o["matchup_points"]) < 0.005:
                g["opponent_points"] = o["official_points"]
        if hit:
            applied.append(f"{o['season']} wk{o['week']} matchup {o['matchup_id']}: {o['matchup_points']} -> {o['official_points']}")
    if not applied:
        return
    for g in games:
        g["margin"] = round(abs(g["points"] - g["opponent_points"]), 2)
    # 2026 comes from season_records.json (full season lists), not the already-trimmed all-time lists.
    keep26 = season_2026_record_entries()
    # After dropping consolation games, playoff_week != 0 is a winners-bracket game (incl. 3rd/5th-place).
    team = lambda g: RP.record_score_entry(g["season"], g["week"], g["owner"], g["points"], g["opponent"], g["playoff"])  # noqa: E731
    pair = lambda g: RP.record_game_entry(g["season"], g["week"], g["owner"], g["points"], g["opponent"], g["opponent_points"], g["margin"], g["playoff"])  # noqa: E731
    consolation = RP.history_consolation_games(SLEEPER_HISTORY)
    rec_games = [g for g in games if (g["season"], g["week"], str(g["mid"])) not in consolation]  # no consolation games in records
    winners = [g for g in rec_games if g["points"] > g["opponent_points"]]
    espn_scores, espn_games = RP.espn_2022_record_scores(), RP.espn_2022_record_games()
    new = {
        "all_time_high_scores": sorted([team(g) for g in rec_games] + keep26["all_time_high_scores"] + espn_scores, key=lambda e: e["points"], reverse=True),
        "all_time_low_scores": sorted([team(g) for g in rec_games] + keep26["all_time_low_scores"] + espn_scores, key=lambda e: e["points"]),
        "biggest_blowouts": sorted([pair(g) for g in winners] + keep26["biggest_blowouts"] + espn_games, key=lambda e: e["margin"], reverse=True),
        "closest_games": sorted([pair(g) for g in winners] + keep26["closest_games"] + espn_games, key=lambda e: e["margin"]),
    }
    for k, n in LIST_LEN.items():
        hist[k] = new[k][:n]
    hist["records_note"] = RP.RECORDS_NOTE
    # career H2H (regular season) for flipped results
    career = {c["owner"]: c for c in hist.get("career", [])}
    for g in games:
        if g["playoff"] or (g["points"] > g["opponent_points"]) == g["orig_win"]:
            continue
        c = career.get(g["owner"])
        if c:
            d = 1 if g["points"] > g["opponent_points"] else -1
            c["wins"] += d
            c["losses"] -= d
            c["win_pct"] = round(c["wins"] / (c["wins"] + c["losses"]), 2) if c["wins"] + c["losses"] else 0.0
            applied.append(f"career {g['owner']}: {'+1 W' if d > 0 else '+1 L'} ({g['season']} wk{g['week']})")
    hist["score_overrides_applied"] = applied
    print("history.json score overrides:", applied)


def _owner_fix_list() -> list[dict]:
    """owner_overrides.json -> uniform list of history.json owner fixes.

    season_owners: whole season to the true owner (seasons, H2H, PF, playoffs, titles all move).
    overrides: mid-season splits; only the listed weeks move (H2H W/L and PF for those regular-season
    weeks, plus that week range's extremes entries). The season itself also counts for the incoming
    manager. Playoffs / finish / titles stay with the roster's owner at season end (handover_to).
    """
    if not OWNER_OVERRIDES.exists():
        return []
    d = json.loads(OWNER_OVERRIDES.read_text())
    legacy = json.loads(DISPLAY_NAMES.read_text()).get("legacy_owners", {}) if DISPLAY_NAMES.exists() else {}
    out = []
    for o in d.get("season_owners", []):
        out.append({"key": f"{o['season']} roster {o['roster_id']} whole season", "season": int(o["season"]), "roster_id": int(o["roster_id"]),
                    "weeks": None, "user_id": o["sleeper_user_id"],
                    "new": o.get("display_name") or legacy.get(o["manager"]) or o.get("full_name") or o["manager"]})
    for o in d.get("overrides", []):
        out.append({"key": f"{o['season']} roster {o['roster_id']} weeks {o['weeks'][0]}-{o['weeks'][1]}", "season": int(o["season"]),
                    "roster_id": int(o["roster_id"]), "weeks": (int(o["weeks"][0]), int(o["weeks"][1])), "user_id": o.get("sleeper_user_id"),
                    "new": o.get("display_name") or legacy.get(o["manager"]) or o["manager"]})
    return out


def apply_season_owner_fixes(hist: dict) -> None:
    """Owner fixes (owner_overrides.json season_owners + mid-season overrides) for history.json.

    The Sleeper history CSVs credit every roster to its CURRENT owner. Runs after apply_display_names, so
    Legacy Manager rows already carry their display names (e.g. "Mike"). Each fix is applied once
    (hist["season_owner_fixes_applied"] lists the applied keys); name changes in lists are idempotent.
    """
    ms_path = SLEEPER_HISTORY / "manager_seasons.csv"
    tg_path = SLEEPER_HISTORY / "team_games.csv"
    fixes = _owner_fix_list()
    if not fixes or not ms_path.exists():
        return
    ms_rows = list(csv.DictReader(ms_path.open(newline="", encoding="utf-8")))
    tg_rows = list(csv.DictReader(tg_path.open(newline="", encoding="utf-8"))) if tg_path.exists() else []
    done = list(hist.get("season_owner_fixes_applied") or [])
    done_keys = {x.split(":")[0] for x in done}
    applied = []
    for o in fixes:
        season = o["season"]
        row = next((r for r in ms_rows if int(r["season"]) == season and int(r["roster_id"]) == o["roster_id"]), None)
        if row is None:
            continue
        old, new = row["manager"], o["new"]  # old = name the Sleeper history credits (roster owner now)
        if old == new or (o["weeks"] is None and row.get("user_id") == o["user_id"]):
            continue
        in_range = (lambda wk: True) if o["weeks"] is None else (lambda wk, a=o["weeks"][0], b=o["weeks"][1]: a <= wk <= b)
        for k in LIST_LEN:
            for e in hist.get(k, []):
                if int(e.get("season", 0)) == season and in_range(int(e.get("week", 0))):
                    for f in ("owner", "opponent"):
                        if e.get(f) == old:
                            e[f] = new
        if o["weeks"] is None:
            for c in hist.get("champions", []):
                if int(c.get("season", 0)) == season:
                    for f in ("champion", "runner_up"):
                        if c.get(f) == old:
                            c[f] = new
        if o["key"] in done_keys:
            continue
        if o["weeks"] is None:
            w, l_ = (int(x) for x in row["h2h_reg_record"].split("-")[:2])
            pf, playoff, champ, seasons_mv = float(row["pf_settings"]), int(row["playoff"] or 0), int(row["champion"] or 0), 1
            moves = [(old, -1), (new, 1)]
        else:
            # regular-season games of this roster in the week range (team_games.csv; owner = Sleeper owner now)
            gs = [g for g in tg_rows if int(g["season"]) == season and g["manager"] == old and g["playoff_week"] == "0"
                  and in_range(int(g["week"]))]
            if not gs:
                continue
            sov = json.loads(SCORE_OVERRIDES.read_text())["overrides"] if SCORE_OVERRIDES.exists() else []

            def official(g, pts):  # official standings total where score_overrides.json has one for this game
                for x in sov:
                    if (int(x["season"]), int(x["week"]), str(x["matchup_id"])) == (season, int(g["week"]), g["matchup_id"]) \
                            and abs(pts - x["matchup_points"]) < 0.005:
                        return x["official_points"]
                return pts
            pts = [(official(g, float(g["points"])), official(g, float(g["opp_points"]))) for g in gs]
            w = sum(a > b for a, b in pts)
            l_ = sum(a < b for a, b in pts)
            pf, playoff, champ, seasons_mv = round(sum(a for a, _ in pts), 2), 0, 0, 1
            moves = [(old, -1), (new, 1)]
        career = {c["owner"]: c for c in hist.get("career", [])}
        if new not in career:
            career[new] = {"owner": new, "seasons": 0, "wins": 0, "losses": 0, "win_pct": 0.0, "total_pf": 0.0,
                           "championships": 0, "playoff_appearances": 0}
            hist.setdefault("career", []).append(career[new])
        for name_, sign in moves:
            c = career.get(name_)
            if not c:
                continue
            if o["weeks"] is None or sign > 0:  # a split season still counts for the outgoing (end-of-season) owner
                c["seasons"] += sign * seasons_mv
            c["wins"] += sign * w
            c["losses"] += sign * l_
            c["total_pf"] = round(c["total_pf"] + sign * pf, 2)
            c["playoff_appearances"] += sign * playoff
            c["championships"] += sign * champ
            c["win_pct"] = round(c["wins"] / (c["wins"] + c["losses"]), 2) if c["wins"] + c["losses"] else 0.0
        label = "whole season" if o["weeks"] is None else f"Weeks {o['weeks'][0]}-{o['weeks'][1]}"
        applied.append(f"{o['key']}: {old} -> {new} ({label}: {w}-{l_} H2H, PF {pf:.2f}, playoffs {playoff})")
    if applied:
        hist["career"].sort(key=lambda r: (-r["total_pf"], -r["wins"], r["owner"]))
        hist["season_owner_fixes_applied"] = done + applied
        print("history.json owner fixes:", applied)
    else:
        print("history.json owner fixes already applied" if done else "history.json owner fixes: none")


def apply_display_names(hist: dict) -> None:
    """Legacy Manager display names (data/sources/display_names.json -> history_json_aliases).

    Renames owner / opponent / champion / runner_up / co_champions everywhere in history.json and
    makes sure career championships count manual co-championships (2022). Idempotent.
    """
    if not DISPLAY_NAMES.exists():
        return
    alias = json.loads(DISPLAY_NAMES.read_text()).get("history_json_aliases", {}).get("names", {})
    ren = lambda n: alias.get(n, n) if isinstance(n, str) else n  # noqa: E731
    for k in ("career", "all_time_high_scores", "all_time_low_scores", "biggest_blowouts", "closest_games"):
        for e in hist.get(k, []):
            for f in ("owner", "opponent"):
                if f in e:
                    e[f] = ren(e[f])
    for c in hist.get("champions", []):
        c["champion"], c["runner_up"] = ren(c.get("champion")), ren(c.get("runner_up"))
        if c.get("co_champions"):
            c["co_champions"] = [ren(n) for n in c["co_champions"]]
    if hist.get("score_overrides_applied"):
        out = []
        for line in hist["score_overrides_applied"]:
            for old, new in alias.items():
                line = line.replace(f"career {old}:", f"career {new}:")
            out.append(line)
        hist["score_overrides_applied"] = out
    for row in hist.get("career", []):
        titles = sum(1 for c in hist.get("champions", []) if row["owner"] == c.get("champion") or row["owner"] in (c.get("co_champions") or []))
        if titles > row.get("championships", 0):
            row["championships"] = titles


def finalize_record_lists(hist: dict) -> None:
    """Re-merge ESPN 2022 and ensure playoff flags / records_note. Idempotent.

    apply_score_overrides already does this when it rebuilds the lists; this still
    runs after a skipped rebuild (score_overrides_applied already set) so Tuesday
    output stays complete. Existing 2022 rows are replaced from source; other
    seasons are kept and annotated.
    """
    scores, games = RP.espn_2022_record_scores(), RP.espn_2022_record_games()
    keep26 = season_2026_record_entries()
    extra = {
        "all_time_high_scores": (scores, "points", True),
        "all_time_low_scores": (scores, "points", False),
        "biggest_blowouts": (games, "margin", True),
        "closest_games": (games, "margin", False),
    }
    for k, n in LIST_LEN.items():
        added, sort_key, reverse = extra[k]
        # 2022 and 2026 are replaced from source so a skipped/partial rebuild cannot drop them
        rest = [RP.annotate_playoff(e) for e in hist.get(k, []) if int(e.get("season", 0)) not in (2022, 2026)]
        hist[k] = sorted(rest + keep26[k] + added, key=lambda e: e[sort_key], reverse=reverse)[:n]
    hist["records_note"] = RP.RECORDS_NOTE


def main() -> None:
    hist = json.loads(HISTORY.read_text())
    manual = json.loads(MANUAL.read_text())["seasons"]
    champs = [c for c in hist.get("champions", []) if str(c.get("season")) not in manual]
    for season, m in manual.items():
        entry = {"season": int(season), "champion": m["champion"], "runner_up": m["runner_up"]}
        for k in ("co_champions", "note", "platform"):
            if k in m:
                entry[k] = m[k]
        champs.append(entry)
    hist["champions"] = sorted(champs, key=lambda c: int(c["season"]))
    apply_score_overrides(hist)
    apply_display_names(hist)
    apply_season_owner_fixes(hist)  # after display names: Legacy Manager rows already use them (e.g. "Mike")
    finalize_record_lists(hist)  # 2022 + playoff flags survive a skipped score-override rebuild
    HISTORY.write_text(json.dumps(hist, indent=2, ensure_ascii=False) + "\n")
    print("history.json champions:", [(c["season"], c["champion"]) for c in hist["champions"]])


if __name__ == "__main__":
    main()
