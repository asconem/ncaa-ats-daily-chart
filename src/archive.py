"""On-demand daily snapshots with optional GitHub repository persistence."""
import base64
import errno
import hashlib
import json
import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

import requests

from src.processor import grade_market_pick, update_row_scores

DEFAULT_DIRECTORY = Path(__file__).resolve().parent.parent / "data" / "archive"
FALLBACK_DIRECTORY = Path("/tmp/ncaa-ats-daily-chart/archive")
DEFAULT_GITHUB_REPO = "asconem/ncaa-ats-daily-chart"
GITHUB_API_BASE = "https://api.github.com"
SNAPSHOT_FIELDS = (
    "Market", "_market_side", "_market_team", "_market_abbrev", "_market_spread",
    "_away_spread", "_home_spread", "A Cover %", "H Cover %", "Avg Conf", "ATS +/-",
    "_a_cov_num", "_h_cov_num", "_avg_conf_num", "_ats_pm_num",
    "_away_matched", "_home_matched",
)


def _git_blob_sha(raw_bytes: bytes) -> str:
    header = f"blob {len(raw_bytes)}\0".encode("utf-8")
    return hashlib.sha1(header + raw_bytes).hexdigest()


def _normalize_row_for_archive(row):
    normalized = dict(row)
    normalized.pop("_in_progress", None)
    if normalized.get("_is_final") and re.search(
            r"postpon|cancel|suspend|delay", str(normalized.get("_status_detail") or ""), re.IGNORECASE):
        normalized["_is_final"] = False
        normalized.update(grade_market_pick(normalized.get("_market_side", "home"),
                                            normalized.get("_market_spread"), None, None, False))
    if not normalized.get("_is_final"):
        normalized["_away_score"] = None
        normalized["_home_score"] = None
        normalized["_status_detail"] = ""
        normalized["_score_display"] = ""
    return normalized


def _time_sort_key(row):
    """Order Eastern tip-off times chronologically, with unknown times last."""
    try:
        tipoff = datetime.strptime(row.get("Time"), "%I:%M %p")
    except (TypeError, ValueError):
        return (1, 99, 99)
    return (0, tipoff.hour, tipoff.minute)


