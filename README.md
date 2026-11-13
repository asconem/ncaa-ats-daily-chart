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
