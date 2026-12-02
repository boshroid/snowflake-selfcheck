"""The headline: one number at the top of the report, the formula under it, and the access line.

Three states, each tested as rendered text:
  normal         cost checks ran and found something
  clean          cost checks ran and found nothing: $0, said as such
  not estimated  no cost check could run: no dollar figure at all, never $0

Hand calculation for the demo account at list prices ($3 a credit, $2 an AI credit, $23 a TB):
  avoidable   warehouses 3280.50 + AI 9.00 + storage 250.70                           = 3540.20
  spent       3319 credits x 3 + 86.5 AI credits x 2 + 36 TB x 23 = 9957 + 173 + 828  = 10958
  share       3540.20 / 10958 = 32.3%
"""
import contextlib
import copy
import io
import json
import os
import re
import tempfile
import unittest

import fixtures
import harness
from vw_selfcheck import cli, pricing, report, runner

NORMAL_TITLE = "Estimated avoidable spend: $3,540 a month"
NORMAL_FORMULA = ("Sum of the 16 cost findings below (each credit counted once) at $3.00 per credit, $2.00 per AI credit "
                  "and $23 per TB-month, list prices assumed. That is 32% of the roughly $10,958 a month this account "
                  "spent over the last 30 days (billed credits and stored bytes at the same prices).")
NORMAL_ACCESS = "Plus 19 access findings (3 high, 9 medium, 7 low); they carry no dollar figure."

CLEAN_TITLE = "Estimated avoidable spend: $0 a month"
CLEAN_FORMULA = ("The 10 cost checks that ran found nothing to add up at $3.00 per credit, $2.00 per AI credit and $23 per "
                 "TB-month, list prices assumed. For scale, this account spent roughly $2,575 a month over the last 30 days "
                 "(billed credits and stored bytes at the same prices).")
CLEAN_ACCESS = "No access findings."

NOT_ESTIMATED_TITLE = "Not estimated: the cost views were not visible to this role"
NOT_ESTIMATED_FORMULA = ("None of the 10 cost checks could run, so I have no dollar figure. That is not the same as $0: I could "
                         "not look. Coverage lists the views that were missing; the setup script grants them.")


def hero(html: str) -> str:
    """The headline block as plain text lines."""
    block = html.split('<section class="hero" id="headline">')[1].split("</section>")[0]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "\n", block)).strip()


def cost_views() -> set[str]:
    """Every view a cost check cannot run without."""
    return {v.split(".")[-1] for c in runner.load_checks() if c.kind == "check" and c.unit != "none" for v in c.requires}


class HeadlineStates(unittest.TestCase):
    def test_normal(self):
        doc, _, _ = harness.cached_fixture("demo")
        h = doc["headline"]
        self.assertEqual((h["state"], h["title"], h["formula"], h["access"]), ("normal", NORMAL_TITLE, NORMAL_FORMULA, NORMAL_ACCESS))
        self.assertAlmostEqual(h["usd_month"], 3540.2, places=2)
        self.assertAlmostEqual(h["usd_month"], doc["totals"]["est_usd_month"], places=2)
        self.assertEqual(h["cost_findings"], len([f for f in doc["findings"] if f["kind"] == "saving"]))
        self.assertAlmostEqual(h["account_spend_usd_month"], 10958.0, places=2)
        self.assertAlmostEqual(h["percent_of_spend"], 32.3, places=1)
        self.assertEqual(h["access_counts"], {"total": 19, "high": 3, "medium": 9, "low": 7})
        self.assertEqual(hero(report.render(doc)), f"{NORMAL_TITLE} {NORMAL_FORMULA} {NORMAL_ACCESS}")

    def test_clean(self):
        doc, _, _ = harness.cached_fixture("clean")
        h = doc["headline"]
        # spent: 840 credits x 3 + 2.4 TB x 23 = 2520 + 55.20 = 2575.20
        self.assertEqual((h["state"], h["title"], h["formula"], h["access"]), ("clean", CLEAN_TITLE, CLEAN_FORMULA, CLEAN_ACCESS))
        self.assertEqual(h["usd_month"], 0.0)
        self.assertEqual(doc["findings"], [])
        html = report.render(doc)
        self.assertEqual(hero(html), f"{CLEAN_TITLE} {CLEAN_FORMULA} {CLEAN_ACCESS}")
        self.assertNotIn("Not estimated", html)

    def test_not_estimated_when_no_cost_view_is_visible(self):
        con = fixtures.build("demo")
        with contextlib.ExitStack() as stack:
            for view in sorted(cost_views()):
                stack.enter_context(harness.hidden_view(con, view))
            doc, run, _ = harness.run_on(con)
        h = doc["headline"]
        self.assertEqual((h["state"], h["title"], h["formula"]), ("not_estimated", NOT_ESTIMATED_TITLE, NOT_ESTIMATED_FORMULA))
        self.assertIsNone(h["usd_month"])
        self.assertEqual((h["cost_checks_ran"], h["cost_checks_total"]), (0, 10))
        self.assertIsNone(h["account_spend_usd_month"])
        self.assertTrue(h["access"].startswith("Plus "))                   # access checks still ran
        html = report.render(doc)
        text = hero(html)
        self.assertTrue(text.startswith(NOT_ESTIMATED_TITLE + " " + NOT_ESTIMATED_FORMULA))
        self.assertNotIn("Estimated avoidable spend", html)                # no $0 presented as a result
        self.assertIn('class="big none"', html)
        self.assertNotIn("the headline figure over a year", html)
        skipped = [c for c in doc["coverage"] if c["kind"] == "check" and c["category"] != "access"]
        self.assertTrue(all(c["status"] == "skipped" and "not visible to this role" in c["reason"] for c in skipped))
        self.assertEqual([c for c in doc["coverage"] if c["status"] == "error"], [])

    def test_not_estimated_when_only_access_was_run(self):
        doc, _, _ = harness.run_fixture("demo", only="access")
        h = doc["headline"]
        self.assertEqual((h["state"], h["title"]), ("not_estimated", "Not estimated: no cost check was part of this run"))
        self.assertEqual(h["access"], NORMAL_ACCESS)
        self.assertIn("Not estimated: no cost check was part of this run", hero(report.render(doc)))


