"""Fictional accounts for the tests, the sample report and live_parity.py.

Everything here is invented. The company is "Acme Outfitters", account DEMO1234.

`rows_for(kind)` returns {view: [row dict, ...]} with partial rows (missing columns are NULL).
`build(...)` loads them into a DuckDB database laid out like the real thing: an attached catalog
named SNOWFLAKE with schemas ACCOUNT_USAGE and ORGANIZATION_USAGE.

The clock is frozen (see harness.FROZEN_NOW): with the default 30-day lookback and 6-hour lag the
window is 2026-10-31 00:00 UTC up to, not including, 2026-11-30 00:00 UTC.

The demo account, by warehouse (credits are totals over the 30-day window):

  ETL_WH        Large, auto-suspend 600, legacy STANDARD_GEN_2. compute 600, queries 420, idle 180.
                Spills to local disk. AI-function queries ran here.
  BI_WH         Medium, auto-suspend off, Gen1. compute 360, queries 150, idle 210. 300 light queries.
  DEV_WH        Medium, auto-suspend 600, generation not reported. compute 240, queries 195, idle 45.
  REPORTING_WH  Large, auto-suspend 60, Gen2, clusters 1 to 3. compute 480, queries 420, idle 60.
  API_WH        X-Small, auto-suspend 60. compute 60, queries 36, idle 24. 60 resumes.
  LOADER_WH     not returned by SHOW WAREHOUSES. compute 90, queries 45, idle 45.
  SERVE_WH      Medium, clusters 2 to 4. compute 720, queries 648. 30 of 40 load intervals are low.
  STREAM_WH     Small, clusters 3 to 3 (Maximized). compute 270, queries 243. 5 of 20 intervals are low.
  TINY_WH       X-Small. compute 0.6, idle 0.3 (below the 1 credit floor).
  QAS_WH        Medium, query acceleration on. compute 60, queries 57. Remote spill only.
  ADHOC_WH      Medium. compute 30, queries 27. Only 50 queries.
  ML_WH         Snowpark-optimized Large. compute 150, queries 120.
  ADAPT_WH      Adaptive. compute 100, attribution NULL.
  LIVE_WH       Interactive, auto-suspend 86400. compute 72, queries 36.

Storage (sizes in GB = 1024^3 bytes; "used" means it appears in ACCESS_HISTORY since 2026-09-01):

  SHOP.ARCHIVE.ORDERS_2019      active 2048, Fail-safe 512. Last read 2026-07-01: unused.
  SHOP.STAGING.STG_LEGACY_LOAD  active 1024, Time Travel 1024, Fail-safe 1024, retention 10. Never read: unused.
  SHOP.CORE.CUSTOMER_DIM        active 512, Time Travel 3072, Fail-safe 700, retention 30. Used.
  SHOP.CORE.CLICK_ROLLUP        active 256, Time Travel 256, Fail-safe 1792, retention 1. Written, never read.
  SHOP.STAGING.STG_ORDERS       active 1024, Time Travel 100, Fail-safe 768, retention 1. Used.
  SHOP.RAW.EVENTS               active 4096, read through a view. Quiet everywhere.
  SHOP.RAW.NEW_LANDING          created 2026-10-20 (too new). SHOP.RAW.TINY_LOOKUP 0.2 GB (too small).
  SHOP.RAW.NAME_MATCHED         used, but ACCESS_HISTORY only has its name (objectId -1).
  SHOP.STAGING.TMP_SCRATCH      already transient. SHOP.STAGING.STG_SMALL: 0.2 GB of Fail-safe.
  SHOP.RAW.OLD_DROPPED (dropped), SNOWFLAKE.TELEMETRY.EVENTS, USER$ANALYST_ONE.PUBLIC.NOTEBOOK_SCRATCH,
  SHOP.LAKE.ICE_EVENTS (Iceberg): large and unread, and left out on purpose.

Access. The session runs as user VW_SELFCHECK_SVC with role VW_SELFCHECK_READER (both left out).

  ACCOUNTADMIN   ADMIN_ONE, ADMIN_TWO (default role, no MFA), SVC_LOADER (service user), and
                 DATA_ENG_ONE through PLATFORM_ADMIN: 4 users.
  ANALYST        ANALYST_ONE, ANALYST_TWO (no MFA), FORMER_CONTRACTOR (last login 2026-05-02), NEW_HIRE,
                 SSO_ONLY_USER, ONCALL_ANALYST (MFA bypass), DISABLED_USER (disabled). Inherits SALES_READ.
  STORE_REPORTS  STORE_MGR_01 .. STORE_MGR_12. Inherits SALES_READ.
  FINANCE_READER FORMER_CONTRACTOR, ANALYST_ONE (neither used it). Inherits PII_READ.
  ENGINEER       DATA_ENG_ONE. Owns the SHOP tables. Granted to SYSADMIN, which is granted to ACCOUNTADMIN.
  Sensitive      SHOP.CORE.CUSTOMERS (tags + masking; SELECT to SALES_READ: 22 users),
                 SHOP.FINANCE.PAYROLL (tag; SELECT to PUBLIC), SHOP.FINANCE.BANK_ACCOUNTS (masking; 6 users).
  Credentials    SVC_DBT key pair DBT_KEY_OLD unused since 2026-03-10; DATA_ENG_ONE token CI_TOKEN expired
                 2026-10-01; SVC_LEGACY_BI password set 2024-02-01.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import duckdb

import schema

COMPANY = "Acme Outfitters"
ACCOUNT = {"locator": "DEMO1234", "name": "ACME_PROD", "organization": "ACMEOUTFITTERS",
           "role": "VW_SELFCHECK_READER", "region": "AWS_US_WEST_2"}
SESSION_USER = "VW_SELFCHECK_SVC"       # CURRENT_USER() of the session: the tool's own service user
GIB = 1024 ** 3
TIB = 1024 ** 4

WIN_START = date(2026, 10, 31)
WIN_DAYS = 30
DAYS = [WIN_START + timedelta(days=i) for i in range(WIN_DAYS)]       # 2026-10-31 .. 2026-11-29
BEFORE_WINDOW = date(2026, 10, 15)
AFTER_WINDOW = date(2026, 11, 30)       # the frozen "today": incomplete, so outside the window


def ts(d: date, hour: int = 12, minute: int = 0) -> str:
    return datetime(d.year, d.month, d.day, hour, minute).strftime("%Y-%m-%d %H:%M:%S")


# name: (id, compute per day, query-attributed per day, cloud services per day)
WAREHOUSES = {
    "ETL_WH": (101, 20.0, 14.0, 0.8),
    "REPORTING_WH": (102, 16.0, 14.0, 0.0),
    "DEV_WH": (103, 8.0, 6.5, 0.0),
    "BI_WH": (104, 12.0, 5.0, 0.6),
    "API_WH": (105, 2.0, 1.2, 0.5),
    "LOADER_WH": (106, 3.0, 1.5, 0.0),
    "SERVE_WH": (107, 24.0, 21.6, 0.0),
    "STREAM_WH": (108, 9.0, 8.1, 0.0),
    "TINY_WH": (109, 0.02, 0.01, 0.0),
    "QAS_WH": (110, 2.0, 1.9, 0.0),
    "ADHOC_WH": (111, 1.0, 0.9, 0.0),
    "ML_WH": (112, 5.0, 4.0, 0.0),
    "ADAPT_WH": (113, None, None, 0.0),      # filled below: compute 100 / 30 a day, attribution NULL
    "LIVE_WH": (114, 2.4, 1.2, 0.0),
}

# SHOW WAREHOUSES rows (LOADER_WH is deliberately missing: the role cannot see it)
SHOW_ROWS = [
    # name, type, size, min, max, auto_suspend, policy, resource_constraint, generation, qas
    ("ETL_WH", "STANDARD", "Large", 1, 1, 600, "STANDARD", "STANDARD_GEN_2", None, "false"),
    ("REPORTING_WH", "STANDARD", "Large", 1, 3, 60, "STANDARD", None, "2", "false"),
    ("DEV_WH", "STANDARD", "Medium", 1, 1, 600, "STANDARD", None, None, "false"),
    ("BI_WH", "STANDARD", "Medium", 1, 1, None, "STANDARD", None, "1", "false"),
    ("API_WH", "STANDARD", "X-Small", 1, 1, 60, "STANDARD", None, "1", "false"),
    ("SERVE_WH", "STANDARD", "Medium", 2, 4, 60, "ECONOMY", None, "1", "false"),
    ("STREAM_WH", "STANDARD", "Small", 3, 3, 60, "STANDARD", None, "1", "false"),
    ("TINY_WH", "STANDARD", "X-Small", 1, 1, 60, "STANDARD", None, "1", "false"),
    ("QAS_WH", "STANDARD", "Medium", 1, 1, 60, "STANDARD", None, "1", "true"),
    ("ADHOC_WH", "STANDARD", "Medium", 1, 1, 60, "STANDARD", None, "1", "false"),
    ("ML_WH", "SNOWPARK-OPTIMIZED", "Large", 1, 1, 60, "STANDARD", "MEMORY_16X", None, "false"),
    ("ADAPT_WH", "ADAPTIVE", None, 1, 1, None, None, None, None, "false"),
    ("LIVE_WH", "INTERACTIVE", "X-Small", 1, 1, 86400, "STANDARD", None, None, "false"),
]


def _show_dicts(rows) -> list[dict]:
    out = []
    for name, typ, size, mn, mx, susp, policy, rc, gen, qas in rows:
        out.append({"name": name, "state": "SUSPENDED", "type": typ, "size": size, "min_cluster_count": mn,
                    "max_cluster_count": mx, "auto_suspend": susp, "auto_resume": "true", "owner": "SYSADMIN",
                    "enable_query_acceleration": qas, "query_acceleration_max_scale_factor": 8 if qas == "true" else 0,
                    "scaling_policy": policy, "owner_role_type": "ROLE", "resource_constraint": rc, "generation": gen})
    return out


def _metering(warehouses: dict) -> list[dict]:
    rows = []
    for name, (wid, compute, queries, cs) in warehouses.items():
        if name == "ADAPT_WH":
            compute, queries = round(100 / 30, 9), None
        for d in DAYS:
            rows.append({"START_TIME": ts(d), "END_TIME": ts(d, 13), "WAREHOUSE_ID": wid, "WAREHOUSE_NAME": name,
                         "CREDITS_USED": compute + cs, "CREDITS_USED_COMPUTE": compute,
                         "CREDITS_USED_CLOUD_SERVICES": cs, "CREDITS_ATTRIBUTED_COMPUTE_QUERIES": queries})
    return rows


def _queries(name: str, wid: int, size: str, n: int, exec_ms: int, local_spill: int = 0, remote_spill: int = 0,
             queued_ms: int = 0, qtype: str = "SELECT", cs: float = 0.0, prefix: str = "q") -> list[dict]:
    rows = []
    for i in range(n):
        d = DAYS[i % WIN_DAYS]
        rows.append({"QUERY_ID": f"{prefix}-{name.lower()}-{i:04d}", "QUERY_TYPE": qtype, "USER_NAME": "SVC_DBT",
                     "ROLE_NAME": "TRANSFORMER", "WAREHOUSE_ID": wid, "WAREHOUSE_NAME": name, "WAREHOUSE_SIZE": size,
                     "WAREHOUSE_TYPE": "STANDARD", "EXECUTION_STATUS": "SUCCESS", "START_TIME": ts(d, 9, i % 60),
                     "END_TIME": ts(d, 9, i % 60), "EXECUTION_TIME": exec_ms, "TOTAL_ELAPSED_TIME": exec_ms + 50,
                     "BYTES_SPILLED_TO_LOCAL_STORAGE": local_spill, "BYTES_SPILLED_TO_REMOTE_STORAGE": remote_spill,
                     "QUEUED_OVERLOAD_TIME": queued_ms, "CREDITS_USED_CLOUD_SERVICES": cs})
    return rows


def _load(name: str, wid: int, values: list[tuple[float, float]]) -> list[dict]:
    rows = []
    for i, (running, queued) in enumerate(values):
        d = DAYS[i % WIN_DAYS]
        rows.append({"START_TIME": ts(d, 10, 5 * (i // WIN_DAYS)), "END_TIME": ts(d, 10, 5 * (i // WIN_DAYS) + 5),
                     "WAREHOUSE_ID": wid, "WAREHOUSE_NAME": name, "AVG_RUNNING": running, "AVG_QUEUED_LOAD": queued,
                     "AVG_QUEUED_PROVISIONING": 0, "AVG_BLOCKED": 0})
    return rows


AI_QUERIES = [
    # query id, warehouse, size, user id, function, model, AI credits, attributed warehouse credits
    ("q-ai-01", "ETL_WH", "Large", "201", "AI_COMPLETE", "llama3.1-70b", 12.0, 2.0),
    ("q-ai-02", "ETL_WH", "Large", "201", "AI_COMPLETE", "llama3.1-70b", 8.0, 2.0),
    ("q-ai-03", "ETL_WH", "Large", "201", "AI_COMPLETE", "llama3.1-70b", 5.0, 2.0),
    ("q-ai-04", "REPORTING_WH", "Large", "202", "AI_CLASSIFY", "mistral-large2", 6.0, 1.5),
    ("q-ai-05", "REPORTING_WH", "Large", "202", "AI_CLASSIFY", "mistral-large2", 4.0, 1.5),
    ("q-ai-06", "DEV_WH", "Medium", "203", "AI_EMBED", "snowflake-arctic-embed-m", 2.5, 0.4),
]
USER_NAMES = {"201": "ANALYST_ONE", "202": "ANALYST_TWO"}      # 203 is deliberately not in USERS


def demo_rows() -> dict[str, list[dict]]:
    """The demo account: every check has something to say here."""
    wh = WAREHOUSES
    v: dict[str, list[dict]] = {name: [] for name in schema.VIEWS}
    AU = "ACCOUNT_USAGE."

    met = _metering(wh)
    # rows that must be ignored: before the window, on the incomplete last day, and the pseudo-warehouse
    met.append({"START_TIME": ts(BEFORE_WINDOW), "END_TIME": ts(BEFORE_WINDOW, 13), "WAREHOUSE_ID": 101,
                "WAREHOUSE_NAME": "ETL_WH", "CREDITS_USED": 500, "CREDITS_USED_COMPUTE": 500,
                "CREDITS_USED_CLOUD_SERVICES": 0, "CREDITS_ATTRIBUTED_COMPUTE_QUERIES": 0})
    met.append({"START_TIME": ts(AFTER_WINDOW, 3), "END_TIME": ts(AFTER_WINDOW, 4), "WAREHOUSE_ID": 104,
                "WAREHOUSE_NAME": "BI_WH", "CREDITS_USED": 400, "CREDITS_USED_COMPUTE": 400,
                "CREDITS_USED_CLOUD_SERVICES": 0, "CREDITS_ATTRIBUTED_COMPUTE_QUERIES": 0})
    met.append({"START_TIME": ts(DAYS[3]), "END_TIME": ts(DAYS[3], 13), "WAREHOUSE_ID": 0,
                "WAREHOUSE_NAME": "CLOUD_SERVICES_ONLY", "CREDITS_USED": 9, "CREDITS_USED_COMPUTE": 0,
                "CREDITS_USED_CLOUD_SERVICES": 9, "CREDITS_ATTRIBUTED_COMPUTE_QUERIES": None})
    v[AU + "WAREHOUSE_METERING_HISTORY"] = met

    q = []
    q += _queries("BI_WH", 104, "Medium", 300, 800)
    q += _queries("DEV_WH", 103, "Medium", 250, 1200)
    q += _queries("REPORTING_WH", 102, "Large", 400, 2000)
    q += _queries("ETL_WH", 101, "Large", 220, 45000, local_spill=5_000_000)
    q += _queries("SERVE_WH", 107, "Medium", 500, 900, queued_ms=200)
    q += _queries("QAS_WH", 110, "Medium", 210, 1000, remote_spill=1000)
    q += _queries("ADHOC_WH", 111, "Medium", 50, 700)
    # cloud services by query type (API_WH is X-Small, so these never matter for sizing)
    q += _queries("API_WH", 105, "X-Small", 4, 100, qtype="SHOW", cs=1.5, prefix="cs1")
    q += _queries("API_WH", 105, "X-Small", 3, 100, qtype="SELECT", cs=1.5, prefix="cs2")
    q += _queries("API_WH", 105, "X-Small", 2, 100, qtype="DESCRIBE", cs=0.6, prefix="cs3")
    q += _queries("API_WH", 105, "X-Small", 1, 100, qtype="INSERT", cs=0.3, prefix="cs4")
    for qid, whn, size, _uid, _fn, _model, _cr, _wc in AI_QUERIES:
        q.append({"QUERY_ID": qid, "QUERY_TYPE": "SELECT", "USER_NAME": "ANALYST_ONE", "WAREHOUSE_ID": wh[whn][0],
                  "WAREHOUSE_NAME": whn, "WAREHOUSE_SIZE": size, "WAREHOUSE_TYPE": "STANDARD",
                  "EXECUTION_STATUS": "SUCCESS", "START_TIME": ts(DAYS[10], 15), "END_TIME": ts(DAYS[10], 16),
                  "EXECUTION_TIME": 60000, "BYTES_SPILLED_TO_LOCAL_STORAGE": 5_000_000 if whn == "ETL_WH" else 0,
                  "BYTES_SPILLED_TO_REMOTE_STORAGE": 0, "QUEUED_OVERLOAD_TIME": 0, "CREDITS_USED_CLOUD_SERVICES": 0})
    v[AU + "QUERY_HISTORY"] = q

    load = []
    load += _load("BI_WH", 104, [(0.3, 0)] * 10)
    load += _load("DEV_WH", 103, [(0.5, 0)] * 10)
    load += _load("REPORTING_WH", 102, [(0.4, 0)] * 10)
    load += _load("ETL_WH", 101, [(2.5, 0)] * 10)
    load += _load("SERVE_WH", 107, [(0.5, 0)] * 30 + [(3.0, 0.5)] * 10)
    load += _load("STREAM_WH", 108, [(0.5, 0)] * 5 + [(2.0, 0)] * 15)
    load += _load("QAS_WH", 110, [(0.2, 0)] * 10)
    load += _load("ADHOC_WH", 111, [(0.1, 0)] * 10)
    v[AU + "WAREHOUSE_LOAD_HISTORY"] = load

    ev = []
    for d in DAYS:
        for hour in (8, 14):
            for state in ("STARTED", "COMPLETED"):
                ev.append({"TIMESTAMP": ts(d, hour), "WAREHOUSE_ID": 105, "WAREHOUSE_NAME": "API_WH",
                           "EVENT_NAME": "RESUME_WAREHOUSE", "EVENT_REASON": "WAREHOUSE_AUTORESUME",
                           "EVENT_STATE": state})
            ev.append({"TIMESTAMP": ts(d, hour, 5), "WAREHOUSE_ID": 105, "WAREHOUSE_NAME": "API_WH",
                       "EVENT_NAME": "SUSPEND_WAREHOUSE", "EVENT_REASON": "WAREHOUSE_AUTOSUSPEND",
                       "EVENT_STATE": "STARTED"})
    v[AU + "WAREHOUSE_EVENTS_HISTORY"] = ev

    # daily billing: warehouse compute 110 a day, so the cloud services allowance is 11 a day
    daily = []
    over_days = {DAYS[3], DAYS[10], DAYS[17]}
    for d in DAYS:
        used = 16.0 if d in over_days else 5.0
        adj = -11.0 if d in over_days else -5.0
        daily.append({"SERVICE_TYPE": "WAREHOUSE_METERING", "USAGE_DATE": d.isoformat(), "CREDITS_USED_COMPUTE": 110,
                      "CREDITS_USED_CLOUD_SERVICES": used, "CREDITS_USED": 110 + used,
                      "CREDITS_ADJUSTMENT_CLOUD_SERVICES": adj, "CREDITS_BILLED": 110 + used + adj})
    daily.append({"SERVICE_TYPE": "WAREHOUSE_METERING", "USAGE_DATE": BEFORE_WINDOW.isoformat(),
                  "CREDITS_USED_COMPUTE": 110, "CREDITS_USED_CLOUD_SERVICES": 80, "CREDITS_USED": 190,
                  "CREDITS_ADJUSTMENT_CLOUD_SERVICES": -11, "CREDITS_BILLED": 179})
    ai_billing = {"AI_FUNCTIONS": 40.5, "CORTEX_AGENTS": 7.5, "SNOWFLAKE_COWORK": 2.0, "SNOWFLAKE_COCO": 8.0,
                  "CORTEX_SEARCH": 6.0, "AI_SERVICES": 10.0, "AI_INFERENCE": 11.0, "CORTEX_AI_GUARDRAILS": 0.5,
                  "CORTEX_NEW_THING": 1.0}
    for st, credits in ai_billing.items():
        daily.append({"SERVICE_TYPE": st, "USAGE_DATE": DAYS[10].isoformat(), "CREDITS_USED_COMPUTE": credits,
                      "CREDITS_USED_CLOUD_SERVICES": 0, "CREDITS_USED": credits,
                      "CREDITS_ADJUSTMENT_CLOUD_SERVICES": 0, "CREDITS_BILLED": credits})
    daily.append({"SERVICE_TYPE": "PIPE", "USAGE_DATE": DAYS[10].isoformat(), "CREDITS_USED_COMPUTE": 4,
                  "CREDITS_USED_CLOUD_SERVICES": 0, "CREDITS_USED": 4, "CREDITS_ADJUSTMENT_CLOUD_SERVICES": 0,
                  "CREDITS_BILLED": 4})
    v[AU + "METERING_DAILY_HISTORY"] = daily

    # USERS, grants, tables, tags and credentials: see add_demo_storage_and_access (called at the end)

    # ---------------------------------------------------------------- AI
    day = DAYS[10]
    aif, qah = [], []
    for qid, whn, _size, uid, fn, model, credits, wh_credits in AI_QUERIES:
        aif.append({"START_TIME": ts(day, 15), "END_TIME": ts(day, 16), "FUNCTION_NAME": fn, "MODEL_NAME": model,
                    "QUERY_ID": qid, "WAREHOUSE_ID": wh[whn][0], "USER_ID": uid, "CREDITS": credits,
                    "IS_COMPLETED": True})
        qah.append({"QUERY_ID": qid, "WAREHOUSE_ID": wh[whn][0], "WAREHOUSE_NAME": whn,
                    "USER_NAME": USER_NAMES.get(uid, "SVC_DBT"), "START_TIME": ts(day, 15), "END_TIME": ts(day, 16),
                    "CREDITS_ATTRIBUTED_COMPUTE": wh_credits})
    # embedding done for a Cortex Search service: also reported by the search daily view
    aif.append({"START_TIME": ts(day, 2), "END_TIME": ts(day, 3), "FUNCTION_NAME": "AI_EMBED",
                "MODEL_NAME": "snowflake-arctic-embed-m", "QUERY_ID": None, "WAREHOUSE_ID": None, "USER_ID": None,
                "CREDITS": 3.0, "IS_COMPLETED": True})
    aif.append({"START_TIME": ts(BEFORE_WINDOW, 15), "END_TIME": ts(BEFORE_WINDOW, 16), "FUNCTION_NAME": "AI_COMPLETE",
                "MODEL_NAME": "llama3.1-70b", "QUERY_ID": "q-ai-old", "WAREHOUSE_ID": 101, "USER_ID": "201",
                "CREDITS": 99.0, "IS_COMPLETED": True})
    v[AU + "CORTEX_AI_FUNCTIONS_USAGE_HISTORY"] = aif
    # an ordinary query with attribution but no AI call: must not be counted
    qah.append({"QUERY_ID": "q-bi_wh-0001", "WAREHOUSE_ID": 104, "WAREHOUSE_NAME": "BI_WH", "USER_NAME": "SVC_DBT",
                "START_TIME": ts(day, 9), "END_TIME": ts(day, 9, 1), "CREDITS_ATTRIBUTED_COMPUTE": 7.0})
    v[AU + "QUERY_ATTRIBUTION_HISTORY"] = qah

    v[AU + "CORTEX_AGENT_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 11), "END_TIME": ts(day, 11, 1), "USER_ID": 201, "USER_NAME": "ANALYST_ONE",
         "REQUEST_ID": "ag-1", "AGENT_NAME": "SALES_HELPER", "TOKEN_CREDITS": 4.0, "TOKENS": 400000},
        {"START_TIME": ts(DAYS[20], 11), "END_TIME": ts(DAYS[20], 11, 1), "USER_ID": 201, "USER_NAME": "ANALYST_ONE",
         "REQUEST_ID": "ag-2", "AGENT_NAME": "SALES_HELPER", "TOKEN_CREDITS": 3.5, "TOKENS": 350000},
    ]
    v[AU + "SNOWFLAKE_COWORK_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 12), "END_TIME": ts(day, 12, 1), "USER_ID": 202, "USER_NAME": "ANALYST_TWO",
         "REQUEST_ID": "cw-1", "SNOWFLAKE_COWORK_NAME": "FINANCE_DESK", "TOKEN_CREDITS": 2.0, "TOKENS": 200000},
    ]
    coco = [("cli", "DATA_ENG_ONE", 6.0), ("snowsight", "ANALYST_ONE", 1.5), ("desktop", "DATA_ENG_ONE", 0.5)]
    v[AU + "SNOWFLAKE_COCO_USAGE_HISTORY"] = [
        {"USER_ID": 204, "USER_NAME": user, "REQUEST_ID": f"coco-{i}", "USAGE_TIME": ts(day, 13), "INTERFACE": iface,
         "TOKEN_CREDITS": credits, "TOKENS": int(credits * 100000)} for i, (iface, user, credits) in enumerate(coco)]
    for iface, user, credits in coco:
        v[AU + f"CORTEX_CODE_{iface.upper()}_USAGE_HISTORY"] = [
            {"USER_ID": 204, "USER_NAME": user, "REQUEST_ID": f"code-{iface}", "USAGE_TIME": ts(day, 13),
             "TOKEN_CREDITS": credits, "TOKENS": int(credits * 100000)}]
    v[AU + "AI_GATEWAY_USAGE_HISTORY"] = [
        {"REQUEST_ID": "gw-1", "GATEWAY_NAME": "MAIN_GW", "GATEWAY_ID": "gw", "USER_ID": "201",
         "SERVICE_TYPE": "AI_INFERENCE", "CREDITS": 5.0, "START_TIME": ts(day, 14)},
        {"REQUEST_ID": "gw-2", "GATEWAY_NAME": "MAIN_GW", "GATEWAY_ID": "gw", "USER_ID": "201",
         "SERVICE_TYPE": "AI_INFERENCE", "CREDITS": 4.0, "START_TIME": ts(BEFORE_WINDOW, 14)},
    ]
    v[AU + "CORTEX_ANALYST_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 9), "END_TIME": ts(day, 10), "REQUEST_COUNT": 100, "CREDITS": 6.7,
         "USERNAME": "ANALYST_TWO"}]
    v[AU + "CORTEX_FINE_TUNING_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 4), "END_TIME": ts(day, 5), "MODEL_NAME": "mistral-7b", "TOKEN_CREDITS": 3.3,
         "TOKENS": 1500000}]
    v[AU + "CORTEX_SEARCH_DAILY_USAGE_HISTORY"] = [
        {"USAGE_DATE": ts(day, 0), "DATABASE_NAME": "SHOP", "SCHEMA_NAME": "SEARCH", "SERVICE_NAME": "PRODUCT_SEARCH",
         "SERVICE_ID": 1, "CONSUMPTION_TYPE": ctype, "CREDITS": credits, "MODEL_NAME": model}
        for ctype, credits, model in (("SERVING", 5.0, None), ("EMBED_TEXT_TOKENS", 3.0, "snowflake-arctic-embed-m"),
                                      ("BATCH", 1.0, None))]
    v[AU + "CORTEX_AI_GUARDRAILS_USAGE_HISTORY"] = [
        {"USER_ID": 201, "USER_NAME": "ANALYST_ONE", "REQUEST_ID": "gr-1", "AGENTIC_SOURCE": "CORTEX_AGENT",
         "USAGE_TIME": ts(day, 11), "TOKEN_CREDITS": 0.5, "TOKENS": 50000, "GUARDRAILS_SIGNAL": False}]
    v[AU + "CORTEX_REST_API_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 16), "END_TIME": ts(day, 16, 1), "REQUEST_ID": "rest-1", "MODEL_NAME": "llama3.1-70b",
         "TOKENS": 1200000, "USER_ID": "201", "INFERENCE_REGION": "global"}]
    # retiring views: AISQL repeats the AI functions view (it has no AI_EXTRACT, hence 37.5 not 40.5)
    v[AU + "CORTEX_AISQL_USAGE_HISTORY"] = [
        {"USAGE_TIME": ts(day, 16), "MODEL_NAME": "llama3.1-70b", "FUNCTION_NAME": "AI_COMPLETE",
         "TOKEN_CREDITS": 25.0, "TOKENS": 2500000, "QUERY_ID": "q-ai-01", "USER_ID": "201", "WAREHOUSE_ID": "101"},
        {"USAGE_TIME": ts(day, 16), "MODEL_NAME": "mistral-large2", "FUNCTION_NAME": "AI_CLASSIFY",
         "TOKEN_CREDITS": 10.0, "TOKENS": 1000000, "QUERY_ID": "q-ai-04", "USER_ID": "202", "WAREHOUSE_ID": "102"},
        {"USAGE_TIME": ts(day, 16), "MODEL_NAME": "snowflake-arctic-embed-m", "FUNCTION_NAME": "AI_EMBED",
         "TOKEN_CREDITS": 2.5, "TOKENS": 250000, "QUERY_ID": "q-ai-06", "USER_ID": "203", "WAREHOUSE_ID": "103"},
        # before the 2026-01-05 cut-over: only reachable with a long lookback
        {"USAGE_TIME": "2025-12-28 10:00:00", "MODEL_NAME": "llama3.1-70b", "FUNCTION_NAME": "COMPLETE",
         "TOKEN_CREDITS": 7.0, "TOKENS": 700000, "QUERY_ID": "q-ai-2025", "USER_ID": "201", "WAREHOUSE_ID": "101"},
    ]
    v[AU + "CORTEX_FUNCTIONS_USAGE_HISTORY"] = [
        {"START_TIME": "2025-11-10 10:00:00", "END_TIME": "2025-11-10 11:00:00", "FUNCTION_NAME": "COMPLETE",
         "MODEL_NAME": "llama3.1-70b", "WAREHOUSE_ID": 101, "TOKENS": 5000000, "TOKEN_CREDITS": 50.0}]
    v[AU + "CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY"] = [
        {"FUNCTION_NAME": "COMPLETE", "MODEL_NAME": "llama3.1-70b", "QUERY_ID": "q-old-1", "TOKENS": 5000000,
         "TOKEN_CREDITS": 50.0, "WAREHOUSE_ID": "101"}]
    v[AU + "CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY"] = [
        {"QUERY_ID": "q-doc-1", "CREDITS_USED": 2.0, "START_TIME": ts(day, 6), "END_TIME": ts(day, 7),
         "FUNCTION_NAME": "AI_EXTRACT", "MODEL_NAME": "arctic-extract", "OPERATION_NAME": "inference",
         "PAGE_COUNT": 400, "DOCUMENT_COUNT": 40}]
    v[AU + "CORTEX_SEARCH_SERVING_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 0), "END_TIME": ts(day, 1), "DATABASE_NAME": "SHOP", "SCHEMA_NAME": "SEARCH",
         "SERVICE_NAME": "PRODUCT_SEARCH", "SERVICE_ID": 1, "CREDITS": 5.0}]
    v[AU + "CORTEX_SEARCH_BATCH_QUERY_USAGE_HISTORY"] = [
        {"START_TIME": ts(day, 5), "END_TIME": ts(day, 6), "QUERY_ID": "q-batch-1", "SERVICE_NAME": "PRODUCT_SEARCH",
         "SERVICE_ID": 1, "CONSUMPTION_TYPE": "BATCH_SERVING", "CREDITS_USED": 0.8},
        {"START_TIME": ts(day, 5), "END_TIME": ts(day, 6), "QUERY_ID": "q-batch-1", "SERVICE_NAME": "PRODUCT_SEARCH",
         "SERVICE_ID": 1, "CONSUMPTION_TYPE": "BATCH_EMBED_TEXT_TOKENS", "CREDITS_USED": 0.2,
         "MODEL_NAME": "snowflake-arctic-embed-m", "TOKENS": 20000}]
    v[AU + "USER_AI_USAGE_HISTORY"] = [
        {"USAGE_HOUR": ts(day, 15), "USER_ID": uid, "USER_NAME": user, "SERVICE_TYPE": st, "ENTITY_TYPE": et,
         "CREDITS": credits}
        for uid, user, st, et, credits in (
            (201, "ANALYST_ONE", "AI_FUNCTIONS", "AI FUNCTION", 25.0), (202, "ANALYST_TWO", "AI_FUNCTIONS", "AI FUNCTION", 10.0),
            (201, "ANALYST_ONE", "CORTEX_AGENTS", "CORTEX AGENT", 7.5), (202, "ANALYST_TWO", "SNOWFLAKE_COWORK", "SNOWFLAKE INTELLIGENCE", 2.0),
            (204, "DATA_ENG_ONE", "SNOWFLAKE_COCO", "CORTEX CODE", 8.0))]
    add_demo_storage_and_access(v)
    return v


def clean_rows() -> dict[str, list[dict]]:
    """A tidy account: short auto-suspend, little idle, single clusters, Gen1, no AI use, nothing billed
    above the cloud services allowance. No check should have anything to say."""
    v: dict[str, list[dict]] = {name: [] for name in schema.VIEWS}
    AU = "ACCOUNT_USAGE."
    wh = {"ETL_WH": (101, 20.0, 18.0, 0.5), "BI_WH": (104, 6.0, 5.4, 0.2), "API_WH": (105, 2.0, 1.9, 0.1)}
    v[AU + "WAREHOUSE_METERING_HISTORY"] = _metering(wh)
    v[AU + "QUERY_HISTORY"] = (_queries("ETL_WH", 101, "Large", 220, 45000, local_spill=5_000_000)
                               + _queries("BI_WH", 104, "Small", 300, 800))
    v[AU + "WAREHOUSE_LOAD_HISTORY"] = _load("ETL_WH", 101, [(2.5, 0)] * 10) + _load("BI_WH", 104, [(0.3, 0)] * 10)
    v[AU + "METERING_DAILY_HISTORY"] = [
        {"SERVICE_TYPE": "WAREHOUSE_METERING", "USAGE_DATE": d.isoformat(), "CREDITS_USED_COMPUTE": 28,
         "CREDITS_USED_CLOUD_SERVICES": 0.8, "CREDITS_USED": 28.8, "CREDITS_ADJUSTMENT_CLOUD_SERVICES": -0.8,
         "CREDITS_BILLED": 28} for d in DAYS]
    add_clean_storage_and_access(v)
    return v


CLEAN_SHOW_ROWS = [
    ("ETL_WH", "STANDARD", "Large", 1, 1, 60, "STANDARD", None, "1", "false"),
    ("BI_WH", "STANDARD", "Small", 1, 1, 120, "STANDARD", None, "1", "false"),
    ("API_WH", "STANDARD", "X-Small", 1, 1, 60, "STANDARD", None, "1", "false"),
]

# ====================================================================== storage and access fixtures
def stamp(text: str | None, hour: int = 9) -> str | None:
    """'2026-05-02' -> '2026-05-02 09:00:00' (None stays None)."""
    return None if text is None else f"{text} {hour:02d}:00:00"


def _table(tid: int, db: str, sch: str, name: str, created: str, active_gb: float, tt_gb: float = 0, fs_gb: float = 0,
           transient: str = "NO", retention: int = 1, dropped: str | None = None, iceberg: str = "NO",
           clone_gb: float = 0) -> tuple[dict, dict]:
    """One table as its TABLE_STORAGE_METRICS row and its TABLES row."""
    tsm = {"ID": tid, "TABLE_NAME": name, "TABLE_SCHEMA": sch, "TABLE_CATALOG": db, "CLONE_GROUP_ID": tid,
           "IS_TRANSIENT": transient, "ACTIVE_BYTES": int(active_gb * GIB), "TIME_TRAVEL_BYTES": int(tt_gb * GIB),
           "FAILSAFE_BYTES": int(fs_gb * GIB), "RETAINED_FOR_CLONE_BYTES": int(clone_gb * GIB),
           "DELETED": dropped is not None, "TABLE_CREATED": stamp(created), "TABLE_DROPPED": stamp(dropped)}
    tab = {"TABLE_ID": tid, "TABLE_NAME": name, "TABLE_SCHEMA": sch, "TABLE_CATALOG": db, "TABLE_OWNER": "ENGINEER",
           "TABLE_TYPE": "BASE TABLE", "IS_TRANSIENT": transient, "BYTES": int(active_gb * GIB),
           "RETENTION_TIME": retention, "CREATED": stamp(created), "DELETED": stamp(dropped), "IS_ICEBERG": iceberg,
           "IS_DYNAMIC": "NO", "IS_HYBRID": "NO"}
    return tsm, tab


def _objects(*items) -> str:
    """ACCESS_HISTORY object array as JSON text: (domain, object id, full name) triples."""
    return json.dumps([{"objectDomain": dom, "objectId": oid, "objectName": name} for dom, oid, name in items])


def _access(qid: str, when: str, user: str, base=(), direct=None, modified=()) -> dict:
    return {"QUERY_ID": qid, "QUERY_START_TIME": stamp(when, 11), "USER_NAME": user,
            "BASE_OBJECTS_ACCESSED": _objects(*base) if base is not None else None,
            "DIRECT_OBJECTS_ACCESSED": _objects(*(base if direct is None else direct)) if base is not None else None,
            "OBJECTS_MODIFIED": _objects(*modified) if modified is not None else None}


def _user(uid: int, name: str, typ: str | None = "PERSON", created: str = "2024-03-01",
          last_login: str | None = "2026-11-28", has_password: bool | None = True, has_mfa: bool | None = True,
          has_key: bool = False, has_pat: bool = False, disabled: str | None = "false", default_role: str | None = None,
          pwd_set: str | None = "2026-06-01", deleted: str | None = None, bypass_until: str | None = None) -> dict:
    return {"USER_ID": uid, "NAME": name, "LOGIN_NAME": name, "TYPE": typ, "CREATED_ON": stamp(created),
            "DELETED_ON": stamp(deleted), "LAST_SUCCESS_LOGIN": stamp(last_login), "HAS_PASSWORD": has_password,
            "HAS_MFA": has_mfa, "HAS_RSA_PUBLIC_KEY": has_key, "HAS_PAT": has_pat, "DISABLED": disabled,
            "DEFAULT_ROLE": default_role, "PASSWORD_LAST_SET_TIME": stamp(pwd_set) if has_password else None,
            "DEFAULT_SECONDARY_ROLE": "ALL", "BYPASS_MFA_UNTIL": stamp(bypass_until), "OWNER": "USERADMIN"}


def _service(uid: int, name: str, created: str, last_login: str | None, default_role: str | None, typ: str = "SERVICE") -> dict:
    # columns that do not apply to a service user are NULL in the real view, not FALSE
    return _user(uid, name, typ, created, last_login, has_password=None, has_mfa=None, has_key=True,
                 default_role=default_role, pwd_set=None)


def _role_to_user(role: str, user: str, created: str, deleted: str | None = None, expires: str | None = None) -> dict:
    return {"CREATED_ON": stamp(created), "DELETED_ON": stamp(deleted), "EXPIRES_ON": stamp(expires), "ROLE": role,
            "GRANTED_TO": "USER", "GRANTEE_NAME": user, "GRANTED_BY": "SECURITYADMIN"}


def _role_to_role(child: str, parent: str, spelling: str = "ROLE", deleted: str | None = None) -> dict:
    """`child` is granted to `parent`. The view documents 'ACCOUNT ROLE'; SHOW GRANTS prints 'ROLE'."""
    return {"CREATED_ON": stamp("2024-01-05"), "PRIVILEGE": "USAGE", "GRANTED_ON": spelling, "NAME": child,
            "GRANTED_TO": spelling, "GRANTEE_NAME": parent, "GRANT_OPTION": False, "GRANTED_BY": "SECURITYADMIN",
            "DELETED_ON": stamp(deleted)}


def _table_grant(privilege: str, db: str, sch: str, table: str, role: str, created: str = "2024-04-01",
                 deleted: str | None = None, grant_option: bool = False, spelling: str = "ROLE") -> dict:
    return {"CREATED_ON": stamp(created), "PRIVILEGE": privilege, "GRANTED_ON": "TABLE", "NAME": table,
            "TABLE_CATALOG": db, "TABLE_SCHEMA": sch, "GRANTED_TO": spelling, "GRANTEE_NAME": role,
            "GRANT_OPTION": grant_option, "GRANTED_BY": "ENGINEER", "DELETED_ON": stamp(deleted)}


def _role_use(user: str, role: str, when: str, n: int = 0) -> dict:
    """One query in QUERY_HISTORY that shows `user` working with `role` as the primary role."""
    return {"QUERY_ID": f"q-role-{user.lower()}-{role.lower()}-{n}", "QUERY_TYPE": "SELECT", "USER_NAME": user,
            "ROLE_NAME": role, "EXECUTION_STATUS": "SUCCESS", "START_TIME": stamp(when, 10), "END_TIME": stamp(when, 10)}


def _credential(cid: int, user: str, name: str, typ: str, status: str, created: str, last_used: str | None,
                expires: str | None = None) -> dict:
    domain = {"KEYPAIR": "KEYPAIR", "PAT": "PROGRAMMATIC_ACCESS_TOKEN", "TOTP": "MFA_METHOD"}[typ]
    return {"CREDENTIAL_ID": cid, "NAME": name, "USER_NAME": user, "TYPE": typ, "DOMAIN": domain, "STATUS": status,
            "CREATED_ON": stamp(created), "LAST_USED_ON": stamp(last_used), "EXPIRATION_DATE": stamp(expires)}


def _storage_usage(storage_tb: float, stage_tb: float, failsafe_tb: float) -> list[dict]:
    return [{"USAGE_DATE": d.isoformat(), "STORAGE_BYTES": int(storage_tb * TIB), "STAGE_BYTES": int(stage_tb * TIB),
             "FAILSAFE_BYTES": int(failsafe_tb * TIB), "HYBRID_TABLE_STORAGE_BYTES": 0} for d in DAYS]


STORE_MANAGERS = [f"STORE_MGR_{i:02d}" for i in range(1, 13)]


def add_demo_storage_and_access(v: dict[str, list[dict]]) -> None:
    """Storage and access rows of the demo account (see the module docstring for who is who)."""
    AU = "ACCOUNT_USAGE."
    T = "Table"

    # ---------------------------------------------------------------- tables
    tables = [
        _table(5001, "SHOP", "ARCHIVE", "ORDERS_2019", "2024-01-10", 2048, 0, 512),
        _table(5002, "SHOP", "RAW", "EVENTS", "2024-02-01", 4096, 100, 200),
        _table(5003, "SHOP", "RAW", "NEW_LANDING", "2026-10-20", 1536),
        _table(5004, "SHOP", "RAW", "TINY_LOOKUP", "2024-02-01", 0.2),
        _table(5005, "SHOP", "CORE", "CUSTOMER_DIM", "2024-02-01", 512, 3072, 700, retention=30),
        _table(5006, "SHOP", "STAGING", "STG_ORDERS", "2024-02-01", 1024, 100, 768),
        _table(5007, "SHOP", "CORE", "CLICK_ROLLUP", "2024-02-01", 256, 256, 1792),
        _table(5008, "SHOP", "STAGING", "TMP_SCRATCH", "2024-02-01", 300, 50, 0, transient="YES"),
        _table(5009, "SHOP", "STAGING", "STG_SMALL", "2024-02-01", 5, 0, 0.2),
        _table(5010, "SHOP", "STAGING", "STG_LEGACY_LOAD", "2023-06-01", 1024, 1024, 1024, retention=10),
        _table(5011, "SHOP", "RAW", "NAME_MATCHED", "2024-02-01", 2048),
        _table(5012, "SHOP", "RAW", "OLD_DROPPED", "2024-02-01", 4096, 0, 4096, dropped="2026-11-20"),
        _table(5013, "SNOWFLAKE", "TELEMETRY", "EVENTS", "2023-01-01", 3072, 0, 3072),
        _table(5014, "USER$ANALYST_ONE", "PUBLIC", "NOTEBOOK_SCRATCH", "2024-02-01", 2048, 0, 2048),
        _table(5015, "SHOP", "LAKE", "ICE_EVENTS", "2024-02-01", 8192, 0, 8192, iceberg="YES"),
        _table(5020, "SHOP", "CORE", "CUSTOMERS", "2024-02-01", 50, 1, 2),
        _table(5021, "SHOP", "FINANCE", "PAYROLL", "2024-02-01", 2),
        _table(5022, "SHOP", "FINANCE", "BANK_ACCOUNTS", "2024-02-01", 1),
    ]
    v[AU + "TABLE_STORAGE_METRICS"] = [t[0] for t in tables]
    v[AU + "TABLES"] = [t[1] for t in tables]
    v[AU + "STORAGE_USAGE"] = _storage_usage(30, 1, 5)          # 36 TB on average

    # ---------------------------------------------------------------- access history (Enterprise Edition)
    v[AU + "ACCESS_HISTORY"] = [
        # EVENTS is read underneath a view: only the base-object array names the table
        _access("q-acc-01", "2026-11-10", "ANALYST_ONE", base=[(T, 5002, "SHOP.RAW.EVENTS")],
                direct=[("View", 6001, "SHOP.REPORTING.V_EVENTS")]),
        # CLICK_ROLLUP is only ever written: that still counts as use
        _access("q-acc-02", "2026-11-12", "SVC_DBT",
                base=[(T, 5005, "SHOP.CORE.CUSTOMER_DIM"), (T, 5006, "SHOP.STAGING.STG_ORDERS")],
                modified=[(T, 5007, "SHOP.CORE.CLICK_ROLLUP")]),
        # outside the 90 days: ORDERS_2019 stays unused
        _access("q-acc-03", "2026-07-01", "ANALYST_ONE", base=[(T, 5001, "SHOP.ARCHIVE.ORDERS_2019")]),
        # mixed casing of objectDomain and a function whose objectId is text, as in the documentation sample
        _access("q-acc-04", "2026-11-15", "ANALYST_TWO",
                base=[("TABLE", 5020, "SHOP.CORE.CUSTOMERS"), (T, 5021, "SHOP.FINANCE.PAYROLL"),
                      (T, 5022, "SHOP.FINANCE.BANK_ACCOUNTS"), ("FUNCTION", "2", "SHOP.CORE.RETURN_SUM")]),
        _access("q-acc-05", "2026-11-16", "SVC_DBT",
                base=[(T, 5008, "SHOP.STAGING.TMP_SCRATCH"), (T, 5009, "SHOP.STAGING.STG_SMALL")]),
        # a truncated entry: the id is -1, so only the name can match
        _access("q-acc-06", "2026-11-17", "ANALYST_ONE", base=[(T, -1, "SHOP.RAW.NAME_MATCHED")]),
        # a statement that touched no object
        _access("q-acc-07", "2026-11-18", "ANALYST_ONE", base=None, modified=None),
    ]

    # ---------------------------------------------------------------- users
    users = [
        _user(201, "ANALYST_ONE", default_role="ANALYST"),
        _user(202, "ANALYST_TWO", last_login="2026-11-27", has_mfa=False, default_role="ANALYST", pwd_set="2026-05-10"),
        _user(204, "DATA_ENG_ONE", typ=None, last_login="2026-11-29", has_key=True, has_pat=True, default_role="ENGINEER",
              pwd_set="2026-07-01"),
        _user(205, "ADMIN_ONE", created="2023-01-15", last_login="2026-11-29", default_role="SYSADMIN", pwd_set="2026-08-01"),
        _user(206, "ADMIN_TWO", created="2023-01-15", last_login="2026-11-20", has_mfa=False, default_role="ACCOUNTADMIN",
              pwd_set="2026-02-01"),
        _service(207, "SVC_LOADER", "2024-05-01", "2026-11-30", "LOADER"),
        _user(208, "FORMER_CONTRACTOR", created="2025-01-10", last_login="2026-05-02", default_role="ANALYST",
              pwd_set="2026-01-15"),
        _user(209, "NEW_HIRE", created="2026-11-10", last_login=None, default_role="ANALYST", pwd_set="2026-11-10"),
        _user(210, "DISABLED_USER", last_login="2025-12-01", has_mfa=False, disabled="true", default_role="ANALYST",
              pwd_set="2024-01-01"),
        _service(211, "SVC_DBT", "2024-01-15", "2026-11-30", "TRANSFORMER"),
        _user(212, "SVC_LEGACY_BI", typ="LEGACY_SERVICE", created="2023-03-01", last_login="2026-11-29", has_mfa=False,
              default_role="BI_READ", pwd_set="2024-02-01"),
        # the tool's own user: its last login and its unused role would both be findings if it were not left out
        _service(213, SESSION_USER, "2026-06-01", "2026-06-02", ACCOUNT["role"]),
        _service(214, "SPCS_JOB_USER", "2025-01-01", None, None, typ="SNOWFLAKE_SERVICE"),
        _user(215, "WORKSHEETS_APP_USER", typ=None, created="2023-01-01", last_login=None, has_password=False, has_mfa=False),
        _user(216, "OLD_DELETED_USER", created="2023-01-01", last_login="2025-01-01", has_mfa=False, deleted="2025-06-01",
              default_role="ACCOUNTADMIN", pwd_set="2023-01-01"),
        _service(217, "SVC_OLD_EXPORT", "2023-09-01", None, None),
        _user(218, "SSO_ONLY_USER", last_login="2026-11-25", has_password=False, has_mfa=False, default_role="ANALYST"),
        _user(219, "ONCALL_ANALYST", last_login="2026-11-29", default_role="ANALYST", bypass_until="2026-12-05"),
    ]
    users += [_user(221 + i, name, created="2024-06-01", last_login="2026-11-26", default_role="STORE_REPORTS",
                    pwd_set="2026-09-01") for i, name in enumerate(STORE_MANAGERS)]
    v[AU + "USERS"] = users

    # ---------------------------------------------------------------- role grants to users
    gu = [_role_to_user("ANALYST", u, c) for u, c in (
        ("ANALYST_ONE", "2024-03-01"), ("ANALYST_TWO", "2024-03-01"), ("FORMER_CONTRACTOR", "2025-01-10"),
        ("NEW_HIRE", "2026-11-10"), ("DISABLED_USER", "2024-03-01"), ("SSO_ONLY_USER", "2024-03-01"),
        ("ONCALL_ANALYST", "2024-03-01"))]
    gu += [
        _role_to_user("FINANCE_READER", "FORMER_CONTRACTOR", "2025-02-01"),
        _role_to_user("FINANCE_READER", "ANALYST_ONE", "2025-06-01"),
        _role_to_user("ENGINEER", "DATA_ENG_ONE", "2024-03-01"),
        _role_to_user("PLATFORM_ADMIN", "DATA_ENG_ONE", "2024-03-01"),
        _role_to_user("ACCOUNTADMIN", "ADMIN_ONE", "2023-01-15"),
        _role_to_user("ACCOUNTADMIN", "ADMIN_TWO", "2023-01-15"),
        _role_to_user("ACCOUNTADMIN", "SVC_LOADER", "2024-05-01"),
        _role_to_user("LOADER", "SVC_LOADER", "2024-05-01"),
        _role_to_user("TRANSFORMER", "SVC_DBT", "2024-01-15"),
        _role_to_user("BI_READ", "SVC_LEGACY_BI", "2023-03-01"),
        _role_to_user(ACCOUNT["role"], SESSION_USER, "2026-06-01"),
        _role_to_user("ACCOUNTADMIN", "OLD_DELETED_USER", "2023-01-01"),
        # revoked, and a temporary grant that has expired: neither counts
        _role_to_user("ACCOUNTADMIN", "ANALYST_TWO", "2024-01-01", deleted="2024-02-01"),
        _role_to_user("ACCOUNTADMIN", "ANALYST_ONE", "2026-01-01", expires="2026-01-08"),
    ]
    gu += [_role_to_user("STORE_REPORTS", u, "2024-06-01") for u in STORE_MANAGERS]
    v[AU + "GRANTS_TO_USERS"] = gu

    # ---------------------------------------------------------------- role hierarchy and table privileges
    gr = [
        _role_to_role("SALES_READ", "ANALYST"),
        _role_to_role("SALES_READ", "STORE_REPORTS", spelling="ACCOUNT ROLE"),
        _role_to_role("PII_READ", "FINANCE_READER", spelling="ACCOUNT ROLE"),
        _role_to_role("TRANSFORMER", "ENGINEER"),
        _role_to_role("ENGINEER", "SYSADMIN"),
        _role_to_role("SYSADMIN", "ACCOUNTADMIN"),
        _role_to_role("SECURITYADMIN", "ACCOUNTADMIN"),
        _role_to_role("USERADMIN", "SECURITYADMIN"),
        _role_to_role("ACCOUNTADMIN", "PLATFORM_ADMIN"),
        _role_to_role("PII_READ", "ANALYST", deleted="2025-03-01"),               # revoked: ignored
        # owning a role is not membership (real accounts have such rows): STORE_REPORTS must not inherit PII_READ
        {**_role_to_role("PII_READ", "STORE_REPORTS"), "PRIVILEGE": "OWNERSHIP"},
        # database roles are not followed: one holds SELECT on BANK_ACCOUNTS and is granted to STORE_REPORTS
        {**_role_to_role("FIN_DB_READER", "STORE_REPORTS"), "GRANTED_ON": "DATABASE_ROLE"},
        {**_table_grant("SELECT", "SHOP", "FINANCE", "BANK_ACCOUNTS", "FIN_DB_READER"), "GRANTED_TO": "DATABASE_ROLE"},
    ]
    for tbl_schema, tbl in (("CORE", "CUSTOMERS"), ("FINANCE", "PAYROLL"), ("FINANCE", "BANK_ACCOUNTS"),
                            ("ARCHIVE", "ORDERS_2019"), ("RAW", "EVENTS"), ("STAGING", "STG_LEGACY_LOAD")):
        gr.append(_table_grant("OWNERSHIP", "SHOP", tbl_schema, tbl, "ENGINEER", created="2024-02-01"))
    gr += [
        _table_grant("SELECT", "SHOP", "CORE", "CUSTOMERS", "SALES_READ"),
        _table_grant("SELECT", "SHOP", "FINANCE", "PAYROLL", "PUBLIC", created="2025-09-01"),
        _table_grant("SELECT", "SHOP", "FINANCE", "PAYROLL", "PII_READ", spelling="ACCOUNT ROLE"),
        _table_grant("SELECT", "SHOP", "FINANCE", "BANK_ACCOUNTS", "PII_READ"),
        _table_grant("SELECT", "SHOP", "FINANCE", "BANK_ACCOUNTS", "PUBLIC", deleted="2025-10-01"),      # revoked
        _table_grant("SELECT", "SHOP", "RAW", "EVENTS", "PUBLIC"),
        _table_grant("SELECT", "SHOP", "RAW", "EVENTS", "SALES_READ"),
        _table_grant("SELECT", "SHOP", "ARCHIVE", "ORDERS_2019", "SALES_READ", created="2024-02-01"),
        _table_grant("INSERT", "SHOP", "ARCHIVE", "ORDERS_2019", "LOADER", created="2024-02-01", spelling="ACCOUNT ROLE"),
        _table_grant("SELECT", "SHOP", "ARCHIVE", "ORDERS_2019", "SYSADMIN", created="2024-02-01"),
        _table_grant("SELECT", "SHOP", "STAGING", "STG_LEGACY_LOAD", "TRANSFORMER", created="2023-07-01", grant_option=True),
        _table_grant("INSERT", "SHOP", "RAW", "NEW_LANDING", "LOADER", created="2026-10-20"),
        _table_grant("SELECT", "SHOP", "RAW", "TINY_LOOKUP", "SALES_READ", created="2026-11-01"),
    ]
    v[AU + "GRANTS_TO_ROLES"] = gr

    # ---------------------------------------------------------------- which role each user really works with
    use = [_role_use(u, "ANALYST", "2026-11-20") for u in ("ANALYST_ONE", "ANALYST_TWO", "SSO_ONLY_USER", "ONCALL_ANALYST")]
    use += [
        _role_use("DATA_ENG_ONE", "ENGINEER", "2026-11-21"),
        _role_use("DATA_ENG_ONE", "PLATFORM_ADMIN", "2026-09-15"),          # inside 90 days, outside the cost window
        _role_use("ADMIN_ONE", "ACCOUNTADMIN", "2026-11-22"),
        _role_use("ADMIN_TWO", "ACCOUNTADMIN", "2026-11-19"),
        _role_use("SVC_LOADER", "LOADER", "2026-11-29"),
        _role_use("SVC_LEGACY_BI", "BI_READ", "2026-11-28"),
        _role_use("FORMER_CONTRACTOR", "ANALYST", "2026-04-20"),            # older than 90 days: no evidence
    ]
    use += [_role_use(u, "STORE_REPORTS", "2026-11-24") for u in STORE_MANAGERS]
    v[AU + "QUERY_HISTORY"] += use

    # ---------------------------------------------------------------- tags and masking policies
    def tag(sch, tbl, col, tag_db, tag_schema, tag_name, value, domain="COLUMN", deleted=None, method="MANUAL"):
        return {"TAG_DATABASE": tag_db, "TAG_SCHEMA": tag_schema, "TAG_NAME": tag_name, "TAG_VALUE": value,
                "OBJECT_DATABASE": "SHOP", "OBJECT_SCHEMA": sch, "OBJECT_NAME": tbl, "OBJECT_DELETED": stamp(deleted),
                "DOMAIN": domain, "COLUMN_NAME": col, "APPLY_METHOD": method}
    v[AU + "TAG_REFERENCES"] = [
        tag("CORE", "CUSTOMERS", "EMAIL", "SNOWFLAKE", "CORE", "SEMANTIC_CATEGORY", "EMAIL", method="CLASSIFIED"),
        tag("CORE", "CUSTOMERS", "PHONE", "GOVERNANCE", "TAGS", "PII", "phone"),
        tag("FINANCE", "PAYROLL", "SALARY", "SNOWFLAKE", "CORE", "PRIVACY_CATEGORY", "SENSITIVE", method="CLASSIFIED"),
        # a tag on the table itself is not a column tag, and a tag on a dropped column no longer counts
        tag("RAW", "EVENTS", None, "GOVERNANCE", "TAGS", "COST_CENTER", "web", domain="TABLE"),
        tag("RAW", "EVENTS", "USER_AGENT", "GOVERNANCE", "TAGS", "PII", "device", deleted="2026-01-10"),
    ]

    def policy(sch, tbl, col, name, kind="MASKING_POLICY"):
        return {"POLICY_DB": "GOVERNANCE", "POLICY_SCHEMA": "POLICIES", "POLICY_NAME": name, "POLICY_KIND": kind,
                "REF_DATABASE_NAME": "SHOP", "REF_SCHEMA_NAME": sch, "REF_ENTITY_NAME": tbl, "REF_ENTITY_DOMAIN": "TABLE",
                "REF_COLUMN_NAME": col, "POLICY_STATUS": "ACTIVE"}
    v[AU + "POLICY_REFERENCES"] = [
        policy("CORE", "CUSTOMERS", "EMAIL", "EMAIL_MASK"),
        policy("FINANCE", "BANK_ACCOUNTS", "IBAN", "ACCOUNT_MASK"),
        policy("RAW", "EVENTS", None, "REGION_ROWS", kind="ROW_ACCESS_POLICY"),       # not a masking policy
    ]

    # ---------------------------------------------------------------- key pairs and access tokens
    v[AU + "CREDENTIALS"] = [
        _credential(1, "SVC_LOADER", "LOADER_KEY_2024", "KEYPAIR", "ACTIVE", "2024-05-01", "2026-11-30"),
        _credential(2, "SVC_DBT", "DBT_KEY_OLD", "KEYPAIR", "ACTIVE", "2024-01-15", "2026-03-10"),
        _credential(3, "SVC_DBT", "DBT_KEY_2026", "KEYPAIR", "ACTIVE", "2026-04-01", "2026-11-30"),
        _credential(4, "DATA_ENG_ONE", "CI_TOKEN", "PAT", "EXPIRED", "2025-10-01", "2026-09-28", expires="2026-10-01"),
        _credential(5, "ANALYST_ONE", "NOTEBOOK_TOKEN", "PAT", "ACTIVE", "2026-11-01", None, expires="2026-12-15"),
        _credential(6, "ANALYST_ONE", "PHONE_APP", "TOTP", "ENROLLED", "2024-03-01", "2025-01-01"),
        _credential(7, "DISABLED_USER", "OLD_LAPTOP_KEY", "KEYPAIR", "ACTIVE", "2024-03-01", "2025-11-30"),
        _credential(8, SESSION_USER, "SELFCHECK_KEY", "KEYPAIR", "ACTIVE", "2026-06-01", "2026-06-02"),
    ]


def add_clean_storage_and_access(v: dict[str, list[dict]]) -> None:
    """The tidy account: every table is read, history bytes are small, two admins with MFA, every
    role is used, sensitive data is reachable by three people, keys are in use."""
    AU = "ACCOUNT_USAGE."
    tables = [
        _table(7001, "SHOP", "CORE", "ORDERS", "2024-02-01", 2048, 20, 60),
        _table(7002, "SHOP", "CORE", "CUSTOMERS", "2024-02-01", 50, 1, 2),
        _table(7003, "SHOP", "STAGING", "STG_ORDERS", "2024-02-01", 100, 0, 0, transient="YES"),
    ]
    v[AU + "TABLE_STORAGE_METRICS"] = [t[0] for t in tables]
    v[AU + "TABLES"] = [t[1] for t in tables]
    v[AU + "STORAGE_USAGE"] = _storage_usage(2.2, 0.1, 0.1)
    v[AU + "ACCESS_HISTORY"] = [
        _access("q-acc-01", "2026-11-20", "ANALYST_ONE",
                base=[("Table", 7001, "SHOP.CORE.ORDERS"), ("Table", 7002, "SHOP.CORE.CUSTOMERS"),
                      ("Table", 7003, "SHOP.STAGING.STG_ORDERS")])]
    v[AU + "USERS"] = [
        _user(201, "ANALYST_ONE", default_role="ANALYST"),
        _user(205, "ADMIN_ONE", created="2023-01-15", default_role="SYSADMIN"),
        _user(206, "ADMIN_TWO", created="2023-01-15", default_role="SYSADMIN"),
        _service(211, "SVC_DBT", "2024-01-15", "2026-11-30", "TRANSFORMER"),
        _service(213, SESSION_USER, "2026-06-01", "2026-11-30", ACCOUNT["role"]),
    ]
    v[AU + "GRANTS_TO_USERS"] = [
        _role_to_user("ANALYST", "ANALYST_ONE", "2024-03-01"),
        _role_to_user("ACCOUNTADMIN", "ADMIN_ONE", "2023-01-15"),
        _role_to_user("ACCOUNTADMIN", "ADMIN_TWO", "2023-01-15"),
        _role_to_user("TRANSFORMER", "SVC_DBT", "2024-01-15"),
        _role_to_user(ACCOUNT["role"], SESSION_USER, "2026-06-01"),
    ]
    v[AU + "GRANTS_TO_ROLES"] = [
        _role_to_role("SYSADMIN", "ACCOUNTADMIN"),
        _role_to_role("SECURITYADMIN", "ACCOUNTADMIN"),
        _role_to_role("TRANSFORMER", "SYSADMIN"),
        _table_grant("OWNERSHIP", "SHOP", "CORE", "CUSTOMERS", "TRANSFORMER", created="2024-02-01"),
        _table_grant("SELECT", "SHOP", "CORE", "CUSTOMERS", "ANALYST"),
        _table_grant("SELECT", "SHOP", "CORE", "ORDERS", "ANALYST"),
    ]
    v[AU + "QUERY_HISTORY"] += [
        _role_use("ANALYST_ONE", "ANALYST", "2026-11-20"),
        _role_use("ADMIN_ONE", "ACCOUNTADMIN", "2026-11-18"),
        _role_use("ADMIN_TWO", "ACCOUNTADMIN", "2026-11-17"),
    ]
    v[AU + "TAG_REFERENCES"] = [
        {"TAG_DATABASE": "SNOWFLAKE", "TAG_SCHEMA": "CORE", "TAG_NAME": "SEMANTIC_CATEGORY", "TAG_VALUE": "EMAIL",
         "OBJECT_DATABASE": "SHOP", "OBJECT_SCHEMA": "CORE", "OBJECT_NAME": "CUSTOMERS", "DOMAIN": "COLUMN",
         "COLUMN_NAME": "EMAIL", "APPLY_METHOD": "CLASSIFIED"}]
    v[AU + "POLICY_REFERENCES"] = [
        {"POLICY_DB": "GOVERNANCE", "POLICY_SCHEMA": "POLICIES", "POLICY_NAME": "EMAIL_MASK",
         "POLICY_KIND": "MASKING_POLICY", "REF_DATABASE_NAME": "SHOP", "REF_SCHEMA_NAME": "CORE",
         "REF_ENTITY_NAME": "CUSTOMERS", "REF_ENTITY_DOMAIN": "TABLE", "REF_COLUMN_NAME": "EMAIL",
         "POLICY_STATUS": "ACTIVE"}]
    v[AU + "CREDENTIALS"] = [
        _credential(1, "SVC_DBT", "DBT_KEY_2026", "KEYPAIR", "ACTIVE", "2026-04-01", "2026-11-30")]


RATE_SHEET_ROWS = [
    {"DATE": "2026-11-28", "ORGANIZATION_NAME": "ACMEOUTFITTERS", "ACCOUNT_NAME": "ACME_PROD",
     "ACCOUNT_LOCATOR": "DEMO1234", "REGION": "AWS_US_WEST_2", "SERVICE_LEVEL": "Enterprise", "USAGE_TYPE": utype,
     "CURRENCY": "USD", "EFFECTIVE_RATE": rate, "SERVICE_TYPE": stype, "RATING_TYPE": rtype,
     "BILLING_TYPE": "consumption", "IS_ADJUSTMENT": adj}
    for utype, rate, stype, rtype, adj in (
        ("compute", 2.55, "warehouse_metering", "compute", False),
        ("cloud services", 2.55, "cloud_services", "compute", False),
        ("storage", 20.00, "storage", "storage", False),
        ("compute", 9.99, "warehouse_metering", "compute", True),       # an adjustment row: ignored
    )
] + [
    {"DATE": "2026-11-20", "ORGANIZATION_NAME": "ACMEOUTFITTERS", "ACCOUNT_NAME": "ACME_PROD",
     "ACCOUNT_LOCATOR": "DEMO1234", "REGION": "AWS_US_WEST_2", "SERVICE_LEVEL": "Enterprise", "USAGE_TYPE": "compute",
     "CURRENCY": "USD", "EFFECTIVE_RATE": 2.80, "SERVICE_TYPE": "warehouse_metering", "RATING_TYPE": "compute",
     "BILLING_TYPE": "consumption", "IS_ADJUSTMENT": False},            # an older day: ignored
]


def rows_for(kind: str = "demo") -> dict[str, list[dict]]:
    if kind == "demo":
        return demo_rows()
    if kind == "clean":
        return clean_rows()
    raise ValueError(kind)


def show_rows_for(kind: str = "demo") -> list[dict]:
    return _show_dicts(SHOW_ROWS if kind == "demo" else CLEAN_SHOW_ROWS)


def view_columns(view: str, gateway_time_column: bool = False) -> list[tuple[str, str]]:
    cols = list(schema.VIEWS[view])
    if gateway_time_column and view == "ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY":
        cols.append(("START_TIME", "TIMESTAMP_LTZ"))
    return cols


def build(kind: str = "demo", omit_views=(), gateway_time_column: bool = False, rate_sheet: bool = False,
          region: str | None = None, mutate=None):
    """Return a DuckDB connection holding the fixture account.

    omit_views           view names (with or without the schema) that this account's role cannot see
    gateway_time_column  give AI_GATEWAY_USAGE_HISTORY a START_TIME column (it is not documented)
    rate_sheet           create ORGANIZATION_USAGE.RATE_SHEET_DAILY with rows (otherwise it is absent)
    mutate               optional function(rows dict, show rows list) to adjust the data for one test
    """
    data = rows_for(kind)
    show = show_rows_for(kind)
    if mutate:
        mutate(data, show)
    omit = {o.upper().split(".")[-1] for o in omit_views}
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute("ATTACH ':memory:' AS SNOWFLAKE")
    con.execute("CREATE SCHEMA SNOWFLAKE.ACCOUNT_USAGE")
    con.execute("CREATE SCHEMA SNOWFLAKE.ORGANIZATION_USAGE")
    con.execute(f"CREATE MACRO CURRENT_REGION() AS '{region or ACCOUNT['region']}'")
    for view in schema.VIEWS:
        short = view.split(".")[-1]
        if short in omit:
            continue
        if view.startswith("ORGANIZATION_USAGE.") and not rate_sheet:
            continue
        cols = view_columns(view, gateway_time_column)
        rows = RATE_SHEET_ROWS if view == "ORGANIZATION_USAGE.RATE_SHEET_DAILY" else data.get(view, [])
        _create(con, f"SNOWFLAKE.{view}", cols, rows)
    _create(con, f"SNOWFLAKE.{schema.SHOW_WAREHOUSES_TABLE}", schema.SHOW_WAREHOUSES, show)
    return con


def _create(con, name: str, cols: list[tuple[str, str]], rows: list[dict]) -> None:
    ddl = ", ".join(f'"{c}" {schema.duck_type(t)}' for c, t in cols)
    con.execute(f"CREATE TABLE {name} ({ddl})")
    if not rows:
        return
    names = [c for c, _ in cols]
    known = set(names)
    for r in rows:
        extra = set(r) - known
        if extra - {"START_TIME"}:      # START_TIME on the gateway view is the one tolerated extra
            raise KeyError(f"{name}: fixture row has columns that are not in the schema: {sorted(extra)}")
    used = [c for c in names if any(c in r for r in rows)]       # columns no row sets stay NULL
    col_list = ", ".join(f'"{c}"' for c in used)
    one = "(" + ", ".join("?" for _ in used) + ")"
    batch = max(1, 4000 // len(used))           # one multi-row INSERT per batch: far faster than row by row
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        con.execute(f"INSERT INTO {name} ({col_list}) VALUES " + ", ".join([one] * len(chunk)),
                    [r.get(c) for r in chunk for c in used])
