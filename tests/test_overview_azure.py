import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from overview import sources


def throttled(seconds):
    return HTTPError(None, 429, "Too Many Requests", {
        "x-ms-ratelimit-microsoft.costmanagement-clienttype-retry-after": str(seconds),
    }, None)


class FlatDeploymentTests(unittest.TestCase):
    def test_overview_imports_its_sources_from_a_flat_deployment(self):
        root = Path(__file__).resolve().parents[1]
        files = ("overview/overview.py", "overview/sources.py", "settings.py", "access.py")
        with tempfile.TemporaryDirectory() as directory:
            for filename in files:
                shutil.copyfile(root / filename, Path(directory) / Path(filename).name)
            subprocess.run(
                [sys.executable, "-B", "-c", "import overview; assert overview.sources.__name__ == 'sources'"],
                cwd=directory, env={"HOME": directory}, check=True,
            )


class AzureRetryTest(unittest.TestCase):
    @patch.object(sources.time, "sleep")
    @patch.object(sources, "_req1")
    def test_waits_for_longest_azure_retry_header(self, request, sleep):
        error = throttled(35)
        error.headers["Retry-After"] = "10"
        error.headers["x-ms-ratelimit-microsoft.costmanagement-qpu-retry-after"] = "25"
        request.side_effect = [error, {"ok": True}]
        self.assertEqual(sources._req("https://example.invalid"), {"ok": True})
        sleep.assert_called_once_with(36)

    @patch.object(sources.time, "sleep")
    @patch.object(sources, "_req1", side_effect=throttled(150))
    def test_long_cooldown_is_left_to_the_cache(self, request, sleep):
        with self.assertRaises(HTTPError):
            sources._req("https://example.invalid")
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()


class AzureForecastTest(unittest.TestCase):
    ENV = {"OV_AZ_TENANT": "t", "OV_AZ_SUBSCRIPTION": "s", "OV_AZ_CLIENT_ID": "c", "OV_AZ_CLIENT_SECRET": "x",
           "OV_AZ_CREDIT_START": "2026-03-20", "OV_AZ_CREDIT_EXPIRES": "2027-03-15", "OV_AZ_CREDIT_USD": "2000"}

    def costs(self, rows, today=date(2026, 12, 24), **environment):
        rows = [{"UsageDate": int(day), "ServiceName": "Foundry Models", "Cost": cost} for day, cost in rows]
        with patch.dict(sources.settings._startup_env, self.ENV | environment), patch.object(sources, "_az_query", return_value=rows), \
                patch.object(sources, "date", wraps=date) as clock:
            clock.today.return_value = today
            return sources.azure_costs()

    def test_unset_credit_shows_actual_charges_without_a_grant_forecast(self):
        d = self.costs([("20261207", 10)], OV_AZ_CREDIT_USD="")
        self.assertEqual(d["spent"], 10)
        self.assertEqual(d["credit_usd"], 0)
        self.assertIsNone(d["credit_start"])
        self.assertIsNone(d["forecast"])

    def test_past_burst_moves_only_the_busy_forecast(self):
        d = self.costs([("20261207", 1400)] + [(f"202612{n}", 2) for n in range(16, 23)])
        self.assertEqual(d["credit_renews"], "2027-03-15")
        self.assertEqual(d["rate_per_day"], 2)
        self.assertEqual(d["forecast"]["days_left"], 81)
        self.assertEqual(d["forecast"]["over_by"], 0)
        self.assertIsNone(d["forecast"]["runout_date"])
        self.assertEqual(d["forecast"]["busy"]["runout_date"], "2027-01-05")

    def test_unsettled_days_do_not_lower_the_pace(self):
        d = self.costs([(f"202612{n}", 70) for n in range(16, 23)])
        self.assertEqual(d["rate_per_day"], 70)
        self.assertEqual(d["forecast"]["runout_date"], "2027-01-14")

    def test_expired_credit_does_not_roll_over(self):
        d = self.costs([("20261207", 10)], today=date(2027, 4, 1))
        self.assertEqual((d["credit_renews"], d["forecast"]["days_left"]), ("2027-03-15", 0))


class AzureBillingCacheTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "cache" / "azure.json"
        self.enterContext(patch.dict(sources.settings._startup_env, {
            "OV_AZ_TENANT": "tenant", "OV_AZ_SUBSCRIPTION": "subscription", "OV_AZ_CLIENT_ID": "client",
            "OV_AZ_CLIENT_SECRET": "test-secret", "OV_AZ_CREDIT_START": "2026-03-20", "OV_AZ_CREDIT_USD": "2000",
        }))
        self.cache = sources.AzureBillingCache(self.path)

    @patch.object(sources, "Thread")
    @patch.object(sources, "azure_costs", side_effect=throttled(150))
    def test_cold_failure_is_visible_and_obeys_cooldown(self, costs, thread):
        self.assertEqual(self.cache.get(), {"loading": True})
        self.assertEqual(self.cache.get(), {"loading": True})
        thread.assert_called_once()
        with patch.object(sources.time, "time", return_value=1000):
            thread.call_args.kwargs["target"]()
            self.assertIn("429", self.cache.get()["error"])
        costs.assert_called_once()
        self.assertEqual(self.cache.refresh_after, 1151)
        thread.assert_called_once()

    def test_restart_and_partial_failure_keep_last_successful_data(self):
        meters = [{"meter": "Tokens", "cost": 2.5}]
        with patch.object(sources, "azure_costs", return_value={"configured": True, "spent": 12}), \
                patch.object(sources, "azure_ai_meters", return_value=meters):
            self.cache._refresh()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertNotIn("test-secret", self.path.read_text())

        restarted = sources.AzureBillingCache(self.path)
        first = restarted.get()
        self.assertEqual(first["spent"], 12)
        self.assertEqual(first["ai_meters"], meters)
        with patch.object(sources, "azure_costs", return_value={"configured": True, "spent": 14}), \
                patch.object(sources, "azure_ai_meters", side_effect=throttled(15)):
            restarted._refresh()
        partial = restarted.get()
        self.assertEqual(partial["spent"], 14)
        self.assertEqual(partial["ai_meters"], meters)
        self.assertEqual(partial["ai_meters_checked"], first["ai_meters_checked"])
        self.assertIn("429", partial["ai_meters_error"])

        with patch.object(sources, "azure_costs", side_effect=throttled(15)):
            restarted._refresh()
        stale = restarted.get()
        self.assertEqual(stale["spent"], 14)
        self.assertIn("429", stale["error"])
        self.assertEqual(stale["stale_since"], partial["checked"])
        with patch.dict(sources.settings._startup_env, {"OV_AZ_SUBSCRIPTION": "other-subscription"}):
            self.assertIsNone(sources.AzureBillingCache(self.path).value)
