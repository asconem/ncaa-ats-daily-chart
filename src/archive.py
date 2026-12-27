"""On-demand daily snapshots with optional GitHub repository persistence."""
import base64
import errno
import hashlib
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from src.processor import grade_market_pick, update_row_scores

DEFAULT_DIRECTORY = Path(__file__).resolve().parent.parent / "data" / "archive"
FALLBACK_DIRECTORY = Path("/tmp/ncaa-ats-daily-chart/archive")
DEFAULT_GITHUB_REPO = "asconem/ncaa-ats-daily-chart"
GITHUB_API_BASE = "https://api.github.com"
DISCOVERY_CUTOFF_DATE = "2026-12-08"
GEN2_CUTOFF_DATE = "2026-12-23"
OBSERVATION_FIELDS = (
    "_snapshot_at", "_snapshot_provider", "_pregame", "_conference", "_neutral",
    "_away_open", "_home_open", "_away_open_price", "_home_open_price",
    "_away_price", "_home_price", "_away_record", "_home_record", "_away_pm", "_home_pm",
)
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


class _USEasternFallbackTz(tzinfo):
    """Stdlib-only America/New_York fallback when OS/tzdata zoneinfo is absent (e.g. Windows)."""

    def utcoffset(self, dt):
        return timedelta(hours=-5) + self.dst(dt)

    def tzname(self, dt):
        return "EDT" if self.dst(dt) else "EST"

    def dst(self, dt):
        if dt is None or dt.year < 2007:
            return timedelta(0)
        dstart = datetime(dt.year, 3, 8, 2)
        dstart += timedelta(days=(6 - dstart.weekday()) % 7)
        dend = datetime(dt.year, 11, 1, 1)
        dend += timedelta(days=(6 - dend.weekday()) % 7)
        naive = dt.replace(tzinfo=None)
        if dstart <= naive < dend:
            return timedelta(hours=1)
        if dend <= naive < dend + timedelta(hours=1):
            return timedelta(0) if getattr(dt, "fold", 0) else timedelta(hours=1)
        return timedelta(0)


def eastern_tz():
    try:
        return ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        return _USEasternFallbackTz()


def today_eastern():
    return datetime.now(eastern_tz()).date().isoformat()


