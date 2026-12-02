"""The HTML report and the findings model: escaping, sections, units, severity, extension points."""
import copy
import json
import re
import unittest

import harness
from vw_selfcheck import findings, pricing, report, runner

HOSTILE = "EVIL<script>alert(1)</script>\"WH'&amp;<img src=x onerror=alert(2)>"


def mini_check(cid, category, unit, **kw):
    text = (f"-- @id: {cid}\n-- @title: Title of {cid} <b>bold</b>\n-- @category: {category}\n-- @unit: {unit}\n"
            "-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLES\n-- @summary: A summary & more.\n"
            "-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage\n"
            + "".join(f"-- @{k}: {v}\n" for k, v in kw.items())
            + "WITH params AS (SELECT 90 AS USAGE_LOOKBACK_DAYS)\nSELECT 'X' AS ENTITY FROM params\n;\n")
    return runner.parse_check(text, f"{category}/{cid}.sql")


def synthetic_document():
    """A run that contains storage and access results, as the next checks will produce them."""
    st = mini_check("ST_DEMO", "storage", "storage_tb")
    ac = mini_check("AC_DEMO", "access", "none")
    results = {
        "ST_DEMO": runner.CheckResult(st, "ok", rows=[
            {"ENTITY": "SHOP.RAW.OLD_EVENTS", "EST_UNITS_MONTH": 2.5, "DETAIL": "No recorded read or write in 90 days.",
             "FIX_SQL": "-- DROP TABLE \"SHOP\".\"RAW\".\"OLD_EVENTS\";", "ACTIVE_GB": 2400},
            {"ENTITY": "SHOP.RAW.TINY", "EST_UNITS_MONTH": None, "ACTIVE_GB": 1}]),
        "AC_DEMO": runner.CheckResult(ac, "ok", rows=[
            {"ENTITY": "LOW_ONE", "SEVERITY": "low", "EST_UNITS_MONTH": 999},
            {"ENTITY": HOSTILE, "SEVERITY": "HIGH", "DETAIL": "PUBLIC can read a tagged column.", "ROLE_PATH": "A > B"},
            {"ENTITY": "ODD_ONE", "SEVERITY": "catastrophic"},
            {"ENTITY": "MEDIUM_ONE", "SEVERITY": "medium"}]),
    }
    run = runner.RunResult(results=results, probe=runner.Probe(), show_rows=[], show_visible=False)
    prices, _ = pricing.resolve_prices()
    return findings.build_document(run, prices, identity={"locator": "DEMO1234", "role": "R", "region": "AWS_US_WEST_2"},
                                   generated_at="2026-11-30 14:00:00 UTC")


class Model(unittest.TestCase):
    def test_storage_unit_is_priced_per_tb(self):
        doc = synthetic_document()
        f = harness.finding(doc, "ST_DEMO", "SHOP.RAW.OLD_EVENTS")
        self.assertEqual(f["kind"], "saving")
        self.assertEqual(f["est_usd_month"], 57.5)                   # 2.5 TB x $23
        self.assertEqual(f["evidence"], {"ACTIVE_GB": 2400})
        self.assertEqual(harness.finding(doc, "ST_DEMO", "SHOP.RAW.TINY")["kind"], "info")
        self.assertEqual(doc["totals"]["by_category"]["storage"], 57.5)

    def test_unit_none_uses_severity_and_never_dollars(self):
        doc = synthetic_document()
        ac = harness.by_check(doc, "AC_DEMO")
        self.assertEqual([f["severity"] for f in ac], ["high", "medium", "low", "low"])     # ordered by severity
        self.assertTrue(all(f["kind"] == "access" for f in ac))
        self.assertTrue(all(f["est_usd_month"] is None and f["est_units_month"] == 0 for f in ac))
        self.assertEqual(harness.finding(doc, "AC_DEMO", "ODD_ONE")["severity"], "low")       # unknown word -> low
        self.assertEqual(doc["totals"]["access"], 4)
        self.assertEqual(doc["totals"]["by_category"]["access"], 0)
        self.assertEqual(doc["totals"]["est_usd_month"], 57.5)        # access rows never add dollars

    def test_postprocessor_and_assembler_hooks(self):
        seen = {}

        def post(fs, ctx):
            seen["post"] = len(fs)
            ctx.revoke_candidates.append({"role": "R1", "grantee_type": "USER", "grantee_name": "U1"})
            return fs[:1]

        def extra(ctx):
            seen["rows"] = ctx.rows("ST_DEMO")
            seen["missing"] = ctx.rows("NOT_THERE")
            return []
        findings.POSTPROCESSORS["AC_DEMO"] = post
        findings.ASSEMBLERS.append(extra)
        try:
            doc = synthetic_document()
        finally:
            del findings.POSTPROCESSORS["AC_DEMO"]
            findings.ASSEMBLERS.remove(extra)
        self.assertEqual(seen["post"], 4)
        self.assertEqual(len(harness.by_check(doc, "AC_DEMO")), 1)
        self.assertEqual(len(seen["rows"]), 2)
        self.assertIsNone(seen["missing"])
        self.assertEqual(doc["revoke_candidates"], [{"role": "R1", "grantee_type": "USER", "grantee_name": "U1"}])

    def test_document_is_plain_json(self):
        doc, _, _ = harness.cached_fixture("demo")
        again = json.loads(json.dumps(doc))
        self.assertEqual(again["totals"], doc["totals"])
        self.assertEqual(doc["tool"]["version"], "0.1.0")
        self.assertEqual(doc["account"]["cloud"], "AWS")


