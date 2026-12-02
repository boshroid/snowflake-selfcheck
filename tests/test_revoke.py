"""Generated revoke and undo scripts: every statement commented out, one undo per revoke, system roles untouched."""
import os
import tempfile
import unittest

import harness  # noqa: F401
from vw_selfcheck import cli, revoke

CANDIDATES = [
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": ["SHOP", "RAW", "ORDERS"],
     "grantee_type": "ROLE", "grantee_name": "ANALYST", "reason": "no recorded access to this table in 90 days"},
    {"privilege": "usage", "object_type": "WAREHOUSE", "object_name": "BI_WH", "grantee_type": "ACCOUNT ROLE",
     "grantee_name": "old role", "grant_option": True},
    {"privilege": "CREATE TABLE", "object_type": "SCHEMA", "object_name": ["SHOP", 'we"ird'],
     "grantee_type": "DATABASE_ROLE", "grantee_name": ["SHOP", "WRITER"]},
    {"privilege": "MONITOR USAGE", "object_type": "ACCOUNT", "grantee_type": "ROLE", "grantee_name": "FINOPS"},
    {"privilege": "SELECT", "object_type": "MATERIALIZED_VIEW", "object_name": ["SHOP", "RAW", "MV"],
     "grantee_type": "USER", "grantee_name": "SOME_USER"},
    {"role": "ANALYST", "grantee_type": "USER", "grantee_name": "FORMER_STAFF", "reason": "no query under this role in 90 days"},
    {"role": "ANALYST", "grantee_type": "ROLE", "grantee_name": "REPORTING"},
    {"role": ["SHOP", "READER"], "role_type": "DATABASE_ROLE", "grantee_type": "ROLE", "grantee_name": "ANALYST"},
]
PROTECTED = [
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": ["A", "B", "C"], "grantee_type": "ROLE", "grantee_name": "PUBLIC"},
    {"privilege": "USAGE", "object_type": "WAREHOUSE", "object_name": "W", "grantee_type": "ROLE", "grantee_name": "sysadmin"},
    {"privilege": "MANAGE GRANTS", "object_type": "ACCOUNT", "grantee_type": "ROLE", "grantee_name": "SECURITYADMIN"},
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": ["A", "B", "C"], "grantee_type": "ROLE", "grantee_name": "ACCOUNTADMIN"},
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": ["A", "B", "C"], "grantee_type": "ROLE", "grantee_name": "ORGADMIN"},
    {"role": "SYSADMIN", "grantee_type": "ROLE", "grantee_name": "ACCOUNTADMIN"},      # never break the hierarchy
    {"role": "SYSADMIN", "grantee_type": "ROLE", "grantee_name": "CUSTOM_ADMIN"},
    {"role": "MY_ROLE", "grantee_type": "ROLE", "grantee_name": "SYSADMIN"},
    {"role": "PUBLIC", "grantee_type": "USER", "grantee_name": "ANYONE"},
]
MALFORMED = [
    {"privilege": "OWNERSHIP", "object_type": "TABLE", "object_name": ["A", "B", "C"], "grantee_type": "ROLE", "grantee_name": "R"},
    {"privilege": "SELECT; DROP TABLE X", "object_type": "TABLE", "object_name": "T", "grantee_type": "ROLE", "grantee_name": "R"},
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": ["A", "B\nDROP TABLE X;", "C"], "grantee_type": "ROLE", "grantee_name": "R"},
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": "T", "grantee_type": "ROLE", "grantee_name": "R\r\nGRANT ROLE ACCOUNTADMIN TO USER X;"},
    {"role": "R GRANT ROLE ACCOUNTADMIN TO USER X;", "grantee_type": "USER", "grantee_name": "U"},
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": "T", "grantee_type": "SHARE", "grantee_name": "S"},
    {"privilege": "SELECT", "object_type": "TABLE", "grantee_type": "ROLE", "grantee_name": "R"},
    {"privilege": "SELECT", "object_type": "TABLE", "object_name": "T", "grantee_type": "ROLE"},
]


