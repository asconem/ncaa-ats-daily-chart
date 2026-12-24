#!/usr/bin/env python3
"""Repeatable offline ATS archive audit: Generation-2 fades, watchlists, baselines, monthly & spread splits."""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.archive import (
    ArchiveStore,
    DISCOVERY_CUTOFF_DATE,
    FROZEN_PATTERN_SPECS,
    GEN2_CUTOFF_DATE,
    _compute_pattern_stats,
    compute_edge_stats,
    compute_slate_baselines,
    enrich_graded_rows_with_streaks,
)


def _z_and_p(wins: int, losses: int):
    n = wins + losses
    if not n:
        return 0.0, 1.0
    z = (wins - 0.5 * n) / (0.5 * math.sqrt(n))
    p = math.erfc(abs(z) / math.sqrt(2))
    return round(z, 2), round(p, 3)


def _format_stats_line(label: str, stats: dict, width: int = 46) -> str:
    w, l, p = stats["wins"], stats["losses"], stats["pushes"]
    n = w + l
    wp = f"{stats['win_pct']:5.1f}%" if stats["win_pct"] is not None else "   —  "
    roi = f"{stats['roi_110']:+6.1f}%" if stats["roi_110"] is not None else "    —  "
    units = f"{stats['units_110']:+6.1f}u" if n else "  0.0u"
    avgm = f"{stats['avg_ats_margin']:+5.2f}" if stats["avg_ats_margin"] is not None else "   — "
    z, pval = _z_and_p(w, l)
    return (
        f"{label:<{width}} | {w:3d}-{l:3d}-{p:2d} (n={n:4d}) | {wp} "
        f"| ROI {roi} ({units}) | AvgM {avgm} | z={z:+5.2f} p={pval:.3f}"
    )


def _spread_band(spread):
    if spread is None:
        return "No Line"
    mag = abs(spread)
    if mag == 0:
        return "0.0 (PK)"
    if mag <= 3.5:
        return "0.5 - 3.5"
    if mag <= 7.5:
        return "4.0 - 7.5"
    if mag <= 12.5:
        return "8.0 - 12.5"
    if mag <= 19.5:
        return "13.0 - 19.5"
    return "20.0+"


def build_report(
    directory: Path = None,
    cutoff: str = DISCOVERY_CUTOFF_DATE,
    gen2_cutoff: str = GEN2_CUTOFF_DATE,
    min_team_games: int = 5,
) -> dict:
    store = ArchiveStore(directory=directory, github_token="")
    analysis = store.compute_archive_analysis()
    dates = sorted(
        p.stem for p in store.directory.glob("????-??-??.json")
    ) if store.directory and store.directory.exists() else []

    dated_day_rows = []
    for day in dates:
        loaded = store.load_day(day, _skip_github=True)
        if loaded:
            dated_day_rows.append((day, loaded["rows"]))

    graded_with_date = enrich_graded_rows_with_streaks(dated_day_rows)
    by_month = defaultdict(list)
    for row in graded_with_date:
        by_month[row["_date"][:7]].append(row)

    disc_rows = [r for r in graded_with_date if r["_date"] <= cutoff]
    val_rows = [r for r in graded_with_date if cutoff < r["_date"] <= gen2_cutoff]
    fwd_rows = [r for r in graded_with_date if r["_date"] > gen2_cutoff]

    monthly = {month: compute_edge_stats(rows) for month, rows in sorted(by_month.items())}
    bands = ["0.0 (PK)", "0.5 - 3.5", "4.0 - 7.5", "8.0 - 12.5", "13.0 - 19.5", "20.0+"]
    spread_splits = {
        band: compute_edge_stats([r for r in graded_with_date if _spread_band(r.get("_market_spread")) == band])
        for band in bands
    }

    by_picked_team = defaultdict(list)
    by_faded_team = defaultdict(list)
    for row in graded_with_date:
        side = row.get("_market_side")
        if side == "away":
            pick_team, fade_team = row.get("Away"), row.get("Home")
        elif side == "home":
            pick_team, fade_team = row.get("Home"), row.get("Away")
        else:
            continue
        if pick_team:
            by_picked_team[pick_team].append(row)
        if fade_team:
            by_faded_team[fade_team].append(row)

    def _rank_teams(mapping):
        scored = [
            (team, compute_edge_stats(items))
            for team, items in mapping.items()
            if (len(items) >= min_team_games)
        ]
        scored.sort(key=lambda item: (item[1]["win_pct"] or 0.0, item[1]["graded_games"]), reverse=True)
        return scored

    ranked_picks = _rank_teams(by_picked_team)
    ranked_fades = _rank_teams(by_faded_team)

    custom_patterns = {
        label: {
            "category": category,
            "action": "fade" if invert else "pick",
            "overall": _compute_pattern_stats(graded_with_date, pred, invert=invert),
            "discovery": _compute_pattern_stats(disc_rows, pred, invert=invert),
            "validation": _compute_pattern_stats(val_rows, pred, invert=invert),
            "forward": _compute_pattern_stats(fwd_rows, pred, invert=invert),
        }
        for label, category, invert, pred in FROZEN_PATTERN_SPECS
    }

    return {
        "cutoff": cutoff,
        "gen2_cutoff": gen2_cutoff,
        "days_archived": analysis["days_archived"],
        "overall": compute_edge_stats(graded_with_date),
        "discovery": {
            "overall": compute_edge_stats(disc_rows),
            "baselines": compute_slate_baselines(disc_rows),
        },
        "validation": {
            "overall": compute_edge_stats(val_rows),
            "baselines": compute_slate_baselines(val_rows),
        },
        "forward": {
            "overall": compute_edge_stats(fwd_rows),
            "baselines": compute_slate_baselines(fwd_rows),
        },
        "baselines": compute_slate_baselines(graded_with_date),
        "side_role": analysis["side_role"],
        "avg_conf": analysis["avg_conf"],
        "market_role": analysis["market_role"],
        "ats_direction": analysis["ats_direction"],
        "monthly": monthly,
        "spread_splits": spread_splits,
        "frozen_patterns": custom_patterns,
        "hottest_picks": dict(ranked_picks[:10]),
        "coldest_picks": dict(ranked_picks[-10:]),
        "best_fades": dict(ranked_fades[:10]),
    }


