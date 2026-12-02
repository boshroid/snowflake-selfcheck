"""Warehouse checks on the fictional account: who fires, who stays quiet, and the hand-checked numbers.

Prices are the list defaults (US$3.00 a Platform credit), the window is 30 days, so a monthly
figure equals the window figure. Credits per warehouse are in the fixtures.py docstring.
"""
import unittest

import harness
from harness import by_check, coverage, finding


class WarehouseChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, cls.fx_run, cls.conn = harness.cached_fixture("demo")

    def entities(self, check_id, kind=None):
        return {f["entity"] for f in by_check(self.doc, check_id) if kind is None or f["kind"] == kind}

    # ------------------------------------------------------------------ WH_AUTOSUSPEND
    def test_autosuspend_fires_with_hand_checked_estimates(self):
        # ETL_WH: idle 180, auto-suspend 600 -> 180 x (1 - 60/600) = 162 credits = $486
        f = finding(self.doc, "WH_AUTOSUSPEND", "ETL_WH")
        self.assertEqual(f["kind"], "saving")
        self.assertAlmostEqual(f["est_units_month"], 162.0, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 486.0, places=2)
        self.assertEqual(f["fix_sql"], 'ALTER WAREHOUSE "ETL_WH" SET AUTO_SUSPEND = 60;')
        self.assertEqual(f["evidence"]["IDLE_CREDITS_IN_WINDOW"], 180.0)
        # BI_WH: auto-suspend off -> idle 210 x 0.9 = 189 credits = $567
        f = finding(self.doc, "WH_AUTOSUSPEND", "BI_WH")
        self.assertAlmostEqual(f["est_units_month"], 189.0, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 567.0, places=2)
        self.assertIn("off", f["detail"])
        # DEV_WH: idle 45, auto-suspend 600 -> 40.5 credits
        self.assertAlmostEqual(finding(self.doc, "WH_AUTOSUSPEND", "DEV_WH")["est_units_month"], 40.5, places=2)

    def test_autosuspend_states_the_cache_trade_off(self):
        f = finding(self.doc, "WH_AUTOSUSPEND", "ETL_WH")
        self.assertIn("cache is dropped", f["summary"])

    def test_autosuspend_stays_quiet(self):
        fired = self.entities("WH_AUTOSUSPEND")
        self.assertEqual(fired, {"ETL_WH", "BI_WH", "DEV_WH"})
        # REPORTING_WH: auto-suspend 60. ADAPT_WH: auto-suspend off but Adaptive. LIVE_WH: 86400 but Interactive.
        for quiet in ("REPORTING_WH", "ADAPT_WH", "LIVE_WH", "API_WH", "LOADER_WH"):
            self.assertNotIn(quiet, fired)

    def test_rows_outside_the_window_are_ignored(self):
        # fixtures add 500 credits on 2026-10-15 for ETL_WH and 400 on 2026-11-30 for BI_WH
        self.assertEqual(finding(self.doc, "WH_AUTOSUSPEND", "ETL_WH")["evidence"]["COMPUTE_CREDITS_IN_WINDOW"], 600.0)
        self.assertEqual(finding(self.doc, "WH_AUTOSUSPEND", "BI_WH")["evidence"]["COMPUTE_CREDITS_IN_WINDOW"], 360.0)

    # ------------------------------------------------------------------ WH_IDLE
    def test_idle_config_not_visible_assumes_half(self):
        # LOADER_WH is not in SHOW WAREHOUSES: idle 45 of 90 (50%) -> 45 x 0.5 = 22.5 credits = $67.50
        f = finding(self.doc, "WH_IDLE", "LOADER_WH")
        self.assertEqual(f["kind"], "saving")
        self.assertAlmostEqual(f["est_units_month"], 22.5, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 67.5, places=2)
        self.assertIn("not visible", f["detail"])

    def test_idle_short_autosuspend_is_informational_with_resume_count(self):
        # API_WH: auto-suspend 60, idle 24 of 60 (40%), 60 resumes -> no estimate
        f = finding(self.doc, "WH_IDLE", "API_WH")
        self.assertEqual(f["kind"], "info")
        self.assertEqual(f["est_units_month"], 0.0)
        self.assertEqual(f["est_usd_month"], 0.0)
        self.assertAlmostEqual(f["observed_units_month"], 24.0, places=2)
        self.assertEqual(f["evidence"]["RESUMES_IN_WINDOW"], 60)
        self.assertEqual(f["evidence"]["IDLE_PERCENT"], 40.0)

    def test_idle_stays_quiet(self):
        fired = self.entities("WH_IDLE")
        self.assertEqual(fired, {"LOADER_WH", "API_WH"})
        # ETL_WH, BI_WH, DEV_WH: already flagged by WH_AUTOSUSPEND. REPORTING_WH: idle 12.5%.
        # TINY_WH: 50% idle but only 0.3 credits. ADAPT_WH: attribution NULL. LIVE_WH: Interactive.
        for quiet in ("ETL_WH", "BI_WH", "DEV_WH", "REPORTING_WH", "TINY_WH", "ADAPT_WH", "LIVE_WH", "ML_WH"):
            self.assertNotIn(quiet, fired)

    # ------------------------------------------------------------------ WH_OVERSIZED
    def test_oversized_fires(self):
        # REPORTING_WH: Large, 402 light queries, compute 480 -> 0.5 x 480 = 240 credits = $720
        f = finding(self.doc, "WH_OVERSIZED", "REPORTING_WH")
        self.assertEqual(f["kind"], "saving")
        self.assertAlmostEqual(f["est_units_month"], 240.0, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 720.0, places=2)
        self.assertTrue(f["fix_sql"].startswith("-- ALTER WAREHOUSE"))
        self.assertIn("'MEDIUM'", f["fix_sql"])
        self.assertEqual(f["evidence"]["P95_EXECUTION_SECONDS"], 2.0)

    def test_oversized_ignores_remote_spill_when_query_acceleration_is_on(self):
        # QAS_WH: remote spill on every query, but QAS is enabled -> 0.5 x 60 = 30 credits
        f = finding(self.doc, "WH_OVERSIZED", "QAS_WH")
        self.assertAlmostEqual(f["est_units_month"], 30.0, places=2)
        self.assertEqual(f["evidence"]["QUERY_ACCELERATION"], "on")
        self.assertGreater(f["evidence"]["REMOTE_SPILL_BYTES"], 0)

    def test_oversized_stays_quiet(self):
        fired = self.entities("WH_OVERSIZED")
        self.assertEqual(fired, {"REPORTING_WH", "BI_WH", "DEV_WH", "QAS_WH"})
        # ETL_WH spills to local disk; SERVE_WH queues; ADHOC_WH has only 50 queries; API_WH is X-Small;
        # ML_WH is Snowpark-optimized.
        for quiet in ("ETL_WH", "SERVE_WH", "ADHOC_WH", "API_WH", "ML_WH", "STREAM_WH"):
            self.assertNotIn(quiet, fired)

    # ------------------------------------------------------------------ de-duplication
    def test_oversized_is_reduced_by_the_idle_claim(self):
        # DEV_WH: 0.5 x 240 = 120 raw, minus the 40.5 WH_AUTOSUSPEND already claimed -> 79.5 = $238.50
        f = finding(self.doc, "WH_OVERSIZED", "DEV_WH")
        self.assertAlmostEqual(f["est_units_raw"], 120.0, places=2)
        self.assertAlmostEqual(f["est_units_month"], 79.5, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 238.5, places=2)
        self.assertTrue(any("WH_AUTOSUSPEND" in n for n in f["notes"]))

    def test_oversized_fully_covered_becomes_informational(self):
        # BI_WH: 0.5 x 360 = 180 raw, but WH_AUTOSUSPEND already claims 189 -> nothing left
        f = finding(self.doc, "WH_OVERSIZED", "BI_WH")
        self.assertEqual(f["kind"], "info")
        self.assertEqual(f["est_units_month"], 0.0)
        self.assertEqual(f["est_usd_month"], 0.0)
        self.assertAlmostEqual(f["est_units_raw"], 180.0, places=2)

    def test_no_warehouse_is_claimed_for_more_than_its_compute(self):
        compute = {"ETL_WH": 600, "BI_WH": 360, "DEV_WH": 240, "REPORTING_WH": 480, "SERVE_WH": 720,
                   "STREAM_WH": 270, "QAS_WH": 60, "LOADER_WH": 90}
        claimed = {}
        for f in self.doc["findings"]:
            if f["kind"] == "saving" and f["unit"] == "platform_credits" and f["entity"] in compute:
                claimed[f["entity"]] = claimed.get(f["entity"], 0) + f["est_units_month"]
        for wh, units in claimed.items():
            self.assertLessEqual(units, compute[wh], wh)

    def test_total_is_the_sum_of_the_ranked_savings(self):
        savings = [f for f in self.doc["findings"] if f["kind"] == "saving"]
        self.assertAlmostEqual(self.doc["totals"]["est_usd_month"], sum(f["est_usd_month"] for f in savings), places=2)
        # warehouses: 810 + 720 + 567 + 486 + 238.5 + 135 + 121.5 + 90 + 67.5 + 45 = 3280.50; AI: 9.00
        self.assertAlmostEqual(self.doc["totals"]["by_category"]["warehouses"], 3280.5, places=2)
        self.assertAlmostEqual(self.doc["totals"]["by_category"]["ai"], 9.0, places=2)
        # changed with the storage checks: the total was 3289.50 while only warehouses and AI existed.
        # storage adds 69 + 66.70 + 57.50 + 40.25 + 17.25 = 250.70 (see test_checks_storage.py)
        self.assertAlmostEqual(self.doc["totals"]["by_category"]["storage"], 250.7, places=2)
        self.assertAlmostEqual(self.doc["totals"]["est_usd_month"], 3289.5 + 250.7, places=2)
        usd = [f["est_usd_month"] for f in savings]
        self.assertEqual(usd, sorted(usd, reverse=True))

    # ------------------------------------------------------------------ WH_MULTICLUSTER
    def test_multicluster_fires(self):
        # SERVE_WH: min 2, compute 720, 30 of 40 intervals low -> 720 x 1/2 x 0.75 = 270 credits = $810
        f = finding(self.doc, "WH_MULTICLUSTER", "SERVE_WH")
        self.assertAlmostEqual(f["est_units_month"], 270.0, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 810.0, places=2)
        self.assertIn("Auto-scale", f["detail"])
        # STREAM_WH: min = max = 3, compute 270, 5 of 20 low -> 270 x 2/3 x 0.25 = 45 credits
        f = finding(self.doc, "WH_MULTICLUSTER", "STREAM_WH")
        self.assertAlmostEqual(f["est_units_month"], 45.0, places=2)
        self.assertIn("Maximized", f["detail"])

    def test_multicluster_stays_quiet(self):
        # REPORTING_WH scales 1 to 3: a minimum of 1 is not flagged
        self.assertEqual(self.entities("WH_MULTICLUSTER"), {"SERVE_WH", "STREAM_WH"})

    # ------------------------------------------------------------------ WH_CLOUD_SERVICES
    def test_cloud_services_fires(self):
        # three days at 16 used with an 11 allowance -> 5 billed each = 15 credits = $45
        fs = by_check(self.doc, "WH_CLOUD_SERVICES")
        self.assertEqual(len(fs), 1)
        f = fs[0]
        self.assertEqual(f["entity"], "This account")
        self.assertAlmostEqual(f["est_units_month"], 15.0, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 45.0, places=2)
        self.assertEqual(f["evidence"]["DAYS_OVER_ALLOWANCE"], 3)
        self.assertEqual(f["evidence"]["CLOUD_SERVICES_CREDITS_USED_IN_WINDOW"], 183.0)
        self.assertEqual(f["evidence"]["TOP_WAREHOUSES_BY_CLOUD_SERVICES_SHARE"],
                         "API_WH 25% of its compute (15.0 credits); BI_WH 5% of its compute (18.0 credits); "
                         "ETL_WH 4% of its compute (24.0 credits)")
        self.assertEqual(f["evidence"]["TOP_QUERY_TYPES_BY_CLOUD_SERVICES"],
                         "SHOW (6.0 credits); SELECT (4.5 credits); DESCRIBE (1.2 credits)")

    def test_cloud_services_stays_quiet_when_fully_adjusted(self):
        doc, _, _ = harness.cached_fixture("clean")
        self.assertEqual(by_check(doc, "WH_CLOUD_SERVICES"), [])
        self.assertEqual(coverage(doc, "WH_CLOUD_SERVICES")["status"], "ok")

    # ------------------------------------------------------------------ WH_GEN2_PREMIUM
    def test_gen2_premium_is_informational(self):
        # REPORTING_WH: generation 2 on AWS, compute 480 -> 480 x (1 - 1/1.35) = 124.44 credits
        f = finding(self.doc, "WH_GEN2_PREMIUM", "REPORTING_WH")
        self.assertEqual(f["kind"], "info")
        self.assertEqual(f["est_units_month"], 0.0)
        self.assertEqual(f["est_usd_month"], 0.0)
        self.assertAlmostEqual(f["observed_units_month"], 124.44, places=2)
        self.assertAlmostEqual(f["observed_usd_month"], 373.32, places=2)
        self.assertIn("1.35", f["detail"])
        self.assertIn("26%", f["detail"])
        # ETL_WH: legacy RESOURCE_CONSTRAINT = STANDARD_GEN_2, compute 600 -> 155.56 credits
        f = finding(self.doc, "WH_GEN2_PREMIUM", "ETL_WH")
        self.assertEqual(f["evidence"]["GENERATION"], "2")
        self.assertAlmostEqual(f["observed_units_month"], 155.56, places=2)

    def test_gen2_unknown_generation_says_unknown(self):
        f = finding(self.doc, "WH_GEN2_PREMIUM", "DEV_WH")
        self.assertEqual(f["evidence"]["GENERATION"], "unknown")
        self.assertIsNone(f["observed_units_month"])
        self.assertIn("unknown", f["detail"].lower())

    def test_gen2_stays_quiet_for_gen1_and_other_types(self):
        fired = self.entities("WH_GEN2_PREMIUM")
        self.assertEqual(fired, {"REPORTING_WH", "ETL_WH", "DEV_WH"})
        self.assertNotIn("BI_WH", fired)        # generation 1
        self.assertNotIn("ML_WH", fired)        # Snowpark-optimized

    def test_gen2_uses_the_azure_multiplier_on_azure(self):
        # 480 x (1 - 1/1.25) = 96 credits
        doc, _, _ = harness.run_fixture("demo", only="warehouses", region="AZURE_EASTUS2")
        f = finding(doc, "WH_GEN2_PREMIUM", "REPORTING_WH")
        self.assertAlmostEqual(f["observed_units_month"], 96.0, places=2)
        self.assertIn("1.25", f["detail"])
        self.assertIn("20%", f["detail"])

    # ------------------------------------------------------------------ run-level behaviour
    def test_days_override_keeps_the_monthly_figure(self):
        # 15-day window: ETL_WH idle is 6 a day -> 90 x 0.9 = 81 in the window, x 30/15 = 162 a month
        doc, run, _ = harness.run_fixture("demo", only="warehouses", overrides={"LOOKBACK_DAYS": 15})
        f = finding(doc, "WH_AUTOSUSPEND", "ETL_WH")
        self.assertAlmostEqual(f["est_units_month"], 162.0, places=2)
        self.assertEqual(f["evidence"]["COMPUTE_CREDITS_IN_WINDOW"], 300.0)
        self.assertEqual(doc["window"]["lookback_days"], 15)

    def test_threshold_override(self):
        # raising the auto-suspend threshold to 900 seconds leaves only BI_WH (off) flagged
        doc, _, _ = harness.run_fixture("demo", only="warehouses", overrides={"MAX_AUTO_SUSPEND_S": 900})
        self.assertEqual({f["entity"] for f in by_check(doc, "WH_AUTOSUSPEND")}, {"BI_WH"})

    def test_show_warehouses_returns_nothing(self):
        doc, _, _ = harness.run_fixture("demo", only="warehouses", show_visible=False)
        for cid in ("WH_AUTOSUSPEND", "WH_OVERSIZED", "WH_MULTICLUSTER", "WH_GEN2_PREMIUM"):
            c = coverage(doc, cid)
            self.assertEqual(c["status"], "skipped", cid)
            self.assertIn("config not visible", c["reason"])
            self.assertEqual(by_check(doc, cid), [])
        # WH_IDLE still runs and assumes half of idle: BI_WH idle 210 -> 105; ETL_WH 180 -> 90
        self.assertAlmostEqual(finding(doc, "WH_IDLE", "BI_WH")["est_units_month"], 105.0, places=2)
        self.assertAlmostEqual(finding(doc, "WH_IDLE", "ETL_WH")["est_units_month"], 90.0, places=2)
        self.assertIsNone(finding(doc, "WH_IDLE", "ADAPT_WH"))     # attribution is NULL for Adaptive
        self.assertTrue(any("config not visible" in n for n in doc["notes"]))
        self.assertEqual(coverage(doc, "WH_CLOUD_SERVICES")["status"], "ok")

    def test_fixture_table_mode_matches_inlined_values(self):
        """The spec's test mode (wh_config read FROM the fixture table) gives the same rows as the
        production path (SHOW rows inlined as VALUES)."""
        for cid, res in self.fx_run.results.items():
            if not res.check.needs_show:
                continue
            rows = harness.run_check_sql(self.conn.con, res.check, self.fx_run.probe)
            self.assertEqual(rows, res.rows, cid)


if __name__ == "__main__":
    unittest.main()
