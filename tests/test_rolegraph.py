"""The role hierarchy walked in Python (rolegraph.py), the two source queries that feed it, the
statement timeout, and the per-check timing.

Why the walk is not SQL: on a real account each reference to GRANTS_TO_ROLES is compiled again, and
a recursive CTE compiles it once per branch. So the hierarchy is read once and followed here.
"""
import contextlib
import io
import unittest

import fixtures
import harness
from harness import by_check, coverage, finding
from vw_selfcheck import cli, findings, guard, report, rolegraph, runner
from vw_selfcheck.rolegraph import RoleGraph, Users, reach


def edge(child, parent, **kw):
    return {"CHILD_ROLE": child, "PARENT_ROLE": parent, "GRANTED_ON": "ROLE", "GRANTED_TO": "ROLE", **kw}


def user(name, role, typ="PERSON", default=None):
    return {"USER_NAME": name, "USER_TYPE": typ, "DEFAULT_ROLE": default, "ROLE_NAME": role}


class Graph(unittest.TestCase):
    def test_a_chain_reads_from_the_top_down(self):
        g = RoleGraph.from_rows([edge("READ", "ANALYST"), edge("ANALYST", "LEAD")])
        self.assertEqual(g.chains_up("READ"), {"READ": (0, "READ"), "ANALYST": (1, "ANALYST > READ"),
                                               "LEAD": (2, "LEAD > ANALYST > READ")})
        self.assertEqual(g.chains_up("LEAD"), {"LEAD": (0, "LEAD")})
        self.assertEqual(g.chains_up("NOT_A_ROLE"), {"NOT_A_ROLE": (0, "NOT_A_ROLE")})

    def test_a_cycle_ends(self):
        # A is granted to B, B to C, and C back to A. Snowflake refuses this, but the walk must not depend on it.
        g = RoleGraph.from_rows([edge("A", "B"), edge("B", "C"), edge("C", "A"), edge("A", "A")])
        self.assertEqual(g.chains_up("A"), {"A": (0, "A"), "B": (1, "B > A"), "C": (2, "C > B > A")})
        self.assertEqual(g.chains_up("C"), {"C": (0, "C"), "A": (1, "A > C"), "B": (2, "B > A > C")})
        self.assertEqual(g.ignored, 1)                                 # the self-grant

    def test_a_diamond_keeps_the_shortest_chain_and_breaks_ties_by_text(self):
        # TOP inherits BASE through LEFT and through RIGHT (two steps each) and also directly (one step)
        rows = [edge("BASE", "LEFT"), edge("BASE", "RIGHT"), edge("LEFT", "TOP"), edge("RIGHT", "TOP")]
        g = RoleGraph.from_rows(rows)
        self.assertEqual(g.chains_up("BASE")["TOP"], (2, "TOP > LEFT > BASE"))        # LEFT sorts before RIGHT
        g = RoleGraph.from_rows(list(reversed(rows)))
        self.assertEqual(g.chains_up("BASE")["TOP"], (2, "TOP > LEFT > BASE"))        # whatever the row order
        g = RoleGraph.from_rows(rows + [edge("BASE", "TOP")])
        self.assertEqual(g.chains_up("BASE")["TOP"], (1, "TOP > BASE"))
        self.assertEqual(g.edges, 5)
        g.add_edge("BASE", "TOP")                                                      # a duplicate grant
        self.assertEqual(g.edges, 5)

    def test_depth_cap(self):
        rows = [edge(f"R{i}", f"R{i + 1}") for i in range(30)]
        g = RoleGraph.from_rows(rows, max_depth=3)
        self.assertEqual(sorted(g.chains_up("R0")), ["R0", "R1", "R2", "R3"])
        self.assertEqual(g.chains_up("R0")["R3"], (3, "R3 > R2 > R1 > R0"))
        # the cap travels with the rows (the MAX_CHAIN_DEPTH parameter of AC_SRC_ROLE_EDGES); default 10
        self.assertEqual(max(d for d, _ in RoleGraph.from_rows(rows).chains_up("R0").values()), 10)
        capped = RoleGraph.from_rows([dict(r, MAX_CHAIN_DEPTH=2) for r in rows])
        self.assertEqual(max(d for d, _ in capped.chains_up("R0").values()), 2)
        self.assertEqual(RoleGraph.from_rows(rows, max_depth=10 ** 6).max_depth, rolegraph.MAX_DEPTH_LIMIT)
        self.assertEqual(RoleGraph.from_rows(rows, max_depth=0).chains_up("R0"), {"R0": (0, "R0")})

    def test_database_application_and_instance_role_edges_are_ignored(self):
        g = RoleGraph.from_rows([
            edge("READ", "ANALYST"),
            edge("SHOP.DB_READER", "ANALYST", GRANTED_ON="DATABASE_ROLE"),
            edge("READ", "SHOP.DB_WRITER", GRANTED_TO="DATABASE_ROLE"),
            edge("READ", "SOME_APP", GRANTED_TO="APPLICATION"),
            edge("APP.VIEWER", "ANALYST", GRANTED_ON="APPLICATION_ROLE"),
            edge("READ", "INSTANCE.R", GRANTED_TO="INSTANCE_ROLE"),
            edge("READ", "FINANCE", GRANTED_ON="ACCOUNT ROLE", GRANTED_TO="ACCOUNT ROLE"),      # the documented spelling
        ])
        self.assertEqual(sorted(g.chains_up("READ")), ["ANALYST", "FINANCE", "READ"])
        self.assertEqual(g.chains_up("SHOP.DB_READER"), {"SHOP.DB_READER": (0, "SHOP.DB_READER")})
        self.assertEqual((g.edges, g.ignored), (2, 5))

    def test_revoked_and_incomplete_edges_are_ignored(self):
        g = RoleGraph.from_rows([
            edge("READ", "ANALYST", DELETED_ON="2025-03-01 09:00:00"),          # revoked
            edge("READ", None), edge("", "ANALYST"), edge(None, None),
            edge("READ", "LEAD", DELETED_ON=None),
        ])
        self.assertEqual(g.chains_up("READ"), {"READ": (0, "READ"), "LEAD": (1, "LEAD > READ")})
        self.assertEqual(g.ignored, 4)
        self.assertEqual(RoleGraph.from_rows(None).chains_up("X"), {"X": (0, "X")})

    def test_grants_to_the_session_role_can_be_left_out(self):
        rows = [edge("READ", "AUDIT", PARENT_IS_SESSION_ROLE=1), edge("READ", "ANALYST", PARENT_IS_SESSION_ROLE=0)]
        self.assertEqual(sorted(RoleGraph.from_rows(rows).chains_up("READ")), ["ANALYST", "AUDIT", "READ"])
        self.assertEqual(sorted(RoleGraph.from_rows(rows, skip_session_parents=True).chains_up("READ")), ["ANALYST", "READ"])

    def test_public(self):
        g = RoleGraph.from_rows([edge("READ", "PUBLIC"), edge("OTHER", "MID"), edge("MID", "PUBLIC")])
        self.assertEqual(g.path_to_public(["READ"]), "PUBLIC > READ")
        self.assertEqual(g.path_to_public(["PUBLIC"]), "PUBLIC")
        self.assertEqual(g.path_to_public(["OTHER", "READ"]), "PUBLIC > MID > OTHER")      # the first as text
        self.assertIsNone(g.path_to_public(["MID2"]))
        self.assertIsNone(g.path_to_public([]))

    def test_reach_gives_each_user_the_shortest_chain(self):
        g = RoleGraph.from_rows([edge("READ", "ANALYST"), edge("ANALYST", "LEAD"), edge("OWNER", "LEAD")])
        users = Users.from_rows([user("ANNA", "LEAD"), user("ANNA", "READ"), user("BEN", "LEAD"), user("CARL", "OTHER"),
                                 user("DORA", None)])
        self.assertEqual(len(users), 4)                                 # a user with no role still counts as a user
        got = reach(g, users, ["READ", "OWNER"])
        self.assertEqual(got, {"ANNA": (0, "ANNA > READ"), "BEN": (1, "BEN > LEAD > OWNER")})
        self.assertEqual(reach(g, users, []), {})
        self.assertEqual(reach(RoleGraph(), Users(), ["READ"]), {})

    def test_users_carry_type_default_role_and_the_admin_limit(self):
        users = Users.from_rows([dict(user("SVC", "ACCOUNTADMIN", typ="service", default="LOADER"), MAX_ACCOUNTADMIN_USERS=5),
                                 user("P", "X", typ=None)])
        self.assertEqual((users.user_type["SVC"], users.default_role["SVC"], users.user_type["P"]), ("SERVICE", "LOADER", "PERSON"))
        self.assertEqual(users.max_accountadmin_users, 5)
        self.assertEqual(Users.from_rows(None).max_accountadmin_users, 3)

    def test_a_large_hierarchy_is_walked_quickly(self):
        import time
        # 20 layers of 150 roles, each granted to three roles of the next layer: 9,000 edges
        rows = [edge(f"L{layer}_{i}", f"L{layer + 1}_{(i + k) % 150}") for layer in range(20) for i in range(150) for k in range(3)]
        g = RoleGraph.from_rows(rows, max_depth=25)
        t0 = time.monotonic()
        chains = g.chains_up("L0_0")
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(chains["L1_0"], (1, "L1_0 > L0_0"))
        self.assertEqual(max(d for d, _ in chains.values()), 20)