def print_report(report: dict) -> None:
    cutoff = report["cutoff"]
    gen2 = report["gen2_cutoff"]
    print(f"=== NCAA D1 ATS ARCHIVE AUDIT (Gen-1: {cutoff} | Gen-2: {gen2} | Days: {report['days_archived']}) ===")
    print(_format_stats_line("Cumulative Chart Picks", report["overall"]))
    print(_format_stats_line(f"Early Discovery (<= {cutoff})", report["discovery"]["overall"]))
    print(_format_stats_line(f"Mid-Dec OOS ({cutoff} < d <= {gen2})", report["validation"]["overall"]))
    print(_format_stats_line(f"Gen-2 Forward OOS (> {gen2})", report["forward"]["overall"]))

    print("\n--- UNCONDITIONAL SLATE BASELINES (Cumulative) ---")
    for label, stats in report["baselines"].items():
        print(_format_stats_line(label, stats))

    print(f"\n--- GEN-2 TRACKED PATTERNS: EARLY DISCOVERY (<= {cutoff}) ---")
    for label, entry in report["frozen_patterns"].items():
        tag = f"[{entry['category'].upper()}] {label}"
        print(_format_stats_line(tag, entry["discovery"], width=76))

    print(f"\n--- GEN-2 TRACKED PATTERNS: MID-DEC OOS ({cutoff} < d <= {gen2}) ---")
    for label, entry in report["frozen_patterns"].items():
        tag = f"[{entry['category'].upper()}] {label}"
        print(_format_stats_line(tag, entry["validation"], width=76))

    if report["forward"]["overall"]["graded_games"]:
        print(f"\n--- GEN-2 TRACKED PATTERNS: FORWARD OOS (> {gen2}) ---")
        for label, entry in report["frozen_patterns"].items():
            tag = f"[{entry['category'].upper()}] {label}"
            print(_format_stats_line(tag, entry["forward"], width=76))

    print("\n--- GEN-2 TRACKED PATTERNS: CUMULATIVE (-110 ACTION PERSPECTIVE) ---")
    for label, entry in report["frozen_patterns"].items():
        tag = f"[{entry['category'].upper()}] {label}"
        print(_format_stats_line(tag, entry["overall"], width=76))

    print("\n--- SIDE x ROLE (Cumulative Chart Picks) ---")
    for label, stats in report["side_role"].items():
        print(_format_stats_line(label, stats))

    print("\n--- BY MONTH (Chart Picks) ---")
    for month, stats in report["monthly"].items():
        print(_format_stats_line(month, stats))

    print("\n--- SPREAD MAGNITUDE (Cumulative Chart Picks) ---")
    for band, stats in report["spread_splits"].items():
        if stats["graded_games"]:
            print(_format_stats_line(band, stats))

    if report["hottest_picks"]:
        print("\n--- RECURRING CHART PICKS (Descriptive Only — 50.9% OOS Non-Persistent) ---")
        for team, stats in report["hottest_picks"].items():
            print(_format_stats_line(f"PICK: {team}", stats))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, default=None, help="Override data/archive directory")
    parser.add_argument("--cutoff", default=DISCOVERY_CUTOFF_DATE, help="Gen-1 discovery cutoff YYYY-MM-DD")
    parser.add_argument("--gen2-cutoff", default=GEN2_CUTOFF_DATE, help="Gen-2 calibration cutoff YYYY-MM-DD")
    parser.add_argument("--min-team-games", type=int, default=5, help="Minimum appearances for team leaderboards")
    parser.add_argument("--json", action="store_true", help="Emit JSON report instead of formatted tables")
    args = parser.parse_args()

    report = build_report(
        directory=args.archive_dir,
        cutoff=args.cutoff,
        gen2_cutoff=args.gen2_cutoff,
        min_team_games=args.min_team_games,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
