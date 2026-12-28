from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dashboard
import demo


class DemoTests(unittest.TestCase):
    def test_run_log_and_usage_show_distinct_outcomes_and_one_active_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = demo.prepare(root)
            with patch.object(dashboard.ga, "LOG", root / "loop" / "gh-agent.log"), \
                 patch.object(dashboard, "_log_cache", {"sig": None, "runs": []}):
                runs = dashboard.parse_runs([demo.REPO])

        self.assertEqual(["comment", "new-pr", "draft", None], [row["outcome"] for row in runs])
        self.assertEqual(demo.ACTIVE_UNIT, runs[-1]["unit"])
        self.assertEqual(30, len({datetime.fromisoformat(s["oldest_timestamp"]).date()
                                  for s in sessions if s["user_agent"] == "demo/console"}
                                 | {datetime.fromisoformat(sessions[-1]["latest_timestamp"]).date()}))
        self.assertEqual([f"demo-usage-{row['number']}" for row in runs],
                         [s["session_id"] for s in sessions[-len(runs):]])

    def test_azure_demo_billing_has_a_month_of_varying_daily_costs(self):
        rows = demo.azure_query({"dataset": {"granularity": "Daily"}})
        ai = [row for row in rows if row["ServiceName"] == "Foundry Models"]

        self.assertEqual(30, len({row["UsageDate"] for row in ai}))
        self.assertGreater(len({row["Cost"] for row in ai}), 10)
        self.assertTrue(all(row["Cost"] > 0 for row in rows))
