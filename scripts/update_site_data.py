#!/usr/bin/env python3
"""Unified Flex Appeal FFL site-data updater (daily and weekly modes).

Modes:
  daily   Run build_transactions.py --no-failed-claims and build_team_needs.py.
          Commits only data/transactions.json and data/team_needs.json if
          substantive (non-timestamp) changes occurred.
  weekly  Run build_site_data.py --keep-flex-rankings, apply_history_overrides.py,
          build_h2h.py, build_team_stats.py, and build_all_time_stats.py.
          Never modifies Flex Rankings, newsletters, podcast data, or PDFs.
          Commits only substantively changed weekly data/*.json files.

Stdlib only. Designed to run both in GitHub Actions (without /workspace) and
directly on the box (safely ignoring unrelated dirty files).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TZ = ZoneInfo("America/Phoenix")

DAILY_FILES = [
    "data/transactions.json",
    "data/team_needs.json",
]

WEEKLY_FILES = [
    "data/meta.json",
    "data/teams.json",
    "data/standings.json",
    "data/matchups.json",
    "data/playoffs.json",
    "data/upcoming.json",
    "data/season_records.json",
    "data/history.json",
    "data/h2h_all_time.json",
    "data/team_stats.json",
    "data/all_time_stats.json",
]

# Files that automated runs must NEVER modify.
PROTECTED_FILES = [
    "data/flex_rankings.json",
    "data/rankings_history.json",
    "data/newsletters.json",
    "data/podcast_extra.json",
    "assets/Flex_Appeal_All_Time_Stats.pdf",
    "assets/Flex_Appeal_H2H_All_Time.pdf",
    "assets/Flex_Appeal_Rankings_History.pdf",
]

TIMESTAMP_KEYS = {"last_updated", "updated_at", "generated_at"}
FORBIDDEN_KEYS = {"formula_weights", "flex_formula_private", "component_ranks", "failed_claims"}


def sha256_bytes(data: bytes | None) -> str | None:
    if data is None:
        return None
    return hashlib.sha256(data).hexdigest()


def snapshot_files(rel_paths: list[str]) -> dict[str, bytes | None]:
    snap: dict[str, bytes | None] = {}
    for rel in rel_paths:
        p = ROOT / rel
        snap[rel] = p.read_bytes() if p.exists() else None
    return snap


def restore_files(snap: dict[str, bytes | None], only: list[str] | None = None) -> None:
    keys = only if only is not None else list(snap.keys())
    for rel in keys:
        p = ROOT / rel
        raw = snap.get(rel)
        if raw is None:
            if p.exists():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)


def strip_timestamps(obj):
    if isinstance(obj, dict):
        return {k: strip_timestamps(v) for k, v in obj.items() if k not in TIMESTAMP_KEYS}
    if isinstance(obj, list):
        return [strip_timestamps(x) for x in obj]
    return obj


def has_substantive_json_diff(before_bytes: bytes | None, after_bytes: bytes | None) -> bool:
    if before_bytes is None and after_bytes is None:
        return False
    if before_bytes is None or after_bytes is None:
        return True
    if before_bytes == after_bytes:
        return False
    try:
        b_obj = strip_timestamps(json.loads(before_bytes.decode("utf-8")))
        a_obj = strip_timestamps(json.loads(after_bytes.decode("utf-8")))
        return b_obj != a_obj
    except Exception:
        return True


def run_cmd(cmd: list[str], env: dict[str, str] | None = None, verbose: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if verbose:
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
    return proc


def git_pull_ff(verbose: bool = False) -> None:
    # Fetch and fast-forward main without touching unrelated dirty files.
    r1 = run_cmd(["git", "fetch", "origin", "main"], verbose=verbose)
    if r1.returncode != 0:
        raise RuntimeError(f"git fetch failed: {r1.stderr.strip() or r1.stdout.strip()}")
    r2 = run_cmd(["git", "merge", "--ff-only", "FETCH_HEAD"], verbose=verbose)
    if r2.returncode != 0:
        raise RuntimeError(f"git merge --ff-only failed: {r2.stderr.strip() or r2.stdout.strip()}")


def scan_forbidden(obj, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FORBIDDEN_KEYS:
                hits.append(f"{path}.{k}" if path else k)
            hits.extend(scan_forbidden(v, f"{path}.{k}" if path else k))
    elif isinstance(obj, list):
        for i, x in enumerate(obj):
            hits.extend(scan_forbidden(x, f"{path}[{i}]"))
    return hits


def check_protected(protected_snap: dict[str, bytes | None]) -> None:
    for rel, before in protected_snap.items():
        p = ROOT / rel
        after = p.read_bytes() if p.exists() else None
        if sha256_bytes(before) != sha256_bytes(after):
            raise RuntimeError(f"Protected file was modified: {rel}")


def check_daily() -> None:
    tx_path = ROOT / "data/transactions.json"
    tn_path = ROOT / "data/team_needs.json"
    if not tx_path.exists() or not tn_path.exists():
        raise RuntimeError("Missing daily output file(s)")

    tx = json.loads(tx_path.read_text(encoding="utf-8"))
    tn = json.loads(tn_path.read_text(encoding="utf-8"))

    # Team needs must have 12 teams
    teams = tn.get("teams")
    if not isinstance(teams, list) or len(teams) != 12:
        raise RuntimeError(f"data/team_needs.json expected 12 teams, got {len(teams) if isinstance(teams, list) else type(teams)}")

    # Transactions must NOT contain any failed/losing FAAB bids
    if "failed_claims" in tx and tx["failed_claims"]:
        raise RuntimeError("data/transactions.json contains failed_claims")
    if "failed_claims" in tx:
        raise RuntimeError("data/transactions.json must not include failed_claims key")
    if tx.get("include_failed_claims"):
        raise RuntimeError("data/transactions.json has include_failed_claims=True")
    for item in tx.get("transactions", []):
        if item.get("status") == "failed" or "outbid" in item or "losing_bids" in item:
            raise RuntimeError("data/transactions.json contains failed/outbid waiver data")
    bad_keys = scan_forbidden(tx) + scan_forbidden(tn)
    if bad_keys:
        raise RuntimeError(f"Forbidden key(s) found in daily outputs: {bad_keys[:5]}")


def check_weekly() -> dict:
    parsed: dict[str, object] = {}
    for rel in WEEKLY_FILES:
        p = ROOT / rel
        if not p.exists():
            raise RuntimeError(f"Missing weekly output file: {rel}")
        parsed[rel] = json.loads(p.read_text(encoding="utf-8"))

    # 12 teams checks
    for rel in ("data/teams.json", "data/standings.json"):
        arr = parsed[rel]
        if not isinstance(arr, list) or len(arr) != 12:
            raise RuntimeError(f"{rel} expected 12 entries, got {len(arr) if isinstance(arr, list) else type(arr)}")
    ts = parsed["data/team_stats.json"]
    if not isinstance(ts, dict) or len(ts.get("teams") or []) != 12:
        raise RuntimeError("data/team_stats.json expected 12 teams")
    for phase, part in (ts.get("splits") or {}).items():
        if part.get("through_week") and len(part.get("teams") or []) != 12:
            raise RuntimeError(f"data/team_stats.json {phase} split expected 12 teams")

    # Derek Bock stays in Legacy Managers (h2h) and in 2026 teams/standings
    h2h = parsed["data/h2h_all_time.json"]
    derek_h2h = [m for m in h2h.get("managers", []) if m.get("id") == "derek"]
    if len(derek_h2h) != 1 or derek_h2h[0].get("current") is not False:
        raise RuntimeError(f"Derek Bock must remain Legacy (current=False) in h2h_all_time.json, got {derek_h2h}")
    if not any(t.get("owner") == "Derek Bock" for t in parsed["data/teams.json"]):
        raise RuntimeError("Derek Bock missing from 2026 data/teams.json")
    if not any(s.get("owner") == "Derek Bock" for s in parsed["data/standings.json"]):
        raise RuntimeError("Derek Bock missing from 2026 data/standings.json")

    # Score override: Brett 2025 Week 5 = 107.58
    brett_w5 = [
        g for g in h2h.get("games", [])
        if str(g.get("season")) == "2025" and str(g.get("weeks")) == "5" and "brett" in (g.get("a"), g.get("b"))
    ]
    if len(brett_w5) != 1:
        raise RuntimeError(f"Expected 1 Brett 2025 wk5 game in h2h_all_time.json, found {len(brett_w5)}")
    g = brett_w5[0]
    brett_pts = g["a_pts"] if g["a"] == "brett" else g["b_pts"]
    if abs(float(brett_pts) - 107.58) > 0.001:
        raise RuntimeError(f"Brett 2025 wk5 score override failed: got {brett_pts}, expected 107.58")
    hist = parsed["data/history.json"]
    if not any("2025 wk5" in s and "107.58" in s for s in hist.get("score_overrides_applied", [])):
        raise RuntimeError("data/history.json missing 2025 wk5 107.58 score override")

    # Playoffs pending/complete invariants
    po = parsed["data/playoffs.json"]
    champ_game = None
    tb_final = None
    for gm in po.get("games", []):
        legs = (gm.get("legs_a") or []) + (gm.get("legs_b") or [])
        has_null = any(x is None for x in legs)
        if has_null and (gm.get("complete") or gm.get("winner") is not None or gm.get("advances") is not None):
            raise RuntimeError(f"Incomplete playoff game awarded result: {gm}")
        if gm.get("round") == "Championship":
            champ_game = gm
        if gm.get("round") == "Toilet Bowl Final":
            tb_final = gm

    titles_2026 = [t for t in h2h.get("title_games", []) if str(t.get("season")) == "2026"]
    if champ_game and not champ_game.get("complete"):
        if titles_2026:
            raise RuntimeError(f"Championship incomplete but 2026 title awarded in h2h_all_time.json: {titles_2026}")
    elif champ_game and champ_game.get("complete"):
        if len(titles_2026) != 1:
            raise RuntimeError(f"Championship complete but expected 1 2026 title in h2h_all_time.json, got {titles_2026}")

    ats = parsed["data/all_time_stats.json"]
    tb_2026 = [c for c in ats.get("toilet_bowl_champions", []) if int(c.get("season", 0)) == 2026]
    if tb_final and not tb_final.get("complete"):
        if tb_2026:
            raise RuntimeError(f"Toilet Bowl Final incomplete but 2026 TB champ awarded: {tb_2026}")
    elif tb_final and tb_final.get("complete"):
        if len(tb_2026) != 1:
            raise RuntimeError(f"Toilet Bowl Final complete but expected 1 2026 TB champ, got {tb_2026}")

    # Forbidden keys and BPL guard
    for rel, obj in parsed.items():
        bad = scan_forbidden(obj)
        if bad:
            raise RuntimeError(f"Forbidden key(s) in {rel}: {bad[:5]}")
        raw = (ROOT / rel).read_text(encoding="utf-8")
        if "Big Penis" in raw or "BPL 3.0" in raw:
            raise RuntimeError(f"BPL reference found in {rel}")

    return parsed["data/meta.json"]


def run_builders(mode: str, verbose: bool = False) -> None:
    env = os.environ.copy()
    # Hard guard: never load private flex formula in automated runs
    env["FLEX_KEEP_RANKINGS"] = "1"
    env["FLEX_PRIVATE_DIR"] = "/nonexistent-flex-private-disabled"

    if mode == "daily":
        steps = [
            [sys.executable, "build_transactions.py", "--no-failed-claims"],
            [sys.executable, "build_team_needs.py"],
        ]
    elif mode == "weekly":
        steps = [
            [sys.executable, "build_site_data.py", "--keep-flex-rankings"],
            [sys.executable, "apply_history_overrides.py"],
            [sys.executable, "build_h2h.py"],
            [sys.executable, "build_team_stats.py"],
            [sys.executable, "build_all_time_stats.py"],
        ]
    else:
        raise ValueError(f"Unknown mode: {mode}")

    for cmd in steps:
        res = run_cmd(cmd, env=env, verbose=verbose)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            tail = "\n".join(detail.splitlines()[-15:])
            raise RuntimeError(f"Builder failed ({' '.join(cmd[1:])}, exit {res.returncode}): {tail}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Flex Appeal site data refresh (daily or weekly)")
    ap.add_argument("--mode", choices=("daily", "weekly"), required=True)
    ap.add_argument("--pull", action="store_true", help="Fetch and fast-forward origin/main before building")
    ap.add_argument("--push", action="store_true", help="Push commit to origin/main when substantive changes occur")
    ap.add_argument("--dry-run", action="store_true", help="Run builders and checks without committing or pushing")
    ap.add_argument("--keep-dry-run-files", action="store_true",
                    help="With --dry-run, keep generated files on disk for inspection (default restores timestamp-only files)")
    ap.add_argument("--verbose", action="store_true", help="Print child builder output")
    args = ap.parse_args()

    managed = DAILY_FILES if args.mode == "daily" else WEEKLY_FILES

    if args.pull:
        try:
            git_pull_ff(verbose=args.verbose)
        except Exception as exc:
            print(f"ERROR {args.mode}: {exc}", file=sys.stderr)
            return 1

    managed_snap = snapshot_files(managed)
    protected_snap = snapshot_files(PROTECTED_FILES)

    try:
        run_builders(args.mode, verbose=args.verbose)
        check_protected(protected_snap)
        meta = None
        if args.mode == "daily":
            check_daily()
        else:
            meta = check_weekly()
    except Exception as exc:
        # Roll back all managed files so published data is never left half-written.
        restore_files(managed_snap)
        restore_files(protected_snap)
        print(f"ERROR {args.mode}: {exc}", file=sys.stderr)
        return 1

    changed: list[str] = []
    timestamp_only: list[str] = []
    for rel in managed:
        after = (ROOT / rel).read_bytes() if (ROOT / rel).exists() else None
        if has_substantive_json_diff(managed_snap[rel], after):
            changed.append(rel)
        elif managed_snap[rel] != after:
            timestamp_only.append(rel)

    if timestamp_only and not (args.dry_run and args.keep_dry_run_files):
        restore_files(managed_snap, only=timestamp_only)

    if not changed:
        print(f"OK {args.mode}: no substantive changes (skipped commit)")
        return 0

    if args.dry_run:
        print(f"OK {args.mode} (dry-run): {len(changed)} file(s) changed: {', '.join(changed)}")
        return 0

    # Stage ONLY substantively changed managed files by explicit path.
    add_res = run_cmd(["git", "add", "--", *changed], verbose=args.verbose)
    if add_res.returncode != 0:
        print(f"ERROR {args.mode}: git add failed: {add_res.stderr.strip()}", file=sys.stderr)
        return 1

    # Verify nothing else is staged.
    staged = run_cmd(["git", "diff", "--cached", "--name-only"])
    staged_files = [ln.strip() for ln in staged.stdout.splitlines() if ln.strip()]
    unexpected = [f for f in staged_files if f not in set(managed)]
    if unexpected:
        run_cmd(["git", "reset", "HEAD", "--", *unexpected])
        print(f"ERROR {args.mode}: unexpected staged files aborted commit: {unexpected}", file=sys.stderr)
        return 1
    if not staged_files:
        print(f"OK {args.mode}: no staged changes (skipped commit)")
        return 0

    today_str = datetime.now(TZ).strftime("%b %d, %Y").replace(" 0", " ")
    if args.mode == "daily":
        msg = f"Daily Roster Moves refresh ({today_str})"
    else:
        wk = (meta or {}).get("completed_through_week")
        msg = f"Weekly site data refresh (through Week {wk}, {today_str})" if wk else f"Weekly site data refresh ({today_str})"

    commit_res = run_cmd(["git", "commit", "-m", msg, "--", *staged_files], verbose=args.verbose)
    if commit_res.returncode != 0:
        print(f"ERROR {args.mode}: git commit failed: {commit_res.stderr.strip() or commit_res.stdout.strip()}", file=sys.stderr)
        return 1

    sha = run_cmd(["git", "rev-parse", "--short", "HEAD"]).stdout.strip()

    if args.push:
        push_res = run_cmd(["git", "push", "origin", "main"], verbose=args.verbose)
        if push_res.returncode != 0:
            print(f"ERROR {args.mode}: committed {sha} but git push failed: {push_res.stderr.strip()}", file=sys.stderr)
            return 1
        print(f"OK {args.mode}: updated {', '.join(staged_files)} (committed {sha}, pushed)")
    else:
        print(f"OK {args.mode}: updated {', '.join(staged_files)} (committed {sha}, local only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