class HeadlineDetails(unittest.TestCase):
    def test_partial_coverage_is_said_in_the_formula_line(self):
        con = fixtures.build("demo")
        with harness.hidden_view(con, "TABLE_STORAGE_METRICS"):
            doc, _, _ = harness.run_on(con)
        h = doc["headline"]
        self.assertEqual(h["state"], "normal")
        self.assertEqual(h["title"], "Estimated avoidable spend: $3,290 a month")              # 3289.50, storage unseen
        self.assertTrue(h["formula"].endswith(" 3 of the 10 cost checks could not run; see Coverage."))
        self.assertIn("That is 30% of the roughly $10,958 a month", h["formula"])

    def test_the_share_of_spend_is_left_out_when_metering_is_not_visible(self):
        con = fixtures.build("demo")
        with harness.hidden_view(con, "METERING_DAILY_HISTORY"):
            doc, _, _ = harness.run_on(con, only="warehouses")
        h = doc["headline"]
        self.assertEqual(h["state"], "normal")
        self.assertNotIn("That is", h["formula"])
        self.assertNotIn("this account spent", h["formula"])
        self.assertIsNone(h["percent_of_spend"])
        self.assertTrue(h["formula"].startswith("Sum of the 9 cost findings below (each credit counted once) at $3.00 per credit"))
        self.assertEqual(h["access"], "Access was not part of this run.")

    def test_storage_missing_from_the_spend_is_said(self):
        con = fixtures.build("demo")
        with harness.hidden_view(con, "STORAGE_USAGE"):
            doc, _, _ = harness.run_on(con)
        # 9957 + 173 = 10130 without storage; 3540.20 / 10130 = 35%
        self.assertIn("That is 35% of the roughly $10,130 a month this account spent over the last 30 days "
                      "(billed credits at the same prices; storage usage was not visible).", doc["headline"]["formula"])

    def test_prices_from_the_command_line_are_named(self):
        prices, _ = pricing.resolve_prices(2.5, 2.2, 20)
        doc, _, _ = harness.run_fixture("demo", only="storage", prices=prices)
        h = doc["headline"]
        # storage 10.9 TB x $20 = $218
        self.assertEqual(h["title"], "Estimated avoidable spend: $218 a month")
        self.assertIn("at $2.50 per credit, $2.20 per AI credit and $20 per TB-month, prices given on the command line.", h["formula"])
        self.assertNotIn("list prices assumed", h["formula"])

    def test_a_single_finding_is_singular(self):
        def one_bad_user(rows, show):
            for r in rows["ACCOUNT_USAGE.USERS"]:
                if r["NAME"] == "ANALYST_ONE":
                    r["HAS_MFA"] = False
        doc, _, _ = harness.run_fixture("clean", only="access", mutate=one_bad_user)
        self.assertEqual(doc["headline"]["access"], "Plus 1 access finding (0 high, 1 medium, 0 low); it carries no dollar figure.")

    def test_headline_is_in_findings_json_and_printed_by_the_cli(self):
        doc, _, _ = harness.cached_fixture("demo")
        with tempfile.TemporaryDirectory() as tmp:
            paths = cli.write_outputs(copy.deepcopy(doc), tmp)
            with open(paths["findings"], encoding="utf-8") as fh:
                saved = json.load(fh)
        self.assertEqual(saved["headline"], doc["headline"])
        buf = io.StringIO()
        cli.print_headline(doc, lambda line: buf.write(line + "\n"))
        lines = [ln.strip() for ln in buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(lines[:3], [NORMAL_TITLE, NORMAL_FORMULA, NORMAL_ACCESS])
        self.assertIn("an estimate", lines[3])

    def test_the_cli_does_not_call_a_missing_estimate_an_estimate(self):
        doc, _, _ = harness.run_fixture("clean", only="access")
        buf = io.StringIO()
        cli.print_headline(doc, lambda line: buf.write(line + "\n"))
        self.assertIn("Not estimated: no cost check was part of this run", buf.getvalue())
        self.assertNotIn("$0", buf.getvalue())
        self.assertNotIn("an estimate;", buf.getvalue())


class HeadlineInTheReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, _, _ = harness.cached_fixture("demo")
        cls.html = report.render(copy.deepcopy(cls.doc))

    def test_the_page_leads_with_the_headline(self):
        h = self.html
        body = h.split("<body>")[1]
        first_text_block = body.index('<section class="hero"')
        for later in ('<div class="banner">', "<main>", "<h2>Summary</h2>", "<h2>Prices used</h2>", "Savings, ranked"):
            self.assertLess(first_text_block, body.index(later), later)
        self.assertEqual(h.count('<section class="hero"'), 1)
        self.assertIn(f'<p class="big">{NORMAL_TITLE}</p>', h)
        # large type: the headline is the biggest text on the page
        sizes = [int(n) for n in re.findall(r"font-size:(\d+)px", report.CSS)]
        self.assertEqual(max(sizes), int(re.search(r"\.hero \.big\{font-size:(\d+)px", report.CSS).group(1)))
        self.assertGreaterEqual(max(sizes), 36)

    def test_exactly_one_formula_line_and_one_access_line(self):
        block = self.html.split('<section class="hero" id="headline">')[1].split("</section>")[0]
        self.assertEqual(re.findall(r'<p class="(\w[\w ]*)">', block), ["big", "formula", "acc"])
        self.assertNotIn("<br", block)

    def test_every_report_asks_not_to_be_indexed(self):
        self.assertIn('<meta name="robots" content="noindex">', self.html.split("</head>")[0])

    def test_the_sample_is_labelled_as_fictional_before_the_headline(self):
        doc = copy.deepcopy(self.doc)
        doc["demo"] = True
        html = report.render(doc)
        label = "Sample report. The company, the account and every number on this page are fictional. Demo data for Acme Outfitters, account DEMO1234."
        self.assertIn(label, html)
        self.assertLess(html.index(label), html.index('<section class="hero"'))
        self.assertNotIn("Sample report.", self.html)                       # a real run carries no such label
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample", "sample-report.html"),
                  encoding="utf-8") as fh:
            sample = fh.read()
        self.assertIn(label, sample)
        self.assertIn('<meta name="robots" content="noindex">', sample)
        self.assertIn(NORMAL_TITLE, sample)
        for section in ('id="cat-storage"', 'id="cat-access"'):
            self.assertNotIn("No checks in this category", sample.split(section)[1].split("<h2")[0])

    def test_headline_text_is_escaped(self):
        doc = copy.deepcopy(self.doc)
        evil = "<script>alert(1)</script>"
        doc["headline"].update(title=evil, formula=evil, access=evil)
        html = report.render(doc)
        self.assertNotIn("<script", html.lower())
        self.assertEqual(html.count("&lt;script&gt;alert(1)&lt;/script&gt;"), 3)

    def test_an_older_document_without_a_headline_still_renders(self):
        doc = copy.deepcopy(self.doc)
        del doc["headline"]
        html = report.render(doc)
        self.assertIn("Estimated avoidable spend: $3,540 a month", html)


if __name__ == "__main__":
    unittest.main()
