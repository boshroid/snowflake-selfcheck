"""The framework: check-file parsing, parameter overrides, optional blocks, wh_config, degrade paths."""
import unittest

import fixtures
import harness
from harness import by_check, coverage, finding
from vw_selfcheck import guard, runner

MINI = """-- @id: T_DEMO
-- @title: A test check
-- @category: storage
-- @unit: storage_tb
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLES
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY Needs Enterprise Edition.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage
WITH params AS (
  SELECT 90 AS USAGE_LOOKBACK_DAYS, 1.5 AS MIN_GB, 'STG_%' AS NAME_PATTERN   -- comment with (parens)
),
used AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY>
    SELECT QUERY_ID FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY
    --<else>
    -- SELECT NULL::VARCHAR AS QUERY_ID FROM params WHERE 1 = 0
    --</optional>
)
SELECT 'X' AS ENTITY, 1 AS EST_UNITS_MONTH FROM params
;
"""


class ParseAndRewrite(unittest.TestCase):
    def test_every_shipped_check_parses_and_is_valid(self):
        checks = runner.load_checks()
        ids = [c.id for c in checks]
        self.assertEqual(len(ids), len(set(ids)))
        for cid in ("WH_AUTOSUSPEND", "WH_IDLE", "WH_OVERSIZED", "WH_MULTICLUSTER", "WH_CLOUD_SERVICES",
                    "WH_GEN2_PREMIUM", "AI_LARGE_WAREHOUSE", "AI_SRC_AI_FUNCTIONS", "AI_SRC_METERING"):
            self.assertIn(cid, ids)
        for c in checks:
            self.assertEqual(c.path, f"{c.category}/{c.id}.sql")
            self.assertTrue(c.docs, c.id)
            self.assertTrue(all(d.startswith("https://") for d in c.docs), c.id)
            self.assertTrue(c.requires, c.id)
            # changed with the storage and access checks: only cost-window queries have LOOKBACK_DAYS
            # (the one name --days rewrites). Storage and access checks use USAGE_LOOKBACK_DAYS or no window.
            if c.category in ("warehouses", "ai") or c.id == "ST_SRC_ACCOUNT_STORAGE":
                self.assertIn("LOOKBACK_DAYS", runner.params_of(c.sql), c.id)
            else:
                self.assertNotIn("LOOKBACK_DAYS", runner.params_of(c.sql), c.id)
            self.assertTrue(runner.params_of(c.sql), c.id)
            if c.kind == "check":
                self.assertTrue(c.summary, c.id)
            guard.assert_read_only(c.body)

    def test_header_parsing(self):
        c = runner.parse_check(MINI, "storage/T_DEMO.sql")
        self.assertEqual((c.id, c.category, c.unit, c.kind), ("T_DEMO", "storage", "storage_tb", "check"))
        self.assertEqual(c.requires, ["SNOWFLAKE.ACCOUNT_USAGE.TABLES"])
        self.assertEqual(c.optional, {"SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY": "Needs Enterprise Edition."})
        self.assertIsNone(c.needs_show)
        self.assertEqual(c.dedup_pools, [])

    def test_format_rules_are_enforced(self):
        bad = {
            "missing id": MINI.replace("-- @id: T_DEMO\n", ""),
            "unknown category": MINI.replace("@category: storage", "@category: misc"),
            "unknown unit": MINI.replace("@unit: storage_tb", "@unit: dollars"),
            "query text": MINI.replace("SELECT 'X' AS ENTITY", "SELECT QUERY_TEXT AS ENTITY"),
            "error message": MINI.replace("SELECT 'X' AS ENTITY", "SELECT error_message AS ENTITY"),
            "bind values": MINI.replace("SELECT 'X' AS ENTITY", "SELECT BIND_VALUES AS ENTITY"),
            "select star": MINI.replace("SELECT QUERY_ID FROM SNOWFLAKE", "SELECT * FROM SNOWFLAKE"),
            "write": MINI.replace("SELECT 'X' AS ENTITY, 1 AS EST_UNITS_MONTH FROM params", "DELETE FROM T"),
            "two statements": MINI.replace("FROM params\n;", "FROM params;\nSELECT 2;"),
            "no params": MINI.replace("WITH params AS (", "WITH p AS ("),
            "undeclared optional": MINI.replace("-- @optional: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY Needs Enterprise Edition.\n", ""),
        }
        for name, text in bad.items():
            with self.subTest(name):
                with self.assertRaises(runner.CheckFormatError):
                    runner.parse_check(text, "storage/T_DEMO.sql")

    def test_params_and_overrides(self):
        self.assertEqual(runner.params_of(MINI), {"USAGE_LOOKBACK_DAYS": "90", "MIN_GB": "1.5", "NAME_PATTERN": "'STG_%'"})
        out = runner.override_params(MINI, {"MIN_GB": 10, "NAME_PATTERN": "TMP'%", "NOT_DECLARED": 5})
        self.assertEqual(runner.params_of(out), {"USAGE_LOOKBACK_DAYS": "90", "MIN_GB": "10", "NAME_PATTERN": "'TMP''%'"})
        self.assertIn("1 AS EST_UNITS_MONTH", out)             # nothing outside the params CTE is touched
        self.assertEqual(runner.override_params(MINI, None), MINI)
        with self.assertRaises(ValueError):
            runner.override_params(MINI, {"MIN_GB": [1]})

    def test_optional_block_follows_the_probe(self):
        check = runner.parse_check(MINI, "storage/T_DEMO.sql")
        present = runner.Probe.from_rows([{"TABLE_SCHEMA": "ACCOUNT_USAGE", "TABLE_NAME": "ACCESS_HISTORY", "COLUMN_NAME": "QUERY_ID"},
                                          {"TABLE_SCHEMA": "ACCOUNT_USAGE", "TABLE_NAME": "TABLES", "COLUMN_NAME": "TABLE_ID"}])
        absent = runner.Probe.from_rows([{"TABLE_SCHEMA": "ACCOUNT_USAGE", "TABLE_NAME": "TABLES", "COLUMN_NAME": "TABLE_ID"}])
        sql, missing = runner.prepare_sql(check, present)
        self.assertIn("FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY", sql)
        self.assertNotIn("WHERE 1 = 0", sql)
        self.assertEqual(missing, [])
        sql, missing = runner.prepare_sql(check, absent)
        self.assertNotIn("ACCESS_HISTORY", runner._strip_comments(sql))
        self.assertNotIn("--<optional", sql)
        self.assertIn("    SELECT NULL::VARCHAR AS QUERY_ID FROM params WHERE 1 = 0", sql)
        self.assertEqual(missing, ["SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY"])
        guard.assert_read_only(sql)
        # unknown (the probe failed): the file is left as shipped
        sql, missing = runner.prepare_sql(check, runner.Probe(known=False))
        self.assertIn("FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY", sql)
        self.assertEqual(missing, [])
        # ...and when the shipped default is the "not there" branch, the target is reported as missing
        gateway = next(c for c in runner.load_checks() if c.id == "AI_SRC_GATEWAY")
        sql, missing = runner.prepare_sql(gateway, runner.Probe(known=False))
        self.assertNotIn("u.START_TIME", runner._strip_comments(sql))
        self.assertEqual(missing, ["SNOWFLAKE.ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY.START_TIME"])

    def test_probe_answers_views_and_columns(self):
        p = runner.Probe.from_rows([{"TABLE_SCHEMA": "account_usage", "TABLE_NAME": "users", "COLUMN_NAME": "name"}])
        self.assertTrue(p.has("SNOWFLAKE.ACCOUNT_USAGE.USERS"))
        self.assertTrue(p.has("snowflake.account_usage.users.NAME"))
        self.assertFalse(p.has("SNOWFLAKE.ACCOUNT_USAGE.USERS.EMAIL"))
        self.assertFalse(p.has("SNOWFLAKE.ACCOUNT_USAGE.ROLES"))
        self.assertIsNone(runner.Probe(known=False).has("SNOWFLAKE.ACCOUNT_USAGE.USERS"))

    def test_wh_config_values(self):
        sql = runner.wh_config_select([{"name": "A'B", "type": "STANDARD", "size": "X-Small", "min_cluster_count": 1,
                                        "max_cluster_count": "2", "auto_suspend": None, "enable_query_acceleration": True}])
        self.assertIn("'A''B'", sql)
        self.assertIn("C6::NUMBER AS AUTO_SUSPEND", sql)
        self.assertIn("C9::VARCHAR AS GENERATION", sql)         # not returned by this account -> NULL
        self.assertIn("('A''B', 'STANDARD', 'X-Small', 1, 2, NULL, NULL, NULL, NULL, 'true')", sql)
        empty = runner.wh_config_select([])
        self.assertIn("WHERE 1 = 0", empty)
        guard.assert_read_only("WITH w AS (" + sql + ") SELECT WAREHOUSE_NAME FROM w")

    def test_plain_values(self):
        from datetime import date, datetime
        from decimal import Decimal
        self.assertEqual(runner.plain(Decimal("162.00")), 162.0)
        self.assertIsInstance(runner.plain(Decimal("600")), int)
        self.assertEqual(runner.plain(datetime(2026, 11, 30, 14, 0)), "2026-11-30 14:00:00")
        self.assertEqual(runner.plain(date(2026, 11, 30)), "2026-11-30")
        self.assertEqual(runner.plain("x"), "x")


