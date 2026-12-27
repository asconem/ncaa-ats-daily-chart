# NCAA D1 Men's Basketball — Daily ATS Chart

A local web application and Excel/PDF generator that builds the NCAA Division I Men's Basketball Daily ATS Chart by combining:
1. **ESPN Division I Scoreboard (`group=50`)**: Matchups, tip-off times, and live point spreads.
2. **TeamRankings NCB ATS Trends**: Overall `Cover %` and `ATS +/-` across all games.

## Core Chart Derivation Rules
* **Columns**: `Away`, `Home`, `Market`, `A Cover %`, `H Cover %`, `Avg Conf`, `ATS +/-`, `Time`
* **`Market` Column**: Automatically displays the point spread from the perspective of the team with the **higher Cover %** (e.g., if the away underdog has a higher cover rate than the home favorite, `Market` flips to show `AWAY +X.X`).
* **`Avg Conf`**: Absolute difference between the two cover percentages: `|A Cover % - H Cover %|`.
* **`ATS +/-`**: The `ATS +/-` margin from TeamRankings belonging to the team shown in the `Market` column.
* **Non-D1 Opponents**: Matchups involving any non-D1 opponent (NAIA, D2, D3, NCCAA, etc.) are excluded from the web chart, Excel/PDF exports, and daily archives. Both teams must resolve through the offline 365-team canonical registry; missing ATS stats alone never exclude a D1 game.
* **Formatting**: `.xlsx` output mirrors `daily_chart(1).xlsx` (Calibri 11pt, centered cells, thin 4-sided black borders, exact column widths).

## Quickstart (Local Machine / VS Code)

```bash
# 1. Create and activate virtual environment
python -m venv .venv
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the local Web UI
python app.py
```

Open **http://127.0.0.1:8000** in your browser.

## Canonical team registry

The chart resolves `ESPN team ID → canonical school → exact TeamRankings ATS name`.
`config/d1_teams.json` contains all 365 teams shared by the two live sources, with
clean school names, chart display names, ESPN fields/aliases, and TeamRankings
names/link slugs. Runtime resolution is local and does not fetch the teams API.

