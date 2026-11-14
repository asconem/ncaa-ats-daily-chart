import unittest
from unittest.mock import Mock, patch
import requests

from src.teamrankings_scraper import fetch_teamrankings_ats, parse_teamrankings_ats


class TeamRankingsScraperTests(unittest.TestCase):
    def test_parse_teamrankings_ats_handles_five_and_four_column_rows_and_placeholders(self):
        html = """
        <table class="tr-table">
          <thead>
            <tr><th>Team</th><th>ATS Record</th><th>Cover %</th><th>MOV</th><th>ATS +/-</th></tr>
          </thead>
            <tbody>
            <tr><td>Too</td><td>Few</td></tr>
            <tr><td></td><td></td><td></td><td></td></tr>
            <tr><td>   </td><td>0-0-0</td><td>0.0%</td><td>0.0</td><td>0.0</td></tr>
            <tr>
              <td><a href="https://www.teamrankings.com/ncaa-basketball/team/michigan-st-spartans/">Michigan St</a></td>
              <td>3-0-0</td>
              <td>100.0%</td>
              <td>24.3</td>
              <td>+8.2</td>
            </tr>
            <tr>
              <td>Kentucky</td>
              <td>0-3-0</td>
              <td>--</td>
              <td>-11.8</td>
            </tr>
            <tr>
              <td>Duke</td>
              <td>1-1-0</td>
              <td>bad%</td>
              <td>0.0</td>
              <td>bad-pm</td>
            </tr>
          </tbody>
        </table>
        """
        data = parse_teamrankings_ats(html)
        self.assertEqual(set(data.keys()), {"Michigan St", "Kentucky", "Duke"})
        self.assertEqual(data["Duke"]["cover_pct"], 0.0)
        self.assertEqual(data["Duke"]["ats_plus_minus"], 0.0)
        self.assertEqual(data["Duke"]["ats_plus_minus_str"], "+0.0")

        msu = data["Michigan St"]
        self.assertEqual(msu["url_slug"], "michigan-st-spartans")
        self.assertEqual(msu["ats_record"], "3-0-0")
        self.assertEqual(msu["cover_pct"], 100.0)
        self.assertEqual(msu["cover_pct_str"], "100.0%")
        self.assertEqual(msu["ats_plus_minus"], 8.2)
        self.assertEqual(msu["ats_plus_minus_str"], "+8.2")

        uk = data["Kentucky"]
        self.assertIsNone(uk["url_slug"])
        self.assertEqual(uk["ats_record"], "0-3-0")
        self.assertEqual(uk["cover_pct"], 0.0)
        self.assertEqual(uk["cover_pct_str"], "0.0%")
        self.assertEqual(uk["ats_plus_minus"], -11.8)
        self.assertEqual(uk["ats_plus_minus_str"], "-11.8")

    def test_parse_teamrankings_ats_missing_table_raises_runtime_error(self):
        with self.assertRaises(RuntimeError):
            parse_teamrankings_ats("<html><body><div>No table here</div></body></html>")

    def test_fetch_teamrankings_ats_calls_requests_and_parses(self):
        mock_resp = Mock()
        mock_resp.text = (
            '<table class="tr-table"><tbody>'
            '<tr><td><a href="/ncaa-basketball/team/duke-blue-devils/">Duke</a></td>'
            '<td>2-1-0</td><td>66.7%</td><td>15.0</td><td>+4.5</td></tr>'
            '</tbody></table>'
        )
        with patch("src.teamrankings_scraper.requests.get", return_value=mock_resp) as mock_get:
            res = fetch_teamrankings_ats()

        self.assertIn("Duke", res)
        self.assertEqual(res["Duke"]["ats_plus_minus_str"], "+4.5")
        mock_get.assert_called_once()

    def test_fetch_teamrankings_ats_propagates_http_error(self):
        mock_resp = Mock()
        mock_resp.raise_for_status.side_effect = requests.HTTPError("TeamRankings 500")
        with patch("src.teamrankings_scraper.requests.get", return_value=mock_resp):
            with self.assertRaises(requests.HTTPError):
                fetch_teamrankings_ats()


if __name__ == "__main__":
    unittest.main()