class RunBehaviour(unittest.TestCase):
    def test_clean_account_has_zero_findings(self):
        doc, run, _ = harness.cached_fixture("clean")
        self.assertEqual(doc["findings"], [])
        self.assertEqual(doc["totals"]["est_usd_month"], 0)
        self.assertTrue(all(c["status"] == "ok" for c in doc["coverage"]))
        self.assertGreater(run.statements, 25)

    def test_only_read_statements_reach_the_connection(self):
        _, run, conn = harness.cached_fixture("demo")
        self.assertEqual(conn.statements[0], guard.IDENTITY_SQL)
        for sql in conn.statements:
            guard.assert_read_only(sql)
            self.assertIn(guard.strip_comments_and_strings(sql).split()[0].upper(), ("SELECT", "WITH", "SHOW"))
        self.assertEqual(sum(1 for s in conn.statements if s.startswith("SHOW")), 1)     # SHOW WAREHOUSES once

    def test_probe_failure_still_runs_everything(self):
        doc, run, _ = harness.run_fixture("demo", fail_probe=True)
        self.assertFalse(run.probe.known)
        self.assertTrue(any("could not list the views" in n for n in doc["notes"]))
        self.assertTrue(all(c["status"] == "ok" for c in doc["coverage"]))
        self.assertAlmostEqual(finding(doc, "WH_AUTOSUSPEND", "ETL_WH")["est_units_month"], 162.0, places=2)
        # the gateway query ran as shipped (no time filter), so its credits still stay out of the monthly total
        self.assertAlmostEqual(finding(doc, "AI_ALLIN", "All AI features")["evidence"]["AI_CREDITS_A_MONTH"], 64.5, places=2)
        self.assertTrue(any("ran as shipped" in n for n in coverage(doc, "AI_SRC_GATEWAY")["notes"]))

    def test_a_failing_check_is_recorded_and_the_run_continues(self):
        # no probe, and one view missing: the check that needs it errors; nothing else is affected
        doc, run, _ = harness.run_fixture("demo", fail_probe=True, omit_views=["CORTEX_AGENT_USAGE_HISTORY"])
        c = coverage(doc, "AI_SRC_AGENTS")
        self.assertEqual(c["status"], "error")
        self.assertTrue(c["reason"])
        self.assertNotIn("\n", c["reason"])
        self.assertNotIn("WITH params", c["reason"])            # no SQL text in the recorded error
        self.assertLessEqual(len(c["reason"]), 240)
        self.assertEqual(coverage(doc, "AI_SRC_COCO")["status"], "ok")
        # agents (7.5) drop out of the total: 64.5 - 7.5 = 57
        self.assertAlmostEqual(finding(doc, "AI_ALLIN", "All AI features")["evidence"]["AI_CREDITS_A_MONTH"], 57.0, places=2)

    def test_show_warehouses_error_is_treated_as_not_visible(self):
        con = fixtures.build("demo")
        doc, run, _ = harness.run_on(con, only="warehouses", show_error="Insufficient privileges to operate on account")
        self.assertEqual(coverage(doc, "WH_AUTOSUSPEND")["status"], "skipped")
        self.assertTrue(any("SHOW WAREHOUSES failed" in n for n in doc["notes"]))
        self.assertIsNotNone(finding(doc, "WH_IDLE", "BI_WH"))

    def test_only_filters_by_category(self):
        doc, run, _ = harness.run_fixture("demo", only="ai")
        self.assertTrue(all(c["category"] == "ai" for c in doc["coverage"]))
        self.assertEqual(by_check(doc, "WH_AUTOSUSPEND"), [])

    def test_standard_edition_style_account(self):
        """No multi-cluster, no events view, no AI views that need newer features: the phase-1 checks
        still complete. (ACCESS_HISTORY and tag views arrive with the storage and access checks.)"""
        def no_multicluster(rows, show):
            for r in show:
                r["min_cluster_count"], r["max_cluster_count"] = 1, 1
        doc, _, _ = harness.run_fixture("demo", only="warehouses", omit_views=["WAREHOUSE_EVENTS_HISTORY"],
                                        mutate=no_multicluster)
        self.assertEqual(by_check(doc, "WH_MULTICLUSTER"), [])
        self.assertEqual(coverage(doc, "WH_MULTICLUSTER")["status"], "ok")
        f = finding(doc, "WH_IDLE", "API_WH")
        self.assertIsNone(f["evidence"]["RESUMES_IN_WINDOW"])
        self.assertTrue(any("WAREHOUSE_EVENTS_HISTORY is not visible" in n for n in coverage(doc, "WH_IDLE")["notes"]))

    def test_hostile_warehouse_name_survives_the_whole_path(self):
        evil = "EVIL<script>alert(1)</script>\"WH'\\x"

        def rename(rows, show):
            for r in rows["ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY"]:
                if r["WAREHOUSE_NAME"] == "ETL_WH":
                    r["WAREHOUSE_NAME"] = evil
            for r in show:
                if r["name"] == "ETL_WH":
                    r["name"] = evil
        doc, _, _ = harness.run_fixture("demo", only="warehouses", mutate=rename)
        f = finding(doc, "WH_AUTOSUSPEND", evil)
        self.assertIsNotNone(f)
        self.assertAlmostEqual(f["est_units_month"], 162.0, places=2)
        self.assertEqual(f["fix_sql"], 'ALTER WAREHOUSE "' + evil.replace('"', '""') + '" SET AUTO_SUSPEND = 60;')

    def test_session_refuses_writes_before_they_reach_the_connection(self):
        class Recorder:
            def __init__(self):
                self.calls = []

            def cursor(self):
                self.calls.append("cursor")
                raise AssertionError("must not be reached")
        rec = Recorder()
        s = runner.Session(rec)
        for sql in ("DROP TABLE T", "ALTER WAREHOUSE W SET AUTO_SUSPEND = 60", "SELECT 1; SELECT 2", "USE ROLE ACCOUNTADMIN"):
            with self.assertRaises(guard.NotReadOnlyError):
                s.query(sql)
        self.assertEqual(rec.calls, [])


if __name__ == "__main__":
    unittest.main()