def _is_d1_row(row):
    """Reject explicitly unresolved sides; allow legacy rows without identity keys."""
    return all(key not in row or bool(row[key])
               for key in ("_away_canonical", "_home_canonical"))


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
    def __init__(self, directory=None, fallback_directory=None, *, github_token=None, github_repo=None):
        self.directory = Path(directory) if directory is not None else DEFAULT_DIRECTORY
        self.fallback_directory = (Path(fallback_directory) if fallback_directory is not None
                                   else FALLBACK_DIRECTORY if directory is None else None)
        if github_token is not None:
            self.github_token = github_token or None
        elif directory is None:
            self.github_token = os.environ.get("GITHUB_TOKEN") or None
        else:
            self.github_token = None
        self.github_repo = github_repo or os.environ.get("GITHUB_REPO") or DEFAULT_GITHUB_REPO
        self._github_shas = {}
        self._memory_cache = {}
        self._lock = RLock()

    def _github_headers(self):
        return {
            "Authorization": f"Bearer {self.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _local_raw_bytes(self, filename):
        for directory in (self.fallback_directory, self.directory):
            if directory is not None and (directory / filename).exists():
                return (directory / filename).read_bytes()
        return None

    def _cache_local(self, filename, payload):
        directory = self.directory
        if self.fallback_directory and (self.fallback_directory / filename).exists():
            directory = self.fallback_directory
        try:
            self._write(directory, filename, payload)
        except OSError as exc:
            if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM) or self.fallback_directory is None:
                raise
            self._write(self.fallback_directory, filename, payload)

    def _fetch_github_day(self, filename):
        if not self.github_token:
            return None
        url = f"{GITHUB_API_BASE}/repos/{self.github_repo}/contents/data/archive/{filename}"
        try:
            resp = requests.get(url, headers=self._github_headers(), timeout=10)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()
            sha = data.get("sha")
            if sha:
                self._github_shas[filename] = sha
            local_bytes = self._local_raw_bytes(filename)
            if local_bytes is not None and sha and _git_blob_sha(local_bytes) == sha:
                payload = json.loads(local_bytes.decode("utf-8"))
                self._memory_cache[filename] = payload
                return payload
            raw = base64.b64decode(data.get("content", ""))
            payload = json.loads(raw.decode("utf-8"))
            self._memory_cache[filename] = payload
            try:
                self._cache_local(filename, payload)
            except OSError:
                pass
            return payload
        except Exception:
            return None

    def _push_github_day(self, date_str, filename, payload):
        if not self.github_token:
            return
        url = f"{GITHUB_API_BASE}/repos/{self.github_repo}/contents/data/archive/{filename}"
        raw_bytes = (json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        new_sha = _git_blob_sha(raw_bytes)
        current_sha = self._github_shas.get(filename)
        if not current_sha:
            try:
                get_resp = requests.get(url, headers=self._github_headers(), timeout=10)
                if get_resp.status_code == 200:
                    current_sha = get_resp.json().get("sha")
                    if current_sha:
                        self._github_shas[filename] = current_sha
            except Exception:
                pass
        if current_sha == new_sha:
            return
        summary = payload.get("summary", {})
        record = f"{summary.get('wins', 0)}-{summary.get('losses', 0)}-{summary.get('pushes', 0)}"
        body = {
            "message": f"chore(archive): sync {date_str} ({record}) [skip ci]",
            "content": base64.b64encode(raw_bytes).decode("ascii"),
        }
        if current_sha:
            body["sha"] = current_sha
        try:
            put_resp = requests.put(url, headers=self._github_headers(), json=body, timeout=10)
            if put_resp.status_code == 409:
                get_resp = requests.get(url, headers=self._github_headers(), timeout=10)
                if get_resp.status_code == 200:
                    body["sha"] = get_resp.json().get("sha")
                    put_resp = requests.put(url, headers=self._github_headers(), json=body, timeout=10)
            if put_resp.ok:
                committed_sha = (put_resp.json().get("content") or {}).get("sha") or new_sha
                self._github_shas[filename] = committed_sha
        except Exception:
            pass

    def load_day(self, date_str, *, _skip_github=False):
        payload = self._load_day(date_str, _skip_github=_skip_github)
        if payload is None:
            return None
        rows = [_normalize_row_for_archive(row) for row in payload["rows"] if _is_d1_row(row)]
        rows.sort(key=_time_sort_key)
        return {**payload, "rows": rows, "summary": compute_day_summary(rows)}

    def _load_day(self, date_str, *, _skip_github=False):
        """Read the original payload so save comparisons can detect legacy rows."""
        filename = validate_date(date_str) + ".json"
        if self.github_token and not _skip_github:
            remote = self._fetch_github_day(filename)
            if remote is not None:
                return remote
        # A writable overlay takes precedence over bundled, read-only archives.
        for directory in (self.fallback_directory, self.directory):
            if directory is not None and (directory / filename).exists():
                raw = (directory / filename).read_bytes()
                self._github_shas.setdefault(filename, _git_blob_sha(raw))
                payload = json.loads(raw.decode("utf-8"))
                self._memory_cache[filename] = payload
                return payload
        if filename in self._memory_cache:
            return self._memory_cache[filename]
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

    def save_day(self, date_str, rows, metadata=None, *, _existing=None):
        filename = validate_date(date_str) + ".json"
        normalized_rows = [_normalize_row_for_archive(r) for r in rows if _is_d1_row(r)]
        normalized_rows.sort(key=_time_sort_key)
        with self._lock:
            stored = self._load_day(date_str, _skip_github=True)
            old = (_existing if _existing is not None else stored) or {}
            has_legacy_rows = stored and any(not _is_d1_row(r) for r in stored.get("rows", []))
            # load_day may have sorted the caller's copy of an older archive.
            needs_sort = stored and stored["rows"] != sorted(stored["rows"], key=_time_sort_key)
            stored_d1_rows = [r for r in stored.get("rows", []) if _is_d1_row(r)] if stored else []
            needs_norm = stored_d1_rows != [_normalize_row_for_archive(r) for r in stored_d1_rows]
            old_rows = [_normalize_row_for_archive(r) for r in old.get("rows", [])] if old else []
            summary = compute_day_summary(normalized_rows)
            resolved_meta = old.get("metadata", {}) if metadata is None else metadata
            if old and not has_legacy_rows and not needs_sort and not needs_norm and old_rows == normalized_rows and old.get("summary") == summary and old.get("metadata", {}) == resolved_meta:
                return old
            now = datetime.now(timezone.utc).isoformat()
            payload = {"date": date_str, "created_at": old.get("created_at", now),
                       "updated_at": now, "metadata": resolved_meta,
                       "rows": normalized_rows, "summary": summary}
            self._memory_cache[filename] = payload
            self._cache_local(filename, payload)
            self._push_github_day(date_str, filename, payload)
            return payload

    def merge_and_save_day(self, date_str, fresh_rows, *, scores_only=False, archived=None):
        with self._lock:
            if archived is None:
                archived = self._load_day(date_str)
            old_rows = [r for r in archived["rows"] if _is_d1_row(r)] if archived else []
            merged = [_normalize_row_for_archive(row) for row in old_rows]
            by_id = {str(r["_event_id"]): i for i, r in enumerate(old_rows) if r.get("_event_id")}
            by_names = {(r["Away"], r["Home"]): i for i, r in enumerate(old_rows)}
            for fresh in fresh_rows:
                if not _is_d1_row(fresh):
                    continue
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
                        if (old.get("Away"), old.get("Home")) == (fresh.get("Home"), fresh.get("Away")):
                            for a_key, h_key in (("_away_spread", "_home_spread"), ("A Cover %", "H Cover %"),
                                                 ("_a_cov_num", "_h_cov_num"), ("_away_matched", "_home_matched")):
                                row[a_key], row[h_key] = old.get(h_key), old.get(a_key)
                            if old.get("_market_side") in ("away", "home"):
                                row["_market_side"] = "home" if old["_market_side"] == "away" else "away"
                update_row_scores(row, {key: fresh.get("_" + key) for key in
                                       ("away_score", "home_score", "is_final", "status_detail", "in_progress")})
                in_progress = bool(row.get("_in_progress"))
                row = _normalize_row_for_archive(row)
                if in_progress:
                    row["_in_progress"] = True
                if index is None:
                    merged.append(row)
                else:
                    merged[index] = row
            merged.sort(key=_time_sort_key)
            self.save_day(date_str, merged, _existing=archived)
            return merged

    compute_day_summary = staticmethod(compute_day_summary)

    def _sync_github_index(self):
        if not self.github_token:
            return set()
        url = f"{GITHUB_API_BASE}/repos/{self.github_repo}/contents/data/archive"
        remote_dates = set()
        try:
            resp = requests.get(url, headers=self._github_headers(), timeout=10)
            if not resp.ok or not isinstance(resp.json(), list):
                return remote_dates
            for entry in resp.json():
                name = entry.get("name", "")
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", name):
                    remote_dates.add(name[:-5])
                    sha = entry.get("sha")
                    local_bytes = self._local_raw_bytes(name)
                    if sha and (
                        (name in self._memory_cache and self._github_shas.get(name) == sha)
                        or (local_bytes is not None and _git_blob_sha(local_bytes) == sha)
                    ):
                        self._github_shas[name] = sha
                    else:
                        self._fetch_github_day(name)
        except Exception:
            pass
        return remote_dates

    def compute_archive_analysis(self):
        dates = set(self._sync_github_index())
        for directory in (self.directory, self.fallback_directory):
            if directory is not None:
                dates.update(path.stem for path in directory.glob("????-??-??.json"))
        rows, history = [], []
        for day in sorted(dates, reverse=True):
            day_data = self.load_day(day, _skip_github=True)
            if not day_data:
                continue
            day_rows = day_data["rows"]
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
