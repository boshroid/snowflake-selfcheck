"""live_parity.py, checked without a connection.

The statements live_parity would send to a real account (fixture rows inlined as VALUES, clock and
region frozen) are built here and verified three ways: they pass the read-only guard, they parse as
Snowflake SQL, and, transpiled to DuckDB, they return the same rows as the ordinary fixture run.
This proves the inlining and the comparison code. It does not prove Snowflake itself: that is what
running live_parity.py against an account is for.
"""
import re
import unittest

import duckdb
import sqlglot

import fixtures
import harness
import live_parity
from vw_selfcheck import guard, runner


def run_inlined_on_duckdb(live_sql: str) -> list[dict]:
    duck = harness.transpile(live_sql)            # the same --<duckdb: name> swap as the fixture run
    duck = re.sub(r"\$(\d+)", lambda m: f"col{int(m.group(1)) - 1}", duck)       # Snowflake $1 -> DuckDB col0
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    cur = con.execute(duck)
    cols = [d[0].upper() for d in cur.description]
    return [{c: runner.plain(v) for c, v in zip(cols, t)} for t in cur.fetchall()]


class LiveParityOffline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.fx_run, _ = harness.cached_fixture("demo")
        cls.data = fixtures.rows_for("demo")
        cls.show = fixtures.show_rows_for("demo")

    def test_every_live_statement_is_read_only_and_touches_no_account_view(self):
        n = 0
        for check in runner.load_checks():
            sql, _ = runner.prepare_sql(check, self.fx_run.probe, self.show)
            live = live_parity.to_live_sql(sql, self.data)
            guard.assert_read_only(live)
            code = runner._strip_comments(live)
            self.assertNotRegex(code, r"(?i)SNOWFLAKE\.(ACCOUNT_USAGE|ORGANIZATION_USAGE)\.", check.id)
            self.assertNotIn("CURRENT_TIMESTAMP", code, check.id)
            self.assertNotIn("CURRENT_REGION", code, check.id)
            self.assertNotIn("CURRENT_ROLE", code, check.id)
            self.assertNotIn("CURRENT_USER", code, check.id)
            self.assertLess(len(live), 900_000, check.id)             # stay under the statement size limit
            sqlglot.parse_one(live, read="snowflake")      # the Snowflake fragments (FLATTEN included) parse
            n += 1
        self.assertGreaterEqual(n, 40)

    def test_inlined_statements_return_the_fixture_results(self):
        for check in runner.load_checks():
            with self.subTest(check=check.id):
                expected = self.fx_run.results[check.id]
                self.assertEqual(expected.status, "ok")
                sql, _ = runner.prepare_sql(check, self.fx_run.probe, self.show)
                actual = run_inlined_on_duckdb(live_parity.to_live_sql(sql, self.data))
                ok, detail = live_parity.rows_match(expected.rows, actual)
                self.assertTrue(ok, f"{check.id}: {detail}")

    def test_gateway_variant_with_a_time_column(self):
        _, run_gw, _ = harness.run_fixture("demo", only="ai", gateway_time_column=True)
        check = run_gw.results["AI_SRC_GATEWAY"].check
        sql, missing = runner.prepare_sql(check, run_gw.probe, self.show)
        self.assertEqual(missing, [])
        actual = run_inlined_on_duckdb(live_parity.to_live_sql(sql, self.data, gateway_time_column=True))
        self.assertEqual(live_parity.rows_match(run_gw.results["AI_SRC_GATEWAY"].rows, actual), (True, ""))

    def test_comparison_catches_differences(self):
        a = [{"ENTITY": "A", "X": 1.0, "N": None}, {"ENTITY": "B", "X": 2.0, "N": "t"}]
        self.assertEqual(live_parity.rows_match(a, list(reversed(a))), (True, ""))
        self.assertTrue(live_parity.rows_match(a, [dict(a[0], X=1.004), a[1]])[0])            # rounding noise
        self.assertFalse(live_parity.rows_match(a, [dict(a[0], X=1.5), a[1]])[0])
        self.assertFalse(live_parity.rows_match(a, [dict(a[0], N="t"), a[1]])[0])
        self.assertFalse(live_parity.rows_match(a, a[:1])[0])
        self.assertFalse(live_parity.rows_match(a, [{"ENTITY": "A", "X": 1.0}, {"ENTITY": "B", "X": 2.0}])[0])
        # the approximate percentile column is allowed 5%
        self.assertTrue(live_parity.rows_match([{"P95_EXECUTION_SECONDS": 2.0}], [{"P95_EXECUTION_SECONDS": 2.08}])[0])
        self.assertFalse(live_parity.rows_match([{"P95_EXECUTION_SECONDS": 2.0}], [{"P95_EXECUTION_SECONDS": 2.5}])[0])


if __name__ == "__main__":
    unittest.main()
