"""Storage checks on the fictional account: who fires, who stays quiet, and the hand-checked numbers.

Sizes in the fixtures are in GB of 1024^3 bytes; 1 TB = 1024 GB. The list price is US$23 per TB a
month. "Used" means the table appears in ACCESS_HISTORY in the 90 days before the frozen clock
(2026-11-30 14:00 UTC), that is on or after 2026-09-01.

  ST_UNUSED_TABLES          ORDERS_2019      2048 + 0 + 512    = 2560 GB = 2.5 TB  -> $57.50
                            STG_LEGACY_LOAD  1024 + 1024 + 1024 = 3072 GB = 3 TB   -> $69.00
  ST_TIME_TRAVEL_FAILSAFE   CUSTOMER_DIM     3072 x (1 - 1/30) = 2969.6 GB = 2.9 TB -> $66.70
  ST_TRANSIENT_CANDIDATES   CLICK_ROLLUP     1792 GB = 1.75 TB -> $40.25
                            STG_ORDERS       768 GB  = 0.75 TB -> $17.25
                                                                           storage total $250.70
"""
import contextlib
import unittest

import fixtures
import harness
from harness import by_check, coverage, finding
from vw_selfcheck import report, runner

UNUSED, HISTORY, TRANSIENT = "ST_UNUSED_TABLES", "ST_TIME_TRAVEL_FAILSAFE", "ST_TRANSIENT_CANDIDATES"


class StorageChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, cls.fx_run, cls.conn = harness.cached_fixture("demo")

    def entities(self, check_id, kind=None):
        return {f["entity"] for f in by_check(self.doc, check_id) if kind is None or f["kind"] == kind}

    # ------------------------------------------------------------------ ST_UNUSED_TABLES
    def test_unused_tables_fire_with_hand_checked_estimates(self):
        # ORDERS_2019: last read 2026-07-01, before the window. 2560 GB = 2.5 TB x $23 = $57.50
        f = finding(self.doc, UNUSED, "SHOP.ARCHIVE.ORDERS_2019")
        self.assertEqual((f["kind"], f["unit"]), ("saving", "storage_tb"))
        self.assertAlmostEqual(f["est_units_month"], 2.5, places=3)
        self.assertAlmostEqual(f["est_usd_month"], 57.5, places=2)
        self.assertEqual(f["evidence"]["ACTIVE_GB"], 2048)
        self.assertEqual(f["evidence"]["FAILSAFE_GB"], 512)
        # STG_LEGACY_LOAD: never in ACCESS_HISTORY. 3072 GB = 3 TB x $23 = $69
        f = finding(self.doc, UNUSED, "SHOP.STAGING.STG_LEGACY_LOAD")
        self.assertAlmostEqual(f["est_units_month"], 3.0, places=3)
        self.assertAlmostEqual(f["est_usd_month"], 69.0, places=2)

    def test_unused_tables_wording_is_honest(self):
        f = finding(self.doc, UNUSED, "SHOP.ARCHIVE.ORDERS_2019")
        self.assertEqual(f["detail"], "No recorded read or write in the last 90 days. Created 2024-01-10.")
        self.assertIn("no recorded read or write in 90 days", f["title"].lower())
        self.assertIn("is not proof that nobody needs the table", f["summary"])
        self.assertIn("data-sharing consumer", f["summary"])
        self.assertNotRegex(f["summary"] + f["detail"], r"(?i)\bnever used\b|\bsafe to drop\b")
        # the suggestion is text, commented out, with every name part quoted
        self.assertTrue(f["fix_sql"].startswith("-- "))
        self.assertTrue(f["fix_sql"].endswith('DROP TABLE "SHOP"."ARCHIVE"."ORDERS_2019";'))
        self.assertNotIn("\n", f["fix_sql"])

    def test_unused_tables_stay_quiet(self):
        self.assertEqual(self.entities(UNUSED), {"SHOP.ARCHIVE.ORDERS_2019", "SHOP.STAGING.STG_LEGACY_LOAD"})
        quiet = {
            "SHOP.RAW.EVENTS": "read through a view on 2026-11-10 (base object only)",
            "SHOP.CORE.CLICK_ROLLUP": "written on 2026-11-12: a write is use too",
            "SHOP.RAW.NAME_MATCHED": "ACCESS_HISTORY has its name with a truncated id (-1)",
            "SHOP.RAW.NEW_LANDING": "created 2026-10-20, less than 90 days ago",
            "SHOP.RAW.TINY_LOOKUP": "0.2 GB, below MIN_GB",
            "SHOP.RAW.OLD_DROPPED": "dropped",
            "SNOWFLAKE.TELEMETRY.EVENTS": "the SNOWFLAKE database",
            "USER$ANALYST_ONE.PUBLIC.NOTEBOOK_SCRATCH": "a personal database",
            "SHOP.LAKE.ICE_EVENTS": "an Iceberg table",
        }
        for entity, why in quiet.items():
            for check_id in (UNUSED, HISTORY, TRANSIENT):
                if entity == "SHOP.CORE.CLICK_ROLLUP" and check_id != UNUSED:
                    continue
                self.assertIsNone(finding(self.doc, check_id, entity), f"{check_id} {entity}: {why}")

    def test_min_gb_is_a_parameter_and_days_does_not_move_the_90_day_window(self):
        doc, _, _ = harness.run_fixture("demo", only="storage", overrides={"MIN_GB": 3000, "LOOKBACK_DAYS": 7})
        # ORDERS_2019 (2560 GB) drops out, STG_LEGACY_LOAD (3072 GB) stays. --days rewrites LOOKBACK_DAYS
        # only: with a 7-day window EVENTS (4396 GB, last read 2026-11-10) would be listed here as well
        self.assertEqual({f["entity"] for f in by_check(doc, UNUSED)}, {"SHOP.STAGING.STG_LEGACY_LOAD"})
        self.assertEqual(runner.params_of(self.fx_run.results[UNUSED].check.sql)["USAGE_LOOKBACK_DAYS"], "90")

    def test_empty_access_history_lists_no_table_and_says_so(self):
        def empty(rows, show):
            rows["ACCOUNT_USAGE.ACCESS_HISTORY"] = []
        doc, _, _ = harness.run_fixture("demo", only="storage", mutate=empty)
        fs = by_check(doc, UNUSED)
        self.assertEqual([f["entity"] for f in fs], ["ACCESS_HISTORY"])
        self.assertEqual(fs[0]["kind"], "info")
        self.assertIn("I cannot tell which tables are unused", fs[0]["detail"])

    # ------------------------------------------------------------------ ST_TIME_TRAVEL_FAILSAFE
    def test_time_travel_fires_with_hand_checked_estimate(self):
        # CUSTOMER_DIM: retention 30 days, Time Travel 3072 GB. A 1-day retention would hold 1/30 of it:
        # 3072 x 29/30 = 2969.6 GB = 2.9 TB x $23 = $66.70. Fail-safe (700 GB) is not in the estimate.
        f = finding(self.doc, HISTORY, "SHOP.CORE.CUSTOMER_DIM")
        self.assertEqual(f["kind"], "saving")
        self.assertAlmostEqual(f["est_units_month"], 2.9, places=2)
        self.assertAlmostEqual(f["est_usd_month"], 66.7, places=2)
        self.assertEqual(f["evidence"]["TIME_TRAVEL_RETENTION_DAYS"], 30)
        self.assertEqual(f["evidence"]["HISTORY_TO_ACTIVE_RATIO"], 7.4)          # (3072 + 700) / 512
        self.assertEqual(f["detail"], "Time Travel retention is 30 days. Time Travel holds 3072 GB and Fail-safe 700 GB, "
                                      "against 512 GB of active data.")
        self.assertTrue(f["fix_sql"].startswith("-- "))
        self.assertTrue(f["fix_sql"].endswith('ALTER TABLE "SHOP"."CORE"."CUSTOMER_DIM" SET DATA_RETENTION_TIME_IN_DAYS = 1;'))

    def test_time_travel_is_informational_when_retention_is_already_one_day(self):
        # CLICK_ROLLUP: history 2048 GB against 256 GB active, but retention is 1 day: nothing a setting removes
        f = finding(self.doc, HISTORY, "SHOP.CORE.CLICK_ROLLUP")
        self.assertEqual((f["kind"], f["est_units_month"], f["est_usd_month"]), ("info", 0.0, 0.0))
        self.assertIn("already 1 day", f["detail"])
        self.assertIsNone(f["fix_sql"])

    def test_time_travel_stays_quiet(self):
        self.assertEqual(self.entities(HISTORY), {"SHOP.CORE.CUSTOMER_DIM", "SHOP.CORE.CLICK_ROLLUP", "SHOP.STAGING.STG_LEGACY_LOAD"})
        # EVENTS: 300 GB of history against 4096 active. STG_ORDERS: 868 against 1024 (ratio 0.85).
        # ORDERS_2019: 512 against 2048. STG_SMALL: 0.2 GB of history. TMP_SCRATCH: 50 against 300.
        for quiet in ("SHOP.RAW.EVENTS", "SHOP.STAGING.STG_ORDERS", "SHOP.ARCHIVE.ORDERS_2019", "SHOP.STAGING.STG_SMALL",
                      "SHOP.STAGING.TMP_SCRATCH", "SHOP.CORE.CUSTOMERS"):
            self.assertIsNone(finding(self.doc, HISTORY, quiet), quiet)

    def test_plain_loads_are_named_as_a_cause_of_history_bytes(self):
        for check_id, entity in ((HISTORY, "SHOP.CORE.CUSTOMER_DIM"), (TRANSIENT, "SHOP.CORE.CLICK_ROLLUP")):
            summary = finding(self.doc, check_id, entity)["summary"]
            self.assertIn("plain loading (INSERT, COPY, Snowpipe) also creates", summary)
            self.assertIn("not proof of updates or deletes", summary)

    # ------------------------------------------------------------------ ST_TRANSIENT_CANDIDATES
    def test_transient_candidates_fire_with_hand_checked_estimates(self):
        # CLICK_ROLLUP: Fail-safe 1792 GB is 7 times the 256 GB of active data (threshold 5): 1.75 TB = $40.25
        f = finding(self.doc, TRANSIENT, "SHOP.CORE.CLICK_ROLLUP")
        self.assertEqual(f["kind"], "saving")
        self.assertAlmostEqual(f["est_units_month"], 1.75, places=3)
        self.assertAlmostEqual(f["est_usd_month"], 40.25, places=2)
        self.assertEqual(f["evidence"]["WHY_IT_LOOKS_REBUILDABLE"], "high churn")
        self.assertEqual(f["evidence"]["FAILSAFE_TO_ACTIVE_RATIO"], 7)
        # STG_ORDERS: ratio 0.75, but the schema is STAGING and the table starts with STG: 0.75 TB = $17.25
        f = finding(self.doc, TRANSIENT, "SHOP.STAGING.STG_ORDERS")
        self.assertAlmostEqual(f["est_units_month"], 0.75, places=3)
        self.assertAlmostEqual(f["est_usd_month"], 17.25, places=2)
        self.assertEqual(f["evidence"]["WHY_IT_LOOKS_REBUILDABLE"], "staging-style name")
        self.assertIn("cannot be converted", f["summary"])
        self.assertTrue(f["fix_sql"].startswith("-- "))

    def test_transient_candidates_stay_quiet(self):
        self.assertEqual(self.entities(TRANSIENT), {"SHOP.CORE.CLICK_ROLLUP", "SHOP.STAGING.STG_ORDERS", "SHOP.STAGING.STG_LEGACY_LOAD"})
        quiet = {
            "SHOP.CORE.CUSTOMER_DIM": "Fail-safe is 1.4 times active (below 5) and the name is not staging-style",
            "SHOP.STAGING.TMP_SCRATCH": "already transient",
            "SHOP.STAGING.STG_SMALL": "0.2 GB of Fail-safe, below MIN_FAILSAFE_GB",
            "SHOP.RAW.EVENTS": "low ratio, ordinary name",
            "SHOP.ARCHIVE.ORDERS_2019": "low ratio, ordinary name",
        }
        for entity, why in quiet.items():
            self.assertIsNone(finding(self.doc, TRANSIENT, entity), f"{entity}: {why}")

    # ------------------------------------------------------------------ no double counting
    def test_an_unused_table_is_not_counted_again(self):
        # STG_LEGACY_LOAD is claimed whole by ST_UNUSED_TABLES (3 TB). On their own the other two checks
        # compute 1024 x 9/10 = 921.6 GB = 0.9 TB and 1024 GB = 1 TB; both become informational.
        for check_id, raw in ((HISTORY, 0.9), (TRANSIENT, 1.0)):
            f = finding(self.doc, check_id, "SHOP.STAGING.STG_LEGACY_LOAD")
            self.assertEqual((f["kind"], f["est_units_month"], f["est_usd_month"]), ("info", 0.0, 0.0))
            self.assertAlmostEqual(f["est_units_raw"], raw, places=2)
            self.assertTrue(any("already covered by ST_UNUSED_TABLES on the same table" in n for n in f["notes"]), f["notes"])

    def test_time_travel_and_fail_safe_bytes_are_different_bytes(self):
        # a table can be in both remaining checks: one claims Time Travel bytes only, the other Fail-safe only
        def longer_retention(rows, show):
            for r in rows["ACCOUNT_USAGE.TABLES"]:
                if r["TABLE_NAME"] == "CLICK_ROLLUP":
                    r["RETENTION_TIME"] = 4
        doc, _, _ = harness.run_fixture("demo", only="storage", mutate=longer_retention)
        tt = finding(doc, HISTORY, "SHOP.CORE.CLICK_ROLLUP")
        fs = finding(doc, TRANSIENT, "SHOP.CORE.CLICK_ROLLUP")
        self.assertAlmostEqual(tt["est_units_month"], 0.19, places=2)      # 256 x 3/4 = 192 GB = 0.1875 TB
        self.assertAlmostEqual(fs["est_units_month"], 1.75, places=2)      # untouched by the Time Travel claim
        self.assertEqual((tt["kind"], fs["kind"]), ("saving", "saving"))
        self.assertEqual(fs["notes"], [])

    def test_no_table_is_claimed_for_more_than_it_stores(self):
        stored_tb = {"SHOP.ARCHIVE.ORDERS_2019": 2.5, "SHOP.STAGING.STG_LEGACY_LOAD": 3.0, "SHOP.CORE.CUSTOMER_DIM": 4284 / 1024,
                     "SHOP.CORE.CLICK_ROLLUP": 2304 / 1024, "SHOP.STAGING.STG_ORDERS": 1892 / 1024}
        claimed = {}
        for f in self.doc["findings"]:
            if f["kind"] == "saving" and f["unit"] == "storage_tb":
                claimed[f["entity"]] = claimed.get(f["entity"], 0) + f["est_units_month"]
        self.assertEqual(set(claimed), set(stored_tb))
        for table, tb in claimed.items():
            self.assertLessEqual(tb, stored_tb[table] + 0.005, table)
        # 57.50 + 69 + 66.70 + 40.25 + 17.25
        self.assertAlmostEqual(self.doc["totals"]["by_category"]["storage"], 250.7, places=2)

    def test_dedup_order_is_declared(self):
        order = {c.id: (c.dedup_order, c.dedup_pools) for c in runner.load_checks() if c.category == "storage" and c.kind == "check"}
        self.assertEqual(order, {UNUSED: (10, ["table_time_travel", "table_failsafe"]),
                                 HISTORY: (20, ["table_time_travel"]), TRANSIENT: (30, ["table_failsafe"])})

    # ------------------------------------------------------------------ names and rendering
    def test_hostile_table_name_is_quoted_and_escaped(self):
        evil = "ORD\"ERS<script>alert(1)</script>'x"

        def rename(rows, show):
            for view, col in (("ACCOUNT_USAGE.TABLE_STORAGE_METRICS", "TABLE_NAME"), ("ACCOUNT_USAGE.TABLES", "TABLE_NAME")):
                for r in rows[view]:
                    if r[col] == "ORDERS_2019":
                        r[col] = evil
        doc, _, _ = harness.run_fixture("demo", only="storage", mutate=rename)
        f = finding(doc, UNUSED, "SHOP.ARCHIVE." + evil)
        self.assertIsNotNone(f)
        self.assertAlmostEqual(f["est_units_month"], 2.5, places=3)
        self.assertTrue(f["fix_sql"].endswith('DROP TABLE "SHOP"."ARCHIVE"."' + evil.replace('"', '""') + '";'))
        html = report.render(doc)
        self.assertNotIn("<script", html.lower())
        self.assertIn("ORD&quot;ERS&lt;script&gt;alert(1)&lt;/script&gt;&#x27;x", html)