class Html(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, _, _ = harness.cached_fixture("demo")
        cls.html = report.render(copy.deepcopy(cls.doc))

    def test_self_contained_and_locked_down(self):
        h = self.html
        self.assertTrue(h.startswith("<!DOCTYPE html>"))
        self.assertIn("Content-Security-Policy", h)
        self.assertIn("default-src &#x27;none&#x27;", h)
        self.assertNotIn("<script", h.lower())
        self.assertNotIn("<link", h.lower())
        self.assertNotIn("<iframe", h.lower())
        self.assertNotRegex(h, r'(?i)\s(src|srcset)\s*=')
        self.assertNotIn("@import", h)
        self.assertNotIn("url(", h)
        # every link is a plain https link to the documentation or the tool's own pages
        hosts = set(re.findall(r'href="https://([^/"]+)', h))
        self.assertLessEqual(hosts, {"docs.snowflake.com", "www.snowflake.com", "vibe-wright.com"})
        self.assertEqual(set(re.findall(r'href="(?!https://|#f\d+")[^"]*"', h)), set())

    def test_all_four_categories_render_even_when_empty(self):
        # changed with the storage and access checks: the demo account now has findings in all four
        # sections, so the "not part of this run" text is checked on a warehouses-only run instead
        for cat, title in report.CATEGORY_TITLES.items():
            self.assertIn(f'<h2 id="cat-{cat}">{title}</h2>', self.html)
            self.assertNotIn("No checks in this category", self.html.split(f'id="cat-{cat}"')[1].split("<h2")[0])
        doc, _, _ = harness.run_fixture("demo", only="warehouses")
        html = report.render(doc)
        for cat, title in report.CATEGORY_TITLES.items():
            self.assertIn(f'<h2 id="cat-{cat}">{title}</h2>', html)
        for cat in ("ai", "storage", "access"):
            section = html.split(f'id="cat-{cat}"')[1].split("<h2")[0]
            self.assertIn("No checks in this category were part of this run.", section)
        clean, _, _ = harness.cached_fixture("clean")
        section = report.render(clean).split('id="cat-access"')[1].split("<h2")[0]
        self.assertIn("No findings in this category.", section)

    def test_dollar_figures_are_called_estimates(self):
        h = self.html
        self.assertIn("Every dollar figure is an estimate", h)
        # changed with the headline: the monthly figure moved from a summary card to the top of the page
        self.assertIn("Estimated avoidable spend: $3,540 a month", h)
        self.assertIn("the headline figure over a year (estimate)", h)
        self.assertIn("This is an estimate, not a quote.", h)
        self.assertIn("list price assumed", h)
        self.assertIn("Not affiliated with Snowflake Inc.", h)
        self.assertIn("https://vibe-wright.com/snowflake-self-check", h)
        self.assertIn("https://vibe-wright.com/snowflake-access-map", h)

    def test_ranking_and_coverage_are_present(self):
        h = self.html
        ranking = h.split("Savings, ranked by estimated dollars a month")[1].split("<h2")[0]
        self.assertLess(ranking.index("SERVE_WH"), ranking.index("REPORTING_WH"))       # $810 before $720
        self.assertNotIn("WH_GEN2_PREMIUM", ranking)                                      # informational: not ranked
        self.assertNotIn("AI_ALLIN", ranking)
        self.assertIn("Coverage: what ran and what did not", h)
        self.assertIn("used your warehouse for about", h)
        self.assertIn("this tool did not run it and never changes anything", h)

    def test_first_person_singular(self):
        text = re.sub(r"<style>.*?</style>", " ", self.html, flags=re.S)
        text = re.sub(r"<[^>]+>", " ", text)
        self.assertEqual(re.findall(r"\b(?:we|We|our|Our|ours|us)\b", text), [])
        self.assertRegex(text, r"\bI\b")

    def test_hostile_names_are_escaped_everywhere(self):
        doc = synthetic_document()
        doc["company"] = HOSTILE
        doc["account"]["role"] = HOSTILE
        doc["notes"] = [HOSTILE]
        doc["coverage"][0]["reason"] = HOSTILE
        f = doc["findings"][0]
        f["tables"] = [{"title": HOSTILE, "columns": [HOSTILE], "rows": [[HOSTILE, 1.5]]}]
        f["notes"], f["docs"], f["overlaps"], f["fix_sql"] = [HOSTILE], ["javascript:alert(1)", HOSTILE], [HOSTILE], HOSTILE
        f["evidence"][HOSTILE] = HOSTILE
        h = report.render(doc)
        self.assertNotIn("<script", h.lower())
        self.assertNotIn("<img", h.lower())
        self.assertNotIn("<b>bold</b>", h)                      # a title from a check header is escaped too
        self.assertNotIn('href="javascript', h.lower())
        self.assertIn("EVIL&lt;script&gt;alert(1)&lt;/script&gt;&quot;WH&#x27;&amp;amp;", h)
        self.assertIn("High severity", h)
        self.assertNotIn("onerror=alert(2)>", h)

    def test_access_findings_are_not_in_the_dollar_ranking(self):
        h = report.render(synthetic_document())
        ranking = h.split("Savings, ranked by estimated dollars a month")[1].split("<h2")[0]
        self.assertIn("SHOP.RAW.OLD_EVENTS", ranking)
        self.assertNotIn("AC_DEMO", ranking)
        access = h.split('id="cat-access"')[1].split('id="coverage"')[0]
        self.assertLess(access.index("High severity"), access.index("Medium severity"))
        self.assertLess(access.index("Medium severity"), access.index("Low severity"))
        storage = h.split('id="cat-storage"')[1].split('id="cat-access"')[0]
        self.assertIn("2.5 TB a month", storage)
        self.assertIn("$57.50", storage)

    def test_render_does_not_change_the_document(self):
        doc = copy.deepcopy(self.doc)
        report.render(doc)
        self.assertEqual(doc, self.doc)


if __name__ == "__main__":
    unittest.main()
