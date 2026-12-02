"""Repository-wide rules: banned strings, columns that must never be read, the clock convention, voice."""
import os
import re
import unittest

import harness
from vw_selfcheck import findings, guard, runner

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "build", "dist", "fixture-report", "selfcheck-out",
             "selfcheck-sql", "selfcheck-demo"}
TEXT_EXT = {".py", ".sql", ".md", ".toml", ".json", ".html", ".txt", ".cfg", ".yml", ".yaml", ""}

# Maintainer-only banned strings (names, account ids) live OUTSIDE the repo, one per line, in
# ~/.vw-selfcheck/banned_strings.txt or the file named by VW_SELFCHECK_BANNED. Lines starting "exact:" are case-sensitive. Missing file = check skipped.
def _load_banned():
    path = os.environ.get("VW_SELFCHECK_BANNED") or os.path.join(os.path.expanduser("~"), ".vw-selfcheck", "banned_strings.txt")
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    except OSError:
        return [], []
    exact = [ln[6:] for ln in lines if ln.startswith("exact:")]
    return [ln for ln in lines if not ln.startswith("exact:")], exact


BANNED_ANY_CASE, BANNED_EXACT = _load_banned()


def repo_files():
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        for name in files:
            if os.path.splitext(name)[1].lower() in TEXT_EXT:
                yield os.path.join(root, name)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def code_only(sql):
    """SQL with comments removed (string literals kept)."""
    return runner._strip_comments(sql)


def prose_files():
    """Files whose text reaches a user: check headers, the setup script, docs, CLI text, report text."""
    out = []
    for path in repo_files():
        rel = os.path.relpath(path, REPO).replace("\\", "/")
        if rel.startswith("tests/"):
            continue
        out.append(path)
    return out