def compute_day_summary(rows):
    counts = {result: sum(r.get("_ats_result") == result for r in rows)
              for result in ("WIN", "LOSS", "PUSH", "PENDING", "NO_LINE")}
    wins, losses, pushes = counts["WIN"], counts["LOSS"], counts["PUSH"]
    return {"total_games": len(rows), "graded_games": wins + losses + pushes,
            "wins": wins, "losses": losses, "pushes": pushes,
            "pending": counts["PENDING"], "no_line": counts["NO_LINE"],
            "win_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None}


def compute_edge_stats(rows):
    """Extend day summary with -110 flat-unit PnL/ROI and average ATS margin."""
    summary = compute_day_summary(rows)
    wins, losses = summary["wins"], summary["losses"]
    decided = wins + losses
    raw_units = wins * (100.0 / 110.0) - losses
    graded_margins = [
        r["_ats_margin"] for r in rows
        if r.get("_ats_result") in ("WIN", "LOSS", "PUSH") and r.get("_ats_margin") is not None
    ]
    return {
        **summary,
        "units_110": round(raw_units, 1) if decided else 0.0,
        "roi_110": round(100.0 * raw_units / decided, 1) if decided else None,
        "avg_ats_margin": round(sum(graded_margins) / len(graded_margins), 2) if graded_margins else None,
    }


def _row_cover_context(row):
    side = row.get("_market_side")
    spread = row.get("_market_spread")
    conf = row.get("_avg_conf_num")
    ats_pm = row.get("_ats_pm_num")
    if side == "away":
        pick_cov, opp_cov = row.get("_a_cov_num"), row.get("_h_cov_num")
    elif side == "home":
        pick_cov, opp_cov = row.get("_h_cov_num"), row.get("_a_cov_num")
    else:
        pick_cov, opp_cov = None, None
    return side, spread, conf, ats_pm, pick_cov, opp_cov


def _compute_blind_baseline(graded_rows, eligible_fn, picked_target_fn):
    synthetic = []
    for row in graded_rows:
        if not eligible_fn(row):
            continue
        res = row.get("_ats_result")
        margin = row.get("_ats_margin")
        if res == "PUSH":
            synthetic.append({"_ats_result": "PUSH", "_ats_margin": 0.0 if margin is not None else None})
        elif res in ("WIN", "LOSS"):
            on_target = bool(picked_target_fn(row))
            won = (res == "WIN") if on_target else (res == "LOSS")
            target_margin = (margin if on_target else -margin) if margin is not None else None
            synthetic.append({"_ats_result": "WIN" if won else "LOSS", "_ats_margin": target_margin})
    return compute_edge_stats(synthetic)


def compute_slate_baselines(graded_rows):
    non_pk = lambda r: r.get("_market_spread") not in (None, 0)
    known_side = lambda r: r.get("_market_side") in ("away", "home")
    return {
        "All Underdogs (non-PK)": _compute_blind_baseline(graded_rows, non_pk, lambda r: r["_market_spread"] > 0),
        "All Favorites (non-PK)": _compute_blind_baseline(graded_rows, non_pk, lambda r: r["_market_spread"] < 0),
        "All Away Teams": _compute_blind_baseline(graded_rows, known_side, lambda r: r["_market_side"] == "away"),
        "All Home Teams": _compute_blind_baseline(graded_rows, known_side, lambda r: r["_market_side"] == "home"),
    }


def _compute_pattern_stats(rows, pred, *, invert=False):
    matched = [r for r in rows if pred(r)]
    if not invert:
        return compute_edge_stats(matched)
    faded = []
    for r in matched:
        res = r.get("_ats_result")
        margin = r.get("_ats_margin")
        flipped_margin = (-margin if margin is not None else None)
        if res == "WIN":
            faded.append({"_ats_result": "LOSS", "_ats_margin": flipped_margin})
        elif res == "LOSS":
            faded.append({"_ats_result": "WIN", "_ats_margin": flipped_margin})
        elif res == "PUSH":
            faded.append({"_ats_result": "PUSH", "_ats_margin": 0.0 if margin is not None else None})
    return compute_edge_stats(faded)


def enrich_graded_rows_with_streaks(dated_day_rows, slate=None):
    """Tag graded rows chronologically with strictly causal prior-day ATS streaks."""
    streaks = {}
    enriched = []
    prior = {}
    for day, day_rows in sorted(dated_day_rows, key=lambda item: item[0]):
        graded_today = [r for r in day_rows if r.get("_ats_result") in ("WIN", "LOSS", "PUSH")]
        for r in (day_rows if day == slate else graded_today):
            side = r.get("_market_side")
            away_key = r.get("_away_canonical") or r.get("Away")
            home_key = r.get("_home_canonical") or r.get("Home")
            if side == "away":
                pick_key, opp_key = away_key, home_key
            elif side == "home":
                pick_key, opp_key = home_key, away_key
            else:
                pick_key = opp_key = None
            def rest(key):
                return (date.fromisoformat(day) - prior[key]).days if key in prior else None
            enriched.append({
                "_away_days_since": rest(away_key),
                "_home_days_since": rest(home_key),
                **r,
                "_date": day,
                "_pick_streak": streaks.get(pick_key, 0) if pick_key else 0,
                "_opp_streak": streaks.get(opp_key, 0) if opp_key else 0,
            })
        for r in graded_today:
            side = r.get("_market_side")
            res = r.get("_ats_result")
            away_key = r.get("_away_canonical") or r.get("Away")
            home_key = r.get("_home_canonical") or r.get("Home")
            if side == "away":
                pick_key, opp_key = away_key, home_key
            elif side == "home":
                pick_key, opp_key = home_key, away_key
            else:
                continue
            for team in (away_key, home_key):
                if team:
                    prior[team] = date.fromisoformat(day)
            if res == "PUSH":
                if pick_key:
                    streaks[pick_key] = 0
                if opp_key:
                    streaks[opp_key] = 0
            elif res in ("WIN", "LOSS"):
                pick_won = (res == "WIN")
                for key, won in ((pick_key, pick_won), (opp_key, not pick_won)):
                    if not key:
                        continue
                    prev = streaks.get(key, 0)
                    if won:
                        streaks[key] = prev + 1 if prev > 0 else 1
                    else:
                        streaks[key] = prev - 1 if prev < 0 else -1
    return enriched


def _is_non_tie_favorite(row):
    _, spread, conf, _, _, _ = _row_cover_context(row)
    return spread is not None and spread < 0 and conf is not None and conf > 0


def _is_non_tie_paper_tiger_home_fav(row):
    side, spread, conf, ats_pm, _, _ = _row_cover_context(row)
    return (side == "home" and spread is not None and spread < 0
            and conf is not None and conf > 0 and ats_pm is not None and ats_pm <= 0)


def _is_non_tie_paper_tiger_fav(row):
    return _is_non_tie_favorite(row) and (row.get("_ats_pm_num") is not None and row["_ats_pm_num"] <= 0)


def _is_blowout_margin_fav(row):
    return _is_non_tie_favorite(row) and (row.get("_ats_pm_num") is not None and row["_ats_pm_num"] > 5.0)


def _is_barbell_margin_fav(row):
    return _is_non_tie_paper_tiger_fav(row) or _is_blowout_margin_fav(row)


def _is_overhyped_fav(min_conf):
    def _pred(row):
        _, spread, conf, _, _, _ = _row_cover_context(row)
        return spread is not None and spread < 0 and conf is not None and conf >= min_conf
    return _pred


def _is_double_confirm_fav(row):
    return _is_overhyped_fav(15)(row) and _is_barbell_margin_fav(row)


def _is_hot_streak_pick(row):
    conf = _row_cover_context(row)[2]
    return conf is not None and conf > 0 and (row.get("_pick_streak") or 0) >= 2


def _is_hot_streak_fav(row):
    return _is_non_tie_favorite(row) and (row.get("_pick_streak") or 0) >= 2


def _is_bounce_back_dog(row):
    _, spread, conf, _, _, _ = _row_cover_context(row)
    return spread is not None and spread > 0 and conf is not None and conf > 0 and (row.get("_pick_streak") or 0) <= -1


def _is_chasing_winner_dog(row):
    _, spread, conf, _, _, _ = _row_cover_context(row)
    return spread is not None and spread > 0 and conf is not None and conf > 0 and (row.get("_pick_streak") or 0) >= 1


def _is_exact_tie(row):
    conf = _row_cover_context(row)[2]
    return conf is not None and conf == 0


def _is_tier1_fav_fade_union(row):
    return _is_overhyped_fav(20)(row) or _is_barbell_margin_fav(row)


# (label, category, invert_chart_pick, predicate)
FROZEN_PATTERN_SPECS = (
    ("FADE: Double-Confirm Fav (Fav & Conf >= 15 & [ATS <= 0 or > +5])", "fade", True, _is_double_confirm_fav),
    ("FADE: Barbell Margin Fav (Fav & Conf > 0 & [ATS <= 0 or > +5])", "fade", True, _is_barbell_margin_fav),
    ("FADE: Non-Tie Paper-Tiger Home Fav (Home Fav & Conf > 0 & ATS <= 0)", "fade", True, _is_non_tie_paper_tiger_home_fav),
    ("FADE: All Non-Tie Paper-Tiger Favs (Fav & Conf > 0 & ATS <= 0)", "fade", True, _is_non_tie_paper_tiger_fav),
    ("FADE: Blowout-Margin Fav (Fav & Conf > 0 & ATS > +5.0)", "fade", True, _is_blowout_margin_fav),
    ("FADE: Overhyped Favorite (Fav & Conf >= 20)", "fade", True, _is_overhyped_fav(20)),
    ("FADE: All Non-Tie Favorites (Fav & Conf > 0)", "fade", True, _is_non_tie_favorite),
    ("FADE: Hot-Streak Favorite (Fav & Conf > 0 & 2+ ATS Win Streak)", "fade", True, _is_hot_streak_fav),
    ("FADE: Hot-Streak Pick (Conf > 0 & 2+ ATS Win Streak)", "fade", True, _is_hot_streak_pick),
    ("PICK: Bounce-Back Underdog (Dog & Conf > 0 & Prior ATS Loss)", "watchlist", False, _is_bounce_back_dog),
    ("PICK: Exact-Tie Favorites (Conf == 0.0)", "watchlist", False, _is_exact_tie),
    ("TRAP: Chasing Winner Dog (Dog & Conf > 0 & Prior ATS Win)", "danger", False, _is_chasing_winner_dog),
    ("NET: Tier-1 Fav Fade Union (Conf >= 20 OR ATS <= 0 OR ATS > +5)", "composite", True, _is_tier1_fav_fade_union),
)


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
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             dir=directory, suffix=".tmp", delete=False) as handle:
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
                        # A later score refresh cannot timestamp or price a legacy pick.
                        for key in OBSERVATION_FIELDS:
                            row.pop(key, None)
                        row.update({key: old[key] for key in SNAPSHOT_FIELDS + OBSERVATION_FIELDS if key in old})
                        if (old.get("Away"), old.get("Home")) == (fresh.get("Home"), fresh.get("Away")):
                            for a_key, h_key in (("_away_spread", "_home_spread"), ("A Cover %", "H Cover %"),
                                                 ("_a_cov_num", "_h_cov_num"), ("_away_matched", "_home_matched")):
                                row[a_key], row[h_key] = old.get(h_key), old.get(a_key)
                            for field in ("price", "record", "pm", "open", "open_price"):
                                a, h = "_away_"+field, "_home_"+field
                                if a in old or h in old:
                                    row[a], row[h] = old.get(h), old.get(a)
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

    def archive_dates(self):
        dates = set(self._sync_github_index())
        for directory in (self.directory, self.fallback_directory):
            if directory is not None:
                dates.update(path.stem for path in directory.glob("????-??-??.json"))
        return sorted(dates)

    def compute_archive_analysis(self):
        dates = self.archive_dates()
        dated_day_rows, history = [], []
        discovery_days = validation_days = forward_days = 0
        for day in sorted(dates):
            day_data = self.load_day(day, _skip_github=True)
            if not day_data:
                continue
            day_rows = day_data["rows"]
            summary = compute_day_summary(day_rows)
            dated_day_rows.append((day, day_rows))
            if day <= DISCOVERY_CUTOFF_DATE:
                discovery_days += 1
            elif day <= GEN2_CUTOFF_DATE:
                validation_days += 1
            else:
                forward_days += 1
            history.append({"date": day, **summary})
        history.reverse()
        graded = enrich_graded_rows_with_streaks(dated_day_rows)
        discovery_graded = [r for r in graded if r["_date"] <= DISCOVERY_CUTOFF_DATE]
        validation_graded = [r for r in graded if DISCOVERY_CUTOFF_DATE < r["_date"] <= GEN2_CUTOFF_DATE]
        forward_graded = [r for r in graded if r["_date"] > GEN2_CUTOFF_DATE]
        overall = compute_edge_stats(graded)
        groups = {
            "avg_conf": {"0.0 - 14.9": [], "15.0 - 29.9": [], "30.0 - 49.9": [], "50.0+": []},
            "market_role": {"Favorite (spread < 0)": [], "Underdog (spread > 0)": [], "Pick'em (spread == 0)": []},
            "ats_direction": {"Positive ATS +/- (> 0)": [], "Negative/Zero ATS +/- (<= 0)": []},
            "side_role": {"Home Favorite": [], "Away Favorite": [], "Home Underdog": [], "Away Underdog": []},
        }
        for row in graded:
            conf, spread, ats = row.get("_avg_conf_num"), row.get("_market_spread"), row.get("_ats_pm_num")
            side = row.get("_market_side")
            if conf is not None:
                bucket = 0 if conf < 15 else 1 if conf < 30 else 2 if conf < 50 else 3
                groups["avg_conf"][list(groups["avg_conf"])[bucket]].append(row)
            if spread is not None:
                bucket = 0 if spread < 0 else 1 if spread > 0 else 2
                groups["market_role"][list(groups["market_role"])[bucket]].append(row)
                if side == "home" and spread < 0:
                    groups["side_role"]["Home Favorite"].append(row)
                elif side == "away" and spread < 0:
                    groups["side_role"]["Away Favorite"].append(row)
                elif side == "home" and spread > 0:
                    groups["side_role"]["Home Underdog"].append(row)
                elif side == "away" and spread > 0:
                    groups["side_role"]["Away Underdog"].append(row)
            if ats is not None:
                groups["ats_direction"][list(groups["ats_direction"])[0 if ats > 0 else 1]].append(row)
        frozen_patterns = {
            label: {
                "category": category,
                "action": "fade" if invert else "pick",
                "overall": _compute_pattern_stats(graded, pred, invert=invert),
                "discovery": _compute_pattern_stats(discovery_graded, pred, invert=invert),
                "validation": _compute_pattern_stats(validation_graded, pred, invert=invert),
                "forward": _compute_pattern_stats(forward_graded, pred, invert=invert),
            }
            for label, category, invert, pred in FROZEN_PATTERN_SPECS
        }
        from src.research import research_stats
        from src.markets import market_data
        return {
            "theories": research_stats(graded, market_data(self)),
            "days_archived": len(dates),
            "total_graded": overall["graded_games"],
            **{key: overall[key] for key in ("wins", "losses", "pushes", "win_pct", "units_110", "roi_110", "avg_ats_margin")},
            **{name: {label: compute_edge_stats(items) for label, items in buckets.items()}
               for name, buckets in groups.items()},
            "discovery_cutoff": DISCOVERY_CUTOFF_DATE,
            "gen2_cutoff": GEN2_CUTOFF_DATE,
            "baselines": compute_slate_baselines(graded),
            "periods": {
                "discovery": {
                    "label": f"Discovery (<= {DISCOVERY_CUTOFF_DATE})",
                    "days": discovery_days,
                    "overall": compute_edge_stats(discovery_graded),
                    "baselines": compute_slate_baselines(discovery_graded),
                },
                "validation": {
                    "label": f"Mid-Dec OOS (2026-12-09..{GEN2_CUTOFF_DATE})",
                    "days": validation_days,
                    "overall": compute_edge_stats(validation_graded),
                    "baselines": compute_slate_baselines(validation_graded),
                },
                "forward": {
                    "label": "Gen-2 Forward OOS (2026-12-24+)",
                    "days": forward_days,
                    "overall": compute_edge_stats(forward_graded),
                    "baselines": compute_slate_baselines(forward_graded),
                },
            },
            "frozen_patterns": frozen_patterns,
            "history": history,
        }
