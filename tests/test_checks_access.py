"""Access checks on the fictional account: who fires, who stays quiet and why, and the revoke scripts.

The frozen clock is 2026-11-30 14:00 UTC, so "90 days" starts on 2026-09-01. The session runs as
user VW_SELFCHECK_SVC with role VW_SELFCHECK_READER; both are left out of every finding. Who holds
what is in the fixtures.py docstring.

Hand counts used below:
  active users                          25   (13 named people and services + 12 store managers; the tool's own
                                              user, the disabled user, the deleted user, the container-service
                                              user and WORKSHEETS_APP_USER are not counted)
  can use ACCOUNTADMIN                   4   ADMIN_ONE, ADMIN_TWO, SVC_LOADER (direct), DATA_ENG_ONE (PLATFORM_ADMIN)
  can read SHOP.CORE.CUSTOMERS          22   6 through ANALYST + 12 through STORE_REPORTS (both inherit SALES_READ)
                                              + DATA_ENG_ONE (ENGINEER owns it) + 3 through ACCOUNTADMIN > SYSADMIN
  can read SHOP.FINANCE.BANK_ACCOUNTS    6   2 through FINANCE_READER > PII_READ + the same 4 through ENGINEER
"""
import os
import tempfile
import unittest

import fixtures
import harness
from harness import by_check, coverage, finding
from vw_selfcheck import cli, report, revoke

REACH, UNUSED, ADMIN, MFA, STALE, KEYS = ("AC_SENSITIVE_REACH", "AC_UNUSED_PRIVILEGES", "AC_ACCOUNTADMIN", "AC_NO_MFA",
                                          "AC_STALE_USERS", "AC_STALE_KEYS")
OWN_USER, OWN_ROLE = fixtures.SESSION_USER, fixtures.ACCOUNT["role"]


def entities(doc, check_id):
    return {f["entity"] for f in by_check(doc, check_id)}


class AccessChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, cls.fx_run, cls.conn = harness.cached_fixture("demo")

    def test_access_findings_have_a_severity_and_no_dollars(self):
        access = [f for f in self.doc["findings"] if f["category"] == "access"]
        self.assertEqual(len(access), 19)
        for f in access:
            self.assertEqual((f["kind"], f["unit"]), ("access", "none"))
            self.assertIn(f["severity"], ("high", "medium", "low"))
            self.assertIsNone(f["est_usd_month"])
            self.assertEqual(f["est_units_month"], 0)
        self.assertEqual(self.doc["totals"]["by_category"]["access"], 0)
        self.assertEqual({c: coverage(self.doc, c)["status"] for c in (REACH, UNUSED, ADMIN, MFA, STALE, KEYS)},
                         {c: "ok" for c in (REACH, UNUSED, ADMIN, MFA, STALE, KEYS)})

    # ------------------------------------------------------------------ AC_SENSITIVE_REACH
    def test_public_reach_is_high(self):
        # PAYROLL: the SALARY column is tagged, and SELECT is granted to PUBLIC, which everybody holds
        f = finding(self.doc, REACH, "SHOP.FINANCE.PAYROLL")
        self.assertEqual(f["severity"], "high")
        ev = f["evidence"]
        self.assertEqual(ev["PUBLIC_CAN_READ"], "yes")
        self.assertEqual(ev["USERS_WHO_CAN_READ"], 25)
        self.assertEqual(ev["SENSITIVE_BECAUSE"], "tag PRIVACY_CATEGORY on SALARY")
        self.assertEqual(ev["ROLES_HOLDING_SELECT_OR_OWNERSHIP"], "ENGINEER, PII_READ, PUBLIC")
        self.assertIn("Chain: every user > PUBLIC.", f["detail"])

    def test_wide_reach_is_medium_and_shows_the_role_chains(self):
        f = finding(self.doc, REACH, "SHOP.CORE.CUSTOMERS")
        self.assertEqual(f["severity"], "medium")
        ev = f["evidence"]
        self.assertEqual(ev["USERS_WHO_CAN_READ"], 22)
        self.assertEqual(ev["PUBLIC_CAN_READ"], "no")
        self.assertEqual(ev["SENSITIVE_COLUMNS"], 2)
        self.assertEqual(ev["SENSITIVE_BECAUSE"], "masking policy EMAIL_MASK on EMAIL; tag PII on PHONE; tag SEMANTIC_CATEGORY on EMAIL")
        self.assertEqual(ev["ROLES_HOLDING_SELECT_OR_OWNERSHIP"], "ENGINEER, SALES_READ")
        chains = ev["ROLE_CHAINS_SHORTEST_PER_USER"].split("; ")
        self.assertEqual(len(chains), 12)                                   # MAX_CHAINS_SHOWN; the count above is complete
        self.assertIn("ANALYST_ONE > ANALYST > SALES_READ", chains)                       # GRANTED_TO = 'ROLE'
        self.assertIn("STORE_MGR_01 > STORE_REPORTS > SALES_READ", chains)                # GRANTED_TO = 'ACCOUNT ROLE'
        self.assertIn("DATA_ENG_ONE > ENGINEER", chains)                                  # the shortest of its chains
        self.assertIn("ADMIN_ONE > ACCOUNTADMIN > SYSADMIN > ENGINEER", chains)
        text = ev["ROLE_CHAINS_SHORTEST_PER_USER"]
        for absent in ("DISABLED_USER", OWN_USER, OWN_ROLE, "OLD_DELETED_USER"):
            self.assertNotIn(absent, text)

    def test_sensitive_reach_stays_quiet(self):
        self.assertEqual(entities(self.doc, REACH), {"SHOP.FINANCE.PAYROLL", "SHOP.CORE.CUSTOMERS"})
        # BANK_ACCOUNTS: masked, but only 6 users reach it, and its grant to PUBLIC was revoked (DELETED_ON)
        self.assertIsNone(finding(self.doc, REACH, "SHOP.FINANCE.BANK_ACCOUNTS"))
        # EVENTS: PUBLIC can read it, but it only has a table-level tag, a tag on a dropped column and a
        # row access policy: no column is marked
        self.assertIsNone(finding(self.doc, REACH, "SHOP.RAW.EVENTS"))
        self.assertIn("database and schema", finding(self.doc, REACH, "SHOP.CORE.CUSTOMERS")["summary"])

    def test_threshold_is_a_parameter_and_the_tools_own_role_is_left_out(self):
        def grant_to_own_role(rows, show):
            rows["ACCOUNT_USAGE.GRANTS_TO_ROLES"].append(
                fixtures._table_grant("SELECT", "SHOP", "FINANCE", "BANK_ACCOUNTS", OWN_ROLE))
        doc, _, _ = harness.run_fixture("demo", only="access", mutate=grant_to_own_role,
                                        overrides={"WIDE_REACH_USERS": 5, "PASSWORD_MAX_AGE_DAYS": 100})
        f = finding(doc, REACH, "SHOP.FINANCE.BANK_ACCOUNTS")
        self.assertEqual(f["severity"], "medium")
        self.assertEqual(f["evidence"]["USERS_WHO_CAN_READ"], 6)
        self.assertEqual(f["evidence"]["ROLES_HOLDING_SELECT_OR_OWNERSHIP"], "ENGINEER, PII_READ")
        self.assertEqual(f["evidence"]["SENSITIVE_BECAUSE"], "masking policy ACCOUNT_MASK on IBAN")
        chains = f["evidence"]["ROLE_CHAINS_SHORTEST_PER_USER"].split("; ")
        self.assertEqual(sorted(chains), sorted([
            "ADMIN_ONE > ACCOUNTADMIN > SYSADMIN > ENGINEER", "ADMIN_TWO > ACCOUNTADMIN > SYSADMIN > ENGINEER",
            "SVC_LOADER > ACCOUNTADMIN > SYSADMIN > ENGINEER", "DATA_ENG_ONE > ENGINEER",
            "ANALYST_ONE > FINANCE_READER > PII_READ", "FORMER_CONTRACTOR > FINANCE_READER > PII_READ"]))
        # the same run with PASSWORD_MAX_AGE_DAYS = 100: every enabled user whose password is older than 2026-08-22
        passwords = {e for e in entities(doc, KEYS) if e.endswith(": password")}
        self.assertEqual(passwords, {u + ": password" for u in (
            "ANALYST_ONE", "ANALYST_TWO", "DATA_ENG_ONE", "ADMIN_ONE", "ADMIN_TWO", "FORMER_CONTRACTOR",
            "SVC_LEGACY_BI", "ONCALL_ANALYST")})

    # ------------------------------------------------------------------ AC_ACCOUNTADMIN
    def test_accountadmin_count_follows_inherited_chains(self):
        f = finding(self.doc, ADMIN, "ACCOUNTADMIN")
        self.assertEqual(f["severity"], "medium")
        self.assertEqual(f["evidence"]["USERS_WHO_CAN_USE_ACCOUNTADMIN"], 4)
        self.assertEqual(f["detail"], "4 users can use ACCOUNTADMIN, more than the 3 set in MAX_ACCOUNTADMIN_USERS.")
        self.assertEqual(f["evidence"]["ROLE_CHAINS"], "ADMIN_ONE > ACCOUNTADMIN; ADMIN_TWO > ACCOUNTADMIN; "
                                                       "DATA_ENG_ONE > PLATFORM_ADMIN > ACCOUNTADMIN; SVC_LOADER > ACCOUNTADMIN")

    def test_accountadmin_default_role_and_service_user(self):
        f = finding(self.doc, ADMIN, "SVC_LOADER")
        self.assertEqual(f["severity"], "high")
        self.assertIn("A service user (SERVICE) can use ACCOUNTADMIN (direct)", f["detail"])
        f = finding(self.doc, ADMIN, "ADMIN_TWO")
        self.assertEqual(f["severity"], "medium")
        self.assertIn("default role", f["detail"])

    def test_accountadmin_stays_quiet(self):
        self.assertEqual(entities(self.doc, ADMIN), {"ACCOUNTADMIN", "SVC_LOADER", "ADMIN_TWO"})
        chains = finding(self.doc, ADMIN, "ACCOUNTADMIN")["evidence"]["ROLE_CHAINS"]
        # ADMIN_ONE: a person, default role SYSADMIN (counted, no finding of its own). ANALYST_TWO: the grant
        # was revoked. ANALYST_ONE: a temporary grant that expired in January. OLD_DELETED_USER: deleted.
        for quiet in ("ANALYST_TWO", "ANALYST_ONE", "OLD_DELETED_USER", OWN_USER):
            self.assertNotIn(quiet, chains)
        self.assertIsNone(finding(self.doc, ADMIN, "ADMIN_ONE"))
        self.assertIsNone(finding(self.doc, ADMIN, "DATA_ENG_ONE"))

    def test_a_single_accountadmin_is_reported(self):
        def only_one(rows, show):
            rows["ACCOUNT_USAGE.GRANTS_TO_USERS"] = [r for r in rows["ACCOUNT_USAGE.GRANTS_TO_USERS"]
                                                     if r["ROLE"] != "ACCOUNTADMIN" or r["GRANTEE_NAME"] == "ADMIN_ONE"]
            rows["ACCOUNT_USAGE.GRANTS_TO_ROLES"] = [r for r in rows["ACCOUNT_USAGE.GRANTS_TO_ROLES"]
                                                     if not (r["NAME"] == "ACCOUNTADMIN" and r["GRANTEE_NAME"] == "PLATFORM_ADMIN")]
            for r in rows["ACCOUNT_USAGE.USERS"]:
                if r["NAME"] in ("ANALYST_TWO", "ADMIN_TWO"):
                    r["DISABLED"] = '"true"' if r["NAME"] == "ANALYST_TWO" else "TRUE"      # a VARIANT string; text
                if r["NAME"] == "ONCALL_ANALYST":
                    r["DISABLED"] = None
        doc, _, _ = harness.run_fixture("demo", only="access", mutate=only_one,
                                        overrides={"INCLUDE_LEGACY_SERVICE_USERS": 1})
        self.assertEqual(entities(doc, ADMIN), {"ACCOUNTADMIN"})
        f = finding(doc, ADMIN, "ACCOUNTADMIN")
        self.assertTrue(f["detail"].startswith("Only 1 user can use ACCOUNTADMIN."))
        self.assertEqual(f["evidence"]["ROLE_CHAINS"], "ADMIN_ONE > ACCOUNTADMIN")
        # the same run: DISABLED arrives as text or as a quoted VARIANT string and both mean disabled;
        # NULL means enabled; and LEGACY_SERVICE users are listed once the parameter asks for them
        self.assertEqual(entities(doc, MFA), {"ONCALL_ANALYST", "SVC_LEGACY_BI"})

    # ------------------------------------------------------------------ AC_NO_MFA
    def test_no_mfa_fires(self):
        f = finding(self.doc, MFA, "ADMIN_TWO")
        self.assertEqual(f["severity"], "high")
        self.assertEqual(f["detail"], "Has a password and no MFA method enrolled. Holds ACCOUNTADMIN directly.")
        f = finding(self.doc, MFA, "ANALYST_TWO")
        self.assertEqual(f["severity"], "medium")
        self.assertEqual(f["evidence"]["ADMIN_ROLE_HELD_DIRECTLY"], "none")
        f = finding(self.doc, MFA, "ONCALL_ANALYST")
        self.assertEqual(f["detail"], "MFA is enrolled but bypassed until 2026-12-05.")

    def test_no_mfa_stays_quiet(self):
        self.assertEqual(entities(self.doc, MFA), {"ADMIN_TWO", "ANALYST_TWO", "ONCALL_ANALYST"})
        quiet = {"ANALYST_ONE": "has MFA", "SSO_ONLY_USER": "no password", "SVC_LEGACY_BI": "LEGACY_SERVICE, not a person",
                 "SVC_LOADER": "a service user: HAS_PASSWORD is NULL", "DISABLED_USER": "disabled",
                 "OLD_DELETED_USER": "deleted", "WORKSHEETS_APP_USER": "internal"}
        for user, why in quiet.items():
            self.assertIsNone(finding(self.doc, MFA, user), f"{user}: {why}")
        self.assertIn("Trust Center Security Essentials", finding(self.doc, MFA, "ADMIN_TWO")["overlaps"][0])

    # ------------------------------------------------------------------ AC_STALE_USERS
    def test_stale_users_fire(self):
        f = finding(self.doc, STALE, "FORMER_CONTRACTOR")
        self.assertEqual(f["severity"], "medium")                          # still has a password
        self.assertEqual(f["detail"], "Last successful login 2026-05-02, 212 days ago.")
        self.assertEqual(f["fix_sql"], '-- If the account is no longer needed: ALTER USER "FORMER_CONTRACTOR" SET DISABLED = TRUE;')
        f = finding(self.doc, STALE, "SVC_OLD_EXPORT")
        self.assertEqual(f["severity"], "medium")                          # still has a key pair
        self.assertIn("No successful login on record", f["detail"])

    def test_stale_users_stay_quiet(self):
        self.assertEqual(entities(self.doc, STALE), {"FORMER_CONTRACTOR", "SVC_OLD_EXPORT"})
        quiet = {"NEW_HIRE": "never logged in, but created 20 days ago", "DISABLED_USER": "already disabled",
                 "SPCS_JOB_USER": "TYPE SNOWFLAKE_SERVICE, managed by Snowflake", "WORKSHEETS_APP_USER": "internal",
                 OWN_USER: "the tool's own user (last login 2026-06-02)", "ANALYST_ONE": "logged in two days ago",
                 "OLD_DELETED_USER": "deleted"}
        for user, why in quiet.items():
            self.assertIsNone(finding(self.doc, STALE, user), f"{user}: {why}")

    # ------------------------------------------------------------------ AC_STALE_KEYS
    def test_stale_keys_fire(self):
        f = finding(self.doc, KEYS, "SVC_DBT: key pair DBT_KEY_OLD")
        self.assertEqual((f["severity"], f["detail"]), ("medium", "Active, last used 2026-03-10, 265 days ago."))
        f = finding(self.doc, KEYS, "DATA_ENG_ONE: access token CI_TOKEN")
        self.assertEqual((f["severity"], f["detail"]), ("low", "Expired on 2026-10-01 and still present."))
        f = finding(self.doc, KEYS, "SVC_LEGACY_BI: password")
        self.assertEqual(f["severity"], "low")
        self.assertIn("Password last set 2024-02-01, 1033 days ago.", f["detail"])
        self.assertIn("your own policy", f["detail"])
        self.assertIn("gives no rotation interval", f["summary"])

    def test_stale_keys_stay_quiet(self):
        self.assertEqual(entities(self.doc, KEYS), {"SVC_DBT: key pair DBT_KEY_OLD", "DATA_ENG_ONE: access token CI_TOKEN",
                                                   "SVC_LEGACY_BI: password"})
        text = " ".join(entities(self.doc, KEYS))
        # LOADER_KEY_2024 and DBT_KEY_2026: used yesterday. NOTEBOOK_TOKEN: unused but created 29 days ago.
        # PHONE_APP: an MFA method, not a key. OLD_LAPTOP_KEY: its user is disabled. SELFCHECK_KEY: the tool's own.
        for quiet in ("LOADER_KEY_2024", "DBT_KEY_2026", "NOTEBOOK_TOKEN", "PHONE_APP", "OLD_LAPTOP_KEY", "SELFCHECK_KEY",
                      "DISABLED_USER", "ANALYST_ONE"):
            self.assertNotIn(quiet, text)

    # ------------------------------------------------------------------ AC_UNUSED_PRIVILEGES
    def test_unused_role_grants_are_grouped_by_user(self):
        f = finding(self.doc, UNUSED, "FORMER_CONTRACTOR (user)")
        self.assertEqual(f["severity"], "low")
        self.assertEqual(f["detail"], "2 role grants with no evidence of use in 90 days: ANALYST, FINANCE_READER.")
        self.assertEqual(f["evidence"], {"GRANTS_WITHOUT_EVIDENCE_OF_USE": 2, "DEFAULT_SECONDARY_ROLES": "ALL"})
        self.assertEqual([r[:2] for r in f["tables"][0]["rows"]], [["ANALYST", "2025-01-10"], ["FINANCE_READER", "2025-02-01"]])
        # ANALYST_ONE works with ANALYST every week and never with FINANCE_READER as the primary role
        f = finding(self.doc, UNUSED, "ANALYST_ONE (user)")
        self.assertEqual(f["detail"], "1 role grant with no evidence of use in 90 days: FINANCE_READER.")

    def test_unused_wording_and_the_secondary_roles_caveat(self):
        f = finding(self.doc, UNUSED, "ANALYST_ONE (user)")
        self.assertIn("no evidence of use", f["title"].lower())
        self.assertIn('This is "no evidence of use", not proof that a grant is unneeded.', f["summary"])
        self.assertIn("secondary roles default to ALL", f["summary"])
        self.assertIn("records only the primary role", f["summary"])
        self.assertTrue(any("secondary roles default to ALL" in n and "may have authorised a statement" in n for n in f["notes"]))
        self.assertTrue(any("revoke/revoke_DRYRUN.sql" in n and "I ran neither file" in n for n in f["notes"]))
        self.assertNotRegex(f["summary"] + f["detail"], r"(?i)\bis unused\b|\bsafe to revoke\b")

    def test_unused_admin_role_is_reported_but_never_scripted(self):
        f = finding(self.doc, UNUSED, "SVC_LOADER (user)")
        self.assertEqual(f["severity"], "medium")
        self.assertEqual(f["detail"], "1 role grant with no evidence of use in 90 days: ACCOUNTADMIN.")
        self.assertTrue(any(n.startswith("Not in the revoke script: ACCOUNTADMIN.") for n in f["notes"]))
        self.assertFalse(any("matching statement" in n for n in f["notes"]))
        self.assertFalse([c for c in self.doc["revoke_candidates"] if c.get("role") == "ACCOUNTADMIN"])

    def test_unused_table_privileges_are_grouped_by_role(self):
        f = finding(self.doc, UNUSED, "SALES_READ (role)")
        self.assertEqual(f["detail"], "1 table privilege on tables that nobody read or wrote in 90 days.")
        self.assertEqual(f["tables"][0]["rows"], [["SELECT", "SHOP.ARCHIVE.ORDERS_2019", "2024-02-01", "no"]])
        self.assertEqual(finding(self.doc, UNUSED, "LOADER (role)")["tables"][0]["rows"],
                         [["INSERT", "SHOP.ARCHIVE.ORDERS_2019", "2024-02-01", "no"]])        # GRANTED_TO = 'ACCOUNT ROLE'
        self.assertEqual(finding(self.doc, UNUSED, "TRANSFORMER (role)")["tables"][0]["rows"],
                         [["SELECT", "SHOP.STAGING.STG_LEGACY_LOAD", "2023-07-01", "yes"]])

    def test_unused_privileges_stay_quiet(self):
        self.assertEqual(entities(self.doc, UNUSED), {
            "FORMER_CONTRACTOR (user)", "ANALYST_ONE (user)", "SVC_LOADER (user)",
            "SALES_READ (role)", "LOADER (role)", "TRANSFORMER (role)"})
        # everything a finding says about its own grants (the shared summary paragraph names the system roles)
        text = repr([(f["entity"], f["detail"], f["evidence"], f["tables"], f["notes"]) for f in by_check(self.doc, UNUSED)])
        text += repr(self.doc["revoke_candidates"])
        quiet = {
            "NEW_HIRE": "the grant is 20 days old",
            "DISABLED_USER": "disabled user",
            OWN_USER: "the tool's own user, whose role shows no query in the fixture",
            OWN_ROLE: "the tool's own role",
            "ANALYST_TWO": "works with ANALYST",
            "STORE_MGR_01": "works with STORE_REPORTS",
            "PLATFORM_ADMIN": "used on 2026-09-15, inside the 90 days",
            "SVC_DBT": "works with TRANSFORMER",
            "SYSADMIN": "a system role: its SELECT on ORDERS_2019 is never listed",
            "ENGINEER": "holds OWNERSHIP only",
            "SHOP.RAW.EVENTS": "the table was read",
            "NEW_LANDING": "the table is 40 days old",
            "TINY_LOOKUP": "the grant is 29 days old",
            "PUBLIC": "never listed",
        }
        for name, why in quiet.items():
            self.assertNotIn(name, text, f"{name}: {why}")

    # ------------------------------------------------------------------ revoke scripts
    def test_revoke_candidates_become_commented_statements_with_an_undo(self):
        self.assertEqual(len(self.doc["revoke_candidates"]), 6)
        with tempfile.TemporaryDirectory() as tmp:
            paths = cli.write_outputs(dict(self.doc), tmp)
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "revoke"))), ["revoke_DRYRUN.sql", "undo_regrant.sql"])
            with open(paths["revoke_DRYRUN.sql"], encoding="utf-8") as fh:
                dry = fh.read()
            with open(paths["undo_regrant.sql"], encoding="utf-8") as fh:
                undo = fh.read()
        for script in (dry, undo):
            self.assertEqual(revoke.uncommented_lines(script), [])
            self.assertTrue(all(line == "" or line.startswith("--") for line in script.splitlines()))
            head = "\n".join(script.splitlines()[:8])
            self.assertIn("REVIEW BEFORE RUNNING", head)
            self.assertIn("This tool never ran this file", head)
        revokes = [ln[3:] for ln in dry.splitlines() if ln.startswith("-- REVOKE ")]
        grants = [ln[3:] for ln in undo.splitlines() if ln.startswith("-- GRANT ")]
        self.assertEqual(sorted(revokes), sorted([
            'REVOKE ROLE "FINANCE_READER" FROM USER "ANALYST_ONE";',
            'REVOKE ROLE "ANALYST" FROM USER "FORMER_CONTRACTOR";',
            'REVOKE ROLE "FINANCE_READER" FROM USER "FORMER_CONTRACTOR";',
            'REVOKE INSERT ON TABLE "SHOP"."ARCHIVE"."ORDERS_2019" FROM ROLE "LOADER";',
            'REVOKE SELECT ON TABLE "SHOP"."ARCHIVE"."ORDERS_2019" FROM ROLE "SALES_READ";',
            'REVOKE SELECT ON TABLE "SHOP"."STAGING"."STG_LEGACY_LOAD" FROM ROLE "TRANSFORMER";']))
        # the undo file mirrors it statement by statement, in the same order, grant option included
        mirrored = [r.replace("REVOKE ", "GRANT ", 1).replace(" FROM ROLE ", " TO ROLE ").replace(" FROM USER ", " TO USER ")
                    for r in revokes]
        mirrored = [m[:-1] + " WITH GRANT OPTION;" if "STG_LEGACY_LOAD" in m else m for m in mirrored]
        self.assertEqual(grants, mirrored)
        for never in ("ACCOUNTADMIN", "SYSADMIN", "PUBLIC", "OWNERSHIP", OWN_ROLE):
            self.assertNotIn(never, "\n".join(revokes + grants))
        self.assertIn("a secondary role leaves no trace", dry)

    def test_hostile_names_are_quoted_in_the_script_and_escaped_in_the_report(self):
        evil_role = 'EVIL"ROLE<script>alert(1)</script>'
        evil_grantee = "BAD\nROLE; GRANT ROLE ACCOUNTADMIN TO USER X"

        def rename(rows, show):
            for r in rows["ACCOUNT_USAGE.GRANTS_TO_USERS"]:
                if r["ROLE"] == "FINANCE_READER":
                    r["ROLE"] = evil_role
            for r in rows["ACCOUNT_USAGE.GRANTS_TO_ROLES"]:
                if r["GRANTEE_NAME"] == "LOADER":
                    r["GRANTEE_NAME"] = evil_grantee
                if r["NAME"] == "ORDERS_2019":
                    r["NAME"] = 'ORDERS"2019'
            for view in ("ACCOUNT_USAGE.TABLES", "ACCOUNT_USAGE.TABLE_STORAGE_METRICS"):
                for r in rows[view]:
                    if r["TABLE_NAME"] == "ORDERS_2019":
                        r["TABLE_NAME"] = 'ORDERS"2019'
        doc, _, _ = harness.run_fixture("demo", only="access", mutate=rename)
        self.assertIsNotNone(finding(doc, UNUSED, evil_grantee + " (role)"))
        dry, undo, skipped = revoke.build_scripts(doc["revoke_candidates"], "0.1.0")
        for script in (dry, undo):
            self.assertEqual(revoke.uncommented_lines(script), [])
            self.assertNotIn("ACCOUNTADMIN TO USER X", script)             # the name with a line break is left out
        self.assertEqual([s["grantee_name"] for s in skipped], [evil_grantee])
        self.assertIn("control character", skipped[0]["skip_reason"])
        self.assertIn('-- REVOKE ROLE "EVIL""ROLE<script>alert(1)</script>" FROM USER "FORMER_CONTRACTOR";', dry)
        self.assertIn('-- GRANT ROLE "EVIL""ROLE<script>alert(1)</script>" TO USER "FORMER_CONTRACTOR";', undo)
        self.assertIn('-- REVOKE SELECT ON TABLE "SHOP"."ARCHIVE"."ORDERS""2019" FROM ROLE "SALES_READ";', dry)
        html = report.render(doc)
        self.assertNotIn("<script", html.lower())
        self.assertIn("EVIL&quot;ROLE&lt;script&gt;alert(1)&lt;/script&gt;", html)


if __name__ == "__main__":
    unittest.main()
