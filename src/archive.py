"""On-demand daily snapshots. No network calls or background work."""
import errno
import json
import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

from src.processor import update_row_scores

DEFAULT_DIRECTORY = Path(__file__).resolve().parent.parent / "data" / "archive"
FALLBACK_DIRECTORY = Path("/tmp/ncaa-ats-daily-chart/archive")
SNAPSHOT_FIELDS = (
    "Market", "_market_side", "_market_team", "_market_abbrev", "_market_spread",
    "_away_spread", "_home_spread", "A Cover %", "H Cover %", "Avg Conf", "ATS +/-",
    "_a_cov_num", "_h_cov_num", "_avg_conf_num", "_ats_pm_num",
    "_away_matched", "_home_matched",
)


def validate_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Date must use YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def today_eastern():
    return datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def compute_day_summary(rows):
    counts = {result: sum(r.get("_ats_result") == result for r in rows)
              for result in ("WIN", "LOSS", "PUSH", "PENDING", "NO_LINE")}
    wins, losses, pushes = counts["WIN"], counts["LOSS"], counts["PUSH"]
    return {"total_games": len(rows), "graded_games": wins + losses + pushes,
            "wins": wins, "losses": losses, "pushes": pushes,
            "pending": counts["PENDING"], "no_line": counts["NO_LINE"],
            "win_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None}


class ArchiveStore:
    def __init__(self, directory=None, fallback_directory=None):
        self.directory = Path(directory) if directory is not None else DEFAULT_DIRECTORY
        self.fallback_directory = (Path(fallback_directory) if fallback_directory is not None
                                   else FALLBACK_DIRECTORY if directory is None else None)
        self._lock = RLock()

    def load_day(self, date_str):
        filename = validate_date(date_str) + ".json"
        # A writable overlay takes precedence over bundled, read-only archives.
        for directory in (self.fallback_directory, self.directory):
            if directory is not None and (directory / filename).exists():
                return json.loads((directory / filename).read_text(encoding="utf-8"))
        return None

    @staticmethod
    def _write(directory, filename, payload):
        directory.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                             suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                json.dump(payload, handle, indent=2, ensure_ascii=False, allow_nan=False)
                handle.write("\n")
            os.replace(temporary, directory / filename)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def save_day(self, date_str, rows, metadata=None):
        filename = validate_date(date_str) + ".json"
        with self._lock:
            old = self.load_day(date_str) or {}
            now = datetime.now(timezone.utc).isoformat()
            payload = {"date": date_str, "created_at": old.get("created_at", now),
                       "updated_at": now, "metadata": old.get("metadata", {}) if metadata is None else metadata,
                       "rows": rows, "summary": compute_day_summary(rows)}
            directory = self.directory
            if self.fallback_directory and (self.fallback_directory / filename).exists():
                directory = self.fallback_directory
            try:
                self._write(directory, filename, payload)
            except OSError as exc:
                if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM) or self.fallback_directory is None:
                    raise
                self._write(self.fallback_directory, filename, payload)
            return payload

    def merge_and_save_day(self, date_str, fresh_rows, *, scores_only=False):
        with self._lock:
            archived = self.load_day(date_str)
            old_rows = archived["rows"] if archived else []
            merged = [dict(row) for row in old_rows]
            by_id = {str(r["_event_id"]): i for i, r in enumerate(old_rows) if r.get("_event_id")}
            by_names = {(r["Away"], r["Home"]): i for i, r in enumerate(old_rows)}
            for fresh in fresh_rows:
                index = by_id.get(str(fresh.get("_event_id")))
                if index is None:
                    candidate = by_names.get((fresh["Away"], fresh["Home"]))
                    # Names are a fallback only when either event ID is unavailable.
                    if candidate is not None and not (fresh.get("_event_id") and old_rows[candidate].get("_event_id")):
                        index = candidate
                row = dict(fresh)
                if index is not None:
                    old = old_rows[index]
                    row = {**old, **fresh}
                    row["_event_id"] = fresh.get("_event_id") or old.get("_event_id")
                    if old.get("_market_spread") is not None or date_str < today_eastern() or scores_only:
                        row.update({key: old[key] for key in SNAPSHOT_FIELDS if key in old})
                update_row_scores(row, {key: fresh.get("_" + key) for key in
                                       ("away_score", "home_score", "is_final", "status_detail")})
                if index is None:
                    merged.append(row)
                else:
                    merged[index] = row
            self.save_day(date_str, merged)
            return merged

    compute_day_summary = staticmethod(compute_day_summary)

    def compute_archive_analysis(self):
        dates = set()
        for directory in (self.directory, self.fallback_directory):
            if directory is not None:
                dates.update(path.stem for path in directory.glob("????-??-??.json"))
        rows, history = [], []
        for day in sorted(dates, reverse=True):
            day_rows = self.load_day(day)["rows"]
            summary = compute_day_summary(day_rows)
            rows.extend(day_rows)
            history.append({"date": day, **summary})
        graded = [r for r in rows if r.get("_ats_result") in ("WIN", "LOSS", "PUSH")]
        summary = compute_day_summary(graded)
        groups = {
            "avg_conf": {"0.0 - 14.9": [], "15.0 - 29.9": [], "30.0 - 49.9": [], "50.0+": []},
            "market_role": {"Favorite (spread < 0)": [], "Underdog (spread > 0)": [], "Pick'em (spread == 0)": []},
            "ats_direction": {"Positive ATS +/- (> 0)": [], "Negative/Zero ATS +/- (<= 0)": []},
        }
        for row in graded:
            conf, spread, ats = row.get("_avg_conf_num"), row.get("_market_spread"), row.get("_ats_pm_num")
            if conf is not None:
                bucket = 0 if conf < 15 else 1 if conf < 30 else 2 if conf < 50 else 3
                groups["avg_conf"][list(groups["avg_conf"])[bucket]].append(row)
            if spread is not None:
                bucket = 0 if spread < 0 else 1 if spread > 0 else 2
                groups["market_role"][list(groups["market_role"])[bucket]].append(row)
            if ats is not None:
                groups["ats_direction"][list(groups["ats_direction"])[0 if ats > 0 else 1]].append(row)
        return {"days_archived": len(dates), "total_graded": summary["graded_games"],
                **{key: summary[key] for key in ("wins", "losses", "pushes", "win_pct")},
                **{name: {label: compute_day_summary(items) for label, items in buckets.items()}
                   for name, buckets in groups.items()}, "history": history}
