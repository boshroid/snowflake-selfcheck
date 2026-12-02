"""Guards: read-only statements, the account check, the deny list. A fake connection stands in for Snowflake."""
import os
import unittest
from unittest import mock

import fixtures
import harness  # noqa: F401  (puts src on sys.path)
from vw_selfcheck import guard, pricing, runner


class FakeConn:
    """Records every statement. Answers the identity query; anything else is a test failure."""

    def __init__(self, locator="DEMO1234", name="ACME_PROD", org="ACMEOUTFITTERS"):
        self.identity = (locator, name, org, "VW_SELFCHECK_READER", "AWS_US_WEST_2")
        self.statements = []
        self.closed = False

    def cursor(self):
        conn = self

        class Cur:
            def execute(self, sql):
                conn.statements.append(sql)
                if sql != guard.IDENTITY_SQL:
                    raise AssertionError("a statement other than the identity query was sent: " + sql[:60])

            def fetchone(self):
                return conn.identity

            def close(self):
                pass
        return Cur()

    def close(self):
        self.closed = True


def never_connect(**kwargs):
    raise AssertionError("connect must not be called")


class ReadOnlyStatements(unittest.TestCase):
    def test_allowed(self):
        for sql in ("SELECT 1", "select 1;", "WITH a AS (SELECT 1) SELECT * FROM a", "SHOW WAREHOUSES",
                    "DESCRIBE VIEW SNOWFLAKE.ACCOUNT_USAGE.USERS", "desc table t", "-- a comment\nSELECT 1",
                    "/* DROP TABLE x */ SELECT 1", "SELECT (1)"):
            guard.assert_read_only(sql)

    def test_keywords_inside_strings_comments_and_quoted_names_are_fine(self):
        guard.assert_read_only("SELECT 'ALTER WAREHOUSE \"X\" SET AUTO_SUSPEND = 60;' AS FIX_SQL")
        guard.assert_read_only("SELECT 'it''s; DROP TABLE t' AS S -- DELETE everything; really")
        guard.assert_read_only('SELECT "DELETE", "SET" FROM T /* GRANT; REVOKE */')
        guard.assert_read_only("SELECT '-- ALTER WAREHOUSE W SET X = 1;' AS FIX_SQL")
        guard.assert_read_only("SELECT DELETED_ON, ROWS_UPDATED, GRANTS_TO_ROLES, OFFSET_X, EXECUTION_TIME FROM T")

    def test_rejected(self):
        bad = [
            "", "   ", "-- only a comment",
            "INSERT INTO T VALUES (1)", "UPDATE T SET A = 1", "DELETE FROM T", "MERGE INTO T USING S ON 1=1",
            "CREATE TABLE T (A INT)", "ALTER WAREHOUSE W SET AUTO_SUSPEND = 60", "DROP TABLE T",
            "GRANT ROLE R TO USER U", "REVOKE ROLE R FROM USER U", "CALL P()", "EXECUTE IMMEDIATE 'SELECT 1'",
            "COPY INTO T FROM @S", "PUT file://x @S", "USE ROLE ACCOUNTADMIN", "SET X = 1",
            "ALTER SESSION SET TIMEZONE = 'UTC'", "TRUNCATE TABLE T", "EXPLAIN SELECT 1",
            "SELECT 1; DROP TABLE T", "SELECT 1; SELECT 2",
            "WITH A AS (SELECT 1) DELETE FROM T", "SELECT 1 FROM T WHERE X IN (SELECT 1) ; UPDATE T SET A = 1",
            "SELECT * FROM T; -- trailing\nGRANT ROLE R TO USER U",
            "SHOW WAREHOUSES; ALTER WAREHOUSE W SUSPEND",
        ]
        for sql in bad:
            with self.subTest(sql=sql):
                with self.assertRaises(guard.NotReadOnlyError):
                    guard.assert_read_only(sql)

    def test_everything_the_tool_can_send_is_read_only(self):
        guard.assert_read_only(guard.IDENTITY_SQL)
        guard.assert_read_only(runner.PROBE_SQL)
        guard.assert_read_only(runner.SHOW_WAREHOUSES_SQL)
        guard.assert_read_only(pricing.rate_sheet_sql("DEMO'1234"))
        show = fixtures.show_rows_for("demo")
        for check in runner.load_checks():
            sql, _ = runner.prepare_sql(check, None, show, {"LOOKBACK_DAYS": 7})
            guard.assert_read_only(sql)


