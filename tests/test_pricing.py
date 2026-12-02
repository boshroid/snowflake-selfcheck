"""Prices: flags, the rate sheet, list defaults; credits-per-hour tables."""
import unittest

import fixtures
import harness
from harness import finding
from vw_selfcheck import pricing


class Tables(unittest.TestCase):
    def test_gen1_credits_per_hour(self):
        expect = {"X-Small": 1, "Small": 2, "Medium": 4, "Large": 8, "X-Large": 16, "2X-Large": 32,
                  "3X-Large": 64, "4X-Large": 128, "5X-Large": 256, "6X-Large": 512}
        for size, rate in expect.items():
            self.assertEqual(pricing.credits_per_hour(size), rate, size)
        self.assertEqual(pricing.credits_per_hour("XSMALL"), 1)
        self.assertEqual(pricing.credits_per_hour("xxlarge"), 32)
        self.assertEqual(pricing.credits_per_hour("X4LARGE"), 128)
        self.assertIsNone(pricing.credits_per_hour("Huge"))
        self.assertIsNone(pricing.credits_per_hour(None))

    def test_gen2_credits_per_hour_by_cloud(self):
        # Consumption Table 1(b), effective 2026-11-20
        self.assertEqual(pricing.credits_per_hour("X-Small", "2", "AWS"), 1.35)
        self.assertEqual(pricing.credits_per_hour("Large", "2", "GCP"), 10.8)
        self.assertEqual(pricing.credits_per_hour("Medium", "2", "AZURE"), 5.0)
        self.assertEqual(pricing.credits_per_hour("4X-Large", "2", "AWS"), 172.8)
        self.assertIsNone(pricing.credits_per_hour("5X-Large", "2", "AWS"))       # no Gen2 5XL row
        self.assertIsNone(pricing.credits_per_hour("Large", "2", None))           # cloud unknown: do not guess

    def test_cloud_from_region(self):
        self.assertEqual(pricing.cloud_from_region("AWS_US_WEST_2"), "AWS")
        self.assertEqual(pricing.cloud_from_region("PUBLIC.AZURE_EASTUS2"), "AZURE")
        self.assertEqual(pricing.cloud_from_region("gcp_us_central1"), "GCP")
        self.assertIsNone(pricing.cloud_from_region("MARS_1"))
        self.assertIsNone(pricing.cloud_from_region(None))


class Resolution(unittest.TestCase):
    def test_defaults_are_labelled_list_price_assumed(self):
        prices, notes = pricing.resolve_prices()
        self.assertEqual((prices.platform_credit.usd, prices.ai_credit.usd, prices.storage_tb_month.usd), (3.0, 2.0, 23.0))
        for p in (prices.platform_credit, prices.ai_credit, prices.storage_tb_month):
            self.assertEqual(p.source, "list")
            self.assertIn("list price assumed", p.note)
        self.assertEqual(notes, [])

    def test_flags_win(self):
        prices, _ = pricing.resolve_prices(2.4, 1.9, 18.0, rate_sheet_rows=fixtures.RATE_SHEET_ROWS)
        self.assertEqual((prices.platform_credit.usd, prices.ai_credit.usd, prices.storage_tb_month.usd), (2.4, 1.9, 18.0))
        self.assertEqual(prices.platform_credit.source, "flag")
        with self.assertRaises(ValueError):
            pricing.resolve_prices(usd_per_credit=0)

    def test_units_to_dollars(self):
        prices, _ = pricing.resolve_prices()
        self.assertEqual(prices.usd_for("platform_credits", 162), 486.0)
        self.assertEqual(prices.usd_for("ai_credits", 64.5), 129.0)
        self.assertEqual(prices.usd_for("storage_tb", 2.5), 57.5)
        self.assertIsNone(prices.usd_for("none", 5))
        self.assertIsNone(prices.usd_for("platform_credits", None))

    def test_rate_sheet_rows_are_inspected_not_assumed(self):
        rows = [dict(r, RATE_DATE=r["DATE"]) for r in fixtures.RATE_SHEET_ROWS if r["DATE"] == "2026-11-28" and not r["IS_ADJUSTMENT"]]
        prices, notes = pricing.resolve_prices(rate_sheet_rows=rows)
        self.assertEqual(prices.platform_credit.usd, 2.55)
        self.assertEqual(prices.platform_credit.source, "rate sheet")
        self.assertIn("2026-11-28", prices.platform_credit.note)
        self.assertEqual(prices.storage_tb_month.usd, 20.0)
        self.assertEqual(prices.ai_credit.source, "list")           # no AI row on the sheet: list price, labelled
        # upper-case service types work the same
        upper = [dict(r, SERVICE_TYPE=r["SERVICE_TYPE"].upper(), RATING_TYPE=r["RATING_TYPE"].upper()) for r in rows]
        self.assertEqual(pricing.resolve_prices(rate_sheet_rows=upper)[0].platform_credit.usd, 2.55)

    def test_rate_sheet_in_another_currency_is_not_used(self):
        rows = [dict(r, RATE_DATE=r["DATE"], CURRENCY="EUR") for r in fixtures.RATE_SHEET_ROWS]
        prices, notes = pricing.resolve_prices(rate_sheet_rows=rows)
        self.assertEqual(prices.platform_credit.source, "list")
        self.assertTrue(any("EUR" in n for n in notes))

    def test_ambiguous_rate_is_not_used(self):
        rows = [{"RATE_DATE": "2026-11-28", "SERVICE_TYPE": "WAREHOUSE_METERING", "RATING_TYPE": "compute",
                 "BILLING_TYPE": "consumption", "CURRENCY": "USD", "EFFECTIVE_RATE": r} for r in (2.5, 3.1)]
        prices, notes = pricing.resolve_prices(rate_sheet_rows=rows)
        self.assertEqual(prices.platform_credit.source, "list")
        self.assertTrue(any("more than one" in n for n in notes))

    def test_end_to_end_rate_sheet_from_the_account(self):
        # the latest day (2026-11-28) for DEMO1234, adjustments excluded: compute 2.55, storage 20.00
        doc, _, _ = harness.run_fixture("demo", only="warehouses", rate_sheet=True, read_rate_sheet=True)
        self.assertEqual(doc["prices"]["platform_credit"]["usd"], 2.55)
        self.assertEqual(doc["prices"]["platform_credit"]["source"], "rate sheet")
        self.assertEqual(doc["prices"]["storage_tb_month"]["usd"], 20.0)
        self.assertEqual(doc["prices"]["ai_credit"]["source"], "list")
        # BI_WH: 189 credits x 2.55 = 481.95
        self.assertAlmostEqual(finding(doc, "WH_AUTOSUSPEND", "BI_WH")["est_usd_month"], 481.95, places=2)

    def test_no_rate_sheet_view_means_list_prices(self):
        doc, _, _ = harness.run_fixture("demo", only="warehouses", read_rate_sheet=True)
        self.assertEqual(doc["prices"]["platform_credit"]["source"], "list")
        self.assertIn("list price assumed", doc["prices"]["platform_credit"]["note"])


if __name__ == "__main__":
    unittest.main()