class Hygiene(unittest.TestCase):
    def test_no_banned_strings_anywhere(self):
        hits = []
        n = 0
        for path in repo_files():
            n += 1
            text = read(path)
            low = text.lower()
            for s in BANNED_ANY_CASE:
                if s.lower() in low:
                    hits.append((os.path.relpath(path, REPO), s))
            for s in BANNED_EXACT:
                if re.search(rf"(?<![A-Za-z]){s}", text):
                    hits.append((os.path.relpath(path, REPO), s))
            if re.search(r"[A-Za-z0-9._%+-]+@(gmail|outlook|hotmail|yahoo|icloud|proton)\.", low):
                hits.append((os.path.relpath(path, REPO), "personal email"))
            if re.search(r"(?i)[a-z]:[\\/]+users[\\/]", text):
                hits.append((os.path.relpath(path, REPO), "home directory path"))
        self.assertGreater(n, 60)
        self.assertEqual(hits, [])
        scanned = {os.path.relpath(f, REPO).replace("\\", "/") for f in repo_files()}
        for must in ("README.md", "LICENSE", "CHANGELOG.md", "docs/CHECKS.md", "sample/sample-report.html"):
            self.assertIn(must, scanned)                     # the packaging files are scanned too

    def test_only_the_fictional_account_appears(self):
        # anything shaped like an account locator in shipped files must be the demo one
        pat = re.compile(r"\b[A-Z]{2,4}\d{4,6}\b")
        allowed = {"DEMO1234", "OTHER999", "ABC123", "XYZ789", "DEMO'1234"}
        found = set()
        for path in repo_files():
            if os.path.relpath(path, REPO).replace("\\", "/").startswith("tests/"):
                continue
            found |= set(pat.findall(read(path)))
        self.assertEqual(found - allowed, set())

    def test_no_check_reads_query_text_error_message_or_bind_values(self):
        checks = runner.load_checks()
        self.assertGreaterEqual(len(checks), 29)
        for c in checks:
            code = code_only(c.sql)
            for col in runner.FORBIDDEN_COLUMNS:
                self.assertNotRegex(code, rf"(?i)\b{col}\b", f"{c.id} reads {col}")
        # the same holds for every statement that actually reached the fixture connection
        _, _, conn = harness.cached_fixture("demo")
        for sql in conn.statements:
            for col in runner.FORBIDDEN_COLUMNS:
                self.assertNotRegex(code_only(sql), rf"(?i)\b{col}\b")
        # and for the SQL built in Python
        src = os.path.join(REPO, "src", "vw_selfcheck")
        for name in os.listdir(src):
            if name.endswith(".py"):
                text = read(os.path.join(src, name))
                for col in runner.FORBIDDEN_COLUMNS:
                    lines = [ln for ln in text.splitlines() if col in ln]
                    if name == "runner.py":
                        lines = [ln for ln in lines if "FORBIDDEN_COLUMNS" not in ln]
                    self.assertEqual(lines, [], f"{name} mentions {col}")

    def test_no_select_star_from_a_snowflake_view(self):
        for c in runner.load_checks():
            self.assertNotRegex(code_only(c.sql), r"(?i)SELECT\s+\*\s+FROM\s+SNOWFLAKE\.", c.id)
            self.assertNotRegex(code_only(c.sql), r"(?i)\bu\.\*|\bm\.\*|\bq\.\*", c.id)

    def test_one_clock_expression_only(self):
        """Every check reads the time through one expression, so the tests (and live_parity.py) can freeze it."""
        for c in runner.load_checks():
            code = code_only(c.sql)
            # changed with the role-graph rework: a query with no time in it (the role-edge source, the
            # direct holders of sensitive tables) no longer has to mention the clock. Every cost query
            # still must, and no query may use any other time function (below).
            if c.category in ("warehouses", "ai", "storage"):
                self.assertIn(harness.CLOCK_SQL, code, c.id)
            rest = code.replace(harness.CLOCK_SQL, "")
            self.assertNotRegex(rest, r"(?i)\b(CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME|SYSDATE|GETDATE|LOCALTIMESTAMP|LOCALTIME|SYSTIMESTAMP)\b", c.id)

    def test_each_snowflake_view_is_read_once_per_statement(self):
        """Compiling a statement costs seconds per reference to an ACCOUNT_USAGE view on a real account
        (GRANTS_TO_ROLES: about ten each time on my test account). So every check names each view at most
        once, in one base CTE, and nothing is recursive."""
        pat = re.compile(r"(?i)\bSNOWFLAKE\s*\.\s*(ACCOUNT_USAGE|ORGANIZATION_USAGE)\s*\.\s*(\w+)")
        checked = 0
        for c in runner.load_checks():
            counts = {}
            for m in pat.finditer(code_only(c.sql)):
                view = m.group(2).upper()
                counts[view] = counts.get(view, 0) + 1
            self.assertTrue(counts, c.id)
            self.assertEqual({v: n for v, n in counts.items() if n > 1}, {}, f"{c.id} reads a view more than once")
            self.assertNotRegex(code_only(c.sql), r"(?i)\bRECURSIVE\b", c.id)
            # both branches of an optional block obey the rule too
            for probe in (runner.Probe(), None):
                sql, _ = runner.prepare_sql(c, probe, [])
                again = {}
                for m in pat.finditer(code_only(sql)):
                    again[m.group(2).upper()] = again.get(m.group(2).upper(), 0) + 1
                self.assertEqual({v: n for v, n in again.items() if n > 1}, {}, c.id)
            # every view the statement reads is declared in its header
            declared = {v.split(".")[-1] for v in c.requires} | {t.split(".")[2] for t in c.optional}
            self.assertLessEqual(set(counts), declared, c.id)
            checked += 1
        self.assertGreaterEqual(checked, 41)
        # the same holds for the SQL built in Python
        from vw_selfcheck import pricing
        self.assertEqual(len(pat.findall(pricing.rate_sheet_sql("DEMO1234"))), 1)

    def test_grants_to_roles_is_read_by_three_statements_in_a_full_run(self):
        _, _, conn = harness.cached_fixture("demo")
        readers = [s for s in conn.statements if "SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES" in code_only(s)]
        ids = sorted(re.search(r"-- @id: (\w+)", s).group(1) for s in readers)
        self.assertEqual(ids, ["AC_SENSITIVE_REACH", "AC_SRC_ROLE_EDGES", "AC_UNUSED_PRIVILEGES"])
        for s in readers:
            self.assertEqual(code_only(s).count("SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES"), 1)

    def test_checks_contain_one_statement_and_end_with_a_semicolon(self):
        for c in runner.load_checks():
            stripped = guard.strip_comments_and_strings(c.sql).strip()
            self.assertTrue(stripped.endswith(";"), c.id)
            self.assertEqual(stripped.count(";"), 1, c.id)
            self.assertTrue(c.sql.endswith("\n"), c.id)
            self.assertNotIn("\r", c.sql, c.id)
            self.assertNotIn("\t", c.sql, c.id)

    def test_setup_script_is_reviewable_and_has_commented_teardown(self):
        text = read(os.path.join(REPO, "src", "vw_selfcheck", "sql", "setup", "selfcheck_role.sql"))
        code = code_only(text)
        for needle in ("CREATE ROLE IF NOT EXISTS VW_SELFCHECK_READER", "SNOWFLAKE.USAGE_VIEWER", "SNOWFLAKE.GOVERNANCE_VIEWER",
                       "SNOWFLAKE.SECURITY_VIEWER", "SNOWFLAKE.OBJECT_VIEWER", "GRANT MONITOR USAGE ON ACCOUNT TO ROLE VW_SELFCHECK_READER",
                       "WAREHOUSE_SIZE = XSMALL", "AUTO_SUSPEND = 60", "INITIALLY_SUSPENDED = TRUE", "TYPE = SERVICE",
                       "RSA_PUBLIC_KEY"):
            self.assertIn(needle, code)
        self.assertNotIn("PASSWORD", code.upper())
        self.assertNotIn("DROP ", code)                                   # teardown is commented out
        self.assertNotIn("ORGANIZATION_BILLING_VIEWER", code)            # optional, commented
        self.assertNotIn("IMPORTED PRIVILEGES", code)                    # optional, commented
        for needle in ("REVIEW BEFORE RUNNING", "never runs this file", "-- DROP ROLE IF EXISTS VW_SELFCHECK_READER;",
                       "-- DROP USER IF EXISTS VW_SELFCHECK_SVC;", "-- DROP WAREHOUSE IF EXISTS VW_SELFCHECK_WH;",
                       "ORGANIZATION_BILLING_VIEWER", "SHOW MANAGED ACCOUNTS", "AI_GATEWAY_USAGE_HISTORY", "CORTEX_CODE_",
                       "not visible"):
            self.assertIn(needle, text)
        # the tool can never send it: it is not a single read-only statement
        with self.assertRaises(guard.NotReadOnlyError):
            guard.assert_read_only(text)

    def test_voice_and_claims(self):
        """First person singular, no claim that Snowflake cannot do something, estimates called estimates."""
        for path in prose_files():
            rel = os.path.relpath(path, REPO)
            text = read(path)
            self.assertEqual(re.findall(r"\b(?:we|We|WE|our|Our|ours|us|Us)\b(?!-)", text), [], rel)
            self.assertNotRegex(text, r"(?i)snowflake\s+(can't|cannot|can not|is unable to|does not let you|won't let you)", rel)
            self.assertNotRegex(text, r"(?i)\bguaranteed? (saving|to save)", rel)

    def test_names_do_not_start_with_snow(self):
        pyproject = read(os.path.join(REPO, "pyproject.toml"))
        self.assertIn('name = "vw-selfcheck"', pyproject)
        self.assertIn('vw-selfcheck = "vw_selfcheck.cli:main"', pyproject)
        self.assertEqual(os.listdir(os.path.join(REPO, "src")), ["vw_selfcheck"])
        from vw_selfcheck import cli
        self.assertEqual(cli.build_parser().prog, "vw-selfcheck")
        doc, _, _ = harness.cached_fixture("demo")
        self.assertFalse(doc["tool"]["command"].lower().startswith("snow"))
        self.assertFalse(doc["tool"]["name"].lower().startswith("snow"))

    def test_checks_doc_covers_every_check(self):
        text = read(os.path.join(REPO, "docs", "CHECKS.md"))
        ids = [c.id for c in runner.load_checks() if c.kind == "check"] + list(findings.ASSEMBLED)
        for cid in ids:
            self.assertRegex(text, rf"(?m)^#+ .*\b{cid}\b", cid)
        for c in runner.load_checks():
            if c.kind == "check":
                for url in c.docs:
                    self.assertIn(url, text, f"{c.id}: {url} is not cited in docs/CHECKS.md")
        self.assertIn("estimate", text.lower())

    def test_tests_never_open_a_real_connection(self):
        tests_dir = os.path.join(REPO, "tests")
        for name in os.listdir(tests_dir):
            if not name.endswith(".py") or name == os.path.basename(__file__):
                continue
            text = read(os.path.join(tests_dir, name))
            self.assertNotRegex(text, r"connector\s*\.\s*connect\s*\(", name)
            self.assertNotRegex(text, r"(?m)^\s*(import|from)\s+snowflake\b", name)
        # the one place in the package that connects is guard.open_connection
        src = os.path.join(REPO, "src", "vw_selfcheck")
        users = [n for n in os.listdir(src) if n.endswith(".py") and "snowflake.connector" in read(os.path.join(src, n))]
        self.assertEqual(users, ["guard.py"])


if __name__ == "__main__":
    unittest.main()
