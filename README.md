# NCAA D1 Men's Basketball — Daily ATS Chart

A local web application and Excel/PDF generator that builds the NCAA Division I Men's Basketball Daily ATS Chart by combining:
1. **ESPN Division I Scoreboard (`group=50`)**: Matchups, tip-off times, and live point spreads.
2. **TeamRankings NCB ATS Trends**: Overall `Cover %` and `ATS +/-` across all games.

## Core Chart Derivation Rules
* **Columns**: `Away`, `Home`, `Market`, `A Cover %`, `H Cover %`, `Avg Conf`, `ATS +/-`, `Time`
* **`Market` Column**: Automatically displays the point spread from the perspective of the team with the **higher Cover %** (e.g., if the away underdog has a higher cover rate than the home favorite, `Market` flips to show `AWAY +X.X`).
* **`Avg Conf`**: Absolute difference between the two cover percentages: `|A Cover % - H Cover %|`.
* **`ATS +/-`**: The `ATS +/-` margin from TeamRankings belonging to the team shown in the `Market` column.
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
conventions remain intact. An unmatched opponent's Cover % is `N/A`; a known
school retains canonical metadata even if its ATS stats are missing.

### Verification record — November 13, 2026

Baseline: `fee8aadd22a70f32a737812aca1fc331f12efbb1`, which already aligned
the 365 live source names but still used a fuzzy fallback in the processor.
The five requested non-D1 examples already returned no match before this work;
the change makes membership explicit and removes the possibility of a fuzzy
fallback assigning a nearby name.

The local working-tree implementation passed 13 regression tests, a live sync,
and a second live `--check` with no changed outputs. The saved
`config/team_mapper_audit.json` records 365/365 matches per source, zero unmatched
teams/collisions, and 61 games producing 61 rows. All 116 D1 game sides joined to
their exact ATS listings. Viterbo, Kentucky State, Champion Christian, Mary
Baldwin, College of Biblical Studies, and Corban remained unmatched with `N/A`
Cover %. A separate same-input comparison against the baseline processor showed
all 61 rows identical, including existing numeric/lookup metadata, apart from the
two new canonical fields. Every legacy mapping key/value was preserved.

This verifies source joins and chart-row generation; no deployment or browser UI
test was performed. The changes are local and uncommitted. Existing environment
warnings about requests dependency versions and BeautifulSoup's lxml parser are
unrelated to this change and did not prevent these checks.