class AccountGuard(unittest.TestCase):
    def test_account_matching(self):
        m = guard.account_matches
        self.assertTrue(m("DEMO1234", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))
        self.assertTrue(m("demo1234", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))
        self.assertTrue(m("ACME_PROD", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))
        self.assertTrue(m("acmeoutfitters-acme-prod", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))
        self.assertFalse(m("OTHER999", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))
        self.assertFalse(m("", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))
        self.assertFalse(m("DEMO", "DEMO1234", "ACME_PROD", "ACMEOUTFITTERS"))

    def test_wrong_configured_account_stops_before_connecting(self):
        with self.assertRaises(guard.AccountGuardError) as cm:
            guard.open_connection("prod", "DEMO1234", deny=[], connect_fn=never_connect, configured="OTHER999")
        self.assertIn("not connecting", str(cm.exception))

    def test_expect_account_is_required(self):
        with self.assertRaises(guard.AccountGuardError):
            guard.open_connection("prod", "", deny=[], connect_fn=never_connect, configured="DEMO1234")

    def test_deny_list_stops_before_connecting(self):
        for deny, configured, name in ((["DEMO1234"], "DEMO1234", "prod"), (["BLOCKED"], "ORG-BLOCKED_ACCT", "x"),
                                       (["PRODCONN"], "DEMO1234", "prodconn")):
            with self.subTest(deny=deny):
                with self.assertRaises(guard.AccountGuardError) as cm:
                    guard.open_connection(name, "DEMO1234", deny=deny, connect_fn=never_connect, configured=configured)
                self.assertIn("denied", str(cm.exception))

    def test_wrong_connected_account_stops_before_any_read(self):
        conn = FakeConn(locator="OTHER999", name="SOMEONE_ELSE", org="OTHERORG")
        with self.assertRaises(guard.AccountGuardError) as cm:
            guard.open_connection("prod", "DEMO1234", deny=[], connect_fn=lambda **kw: conn, configured=None)
        self.assertIn("stopping without reading", str(cm.exception))
        self.assertEqual(conn.statements, [guard.IDENTITY_SQL])        # nothing but the identity query was sent
        self.assertTrue(conn.closed)

    def test_denied_connected_account_stops_before_any_read(self):
        conn = FakeConn(locator="DEMO1234", name="ACME_PROD", org="ACMEOUTFITTERS")
        with self.assertRaises(guard.AccountGuardError):
            # the configured account is unknown, so the pre-connection check cannot catch it
            guard.open_connection("some_connection", "ACME_PROD", deny=["DEMO1234"], connect_fn=lambda **kw: conn,
                                  configured=None)
        self.assertEqual(conn.statements, [guard.IDENTITY_SQL])
        self.assertTrue(conn.closed)

    def test_right_account_passes_and_gets_the_connect_options(self):
        conn = FakeConn()
        seen = {}

        def connect(**kw):
            seen.update(kw)
            return conn
        got, identity = guard.open_connection("prod", "DEMO1234", deny=[], connect_fn=connect, configured="DEMO1234")
        self.assertIs(got, conn)
        self.assertEqual(identity["locator"], "DEMO1234")
        self.assertEqual(identity["role"], "VW_SELFCHECK_READER")
        self.assertFalse(conn.closed)
        self.assertEqual(seen["connection_name"], "prod")
        # changed with the statement timeout: the session now also carries STATEMENT_TIMEOUT_IN_SECONDS
        self.assertEqual(seen["session_parameters"], {"QUERY_TAG": "vw-selfcheck (read-only)", "TIMEZONE": "UTC",
                                                      "STATEMENT_TIMEOUT_IN_SECONDS": 300})
        self.assertIs(seen["client_session_keep_alive"], False)

    def test_deny_list_sources(self):
        with mock.patch.dict(os.environ, {guard.DENY_ENV: "abc123, XYZ789;org-acct"}), \
                mock.patch.object(guard, "DENY_FILE", os.path.join(os.path.dirname(__file__), "no_such_file.txt")):
            self.assertEqual(guard.load_deny_list(), ["ABC123", "XYZ789", "ORG-ACCT"])
        self.assertEqual(guard.denied("myorg-abc123", ["ABC123"]), "ABC123")
        self.assertIsNone(guard.denied("DEMO1234", ["ABC123"]))
        self.assertIsNone(guard.denied(None, ["ABC123"]))

    def test_fixture_runs_never_touch_the_connector(self):
        # the harness connection is a DuckDB fake; the real connector module is not even imported by a run
        import sys
        harness.cached_fixture("demo")
        self.assertFalse(any(m == "snowflake.connector" for m in sys.modules))


if __name__ == "__main__":
    unittest.main()
