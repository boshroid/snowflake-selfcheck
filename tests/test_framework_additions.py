"""Framework pieces added with the storage and access checks.

  * a check may name each SNOWFLAKE view once and may not be recursive (compile time on a real account);
  * a check may ask for more rows than the default with -- @max_rows:;
  * a @requires line may carry a reason that is shown when the view is missing;
  * --<duckdb: name> fragments are swapped through a placeholder, so the DuckDB text is never transpiled;
  * CURRENT_ROLE() and CURRENT_USER() are pinned to the fixture names in the harness and in live_parity;
  * live_parity inlines semi-structured columns with PARSE_JSON and sends the Snowflake fragment as shipped;
  * the connection file is still read on Python 3.10, where tomllib does not exist.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

import duckdb
import sqlglot

import duckdb_overrides
import fixtures
import harness
import live_parity
import schema
from vw_selfcheck import guard, runner

MINI = """-- @id: T_CHAIN
-- @title: A test check
-- @category: access
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY Needs Enterprise Edition
-- @max_rows: 7
-- @summary: Test.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage
WITH params AS (
  SELECT 3 AS MAX_DEPTH
),
g AS (
  SELECT NAME FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES
)
SELECT 'X' AS ENTITY, 'low' AS SEVERITY, COUNT(*) AS N FROM g
;
"""

RECURSIVE = MINI.replace("WITH params AS (", "WITH RECURSIVE params AS (")
TWICE = MINI.replace("SELECT 'X' AS ENTITY, 'low' AS SEVERITY, COUNT(*) AS N FROM g",
                     "SELECT 'X' AS ENTITY, 'low' AS SEVERITY, COUNT(*) AS N FROM g "
                     "JOIN SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES h ON h.NAME = g.NAME")


class CheckFormat(unittest.TestCase):
    def test_a_recursive_cte_is_rejected(self):
        # changed with the role-graph rework: phase 2 first allowed WITH RECURSIVE; a real account showed
        # that each branch of the recursion compiles the grants view again, so it is now a format error
        runner.parse_check(MINI, "access/T_CHAIN.sql")
        with self.assertRaises(runner.CheckFormatError) as cm:
            runner.parse_check(RECURSIVE, "access/T_CHAIN.sql")
        self.assertIn("WITH params AS (", str(cm.exception))
        inner = MINI.replace("g AS (", "RECURSIVE g AS (")
        with self.assertRaises(runner.CheckFormatError) as cm:
            runner.parse_check(inner, "access/T_CHAIN.sql")
        self.assertIn("no recursive CTE", str(cm.exception))
        for c in runner.load_checks():
            self.assertNotRegex(runner._strip_comments(c.sql), r"(?i)\bRECURSIVE\b", c.id)

    def test_a_view_named_twice_is_rejected(self):
        self.assertEqual(runner.view_references(MINI), {"ACCOUNT_USAGE.GRANTS_TO_ROLES": 1})
        self.assertEqual(runner.view_references(TWICE), {"ACCOUNT_USAGE.GRANTS_TO_ROLES": 2})
        with self.assertRaises(runner.CheckFormatError) as cm:
            runner.parse_check(TWICE, "access/T_CHAIN.sql")
        self.assertIn("referenced more than once", str(cm.exception))
        # a view named in a comment, or in the commented-out branch of an optional block, does not count
        commented = MINI.replace("g AS (", "g AS (  -- not SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES again")
        runner.parse_check(commented, "access/T_CHAIN.sql")

    def test_max_rows_is_a_header_tag(self):
        c = runner.parse_check(MINI, "access/T_CHAIN.sql")
        self.assertEqual(c.max_rows, 7)
        self.assertEqual(runner.parse_check(MINI.replace("-- @max_rows: 7\n", ""), "access/T_CHAIN.sql").max_rows,
                         runner.MAX_ROWS_PER_CHECK)
        with self.assertRaises(runner.CheckFormatError):
            runner.parse_check(MINI.replace("@max_rows: 7", "@max_rows: 0"), "access/T_CHAIN.sql")
        sources = {c.id: c.max_rows for c in runner.load_checks() if c.id.startswith("AC_SRC_")}
        self.assertEqual(sources, {"AC_SRC_ROLE_EDGES": 200000, "AC_SRC_USER_ROLES": 200000})

    def test_a_requires_line_can_say_why_the_view_may_be_missing(self):
        c = runner.parse_check(MINI, "access/T_CHAIN.sql")
        self.assertEqual(c.requires, ["SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES", "SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY"])
        self.assertEqual(c.requires_notes, {"SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY": "Needs Enterprise Edition"})
        probe = runner.Probe.from_rows([{"TABLE_SCHEMA": "ACCOUNT_USAGE", "TABLE_NAME": "GRANTS_TO_ROLES", "COLUMN_NAME": "NAME"}])
        res = runner.run_check(runner.Session(None), c, probe, [])
        self.assertEqual(res.status, "skipped")
        self.assertEqual(res.reason, "not visible to this role: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY (Needs Enterprise Edition)")

    def test_access_checks_accept_both_spellings_of_an_account_role(self):
        checks = {c.id: c for c in runner.load_checks()}
        for cid in ("AC_SENSITIVE_REACH", "AC_SRC_ROLE_EDGES", "AC_UNUSED_PRIVILEGES"):
            body = runner._strip_comments(checks[cid].sql)
            self.assertIn("GRANTED_TO IN ('ROLE', 'ACCOUNT ROLE')", body, cid)
            self.assertNotRegex(body, r"GRANTED_TO\s*=\s*'(ROLE|ACCOUNT ROLE)'", cid)
        edges = runner._strip_comments(checks["AC_SRC_ROLE_EDGES"].sql)
        self.assertIn("GRANTED_ON IN ('ROLE', 'ACCOUNT ROLE')", edges)
        self.assertIn("PRIVILEGE = 'USAGE'", edges)                  # OWNERSHIP on a role is its owner, not a member

    def test_disabled_is_always_compared_as_text(self):
        for c in runner.load_checks():
            body = runner._strip_comments(c.sql)
            if "DISABLED" in body.replace("SET DISABLED", ""):
                self.assertIn("COALESCE(LOWER(TO_VARCHAR(u.DISABLED)), 'false') NOT LIKE '%true%'", body, c.id)
                self.assertNotRegex(body, r"DISABLED\s*(=|IS)\s*(TRUE|FALSE)", c.id)

    def test_access_checks_leave_out_the_session_role_and_user(self):
        checks = {c.id: c for c in runner.load_checks() if c.category == "access"}
        self.assertEqual(sorted(checks), ["AC_NO_MFA", "AC_SENSITIVE_REACH", "AC_SRC_ROLE_EDGES", "AC_SRC_USER_ROLES",
                                          "AC_STALE_KEYS", "AC_STALE_USERS", "AC_UNUSED_PRIVILEGES"])
        for cid, c in checks.items():
            body = runner._strip_comments(c.sql)
            if "ACCOUNT_USAGE.USERS" not in body:               # the two queries that read no user
                self.assertIn(cid, ("AC_SENSITIVE_REACH", "AC_SRC_ROLE_EDGES"))
                continue
            self.assertIn("u.NAME <> CURRENT_USER()", body, cid)
            if cid != "AC_NO_MFA":                      # that one lists people only, so service types never qualify
                self.assertIn("COALESCE(UPPER(u.TYPE), 'PERSON') <> 'SNOWFLAKE_SERVICE'", body, cid)
        for cid in ("AC_SENSITIVE_REACH", "AC_UNUSED_PRIVILEGES"):
            self.assertIn("<> CURRENT_ROLE()", runner._strip_comments(checks[cid].sql), cid)
        # the edge source marks grants to the session role so the reach walk can leave them out
        self.assertIn("IFF(r.PARENT_ROLE = CURRENT_ROLE(), 1, 0) AS PARENT_IS_SESSION_ROLE",
                      runner._strip_comments(checks["AC_SRC_ROLE_EDGES"].sql))
        for cid in ("ST_UNUSED_TABLES", "ST_TIME_TRAVEL_FAILSAFE", "ST_TRANSIENT_CANDIDATES", "AC_UNUSED_PRIVILEGES"):
            body = runner._strip_comments({c.id: c for c in runner.load_checks()}[cid].sql)
            self.assertIn("<> 'SNOWFLAKE'", body, cid)
            self.assertIn("NOT LIKE 'USER$%'", body, cid)


class DuckDbOverrides(unittest.TestCase):
    def test_fragment_is_swapped_without_being_transpiled(self):
        sql = ("WITH params AS (SELECT 1 AS A),\nah AS (SELECT '[{\"objectId\": 7, \"objectName\": \"A.B.C\"}]' AS BASE_OBJECTS_ACCESSED,"
               " NULL AS DIRECT_OBJECTS_ACCESSED, NULL AS OBJECTS_MODIFIED),\ntouched AS (\n"
               "  --<duckdb: access_history_objects>\n  SELECT 1 AS OBJECT_ID, 'never used on DuckDB' AS OBJECT_NAME\n"
               "  FROM ah, LATERAL FLATTEN(INPUT => ah.BASE_OBJECTS_ACCESSED) f\n  --</duckdb>\n)\n"
               "SELECT OBJECT_ID, OBJECT_NAME FROM touched")
        marked = harness.mark_duckdb_overrides(sql)
        self.assertIn("SELECT 1 AS VW_DUCKDB_OVERRIDE_ACCESS_HISTORY_OBJECTS", marked)
        self.assertNotIn("FLATTEN", marked)
        duck = harness.transpile(sql)
        self.assertIn("json_each", duck)
        self.assertNotIn("VW_DUCKDB_OVERRIDE", duck)
        self.assertEqual(duckdb.connect(":memory:").execute(duck).fetchall(), [(7, "A.B.C")])

    def test_an_unknown_fragment_name_is_an_error(self):
        with self.assertRaises(KeyError):
            harness.transpile("WITH t AS (\n--<duckdb: no_such_thing>\nSELECT 1 AS A\n--</duckdb>\n) SELECT A FROM t")

    def test_every_override_is_used_and_covered_by_the_parity_statements(self):
        _, fx_run, _ = harness.cached_fixture("demo")
        data, show = fixtures.rows_for("demo"), fixtures.show_rows_for("demo")
        used = {}
        for c in runner.load_checks():
            for m in harness._DUCK_BLOCK.finditer(c.sql):
                used.setdefault(m.group(1), []).append(c.id)
        self.assertEqual(used, {"access_history_objects": ["ST_UNUSED_TABLES", "AC_UNUSED_PRIVILEGES"]})
        self.assertEqual(set(used), set(duckdb_overrides.OVERRIDES))
        for cid in used["access_history_objects"]:
            check = fx_run.results[cid].check
            sql, _ = runner.prepare_sql(check, fx_run.probe, show)
            live = live_parity.to_live_sql(sql, data)
            # the statement sent to a real account keeps the Snowflake fragment and reads fixture arrays as VARIANT
            self.assertEqual(live.count("LATERAL FLATTEN(INPUT => ah."), 3, cid)
            self.assertIn('PARSE_JSON($', live, cid)
            self.assertIn('AS "BASE_OBJECTS_ACCESSED"', live, cid)
            self.assertNotIn("json_each", live, cid)
            self.assertNotIn("VW_DUCKDB_OVERRIDE", live, cid)
            sqlglot.parse_one(live, read="snowflake")

    def test_parity_statements_pin_the_session_role_and_user(self):
        _, fx_run, _ = harness.cached_fixture("demo")
        data = fixtures.rows_for("demo")
        check = fx_run.results["AC_SENSITIVE_REACH"].check
        live = live_parity.to_live_sql(runner.prepare_sql(check, fx_run.probe, [])[0], data)
        self.assertIn("<> 'VW_SELFCHECK_READER'", live)
        self.assertNotIn("CURRENT_ROLE", runner._strip_comments(live))
        check = fx_run.results["AC_SRC_USER_ROLES"].check
        live = live_parity.to_live_sql(runner.prepare_sql(check, fx_run.probe, [])[0], data)
        self.assertIn("<> 'VW_SELFCHECK_SVC'", live)
        self.assertNotIn("CURRENT_USER", runner._strip_comments(live))
        self.assertIn('PARSE_JSON($', live)                                   # USERS.DISABLED is a VARIANT
        self.assertIn('AS "DISABLED"', live)
        self.assertTrue(schema.is_semi_structured(dict(schema.VIEWS["ACCOUNT_USAGE.USERS"])["DISABLED"]))

    def test_fixture_values_for_semi_structured_columns_are_valid_json(self):
        import json
        for kind in ("demo", "clean"):
            for view, rows in fixtures.rows_for(kind).items():
                semi = [c for c, t in schema.VIEWS[view] if schema.is_semi_structured(t)]
                for r in rows:
                    for c in semi:
                        if r.get(c) is not None:
                            self.assertIsInstance(r[c], str, f"{view}.{c}")
                            json.loads(r[c])                                 # PARSE_JSON must accept it on the real engine


class ConnectionFile(unittest.TestCase):
    TOML = '[acme]\naccount = "ACMEOUTFITTERS-ACME_PROD"\nuser = "VW_SELFCHECK_SVC"\nauthenticator = "SNOWFLAKE_JWT"\n'

    def test_configured_account_is_read_from_connections_toml(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"SNOWFLAKE_HOME": home}):
            with open(os.path.join(home, "connections.toml"), "w", encoding="utf-8") as fh:
                fh.write(self.TOML)
            self.assertEqual(guard.configured_account("acme"), "ACMEOUTFITTERS-ACME_PROD")
            self.assertIsNone(guard.configured_account("other"))
            with self.assertRaises(guard.AccountGuardError):               # stops before connecting
                guard.preflight("acme", "DEMO1234", deny=[])

    def test_python_3_10_falls_back_to_another_toml_parser(self):
        try:
            import tomlkit  # noqa: F401
        except ImportError:
            self.skipTest("tomlkit is not installed here (the Snowflake connector brings it)")
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"SNOWFLAKE_HOME": home}), \
                mock.patch.dict(sys.modules, {"tomllib": None, "tomli": None}):          # as on Python 3.10
            with open(os.path.join(home, "connections.toml"), "w", encoding="utf-8") as fh:
                fh.write(self.TOML)
            self.assertEqual(guard.configured_account("acme"), "ACMEOUTFITTERS-ACME_PROD")

    def test_an_unreadable_file_is_not_fatal(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"SNOWFLAKE_HOME": home}):
            with open(os.path.join(home, "connections.toml"), "w", encoding="utf-8") as fh:
                fh.write("this is [not toml")
            self.assertIsNone(guard.configured_account("acme"))            # the check after connecting still applies


if __name__ == "__main__":
    unittest.main()
