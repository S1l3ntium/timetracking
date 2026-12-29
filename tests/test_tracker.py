import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

from scripts import estimate, portal, reports, tracker
from timesheet import demo, sample


class TrackerTests(unittest.TestCase):
    def check_entries(self, sheet):
        cfg, commits, tasks = demo()
        data = estimate.build(cfg, commits, [], sample("mapping"))
        entries, _ = reports.enrich(data, sample("mapping"), tasks, {})
        portal.check(data, entries, tasks, sheet, "2026-12-10")
        return {d["d"]: d["portal"] for d in data["days"]}, entries

    def test_grouped_records_and_overtime(self):
        def work(seconds, **metadata):
            return dict(
                date="2026-12-03T00:00:00.000000Z",
                attributes=dict(time=dict(type="work", seconds_spent=seconds, **metadata)),
            )

        sheet = {"time_spent": [{"task": {"id": 2}, "entries": [work(450), work(900)]}]}
        days, entries = self.check_entries(sheet)
        self.assertEqual(days["2026-12-03"]["seconds"], 1350)
        self.assertEqual([r["logged"] for r in entries if r["date"] == "2026-12-03"], [None, None])
        sheet["time_spent"][0]["entries"] = [work(450, overtime=True), work(900, overtime=False)]
        days, entries = self.check_entries(sheet)
        self.assertEqual(
            {r["ot"]: r["logged"] for r in entries if r["date"] == "2026-12-03"},
            {True: 450, False: 900},
        )
        self.assertEqual(days["2026-12-03"]["seconds"], 1350)
        with self.assertRaises(ValueError):
            self.check_entries({"time_spent": [work(-1)]})
        with self.assertRaises(ValueError):
            self.check_entries({"time_spent": [{"date": "2026-12-03", "seconds_spent": 345}]})

    def test_partial_period_and_old_export(self):
        days, entries = self.check_entries(
            {
                "period": {"from": "2026-12-01", "to": "2026-12-02"},
                "time_spent": {
                    "2026-12-01": [
                        {"attributes": {"time": {"type": "work", "seconds_spent": 5200}}}
                    ]
                },
            }
        )
        self.assertIsNone(days["2026-11-30"]["seconds"])
        self.assertEqual(days["2026-12-02"]["seconds"], 0)
        self.assertEqual(days["2026-12-01"]["seconds"], 5200)
        self.assertTrue(all(r["warning"] and r["logged"] is None for r in entries))

    def test_browser_totals_and_unseen_days(self):
        cfg, _, _ = demo()
        data = {
            "period": cfg["period"],
            "tasks": [{"ref": "DEMO-1"}],
            "days": {
                "2026-12-01": {
                    "event": False,
                    "seconds": 100,
                    "entries": [{"ref": "DEMO-1", "seconds": 90}],
                }
            },
        }
        sheet = tracker.browser(data, cfg["period"])
        days, _ = self.check_entries(sheet)
        self.assertEqual(days["2026-12-01"]["seconds"], 100)
        self.assertEqual(days["2026-12-01"]["items"][1]["seconds"], 10)
        self.assertIsNone(days["2026-12-02"]["seconds"])
        with self.assertRaises(ValueError):
            tracker.browser(data, {})
        data["days"]["2026-12-01"]["seconds"] = 80
        with self.assertRaises(ValueError):
            tracker.browser(data, cfg["period"])

    @patch("scripts.tracker.http.client.HTTPSConnection")
    def test_automatic_api_read(self, connect):
        cfg, _, _ = demo()
        result = connect.return_value.getresponse.return_value
        result.status = 200
        tasks = [
            dict(
                id=1,
                internal_id=1,
                project={"identifier": "DEMO"},
                title="Поиск",
                employee="private",
            )
        ]
        result.read.side_effect = [
            json.dumps({"data": item})
            for item in [{"user": {"id": "private"}}, {"time_spent": []}, *([tasks] * 8)]
        ]
        data = tracker.api(cfg, "https://example.invalid/api", "synthetic")
        calls = connect.return_value.request.call_args_list
        self.assertEqual(len(calls), 10)
        self.assertTrue(all(c.args[0] == "GET" and c.args[1].startswith("/api/") for c in calls))
        self.assertEqual(
            parse_qs(urlsplit(calls[1].args[1]).query)["date_until"], ["2026-12-06T23:59:59+03:00"]
        )
        self.assertEqual(len(data["tasks"]), 1)
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("synthetic", json.dumps(data))
        self.assertTrue(connect.return_value.close.called)

    @patch("scripts.tracker.http.client.HTTPSConnection")
    def test_refuses_redirects_and_does_not_fall_back_to_empty_sheet(self, connect):
        cfg, _, _ = demo()
        connect.return_value.getresponse.return_value.status = 302
        with patch.dict(
            "os.environ",
            TIMESHEET_API_BASE="https://example.invalid",
            TIMESHEET_API_TOKEN="synthetic",
        ):
            self.assertNotIn("time_spent", tracker.connected(cfg))
        self.assertEqual(connect.return_value.request.call_count, 1)
        with self.assertRaises(ValueError):
            tracker.api(cfg, "http://example.invalid", "synthetic")
