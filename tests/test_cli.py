"""Command line: --version, sql, demo, and run (with the connection replaced by the DuckDB fake)."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import fixtures
import harness
from vw_selfcheck import cli, guard, report, revoke, runner

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")


def run_module(*args):
    env = dict(os.environ)
    env["PYTHONPATH"] = SRC          # the package alone: no duckdb, no sqlglot, no connector needed
    return subprocess.run([sys.executable, "-m", "vw_selfcheck", *args], capture_output=True, text=True, env=env, cwd=REPO)


class Cli(unittest.TestCase):
    def test_version(self):
        p = run_module("--version")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), "0.1.0")

    def test_sql_writes_the_worksheet_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "pack")
            p = run_module("sql", "--out", out)
            self.assertEqual(p.returncode, 0, p.stderr)
            checks = runner.load_checks()
            for c in checks:
                path = os.path.join(out, "checks", c.category, c.id + ".sql")
                self.assertTrue(os.path.isfile(path), path)
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), c.sql)                 # byte for byte the shipped check
            self.assertTrue(os.path.isfile(os.path.join(out, "setup", "selfcheck_role.sql")))
            with open(os.path.join(out, "README.txt"), encoding="utf-8") as fh:
                readme = fh.read()
            self.assertIn("SHOW WAREHOUSES", readme)
            self.assertIn("estimate", readme)
            n = sum(len(files) for _, _, files in os.walk(out))
            self.assertEqual(n, len(checks) + 2)

    def test_demo_needs_nothing_but_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = run_module("demo", "--out", tmp)
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            # changed with the access checks: the demo now also writes the commented-out revoke scripts
            self.assertEqual(sorted(os.listdir(tmp)), ["findings.json", "report.html", "revoke"])
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "revoke"))), ["revoke_DRYRUN.sql", "undo_regrant.sql"])
            with open(os.path.join(tmp, "report.html"), encoding="utf-8") as fh:
                html = fh.read()
            self.assertIn("Sample report. The company, the account and every number on this page are fictional.", html)
            self.assertIn("Demo data for Acme Outfitters, account DEMO1234.", html)
            self.assertIn('<meta name="robots" content="noindex">', html)
            self.assertIn("Estimated avoidable spend: $", html)
            self.assertIn("Estimated avoidable spend: $", p.stdout)          # the CLI prints the same headline
            self.assertIn("access findings", p.stdout)
            for cat in ("storage", "access"):
                self.assertNotIn("No checks in this category", html.split(f'id="cat-{cat}"')[1].split("<h2")[0])

    def test_bundled_demo_matches_the_fixture_account(self):
        """If this fails after adding or changing a check, refresh the bundle:
        python tests/build_fixture_report.py --update-demo"""
        import build_fixture_report
        expected = json.loads(json.dumps(build_fixture_report.build("demo")))
        bundled = cli.load_demo_document()
        self.assertIsNotNone(bundled, "run: python tests/build_fixture_report.py --update-demo")
        self.assertEqual(bundled, expected, "run: python tests/build_fixture_report.py --update-demo")
        with open(os.path.join(REPO, "sample", "sample-report.html"), encoding="utf-8") as fh:
            self.assertEqual(report.render(bundled), fh.read(), "run: python tests/build_fixture_report.py --update-demo")

    def test_no_command_prints_help(self):
        p = run_module()
        self.assertEqual(p.returncode, 0)
        self.assertIn("run", p.stdout)
        self.assertIn("demo", p.stdout)

    def test_run_requires_connection_and_expect_account(self):
        p = run_module("run", "--connection", "x")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--expect-account", p.stderr)

    def test_param_parsing(self):
        self.assertEqual(cli.parse_params(["MIN_QUERIES=50", "saving_factor=0.4", "NAME=abc"], 14),
                         {"MIN_QUERIES": 50, "SAVING_FACTOR": 0.4, "NAME": "abc", "LOOKBACK_DAYS": 14})
        with self.assertRaises(SystemExit):
            cli.parse_params(["oops"], None)

    def test_run_end_to_end_against_the_fake_connection(self):
        con = fixtures.build("demo")
        conn = harness.DuckConn(con)

        def fake_open(connection_name, expect_account, **kw):
            self.assertEqual((connection_name, expect_account), ("acme", "DEMO1234"))
            return conn, guard.verify_identity(conn, expect_account, deny=[])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(guard, "open_connection", fake_open):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["run", "--connection", "acme", "--expect-account", "DEMO1234", "--out", tmp,
                                 "--usd-per-credit", "2.50", "--days", "30", "--only", "warehouses"])
            text = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertTrue(conn.closed)
            self.assertRegex(text, r"this run used your warehouse for [\d.]+ seconds")
            self.assertIn("an estimate", text)
            # the headline is printed: warehouse savings at $2.50 a credit = 3280.5 / 3 x 2.5 = $2,734
            self.assertIn("Estimated avoidable spend: $2,734 a month", text)
            self.assertIn("Access was not part of this run.", text)
            self.assertEqual(sorted(os.listdir(tmp)), ["findings.json", "report.html"])
            with open(os.path.join(tmp, "findings.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
        self.assertEqual(doc["prices"]["platform_credit"], {"usd": 2.5, "source": "flag", "note": "given on the command line"})
        # ETL_WH: 162 credits x $2.50 = $405
        self.assertAlmostEqual(harness.finding(doc, "WH_AUTOSUSPEND", "ETL_WH")["est_usd_month"], 405.0, places=2)
        self.assertEqual(doc["account"]["locator"], "DEMO1234")
        self.assertFalse(doc["demo"])

    def test_full_run_writes_the_revoke_scripts_and_prints_the_headline(self):
        conn = harness.DuckConn(fixtures.build("demo"))

        def fake_open(connection_name, expect_account, **kw):
            return conn, guard.verify_identity(conn, expect_account, deny=[])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(guard, "open_connection", fake_open):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["run", "--connection", "acme", "--expect-account", "DEMO1234", "--out", tmp])
            text = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertTrue(conn.closed)
            # nothing but the report, the findings and the two commented-out scripts is written
            self.assertEqual(sorted(os.listdir(tmp)), ["findings.json", "report.html", "revoke"])
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "revoke"))), ["revoke_DRYRUN.sql", "undo_regrant.sql"])
            for name in ("revoke_DRYRUN.sql", "undo_regrant.sql"):
                with open(os.path.join(tmp, "revoke", name), encoding="utf-8") as fh:
                    script = fh.read()
                self.assertEqual(revoke.uncommented_lines(script), [])
                self.assertIn("REVIEW BEFORE RUNNING. This tool never ran this file", script)
                self.assertEqual(script.count("\n-- REVOKE " if name.startswith("revoke") else "\n-- GRANT "), 6)
            with open(os.path.join(tmp, "findings.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
        self.assertIn("Estimated avoidable spend: $3,540 a month", text)
        self.assertIn("Plus 19 access findings (3 high, 9 medium, 7 low); they carry no dollar figure.", text)
        self.assertIn("revoke_DRYRUN.sql", text)
        self.assertEqual(doc["headline"]["title"], "Estimated avoidable spend: $3,540 a month")
        self.assertEqual(len(doc["revoke_candidates"]), 6)
        # every statement that reached the connection was a read
        for sql in conn.statements:
            guard.assert_read_only(sql)

    def test_run_stops_on_a_guard_failure_without_writing(self):
        def refuse(connection_name, expect_account, **kw):
            raise guard.AccountGuardError("connection 'acme' is configured for account OTHER999, not DEMO1234; not connecting")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(guard, "open_connection", refuse):
            out = os.path.join(tmp, "o")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["run", "--connection", "acme", "--expect-account", "DEMO1234", "--out", out])
            self.assertEqual(code, 2)
            self.assertIn("stopped:", buf.getvalue())
            self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