class StandardEdition(unittest.TestCase):
    """No ACCESS_HISTORY, no tags, no CREDENTIALS view: the run completes and says what it could not do."""

    @classmethod
    def setUpClass(cls):
        con = fixtures.build("demo")
        with contextlib.ExitStack() as stack:
            for view in ("ACCESS_HISTORY", "TAG_REFERENCES", "CREDENTIALS"):
                stack.enter_context(harness.hidden_view(con, view))
            cls.doc, cls.fx_run, _ = harness.run_on(con)

    def test_the_run_completes_without_errors(self):
        statuses = {c["check_id"]: c["status"] for c in self.doc["coverage"]}
        self.assertEqual([cid for cid, st in statuses.items() if st == "error"], [])
        self.assertEqual([cid for cid, st in statuses.items() if st == "skipped"], [UNUSED])
        self.assertEqual(self.doc["headline"]["state"], "normal")
        self.assertIn("1 of the 10 cost checks could not run; see Coverage.", self.doc["headline"]["formula"])
        report.render(self.doc)

    def test_unused_tables_is_skipped_with_the_edition_reason(self):
        c = coverage(self.doc, UNUSED)
        self.assertEqual(c["status"], "skipped")
        self.assertEqual(c["reason"], "not visible to this role: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY "
                                      "(ACCESS_HISTORY needs Enterprise Edition or higher)")
        self.assertEqual(by_check(self.doc, UNUSED), [])

    def test_the_other_storage_checks_still_run(self):
        # without the unused-table claim, STG_LEGACY_LOAD keeps its own estimates: 0.9 TB and 1 TB
        self.assertAlmostEqual(finding(self.doc, HISTORY, "SHOP.STAGING.STG_LEGACY_LOAD")["est_usd_month"], 20.7, places=2)
        self.assertAlmostEqual(finding(self.doc, TRANSIENT, "SHOP.STAGING.STG_LEGACY_LOAD")["est_usd_month"], 23.0, places=2)
        # 66.70 + 20.70 + 40.25 + 23 + 17.25
        self.assertAlmostEqual(self.doc["totals"]["by_category"]["storage"], 167.9, places=2)

    def test_access_checks_degrade_and_say_so(self):
        # sensitive tables are found through masking policies only: PAYROLL (tag only) is no longer seen
        self.assertIsNotNone(finding(self.doc, "AC_SENSITIVE_REACH", "SHOP.CORE.CUSTOMERS"))
        self.assertIsNone(finding(self.doc, "AC_SENSITIVE_REACH", "SHOP.FINANCE.PAYROLL"))
        notes = " ".join(coverage(self.doc, "AC_SENSITIVE_REACH")["notes"])
        self.assertIn("TAG_REFERENCES is not visible to this role", notes)
        self.assertIn("found through masking policies only", notes)
        # table privileges need ACCESS_HISTORY: only role grants to users are reported
        entities = {f["entity"] for f in by_check(self.doc, "AC_UNUSED_PRIVILEGES")}
        self.assertEqual(entities, {"FORMER_CONTRACTOR (user)", "ANALYST_ONE (user)", "SVC_LOADER (user)"})
        notes = coverage(self.doc, "AC_UNUSED_PRIVILEGES")["notes"]
        self.assertEqual(len(notes), 1)
        self.assertIn("table privileges are not checked", notes[0])
        # no CREDENTIALS view: password age is all that is left
        self.assertEqual({f["entity"] for f in by_check(self.doc, "AC_STALE_KEYS")}, {"SVC_LEGACY_BI: password"})
        self.assertIn("key pairs and programmatic access tokens are not checked", " ".join(coverage(self.doc, "AC_STALE_KEYS")["notes"]))
        # the checks that need none of the three views are unchanged
        self.assertEqual({f["entity"] for f in by_check(self.doc, "AC_NO_MFA")}, {"ADMIN_TWO", "ANALYST_TWO", "ONCALL_ANALYST"})
        self.assertEqual({f["entity"] for f in by_check(self.doc, "AC_STALE_USERS")}, {"FORMER_CONTRACTOR", "SVC_OLD_EXPORT"})


if __name__ == "__main__":
    unittest.main()