`config/team_identities.json` is the reviewed identity crosswalk: ESPN ID to
canonical school name, exact ATS name, and historical ESPN aliases. The initial
crosswalk preserves every alias from baseline commit `fee8aad`; canonical school
names expand abbreviated athletics labels (for example, UConn becomes University
of Connecticut). These are readable school names, not a directory of legal entity
names. Recent naming references include [LSU New Orleans](https://www.lsuneworleans.edu/transition/alumni-faq)
and [Siena University](https://www.siena.edu/offices/presidents-office/siena-in-focus/messages-from-the-president/september-8-2026/).

Run from the repository root with the dependencies installed:

```bash
# Fetch both live sources, validate the complete bijection, and generate six files
python scripts/build_team_mappers.py

# Fetch again and fail if any generated file needs updating; do not write
python scripts/build_team_mappers.py --check

# Check committed artifacts and non-D1 rejection without network access
python scripts/verify_team_mappers.py

# Verify both live sources and today's chart (America/New_York)
python scripts/verify_team_mappers.py --live
# Optional reproducible date and saved report
python scripts/verify_team_mappers.py --live --date 2026-11-13 --output config/team_mapper_audit.json

python -m unittest discover -s tests -v
```

The sync uses the [ESPN D1 teams API](https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/teams?limit=500&groups=50)
and [TeamRankings ATS table](https://www.teamrankings.com/ncb/trends/ats_trends/).
For offline replay, pass both `--espn-json /path/to/response.json` and
`--ats-html /path/to/response.html` to the build script. Output order is stable.
Missing/extra teams, duplicate IDs, ambiguous aliases, reused ATS names/slugs, or
changed source names fail validation before any outputs are replaced. Review
membership and update the identity crosswalk explicitly when the sources change;
the generator never guesses a new school pairing or truncates a larger roster to
365. If D1 membership changes, review the count in the generator and tests too.
Restart the app after syncing, because its mapper is cached in memory.

Generated dictionaries:

| File | Lookup |
| --- | --- |
| `espn_to_canonical.json` | Exact ID, location, short display name, full display name, abbreviation, or alias → canonical name |
| `canonical_to_espn.json` | Canonical name → all ESPN listing fields (snake_case keys) |
| `canonical_to_ats.json` | Canonical name → exact ATS table name |
| `ats_to_canonical.json` | Exact ATS table name → canonical name |
| `team_mappings.json` | ESPN names/aliases → ATS name, preserving the legacy dictionary interface |

`src.team_mapper.TeamMapper` accepts an ESPN team dictionary, a competitor's
`{"team": ...}` wrapper, or an exact string. A supplied ID is authoritative:
unknown IDs return `None`, even when a non-D1 opponent shares a D1 abbreviation.
Without an ID it checks exact registered location, short display name, full display
name, abbreviation, and alias strings. Mascots alone are not lookup keys; no fuzzy
matching, punctuation removal, or case folding is used. Unknown canonical names
raise `KeyError` in the listing getters. The ATS stats helper returns `None` for
unknown teams or unavailable stats.

The processor adds `_away_canonical` and `_home_canonical` to each row while
retaining `_away_matched` and `_home_matched`. The eight visible columns, market
selection, confidence calculation, numeric sorting fields, and missing-data
conventions remain intact. A D1 school with missing ATS stats displays `N/A` and
retains canonical metadata. D1-vs-D1 rows are still built with empty ATS data for
score-only sync. If only one team has ATS stats, it is selected even at 0.0% Cover %.

### Verification record — November 13, 2026

The canonical registry landed in `99f8401`; score sync and archive support landed
in `a3cfcf1`. Before this repair (baseline `f66ef7c`), unresolved scoreboard
opponents still produced chart rows and legacy archive rows survived merges.
The focused repair filters on canonical resolution in the processor and strips
explicitly null/empty canonical sides on archive load, merge, and save. Archive
summaries and cumulative analysis use the filtered rows. Minimal legacy/test
rows that omit canonical keys remain supported.

The November 13 archive now contains 55 D1-vs-D1 games after removing Viterbo,
Kentucky State, Champion Christian, Mary Baldwin, College of Biblical Studies,
and Corban matchups. Its preserved results are 2 graded, 1 win, 1 loss, 53 pending,
and 0 without a line. West Florida remains included: it is in the canonical
registry and [joined Division I/ASUN for fall 2026](https://asunsports.org/news/2026/4/1/general-university-of-west-florida-to-join-the-atlantic-sun-conference-united-athletic-conference.aspx).
This resolves the original task's conflicting request to remove West Florida
while retaining 55 games; the user confirmed registry-based filtering and the
1–1 record.

Regression coverage checks non-D1 away/home/both sides, D1 games with empty or
partially missing ATS stats, 0.0% market selection, legacy archive cleanup across
local/remote/memory reads, daily and cumulative summaries, chart and score-sync
endpoints, Excel contents, and rows passed to the PDF generator. Existing snapshot
locking and in-progress tick suppression remain covered. This repair is local and
uncommitted; no deployment or browser check is claimed.

Validation passed: `.venv/bin/python -m unittest discover -s tests -v` (58 tests),
`.venv/bin/python scripts/verify_team_mappers.py`, and the live audit for
`2026-11-13`. The regenerated `config/team_mapper_audit.json` records 365/365
matches per source, 61 scoreboard games, 55 retained rows, 6 excluded games, and
110 matched D1 sides. The 55 retained archive rows preserve their original inputs
and results. Existing requests dependency and BeautifulSoup parser warnings did
not prevent verification.

## Score sync, grading, and daily archives

Open a slate **before tip-off** to capture its spreads and TeamRankings inputs.
Chart loads and exports automatically save that date. The single primary **Sync
Scores** button loads missing slates, captures newly posted pregame lines, and
updates scores and grading on demand. There is no timer, background polling,
per-game request, or automatic capture on days when nobody opens the app.

The first snapshot with a numeric Market spread is locked for each game,
including the selected team, both spreads, Cover %, Avg Conf, ATS +/-, and their
numeric sorting values. Subsequent refreshes cannot change that recorded pick,
even if another line is available. A same-day/future pregame row without a line
can acquire one through Sync Scores. Historical rows retain their saved inputs
regardless of line availability; already-captured spreads and ATS inputs stay locked.
D1 games absent from a later scoreboard response remain in the archive.
Legacy rows with an explicitly null/empty canonical side are excluded on read
and removed on the next save; they do not count in daily or cumulative summaries.

Grading uses the **team shown in Market**, never necessarily the favorite:
`ATS margin = picked score - opponent score + saved spread`, rounded to one
decimal. Positive is **WIN / green** (`DCFCE7`), zero is **PUSH / yellow**
(`FEF9C3`), and negative is **LOSS / red** (`FEE2E2`). `PK` has spread zero.
Missing lines are `NO_LINE`; non-final games or missing scores are `PENDING`.
Both remain uncolored. All eight columns are unchanged in the UI, Excel, and PDF.
The UI's Time cell includes final status and the away-home score. Excel/PDF keep
the existing Time text and layout and apply the same graded row fills.

The daily record and **Archive & Edge Analysis** modal show W-L-P,
win percentage excluding pushes, and sample counts across all archived days.
Open the modal with the toolbar button next to **Download .PDF**; close it with
**Close**, Escape, or a backdrop click.
Empty or push-only samples have `win_pct: null` (displayed as `—`). Breakdowns
include Avg Conf `[0,15)`, `[15,30)`, `[30,50)`, `[50,+∞)`, Market favorite /
underdog / pick'em, and positive versus negative/zero ATS +/-. These are descriptive
records of captured picks, not proof of profitability; no odds prices or ROI are
calculated. Missing numeric metadata is excluded from the corresponding bucket.

### Postponed/canceled score repair — November 15, 2026

Tested in the local working tree against `4f738c4`, after `git pull --ff-only`.
The scraper treated ESPN's `state="post"` as final even when `completed=false`.
New regression tests reproduced that defect and the failure to clean persisted
interrupted games before the repair. Finality now requires `completed`; live
score parsing remains intact. Archive reads, merges, and saves repair falsely
finalized postponed, canceled, suspended, and delayed rows, recompute grading,
and clear their scores. Dirty files are rewritten even when NO_LINE counts stay
unchanged; minimal synthetic grades and valid completed games remain intact.

The November 14 snapshot's three postponed rows are now non-final with no scores;
its 24–33 record and three NO_LINE rows are unchanged. Pepperdine at Oregon
(`401926073`) on November 15 is PENDING with its saved ORE -13.5 pick preserved.
That snapshot now has 17 graded games, 10 wins, 7 losses, 18 pending, and 1 NO_LINE
(58.8%). All unaffected rows, saved pick fields, and metadata were verified unchanged.

Validation passed: `.venv/bin/python -m unittest discover -s tests -v` (74 tests)
and `.venv/bin/python scripts/verify_team_mappers.py` (365 teams, consistent files).
Regression coverage includes local, fallback, memory, and mocked GitHub reads,
save/merge persistence, archive analysis, and unchanged-save suppression. These
changes are uncommitted and not deployed; live ESPN and browser behavior were not
tested. Existing dependency/parser warnings did not prevent verification.

### API

All date parameters use `YYYY-MM-DD` and default to today in `America/New_York`.
Invalid API dates return 422 before any upstream call.

| Method | Endpoint | Behavior |
| --- | --- | --- |
| GET | `/api/chart?date=YYYY-MM-DD` | One ESPN scoreboard fetch plus TeamRankings; merge/save snapshot. |
| POST | `/api/sync-scores?date=YYYY-MM-DD` | One ESPN scoreboard fetch for the target date (plus a `scores_only=True` sweep of yesterday when `date` is omitted and yesterday's archive still has non-final rows). Fetch TeamRankings only for a missing archive, or a current/future slate with an unlined non-final archived row or a new D1 game; otherwise merge scores only. |
| GET | `/api/archive` | Read local archives only; return `dates` daily summaries and cumulative `analysis`. |
| GET | `/api/export/excel?date=YYYY-MM-DD` | Fetch/merge/save and export preserved chart with grading colors. |
| GET | `/api/export/pdf?date=YYYY-MM-DD` | Same snapshot preservation and coloring as Excel. |

Chart/sync responses contain `{date, count, summary, rows}`. Internal `_`-prefixed
row fields include event identity, selected Market team/side/spread, scores,
status, final score display, ATS margin, and ATS result. Archive analysis contains
`days_archived`, `total_graded`, `wins`, `losses`, `pushes`, `win_pct`, `avg_conf`,
`market_role`, `ats_direction`, and newest-first `history`.

### Archive storage and limits

`data/archive/YYYY-MM-DD.json` contains `date`, UTC `created_at` / `updated_at`,
`metadata`, `rows`, and `summary`. JSON files are intentionally **not ignored by
Git**; commit saved days explicitly to retain them in the repository. Writes use
atomic replacement and merges are serialized within the application process.
Tests use temporary directories and never populate the real archive.

On a read-only repository, writes automatically fall back to
`/tmp/ncaa-ats-daily-chart/archive`. Reads combine bundled repository history with
that writable overlay, preferring the overlay for the same date. **This fallback
is ephemeral and instance-local**: it is not durable or shared serverless storage,
and the app does not commit or push files automatically. For an ongoing history,
run with persistent writable storage and retain/commit the JSON files; durable
multi-instance hosting requires an external store, outside this file-based change.

A date first opened after ESPN removed its odds cannot recover a missing pregame
spread or historical TeamRankings values. Such rows remain ungraded without a
saved line. Sync Scores captures ATS inputs for new D1 games discovered on
current/future slates. Existing historical archives sync scores only, even if lines are missing
or new games appear; open or sync the slate pregame to capture its inputs.

### Verification — score sync and archive implementation

Implemented against baseline `f417557` in the local working tree; not deployed.
The existing 33-test baseline passed before changes. Added offline tests cover
home/away favorite/underdog/PK grading, missing scores, removed ESPN odds,
changed ATS inputs, historical preservation, bucket boundaries, fallback storage,
HTTP routing, upstream call counts, and Excel/PDF fills. Run:

```bash
python -m unittest discover -v
```

A local fixture browser flow verified pregame → manual sync → final results:
one win, one push, one loss, one pending row, and one no-line row. The existing
table remained visible during score sync and chart loading; final scores,
1-1-1 / 50% record, archive breakdowns, date reopening, filtering, and sorting
agreed with the fixture.
No browser console errors were observed. This checks the UI/API/archive flow with
controlled data, not live final-score availability or production persistence.

### Mobile layout verification — November 13, 2026

Verified local changes against baseline `ea6c7be`; these changes are not deployed.
The baseline had 34px controls, 14px inputs, and inconsistent phone wrapping;
the 1280px desktop toolbar already occupied one row. Phone-only styles now reclaim
side padding, give controls 40px heights and inputs 16px text, keep the date and
label together, pair export buttons, and stack the archive analysis tables.
Sync Scores, the team filter, and Archive & Edge Analysis each fill a phone row.

Headless Chromium passed at 360×800, 375×667, 390×844, 768×1024, and 1280×800.
Checks cover viewport bounds, non-overlapping controls, full-width phone fields,
two-column actions, horizontal table touch scrolling, text/numeric sorting,
filtering, chart/sync loading continuity, all three archive tables, archived-date
loading, and Close/backdrop/Escape dismissal. Desktop retains one toolbar row;
tablet retains wrapping. All 59 unit tests passed. Screenshots and measured bounds
are written to `output/mobile-verification/` by the browser script.

To repeat, start the isolated server from the repository root:

```bash
.venv/bin/python -m tests.browser_server
```

In another terminal, with Playwright available to Node.js (verified with 1.64.0):

```bash
node scripts/verify_mobile.cjs
.venv/bin/python -m unittest discover -s tests -v
```

If needed, install the browser-only tooling outside the repository:

```bash
npm install --prefix /tmp/ats-browser-tools playwright@1.64.0
/tmp/ats-browser-tools/node_modules/.bin/playwright install chromium
NODE_PATH=/tmp/ats-browser-tools/node_modules node scripts/verify_mobile.cjs
```

The server runs the real template, API routes, chart processing, and archive logic
with fixed upstream fixtures and disposable storage. No production archive writes
or live ESPN/TeamRankings availability are tested. Phone checks use Chromium touch
emulation; native iOS Safari zoom and momentum scrolling remain device checks.

### Unified smart Sync Scores verification — November 13, 2026

Implemented locally against baseline `88593dd`; uncommitted and not deployed.
The previous score-sync route treated every saved day as score-only, preventing
late pregame line capture and adding new games without fresh ATS inputs. New
regression cases reproduced both gaps before the fix. The route now chooses a
full pregame merge only when needed, preserving ArchiveStore's snapshot rules.
Chart loading and export behavior remain unchanged.

All 62 tests passed with `.venv/bin/python -m unittest discover -s tests -v`.
Coverage includes current/future late-line capture, persisted spreads, unchanged
locked picks while other games gain lines, final grading, single ESPN fetches,
skipping TeamRankings once locked, new D1 games with distinct event IDs, non-D1
exclusion, and historical/final unlined rows.

`node scripts/verify_mobile.cjs` passed all five viewports (360×800, 375×667,
390×844, 768×1024, 1280×800), using Playwright 1.64.0 supplied via `NODE_PATH`.
The isolated fixture server exercised the real UI/API/archive flow: single
primary Sync Scores button, full-width phone controls, paired downloads, loading
continuity, filter/sort, scrolling, final-score archive reopening, and modal
dismissal. No browser errors occurred. Screenshots and measured bounds are in
`output/mobile-verification/`. Upstreams were mocked and archives disposable;
live data availability and production behavior were not tested.

## Daily theory tracking and ESPN markets

Click a colored code to filter the slate. Row shading then grades that rule’s side.
The daily Market record and the Excel/PDF exports retain the original chart convention.
Select either team for an explanation, both spreads, available prices, rest and venue.
A tie can put EQ and F60 on opposite sides.
Only the six primary rules appear in the app. The offline audit retains secondary rules.
A game with multiple codes is one observation for each applicable rule.

The old rules use the December 23, 2026 cutoff. Hot under 15 (H15) and favorite
cover rate ≥60% (F60) start forward scoring on December 27, 2026. Streaks
and elapsed days use strictly earlier graded archive dates and can miss untracked
games. Missing covers, missing lines, pick'ems and known post-tip observations
do not generate badges. The original Generation 2 table remains available
under the historical windows section with its original eligibility rules.

### Operation

1. Keep the existing 11:30 Eastern score sync. The app locks the first available
   spread, timestamp (UTC), sportsbook, prices, opening lines, both ATS records
   and margins and venue flags. Opening a future slate can lock it early.
2. Once on the default branch, the GitHub Actions workflow runs at 18:17 UTC.
   Enable Actions with contents write permission for the job and allow its
   commits to the default branch. It can also run manually from Actions.
   No ESPN API key is needed. The upstream schema is unofficial.
3. For a local run, install requirements and run
   `python -m scripts.collect_markets` from the project root.
   The scheduled job attempts up to 350 missing finals, newest first, using
   four workers and up to three attempts per request. Unavailable events
   remain unfilled for a later run. Review the job log for failures.
4. Only completed summaries with matching event and team IDs, DraftKings
   and complementary lines enter data/markets.json. This sidecar never
   rewrites data/archive. The app reads the packaged file and refreshes it
   from GitHub every five minutes on demand when GITHUB_TOKEN is configured.
   The existing GitHub archive integration also needs GITHUB_REPO set correctly.
5. Run `python -m unittest discover` for offline checks. Compare the theory
   results in /api/archive with the corresponding matchups in /api/chart.

Movement is signed close minus open for the tracked team. Point CLV is
snapshot minus close. A positive value means a more favorable snapshot.
An unknown historical snapshot book makes this comparison an estimate.
Different known books are excluded from CLV comparisons. The price-based ROI
uses saved American prices only, risking one unit per decided game. Never
substitute closing odds for missing snapshot prices. Closing splits and
regrades are postgame diagnostics only. Historical data cannot establish
the precise availability of a line or the timing of every original selection.

## Running records and daily shortlist

Each chart load and score sync recalculates records from graded games in the
selected July–June season through the latest available results. Hover a badge
or select its button for the latest 10 and 25 qualifying games by slate date
and tip time, forward record and average CLV. Counts on the buttons describe
the selected slate. The record belongs to the side indicated by the rule.
Win rates and −110 ROI exclude pushes. A dash means no sample.

The shortlist uses only prior dates in that season. Its historical replay is
exploratory because the rules themselves were developed using those games.
Final and live games cannot be upcoming candidates. The six primary rules
are the only candidates for ranking. Opposing primary matches exclude a game.
The lead rule is selected once, without extra votes for overlap. The full chart
retains the frozen selection and spread. The shortlist quotes the latest ESPN
pregame spread and price on refresh. Changing favorites disqualifies a game
and H15 cannot lead at 15 points or more.

The initial screening defaults are judgment calls, not calibrated probabilities.
Research requires 50 prior decisions and positive ROI at −110. Strong additionally
requires at least 100 forward decisions with the lower end of a two-sided 95%
Wilson interval above 11/21, positive −110 ROI over 25 recent decisions in the
last 25 games, positive mean forward point CLV from at least 50 same-book lines,
and a current DraftKings quote at least as favorable as the archived DraftKings
spread at −110 or better. The interval assumes independent games and does not
adjust for multiple testing. Strong is unavailable in historical replay.

Within tiers, sort by lower bound (forward after 100 decisions, otherwise
season), then last 25 ROI, mean CLV, retaining the original spread or better,
movement toward the side, then slate order. Missing CLV and movement break ties
as zero. The latest line is observational. Only the snapshot determines grades.
