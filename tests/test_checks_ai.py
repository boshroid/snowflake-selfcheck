"""AI checks on the fictional account.

Hand calculation for the demo account (30-day window, list prices: AI credit $2, Platform credit $3):

  Counted once (AI credits):   AI functions 40.5 + agents 7.5 + CoWork 2.0 + CoCo 8.0
                               + search (serving 5.0 + batch 1.0) + guardrails 0.5        = 64.5
  Counted once (Platform):     Analyst API 6.7 + fine-tuning 3.3                          = 10.0
  Would be counted twice:      search embeddings 3.0 + three CORTEX_CODE views 8.0 + AISQL 37.5
                               + document processing 2.0 + search serving 5.0 + search batch 1.0
                               + per-user roll-up 52.5                                    = 109.0
  Warehouse credits of the AI-function queries: ETL_WH 6.0 + REPORTING_WH 3.0 + DEV_WH 0.4 = 9.4
  Dollars: 64.5 x 2 + 10 x 3 + 9.4 x 3 = 187.20
"""
import unittest

import fixtures
import harness
import schema
from harness import by_check, coverage, finding
from vw_selfcheck import runner

ALLIN = ("AI_ALLIN", "All AI features")
DOUBLE = ("AI_DOUBLE_COUNT", "Naive sum of every AI usage view")
DEPRECATED = ("AI_DEPRECATED_VIEWS", "Retiring AI usage views")


def table(f, title_start):
    for t in f["tables"]:
        if t["title"].startswith(title_start):
            return t["rows"]
    raise KeyError(title_start)


class AIChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, cls.fx_run, cls.conn = harness.cached_fixture("demo")

    # ------------------------------------------------------------------ AI_ALLIN
    def test_allin_totals(self):
        f = finding(self.doc, *ALLIN)
        self.assertEqual(f["kind"], "info")
        self.assertEqual(f["est_usd_month"], 0.0)                 # an overview, never a saving
        ev = f["evidence"]
        self.assertAlmostEqual(ev["AI_CREDITS_A_MONTH"], 64.5, places=2)
        self.assertAlmostEqual(ev["PLATFORM_CREDITS_A_MONTH_ANALYST_API_AND_FINE_TUNING"], 10.0, places=2)
        self.assertAlmostEqual(ev["WAREHOUSE_CREDITS_A_MONTH_FOR_AI_FUNCTION_QUERIES"], 9.4, places=2)
        self.assertAlmostEqual(f["observed_usd_month"], 187.2, places=2)

    def test_allin_breakdowns(self):
        f = finding(self.doc, *ALLIN)
        feature = {(r[0], r[2]): r[1] for r in table(f, "By feature (")}
        self.assertEqual(feature[("AI functions", "AI Credits")], 40.5)
        self.assertEqual(feature[("Cortex Search", "AI Credits")], 6.0)          # embeddings left out
        self.assertEqual(feature[("CoCo (Cortex Code)", "AI Credits")], 8.0)     # once, not twice
        self.assertEqual(feature[("Cortex Analyst API", "Platform Credits")], 6.7)
        user = {(r[0], r[2]): r[1] for r in table(f, "By user")}
        # ANALYST_ONE: AI functions 25 + agents 7.5 + CoCo snowsight 1.5 + guardrails 0.5 = 34.5
        self.assertEqual(user[("ANALYST_ONE", "AI Credits")], 34.5)
        self.assertEqual(user[("user id 203", "AI Credits")], 2.5)               # 203 is not in USERS
        wh = {r[0]: (r[1], r[2]) for r in table(f, "By warehouse")}
        self.assertEqual(wh["ETL_WH"], (25.0, 6.0))
        self.assertEqual(wh["REPORTING_WH"], (10.0, 3.0))
        self.assertEqual(wh["DEV_WH"], (2.5, 0.4))
        model = {(r[0], r[1]): r[2] for r in table(f, "By feature and model")}
        self.assertEqual(model[("AI functions", "llama3.1-70b")], 25.0)

    def test_allin_says_rest_api_is_tokens_only(self):
        f = finding(self.doc, *ALLIN)
        self.assertTrue(any("1,200,000 tokens" in n and "Tokens only" in n for n in f["notes"]))

    def test_allin_leaves_unwindowed_gateway_credits_out(self):
        f = finding(self.doc, *ALLIN)
        self.assertTrue(any("AI Gateway: 9 credits over all retained history" in n for n in f["notes"]))
        self.assertNotIn("AI Gateway", {r[0] for r in table(f, "By feature (")})

    def test_allin_metering_cross_check_lists_unknown_service_types(self):
        f = finding(self.doc, *ALLIN)
        rows = {r[0]: r for r in table(f, "Billing cross-check")}
        self.assertEqual(rows["AI_FUNCTIONS"][1], 40.5)
        self.assertEqual(rows["AI_FUNCTIONS"][2], "yes")
        self.assertTrue(rows["CORTEX_NEW_THING"][2].startswith("no"))
        self.assertNotIn("PIPE", rows)
        self.assertNotIn("WAREHOUSE_METERING", rows)
        self.assertTrue(any("CORTEX_NEW_THING" in n for n in f["notes"]))

    # ------------------------------------------------------------------ AI_DOUBLE_COUNT
    def test_double_count(self):
        f = finding(self.doc, *DOUBLE)
        self.assertEqual(f["kind"], "info")
        self.assertAlmostEqual(f["evidence"]["NAIVE_SUM_CREDITS_IN_WINDOW"], 183.5, places=2)
        self.assertAlmostEqual(f["evidence"]["DE_DUPLICATED_CREDITS_IN_WINDOW"], 74.5, places=2)
        self.assertAlmostEqual(f["observed_units_month"], 109.0, places=2)
        self.assertAlmostEqual(f["observed_usd_month"], 218.0, places=2)
        rows = {r[0]: r for r in f["tables"][0]["rows"]}
        self.assertEqual(rows["CORTEX_SEARCH_DAILY_USAGE_HISTORY"][1:4], [9.0, 6.0, 3.0])
        self.assertEqual(rows["CORTEX_AISQL_USAGE_HISTORY"][1:4], [37.5, 0.0, 37.5])
        self.assertEqual(rows["USER_AI_USAGE_HISTORY"][1:4], [52.5, 0.0, 52.5])
        self.assertEqual(rows["SNOWFLAKE_COCO_USAGE_HISTORY"][1:4], [8.0, 8.0, 0.0])
        self.assertEqual(rows["CORTEX_CODE_CLI_USAGE_HISTORY"][1:4], [6.0, 0.0, 6.0])

    # ------------------------------------------------------------------ AI_DEPRECATED_VIEWS
    def test_deprecated_views_listed_with_dates(self):
        f = finding(self.doc, *DEPRECATED)
        rows = {r[0]: r for r in f["tables"][0]["rows"]}
        self.assertEqual(set(rows), {"CORTEX_FUNCTIONS_USAGE_HISTORY", "CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY",
                                     "CORTEX_AISQL_USAGE_HISTORY", "CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY"})
        self.assertIn("2025-11-21", rows["CORTEX_FUNCTIONS_USAGE_HISTORY"][1])
        self.assertIn("2026-11-22", rows["CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY"][1])
        self.assertIn("2027-01-15", rows["CORTEX_AISQL_USAGE_HISTORY"][1])
        self.assertIn("no date", rows["CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY"][1])
        self.assertEqual(rows["CORTEX_FUNCTIONS_USAGE_HISTORY"][2], "no rows in the window")   # frozen in 2025
        self.assertIn("37.5", rows["CORTEX_AISQL_USAGE_HISTORY"][2])
        self.assertEqual(f["evidence"]["CUT_OVER_DATE_FOR_AI_FUNCTION_DATA"], "2026-01-05")

    def test_deprecated_views_quiet_when_they_are_gone(self):
        con = fixtures.build("demo", omit_views=["CORTEX_FUNCTIONS_USAGE_HISTORY", "CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY",
                                                 "CORTEX_AISQL_USAGE_HISTORY", "CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY"])
        doc, _, _ = harness.run_on(con, only="ai")
        self.assertIsNone(finding(doc, *DEPRECATED))
        self.assertEqual(coverage(doc, "AI_DEPRECATED_VIEWS")["reason"], "no retiring view is visible")
        # and the de-duplicated total does not move: none of those views was ever part of it
        self.assertAlmostEqual(finding(doc, *ALLIN)["evidence"]["AI_CREDITS_A_MONTH"], 64.5, places=2)

    # ------------------------------------------------------------------ AI_LARGE_WAREHOUSE
    def test_large_warehouse_fires(self):
        # ETL_WH is Large (8 credits an hour): 3 queries x 2.0 warehouse credits x (1 - 4/8) = 3.0 = $9
        f = finding(self.doc, "AI_LARGE_WAREHOUSE", "ETL_WH")
        self.assertEqual(f["kind"], "saving")
        self.assertAlmostEqual(f["est_units_month"], 3.0, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 9.0, places=2)
        self.assertEqual(f["unit"], "platform_credits")
        self.assertEqual(f["evidence"]["AI_FUNCTION_QUERIES"], 3)

    def test_large_warehouse_stays_quiet_on_medium(self):
        # DEV_WH is Medium: q-ai-06 ran there and is not flagged
        self.assertIsNone(finding(self.doc, "AI_LARGE_WAREHOUSE", "DEV_WH"))

    def test_large_warehouse_does_not_reclaim_what_oversized_claimed(self):
        # REPORTING_WH: 3.0 x (1 - 4/8) = 1.5 raw, but WH_OVERSIZED already claims half of that warehouse
        f = finding(self.doc, "AI_LARGE_WAREHOUSE", "REPORTING_WH")
        self.assertEqual(f["kind"], "info")
        self.assertEqual(f["est_units_month"], 0.0)
        self.assertAlmostEqual(f["est_units_raw"], 1.5, places=2)
        self.assertTrue(any("WH_OVERSIZED" in n for n in f["notes"]))

    # ------------------------------------------------------------------ fallbacks
    def test_coco_view_missing_falls_back_to_the_three_code_views(self):
        with harness.hidden_view(self.conn.con, "SNOWFLAKE_COCO_USAGE_HISTORY"):
            doc, _, _ = harness.run_on(self.conn.con, only="ai")
        f = finding(doc, *ALLIN)
        self.assertAlmostEqual(f["evidence"]["AI_CREDITS_A_MONTH"], 64.5, places=2)      # same spend, other source
        self.assertTrue(any("CORTEX_CODE_*" in n for n in f["notes"]))
        self.assertAlmostEqual(finding(doc, *DOUBLE)["observed_units_month"], 101.0, places=2)   # 109 - 8
        self.assertEqual(coverage(doc, "AI_SRC_COCO")["status"], "skipped")

    def test_ai_functions_view_missing_falls_back_to_aisql(self):
        with harness.hidden_view(self.conn.con, "CORTEX_AI_FUNCTIONS_USAGE_HISTORY"):
            doc, _, _ = harness.run_on(self.conn.con, only="ai")
        f = finding(doc, *ALLIN)
        # AI functions 37.5 from AISQL instead of 40.5 -> 61.5
        self.assertAlmostEqual(f["evidence"]["AI_CREDITS_A_MONTH"], 61.5, places=2)
        self.assertTrue(any("CORTEX_AISQL_USAGE_HISTORY for the whole window" in n for n in f["notes"]))
        for cid in ("AI_SRC_AI_FUNCTIONS", "AI_SRC_QUERY_WAREHOUSE", "AI_LARGE_WAREHOUSE"):
            c = coverage(doc, cid)
            self.assertEqual(c["status"], "skipped")
            self.assertIn("CORTEX_AI_FUNCTIONS_USAGE_HISTORY", c["reason"])

    def test_aisql_date_cut_over(self):
        # with a 340-day window the 2025-12-28 row (7.0 credits) is before the 2026-01-05 cut-over
        _, run, _ = harness.run_fixture("demo", only="ai", overrides={"LOOKBACK_DAYS": 340})
        rows = run.results["AI_SRC_AISQL"].rows
        self.assertAlmostEqual(sum(r["CREDITS"] for r in rows if r["SAFE_TO_SUM"] == 1), 7.0, places=2)
        self.assertAlmostEqual(sum(r["CREDITS"] for r in rows if r["SAFE_TO_SUM"] == 0), 37.5, places=2)
        # the frozen legacy view (data ends 2025-11-21) is outside even this window: its 50 credits never appear
        self.assertEqual(run.results["AI_SRC_FUNCTIONS_LEGACY"].rows, [])
        self.assertEqual(run.results["AI_SRC_FUNCTIONS_LEGACY"].status, "ok")

    def test_gateway_with_a_time_column_is_windowed_and_counted(self):
        doc, run, _ = harness.run_fixture("demo", only="ai", gateway_time_column=True)
        self.assertEqual(run.results["AI_SRC_GATEWAY"].missing_optional, [])
        self.assertAlmostEqual(sum(r["CREDITS"] for r in run.results["AI_SRC_GATEWAY"].rows), 5.0, places=2)
        f = finding(doc, *ALLIN)
        self.assertAlmostEqual(f["evidence"]["AI_CREDITS_A_MONTH"], 69.5, places=2)       # 64.5 + 5.0
        self.assertFalse(any("AI Gateway:" in n for n in f["notes"]))

    def test_users_view_missing_shows_ids(self):
        with harness.hidden_view(self.conn.con, "USERS"):
            doc, run, _ = harness.run_on(self.conn.con, only="ai")
        keys = {r["USER_KEY"] for r in run.results["AI_SRC_AI_FUNCTIONS"].rows}
        self.assertIn("user id 201", keys)
        c = coverage(doc, "AI_SRC_AI_FUNCTIONS")
        self.assertEqual(c["status"], "ok")
        self.assertTrue(any("ACCOUNT_USAGE.USERS is not visible" in n for n in c["notes"]))
        self.assertAlmostEqual(finding(doc, *ALLIN)["evidence"]["AI_CREDITS_A_MONTH"], 64.5, places=2)

    def test_every_ai_view_removed_in_turn(self):
        """Take each AI view (and each optional view) away, one at a time: the run completes, the
        coverage says which query was skipped or which fallback ran, and nothing errors."""
        checks = runner.load_checks()
        views = [v.split(".")[-1] for v in schema.VIEWS if v.startswith("ACCOUNT_USAGE.")]
        self.assertGreaterEqual(len(views), 25)
        for view in views:
            fq = "SNOWFLAKE.ACCOUNT_USAGE." + view
            with self.subTest(view=view):
                with harness.hidden_view(self.conn.con, view):
                    doc, run, _ = harness.run_on(self.conn.con)
                self.assertFalse([c for c in doc["coverage"] if c["status"] == "error"], view)
                for check in checks:
                    c = coverage(doc, check.id)
                    if fq in check.requires:
                        self.assertEqual(c["status"], "skipped", check.id)
                        self.assertIn(fq, c["reason"])
                    else:
                        self.assertEqual(c["status"], "ok", check.id)
                        if fq in check.optional:
                            self.assertTrue(any(fq in n for n in c["notes"]), check.id)
                self.assertIsInstance(doc["totals"]["est_usd_month"], float)

    def test_no_ai_view_visible_at_all(self):
        omit = [v for v in schema.VIEWS if "CORTEX" in v or "_AI_" in v or "COCO" in v or "COWORK" in v
                or "AI_GATEWAY" in v or "DOCUMENT_AI" in v or "METERING_DAILY" in v]
        doc, _, _ = harness.run_fixture("demo", only="ai", omit_views=omit)
        self.assertEqual([f for f in doc["findings"] if f["category"] == "ai"], [])
        for cid in ("AI_ALLIN", "AI_DOUBLE_COUNT", "AI_DEPRECATED_VIEWS"):
            c = coverage(doc, cid)
            self.assertEqual(c["status"], "skipped")
            self.assertIn("no AI usage view is visible", c["reason"])


if __name__ == "__main__":
    unittest.main()