class SourceQueries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, cls.fx_run, cls.conn = harness.cached_fixture("demo")

    def test_role_edges_source(self):
        res = self.fx_run.results["AC_SRC_ROLE_EDGES"]
        self.assertEqual((res.status, res.check.kind, res.check.max_rows), ("ok", "source", 200000))
        edges = {(r["CHILD_ROLE"], r["PARENT_ROLE"]) for r in res.rows}
        self.assertEqual(edges, {("SALES_READ", "ANALYST"), ("SALES_READ", "STORE_REPORTS"), ("PII_READ", "FINANCE_READER"),
                                 ("TRANSFORMER", "ENGINEER"), ("ENGINEER", "SYSADMIN"), ("SYSADMIN", "ACCOUNTADMIN"),
                                 ("SECURITYADMIN", "ACCOUNTADMIN"), ("USERADMIN", "SECURITYADMIN"),
                                 ("ACCOUNTADMIN", "PLATFORM_ADMIN")})
        # left out by the query itself: the revoked grant of PII_READ to ANALYST, STORE_REPORTS owning PII_READ
        # (OWNERSHIP is not membership), and the database role granted to STORE_REPORTS
        self.assertEqual({r["GRANTED_TO"] for r in res.rows}, {"ROLE", "ACCOUNT ROLE"})        # both spellings pass
        self.assertEqual({r["MAX_CHAIN_DEPTH"] for r in res.rows}, {10})
        self.assertEqual({r["PARENT_IS_SESSION_ROLE"] for r in res.rows}, {0})

    def test_user_roles_source(self):
        res = self.fx_run.results["AC_SRC_USER_ROLES"]
        self.assertEqual(res.status, "ok")
        users = Users.from_rows(res.rows)
        self.assertEqual(len(users), 25)
        self.assertEqual(users.roles["DATA_ENG_ONE"], {"ENGINEER", "PLATFORM_ADMIN"})
        self.assertEqual(users.roles["SVC_OLD_EXPORT"], set())                      # no role, still a user
        self.assertEqual(users.roles["ANALYST_ONE"], {"ANALYST", "FINANCE_READER"})     # the expired ACCOUNTADMIN grant is gone
        self.assertEqual(users.roles["ANALYST_TWO"], {"ANALYST"})                       # the revoked one too
        self.assertEqual((users.user_type["SVC_LOADER"], users.default_role["ADMIN_TWO"]), ("SERVICE", "ACCOUNTADMIN"))
        for absent in (fixtures.SESSION_USER, "DISABLED_USER", "OLD_DELETED_USER", "SPCS_JOB_USER", "WORKSHEETS_APP_USER"):
            self.assertNotIn(absent, users.roles)

    def test_sensitive_reach_query_returns_direct_holders_only(self):
        rows = self.fx_run.results["AC_SENSITIVE_REACH"].rows
        got = sorted((r["ENTITY"], r["HOLDER_ROLE"], r["SEVERITY"]) for r in rows)
        self.assertEqual(got, [
            ("SHOP.CORE.CUSTOMERS", "ENGINEER", "low"), ("SHOP.CORE.CUSTOMERS", "SALES_READ", "low"),
            ("SHOP.FINANCE.BANK_ACCOUNTS", "ENGINEER", "low"), ("SHOP.FINANCE.BANK_ACCOUNTS", "PII_READ", "low"),
            ("SHOP.FINANCE.PAYROLL", "ENGINEER", "low"), ("SHOP.FINANCE.PAYROLL", "PII_READ", "low"),
            ("SHOP.FINANCE.PAYROLL", "PUBLIC", "high")])
        # BANK_ACCOUNTS is in the rows (the worksheet view) and not in the report: only 6 users reach it.
        # The database role that holds SELECT on it, and STORE_REPORTS owning PII_READ, add nobody.
        self.assertIsNone(finding(self.doc, "AC_SENSITIVE_REACH", "SHOP.FINANCE.BANK_ACCOUNTS"))

    def test_accountadmin_is_built_from_the_sources(self):
        self.assertNotIn("AC_ACCOUNTADMIN", self.fx_run.results)                   # no statement of its own
        c = coverage(self.doc, "AC_ACCOUNTADMIN")
        self.assertEqual((c["kind"], c["status"], c["category"], c["seconds"]), ("assembled", "ok", "access", None))
        self.assertEqual(len(by_check(self.doc, "AC_ACCOUNTADMIN")), 3)
        self.assertIn("AC_ACCOUNTADMIN", findings.ASSEMBLED)
        self.assertEqual(findings.AI_ASSEMBLED, ["AI_ALLIN", "AI_DOUBLE_COUNT", "AI_DEPRECATED_VIEWS"])

    def test_accountadmin_through_the_tools_own_role_still_counts(self):
        # ACCOUNTADMIN granted to the audit role would give it to everyone who holds that role
        def grant(rows, show):
            rows["ACCOUNT_USAGE.GRANTS_TO_ROLES"].append(fixtures._role_to_role("ACCOUNTADMIN", fixtures.ACCOUNT["role"]))
            rows["ACCOUNT_USAGE.GRANTS_TO_USERS"].append(fixtures._role_to_user(fixtures.ACCOUNT["role"], "NEW_HIRE", "2026-11-10"))
        doc, _, _ = harness.run_fixture("demo", only="access", mutate=grant)
        f = finding(doc, "AC_ACCOUNTADMIN", "ACCOUNTADMIN")
        self.assertEqual(f["evidence"]["USERS_WHO_CAN_USE_ACCOUNTADMIN"], 5)
        self.assertIn("NEW_HIRE > VW_SELFCHECK_READER > ACCOUNTADMIN", f["evidence"]["ROLE_CHAINS"])
        # ...while table reach still leaves the audit role out: CUSTOMERS keeps its 22 users
        self.assertEqual(finding(doc, "AC_SENSITIVE_REACH", "SHOP.CORE.CUSTOMERS")["evidence"]["USERS_WHO_CAN_READ"], 22)

    def test_a_row_cap_is_reported_not_hidden(self):
        checks = runner.load_checks("access")
        for c in checks:
            if c.id == "AC_SRC_ROLE_EDGES":
                c.max_rows = 4
        con = fixtures.build("demo")
        conn = harness.DuckConn(con)
        identity = guard.verify_identity(conn, "DEMO1234", deny=[])
        run = runner.run_all(conn, checks=checks)
        self.assertTrue(run.results["AC_SRC_ROLE_EDGES"].truncated)
        from vw_selfcheck import pricing
        doc = findings.build_document(run, pricing.default_prices(), identity=identity)
        c = coverage(doc, "AC_SRC_ROLE_EDGES")
        self.assertEqual(c["rows"], 4)
        self.assertIn("Only the first 4 rows were kept; the result is incomplete.", c["notes"])
        fs = by_check(doc, "AC_ACCOUNTADMIN") + by_check(doc, "AC_SENSITIVE_REACH")
        self.assertTrue(fs)
        for f in fs:
            self.assertTrue(any("returned more than 4 role-to-role grants" in n and "counts may be low" in n for n in f["notes"]), f["notes"])
        self.assertTrue(any("returned more than 4" in n for n in coverage(doc, "AC_ACCOUNTADMIN")["notes"]))

    def test_without_the_hierarchy_only_direct_grants_are_counted_and_it_says_so(self):
        con = fixtures.build("demo")
        conn = TimeoutConn(con, slow=("AC_SRC_ROLE_EDGES",))
        identity = guard.verify_identity(conn, "DEMO1234", deny=[])
        run = runner.run_all(conn, only="access", session=runner.Session(conn, statement_timeout=7))
        from vw_selfcheck import pricing
        doc = findings.build_document(run, pricing.default_prices(), identity=identity)
        self.assertEqual(coverage(doc, "AC_SRC_ROLE_EDGES")["reason"], "timed out after 7 s")
        f = finding(doc, "AC_ACCOUNTADMIN", "SVC_LOADER")                       # direct holders are still found
        self.assertIsNotNone(f)
        self.assertTrue(any("role hierarchy could not be read" in n and "timed out after 7 s" in n for n in f["notes"]))
        self.assertIsNone(finding(doc, "AC_ACCOUNTADMIN", "ACCOUNTADMIN"))      # 3 direct holders: not above the limit
        self.assertIsNotNone(finding(doc, "AC_SENSITIVE_REACH", "SHOP.FINANCE.PAYROLL"))       # a direct grant to PUBLIC
        self.assertIsNone(finding(doc, "AC_SENSITIVE_REACH", "SHOP.CORE.CUSTOMERS"))           # needs inheritance
        report.render(doc)

    def test_without_the_users_accountadmin_is_skipped_with_the_reason(self):
        con = fixtures.build("demo")
        conn = TimeoutConn(con, slow=("AC_SRC_USER_ROLES",))
        identity = guard.verify_identity(conn, "DEMO1234", deny=[])
        run = runner.run_all(conn, only="access", session=runner.Session(conn, statement_timeout=7))
        from vw_selfcheck import pricing
        doc = findings.build_document(run, pricing.default_prices(), identity=identity)
        c = coverage(doc, "AC_ACCOUNTADMIN")
        self.assertEqual((c["status"], c["reason"]), ("skipped", "needs AC_SRC_USER_ROLES: timed out after 7 s"))
        self.assertEqual(by_check(doc, "AC_ACCOUNTADMIN"), [])
        f = finding(doc, "AC_SENSITIVE_REACH", "SHOP.FINANCE.PAYROLL")
        self.assertIsNone(f["evidence"]["USERS_WHO_CAN_READ"])
        self.assertIn("so every user in the account can. Chain:", f["detail"])
        self.assertTrue(any("users behind the roles could not be read" in n for n in f["notes"]))