class RevokeScripts(unittest.TestCase):
    def setUp(self):
        self.revoke_sql, self.undo_sql, self.skipped = revoke.build_scripts(CANDIDATES + PROTECTED + MALFORMED, "0.1.0")

    def test_no_uncommented_statement(self):
        for script in (self.revoke_sql, self.undo_sql):
            self.assertEqual(revoke.uncommented_lines(script), [])
            for line in script.splitlines():
                self.assertTrue(line == "" or line.startswith("--"), line)
            self.assertNotIn("\r", script)

    def test_header_says_review_and_never_ran(self):
        for script in (self.revoke_sql, self.undo_sql):
            head = "\n".join(script.splitlines()[:8])
            self.assertIn("REVIEW BEFORE RUNNING", head)
            self.assertIn("This tool never ran this file", head)
            self.assertIn("commented out", head)

    def test_statements(self):
        r, u = self.revoke_sql, self.undo_sql
        self.assertIn('-- REVOKE SELECT ON TABLE "SHOP"."RAW"."ORDERS" FROM ROLE "ANALYST";', r)
        self.assertIn('-- GRANT SELECT ON TABLE "SHOP"."RAW"."ORDERS" TO ROLE "ANALYST";', u)
        self.assertIn('-- REVOKE USAGE ON WAREHOUSE "BI_WH" FROM ROLE "old role";', r)
        self.assertIn('-- GRANT USAGE ON WAREHOUSE "BI_WH" TO ROLE "old role" WITH GRANT OPTION;', u)
        self.assertIn('-- REVOKE CREATE TABLE ON SCHEMA "SHOP"."we""ird" FROM DATABASE ROLE "SHOP"."WRITER";', r)
        self.assertIn('-- REVOKE MONITOR USAGE ON ACCOUNT FROM ROLE "FINOPS";', r)
        self.assertIn('-- REVOKE SELECT ON MATERIALIZED VIEW "SHOP"."RAW"."MV" FROM USER "SOME_USER";', r)
        self.assertIn('-- REVOKE ROLE "ANALYST" FROM USER "FORMER_STAFF";', r)
        self.assertIn('-- GRANT ROLE "ANALYST" TO USER "FORMER_STAFF";', u)
        self.assertIn('-- REVOKE ROLE "ANALYST" FROM ROLE "REPORTING";', r)
        self.assertIn('-- REVOKE DATABASE ROLE "SHOP"."READER" FROM ROLE "ANALYST";', r)
        self.assertIn('-- GRANT DATABASE ROLE "SHOP"."READER" TO ROLE "ANALYST";', u)
        self.assertIn("no recorded access to this table in 90 days", r)

    def test_one_undo_per_revoke(self):
        revokes = [ln for ln in self.revoke_sql.splitlines() if ln.startswith("-- REVOKE ")]
        grants = [ln for ln in self.undo_sql.splitlines() if ln.startswith("-- GRANT ")]
        self.assertEqual(len(revokes), len(CANDIDATES))
        self.assertEqual(len(grants), len(revokes))
        self.assertFalse([ln for ln in self.revoke_sql.splitlines() if ln.startswith("-- GRANT ")])
        self.assertFalse([ln for ln in self.undo_sql.splitlines() if ln.startswith("-- REVOKE ")])

    def test_system_roles_and_hierarchy_are_never_proposed(self):
        self.assertEqual(len(self.skipped), len(PROTECTED) + len(MALFORMED))
        body = "\n".join(ln for ln in self.revoke_sql.splitlines() if ln.startswith("-- REVOKE "))
        for name in ('"PUBLIC"', '"sysadmin"', '"SYSADMIN"', '"SECURITYADMIN"', '"ACCOUNTADMIN"', '"ORGADMIN"'):
            self.assertNotIn(name, body)
        self.assertTrue(all(s["skip_reason"] for s in self.skipped))

    def test_injection_attempts_are_dropped(self):
        for script in (self.revoke_sql, self.undo_sql):
            self.assertNotIn("DROP TABLE X", script)
            self.assertNotIn("ACCOUNTADMIN TO USER X", script)
            self.assertNotIn("OWNERSHIP", script)

    def test_a_system_role_is_never_revoked_from_a_user_by_script(self):
        # a break-glass admin looks unused; scripting its removal could lock the account
        for role in ("ACCOUNTADMIN", "securityadmin", "SYSADMIN", "ORGADMIN", "USERADMIN"):
            r, u, skipped = revoke.build_scripts([{"role": role, "grantee_type": "USER", "grantee_name": "BREAK_GLASS"}], "0.1.0")
            self.assertNotIn("REVOKE ROLE", r)
            self.assertNotIn("GRANT ROLE", u)
            self.assertIn("reviewed by hand", skipped[0]["skip_reason"])

    def test_duplicates_are_written_once(self):
        r, _, _ = revoke.build_scripts([CANDIDATES[0], dict(CANDIDATES[0])], "0.1.0")
        self.assertEqual(r.count("-- REVOKE SELECT"), 1)

    def test_empty_input(self):
        r, u, skipped = revoke.build_scripts([], "0.1.0")
        self.assertEqual(revoke.uncommented_lines(r) + revoke.uncommented_lines(u), [])
        self.assertIn("0 statement(s)", r)
        self.assertEqual(skipped, [])

    def test_files_are_written_only_when_there_are_candidates(self):
        doc, _, _ = harness.cached_fixture("demo")
        with tempfile.TemporaryDirectory() as tmp:
            # changed with the access checks: the demo account now has candidates of its own, so the
            # "no candidates" case is made explicit
            cli.write_outputs(dict(doc, revoke_candidates=[]), tmp)
            self.assertEqual(sorted(os.listdir(tmp)), ["findings.json", "report.html"])       # nothing else is written
        with tempfile.TemporaryDirectory() as tmp:
            paths = cli.write_outputs(dict(doc, revoke_candidates=CANDIDATES), tmp)
            self.assertEqual(sorted(os.listdir(tmp)), ["findings.json", "report.html", "revoke"])
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "revoke"))), ["revoke_DRYRUN.sql", "undo_regrant.sql"])
            for name in ("revoke_DRYRUN.sql", "undo_regrant.sql"):
                with open(paths[name], encoding="utf-8") as fh:
                    self.assertEqual(revoke.uncommented_lines(fh.read()), [])


if __name__ == "__main__":
    unittest.main()
