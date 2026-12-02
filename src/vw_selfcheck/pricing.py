"""Price resolution and credits-per-hour tables.

Every dollar figure this tool prints is an estimate: units (credits or TB) times one of the three
prices resolved here. Order of preference for each price: command-line flag, then the account's
own rate sheet (SNOWFLAKE.ORGANIZATION_USAGE.RATE_SHEET_DAILY) when the role can read it, then a
list price that the report labels "list price assumed".

List prices and rate tables: Snowflake Service Consumption Table, effective 2026-11-20
(https://www.snowflake.com/legal-files/CreditConsumptionTable.pdf).
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

CONSUMPTION_TABLE_URL = "https://www.snowflake.com/legal-files/CreditConsumptionTable.pdf"
CONSUMPTION_TABLE_EFFECTIVE = "2026-11-20"

DEFAULT_USD_PER_CREDIT = 3.00        # Enterprise, on demand, AWS US (Standard 2.00, Business Critical 4.00)
DEFAULT_USD_PER_AI_CREDIT = 2.00     # global routing (regional routing 2.20)
DEFAULT_USD_PER_TB_MONTH = 23.00     # standard storage, on demand, AWS US

LIST_NOTES = {
    "platform_credit": "list price assumed: Enterprise edition, on demand, AWS US "
                       "(Standard is $2.00, Business Critical $4.00)",
    "ai_credit": "list price assumed: global routing ($2.20 with regional routing)",
    "storage_tb_month": "list price assumed: standard storage, on demand, AWS US",
}

# Table 1(a): standard (Gen1) warehouses, Platform Credits per hour.
GEN1_CREDITS_PER_HOUR = {
    "XSMALL": 1, "SMALL": 2, "MEDIUM": 4, "LARGE": 8, "XLARGE": 16, "2XLARGE": 32,
    "3XLARGE": 64, "4XLARGE": 128, "5XLARGE": 256, "6XLARGE": 512,
}
# Table 1(b): Gen2 standard warehouses. The multiplier over Gen1 is uniform across sizes within a
# cloud (XS through 4XL; there is no Gen2 5XL or 6XL row).
GEN2_MULTIPLIER = {"AWS": 1.35, "GCP": 1.35, "AZURE": 1.25}
GEN2_MAX_SIZE = "4XLARGE"

_SIZE_ALIASES = {
    "XS": "XSMALL", "S": "SMALL", "M": "MEDIUM", "L": "LARGE", "XL": "XLARGE",
    "XXLARGE": "2XLARGE", "XXXLARGE": "3XLARGE", "X2LARGE": "2XLARGE", "X3LARGE": "3XLARGE",
    "X4LARGE": "4XLARGE", "X5LARGE": "5XLARGE", "X6LARGE": "6XLARGE",
    "2XL": "2XLARGE", "3XL": "3XLARGE", "4XL": "4XLARGE", "5XL": "5XLARGE", "6XL": "6XLARGE",
}

UNIT_PRICE_KEY = {"platform_credits": "platform_credit", "ai_credits": "ai_credit", "storage_tb": "storage_tb_month"}
UNIT_LABEL = {"platform_credits": "credits", "ai_credits": "AI credits", "storage_tb": "TB", "none": ""}


def normalize_size(size: str | None) -> str | None:
    """'X-Small', 'xsmall', 'XS' -> 'XSMALL'. Returns None when the size is not recognised."""
    if not size:
        return None
    s = str(size).upper().replace("-", "").replace("_", "").replace(" ", "")
    s = _SIZE_ALIASES.get(s, s)
    return s if s in GEN1_CREDITS_PER_HOUR else None


def cloud_from_region(region: str | None) -> str | None:
    """CURRENT_REGION() looks like 'AWS_US_WEST_2' or 'PUBLIC.AZURE_EASTUS2'. Returns AWS / AZURE / GCP."""
    r = (region or "").upper().split(".")[-1]
    for cloud in ("AWS", "AZURE", "GCP"):
        if r.startswith(cloud + "_") or r == cloud:
            return cloud
    return None


def gen2_multiplier(cloud: str | None) -> float | None:
    return GEN2_MULTIPLIER.get((cloud or "").upper())


def credits_per_hour(size: str | None, generation: str | None = "1", cloud: str | None = None) -> float | None:
    """Credits per hour for one cluster of a standard warehouse. None when it cannot be known."""
    s = normalize_size(size)
    if s is None:
        return None
    base = GEN1_CREDITS_PER_HOUR[s]
    if str(generation or "1") == "1":
        return float(base)
    mult = gen2_multiplier(cloud)
    if mult is None or base > GEN1_CREDITS_PER_HOUR[GEN2_MAX_SIZE]:
        return None
    return round(base * mult, 4)


@dataclass
class Price:
    usd: float
    source: str      # "flag" | "rate sheet" | "list"
    note: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Prices:
    platform_credit: Price
    ai_credit: Price
    storage_tb_month: Price

    def usd_for(self, unit: str, units: float | None) -> float | None:
        key = UNIT_PRICE_KEY.get(unit)
        if key is None or units is None:
            return None
        return round(float(units) * getattr(self, key).usd, 2)

    def to_dict(self) -> dict:
        return {"platform_credit": self.platform_credit.to_dict(), "ai_credit": self.ai_credit.to_dict(),
                "storage_tb_month": self.storage_tb_month.to_dict(),
                "source_document": f"Snowflake Service Consumption Table, effective {CONSUMPTION_TABLE_EFFECTIVE}",
                "source_url": CONSUMPTION_TABLE_URL}


def default_prices() -> Prices:
    return Prices(Price(DEFAULT_USD_PER_CREDIT, "list", LIST_NOTES["platform_credit"]),
                  Price(DEFAULT_USD_PER_AI_CREDIT, "list", LIST_NOTES["ai_credit"]),
                  Price(DEFAULT_USD_PER_TB_MONTH, "list", LIST_NOTES["storage_tb_month"]))


def rate_sheet_sql(account_locator: str) -> str:
    """One read of the latest rate-sheet day for this account. Values are inspected in Python."""
    loc = str(account_locator or "").replace("'", "''")
    return (
        "SELECT r.DATE AS RATE_DATE, r.USAGE_TYPE, r.SERVICE_TYPE, r.RATING_TYPE, r.BILLING_TYPE, r.CURRENCY, r.EFFECTIVE_RATE\n"
        "FROM SNOWFLAKE.ORGANIZATION_USAGE.RATE_SHEET_DAILY r\n"
        f"WHERE UPPER(r.ACCOUNT_LOCATOR) = UPPER('{loc}') AND r.IS_ADJUSTMENT = FALSE\n"
        "QUALIFY r.DATE = MAX(r.DATE) OVER ()"          # the view is named once: each reference is compiled again
    )


def _norm(v) -> str:
    return str(v or "").strip().upper().replace(" ", "_").replace("-", "_")


_AI_SERVICE_HINTS = ("AI_FUNCTIONS", "AI_INFERENCE", "CORTEX_AGENTS", "SNOWFLAKE_COCO", "SNOWFLAKE_COWORK",
                     "CORTEX_SEARCH", "AI_CREDIT")


def prices_from_rate_sheet(rows: list[dict]) -> dict:
    """Pick prices out of rate-sheet rows without assuming the casing of SERVICE_TYPE.

    Returns {"platform_credit": (usd, note), ...} for the prices that could be identified with one
    unambiguous value, plus "_skipped" reasons. Rows in a currency other than USD are not used.
    """
    out: dict = {"_skipped": []}
    usable = [r for r in rows if _norm(r.get("BILLING_TYPE")) in ("CONSUMPTION", "") and r.get("EFFECTIVE_RATE") is not None]
    if not usable:
        out["_skipped"].append("the rate sheet returned no consumption rows for this account")
        return out
    currencies = {_norm(r.get("CURRENCY")) for r in usable}
    if currencies - {"USD"}:
        out["_skipped"].append("the rate sheet is in " + ", ".join(sorted(currencies)) + ", not USD")
        return out
    day = str(usable[0].get("RATE_DATE"))[:10]

    def pick(key, pred, label):
        vals = sorted({round(float(r["EFFECTIVE_RATE"]), 4) for r in usable if pred(r)})
        if len(vals) == 1 and vals[0] > 0:
            out[key] = (vals[0], f"from this account's rate sheet ({label}, {day})")
        elif len(vals) > 1:
            out["_skipped"].append(f"the rate sheet shows more than one {label} rate ({', '.join(str(v) for v in vals)})")

    pick("platform_credit",
         lambda r: _norm(r.get("RATING_TYPE")) == "COMPUTE" and _norm(r.get("SERVICE_TYPE")) == "WAREHOUSE_METERING",
         "warehouse compute")
    pick("storage_tb_month",
         lambda r: _norm(r.get("RATING_TYPE")) == "STORAGE" and _norm(r.get("SERVICE_TYPE")) in ("STORAGE", ""),
         "storage")
    pick("ai_credit",
         lambda r: any(h in _norm(r.get("SERVICE_TYPE")) or h in _norm(r.get("USAGE_TYPE")) for h in _AI_SERVICE_HINTS)
         and _norm(r.get("RATING_TYPE")) in ("COMPUTE", "OTHER", "AI"),
         "AI credit")
    return out


def resolve_prices(usd_per_credit: float | None = None, usd_per_ai_credit: float | None = None,
                   usd_per_tb_month: float | None = None, rate_sheet_rows: list[dict] | None = None) -> tuple[Prices, list[str]]:
    """Return (Prices, notes). Flags win, then the rate sheet, then list prices."""
    prices = default_prices()
    notes: list[str] = []
    sheet = prices_from_rate_sheet(rate_sheet_rows) if rate_sheet_rows else {"_skipped": []}
    notes += sheet.get("_skipped", [])
    flags = {"platform_credit": usd_per_credit, "ai_credit": usd_per_ai_credit, "storage_tb_month": usd_per_tb_month}
    for key, flag in flags.items():
        if flag is not None:
            if flag <= 0:
                raise ValueError(f"price for {key} must be positive")
            setattr(prices, key, Price(float(flag), "flag", "given on the command line"))
        elif key in sheet:
            usd, note = sheet[key]
            setattr(prices, key, Price(float(usd), "rate sheet", note))
    return prices, notes