class StatementTimeout(Exception):
    """What the Snowflake connector raises when STATEMENT_TIMEOUT_IN_SECONDS cancels a statement."""
    errno = 630
    sqlstate = "57014"

    def __str__(self):
        return "000630 (57014): Statement reached its statement or warehouse timeout of 7 second(s) and was canceled."


class TimeoutConn(harness.DuckConn):
    """The DuckDB fake, except that the named checks never finish: the server cancels them."""

    def __init__(self, con, slow=()):
        super().__init__(con)
        self.slow = tuple(slow)

    def cursor(self):
        cur = super().cursor()
        execute = cur.execute

        def guarded(sql):
            if any(f"-- @id: {cid}\n" in sql for cid in self.slow):
                self.statements.append(sql)
                raise StatementTimeout()
            return execute(sql)
        cur.execute = guarded
        return cur


class Timeouts(unittest.TestCase):
    def test_the_timeout_is_set_on_the_session_at_connect(self):
        self.assertEqual(guard.connect_options()["session_parameters"]["STATEMENT_TIMEOUT_IN_SECONDS"], 300)
        self.assertEqual(guard.connect_options(45)["session_parameters"]["STATEMENT_TIMEOUT_IN_SECONDS"], 45)
        self.assertEqual(guard.connect_options()["session_parameters"]["TIMEZONE"], "UTC")
        seen = {}

        def connect(**kw):
            seen.update(kw)
            return harness.DuckConn(fixtures.build("clean"))
        conn, _ = guard.open_connection("acme", "DEMO1234", deny=[], connect_fn=connect, configured="DEMO1234",
                                        statement_timeout=120)
        self.assertEqual(seen["session_parameters"]["STATEMENT_TIMEOUT_IN_SECONDS"], 120)
        self.assertEqual(seen["connection_name"], "acme")

    def test_cli_flag(self):
        p = cli.build_parser()
        base = ["run", "--connection", "c", "--expect-account", "DEMO1234"]
        self.assertEqual(p.parse_args(base).statement_timeout, 300)
        self.assertEqual(p.parse_args(base + ["--statement-timeout", "60"]).statement_timeout, 60)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(base + ["--statement-timeout", "0"])

    def test_what_counts_as_a_timeout(self):
        self.assertTrue(runner.is_timeout(StatementTimeout()))
        self.assertTrue(runner.is_timeout(RuntimeError("Statement reached its statement or warehouse timeout of 300 second(s) and was canceled.")))
        self.assertFalse(runner.is_timeout(RuntimeError("SQL compilation error: Object does not exist or not authorized.")))
        self.assertFalse(runner.is_timeout(RuntimeError("HTTP 504: gateway timed out")))

    def test_a_timed_out_check_is_recorded_and_the_run_continues(self):
        con = fixtures.build("demo")
        conn = TimeoutConn(con, slow=("AC_STALE_USERS", "AC_UNUSED_PRIVILEGES"))
        identity = guard.verify_identity(conn, "DEMO1234", deny=[])
        lines = []
        run = runner.run_all(conn, only="access", log=lines.append, session=runner.Session(conn, statement_timeout=7))
        for cid in ("AC_STALE_USERS", "AC_UNUSED_PRIVILEGES"):
            self.assertEqual((run.results[cid].status, run.results[cid].reason), ("error", "timed out after 7 s"))
        self.assertEqual(run.results["AC_STALE_KEYS"].status, "ok")              # the checks after it still ran
        self.assertEqual(run.results["AC_NO_MFA"].status, "ok")
        self.assertIn("  AC_STALE_USERS: error (timed out after 7 s)", "\n".join(lines))
        from vw_selfcheck import pricing
        doc = findings.build_document(run, pricing.default_prices(), identity=identity)
        c = coverage(doc, "AC_STALE_USERS")
        self.assertEqual((c["status"], c["reason"]), ("error", "timed out after 7 s"))
        html = report.render(doc)
        self.assertIn("timed out after 7 s", html)
        self.assertEqual(doc["revoke_candidates"], [])
        self.assertEqual({f["entity"] for f in by_check(doc, "AC_NO_MFA")}, {"ADMIN_TWO", "ANALYST_TWO", "ONCALL_ANALYST"})
        # without a known limit the reason is still plain
        res = runner.run_check(runner.Session(conn), run.results["AC_STALE_USERS"].check, run.probe, [])
        self.assertEqual(res.reason, "timed out")


