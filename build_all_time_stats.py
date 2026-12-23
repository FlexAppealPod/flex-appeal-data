#!/usr/bin/env python3
"""Build data/all_time_stats.json: all-time Flex Appeal FFL stats, 2022 (ESPN) to date (Sleeper).

Run from /workspace/flex-appeal-data AFTER build_h2h.py (it reuses the manager registry,
ids, display names and title games from data/h2h_all_time.json):

    python3 build_h2h.py && python3 build_all_time_stats.py

Rules
- Keyed by manager (same ids / names / Legacy Managers label as build_h2h.py), incl. the
  mid-season owner overrides in data/sources/owner_overrides.json (2024 roster 2:
  Mike Weeks 1-6, Matt Z from Week 7) and its whole-season "season_owners" fixes
  (2024 roster 11: Aaron, not Matt A), applied via build_h2h.apply_season_owners.
- Weekly scores are Sleeper matchup points, except the official standings totals listed in
  data/sources/score_overrides.json (2024 Week 7 trade reversals, 2025 Week 5 Zay Flowers), applied via
  build_h2h.apply_score_overrides so every build reconciles with the standings.
- 2022 comes from data/sources/espn_2022_games.json (processed ESPN data; raw dumps are
  never committed). ESPN 2022 had no median game. 2022 starter TDs / yards / player
  starts come from data/sources/espn_2022_starters.json (processed ESPN box scores; each
  team-week's starter points sum to its weekly score). D/ST TDs are not counted, like
  Sleeper 2023 team DEF.
- Regular-season record = H2H + weekly median where the league used it (2024+ on Sleeper:
  league_average_match = 1 and the standings count it; 2023 had the flag but its standings
  are H2H only). A median win = beating the median of all scores that week.
- PF / PA / PPG / all-play = regular season only. Playoff results come from the H2H game
  list (a two-week round is one game on combined score).
- Records (single-week highs/lows, blowouts, closest games, best individual starts,
  manager-season high_week / low_week, career_high / career_low) count regular-season
  games and real playoff-bracket games only: every winners-bracket game incl. the
  placement games inside it (3rd-place, 5th-place, 5th-place semifinal). Consolation
  games (losers bracket / toilet bowl, non-bracket playoff-week pairings) are excluded
  (record_phases.py, shared with build_site_data.py / apply_history_overrides.py).
- career[].games_played = regular-season head-to-head games played (the weekly median
  result is not a game); career[].playoff_games = championship-bracket games (Wild Card /
  Quarterfinal, Semifinal, Championship; a two-week round is one game). 3rd-7th place
  placement games are NOT in official playoff records; they live in career[].placement.
- Official playoff records (playoffs, playoff_record, playoff_games, playoff_record_str,
  playoffs.high_week / low_week / best_game / worst_game, manager_seasons[].playoff_record)
  count championship-bracket games only. career[].placement covers 3rd-7th place placement
  games (3rd-place, 5th-place, 5th-place semifinal; never toilet bowl) plus 3rd-place finishes.
  career[].games is kept as an alias of games_played.
- career[].regular / career[].playoffs: structured regular-season vs playoff split (top-level
  career fields kept for backward compatibility). Playoff W-L / games count a two-week round
  once; playoff PF/PA are the round totals and playoffs.ppg / pa_pg are per playoff WEEK played
  (meta.career_split).
- Starter TDs / yards reuse build_team_stats.py (starters only, weeks started, regular
  season only). Scoring differs by season (see meta.scoring_by_season), so compare
  per-game numbers and read cross-season records with that in mind.
- Partial seasons (in-progress season, or a mid-season owner change) are shown but are
  not eligible for season records or best/worst seasons.

Stdlib only. Standalone (does not import build_site_data.py).
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

import build_h2h as H
import record_phases as RP
import toilet_bowl as TB
from build_team_stats import _resolve_path, td_breakdown, yard_breakdown

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data" / "all_time_stats.json"
H2H_FILE = ROOT / "data" / "h2h_all_time.json"
TEAMS_FILE = ROOT / "data" / "teams.json"
CACHE = _resolve_path("FLEX_ALLTIME_CACHE", "/workspace/flex-alltime-cache", "alltime")  # Sleeper responses for completed seasons; not committed
PLAYERS_CACHE = _resolve_path("FLEX_PLAYERS_CACHE", "/workspace/players_nfl.json", "players_nfl.json")  # shared with build_team_stats.py; not committed
TOP = 10

SCORING_NOTES = {
    "2022": {"platform": "ESPN", "ppr": 0.5, "idp": False, "median": False,
             "lineup": "QB, 2 RB, 2 WR, TE, FLEX, D/ST, K"},
}


def fetch(path: str, cacheable: bool):
    """Sleeper GET with a local cache. Completed seasons read the cache first."""
    local = CACHE / (path.replace("/", "_") + ".json")
    if cacheable and local.exists():
        return json.loads(local.read_text())
    data = H.get_json(path)
    if data is not None:
        CACHE.mkdir(parents=True, exist_ok=True)
        local.write_text(json.dumps(data))
        return data
    return json.loads(local.read_text()) if local.exists() else None


def rec():
    return {"w": 0, "l": 0, "t": 0}


def add(r, res):
    r[res] += 1


def pct(r):
    g = r["w"] + r["l"] + r["t"]
    return round((r["w"] + 0.5 * r["t"]) / g, 3) if g else None


def fmt(r):
    return f"{r['w']}-{r['l']}" + (f"-{r['t']}" if r["t"] else "")


def res_of(a, b):
    return "w" if a > b else ("l" if a < b else "t")


def r2(x):
    return round(x + 0.0, 2)


def main() -> None:
    h2h = json.loads(H2H_FILE.read_text())
    reg = {m["id"]: m for m in h2h["managers"]}
    uid2id = {m["sleeper_user_id"]: m["id"] for m in h2h["managers"] if m.get("sleeper_user_id")}
    handle_full = {t["sleeper_handle"].lower(): t["owner"] for t in json.loads(TEAMS_FILE.read_text())} if TEAMS_FILE.exists() else {}
    overrides = json.loads(H.OVERRIDES_FILE.read_text())["overrides"] if H.OVERRIDES_FILE.exists() else []
    score_overrides = H.load_score_overrides()
    score_fixes: list[str] = []
    cent_fixes: list[str] = []
    name = lambda i: reg[i]["name"] if i in reg else i  # noqa: E731
    state = H.get_json("state/nfl") or {}

    rows: dict[tuple, dict] = {}      # (season, manager) -> season row
    week_scores: list[dict] = []      # every real weekly score
    week_games: list[dict] = []       # every real weekly pairing
    player_starts: list[dict] = []
    excluded = Counter()              # consolation entries kept out of the record lists
    placement_weeks: set[tuple[str, int, str]] = set()  # (season, week, manager) played a 3rd-7th place placement game
    starter_checks = 0
    scoring_by_season: list[dict] = []
    checks: list[str] = []
    problems: list[str] = []
    through = None

    def row(season, mid, platform):
        k = (season, mid)
        if k not in rows:
            rows[k] = {"season": season, "manager": mid, "name": name(mid), "platform": platform,
                       "weeks_managed": None, "partial": False, "in_progress": False,
                       "games": 0, "h2h": rec(), "median": None, "record": rec(),
                       "pf": 0.0, "pa": 0.0, "all_play": rec(),
                       "high_week": None, "low_week": None,
                       "starter_tds": None, "starter_yards": None, "td_breakdown": None,
                       "playoffs": False, "finish": None, "playoff_record": rec(), "sleeper_standings": None,
                       "record_note": None}
        return rows[k]

    def note_week(r, season, week, pts, opp_id, opp_pts, phase):
        if not RP.counts_for_records(phase):
            excluded["team_scores"] += 1
            return  # consolation games never count for records
        e = {"season": season, "week": week, "manager": r["manager"], "name": r["name"], "points": r2(pts),
             "opponent": opp_id, "opponent_name": name(opp_id), "opponent_points": r2(opp_pts), "phase": phase}
        week_scores.append(e)
        if r["high_week"] is None or pts > r["high_week"]["points"]:
            r["high_week"] = {"week": week, "points": r2(pts), "opponent": name(opp_id), "phase": phase}
        if r["low_week"] is None or pts < r["low_week"]["points"]:
            r["low_week"] = {"week": week, "points": r2(pts), "opponent": name(opp_id), "phase": phase}

    # ---------------- 2022 (ESPN, processed source) ----------------
    for src in sorted(H.SOURCES.glob("espn_*_games.json")):
        sd = json.loads(src.read_text())
        season = sd["season_format"]["season"]
        n = SCORING_NOTES.get(season, {})
        scoring_by_season.append({"season": season, "platform": "ESPN", "ppr": n.get("ppr"), "idp": n.get("idp", False),
                                  "median_game": False, "lineup": sd.get("lineup") or n.get("lineup"),
                                  "teams": sd["season_format"]["teams"], "regular_weeks": sd["season_format"]["regular_weeks"],
                                  "scoring": sd["season_format"].get("scoring")})
        reg_last = int(sd["season_format"]["regular_weeks"].split("-")[1])
        tier_phase = RP.ESPN_TIER_PHASE
        for p in sd["weekly_pairs"]:  # ESPN WINNERS_CONSOLATION_LADDER = the 3rd-place game
            if p["tier"] == "WINNERS_CONSOLATION_LADDER":
                placement_weeks |= {(str(season), int(p["week"]), p["a"]), (str(season), int(p["week"]), p["b"])}
        by_week = defaultdict(list)
        for p in sd["weekly_pairs"]:
            phase = tier_phase.get(p["tier"], "consolation")
            ra, rb = row(season, p["a"], "ESPN"), row(season, p["b"], "ESPN")
            note_week(ra, season, p["week"], p["a_pts"], p["b"], p["b_pts"], phase)
            note_week(rb, season, p["week"], p["b_pts"], p["a"], p["a_pts"], phase)
            if RP.counts_for_records(phase):
                week_games.append({"season": season, "week": p["week"], "phase": phase, "a": p["a"], "b": p["b"],
                                   "a_pts": p["a_pts"], "b_pts": p["b_pts"]})
            else:
                excluded["games"] += 1
            if p["week"] <= reg_last:
                for r, me, op in ((ra, p["a_pts"], p["b_pts"]), (rb, p["b_pts"], p["a_pts"])):
                    r["games"] += 1; r["pf"] += me; r["pa"] += op
                    add(r["h2h"], res_of(me, op)); add(r["record"], res_of(me, op))
                by_week[p["week"]] += [(p["a"], p["a_pts"]), (p["b"], p["b_pts"])]
        for w, sc in by_week.items():
            for mid, pts in sc:
                for mid2, pts2 in sc:
                    if mid2 != mid:
                        add(rows[(season, mid)]["all_play"], res_of(pts, pts2))
        # starter lines (processed box scores): TDs / yards (regular season) and player starts (every real game)
        starters_src = src.with_name(src.name.replace("_games.json", "_starters.json"))
        if starters_src.exists():
            wk_phase = {}
            for p in sd["weekly_pairs"]:
                ph = tier_phase.get(p["tier"], "consolation")
                wk_phase[(p["week"], p["a"])] = wk_phase[(p["week"], p["b"])] = ph
            tw_list = json.loads(starters_src.read_text())["team_weeks"]
            for tw in tw_list:
                w, mid = tw["week"], tw["manager"]
                r = rows[(season, mid)]
                phase = wk_phase.get((w, mid))
                if phase is None:
                    continue  # no real game that week
                for x in tw["starters"] if RP.counts_for_records(phase) else []:
                    player_starts.append({"season": season, "week": w, "manager": mid, "name": r["name"], "player": x["player"],
                                          "position": x["pos"], "points": x["pts"], "phase": phase})
                if w <= reg_last:
                    if r["starter_tds"] is None:
                        r["starter_tds"], r["starter_yards"] = 0, 0
                        r["td_breakdown"] = Counter({"pass": 0, "rush": 0, "rec": 0, "idp": 0, "return": 0})
                    for x in tw["starters"]:
                        t = x.get("td") or {}
                        r["td_breakdown"].update(t)
                        r["starter_tds"] += sum(t.values())
                        r["starter_yards"] += sum((x.get("yds") or {}).values())
            for p in sd["weekly_pairs"]:  # starter points must reconcile with the weekly scores
                for side in ("a", "b"):
                    tw = next((t for t in tw_list if t["week"] == p["week"] and t["manager"] == p[side]), None)
                    ok = tw is not None and abs(sum(x["pts"] for x in tw["starters"]) - p[f"{side}_pts"]) < 0.01
                    if not ok:
                        problems.append(f"{season} wk{p['week']} {p[side]}: starter points do not sum to {p[side + '_pts']}")
                    else:
                        starter_checks += 1
            checks.append(f"{season}: starter points reconcile with the weekly score for {starter_checks} team-games")
        for t in sd["teams"]:  # sanity vs ESPN standings
            r = rows[(season, t["manager"])]
            ok = (r["h2h"]["w"], r["h2h"]["l"]) == (t["wins"], t["losses"]) and abs(r["pf"] - t["points_for"]) < 0.01 and abs(r["pa"] - t["points_against"]) < 0.01
            (checks if ok else problems).append(f"{season} {t['manager']}: {fmt(r['h2h'])} PF {r2(r['pf'])} PA {r2(r['pa'])} vs ESPN {t['wins']}-{t['losses']} PF {t['points_for']} PA {t['points_against']}")

    # ---------------- Sleeper seasons ----------------
    leagues = H.discover_leagues()
    players = json.loads(PLAYERS_CACHE.read_text()) if PLAYERS_CACHE.exists() else (H.get_json("players/nfl") or {})
    for season, lid in leagues.items():
        lg = fetch(f"league/{lid}", False)
        complete = lg.get("status") == "complete"
        s = lg["settings"]
        users = fetch(f"league/{lid}/users", complete) or []
        rosters = H.apply_season_owners(season, fetch(f"league/{lid}/rosters", complete) or [], users)  # whole-season owner fixes
        wb = fetch(f"league/{lid}/winners_bracket", complete) or []
        rid2uid = {r["roster_id"]: r.get("owner_id") for r in rosters}
        last_leg = int(s.get("last_scored_leg") or 0)
        if not complete and str(state.get("season")) == season:
            last_leg = min(last_leg, max(int(state.get("week") or 1) - 1, 0))
        pstart = int(s.get("playoff_week_start") or 15)
        n_rounds = max([g["r"] for g in wb] or [0])
        rounds = H.playoff_rounds(s, n_rounds)
        # Median game: on only if Sleeper's standings actually count it (2023 has the flag set
        # but its standings are H2H only: 13 results for 13 weeks).
        done_reg = len([w for w in range(1, pstart) if w <= last_leg])
        st_games = max(((r.get("settings") or {}).get("wins", 0) + (r.get("settings") or {}).get("losses", 0)
                        + (r.get("settings") or {}).get("ties", 0)) for r in rosters) if rosters else 0
        median_on = int(s.get("league_average_match") or 0) == 1 and st_games > done_reg
        pos = lg.get("roster_positions") or []
        sc = lg.get("scoring_settings") or {}
        scoring_by_season.append({"season": season, "platform": "Sleeper", "ppr": sc.get("rec"),
                                  "idp": any(p.startswith("IDP") or p in ("DL", "LB", "DB") for p in pos),
                                  "median_game": median_on,
                                  "lineup": ", ".join(p for p in pos if p != "BN"),
                                  "teams": int(s.get("num_teams") or len(rosters)),
                                  "regular_weeks": f"1-{pstart - 1}", "status": lg.get("status"),
                                  "completed_through_week": last_leg})
        through = {"season": season, "week": last_leg}
        max_week = min(last_leg, 17)
        in_wb = RP.winners_bracket_by_week(s, wb)  # week -> roster ids in a winners-bracket game that week

        def mgr(rid, week):
            for o in overrides:
                if o["season"] == season and o["roster_id"] == rid and o["weeks"][0] <= week <= o["weeks"][1]:
                    return o["manager"]
            uid = rid2uid.get(rid)
            if uid in uid2id:
                return uid2id[uid]
            return H.slug(H.UNOWNED_LABELS.get((season, rid), f"roster {season}-{rid}"))

        # Placement games inside the winners bracket (3rd/5th-place games, 5th-place semifinal), same
        # labels as build_h2h. Their weeks are kept out of playoffs.high_week / low_week.
        for g in wb:
            prior_losers = {x.get("l") for x in wb if x["r"] < g["r"] and x.get("l")}
            is_placement = g.get("p") in (3, 5) or (
                g.get("p") is None and g.get("t1") in prior_losers and g.get("t2") in prior_losers)
            if is_placement:
                for w in rounds.get(g["r"], []):
                    for rid in (g.get("t1"), g.get("t2")):
                        if rid:
                            placement_weeks.add((str(season), w, mgr(rid, w)))


        roster_pf = defaultdict(float)
        roster_pa = defaultdict(float)
        roster_rec = defaultdict(rec)
        for w in range(1, max_week + 1):
            ms = fetch(f"league/{lid}/matchups/{w}", complete) or []
            score_fixes.extend(H.apply_score_overrides(season, w, ms, problems, score_overrides))
            regular = w < pstart
            stats = fetch(f"stats/nfl/regular/{season}/{w}", complete) if regular else None
            pairs = defaultdict(list)
            for m in ms:
                if m.get("matchup_id") is not None:
                    pairs[m["matchup_id"]].append(m)
            wk_scores = [m["points"] or 0 for pr in pairs.values() for m in pr]
            med = statistics.median(wk_scores) if wk_scores else 0
            for pr in pairs.values():
                if len(pr) != 2:
                    problems.append(f"{season} wk{w}: matchup with {len(pr)} rosters skipped")
                    continue
                a, b = pr
                phase = RP.sleeper_phase(w, a["roster_id"], s, in_wb)
                ida, idb = mgr(a["roster_id"], w), mgr(b["roster_id"], w)
                if RP.counts_for_records(phase):
                    week_games.append({"season": season, "week": w, "phase": phase, "a": ida, "b": idb,
                                       "a_pts": r2(a["points"] or 0), "b_pts": r2(b["points"] or 0)})
                else:
                    excluded["games"] += 1
                for me, op, mid, oid in ((a, b, ida, idb), (b, a, idb, ida)):
                    r = row(season, mid, "Sleeper")
                    mp, opp = me["points"] or 0, op["points"] or 0
                    note_week(r, season, w, mp, oid, opp, phase)
                    for pid, pp in zip(me.get("starters") or [], me.get("starters_points") or []):
                        if pid and pid != "0" and RP.counts_for_records(phase):
                            pl = players.get(pid) or {}
                            player_starts.append({"season": season, "week": w, "manager": mid, "name": r["name"],
                                                  "player": pl.get("full_name") or (f"{pid} DEF" if not pid.isdigit() else pid),
                                                  "position": pl.get("position") or ("DEF" if not pid.isdigit() else None),
                                                  "points": r2(pp), "phase": phase})
                    if not regular:
                        continue
                    r["games"] += 1; r["pf"] += mp; r["pa"] += opp
                    roster_pf[me["roster_id"]] += mp
                    roster_pa[me["roster_id"]] += opp
                    hres = res_of(mp, opp)
                    add(r["h2h"], hres); add(r["record"], hres); add(roster_rec[me["roster_id"]], hres)
                    if median_on:
                        if r["median"] is None:
                            r["median"] = rec()
                        mres = res_of(mp, med)
                        add(r["median"], mres); add(r["record"], mres); add(roster_rec[me["roster_id"]], mres)
                    ap = Counter(res_of(mp, x) for x in wk_scores)
                    ap["t"] -= 1  # self
                    for k2 in ("w", "l", "t"):
                        r["all_play"][k2] += ap[k2]
                    if stats is not None:
                        if r["starter_tds"] is None:
                            r["starter_tds"], r["starter_yards"] = 0, 0
                            r["td_breakdown"] = Counter({"pass": 0, "rush": 0, "rec": 0, "idp": 0, "return": 0})
                        for pid in me.get("starters") or []:
                            if pid and pid != "0":
                                st = stats.get(pid) or {}
                                t, y = td_breakdown(st), yard_breakdown(st)
                                r["td_breakdown"].update(t)
                                r["starter_tds"] += sum(t.values())
                                r["starter_yards"] += sum(y.values())
        # sanity vs Sleeper standings (roster settings include median wins when used)
        split_rids = {o["roster_id"] for o in overrides if o["season"] == season}
        for rr in rosters:
            st = rr.get("settings") or {}
            fpts = r2((st.get("fpts") or 0) + (st.get("fpts_decimal") or 0) / 100)
            fpa = r2((st.get("fpts_against") or 0) + (st.get("fpts_against_decimal") or 0) / 100)
            mine = roster_rec[rr["roster_id"]]
            # Official season PF/PA = Sleeper standings. Cent-level differences (Sleeper stores fpts as whole points +
            # hundredths and can land 0.01 below the summed matchup scores) are aligned to the official figure.
            owners_now = {mid for (se, mid) in rows if se == season} & {mgr(rr["roster_id"], w) for w in range(1, max_week + 1)}
            for key, comp, offv in (("pf", r2(roster_pf[rr["roster_id"]]), fpts), ("pa", r2(roster_pa[rr["roster_id"]]), fpa)):
                d = r2(offv - comp)
                if d and abs(d) <= 0.02 and rr["roster_id"] not in split_rids and len(owners_now) == 1:
                    r_ = rows[(season, next(iter(owners_now)))]
                    r_[key] += d
                    r_.setdefault("official_adjustments", []).append(f"{key.upper()} {comp:.2f} -> {offv:.2f} (Sleeper standings; cent rounding)")
                    (roster_pf if key == "pf" else roster_pa)[rr["roster_id"]] += d
                    cent_fixes.append(f"{season} {name(next(iter(owners_now)))} {key.upper()} {comp:.2f} -> {offv:.2f}")
            ok_pf = abs(roster_pf[rr["roster_id"]] - fpts) < 0.005 and abs(roster_pa[rr["roster_id"]] - fpa) < 0.005
            ok_rec = (mine["w"], mine["l"], mine["t"]) == (st.get("wins", 0), st.get("losses", 0), st.get("ties", 0))
            off = {"record": f"{st.get('wins', 0)}-{st.get('losses', 0)}" + (f"-{st['ties']}" if st.get("ties") else ""), "pf": fpts, "pa": fpa}
            if rr["roster_id"] in split_rids:
                off["note"] = "whole-roster figure (roster changed hands mid-season)"
            owners_here = {mid for (se, mid) in rows if se == season} & {mgr(rr["roster_id"], w) for w in range(1, max_week + 1)}
            for mid in owners_here:
                rows[(season, mid)]["sleeper_standings"] = off
            msg = (f"{season} roster {rr['roster_id']} ({'/'.join(sorted(name(m) for m in owners_here))}): computed {fmt(mine)}, PF {r2(roster_pf[rr['roster_id']])}"
                   f", PA {r2(roster_pa[rr['roster_id']])} | Sleeper standings {off['record']}, PF {fpts}, PA {fpa}")
            if not ok_rec and rr["roster_id"] not in split_rids and len(owners_here) == 1:
                # Official record = Sleeper standings. H2H stays as recomputed; the median part absorbs the gap.
                r = rows[(season, next(iter(owners_here)))]
                r["record"] = {"w": st.get("wins", 0), "l": st.get("losses", 0), "t": st.get("ties", 0)}
                if r["median"] is not None:
                    r["median"] = {k: r["record"][k] - r["h2h"][k] for k in ("w", "l", "t")}
                r["record_note"] = (f"Official Sleeper standings ({off['record']}) used; recomputing from current matchup scores gives {fmt(mine)}. "
                                    "The gap is in median results only.")
                msg += " -> official standings record used"
                ok_rec = ok_pf = False  # keep it listed for transparency
            (checks if ok_pf and ok_rec else problems).append(msg)
        # flags
        for o in overrides:
            if o["season"] == season:
                r = rows.get((season, o["manager"]))
                if r:
                    r["partial"], r["weeks_managed"] = True, f"Weeks {o['weeks'][0]}-{o['weeks'][1]}"
                if o.get("handover_to") and (season, o["handover_to"]) in rows:
                    r2_ = rows[(season, o["handover_to"])]
                    r2_["partial"], r2_["weeks_managed"] = True, f"Weeks {o['weeks'][1] + 1}-17"
        if not complete:
            for (se, _), r in rows.items():
                if se == season:
                    r["in_progress"] = True

    # ---------------- playoffs, finishes, titles (from the H2H game list) ----------------
    titles_by_season = {t["season"]: t for t in h2h["title_games"]}
    name2id = {m["name"]: m["id"] for m in h2h["managers"]}
    for g in h2h["games"]:
        if g["type"] == "regular":
            continue
        for mid in (g["a"], g["b"]):
            if (g["season"], mid) in rows:
                rows[(g["season"], mid)]["playoffs"] = True
        win, lose = (g["a"], g["b"]) if g["a_pts"] > g["b_pts"] else (g["b"], g["a"])
        if g["type"] == "playoff":  # official playoff W-L: championship-bracket games only (no placement games)
            add(rows[(g["season"], win)]["playoff_record"], "w"); add(rows[(g["season"], lose)]["playoff_record"], "l")
        fin = {"Championship": ("Champion", "Runner-up"), "3rd-place game": ("3rd", "4th"), "5th-place game": ("5th", "6th")}.get(g["label"])
        if fin:
            rows[(g["season"], win)]["finish"], rows[(g["season"], lose)]["finish"] = fin
        elif g["label"] == "5th-place semifinal":
            # 7-team bracket: the loser of the 5th-place semifinal is done and finishes 7th.
            rows[(g["season"], lose)]["finish"] = "7th"
    for season, t in titles_by_season.items():
        if t.get("co_champions"):
            for nm in t["co_champions"]:
                rows[(season, name2id[nm])]["finish"] = "Co-champion"
    for r in rows.values():
        if r["finish"] is None:
            r["finish"] = "In progress" if r["in_progress"] else ("Playoffs" if r["playoffs"] else "Missed playoffs")
    # A manager who handed his roster over mid-season didn't miss the playoffs; he left.
    for o in overrides:
        r = rows.get((o["season"], o["manager"]))
        if r and o.get("handover_to") and r["finish"] == "Missed playoffs":
            r["finish"] = f"Left after Week {o['weeks'][1]}"

    # ---------------- finalize season rows ----------------
    season_rows = []
    for r in rows.values():
        g = r["games"]
        r["pf"], r["pa"] = r2(r["pf"]), r2(r["pa"])
        r["ppg"] = r2(r["pf"] / g) if g else None
        r["pa_pg"] = r2(r["pa"] / g) if g else None
        r["record_str"] = fmt(r["record"]); r["h2h_str"] = fmt(r["h2h"])
        r["median_str"] = fmt(r["median"]) if r["median"] else None
        r["record_pct"], r["h2h_pct"], r["all_play_pct"] = pct(r["record"]), pct(r["h2h"]), pct(r["all_play"])
        r["all_play_str"] = fmt(r["all_play"])
        r["playoff_record_str"] = fmt(r["playoff_record"]) if sum(r["playoff_record"].values()) else None
        if r["td_breakdown"] is not None:
            r["td_breakdown"] = {k: int(v) for k, v in r["td_breakdown"].items()}
            r["starter_tds"], r["starter_yards"] = int(r["starter_tds"]), int(r["starter_yards"])
            r["tds_per_game"] = r2(r["starter_tds"] / g) if g else None
        else:
            r["tds_per_game"] = None
        r["eligible_for_records"] = not (r["partial"] or r["in_progress"])
        r["current"] = bool(reg.get(r["manager"], {}).get("current"))
        season_rows.append(r)
    season_rows.sort(key=lambda r: (r["season"], r["name"].lower()))

    # ---------------- career ----------------
    # Toilet Bowl (losers bracket, loser advances): completed Toilet Bowl path games only, kept in
    # their own career[].toilet_bowl block and toilet_bowl_champions. Never added to regular,
    # playoffs, placement, career totals or H2H. See toilet_bowl.py.
    tb_games = TB.espn_2022_toilet_bowl_games()
    for season, lid in leagues.items():
        lg = fetch(f"league/{lid}", False)
        complete = lg.get("status") == "complete"
        s = lg["settings"]
        lb = fetch(f"league/{lid}/losers_bracket", complete) or []
        if not lb:
            continue
        rosters = H.apply_season_owners(season, fetch(f"league/{lid}/rosters", complete) or [],
                                        fetch(f"league/{lid}/users", complete) or [])
        rid2uid = {r["roster_id"]: r.get("owner_id") for r in rosters}
        last_leg = int(s.get("last_scored_leg") or 0)
        if not complete and str(state.get("season")) == season:
            last_leg = min(last_leg, max(int(state.get("week") or 1) - 1, 0))
        n_rounds = max([g["r"] for g in lb] or [0])
        rounds = H.playoff_rounds(s, n_rounds)
        tb_weeks = sorted({w for g in TB.sleeper_path_games(lb) for w in rounds.get(g["r"], []) if w <= last_leg})
        mw = {}
        for w in tb_weeks:
            ms_ = json.loads(json.dumps(fetch(f"league/{lid}/matchups/{w}", complete and w < 18) or []))
            H.apply_score_overrides(season, w, ms_, [], score_overrides)
            mw[w] = ms_

        def tb_mgr(rid, week, season=season, rid2uid=rid2uid):
            for o in overrides:
                if o["season"] == season and o["roster_id"] == rid and o["weeks"][0] <= week <= o["weeks"][1]:
                    return o["manager"]
            uid = rid2uid.get(rid)
            if uid in uid2id:
                return uid2id[uid]
            return H.slug(H.UNOWNED_LABELS.get((season, rid), f"roster {season}-{rid}"))

        tb_games += TB.sleeper_toilet_bowl_games(season, lb, s, rounds, mw, last_leg, tb_mgr)
    tb_games.sort(key=lambda g: (g["season"], g["round_no"]))
    tb_by = defaultdict(list)
    tb_champions = []
    for g in tb_games:
        loser = g["a"] if g["a_pts"] < g["b_pts"] else g["b"]  # loser advances; final loser = Toilet Bowl champ
        for me, op in (("a", "b"), ("b", "a")):
            tb_by[g[me]].append({
                "season": g["season"], "round": g["round"], "weeks": g["weeks"], "n_weeks": g["n_weeks"],
                "opponent": name(g[op]), "opponent_id": g[op],
                "pf": r2(g[me + "_pts"]), "pa": r2(g[op + "_pts"]),
                "result": res_of(g[me + "_pts"], g[op + "_pts"]),
                "advanced": g[me] == loser, "is_final": g["is_final"],
                "won_toilet_bowl": bool(g["is_final"] and g[me] == loser),
            })
        if g["is_final"]:
            champ, other = (("a", "b") if g["a_pts"] < g["b_pts"] else ("b", "a"))
            tb_champions.append({
                "season": int(g["season"]), "manager": name(loser), "manager_id": loser,
                "opponent": name(g[other]), "opponent_id": g[other],
                "score": r2(g[champ + "_pts"]), "opp_score": r2(g[other + "_pts"]), "weeks": g["weeks"],
            })
    tb_champions.sort(key=lambda x: x["season"])

    career = []
    # postseason games per manager, split by h2h type: "playoff" = championship bracket (Wild Card /
    # Quarterfinal, Semifinal, Championship); "placement" = 3rd-7th place games. Consolation / toilet
    # bowl games are never in the h2h game list.
    po_games = defaultdict(list)
    pl_games = defaultdict(list)
    for g in h2h["games"]:
        if g["type"] == "regular":
            continue
        assert g["type"] in ("playoff", "placement"), g
        bucket = po_games if g["type"] == "playoff" else pl_games
        wk_a, wk_b = (int(x) for x in (g["weeks"].split("-") * 2)[:2])
        n_weeks = wk_b - wk_a + 1
        for me, op in (("a", "b"), ("b", "a")):
            bucket[g[me]].append({"season": g["season"], "weeks": g["weeks"], "n_weeks": n_weeks, "round": g["label"],
                                    "type": g["type"], "points": r2(g[me + "_pts"]), "opponent": name(g[op]),
                                    "opponent_id": g[op], "opponent_points": r2(g[op + "_pts"]),
                                    "result": res_of(g[me + "_pts"], g[op + "_pts"]),
                                    "margin": r2(g[me + "_pts"] - g[op + "_pts"])})
    scores_by = defaultdict(list)  # (manager, phase) -> single-week scores (record games only)
    for e in week_scores:
        scores_by[(e["manager"], e["phase"])].append(e)

    def wk_view(e):
        return None if e is None else {"season": e["season"], "week": e["week"], "points": e["points"], "opponent": e["opponent_name"],
                                       "opponent_points": e["opponent_points"]}

    def game_slim(g):
        return None if g is None else {k: g[k] for k in ("season", "weeks", "round", "points", "opponent", "opponent_points", "margin")}
    by_mgr = defaultdict(list)
    for r in season_rows:
        by_mgr[r["manager"]].append(r)
    best_worst = {}
    for mid, rs in by_mgr.items():
        m = reg.get(mid, {})
        c = {"manager": mid, "name": name(mid), "group": "current" if m.get("current") else "former",
             "full_name": handle_full.get((m.get("sleeper_handle") or "").lower()) or name(mid),
             "seasons": [r["season"] for r in rs], "games": 0, "h2h": rec(), "median": rec(), "record": rec(),
             "pf": 0.0, "pa": 0.0, "all_play": rec(), "playoff_record": rec(),
             "playoff_appearances": sum(r["playoffs"] for r in rs),
             "finals": sum(r["finish"] in ("Champion", "Runner-up", "Co-champion") for r in rs),
             "titles": sum(r["finish"] in ("Champion", "Co-champion") for r in rs),
             "title_seasons": [r["season"] + (" (co)" if r["finish"] == "Co-champion" else "") for r in rs if r["finish"] in ("Champion", "Co-champion")],
             "starter_tds": 0, "starter_yards": 0, "td_games": 0}
        for r in rs:
            c["games"] += r["games"]; c["pf"] += r["pf"]; c["pa"] += r["pa"]
            for k in ("w", "l", "t"):
                c["h2h"][k] += r["h2h"][k]; c["record"][k] += r["record"][k]; c["all_play"][k] += r["all_play"][k]
                c["playoff_record"][k] += r["playoff_record"][k]
                if r["median"]:
                    c["median"][k] += r["median"][k]
            if r["starter_tds"] is not None:
                c["starter_tds"] += r["starter_tds"]; c["starter_yards"] += r["starter_yards"]; c["td_games"] += r["games"]
        hi = max((dict(season=r["season"], **r["high_week"]) for r in rs if r["high_week"]), key=lambda x: x["points"])
        lo = min((dict(season=r["season"], **r["low_week"]) for r in rs if r["low_week"]), key=lambda x: x["points"])
        c["games_played"] = c["games"]  # regular-season H2H games (median results are not games)
        c["playoff_games"] = sum(c["playoff_record"].values())  # winners-bracket games; a two-week round = 1
        c.update(pf=r2(c["pf"]), pa=r2(c["pa"]), ppg=r2(c["pf"] / c["games"]) if c["games"] else None,
                 pa_pg=r2(c["pa"] / c["games"]) if c["games"] else None,
                 record_str=fmt(c["record"]), record_pct=pct(c["record"]), h2h_str=fmt(c["h2h"]), h2h_pct=pct(c["h2h"]),
                 median_str=fmt(c["median"]) if sum(c["median"].values()) else None,
                 all_play_str=fmt(c["all_play"]), all_play_pct=pct(c["all_play"]),
                 playoff_record_str=fmt(c["playoff_record"]) if sum(c["playoff_record"].values()) else None,
                 tds_per_game=r2(c["starter_tds"] / c["td_games"]) if c["td_games"] else None,
                 career_high=hi, career_low=lo,
                 full_seasons=sum(r["eligible_for_records"] for r in rs),
                 partial_seasons=[f"{r['season']} ({r['weeks_managed'] or 'in progress'})" for r in rs if not r["eligible_for_records"]])
        if not c["td_games"]:
            c["starter_tds"] = c["starter_yards"] = None
        del c["td_games"]
        # ---- structured split: regular season vs playoffs (top-level fields kept for backward compatibility)
        reg_s = scores_by[(mid, "regular")]
        c["regular"] = {
            "seasons": c["seasons"], "games": c["games_played"],
            "record": c["record"], "record_str": c["record_str"], "record_pct": c["record_pct"],
            "h2h": c["h2h"], "h2h_str": c["h2h_str"], "h2h_pct": c["h2h_pct"],
            "median": c["median"] if c["median_str"] else None, "median_str": c["median_str"],
            "median_pct": pct(c["median"]) if c["median_str"] else None,
            "pf": c["pf"], "pa": c["pa"], "ppg": c["ppg"], "pa_pg": c["pa_pg"],
            "all_play": c["all_play"], "all_play_str": c["all_play_str"], "all_play_pct": c["all_play_pct"],
            "high_week": wk_view(max(reg_s, key=lambda e: e["points"], default=None)),
            "low_week": wk_view(min(reg_s, key=lambda e: e["points"], default=None)),
            "starter_tds": c["starter_tds"], "starter_yards": c["starter_yards"], "tds_per_game": c["tds_per_game"],
        }
        pg = sorted(po_games.get(mid, []), key=lambda g: (g["season"], int(g["weeks"].split("-")[0])))
        po_s = [e for e in scores_by[(mid, "playoff")] if (str(e["season"]), e["week"], e["manager"]) not in placement_weeks]
        pw = sum(g["n_weeks"] for g in pg)
        ppf, ppa = r2(sum(g["points"] for g in pg)), r2(sum(g["opponent_points"] for g in pg))
        prec = rec()
        for g in pg:
            add(prec, g["result"])
        wins, losses = [g for g in pg if g["result"] == "w"], [g for g in pg if g["result"] == "l"]
        c["playoffs"] = {
            "appearances": c["playoff_appearances"],
            "seasons": [r["season"] for r in rs if r["playoffs"]],
            "games": len(pg), "weeks": pw,
            "record": prec, "record_str": fmt(prec) if pg else None, "record_pct": pct(prec),
            "pf": ppf if pg else None, "pa": ppa if pg else None,
            "ppg": r2(ppf / pw) if pw else None, "pa_pg": r2(ppa / pw) if pw else None,
            "finals": c["finals"], "titles": c["titles"], "title_seasons": c["title_seasons"],
            "high_week": wk_view(max(po_s, key=lambda e: e["points"], default=None)),
            "low_week": wk_view(min(po_s, key=lambda e: e["points"], default=None)),
            "best_game": game_slim(max(wins, key=lambda g: g["margin"], default=None)),
            "worst_game": game_slim(min(losses, key=lambda g: g["margin"], default=None)),
            "finishes": [{"season": r["season"], "finish": r["finish"], "made_playoffs": r["playoffs"],
                          "playoff_record": r["playoff_record_str"]} for r in rs],
            "game_log": [{k: g[k] for k in ("season", "weeks", "round", "type", "points", "opponent", "opponent_points", "result", "margin")} for g in pg],
        }
        assert prec == c["playoff_record"], (mid, prec, c["playoff_record"])
        # ---- placement games (3rd-7th place games inside the winners bracket; no toilet bowl)
        lg_ = sorted(pl_games.get(mid, []), key=lambda g: (g["season"], int(g["weeks"].split("-")[0])))
        lw = sum(g["n_weeks"] for g in lg_)
        lpf, lpa = r2(sum(g["points"] for g in lg_)), r2(sum(g["opponent_points"] for g in lg_))
        lrec, tprec = rec(), rec()
        for g in lg_:
            add(lrec, g["result"])
            if g["round"] == "3rd-place game":
                add(tprec, g["result"])
        third = [r["season"] for r in rs if r["finish"] == "3rd"]
        c["placement"] = {
            "games": len(lg_), "weeks": lw,
            "record": lrec, "record_str": fmt(lrec) if lg_ else None, "record_pct": pct(lrec),
            "pf": lpf if lg_ else None, "pa": lpa if lg_ else None,
            "ppg": r2(lpf / lw) if lw else None, "pa_pg": r2(lpa / lw) if lw else None,
            "third_place_finishes": len(third), "third_place_seasons": third,
            "third_place_record": tprec,
            "third_place_record_str": fmt(tprec) if sum(tprec.values()) else None,
            "game_log": [{k: g[k] for k in ("season", "weeks", "round", "points", "opponent", "opponent_points", "result", "margin")} for g in lg_],
        }
        # ---- Toilet Bowl (loser-advances losers bracket; path games only; separate from every other stat)
        tb_ = tb_by.get(mid, [])
        tbw = sum(g["n_weeks"] for g in tb_)
        tbpf, tbpa = r2(sum(g["pf"] for g in tb_)), r2(sum(g["pa"] for g in tb_))
        tbrec = rec()
        for g in tb_:
            add(tbrec, g["result"])
        tb_titles = [x["season"] for x in tb_champions if x["manager_id"] == mid]
        tb_n = tbrec["w"] + tbrec["l"] + tbrec["t"]
        c["toilet_bowl"] = {
            "games": len(tb_), "weeks": tbw,
            "record": tbrec, "record_str": fmt(tbrec) if tb_ else None,
            "record_pct": round((tbrec["w"] + 0.5 * tbrec["t"]) / tb_n, 4) if tb_n else None,
            "pf": tbpf if tb_ else None, "pa": tbpa if tb_ else None,
            "ppg": r2(tbpf / tbw) if tbw else None, "pa_pg": r2(tbpa / tbw) if tbw else None,
            "titles": len(tb_titles), "title_seasons": tb_titles,
            "seasons": sorted({g["season"] for g in tb_}),
            "game_log": [{k: g[k] for k in ("season", "round", "weeks", "opponent", "pf", "pa", "result",
                                            "advanced", "is_final", "won_toilet_bowl")} for g in tb_],
        }
        career.append(c)
        full = [r for r in rs if r["eligible_for_records"]]
        if full:
            key = lambda r: (r["record_pct"], r["pf"])  # noqa: E731
            b, w_ = max(full, key=key), min(full, key=key)
            slim = lambda r: {k: r[k] for k in ("season", "record_str", "record_pct", "h2h_str", "median_str", "pf", "ppg", "all_play_str", "finish")}  # noqa: E731
            best_worst[mid] = {"name": name(mid), "best": slim(b), "worst": slim(w_), "only_one_full_season": len(full) == 1}
    career.sort(key=lambda c: (c["group"] != "current", -c["pf"]))

    # ---------------- season / week records ----------------
    elig = [r for r in season_rows if r["eligible_for_records"]]
    slim_s = lambda r, *extra: {"season": r["season"], "manager": r["manager"], "name": r["name"], "platform": r["platform"],  # noqa: E731
                                "record": r["record_str"], "pf": r["pf"], "ppg": r["ppg"], "games": r["games"],
                                **{k: r[k] for k in extra}}
    top = lambda seq, key, rev=True, n=5: sorted(seq, key=key, reverse=rev)[:n]  # noqa: E731
    tdrows = [r for r in elig if r["starter_tds"] is not None]
    season_records = {
        "most_pf": [slim_s(r) for r in top(elig, lambda r: r["pf"])],
        "fewest_pf": [slim_s(r) for r in top(elig, lambda r: r["pf"], False)],
        "highest_ppg": [slim_s(r) for r in top(elig, lambda r: r["ppg"])],
        "lowest_ppg": [slim_s(r) for r in top(elig, lambda r: r["ppg"], False)],
        "best_record": [slim_s(r, "record_pct", "h2h_str", "median_str") for r in top(elig, lambda r: (r["record_pct"], r["pf"]))],
        "worst_record": [slim_s(r, "record_pct", "h2h_str", "median_str") for r in top(elig, lambda r: (r["record_pct"], r["pf"]), False)],
        "most_starter_tds": [slim_s(r, "starter_tds", "tds_per_game", "td_breakdown") for r in top(tdrows, lambda r: r["starter_tds"])],
        "most_tds_per_game": [slim_s(r, "starter_tds", "tds_per_game") for r in top(tdrows, lambda r: r["tds_per_game"])],
        "most_starter_yards": [slim_s(r, "starter_yards") for r in top(tdrows, lambda r: r["starter_yards"])],
        "best_all_play": [slim_s(r, "all_play_str", "all_play_pct") for r in top(elig, lambda r: r["all_play_pct"])],
    }
    ws_sorted = sorted(week_scores, key=lambda e: e["points"], reverse=True)
    gm = [dict(g, margin=r2(abs(g["a_pts"] - g["b_pts"]))) for g in week_games]

    def game_view(g):
        w, l_ = (("a", "b") if g["a_pts"] >= g["b_pts"] else ("b", "a"))
        return {"season": g["season"], "week": g["week"], "phase": g["phase"], "winner": name(g[w]), "winner_id": g[w],
                "winner_points": g[w + "_pts"], "loser": name(g[l_]), "loser_id": g[l_], "loser_points": g[l_ + "_pts"], "margin": g["margin"]}
    week_records = {
        "highest_scores": ws_sorted[:TOP],
        "lowest_scores": ws_sorted[::-1][:TOP],
        "biggest_blowouts": [game_view(g) for g in sorted(gm, key=lambda g: g["margin"], reverse=True)[:TOP]],
        "closest_games": [game_view(g) for g in sorted(gm, key=lambda g: g["margin"])[:TOP]],
        "top_player_starts": sorted(player_starts, key=lambda p: p["points"], reverse=True)[:TOP],
    }

    # ---------------- streaks (H2H games, chronological, across seasons) ----------------
    seq = defaultdict(list)
    for g in sorted(h2h["games"], key=lambda g: (g["season"], int(g["weeks"].split("-")[0]))):
        if g["a_pts"] == g["b_pts"]:
            continue
        win, lose = (g["a"], g["b"]) if g["a_pts"] > g["b_pts"] else (g["b"], g["a"])
        seq[win].append(("W", g)); seq[lose].append(("L", g))
    streaks = {"longest_win": [], "longest_loss": []}
    for mid, s_ in seq.items():
        for kind, key in (("W", "longest_win"), ("L", "longest_loss")):
            best, cur, start = (0, None, None), 0, None
            for i, (res, g) in enumerate(s_):
                if res == kind:
                    cur += 1
                    start = start if cur > 1 else g
                    if cur > best[0]:
                        best = (cur, start, g, i == len(s_) - 1)
                else:
                    cur = 0
            if best[0]:
                at_end = best[3] and s_[-1][0] == kind
                active = at_end and mid in h2h["current_managers"]
                item = {"manager": mid, "name": name(mid), "length": best[0],
                        "from": f"{best[1]['season']} Wk {best[1]['weeks']}", "to": f"{best[2]['season']} Wk {best[2]['weeks']}",
                        "active": active}
                if at_end and not active:
                    item["note"] = "streak ended when he left the league"
                streaks[key].append(item)
    for k in streaks:
        streaks[k].sort(key=lambda x: -x["length"])
        streaks[k] = streaks[k][:TOP]

    # ---------------- notable ----------------
    cur = [c for c in career if c["group"] == "current"]
    pf_lead = max(career, key=lambda c: c["pf"])
    ppg_lead = max((c for c in career if c["games"] >= 20), key=lambda c: c["ppg"])
    rec_lead = max((c for c in career if c["games"] >= 20), key=lambda c: c["record_pct"])
    td1 = season_records["most_starter_tds"][0] if season_records["most_starter_tds"] else None
    b1, w1 = season_records["best_record"][0], season_records["worst_record"][0]
    hs, ls = week_records["highest_scores"][0], week_records["lowest_scores"][0]
    bb, cg = week_records["biggest_blowouts"][0], week_records["closest_games"][0]
    ps = week_records["top_player_starts"][0] if week_records["top_player_starts"] else None
    lw, ll = streaks["longest_win"][0], streaks["longest_loss"][0]
    notable = [
        f"All-time points leader: {pf_lead['name']}, {pf_lead['pf']:,.2f} regular-season PF over {pf_lead['games']} games ({pf_lead['ppg']} per game).",
        f"Best career points per game (20+ games): {ppg_lead['name']}, {ppg_lead['ppg']}.",
        f"Best career regular-season record (20+ games): {rec_lead['name']}, {rec_lead['record_str']} ({rec_lead['record_pct']:.3f}).",
        f"Most titles: {', '.join(c['name'] + ' ' + str(c['titles']) for c in sorted(career, key=lambda c: -c['titles']) if c['titles'] == max(x['titles'] for x in career))}.",
        f"Best season record: {b1['name']} {b1['season']}, {b1['record']} ({b1['record_pct']:.3f})"
        + (" (tied on win pct with " + ", ".join(f"{x['name']} {x['season']} {x['record']}" for x in season_records['best_record'][1:] if x['record_pct'] == b1['record_pct']) + "; PF breaks the tie)"
           if any(x['record_pct'] == b1['record_pct'] for x in season_records['best_record'][1:]) else "")
        + f". Worst: {w1['name']} {w1['season']}, {w1['record']} ({w1['record_pct']:.3f}).",
        f"Highest single week: {hs['name']} {hs['points']} ({hs['season']} Wk {hs['week']}). Lowest: {ls['name']} {ls['points']} ({ls['season']} Wk {ls['week']}).",
        f"Biggest blowout: {bb['winner']} over {bb['loser']} by {bb['margin']} ({bb['season']} Wk {bb['week']}). Closest: {cg['winner']} over {cg['loser']} by {cg['margin']} ({cg['season']} Wk {cg['week']}).",
        f"Longest H2H win streak: {lw['name']}, {lw['length']} ({lw['from']} to {lw['to']}). Longest losing streak: {ll['name']}, {ll['length']} ({ll['from']} to {ll['to']}).",
    ]
    if td1:
        notable.insert(5, f"Most starter TDs in a season: {td1['name']} {td1['season']}, {td1['starter_tds']} ({td1['tds_per_game']} per game).")
    if ps:
        tied = [p for p in week_records["top_player_starts"] if p["points"] == ps["points"]]
        notable.append(("Best individual start: " if len(tied) == 1 else f"Best individual start ({len(tied)}-way tie at {ps['points']}): ")
                       + "; ".join(f"{p['player']} {p['points']} for {p['name']} ({p['season']} Wk {p['week']})" for p in tied) + ".")

    # ---------------- cross-check vs history.json (Sleeper seasons, H2H regular, by manager incl. owner overrides) ----------------
    hist_checks = []
    hist_file = ROOT / "data" / "history.json"
    if hist_file.exists():
        hist = json.loads(hist_file.read_text())
        full2short = {t["owner"]: t["short_name"] for t in json.loads(TEAMS_FILE.read_text())} if TEAMS_FILE.exists() else {}
        by_name = {m["id"]: m["id"] for m in h2h["managers"]}  # ids too, in case a display name differs from the teams.json short_name
        by_name.update({m["name"].lower(): m["id"] for m in h2h["managers"]})
        by_handle = {(m.get("sleeper_handle") or "").lower(): m["id"] for m in h2h["managers"]}

        def hid(owner):
            return (by_name.get(full2short.get(owner, owner).lower()) or by_handle.get(owner.lower()) or by_name.get(owner.lower())
                    or (owner.lower() if owner.lower() in reg else None))
        sleeper_h2h = defaultdict(rec)
        for r in season_rows:
            if r["platform"] == "Sleeper":
                owner = r["manager"]  # history.json splits rosters the same way (apply_history_overrides.py owner fixes)
                for k in ("w", "l", "t"):
                    sleeper_h2h[owner][k] += r["h2h"][k]
        for c in hist.get("career", []):
            mid = hid(c["owner"])
            mine = sleeper_h2h.get(mid)
            ok = mine is not None and (mine["w"], mine["l"]) == (c["wins"], c["losses"])
            hist_checks.append(f"{'ok' if ok else 'MISMATCH'} {c['owner']}: history.json {c['wins']}-{c['losses']} vs Sleeper H2H {fmt(mine) if mine else 'n/a'}")
        champs_here = {r["season"]: r["name"] for r in season_rows if r["finish"] == "Champion"}
        for c in hist.get("champions", []):
            se = str(c["season"])
            if c.get("co_champions"):
                ok = sorted(c["co_champions"]) == sorted(r["name"] for r in season_rows if r["season"] == se and r["finish"] == "Co-champion")
            else:
                ok = hid(c["champion"]) == next((r["manager"] for r in season_rows if r["season"] == se and r["finish"] == "Champion"), None)
            hist_checks.append(f"{'ok' if ok else 'MISMATCH'} champion {se}: {c['champion']}")
        bad = [x for x in hist_checks if x.startswith("MISMATCH")]
        print(f"history.json cross-check: {len(hist_checks) - len(bad)} ok, {len(bad)} mismatches")
        for x in bad:
            print("  ", x)

    out = {
        "meta": {
            "generated_at": H.now_iso(),
            "seasons_covered": sorted({r["season"] for r in season_rows}),
            "through": through,
            "labels": H.LABELS,
            "rules": [
                "Keyed by manager (same ids, names and Legacy Managers label as h2h_all_time.json). 2024 roster 2 is split: Mike Weeks 1-6 (left at 11-1), Matt Z from Week 7.",
                "2024 roster 11 is Aaron's (Legacy Manager) for the whole season: Sleeper now lists Matt A as its owner because he took the roster over after the 2024 season (data/sources/owner_overrides.json season_owners). Matt A's first season is 2025.",
                "Regular-season record = H2H + weekly median where the league used a median game (Sleeper 2024+). 2022 (ESPN) and 2023 (Sleeper standings) had no median game, so their records are H2H only.",
                "PF, PA, points per game and all-play are regular season only. All-play = record if you played every team every week.",
                "Playoff appearances / finals / titles come from winners-bracket games. Official playoff records (playoff W-L) count championship-bracket games only (Wild Card / Quarterfinal, Semifinal, Championship); 3rd-7th place placement games are listed separately in career[].placement; a two-week round is one game on combined score.",
                "2022 titles: Deion and Jared are co-champions (counted as a title for both). 2023 and 2024 Doug, 2025 Vlad.",
                "Records count regular-season and playoff-bracket games only: single-week highs/lows, blowouts, closest games, best individual starts, manager-season high/low weeks and career highs/lows include every winners-bracket game (quarterfinals, semifinals, championship and the 3rd-place / 5th-place placement games inside the bracket; each leg of a two-week round is its own week). Consolation games (losers bracket / toilet bowl and other non-bracket playoff-week games) are excluded. Streaks use H2H games (no consolation games).",
                "Games played (career[].games_played, alias games) = regular-season head-to-head games; the weekly median result is not a game, so 2024+ records have about twice as many results as games. career[].playoff_games = championship-bracket games (a two-week round is one game).",
                "Starter TDs = passing + rushing + receiving + IDP defensive + return TDs by starters, regular season only (same logic as team_stats.json). Yards = passing + rushing + receiving.",
                "Season records and best/worst seasons use full seasons only; partial seasons (the in-progress season, or a mid-season owner change) are listed in manager_seasons but not ranked.",
            ],
            "caveats": [
                "Scoring and lineups differ by season: 2022 ESPN 0.5 PPR with K and D/ST, no IDP; 2023 Sleeper had K and team DEF, no IDP; 2024+ Sleeper has IDP and no K/DEF. Compare points per game rather than raw totals across seasons.",
                "Season length differs: 13 regular-season games in 2022-2024, 11 in 2025. Use points per game and win pct for fair comparisons.",
                "2022 and 2023 records are H2H only (13 games); 2024+ records include the median game (26 results in 2024, 22 in 2025). Win pct is comparable, raw win totals are not.",
                "2022 player-level data (starter TDs, yards, individual starts) comes from ESPN box scores (0.5 PPR, K and D/ST). Starter points reconcile with every 2022 weekly score.",
                "Team-defense touchdowns (2022 ESPN D/ST, 2023 Sleeper team DEF) are not counted as starter TDs; kick/punt return and fumble-recovery TDs by individual starters are counted.",
                "Mike's 2024 (Weeks 1-6) and Matt Z's 2024 (Weeks 7-17) are partial seasons.",
                "2024 Week 7 uses Sleeper's official standings totals (data/sources/score_overrides.json): Juan 118.34 (matchup data 43.20), roster 2 98.94 (78.10), Matt F 96.66 (67.80) and Lij 97.44 (97.04). Three trades made on Sat Oct 19 were reversed by the commissioner after the Sunday games, and Sleeper's matchup data shows the returned starters with 0 points. With the official totals every 2024 record and PF matches the standings, and Matt F beats Doug 96.66-89.80 that week.",
                "Season PF and PA match Sleeper's official standings (roster fpts). Where the weekly matchup scores add up to one cent more than the standings (Sleeper rounding: 2024 Paul PF, 2025 Paul PF and PA, 2025 Marc PA), the official figure is used; see meta.official_cent_alignments.",
                "2025 Week 5 uses Sleeper's official standings total (data/sources/score_overrides.json): Brett 107.58 (matchup data 97.88). A commissioner move added starter Zay Flowers to Brett's lineup after kickoff, and Sleeper's matchup data shows him at 0, while the official standings credit his 9.70 (Brett PF +9.70, Vlad PA +9.70). Brett won that game either way, and with the official total every 2025 record, PF and PA matches the standings.",
            ],
            "scoring_by_season": sorted(scoring_by_season, key=lambda x: x["season"]),
            "checks": {"passed": len(checks), "discrepancies": problems, "history_json": hist_checks},
            "score_overrides_applied": score_fixes,
            "official_cent_alignments": cent_fixes,
            "consolation_excluded_from_records": {"games": excluded["games"], "team_scores": excluded["team_scores"]},
            "career_split": ("career[].regular = regular season only (games = H2H games; record = H2H + median where used; PF/PA/PPG/all-play; "
                             "high/low week from regular-season weeks). career[].playoffs = championship-bracket games only (Wild Card / Quarterfinal, Semifinal, Championship); "
                             "3rd-7th place placement games (3rd-place, 5th-place, 5th-place semifinal) are in career[].placement; consolation / toilet bowl games excluded. A two-week playoff round is ONE game "
                             "decided on combined score (games, W-L, pct, best/worst game), but its PF/PA are the two-week totals. "
                             "playoffs.ppg / pa_pg are per WEEK played (PF / playoffs.weeks), so two-week rounds compare fairly with one-week rounds; "
                             "playoffs.weeks = playoff weeks played. high_week / low_week are single playoff weeks (each leg of a two-week round). "
                             "best_game = biggest winning margin, worst_game = biggest losing margin (game level). "
                             "appearances = seasons in the winners bracket (a first-round bye counts). finishes lists every season. "
                             "2022 final: Deion and Jared are co-champions (a title for both), but the W-L counts Deion's combined-score lead "
                             "(203.96-194.58) as a win, as in h2h_all_time.json. Top-level career fields are unchanged for backward compatibility."),
            "field_notes": {
                "career.games_played": "Regular-season head-to-head games played (median results not counted as games). Same value as career.games.",
                "career.playoff_games": "Championship-bracket games played (Wild Card / Quarterfinal, Semifinal, Championship); a two-week round counts once. Equals the playoff_record total.",
                "career.placement": "3rd-7th place placement games (3rd-place game, 5th-place game, 5th-place semifinal); toilet bowl excluded. games / weeks / record / PF / PA as in playoffs (ppg per week played). third_place_finishes = seasons finished 3rd (third_place_seasons lists them). third_place_record = W-L in 3rd-place games only.",
                "career.toilet_bowl": "Completed Toilet Bowl path games only (losers bracket, loser advances; side consolation games such as Sleeper p=3 / p=5 and the 2022 game between the two Round 1 winners are excluded; byes add nothing). games / weeks / record / PF / PA as in placement (a two-week round is one game; ppg / pa_pg per week played). W-L is by points scored. titles = Toilet Bowl championships (losing the Toilet Bowl final on points); title_seasons lists them. game_log: advanced = scored fewer and advanced; won_toilet_bowl = lost the Toilet Bowl final. Never counted in regular, playoffs, placement, career totals or H2H.",
                "toilet_bowl_champions": "One row per completed season: the Toilet Bowl champion (lost the Toilet Bowl final on points), with the final's opponent, scores and weeks.",
            },
        },
        "toilet_bowl_champions": tb_champions,
        "career": career,
        "season_records": season_records,
        "week_records": week_records,
        "streaks": streaks,
        "manager_seasons": season_rows,
        "best_worst": best_worst,
        "notable": notable,
    }
    OUT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT} ({OUT.stat().st_size:,} bytes): {len(season_rows)} manager-seasons, {len(week_scores)} week scores, {len(player_starts)} starts")
    print(f"checks passed: {len(checks)}; discrepancies: {len(problems)}")
    for p in problems:
        print("  DISCREPANCY", p)
    for line in notable:
        print(" ", line)


if __name__ == "__main__":
    main()
