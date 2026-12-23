#!/usr/bin/env python3
"""Build Flex Appeal FFL website JSON data from Sleeper (current + history).

Run weekly (or after scores finalize) from /workspace/flex-appeal-data:
  python3 build_site_data.py

Writes data/*.json. Prefers live Sleeper API; falls back to local snapshots
under /workspace/flex-numbers-2026/api and /workspace/flex-appeal/sleeper/history.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import record_phases as RP  # records: regular season + winners bracket only (no consolation games)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data"


def _resolve_api_cache() -> Path:
    if os.environ.get("FLEX_API_CACHE"):
        return Path(os.environ["FLEX_API_CACHE"])
    if os.environ.get("FLEX_CACHE_DIR"):
        return Path(os.environ["FLEX_CACHE_DIR"]) / "api"
    wp = Path("/workspace/flex-numbers-2026/api")
    if wp.exists():
        return wp
    return Path(tempfile.gettempdir()) / "flex-appeal-cache" / "api"


def _resolve_history_dir() -> Path:
    if os.environ.get("FLEX_HISTORY_DIR"):
        return Path(os.environ["FLEX_HISTORY_DIR"])
    portable = ROOT / "data" / "sources" / "sleeper_history"
    if portable.exists():
        return portable
    return Path("/workspace/flex-appeal/sleeper/history")


CACHE_2026 = _resolve_api_cache()
HISTORY = _resolve_history_dir()
CSV_2026 = Path("/workspace/flex-numbers-2026/csv")

LEAGUE_ID_2026 = "1311998258079371264"
PAST_LEAGUES = [
    (2023, "996133920917856256"),
    (2024, "1048417672926547968"),
    (2025, "1180242334892032000"),
]
BASE = os.environ.get("FLEX_SLEEPER_BASE", "https://api.sleeper.app/v1").rstrip("/")
UA = "Mozilla/5.0"
TZ = ZoneInfo("America/Phoenix")

# display_name / sleeper handle -> real name
NAME_BY_HANDLE = {
    "jacobpro": "Jake Prosser",
    "mzacharias95": "Matt Zacharias",
    "PaulB1996": "Paul Bacon",
    "syrax": "Elijah Bruette",
    "DSully701": "Douglas Sullivan",
    "KansasCityKings": "Juan Rodriguez",
    "JRinfidel": "Juan Rodriguez",
    "derekbockk": "Derek Bock",
    "matkinson94": "Matt Atkinson",
    "vladydaddy23": "Vlad Barber",
    "trademarcc": "Marc Caballero",
    "tranachula": "Brett Trana",
    "Blackreed": "Andrew Reed",
}
# user_id overrides (Juan has changed handles)
NAME_BY_USER_ID = {
    "1001211933904744448": "Juan Rodriguez",
    "996131000033988608": "Jake Prosser",
    "895431724404973568": "Matt Zacharias",
    "1131743240228667392": "Paul Bacon",
    "999903205674872832": "Elijah Bruette",
    "1000997586435682304": "Douglas Sullivan",
    "1131401008774623232": "Derek Bock",
    "1135747453468438528": "Matt Atkinson",
    "1001357488391839744": "Vlad Barber",
    "1001983779910672384": "Marc Caballero",
    "1135688681358348288": "Brett Trana",
    "789344057498451968": "Andrew Reed",
}
SHORT = {
    "Jake Prosser": "Jake",
    "Matt Zacharias": "Matt Z",
    "Paul Bacon": "Paul",
    "Elijah Bruette": "Lij",
    "Douglas Sullivan": "Doug",
    "Juan Rodriguez": "Juan",
    "Derek Bock": "Derek",
    "Matt Atkinson": "Matt A",
    "Vlad Barber": "Vlad",
    "Marc Caballero": "Marc",
    "Brett Trana": "Brett",
    "Andrew Reed": "Andrew",
    "Deion": "Deion",
}
# Optional short-name overrides from data/sources/display_names.json (site_short_names).
_DN_FILE = Path(__file__).resolve().parent / "data" / "sources" / "display_names.json"
if _DN_FILE.exists():
    SHORT.update(json.loads(_DN_FILE.read_text()).get("site_short_names", {}).get("names", {}))
# Fallback team names, used ONLY when Sleeper metadata.team_name is blank.
TEAM_NAME_FALLBACK = {
    "Jake Prosser": "Top Play",
}
# 2023 roster 3 had owner_id null — label Deion (championship runner-up).
DEION_ROSTER = {(2023, 3): "Deion"}

# Flex Rankings ordering is private (Commissioner Jake's secret formula).
# The scoring module lives OUTSIDE this public repo; the site JSON only ever
# carries the board order + display fields. If the module is unavailable the
# build leaves the existing data/flex_rankings.json untouched.
PRIVATE_DIR = Path(os.environ.get("FLEX_PRIVATE_DIR", "/workspace/flex-private"))
_flex = None
if os.environ.get("FLEX_KEEP_RANKINGS") != "1" and PRIVATE_DIR.is_dir():
    try:
        import sys as _sys
        _sys.path.insert(0, str(PRIVATE_DIR))
        import flex_formula_private as _flex  # type: ignore
    except ImportError:  # pragma: no cover
        _flex = None

# Rankings ON HOLD: never publish a board week above this (None = no hold).
FLEX_PUBLISH_MAX_BOARD = 16

# Week 3 Flex board is LOCKED (posted board). Movement vs last posted board
# (not necessarily week_2_flex.csv). Record/PF/PD/streak come from results
# through Week 2. Order and movements are authoritative.
LOCKED_WEEK3_FLEX = [
    # rank, owner, movement
    (1, "Elijah Bruette", 4),
    (2, "Douglas Sullivan", 2),
    (3, "Paul Bacon", 0),
    (4, "Brett Trana", -3),
    (5, "Matt Zacharias", 6),
    (6, "Marc Caballero", -4),
    (7, "Matt Atkinson", 3),
    (8, "Vlad Barber", -2),
    (9, "Derek Bock", -2),
    (10, "Andrew Reed", 2),
    (11, "Jake Prosser", -3),
    (12, "Juan Rodriguez", -3),
]


# Posted boards (board week -> ordered owners, 1..12). Movement for board N is
# measured vs POSTED board N-1 when present; otherwise vs recomputed N-1 board.
# Append each week's posted board here after it goes out.
POSTED_FLEX = {
    3: [o for _, o, _ in LOCKED_WEEK3_FLEX],
    4: ["Brett Trana", "Matt Zacharias", "Marc Caballero", "Vlad Barber",
        "Douglas Sullivan", "Elijah Bruette", "Paul Bacon", "Matt Atkinson",
        "Derek Bock", "Juan Rodriguez", "Andrew Reed", "Jake Prosser"],
    5: ["Brett Trana", "Marc Caballero", "Matt Atkinson", "Paul Bacon",
        "Elijah Bruette", "Douglas Sullivan", "Matt Zacharias", "Vlad Barber",
        "Derek Bock", "Andrew Reed", "Juan Rodriguez", "Jake Prosser"],
    # Week 6 board (through Week 5); drafted for newsletter/pod, commissioner Juan/Jake swap
    6: ["Brett Trana", "Douglas Sullivan", "Paul Bacon", "Matt Zacharias",
        "Marc Caballero", "Vlad Barber", "Matt Atkinson", "Elijah Bruette",
        "Andrew Reed", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
    # Week 7 board (through Week 6); movement vs Week 6
    7: ["Douglas Sullivan", "Brett Trana", "Marc Caballero", "Paul Bacon",
        "Matt Atkinson", "Elijah Bruette", "Vlad Barber", "Matt Zacharias",
        "Derek Bock", "Andrew Reed", "Juan Rodriguez", "Jake Prosser"],
    # Week 8 board (through Week 7); movement vs Week 7
    8: ["Douglas Sullivan", "Elijah Bruette", "Paul Bacon", "Brett Trana",
        "Matt Zacharias", "Matt Atkinson", "Marc Caballero", "Derek Bock",
        "Andrew Reed", "Vlad Barber", "Juan Rodriguez", "Jake Prosser"],
    # Week 9 board (through Week 8); movement vs Week 8
    9: ["Matt Atkinson", "Douglas Sullivan", "Elijah Bruette", "Matt Zacharias",
        "Paul Bacon", "Vlad Barber", "Brett Trana", "Andrew Reed",
        "Marc Caballero", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
    # Week 10 board (through Week 9); movement vs Week 9
    10: ["Matt Atkinson", "Douglas Sullivan", "Matt Zacharias", "Brett Trana",
         "Vlad Barber", "Elijah Bruette", "Paul Bacon", "Marc Caballero",
         "Andrew Reed", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
    # Week 11 board (through Week 10); movement vs Week 10
    11: ["Matt Atkinson", "Douglas Sullivan", "Elijah Bruette", "Vlad Barber",
         "Paul Bacon", "Matt Zacharias", "Andrew Reed", "Brett Trana",
         "Marc Caballero", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
    # Week 12 board (through Week 11); movement vs Week 11
    12: ["Matt Atkinson", "Douglas Sullivan", "Elijah Bruette", "Matt Zacharias",
         "Paul Bacon", "Brett Trana", "Marc Caballero", "Vlad Barber",
         "Andrew Reed", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
    # Week 15 board (heading into Semifinal Leg 2); movement vs Week 12
    15: ["Douglas Sullivan", "Brett Trana", "Elijah Bruette", "Marc Caballero",
         "Matt Atkinson", "Paul Bacon", "Matt Zacharias", "Vlad Barber",
         "Andrew Reed", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
    # Week 16 board (heading into Championship Leg 1); movement vs Week 15
    16: ["Douglas Sullivan", "Marc Caballero", "Elijah Bruette", "Matt Atkinson",
         "Brett Trana", "Paul Bacon", "Matt Zacharias", "Vlad Barber",
         "Andrew Reed", "Derek Bock", "Juan Rodriguez", "Jake Prosser"],
}

# Display records for posted playoff boards (owner -> record). Playoff rule:
# regular season record + one W/L per two-week winners-bracket round; byes and
# the Toilet Bowl add nothing. Boards not listed use the cumulative record.
POSTED_FLEX_RECORDS = {
    15: {
        "Douglas Sullivan": "17-5",
        "Brett Trana": "13-10",
        "Elijah Bruette": "16-7",
        "Marc Caballero": "16-7",
        "Matt Atkinson": "15-8",
        "Paul Bacon": "14-9",
        "Matt Zacharias": "15-8",
        "Vlad Barber": "11-11",
        "Andrew Reed": "7-15",
        "Derek Bock": "7-15",
        "Juan Rodriguez": "3-19",
        "Jake Prosser": "1-21",
    },
    16: {
        "Douglas Sullivan": "18-5",
        "Marc Caballero": "17-7",
        "Elijah Bruette": "16-8",
        "Matt Atkinson": "15-8",
        "Brett Trana": "13-11",
        "Paul Bacon": "14-9",
        "Matt Zacharias": "15-8",
        "Vlad Barber": "11-11",
        "Andrew Reed": "7-15",
        "Derek Bock": "7-15",
        "Juan Rodriguez": "3-19",
        "Jake Prosser": "1-21",
    },
}


def r2(x) -> float:
    return round(float(x) + 1e-12, 2)


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def get_json(url: str, retries: int = 4):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    last = None
    for i in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if not raw:
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (404, 400):
                return None
            if e.code == 429:
                time.sleep(2 ** (i + 1))
                continue
            time.sleep(1)
        except Exception as e:
            last = e
            time.sleep(1)
    print(f"  WARN fetch failed: {url} last={last}")
    return None


def load_local(path: Path):
    if path.exists():
        return json.loads(path.read_text())
    return None


def fetch_or_cache(url: str, local: Path):
    data = get_json(url)
    if data is not None:
        return data
    cached = load_local(local)
    if cached is not None:
        print(f"  fallback cache: {local}")
        return cached
    raise FileNotFoundError(f"No live data and no cache for {url} / {local}")


def write_json(name: str, obj):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / name
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
    print(f"  wrote {path}")
    return path


def owner_name(user: dict | None, user_id: str | None = None, season_roster=None) -> str:
    if season_roster and season_roster in DEION_ROSTER:
        return DEION_ROSTER[season_roster]
    if user_id and user_id in NAME_BY_USER_ID:
        return NAME_BY_USER_ID[user_id]
    if not user:
        return "Unknown"
    handle = user.get("display_name") or ""
    if handle in NAME_BY_HANDLE:
        return NAME_BY_HANDLE[handle]
    uid = user.get("user_id")
    if uid and uid in NAME_BY_USER_ID:
        return NAME_BY_USER_ID[uid]
    return handle or "Unknown"


def team_name_for(owner: str, meta_team: str | None) -> str:
    tn = (meta_team or "").strip()
    return tn if tn else TEAM_NAME_FALLBACK.get(owner, owner)


def rank_avg(items, key, reverse=True):
    ordered = sorted(items, key=key, reverse=reverse)
    values = [key(x) for x in ordered]
    ranks = {}
    i = 0
    while i < len(ordered):
        j = i
        while j < len(ordered) and values[j] == values[i]:
            j += 1
        avg = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[ordered[k]["owner"]] = avg
        i = j
    return ranks


PLAYOFF_START_WEEK = None  # set in main() from league settings


def week_is_complete(week: int, rows, current_nfl_week: int) -> bool:
    """Standings/records only count a week after it is final (post-MNF).

    Sleeper starts writing live points on TNF. The old "any points > 0" check
    then treated the in-progress week as complete, so teams who had not played
    yet (0 pts) racked up fake H2H/median ties. While the NFL is still on that
    week, require every roster to have points > 0. Once Sleeper advances
    current_nfl_week past it, any scored data means the week is final.
    """
    if not rows:
        return False
    if PLAYOFF_START_WEEK and week >= PLAYOFF_START_WEEK and week >= current_nfl_week:
        # Playoff legs: byes/idle rosters always have points, so "all scored" can't prove the
        # week is final (it flagged Monday-night Week 14 as done). Wait for Sleeper's week to flip.
        return False
    scored = [(r.get("points") or 0) > 0 for r in rows]
    if week < current_nfl_week:
        return any(scored)
    return all(scored)


# ---------------------------------------------------------------------------
# Current season (2026)
# ---------------------------------------------------------------------------

def build_teams_universe(users, rosters):
    uid = {u["user_id"]: u for u in users}
    teams = {}
    for r in rosters:
        u = uid.get(r.get("owner_id") or "") or {}
        owner = owner_name(u, r.get("owner_id"))
        meta = u.get("metadata") or {}
        tn = team_name_for(owner, meta.get("team_name"))
        teams[r["roster_id"]] = {
            "roster_id": r["roster_id"],
            "owner_id": r.get("owner_id"),
            "handle": u.get("display_name") or "",
            "owner": owner,
            "short_name": SHORT.get(owner, owner.split()[0] if owner else ""),
            "team_name": tn,
            "settings": r.get("settings") or {},
        }
    return teams


def compute_weekly(teams, matchups_by_week, current_nfl_week: int):
    weekly = {}
    for week, rows in sorted(matchups_by_week.items()):
        if not week_is_complete(week, rows, current_nfl_week):
            continue
        by_rid = {r["roster_id"]: r for r in rows}
        pts = {rid: r2(r.get("points") or 0) for rid, r in by_rid.items()}
        med = r2(median(pts.values())) if pts else 0.0
        by_mid = defaultdict(list)
        for r in rows:
            if r.get("matchup_id") is not None:
                by_mid[r["matchup_id"]].append(r)
        opp, h2h = {}, {}
        for pair in by_mid.values():
            if len(pair) != 2:
                continue
            a, b = pair
            pa, pb = r2(a.get("points") or 0), r2(b.get("points") or 0)
            opp[a["roster_id"]] = (b["roster_id"], pb)
            opp[b["roster_id"]] = (a["roster_id"], pa)
            if pa > pb:
                h2h[a["roster_id"]], h2h[b["roster_id"]] = "W", "L"
            elif pa < pb:
                h2h[a["roster_id"]], h2h[b["roster_id"]] = "L", "W"
            else:
                h2h[a["roster_id"]], h2h[b["roster_id"]] = "T", "T"
        weekly[week] = {}
        for rid in by_rid:
            p = pts[rid]
            if p > med:
                va = "W"
            elif p < med:
                va = "L"
            else:
                va = "T"
            weekly[week][rid] = {
                "points": p,
                "median": med,
                "h2h": h2h.get(rid),
                "vs_median": va,
                "opp_rid": opp.get(rid, (None, None))[0],
                "opp_pts": opp.get(rid, (None, None))[1],
            }
    return weekly


def cumulative(weekly, through_week):
    weeks = [w for w in sorted(weekly) if w <= through_week]
    rids = set()
    for w in weeks:
        rids.update(weekly[w])
    agg = {}
    for rid in rids:
        w = l = t = 0
        h2h_w = h2h_l = h2h_t = 0
        med_w = med_l = med_t = 0
        pf = pa = 0.0
        decisions = []
        for week in weeks:
            info = weekly[week].get(rid)
            if not info:
                continue
            pf += info["points"]
            if info["opp_pts"] is not None:
                pa += info["opp_pts"]
            for res, bucket in (
                (info["h2h"], "h2h"),
                (info["vs_median"], "med"),
            ):
                if not res:
                    continue
                decisions.append(res)
                if res == "W":
                    w += 1
                    if bucket == "h2h":
                        h2h_w += 1
                    else:
                        med_w += 1
                elif res == "L":
                    l += 1
                    if bucket == "h2h":
                        h2h_l += 1
                    else:
                        med_l += 1
                else:
                    t += 1
                    if bucket == "h2h":
                        h2h_t += 1
                    else:
                        med_t += 1
        streak_lab, streak_val = "", 0
        if decisions:
            last = decisions[-1]
            n = 0
            for res in reversed(decisions):
                if res == last:
                    n += 1
                else:
                    break
            if last == "W":
                streak_lab, streak_val = f"{n}W", n
            elif last == "L":
                streak_lab, streak_val = f"{n}L", -n
            else:
                streak_lab, streak_val = f"{n}T", 0
        last_week = weekly[weeks[-1]].get(rid) if weeks else None
        def rec(ww, ll, tt):
            return f"{ww}-{ll}" + (f"-{tt}" if tt else "")
        agg[rid] = {
            "wins": w,
            "losses": l,
            "ties": t,
            "record": rec(w, l, t),
            "h2h_record": rec(h2h_w, h2h_l, h2h_t),
            "median_record": rec(med_w, med_l, med_t),
            "h2h_w": h2h_w,
            "h2h_l": h2h_l,
            "pf": r2(pf),
            "pa": r2(pa),
            "pd": r2(pf - pa),
            "streak": streak_lab,
            "streak_val": streak_val,
            "prev_week_pts": last_week["points"] if last_week else None,
        }
    return agg


def fetch_week_stats(season: int, week: int) -> dict:
    return fetch_or_cache(
        f"{BASE}/stats/nfl/regular/{season}/{week}",
        CACHE_2026 / f"stats-w{week}.json",
    ) or {}


def flex_rank_table(teams, weekly, through_week, prev_flex: dict | None, ctx: dict | None = None):
    """Board order for the week after through_week (private scoring)."""
    if _flex is None:
        raise RuntimeError("private flex module unavailable")
    agg = cumulative(weekly, through_week)
    items = []
    for rid, t in teams.items():
        if rid not in agg:
            continue
        a = agg[rid]
        items.append({
            "rid": rid,
            "owner": t["owner"],
            "team_name": t["team_name"],
            "wins": a["wins"],
            "losses": a["losses"],
            "ties": a["ties"],
            "record": a["record"],
            "pf": a["pf"],
            "pa": a["pa"],
            "pd": a["pd"],
            "streak": a["streak"],
            "streak_val": a["streak_val"],
            "prev_week_pts": a["prev_week_pts"],
        })
    _flex.score(items, through_week, ctx)
    flex_order = sorted(
        items,
        key=lambda r: (r["_score"], -r["pf"], -r["pd"], r["owner"]),
    )
    for flex, r in enumerate(flex_order, 1):
        r["rank"] = flex
        if prev_flex and r["owner"] in prev_flex:
            r["movement"] = int(prev_flex[r["owner"]] - r["rank"])
        else:
            r["movement"] = None
    items.sort(key=lambda r: r["rank"])
    return items


def standings_rows(teams, weekly, through_week):
    agg = cumulative(weekly, through_week)
    rows = []
    for rid, t in teams.items():
        if rid not in agg:
            continue
        a = agg[rid]
        rows.append({
            "team_name": t["team_name"],
            "owner": t["owner"],
            "record": a["record"],
            "h2h_record": a["h2h_record"],
            "median_record": a["median_record"],
            "pf": a["pf"],
            "pa": a["pa"],
            "pd": a["pd"],
            "streak": a["streak"],
            "_wins": a["wins"],
            "_pf": a["pf"],
        })
    rows.sort(key=lambda r: (r["_wins"], r["_pf"]), reverse=True)
    out = []
    for i, r in enumerate(rows, 1):
        out.append({
            "rank": i,
            "team_name": r["team_name"],
            "owner": r["owner"],
            "record": r["record"],
            "h2h_record": r["h2h_record"],
            "median_record": r["median_record"],
            "pf": r["pf"],
            "pa": r["pa"],
            "pd": r["pd"],
            "streak": r["streak"],
        })
    return out


def matchup_rows(teams, weekly):
    rows = []
    for week in sorted(weekly):
        for rid, info in weekly[week].items():
            t = teams[rid]
            opp_rid = info["opp_rid"]
            opp = teams.get(opp_rid, {})
            rows.append({
                "week": week,
                "team_name": t["team_name"],
                "owner": t["owner"],
                "points": info["points"],
                "opponent": opp.get("team_name") or opp.get("owner") or "",
                "opponent_points": info["opp_pts"],
                "h2h_result": info["h2h"],
                "weekly_median": info["median"],
                "median_result": info["vs_median"],
            })
    rows.sort(key=lambda r: (r["week"], r["owner"]))
    return rows



def upcoming_playoff_pairings(teams, agg, settings, winners_bracket, week):
    """This Week pairings from the Sleeper winners bracket.

    The matchups/{week} endpoint can still show leftover regular-season
    pairings after the playoffs start, so the bracket is the source of truth.
    Only games with both teams set are included (a 1-seed bye is not a pairing).
    """
    wb = winners_bracket or []
    rounds = RP.playoff_rounds(settings or {}, max([g.get("r") or 0 for g in wb] or [0]))
    rnd = next((r for r, wks in rounds.items() if week in wks), None)
    if rnd is None:
        return []
    ranked = sorted(agg, key=lambda rid: (agg[rid]["wins"], agg[rid]["pf"]), reverse=True)
    seed = {rid: i for i, rid in enumerate(ranked, 1)}
    games = [g for g in wb if g.get("r") == rnd and g.get("t1") and g.get("t2")]
    games.sort(key=lambda g: (seed.get(g["t1"], 99), seed.get(g["t2"], 99)))
    out = []
    for g in games:
        t1, t2 = g["t1"], g["t2"]
        if seed.get(t2, 99) < seed.get(t1, 99):
            t1, t2 = t2, t1
        ta, tb = teams[t1], teams[t2]
        aa, ab = agg.get(t1, {}), agg.get(t2, {})
        out.append({
            "week": week,
            "team_a": ta["team_name"],
            "owner_a": ta["owner"],
            "record_a": aa.get("record", "0-0"),
            "team_b": tb["team_name"],
            "owner_b": tb["owner"],
            "record_b": ab.get("record", "0-0"),
        })
    return out



# ---------------------------------------------------------------------------
# Playoffs (Bylaws 1.7): 2-week rounds, highest combined score advances.
# Wild Card (2-7 seeds; 1 seed bye): 2v7, 3v6, 4v5. Semis: 1 seed vs LOWEST remaining seed, other two meet.
# Sleeper's winners_bracket is not resolved this way, so the pairings are derived here.
# Toilet Bowl (losers bracket): the LOWER combined score advances; pairings come from Sleeper's losers_bracket.
# ---------------------------------------------------------------------------

def _round_weeks(settings, pstart):
    return {1: [pstart, pstart + 1], 2: [pstart + 2, pstart + 3], 3: [pstart + 4, pstart + 5]}


def _leg_pts(weekly_all, rid, weeks):
    legs = []
    for w in weeks:
        info = weekly_all.get(w, {}).get(rid)
        legs.append(info["points"] if info else None)
    return legs


def _mk_game(weekly_all, name, bracket, weeks, a, b, seed_a=None, seed_b=None, low_advances=False):
    la, lb_ = _leg_pts(weekly_all, a, weeks), _leg_pts(weekly_all, b, weeks)
    done = all(x is not None for x in la + lb_)
    ta = r2(sum(x for x in la if x is not None))
    tb = r2(sum(x for x in lb_ if x is not None))
    winner = adv = None
    if done:
        if ta != tb:
            hi = a if ta > tb else b
            lo = b if ta > tb else a
            winner = hi
            adv = lo if low_advances else hi
        else:
            adv = winner = None  # tie: not defined in the bylaws
    return {"round": name, "bracket": bracket, "weeks": weeks, "a": a, "b": b,
            "seed_a": seed_a, "seed_b": seed_b, "legs_a": la, "legs_b": lb_,
            "total_a": ta, "total_b": tb, "complete": done, "winner": winner, "advances": adv}


def build_bracket(teams, agg, weekly_all, settings, winners_bracket, losers_bracket):
    pstart = PLAYOFF_START_WEEK
    rw = _round_weeks(settings, pstart)
    ranked = sorted(agg, key=lambda rid: (agg[rid]["wins"], agg[rid]["pf"]), reverse=True)
    seed = {rid: i for i, rid in enumerate(ranked, 1)}
    by_seed = {i: rid for rid, i in seed.items()}
    games = []
    # Wild Card
    wc = [_mk_game(weekly_all, "Wild Card", "playoffs", rw[1], by_seed[a], by_seed[b], a, b) for a, b in ((2, 7), (3, 6), (4, 5))]
    games += wc
    # Semifinals
    if all(g["complete"] and g["winner"] for g in wc):
        alive = sorted([g["winner"] for g in wc], key=lambda rid: seed[rid])
        low = alive[-1]
        rest = alive[:-1]
        pairs = [(by_seed[1], low), (rest[0], rest[1])]
    else:
        pairs = []
    sf = [_mk_game(weekly_all, "Semifinals", "playoffs", rw[2], a, b, seed[a], seed[b]) for a, b in pairs]
    games += sf
    # Final / 3rd place (only once both semis are decided)
    if sf and all(g["complete"] and g["winner"] for g in sf):
        w1, w2 = sf[0]["winner"], sf[1]["winner"]
        l1 = sf[0]["a"] if sf[0]["winner"] == sf[0]["b"] else sf[0]["b"]
        l2 = sf[1]["a"] if sf[1]["winner"] == sf[1]["b"] else sf[1]["b"]
        games.append(_mk_game(weekly_all, "Championship", "playoffs", rw[3], w1, w2, seed[w1], seed[w2]))
        games.append(_mk_game(weekly_all, "3rd Place", "playoffs", rw[3], l1, l2, seed[l1], seed[l2]))
    # 5th place semifinal / game (Sleeper winners-bracket placement games; the two Wild Card losers
    # who are not the bye team play, the other WC loser waits). NOT part of the title bracket.
    wb_by_r = {}
    for g in winners_bracket or []:
        wb_by_r.setdefault(g.get("r"), []).append(g)
    for g in wb_by_r.get(2, []):
        a, b = g.get("t1"), g.get("t2")
        if a and b and {a, b}.isdisjoint({x for gm in sf for x in (gm["a"], gm["b"])}):
            games.append(_mk_game(weekly_all, "5th Place Semifinal", "placement", rw[2], a, b, seed.get(a), seed.get(b)))
    # 5th Place game (Weeks 16-17): winner of the 5th Place Semifinal vs the Wild Card loser who sat
    # out that semifinal (Sleeper's p=5 game). Placement, not part of the title bracket.
    fifth_semi = [g for g in games if g["round"] == "5th Place Semifinal"]
    if len(fifth_semi) == 1 and fifth_semi[0]["complete"] and fifth_semi[0]["winner"]:
        fs = fifth_semi[0]
        wc_losers = [(g["b"] if g["winner"] == g["a"] else g["a"]) for g in wc if g["complete"] and g["winner"]]
        waiting = [rid for rid in wc_losers if rid not in (fs["a"], fs["b"])]
        if len(wc_losers) == 3 and len(waiting) == 1:
            a, b = waiting[0], fs["winner"]
            games.append(_mk_game(weekly_all, "5th Place", "placement", rw[3], a, b, seed.get(a), seed.get(b)))
    # Toilet Bowl from Sleeper's losers bracket (lower total advances)
    lr = {}
    for g in losers_bracket or []:
        lr.setdefault(g.get("r"), []).append(g)
    names = {1: "Toilet Bowl Round 1", 2: "Toilet Bowl Semifinals"}
    for r_, gs in sorted(lr.items()):
        for g in gs:
            a, b = g.get("t1"), g.get("t2")
            if a and b and r_ in (1, 2):
                games.append(_mk_game(weekly_all, names[r_], "toilet_bowl", rw[r_], a, b, seed.get(a), seed.get(b), low_advances=True))
    # Toilet Bowl Final (Weeks 16-17, Sleeper p=1): the two Toilet Bowl Semifinal advancers (lower
    # totals). The lower scorer of the final is the Toilet Bowl champ.
    tb_semis = [g for g in games if g["round"] == "Toilet Bowl Semifinals"]
    final_entries = [g for g in lr.get(3, []) if g.get("p") == 1]
    if len(tb_semis) == 2 and len(final_entries) == 1 and all(g["complete"] and g["advances"] for g in tb_semis):
        adv = []
        for src in (final_entries[0].get("t1_from") or {}, final_entries[0].get("t2_from") or {}):
            m = src.get("w")
            g = next((x for x in lr.get(2, []) if x.get("m") == m), None)
            if g is not None:
                hit = [s for s in tb_semis if {s["a"], s["b"]} == {g.get("t1"), g.get("t2")}]
                if len(hit) == 1:
                    adv.append(hit[0]["advances"])
        if len(adv) != 2:
            adv = [s["advances"] for s in tb_semis]
        if len(set(adv)) == 2:
            a, b = adv
            games.append(_mk_game(weekly_all, "Toilet Bowl Final", "toilet_bowl", rw[3], a, b, seed.get(a), seed.get(b), low_advances=True))
    return {"seed": seed, "games": games, "round_weeks": rw}


def playoff_matchup_rows(teams, weekly_po, bracket):
    """Per-leg rows for completed weeks of the title bracket + placement games only
    (toilet bowl lives in playoffs.json). h2h_result is the ROUND result, shown on the final leg."""
    med = {w: next(iter(v.values()))["median"] for w, v in weekly_po.items() if v}
    rows = []
    for g in bracket["games"]:
        if g["bracket"] != "playoffs":
            continue
        for leg, w in enumerate(g["weeks"]):
            if w not in weekly_po:
                continue
            for me, op, k, o in ((g["a"], g["b"], "a", "b"), (g["b"], g["a"], "b", "a")):
                info = weekly_po[w].get(me)
                oinfo = weekly_po[w].get(op)
                if not info or not oinfo:
                    continue
                final_leg = leg == len(g["weeks"]) - 1 and g["complete"]
                res = ""
                if final_leg and g["winner"]:
                    res = "W" if g["winner"] == me else "L"
                rows.append({
                    "week": w,
                    "team_name": teams[me]["team_name"],
                    "owner": teams[me]["owner"],
                    "points": info["points"],
                    "opponent": teams[op]["team_name"],
                    "opponent_points": oinfo["points"],
                    "h2h_result": res,
                    "weekly_median": med.get(w, 0.0),
                    "median_result": "",
                    "playoff": True,
                    "round": g["round"],
                    "leg": leg + 1,
                    "legs": len(g["weeks"]),
                    "seed": g["seed_" + k],
                    "round_total": g["total_" + k],
                    "round_opponent_total": g["total_" + o],
                })
    return rows


def bracket_upcoming(teams, agg, bracket, week):
    out = []
    for g in bracket["games"]:
        if g["bracket"] != "playoffs" or week not in g["weeks"] or g["complete"]:
            continue
        leg = g["weeks"].index(week) + 1
        a, b = g["a"], g["b"]
        out.append({
            "week": week,
            "team_a": teams[a]["team_name"], "owner_a": teams[a]["owner"], "record_a": agg.get(a, {}).get("record", "0-0"),
            "team_b": teams[b]["team_name"], "owner_b": teams[b]["owner"], "record_b": agg.get(b, {}).get("record", "0-0"),
            "round": g["round"], "leg": leg, "legs": len(g["weeks"]),
            "seed_a": g["seed_a"], "seed_b": g["seed_b"],
        })
    return out


def bracket_json(teams, bracket, last_done):
    seeds = sorted(bracket["seed"].items(), key=lambda kv: kv[1])
    def nm(rid):
        return teams[rid]["owner"] if rid else None
    games = []
    for g in bracket["games"]:
        games.append({
            "round": g["round"], "bracket": g["bracket"], "weeks": g["weeks"],
            "team_a": teams[g["a"]]["team_name"], "owner_a": nm(g["a"]), "seed_a": g["seed_a"], "legs_a": g["legs_a"], "total_a": g["total_a"],
            "team_b": teams[g["b"]]["team_name"], "owner_b": nm(g["b"]), "seed_b": g["seed_b"], "legs_b": g["legs_b"], "total_b": g["total_b"],
            "complete": g["complete"], "winner": nm(g["winner"]), "advances": nm(g["advances"]),
        })
    return {
        "season": 2026,
        "note": "Final legs only. Legs still in progress (null) and incomplete rounds are not final. Toilet Bowl: the lower two-week total advances.",
        "completed_through_week": last_done,
        "seeds": [{"seed": i, "owner": teams[rid]["owner"], "team_name": teams[rid]["team_name"]} for rid, i in seeds[:7]],
        "games": games,
    }


def upcoming_pairings(teams, matchup_rows_raw, agg):
    """Build upcoming week pairings from unscored matchup JSON."""
    by_mid = defaultdict(list)
    for r in matchup_rows_raw:
        if r.get("matchup_id") is not None:
            by_mid[r["matchup_id"]].append(r)
    out = []
    # infer week from caller
    return by_mid  # placeholder — filled in main


def record_phase_fn(league: dict | None, winners_bracket: list | None):
    """(week, roster_id) -> 'regular' | 'playoff' | 'consolation' for the current season."""
    settings = (league or {}).get("settings") or {}
    in_wb = RP.winners_bracket_by_week(settings, winners_bracket or [])
    return lambda week, rid: RP.sleeper_phase(week, rid, settings, in_wb)


def season_record_lists(teams, weekly, top_n=10, phase_of=None):
    """Season highs/lows, closest games and blowouts. Consolation games are excluded
    (regular season + winners-bracket games only; see record_phases.py)."""
    phase_of = phase_of or (lambda week, rid: "regular")
    games = []  # one side per H2H
    for week, wk in weekly.items():
        seen = set()
        for rid, info in wk.items():
            opp = info["opp_rid"]
            if opp is None or rid in seen:
                continue
            if not RP.counts_for_records(phase_of(week, rid)):
                continue
            seen.add(rid)
            seen.add(opp)
            a, b = teams[rid], teams[opp]
            pa, pb = info["points"], info["opp_pts"]
            margin = r2(abs(pa - pb))
            # winner-centric and both sides for highs/lows
            games.append({
                "week": week,
                "owner_a": a["owner"],
                "points_a": pa,
                "owner_b": b["owner"],
                "points_b": pb,
                "margin": margin,
                "playoff": phase_of(week, rid) == "playoff",
            })
    # high scores: each team-game as a row
    highs = []
    lows = []
    for week, wk in weekly.items():
        for rid, info in wk.items():
            if info["opp_rid"] is None or not RP.counts_for_records(phase_of(week, rid)):
                continue  # byes / unpaired weeks and consolation games are not record games
            opp = teams.get(info["opp_rid"], {})
            row = {
                "week": week,
                "owner": teams[rid]["owner"],
                "points": info["points"],
                "opponent": opp.get("owner") or "",
                "opponent_points": info["opp_pts"],
                "margin": r2(abs(info["points"] - (info["opp_pts"] or 0))),
                "playoff": phase_of(week, rid) == "playoff",
            }
            highs.append(row)
            lows.append(dict(row))
    highs.sort(key=lambda r: r["points"], reverse=True)
    lows.sort(key=lambda r: r["points"])
    closest = sorted(
        [
            {
                "week": g["week"],
                "owner": g["owner_a"] if g["points_a"] >= g["points_b"] else g["owner_b"],
                "points": max(g["points_a"], g["points_b"]),
                "opponent": g["owner_b"] if g["points_a"] >= g["points_b"] else g["owner_a"],
                "opponent_points": min(g["points_a"], g["points_b"]),
                "margin": g["margin"],
                "playoff": g["playoff"],
            }
            for g in games
        ],
        key=lambda r: r["margin"],
    )
    blowouts = sorted(
        [
            {
                "week": g["week"],
                "owner": g["owner_a"] if g["points_a"] >= g["points_b"] else g["owner_b"],
                "points": max(g["points_a"], g["points_b"]),
                "opponent": g["owner_b"] if g["points_a"] >= g["points_b"] else g["owner_a"],
                "opponent_points": min(g["points_a"], g["points_b"]),
                "margin": g["margin"],
                "playoff": g["playoff"],
            }
            for g in games
        ],
        key=lambda r: r["margin"],
        reverse=True,
    )
    return {
        "high_scores": highs[:top_n],
        "low_scores": lows[:top_n],
        "closest_games": closest[:top_n],
        "blowouts": blowouts[:top_n],
    }


def locked_week3_flex(teams, weekly):
    """LOCKED order + movements; record/pf/pd/streak from results through Week 2."""
    agg = cumulative(weekly, 2)
    computed = {teams[rid]["owner"]: a for rid, a in agg.items()}
    rankings = []
    for rank, owner, movement in LOCKED_WEEK3_FLEX:
        c = computed[owner]
        t = next(t for t in teams.values() if t["owner"] == owner)
        rankings.append({
            "rank": rank,
            "team_name": t["team_name"],
            "owner": owner,
            "record": c["record"],
            "movement": movement,
            "pf": c["pf"],
            "pd": c["pd"],
            "streak": c["streak"],
        })
    climbers = sorted(
        [r for r in rankings if r["movement"] and r["movement"] > 0],
        key=lambda r: r["movement"],
        reverse=True,
    )
    sliders = sorted(
        [r for r in rankings if r["movement"] and r["movement"] < 0],
        key=lambda r: r["movement"],
    )
    return {
        "week": 3,
        "rankings": rankings,
        "climbers": climbers,
        "sliders": sliders,
        "locked": True,
    }


def posted_flex(teams, weekly, board_week: int):
    """Exact posted order; movement vs posted board N-1; stats through N-1."""
    agg = cumulative(weekly, board_week - 1)
    computed = {teams[rid]["owner"]: a for rid, a in agg.items()}
    prev_wk = max((w for w in POSTED_FLEX if w < board_week), default=None)
    prev = {o: i for i, o in enumerate(POSTED_FLEX.get(prev_wk, []), 1)}
    rankings = []
    for rank, owner in enumerate(POSTED_FLEX[board_week], 1):
        c = computed[owner]
        t = next(t for t in teams.values() if t["owner"] == owner)
        mv = (prev[owner] - rank) if owner in prev else None
        record = POSTED_FLEX_RECORDS.get(board_week, {}).get(owner, c["record"])
        rankings.append({"rank": rank, "team_name": t["team_name"], "owner": owner,
                         "record": record, "movement": mv, "pf": c["pf"],
                         "pd": c["pd"], "streak": c["streak"]})
    climbers = sorted([r for r in rankings if r["movement"] and r["movement"] > 0],
                      key=lambda r: r["movement"], reverse=True)
    sliders = sorted([r for r in rankings if r["movement"] and r["movement"] < 0],
                     key=lambda r: r["movement"])
    return {"week": board_week, "rankings": rankings, "climbers": climbers,
            "sliders": sliders, "locked": True}


def build_flex_live(teams, weekly, board_week: int, prev_flex: dict | None, ctx: dict | None = None):
    """board_week N = ranking heading into week N (data through N-1)."""
    through = board_week - 1
    if through < 1:
        return {"week": board_week, "rankings": [], "climbers": [], "sliders": []}
    rows = flex_rank_table(teams, weekly, through, prev_flex, ctx)
    rankings = [
        {
            "rank": r["rank"],
            "team_name": r["team_name"],
            "owner": r["owner"],
            "record": r["record"],
            "movement": r["movement"] if r["movement"] is not None else 0,
            "pf": r["pf"],
            "pd": r["pd"],
            "streak": r["streak"],
        }
        for r in rows
    ]
    climbers = sorted(
        [r for r in rankings if r["movement"] > 0],
        key=lambda r: r["movement"],
        reverse=True,
    )
    sliders = sorted(
        [r for r in rankings if r["movement"] < 0],
        key=lambda r: r["movement"],
    )
    return {
        "week": board_week,
        "rankings": rankings,
        "climbers": climbers,
        "sliders": sliders,
        "locked": False,
    }


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

def resolve_past_owner(season, lid, roster_id, users_by_id, rosters_by_id):
    key = (season, roster_id)
    if key in DEION_ROSTER:
        return DEION_ROSTER[key]
    r = rosters_by_id.get(roster_id) or {}
    oid = r.get("owner_id")
    if not oid:
        return "Deion" if season == 2023 and roster_id == 3 else f"roster-{roster_id}"
    u = users_by_id.get(oid)
    return owner_name(u, oid)


def champions_from_brackets():
    champs = []
    for season, lid in PAST_LEAGUES:
        wb = load_local(HISTORY / f"winners_bracket-{lid}.json")
        if wb is None:
            wb = get_json(f"{BASE}/league/{lid}/winners_bracket")
        users = load_local(HISTORY / f"users-{lid}.json")
        if users is None:
            users = get_json(f"{BASE}/league/{lid}/users") or []
        rosters = load_local(HISTORY / f"rosters-{lid}.json")
        if rosters is None:
            rosters = get_json(f"{BASE}/league/{lid}/rosters") or []
        users_by_id = {u["user_id"]: u for u in users}
        rosters_by_id = {r["roster_id"]: r for r in rosters}
        if not wb:
            continue
        for g in wb:
            if g.get("p") == 1:
                champ_rid = g["w"]
                runner_rid = g["t2"] if g["w"] == g.get("t1") else g.get("t1")
                if runner_rid == champ_rid:
                    runner_rid = g.get("t2")
                champs.append({
                    "season": season,
                    "champion": resolve_past_owner(
                        season, lid, champ_rid, users_by_id, rosters_by_id
                    ),
                    "runner_up": resolve_past_owner(
                        season, lid, runner_rid, users_by_id, rosters_by_id
                    ),
                })
                break
    return champs


def load_career_csv():
    path = HISTORY / "manager_career.csv"
    rows = []
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(row)
    return rows


def load_extremes_csv(name):
    path = HISTORY / name
    rows = []
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(row)
    return rows


def build_history(season_2026_agg, season_records_2026):
    champs = champions_from_brackets()
    career_csv = load_career_csv()

    # Map 2026 H2H + PF onto career
    by_owner_2026 = {}
    for rid, a in season_2026_agg.items():
        # rid -> need owner; passed as dict owner->agg from main
        pass

    # season_2026_agg is owner -> {h2h_w, h2h_l, pf, ...}
    career = []
    for row in career_csv:
        owner = row["manager"]
        seasons = int(row["seasons_played"])
        wins = int(row["h2h_reg_W"])
        losses = int(row["h2h_reg_L"])
        total_pf = float(row["pf_settings"])
        chips = int(row["championships"])
        playoffs = int(row["playoff_appearances"])
        # fold in 2026 to-date for current managers
        if owner in season_2026_agg:
            a = season_2026_agg[owner]
            seasons += 1
            wins += a["h2h_w"]
            losses += a["h2h_l"]
            total_pf = r2(total_pf + a["pf"])
        total_games = wins + losses
        win_pct = r2(wins / total_games) if total_games else 0.0
        career.append({
            "owner": owner,
            "seasons": seasons,
            "wins": wins,
            "losses": losses,
            "win_pct": win_pct,
            "total_pf": r2(total_pf),
            "championships": chips,
            "playoff_appearances": playoffs,
        })
    # Any 2026-only owners not in career csv (shouldn't happen)
    known = {c["owner"] for c in career}
    for owner, a in season_2026_agg.items():
        if owner not in known:
            wg, lg = a["h2h_w"], a["h2h_l"]
            career.append({
                "owner": owner,
                "seasons": 1,
                "wins": wg,
                "losses": lg,
                "win_pct": r2(wg / (wg + lg)) if (wg + lg) else 0.0,
                "total_pf": a["pf"],
                "championships": 0,
                "playoff_appearances": 0,
            })
    career.sort(key=lambda r: (-r["total_pf"], -r["wins"], r["owner"]))

    def hist_high(row):
        return RP.record_score_entry(
            row["season"], row["week"], row["manager"], float(row["points"]), row["opponent"],
            row["playoff_week"] != "0",
        )

    def hist_low(row):
        return hist_high(row)

    def hist_blowout(row):
        return RP.record_game_entry(
            row["season"], row["week"], row["winner"],
            float(row["points_a"]) if row["winner"] == row["manager_a"] else float(row["points_b"]),
            row["manager_b"] if row["winner"] == row["manager_a"] else row["manager_a"],
            float(row["points_b"]) if row["winner"] == row["manager_a"] else float(row["points_a"]),
            float(row["margin"]),
            row["playoff"],
        )

    def hist_closest(row):
        return hist_blowout(row)

    # Past-season extremes: every team-game in team_games.csv except consolation games
    # (records = regular season + winners bracket incl. 3rd/5th-place games; record_phases.py).
    consolation = RP.history_consolation_games(HISTORY)
    record_rows = [r for r in load_extremes_csv("team_games.csv")
                   if (int(r["season"]), int(r["week"]), str(r["matchup_id"])) not in consolation]
    all_high = [hist_high(r) for r in record_rows]
    all_low = [hist_low(r) for r in record_rows]
    pair_rows = [{"season": r["season"], "week": r["week"], "manager_a": r["manager"], "points_a": r["points"],
                  "manager_b": r["opponent"], "points_b": r["opp_points"], "margin": f"{abs(float(r['margin'])):.2f}",
                  "winner": r["manager"], "playoff": r["playoff_week"] != "0"}
                 for r in record_rows if float(r["points"]) > float(r["opp_points"])]
    all_blow = [hist_blowout(r) for r in pair_rows]
    all_close = [hist_closest(r) for r in pair_rows]

    # Merge 2026 season extremes
    for h in season_records_2026["high_scores"]:
        all_high.append(RP.record_score_entry(
            2026, h["week"], h["owner"], h["points"], h["opponent"], h.get("playoff", False),
        ))
    for h in season_records_2026["low_scores"]:
        all_low.append(RP.record_score_entry(
            2026, h["week"], h["owner"], h["points"], h["opponent"], h.get("playoff", False),
        ))
    for h in season_records_2026["blowouts"]:
        all_blow.append(RP.record_game_entry(
            2026, h["week"], h["owner"], h["points"], h["opponent"], h["opponent_points"], h["margin"],
            h.get("playoff", False),
        ))
    for h in season_records_2026["closest_games"]:
        all_close.append(RP.record_game_entry(
            2026, h["week"], h["owner"], h["points"], h["opponent"], h["opponent_points"], h["margin"],
            h.get("playoff", False),
        ))

    # 2022 ESPN (regular season + winners bracket incl. 3rd-place; no consolation)
    all_high.extend(RP.espn_2022_record_scores())
    all_low.extend(RP.espn_2022_record_scores())
    all_blow.extend(RP.espn_2022_record_games())
    all_close.extend(RP.espn_2022_record_games())

    all_high.sort(key=lambda r: r["points"], reverse=True)
    all_low.sort(key=lambda r: r["points"])
    all_blow.sort(key=lambda r: r["margin"], reverse=True)
    all_close.sort(key=lambda r: r["margin"])

    return {
        "champions": champs,
        "career": career,
        "all_time_high_scores": all_high[:15],
        "all_time_low_scores": all_low[:10],
        "biggest_blowouts": all_blow[:15],
        "closest_games": all_close[:15],
        "records_note": RP.RECORDS_NOTE,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Build Flex Appeal site data JSONs")
    ap.add_argument("--keep-flex-rankings", action="store_true",
                    help="Leave data/flex_rankings.json untouched (required for automated weekly runs)")
    args = ap.parse_args()
    keep_flex = args.keep_flex_rankings or os.environ.get("FLEX_KEEP_RANKINGS") == "1"

    print("Flex Appeal site data build")
    print(f"  time: {now_iso()}")

    # --- fetch current league ---
    print("Fetching 2026 league…")
    league = fetch_or_cache(
        f"{BASE}/league/{LEAGUE_ID_2026}",
        CACHE_2026 / "league.json",
    )
    users = fetch_or_cache(
        f"{BASE}/league/{LEAGUE_ID_2026}/users",
        CACHE_2026 / "users.json",
    )
    rosters = fetch_or_cache(
        f"{BASE}/league/{LEAGUE_ID_2026}/rosters",
        CACHE_2026 / "rosters.json",
    )
    nfl = fetch_or_cache(f"{BASE}/state/nfl", CACHE_2026 / "nfl-state.json")

    season = int(league.get("season") or nfl.get("league_season") or 2026)
    settings = league.get("settings") or {}
    global PLAYOFF_START_WEEK
    PLAYOFF_START_WEEK = int(settings.get("playoff_week_start") or 15)
    max_fantasy_week = PLAYOFF_START_WEEK + 5  # 3 two-week playoff rounds (12-17 in 2026)
    display_week = int(nfl.get("display_week") or nfl.get("week") or 1)
    nfl_week = int(nfl.get("week") or display_week)
    season_done = (
        league.get("status") == "complete"
        or nfl.get("season_type") not in (None, "regular")
        or str(nfl.get("season")) != str(season)
    )
    if season_done:
        last_scored = int(settings.get("last_scored_leg") or max_fantasy_week)
        nfl_week = max(nfl_week, last_scored + 1)
        display_week = max(display_week, last_scored)
    fetch_max = min(max(display_week + 1, nfl_week, 4), max_fantasy_week)
    # Fetch matchups for fantasy weeks 1..fetch_max
    matchups_by_week = {}
    for w in range(1, fetch_max + 1):
        data = fetch_or_cache(
            f"{BASE}/league/{LEAGUE_ID_2026}/matchups/{w}",
            CACHE_2026 / f"matchups-w{w}.json",
        )
        if data:
            matchups_by_week[w] = data

    teams = build_teams_universe(users, rosters)
    weekly_all = compute_weekly(teams, matchups_by_week, nfl_week)
    # Standings, streaks, flex inputs and career totals are REGULAR SEASON only (weeks < playoff start).
    weekly = {w: v for w, v in weekly_all.items() if w < PLAYOFF_START_WEEK}
    weekly_po = {w: v for w, v in weekly_all.items() if w >= PLAYOFF_START_WEEK}
    completed_weeks = sorted(weekly.keys())
    through = completed_weeks[-1] if completed_weeks else 0
    last_done = max(weekly_all) if weekly_all else 0
    print(f"  completed weeks: {sorted(weekly_all)}  regular through {through}  nfl_week={nfl_week}  display_week={display_week}")

    # meta
    # current_week = week the league is heading into (upcoming slate)
    site_week = min(last_done + 1, max_fantasy_week) if last_done else display_week
    write_json("meta.json", {
        "season": season,
        "current_week": site_week,
        "last_updated": now_iso(),
        "league_name": "Flex Appeal FFL",
        "regular_season_weeks": PLAYOFF_START_WEEK - 1,
        "completed_through_week": last_done,
    })

    # teams
    teams_json = [
        {
            "owner": t["owner"],
            "short_name": t["short_name"],
            "team_name": t["team_name"],
            "sleeper_handle": t["handle"],
        }
        for t in sorted(teams.values(), key=lambda x: x["owner"])
    ]
    write_json("teams.json", teams_json)

    # standings
    standings = standings_rows(teams, weekly, through) if through else []
    write_json("standings.json", standings)

    # matchups (completed only)
    agg = cumulative(weekly, through) if through else {}
    pstart = PLAYOFF_START_WEEK
    wb_2026 = None
    lb_2026 = None
    if site_week >= pstart or any(w >= pstart for w in weekly_all):
        wb_2026 = fetch_or_cache(f"{BASE}/league/{LEAGUE_ID_2026}/winners_bracket", CACHE_2026 / "winners_bracket.json")
        lb_2026 = get_json(f"{BASE}/league/{LEAGUE_ID_2026}/losers_bracket") or []
    bracket = build_bracket(teams, agg, weekly_all, league.get("settings") or {}, wb_2026, lb_2026) if wb_2026 else None
    mrows = matchup_rows(teams, weekly)
    if bracket:
        mrows += playoff_matchup_rows(teams, weekly_po, bracket)
        mrows.sort(key=lambda r: (r["week"], r["owner"]))
    write_json("matchups.json", mrows)
    if bracket:
        write_json("playoffs.json", bracket_json(teams, bracket, last_done))

    # upcoming: first unscored week with matchup_ids
    upcoming = []
    if site_week >= pstart and bracket:
        # Playoff This Week: bylaws 1.7 bracket (Sleeper's own winners bracket is not resolved correctly)
        upcoming = bracket_upcoming(teams, agg, bracket, site_week)
    else:
        for w in sorted(matchups_by_week):
            if w in weekly:
                continue
            rows = matchups_by_week[w]
            by_mid = defaultdict(list)
            for r in rows:
                if r.get("matchup_id") is not None:
                    by_mid[r["matchup_id"]].append(r)
            for mid in sorted(by_mid):
                pair = by_mid[mid]
                if len(pair) != 2:
                    continue
                a, b = pair
                ta, tb = teams[a["roster_id"]], teams[b["roster_id"]]
                aa = agg.get(a["roster_id"], {})
                ab = agg.get(b["roster_id"], {})
                upcoming.append({
                    "week": w,
                    "team_a": ta["team_name"],
                    "owner_a": ta["owner"],
                    "record_a": aa.get("record", "0-0"),
                    "team_b": tb["team_name"],
                    "owner_b": tb["owner"],
                    "record_b": ab.get("record", "0-0"),
                })
            if upcoming:
                break  # only next upcoming week
    write_json("upcoming.json", upcoming)

    # season records
    season_recs = season_record_lists(teams, weekly_all, phase_of=record_phase_fn(league, wb_2026)) if weekly_all else {
        "high_scores": [], "low_scores": [], "closest_games": [], "blowouts": []
    }
    write_json("season_records.json", season_recs)

    # flex rankings
    # Board week N = ranking heading into week N (results through N-1).
    # Prefer completed-data-driven week over Sleeper display_week (can lag Tue AM).
    # Week 3 board is LOCKED per league decision.
    board_week = (through + 1) if through else display_week
    # Playoffs: results past the regular season no longer advance board_week, so a
    # later posted board (<= FLEX_PUBLISH_MAX_BOARD) becomes the live board.
    later_posted = [w for w in POSTED_FLEX
                    if w > board_week and FLEX_PUBLISH_MAX_BOARD is not None
                    and w <= FLEX_PUBLISH_MAX_BOARD]
    if later_posted:
        board_week = max(later_posted)
    if keep_flex:
        print("  Flex rankings preserved (--keep-flex-rankings); existing flex_rankings.json left as-is")
        flex = None
    elif (FLEX_PUBLISH_MAX_BOARD is not None and board_week > FLEX_PUBLISH_MAX_BOARD
            and FLEX_PUBLISH_MAX_BOARD in POSTED_FLEX and FLEX_PUBLISH_MAX_BOARD >= 5):
        # latest posted board stays live until the next one is posted
        flex = posted_flex(teams, weekly, FLEX_PUBLISH_MAX_BOARD)
    elif FLEX_PUBLISH_MAX_BOARD is not None and board_week > FLEX_PUBLISH_MAX_BOARD:
        print(f"  Flex rankings ON HOLD: not publishing Week {board_week} board "
              f"(max {FLEX_PUBLISH_MAX_BOARD}); existing flex_rankings.json left as-is")
        flex = None
    elif board_week == 3 and through >= 2:
        flex = locked_week3_flex(teams, weekly)
    elif board_week in POSTED_FLEX and board_week >= 5:
        flex = posted_flex(teams, weekly, board_week)
    elif _flex is None:
        print("  private flex module unavailable; existing flex_rankings.json left as-is")
        flex = None
    else:
        ctx = {"matchups_by_week": matchups_by_week,
               "get_stats": lambda w: fetch_week_stats(season, w)}
        # previous board for movement: posted board if recorded, else recompute
        prev = None
        if (board_week - 1) in POSTED_FLEX:
            prev = {o: i for i, o in enumerate(POSTED_FLEX[board_week - 1], 1)}
        elif board_week >= 3 and through >= board_week - 2:
            prev_rows = flex_rank_table(teams, weekly, board_week - 2, None, ctx)
            prev = {r["owner"]: r["rank"] for r in prev_rows}
        flex = build_flex_live(teams, weekly, board_week, prev, ctx)
    if flex is not None:
        write_json("flex_rankings.json", flex)
    else:
        flex = json.loads((OUT / "flex_rankings.json").read_text())

    # history (include 2026 to date)
    by_owner_agg = {}
    if through:
        full_agg = cumulative(weekly, through)
        for rid, t in teams.items():
            if rid in full_agg:
                by_owner_agg[t["owner"]] = full_agg[rid]
    history = build_history(by_owner_agg, season_recs)
    write_json("history.json", history)

    # validate
    print("\nValidation:")
    assert len(teams_json) == 12, f"expected 12 teams, got {len(teams_json)}"
    assert len(standings) == 12, f"expected 12 standings, got {len(standings)}"
    if flex["rankings"]:
        assert len(flex["rankings"]) == 12
    for name in (
        "meta.json", "flex_rankings.json", "standings.json", "matchups.json",
        "upcoming.json", "season_records.json", "history.json", "teams.json",
    ):
        json.loads((OUT / name).read_text())
    print("  JSON parse OK; 12 teams OK")
    print("  Champions:", history["champions"])
    print("  Flex week:", flex.get("week"), "locked=", flex.get("locked"))
    print("Done.")


if __name__ == "__main__":
    main()