class Progress(unittest.TestCase):
    def test_each_check_is_logged_as_it_finishes_with_its_seconds(self):
        con = fixtures.build("clean")
        conn = harness.DuckConn(con)
        guard.verify_identity(conn, "DEMO1234", deny=[])
        seen = []

        def log(line):
            seen.append((line, len(conn.statements)))
        run = runner.run_all(conn, only="access", log=log)
        check_lines = [(line, n) for line, n in seen if line.startswith("  AC_")]
        self.assertEqual(len(check_lines), len(run.results))
        counts = [n for _, n in check_lines]
        self.assertEqual(counts, sorted(set(counts)))                    # one more statement had been sent at each line
        for line, _ in check_lines:
            self.assertRegex(line, r"^  AC_\w+: \d+ rows, \d+\.\d s$")
        for res in run.results.values():
            self.assertGreaterEqual(res.seconds, 0)

    def test_cli_output_is_flushed(self):
        class Out:
            def __init__(self):
                self.text, self.flushes = "", 0

            def write(self, s):
                self.text += s

            def flush(self):
                self.flushes += 1
        out = Out()
        cli.say("  AC_NO_MFA: 3 rows, 1.2 s", file=out)
        self.assertEqual((out.text, out.flushes), ("  AC_NO_MFA: 3 rows, 1.2 s\n", 1))
        import inspect
        self.assertIs(inspect.signature(cli.cmd_run).parameters["log"].default, cli.say)

    def test_seconds_are_in_the_coverage_and_in_the_report(self):
        doc, run, _ = harness.cached_fixture("demo")
        for c in doc["coverage"]:
            if c["kind"] == "assembled":
                self.assertIsNone(c["seconds"], c["check_id"])
            else:
                self.assertEqual(c["seconds"], run.results[c["check_id"]].seconds)
                self.assertIsInstance(c["seconds"], float)
        html = report.render(doc)
        table = html.split('id="coverage"')[1]
        self.assertIn('<th class="num">Seconds</th>', table)
        skipped, _, _ = harness.run_fixture("demo", only="storage", omit_views=["ACCESS_HISTORY"])
        self.assertIsNone(coverage(skipped, "ST_UNUSED_TABLES")["seconds"])        # nothing was sent


if __name__ == "__main__":
    unittest.main()
