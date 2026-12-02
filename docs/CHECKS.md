# Checks

One section per check: what it reads, the thresholds, the exact estimate formula, the Snowflake
documentation the rule rests on, the limits, and what Snowflake already shows for free where the
check overlaps it.

Every dollar figure in the report is an **estimate**: units (credits or TB) from the formulas
below, times a price. Nothing here is a quote or a promise.

## The headline number

The report leads with one figure, and the command line prints the same three lines:

> **Estimated avoidable spend: $X a month**
> Sum of the N cost findings below (each credit counted once) at $3.00 per credit, $2.00 per AI
> credit and $23 per TB-month, list prices assumed. That is P% of the roughly $Y a month this account
> spent over the last 30 days (billed credits and stored bytes at the same prices).
> Plus N access findings (H high, M medium, L low); they carry no dollar figure.

- **X** is the sum of the estimates of every finding of kind *saving*, after the de-duplication
  described below. Informational findings, observed spend and access findings add nothing to it.
  The prices in the sentence are the ones actually used, and the last words say where they came
  from: "list prices assumed", "prices given on the command line", "prices from this account's rate
  sheet", or "prices as listed under Prices used" when the three differ.
- **Y** is what the account spent a month over the cost window, valued at the same prices so that
  the two figures compare: `CREDITS_BILLED` from `METERING_DAILY_HISTORY` (AI service types at the AI
  credit price, everything else at the Platform credit price; source query `WH_SRC_ACCOUNT_CREDITS`),
  plus the daily average of table, stage and Fail-safe bytes from `STORAGE_USAGE` at the storage
  price (source query `ST_SRC_ACCOUNT_STORAGE`). It is an estimate for scale, not the invoice:
  `STORAGE_USAGE` is measured differently from billing, and contract prices differ from list. **P**
  is `X / Y`. The sentence with P and Y is left out when metering is not visible to the role, and it
  says "storage usage was not visible" when only the storage part is missing.
- **Three states.** *Normal*: at least one cost check ran and found something. *Clean*: cost checks
  ran and found nothing; the headline is `$0` and the line under it says how many checks ran. *Not
  estimated*: no cost check could run ("Not estimated: the cost views were not visible to this
  role") or none was part of the run (`--only access`). In that state there is no dollar figure at
  all, because `$0` would read as "this account is clean" when the truth is that I could not look.
- When only some cost checks could run, the line ends with "K of the M cost checks could not run;
  see Coverage", so a partial figure is never presented as a complete one.
- The same object is in `findings.json` under `headline` (`state`, `title`, `usd_month`, `formula`,
  `access`, the counts, `account_spend_usd_month`, `percent_of_spend`).

## How to read the numbers

**Window.** Cost checks look back `LOOKBACK_DAYS` (default 30). The window ends at the last
complete UTC day and skips the most recent `LAG_HOURS` (default 6), because query attribution in
`WAREHOUSE_METERING_HISTORY` can lag that long. Every figure is then scaled to a 30-day month:
`units a month = units in the window x 30 / LOOKBACK_DAYS`.

**Prices.** In order of preference: the command-line flags (`--usd-per-credit`,
`--usd-per-ai-credit`, `--usd-per-tb-month`); then the account's own rate sheet
(`SNOWFLAKE.ORGANIZATION_USAGE.RATE_SHEET_DAILY`, latest date, this account, `IS_ADJUSTMENT = FALSE`),
when the role can read it and it is in US dollars; then list prices, which the report labels "list
price assumed": US$3.00 per Platform credit (Enterprise, on demand, AWS US; Standard is $2.00,
Business Critical $4.00), US$2.00 per AI credit (global routing; $2.20 regional), US$23.00 per TB
a month. Source: Snowflake Service Consumption Table, effective 2026-11-20,
https://www.snowflake.com/legal-files/CreditConsumptionTable.pdf. The report shows which price was
used and why.

**Two windows.** `--days` changes the cost window only. Storage and access checks ask "was this used
in the last 90 days?" and keep their own parameter, `USAGE_LOOKBACK_DAYS` (default 90), which
`--days` does not touch; change it with `--param USAGE_LOOKBACK_DAYS=180`. They look back from the
moment of the run, not from the last complete day. Storage estimates are not scaled: they are the
TB a table holds today, times the price of a TB for a month. **1 GB is 1024^3 bytes and 1 TB is
1024^4 bytes** throughout, which is the conversion Snowflake's own storage billing view uses.

**Kinds of finding.** A *saving* has a positive estimate and is ranked by estimated dollars a
month. An *informational* finding has no estimate; it may show spend that I am describing
("observed"), which is never added to the savings total. *Access* findings have a severity and no
dollars, and are listed in their own section.

**Each credit is claimed once.** Checks that could claim the same warehouse credits are processed
in a fixed order, and a later finding on the same warehouse is reduced by what earlier findings
already claimed there. A finding reduced to zero is shown as informational, with a note.

| Order | Check | Pool it claims from |
|---|---|---|
| 10 | WH_AUTOSUSPEND | idle credits of the warehouse |
| 20 | WH_IDLE | idle credits (never the same warehouse as WH_AUTOSUSPEND) |
| 30 | WH_OVERSIZED | idle and query credits (it halves the whole rate) |
| 40 | WH_MULTICLUSTER | idle credits |
| 50 | AI_LARGE_WAREHOUSE | query credits |
| 10 | ST_UNUSED_TABLES | every byte of the table (active, Time Travel, Fail-safe) |
| 20 | ST_TIME_TRAVEL_FAILSAFE | Time Travel bytes of the table |
| 30 | ST_TRANSIENT_CANDIDATES | Fail-safe bytes of the table |

So WH_OVERSIZED is reduced by an idle claim on the same warehouse; WH_MULTICLUSTER is reduced by an
idle or oversize claim; AI_LARGE_WAREHOUSE is reduced by an oversize claim but not by an idle claim,
because idle credits and the credits attributed to a query are different credits. The reduction is
a plain subtraction, which is on the cautious side. WH_CLOUD_SERVICES claims cloud services credits,
which no other check touches. In a worksheet each file stands alone and shows its own figure before
this step.

The storage rows work the same way, per table (the entity is `DATABASE.SCHEMA.TABLE`) and
independently of the warehouse rows. A table listed by ST_UNUSED_TABLES is claimed whole, so the
other two storage checks show it as informational with a note. ST_TIME_TRAVEL_FAILSAFE only ever
estimates Time Travel bytes and ST_TRANSIENT_CANDIDATES only Fail-safe bytes, so a table can
appear in both without a byte being counted twice.

**Left out on purpose.** Adaptive and Interactive warehouses are excluded from the idle and
auto-suspend rules. Interactive warehouses bill a 60-minute minimum on each resume and have their
own rate table; Adaptive warehouses have no per-query attribution
(`CREDITS_ATTRIBUTED_COMPUTE_QUERIES` is NULL for them).

**What is never read.** No check selects `QUERY_TEXT`, `ERROR_MESSAGE` or `BIND_VALUES`. Every
statement is a single `SELECT` / `WITH`, plus one `SHOW WAREHOUSES`. No check reads a row of your
tables: storage and access work from metadata views only (sizes, grants, tags, login dates).

**Snowflake-managed things and the tool itself.** Storage and access findings leave out the
`SNOWFLAKE` database, personal databases (`USER$...`), users of `TYPE = SNOWFLAKE_SERVICE`, the
internal `WORKSHEETS_APP_USER`, and application and instance roles (only account roles are
followed). They also leave out the role and the user the session runs as (`CURRENT_ROLE()`,
`CURRENT_USER()`), so the audit role does not report itself.

**When something is missing.** A check whose required view is not visible to the role is skipped
and listed under Coverage with the reason. An optional view that is missing switches the check to a
stated fallback. A check that fails is recorded with the first line of the error and the run goes on.

**Time.** The session is opened with `STATEMENT_TIMEOUT_IN_SECONDS` (300 by default; change it with
`--statement-timeout N`). A statement that runs into it is cancelled by Snowflake, the check is
listed under Coverage as "timed out after N s", and the run goes on with the next check. The
command line prints one line per check as it finishes, with its elapsed seconds, and the Coverage
table and `findings.json` carry the same seconds.

**Each view once per statement.** On a real account, compiling a statement costs seconds for every
reference to an `ACCOUNT_USAGE` view, before a single row is read. On my test account (a small
trial account with 8 roles, X-Small warehouse) one reference to `GRANTS_TO_ROLES` took about 9
seconds, a base CTE read three times took the same 9, the view named directly three times took
about 50, and a recursive CTE over it about 27. So every check names each `SNOWFLAKE` view at most
once, in one base CTE with its filters, and reads that CTE from then on; and no check is
recursive. Both rules are checked when the files are loaded.

---

## Warehouses

Warehouse settings (auto-suspend, cluster counts, generation, query acceleration) are in no
`ACCOUNT_USAGE` view, so these checks read them from `SHOW WAREHOUSES`
(https://docs.snowflake.com/en/sql-reference/sql/show-warehouses). `SHOW WAREHOUSES` lists only
warehouses the role holds a privilege on, unless the role has `MONITOR USAGE` on the account. A
warehouse that appears in metering but not in `SHOW WAREHOUSES` is "config not visible".

### WH_AUTOSUSPEND: Auto-suspend is off or longer than 5 minutes

- **Reads:** `WAREHOUSE_METERING_HISTORY` (`CREDITS_USED_COMPUTE`, `CREDITS_ATTRIBUTED_COMPUTE_QUERIES`),
  `SHOW WAREHOUSES` (`auto_suspend`, `type`, `size`).
- **Fires when:** `auto_suspend` is NULL or 0, or greater than `MAX_AUTO_SUSPEND_S` (300), and the
  warehouse had idle credits in the window.
- **Idle credits:** `SUM(CREDITS_USED_COMPUTE) - SUM(CREDITS_ATTRIBUTED_COMPUTE_QUERIES)`, which is
  the idle-cost query Snowflake prints on the `WAREHOUSE_METERING_HISTORY` page.
- **Estimate:** `idle credits x (1 - TARGET_AUTO_SUSPEND_S / auto_suspend)`, with
  `TARGET_AUTO_SUSPEND_S` = 60. When auto-suspend is off: `idle credits x NEVER_SUSPEND_FACTOR` (0.9).
  Scaled to a month.
- **Suggested statement:** `ALTER WAREHOUSE "X" SET AUTO_SUSPEND = 60;` (text only, never run).
- **Trade-off:** the warehouse cache is dropped on every suspend, so the first queries after a
  resume can be slower, and every resume is billed for at least 60 seconds. With regular gaps of a
  few minutes between queries, a value just above the gap is the better choice.
- **Limits:** queries of about 100 ms or less are not attributed, so their time counts as idle.
  The formula assumes idle time is spread evenly over suspend cycles; it is a proportion, not a
  replay of the timeline.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/warehouse_metering_history,
  https://docs.snowflake.com/en/user-guide/warehouses-considerations,
  https://docs.snowflake.com/en/user-guide/cost-understanding-compute
- **What Snowflake already shows for free:** Optimization insights in Snowsight flags warehouses
  idle more than 50% of their active time and suggests a lower auto-suspend
  (https://docs.snowflake.com/en/user-guide/cost-insights). It does not put a credit figure on a
  specific setting, and its list does not mention auto-suspend that is switched off.

### WH_IDLE: A large share of the warehouse bill is idle time

- **Reads:** `WAREHOUSE_METERING_HISTORY`; `SHOW WAREHOUSES` when visible; optionally
  `WAREHOUSE_EVENTS_HISTORY` (count of `RESUME_WAREHOUSE` events).
- **Fires when:** idle credits are at least `MIN_IDLE_PERCENT` (25) percent of compute credits and
  at least `MIN_IDLE_CREDITS_MONTH` (1) a month, for warehouses that WH_AUTOSUSPEND did not flag.
- **Estimate:**
  - settings not visible to the role: `idle credits x UNKNOWN_CONFIG_FACTOR` (0.5). This is an
    assumption and the finding says so.
  - auto-suspend already at or below 300 seconds: no estimate. The finding is informational and
    shows the idle credits and the number of resumes.
- **Why no estimate in the second case:** the idle time then comes from short gaps between queries
  and the 60-second minimum on each resume. The remedy is batching work or sharing a warehouse,
  which I cannot price from metadata.
- **Limits:** without `SHOW WAREHOUSES` rows I cannot tell an Interactive warehouse from a standard
  one, so one may be flagged under the 50% assumption.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/warehouse_metering_history,
  https://docs.snowflake.com/en/user-guide/cost-understanding-compute,
  https://docs.snowflake.com/en/sql-reference/account-usage/warehouse_events_history
- **What Snowflake already shows for free:** the same Optimization insight as above (idle more than
  50% of active time). This check starts at 25% and shows the credits.

### WH_OVERSIZED: Warehouse looks larger than its queries need

- **Reads:** `WAREHOUSE_METERING_HISTORY`, `QUERY_HISTORY` (`WAREHOUSE_SIZE`, `EXECUTION_TIME`,
  `BYTES_SPILLED_TO_LOCAL_STORAGE`, `BYTES_SPILLED_TO_REMOTE_STORAGE`, `QUEUED_OVERLOAD_TIME`),
  `WAREHOUSE_LOAD_HISTORY` (`AVG_RUNNING`), `SHOW WAREHOUSES` (`size`, `type`,
  `enable_query_acceleration`).
- **Fires when all of these hold over the window:** standard warehouse of size MEDIUM or larger
  (`MIN_SIZE_CREDITS_PER_HOUR` = 4); at least `MIN_QUERIES` (200) queries; zero bytes spilled to
  local storage; zero bytes spilled to remote storage (ignored when query acceleration is on,
  because acceleration itself writes a little data to remote storage); zero
  `QUEUED_OVERLOAD_TIME`; 95th percentile `EXECUTION_TIME` under `MAX_P95_EXECUTION_MS` (10 s);
  average `AVG_RUNNING` under `MAX_AVG_LOAD` (1).
- **Estimate:** `SAVING_FACTOR (0.5) x CREDITS_USED_COMPUTE`, scaled to a month, minus what an idle
  finding already claimed on the same warehouse. One size down halves the credits per hour.
- **Assumption:** run time does not double on the smaller size. If it does, the saving is zero
  (Snowflake's own rule of thumb: a query that runs twice as fast on the next size up costs the same).
- **Suggested statement:** a commented-out `ALTER WAREHOUSE ... SET WAREHOUSE_SIZE` one size down.
- **Limits:** the percentile is approximate (`APPROX_PERCENTILE`). Snowpark-optimized, Adaptive and
  Interactive warehouses are not judged. A warehouse resized during the window is judged on its
  current size.
- **Docs:** https://docs.snowflake.com/en/user-guide/warehouses-load-monitoring,
  https://docs.snowflake.com/en/user-guide/performance-query-warehouse-size,
  https://docs.snowflake.com/en/user-guide/performance-query-warehouse-memory,
  https://docs.snowflake.com/en/user-guide/warehouses-overview
- **What Snowflake already shows for free:** the warehouse load chart in Snowsight. Optimization
  insights did not include a right-sizing insight in the documentation I read on 2026-12-01.

### WH_MULTICLUSTER: Multi-cluster warehouse keeps extra clusters running

- **Reads:** `WAREHOUSE_METERING_HISTORY`, `WAREHOUSE_LOAD_HISTORY` (`AVG_RUNNING`,
  `AVG_QUEUED_LOAD`, 5-minute intervals), `SHOW WAREHOUSES` (`min_cluster_count`,
  `max_cluster_count`, `scaling_policy`).
- **Fires when:** `min_cluster_count` > 1. When minimum equals maximum the warehouse is in
  Maximized mode and the finding says so.
- **Estimate:** `CREDITS_USED_COMPUTE x (min - 1) / min x (low-load intervals / all intervals)`,
  where an interval is low-load when `AVG_RUNNING` < `MAX_AVG_RUNNING` (1) and `AVG_QUEUED_LOAD` = 0.
  Scaled to a month, minus earlier claims on the same warehouse.
- **Suggested statement:** a commented-out `ALTER WAREHOUSE ... SET MIN_CLUSTER_COUNT = 1`.
- **Limits:** a minimum above 1 can be deliberate (availability). The formula assumes compute
  credits are spread evenly over the load intervals. Multi-cluster warehouses need Enterprise
  Edition, so the check is quiet on Standard Edition.
- **Docs:** https://docs.snowflake.com/en/user-guide/warehouses-multicluster,
  https://docs.snowflake.com/en/user-guide/warehouses-load-monitoring,
  https://docs.snowflake.com/en/user-guide/warehouses-considerations
- **What Snowflake already shows for free:** Optimization insights flags multi-cluster warehouses
  whose minimum equals the maximum. This check also covers a minimum above 1 in Auto-scale mode and
  estimates the credits.

### WH_CLOUD_SERVICES: Cloud services billed above the 10% allowance

- **Reads:** `METERING_DAILY_HISTORY` (`CREDITS_USED_CLOUD_SERVICES`,
  `CREDITS_ADJUSTMENT_CLOUD_SERVICES`); optionally `WAREHOUSE_METERING_HISTORY` and `QUERY_HISTORY`
  (`QUERY_TYPE`, `CREDITS_USED_CLOUD_SERVICES`) for the evidence lines.
- **Fires when:** the billed amount is at least `MIN_BILLED_CREDITS_MONTH` (0.01). One row for the
  account.
- **Estimate:** the sum over days of `CREDITS_USED_CLOUD_SERVICES + CREDITS_ADJUSTMENT_CLOUD_SERVICES`
  (the adjustment is negative), scaled to a month. This is what was billed above the allowance, as
  in the example on the `METERING_DAILY_HISTORY` page.
- **Evidence:** days over the allowance; the three warehouses with the highest cloud services to
  compute ratio; the three query types with the most cloud services credits.
- **Limits:** the estimate is the whole billed amount. How much can be removed depends on the cause
  (many tiny statements, metadata polling, heavy `INFORMATION_SCHEMA` use, very complex queries).
  The per-query and per-warehouse cloud services figures are not adjusted for the allowance, so
  they show where to look, not how much each one was billed.
- **Docs:** https://docs.snowflake.com/en/user-guide/cost-understanding-compute,
  https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history
- **What Snowflake already shows for free:** cost management in Snowsight shows cloud services as a
  service type. It does not list the warehouses and query types behind the billed part.

### WH_GEN2_PREMIUM: Gen2 warehouses and the rate premium they pay

- **Reads:** `WAREHOUSE_METERING_HISTORY`, `SHOW WAREHOUSES` (`generation`, `resource_constraint`),
  `CURRENT_REGION()` for the cloud.
- **Informational.** The estimate is always 0.
- **Gen2 means:** `generation` = '2', or the legacy `resource_constraint` = `STANDARD_GEN_2`. Gen1:
  '1' or `STANDARD_GEN_1`. Anything else on a standard warehouse is reported as **unknown**, and I
  do not guess a rate.
- **Premium shown (observed, not a saving):** `CREDITS_USED_COMPUTE x (1 - 1 / multiplier)`, with
  multiplier 1.35 on AWS and GCP and 1.25 on Azure (Consumption Table, Table 1(b), effective
  2026-11-20; the multiplier is the same at every size).
- **Reading it:** Gen2 pays for itself only when the same work finishes enough faster: about 26%
  less run time on AWS and GCP, 20% on Azure. New standard warehouses default to Gen2 where the
  region supports it, so a warehouse can be on Gen2 without anyone having chosen it.
- **Limits:** metered credits already include the Gen2 rate, so the premium is derived, not read.
  A warehouse converted during the window is treated as its current generation for the whole window.
- **Docs:** https://docs.snowflake.com/en/user-guide/warehouses-gen2,
  https://docs.snowflake.com/en/sql-reference/sql/show-warehouses,
  https://www.snowflake.com/legal-files/CreditConsumptionTable.pdf
- **What Snowflake already shows for free:** the generation column in `SHOW WAREHOUSES`.
  Optimization insights did not compare Gen1 and Gen2 rates in the documentation I read on 2026-12-01.

---

## AI spend

Snowflake reports AI usage in more than twenty `ACCOUNT_USAGE` views, and several of them repeat the
same credits. One small source query per view (`AI_SRC_*.sql`) returns a common shape: `FEATURE`,
`USER_KEY`, `WAREHOUSE_ID`, `MODEL_NAME`, `FUNCTION_NAME`, `SAFE_TO_SUM`, `QUERY_COUNT`, `TOKENS`,
`CREDITS`. The findings below are built from those rows. A source whose view is not visible is
skipped and listed under Coverage; it never fails the run.

Two units are involved. Most AI features are priced in AI Credits. The Cortex Analyst API and
fine-tuning training are priced in Platform Credits. They are kept apart until the dollar line.

### AI_ALLIN: AI spend, de-duplicated across the usage views

- **A spend overview, not a saving.**
- **Counted once (the "views for total cost" list in the AI cost documentation, with its stated
  exclusion):**

  | View | Column | Rule |
  |---|---|---|
  | `CORTEX_AI_FUNCTIONS_USAGE_HISTORY` | `CREDITS` | all rows |
  | `CORTEX_AGENT_USAGE_HISTORY` | `TOKEN_CREDITS` | top level only; the `sql_query_credits` and `ai_functions_credits` keys in `METADATA` are not added |
  | `SNOWFLAKE_COWORK_USAGE_HISTORY` | `TOKEN_CREDITS` | same rule |
  | `SNOWFLAKE_COCO_USAGE_HISTORY` | `TOKEN_CREDITS` | or the three `CORTEX_CODE_*` views when this one is not visible; never both |
  | `AI_GATEWAY_USAGE_HISTORY` | `CREDITS` | only when the view has a `START_TIME` column (see limits) |
  | `CORTEX_ANALYST_USAGE_HISTORY` | `CREDITS` | Platform Credits |
  | `CORTEX_FINE_TUNING_USAGE_HISTORY` | `TOKEN_CREDITS` | Platform Credits, training only |
  | `CORTEX_SEARCH_DAILY_USAGE_HISTORY` | `CREDITS` | excluding `CONSUMPTION_TYPE = 'EMBED_TEXT_TOKENS'` |
  | `CORTEX_AI_GUARDRAILS_USAGE_HISTORY` | `TOKEN_CREDITS` | all rows |
  | `CORTEX_REST_API_USAGE_HISTORY` | none | tokens only; shown as a note |

- **Plus the warehouse side:** `QUERY_ATTRIBUTION_HISTORY.CREDITS_ATTRIBUTED_COMPUTE` of the queries
  that called AI functions, joined on `QUERY_ID`. The AI views exclude warehouse credits.
- **Dollars (estimate):** `AI credits x AI credit price + Platform Credits x platform price +
  warehouse credits x platform price`.
- **Breakdowns:** by feature, by user, by warehouse, by feature and model.
- **Billing cross-check:** `METERING_DAILY_HISTORY.CREDITS_BILLED` for AI service types. Service-type
  names differ between documentation pages, so the query matches an alias set (AI_SERVICES,
  AI_FUNCTIONS, AI_INFERENCE, CORTEX_AGENTS, CORTEX_SEARCH, SNOWFLAKE_COCO, SNOWFLAKE_COWORK,
  SNOWFLAKE_INTELLIGENCE and others) and also lists any other service type that looks like AI, so a
  new name surfaces instead of being dropped. Metering is the bill; it is compared, never added.
- **Limits:**
  - REST API (direct calls): **tokens only**. The reference page documents no credit column for
    `CORTEX_REST_API_USAGE_HISTORY`. Its credits are inside `AI_INFERENCE` in metering.
  - `AI_GATEWAY_USAGE_HISTORY`: the reference page documents no time column. Without one I cannot
    limit the view to the window, so its credits are shown for all retained history and left out of
    the monthly figures. If the account's view has `START_TIME`, the query uses it.
  - The documentation does not say whether guardrail credits are also inside the parent agent or
    CoCo request, or whether `ai_functions_credits` in agent metadata repeats AI function credits.
    I follow the documented total-cost list and leave the metadata keys out.
  - `MODEL_SERVING_USAGE_HISTORY` and `QUOTA_ACCESS_BLOCK_HISTORY` are not read: the first is an
    estimated attribution of warehouse and compute-pool credits, the second is not spend.
  - Adaptive warehouses are not in `QUERY_ATTRIBUTION_HISTORY`, and idle time is not attributed.
- **Docs:** https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance,
  https://docs.snowflake.com/en/user-guide/snowflake-cortex/pricing,
  https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history,
  https://docs.snowflake.com/en/sql-reference/account-usage/query_attribution_history,
  https://docs.snowflake.com/en/sql-reference/service-types
- **What Snowflake already shows for free:** cost management in Snowsight charts AI service types.
  It does not join the warehouse credits of AI-function queries to the AI credits, or split the
  total by user and model in one place.

### AI_DOUBLE_COUNT: Summing every AI usage view would overstate AI spend

- **Informational.** Nothing was billed twice: the bill comes from metering, not from these views.
- **Figure:** `(sum of CREDITS over every visible AI usage view in the window) - (the de-duplicated
  total above)`, scaled to a month. It is what a dashboard that adds the views together would
  overstate.
- **Views that only ever add to the naive sum:** `CORTEX_AISQL_USAGE_HISTORY` (for dates from
  2026-01-05), `CORTEX_FUNCTIONS_USAGE_HISTORY`, `CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY`,
  `DOCUMENT_AI_USAGE_HISTORY`, `CORTEX_SEARCH_SERVING_USAGE_HISTORY`,
  `CORTEX_SEARCH_BATCH_QUERY_USAGE_HISTORY`, `USER_AI_USAGE_HISTORY`, the embedding rows of
  `CORTEX_SEARCH_DAILY_USAGE_HISTORY`, and the three `CORTEX_CODE_*` views when the CoCo view is used.
- **Limits:** views without a time column (`CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY`, and
  `AI_GATEWAY_USAGE_HISTORY` as documented) are left out of both sums.
- **Docs:** https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance

### AI_DEPRECATED_VIEWS: Retiring AI usage views are still visible in this account

- **Informational.** Shown only when the account has AI usage in the window.
- **Lists which of these views the role can still see, with the dates from the documentation:**

  | View | Status |
  |---|---|
  | `CORTEX_FUNCTIONS_USAGE_HISTORY` | no longer updated, data ends 2025-11-21; slated for removal 2026-11-22 |
  | `CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY` | no longer updated, data ends 2025-11-21; slated for removal 2026-11-22 |
  | `CORTEX_AISQL_USAGE_HISTORY` | slated for deprecation 2027-01-15 |
  | `CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY` | slated for deprecation, no date published |

- **Fallback rule used by the totals:** `CORTEX_AI_FUNCTIONS_USAGE_HISTORY` for dates from
  2026-01-05. Only for earlier dates inside the window, and only if the view still exists,
  `CORTEX_AISQL_USAGE_HISTORY`. A date cut-over, never a union. If the AI functions view is not
  visible at all, the AISQL view is used for the whole window and the report says so (it leaves out
  AI_EXTRACT).
- **Docs:** https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance,
  https://docs.snowflake.com/en/sql-reference/account-usage/cortex_ai_functions_usage_history

### AI_LARGE_WAREHOUSE: AI functions called from a warehouse larger than MEDIUM

- **Reads:** `CORTEX_AI_FUNCTIONS_USAGE_HISTORY` (`QUERY_ID`), `QUERY_HISTORY` (`WAREHOUSE_NAME`,
  `WAREHOUSE_SIZE`), `QUERY_ATTRIBUTION_HISTORY` (`CREDITS_ATTRIBUTED_COMPUTE`).
- **Fires when:** queries that called AI functions ran on a warehouse larger than MEDIUM.
- **Estimate (Platform Credits):** `attributed warehouse credits of those queries x
  (1 - TARGET_CREDITS_PER_HOUR / credits per hour of the size they ran on)`, with
  `TARGET_CREDITS_PER_HOUR` = 4 (MEDIUM). Scaled to a month, minus what WH_OVERSIZED already
  claimed on the same warehouse. The ratio is the same for Gen1 and Gen2.
- **Limits:** if the same query also does heavy joins or scans, it may need the larger size for
  that part. Snowflake notes that its sizing guidance may change as the functions evolve.
- **Docs:** https://docs.snowflake.com/en/user-guide/snowflake-cortex/aisql-cost,
  https://docs.snowflake.com/en/sql-reference/account-usage/cortex_ai_functions_usage_history,
  https://docs.snowflake.com/en/sql-reference/account-usage/query_attribution_history

---

## Storage

Storage is billed on the average bytes stored, at a flat price per TB a month, for three states of
a table's data: active, Time Travel (changed or deleted, still inside the retention period) and
Fail-safe (the 7 days after that). `TABLE_STORAGE_METRICS` reports the three per table. The checks
read that view and `TABLES`; `ST_UNUSED_TABLES` also needs `ACCESS_HISTORY`, which exists on
Enterprise Edition and higher. On Standard Edition that one check is skipped, the report says why,
and the other two run as usual.

What Snowflake already gives you for free here: **Optimization insights** in Snowsight (Admin, Cost
management, Account Overview), refreshed weekly, list "Large tables that are never queried" (not
queried in the last week), "Tables over 100 GB from which data is written but not read",
"Short-lived permanent tables" (over 100 GB, dropped within 24 hours of creation) and "Tables with
significant cold file storage" (100 GB or more of files that no query touched in a year). Look
there first. These checks add a longer window, a lower size floor, the Time Travel and Fail-safe
split with a figure on each, and one ranked list next to the warehouse findings.
(https://docs.snowflake.com/en/user-guide/cost-insights)

None of these checks sees: bytes held by dropped or replaced versions of a table (they are in
`TABLE_STORAGE_METRICS` with `DELETED = TRUE`, often without a name), stage files, hybrid tables,
or the archive storage tiers.

### ST_UNUSED_TABLES: Tables with no recorded read or write in 90 days

- **Reads:** `TABLE_STORAGE_METRICS` (bytes, `TABLE_CREATED`, `DELETED`, `TABLE_DROPPED`), `TABLES`
  (`IS_ICEBERG`), `ACCESS_HISTORY` (`QUERY_START_TIME` and the three object arrays
  `BASE_OBJECTS_ACCESSED`, `DIRECT_OBJECTS_ACCESSED`, `OBJECTS_MODIFIED`, flattened to object id and
  object name). No column names, no user names, no query text.
- **Fires when:** a live table stores at least `MIN_GB` (1) across active, Time Travel and
  Fail-safe, was created more than `USAGE_LOOKBACK_DAYS` (90) ago, and neither its id nor its full
  name appears in any of the three arrays of any query in the window. A table that is only written
  counts as used, and so does a table read underneath a view (the base-object array names it).
- **Estimate (TB):** `(ACTIVE_BYTES + TIME_TRAVEL_BYTES + FAILSAFE_BYTES) / 1024^4`. Dropping the
  table frees the active bytes only after its Time Travel and Fail-safe periods have passed.
  `RETAINED_FOR_CLONE_BYTES` is shown and not included: those bytes stay while a clone needs them.
- **Wording:** "no recorded read or write in 90 days". It is not "unused" and not "safe to drop".
- **Limits, from the `ACCESS_HISTORY` usage notes:** failed queries are not recorded; reads made by
  a data-sharing consumer are recorded only in the consumer's account, so a table used only through
  a share looks idle to the provider; replication and stream updates are not recorded. A table used
  once a year, or kept for disaster recovery, looks the same as a forgotten one. If the view returns
  no rows at all for the window, the check lists no table and says so.
- **Suggested statement:** a commented `DROP TABLE` with a reminder to check sharing, disaster
  recovery and yearly jobs first. Text only; the tool never runs it.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/access_history,
  https://docs.snowflake.com/en/user-guide/access-history,
  https://docs.snowflake.com/en/sql-reference/account-usage/table_storage_metrics,
  https://docs.snowflake.com/en/user-guide/cost-insights
- **What Snowflake already shows for free:** the two Optimization insights named above. Each of them
  carries the same warning about disaster recovery and data sharing.

### ST_TIME_TRAVEL_FAILSAFE: Time Travel and Fail-safe hold as much as the table itself, or more

- **Reads:** `TABLE_STORAGE_METRICS` (the three byte columns), `TABLES` (`RETENTION_TIME`).
- **Fires when:** `TIME_TRAVEL_BYTES + FAILSAFE_BYTES` is at least `MIN_HISTORY_GB` (1) and at least
  `MIN_HISTORY_TO_ACTIVE_RATIO` (1.0) times `ACTIVE_BYTES`, on a live table older than
  `MIN_TABLE_AGE_DAYS` (8: one day of Time Travel plus seven of Fail-safe).
- **Estimate (TB):** only what a concrete change removes. When `RETENTION_TIME` is greater than
  `TARGET_RETENTION_DAYS` (1): `TIME_TRAVEL_BYTES x (1 - TARGET_RETENTION_DAYS / RETENTION_TIME) /
  1024^4`, which assumes the changes are spread evenly over the retention period. Otherwise 0, and
  the finding is informational.
- **Why Fail-safe is not in the estimate:** it is 7 days on every permanent table and no setting
  changes it. Only a transient table has none; that is ST_TRANSIENT_CANDIDATES.
- **Cautions stated in the finding:** with a shorter retention, older versions can no longer be
  queried or restored (Snowflake's general advice is to keep at least 1 day). And plain loading
  (INSERT, COPY, Snowpipe) also creates Time Travel and Fail-safe bytes, because Snowflake rewrites
  small files in the background, so history bytes are not proof of updates or deletes.
- **Suggested statement:** a commented `ALTER TABLE ... SET DATA_RETENTION_TIME_IN_DAYS = 1`.
- **Docs:** https://docs.snowflake.com/en/user-guide/data-time-travel,
  https://docs.snowflake.com/en/user-guide/data-failsafe,
  https://docs.snowflake.com/en/user-guide/data-cdp-storage-costs,
  https://docs.snowflake.com/en/user-guide/tables-storage-considerations,
  https://docs.snowflake.com/en/sql-reference/account-usage/table_storage_metrics,
  https://docs.snowflake.com/en/sql-reference/account-usage/tables
- **What Snowflake already shows for free:** the Time Travel and Fail-safe bytes per table and per
  database in Snowsight. It does not say how much a shorter retention would remove.

### ST_TRANSIENT_CANDIDATES: Permanent tables that look rebuildable and pay for Fail-safe

- **Reads:** `TABLE_STORAGE_METRICS` (`IS_TRANSIENT`, the byte columns), `TABLES` (`RETENTION_TIME`,
  `IS_ICEBERG`).
- **Fires when:** a live permanent table older than `MIN_TABLE_AGE_DAYS` (8) holds at least
  `MIN_FAILSAFE_GB` (1) of Fail-safe and either
  - `FAILSAFE_BYTES` is at least `MIN_FAILSAFE_TO_ACTIVE_RATIO` (5) times `ACTIVE_BYTES`: the
    high-churn signal from Snowflake's storage guide, which says to look at exactly this ratio; or
  - the schema name or the table name contains one of STG, STAGE, STAGING, TMP, TEMP, SCRATCH, WORK
    as a whole word between underscores (the list is the `staging_words` CTE; edit it).
- **Estimate (TB):** `FAILSAFE_BYTES / 1024^4`. A transient table has no Fail-safe period.
- **Read before acting:** a table is not converted in place; it is recreated as transient and
  reloaded. Snowflake recommends transient tables only for data that needs no protection or can be
  rebuilt outside Snowflake, says long-lived tables such as fact tables should stay permanent, and
  prefers to keep most high-churn tables permanent because they are usually small. The name test is
  a guess. And, as above, plain loading also creates Fail-safe bytes.
- **No double count:** this check claims Fail-safe bytes only, the previous one Time Travel bytes
  only, and a table already claimed whole by ST_UNUSED_TABLES is shown as informational.
- **Docs:** https://docs.snowflake.com/en/user-guide/tables-temp-transient,
  https://docs.snowflake.com/en/user-guide/tables-storage-considerations,
  https://docs.snowflake.com/en/user-guide/data-cdp-storage-costs,
  https://docs.snowflake.com/en/user-guide/data-failsafe,
  https://docs.snowflake.com/en/sql-reference/account-usage/table_storage_metrics
- **What Snowflake already shows for free:** the "Short-lived permanent tables" Optimization insight
  (over 100 GB, dropped within 24 hours). This check looks at tables that still exist.

### ST_SRC_ACCOUNT_STORAGE and WH_SRC_ACCOUNT_CREDITS (source queries, no finding)

Two small queries that feed the "P% of $Y" sentence of the headline and nothing else. See "The
headline number" above. Docs: https://docs.snowflake.com/en/sql-reference/account-usage/storage_usage,
https://docs.snowflake.com/en/user-guide/cost-understanding-data-storage,
https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history,
https://docs.snowflake.com/en/sql-reference/service-types

---

## Access

Access findings have a severity (high, medium, low) and no dollar figure. They are listed in their
own section and never enter the ranking or the headline amount.

What Snowflake already gives you for free here, and what costs extra, is worth knowing before you
read on. The **Trust Center** in Snowsight has scanner packages:

- **Security Essentials** is on by default, stays on, and its scheduled runs use no serverless
  credits (runs you start by hand do). It checks that an authentication policy enforces MFA
  enrolment for human users with a password, that all such users are enrolled, that an account-level
  network policy limits sign-in to trusted addresses, and that an event table is set up when a
  native app shares events. It looks at human users only.
- **CIS Benchmarks** is **not on by default**. It has to be enabled first, runs daily once it is,
  and those runs **use serverless credits** (service type `TRUST_CENTER`). It includes checks for MFA,
  for "Limit the number of users with ACCOUNTADMIN and SECURITYADMIN", for "Ensure that users who
  did not log in for 90 days are disabled", and for tasks that run with admin roles.
- **Threat Intelligence** also has to be enabled. It looks at password users without MFA, legacy
  service users with passwords, dormant users, new admin grants and similar signals.

So MFA coverage, stale users and the ACCOUNTADMIN count are not unique to this tool; AC_NO_MFA,
AC_STALE_USERS and AC_ACCOUNTADMIN read the same signals from `ACCOUNT_USAGE` with one query each
and put them next to the rest. What I did not find in the Trust Center documentation, and what these
checks add: who can reach each tagged or masked table and through which role chain, grants with no
evidence of use, and unused or expired keys and tokens.
(https://docs.snowflake.com/en/user-guide/trust-center/overview)

**How the role hierarchy is read.** Role membership comes from `GRANTS_TO_ROLES` rows with
`PRIVILEGE = 'USAGE'` on a role, granted to a role: the granted role is the child, the grantee is
the parent, and the parent can do everything the child can. The documentation writes the value
`ACCOUNT ROLE` for `GRANTED_TO` while `SHOW GRANTS` prints `ROLE`; the checks accept both, for
`GRANTED_TO` and `GRANTED_ON` alike. Role-to-user grants come from `GRANTS_TO_USERS`. Revoked rows
(`DELETED_ON` set) and temporary grants past `EXPIRES_ON` are ignored. `OWNERSHIP` on a role names its
owner, not a member, and is not followed. Database, application and instance roles are not followed.

**Where the hierarchy is walked: in the command-line tool, not in SQL.** Two source queries read it
once per run: `AC_SRC_ROLE_EDGES` (role-to-role grants, one read of `GRANTS_TO_ROLES`) and
`AC_SRC_USER_ROLES` (active users and the roles granted to them, one read each of `USERS` and
`GRANTS_TO_USERS`). The tool then walks from the role that holds a privilege up to every role above
it, at most `MAX_CHAIN_DEPTH` (10) steps, never visiting a role twice, and keeps the shortest chain
per user (among equally short ones, the first as text). A chain is shown from the user down:
`USER > ROLE_A > ROLE_B` means ROLE_B holds the privilege, ROLE_B is granted to ROLE_A, and ROLE_A
is granted to USER. AC_SENSITIVE_REACH and AC_ACCOUNTADMIN both use this one walk.

The first version did this with a recursive query per check. The compile times above are why it
does not any more: on my test account AC_SENSITIVE_REACH alone took about 150 seconds, nearly all
of it compilation, with no tagged table in the account. In one full run `GRANTS_TO_ROLES` is now
read by three statements (the edge source, the direct holders of sensitive tables, and the table
privileges of AC_UNUSED_PRIVILEGES), once each.

**In a worksheet** the flat queries still run as they are. `AC_SRC_ROLE_EDGES` gives you the edges,
`AC_SRC_USER_ROLES` the users behind each role, and `AC_SENSITIVE_REACH` the roles that hold the
privilege directly. Following the chains, counting the users behind a table, and the ACCOUNTADMIN
count need the command-line tool.

**Row caps.** A check keeps at most 5,000 rows; the two source queries keep 200,000 each
(`-- @max_rows:` in the file). When a cap is reached, Coverage says "Only the first N rows were
kept; the result is incomplete", and the access findings built on a capped source carry a note that
their counts may be low. Nothing is cut silently.

**Who counts as an active user.** `DELETED_ON` is empty and `DISABLED` is not true. `DISABLED` is
documented as a VARIANT, so it is compared as text: anything that reads "true" counts as disabled,
and an empty value counts as enabled.

### AC_SENSITIVE_REACH: Sensitive tables that PUBLIC or many users can read

- **Reads:** `TAG_REFERENCES` (`DOMAIN = 'COLUMN'`, not deleted), `POLICY_REFERENCES`
  (`POLICY_KIND = 'MASKING_POLICY'` on a column) and `GRANTS_TO_ROLES`, each once, for the roles that
  hold the privilege directly; the hierarchy and the users come from the two source queries.
- **The query itself returns** one row per sensitive table and direct holder. The findings below
  are built from those rows by the command-line tool.
- **A table is "sensitive" here when** one of its columns carries a tag or a masking policy. Any
  column tag counts; the finding lists the tags and policies so you can judge.
- **Fires when:** a role that holds `SELECT` or `OWNERSHIP` on such a table can be reached
  - from `PUBLIC` (**high**): every user and role holds PUBLIC; or
  - by at least `WIDE_REACH_USERS` (10) active users through their role chains (**medium**).
  A sensitive table below both produces no finding.
- **Shows:** why the table counts as sensitive, the roles holding the privilege, the number of
  users who can read it, and up to `MAX_CHAINS_SHOWN` (12) role chains, one per user, shortest first.
- **Limits:** a tag set on the table or schema and inherited by the column is not in
  `TAG_REFERENCES` (the view holds direct tags only). The documentation of that view also says it
  shows only objects the current role can access; the read-only role from the setup script holds no
  privilege on your databases, so tagged columns may be missing from it, and the check then finds
  sensitive tables through masking policies only. An empty result is therefore not proof that
  nothing is tagged. A masking policy may hide the value from some
  of these roles; I do not evaluate policy bodies. I do not check `USAGE` on the database and
  schema, which a role also needs to read the table, so the count can be on the high side.
  Privileges held by database roles, and privileges granted straight to a user, are not followed.
  If only one of the two views is visible, the check works from the other and Coverage says so;
  tag-based features are Enterprise Edition features.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/tag_references,
  https://docs.snowflake.com/en/sql-reference/account-usage/policy_references,
  https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles,
  https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users,
  https://docs.snowflake.com/en/user-guide/security-access-control-overview,
  https://docs.snowflake.com/en/user-guide/tag-based-masking-policies
- **What Snowflake already shows for free:** the grants on one object and the roles of one user, one
  at a time, in Snowsight.

### AC_UNUSED_PRIVILEGES: Grants with no evidence of use in 90 days

- **Reads:** `GRANTS_TO_USERS`, `GRANTS_TO_ROLES`, `USERS`, `QUERY_HISTORY` (`USER_NAME`, `ROLE_NAME`,
  `START_TIME` only), `TABLES`, and `ACCESS_HISTORY` when it is visible.
- **(a) Role grants to users:** a role granted to an active user more than `USAGE_LOOKBACK_DAYS` (90)
  ago, where `QUERY_HISTORY` has no query by that user with that role as `ROLE_NAME` in the window.
  **Low**, or **medium** when the role is ACCOUNTADMIN, SECURITYADMIN, SYSADMIN, USERADMIN or
  ORGADMIN.
- **(b) Table privileges:** any privilege other than `OWNERSHIP`, granted to an account role more
  than 90 days ago, on a base table older than 90 days that appears in no `ACCESS_HISTORY` row of
  the window. If nobody touched the table, nobody used a grant on it. **Low.** Needs
  `ACCESS_HISTORY` (Enterprise Edition); without it only (a) runs and Coverage says so.
- **The wording is "no evidence of use", and the caveats matter:**
  - **Secondary roles.** A user's secondary roles default to ALL. Every granted role is then active
    in every session, any of them may authorise a statement, and `QUERY_HISTORY.ROLE_NAME` records
    only the primary role. Snowflake does not record which role supplied a privilege. So a role
    listed under (a) may be in daily use as a secondary role. The finding shows the user's
    `DEFAULT_SECONDARY_ROLE` and repeats this.
  - A privilege used through a parent role shows the parent as `ROLE_NAME`.
  - Jobs that run less often than every 90 days, break-glass access, failed queries, reads made by
    a data-sharing consumer, and views that sit between two others leave no trace in these views.
- **Report:** one finding per user (the roles) and one per role (the table privileges), each with
  the list of grants.
- **Revoke scripts:** every grant listed becomes one statement in `revoke/revoke_DRYRUN.sql` and one
  matching re-grant, under the same number, in `revoke/undo_regrant.sql`. **Every statement is
  commented out**, the header says "REVIEW BEFORE RUNNING. This tool never ran this file and never
  changes a grant", and each statement carries its reason. Names are quoted identifier by
  identifier; a name with a line break or other control character is left out of the scripts.
  **Never scripted:** anything held by ACCOUNTADMIN, SECURITYADMIN, SYSADMIN, USERADMIN, ORGADMIN or
  PUBLIC; the hierarchy between those roles (for example SYSADMIN granted to ACCOUNTADMIN); a system
  role granted to a user (a break-glass admin looks unused, and removing it can lock the account:
  the finding says "check it by hand"); and `OWNERSHIP`, which is transferred, not revoked.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users,
  https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles,
  https://docs.snowflake.com/en/sql-reference/account-usage/query_history,
  https://docs.snowflake.com/en/sql-reference/account-usage/access_history,
  https://docs.snowflake.com/en/user-guide/security-access-control-overview,
  https://docs.snowflake.com/en/sql-reference/sql/use-secondary-roles,
  https://docs.snowflake.com/en/sql-reference/sql/revoke-role,
  https://docs.snowflake.com/en/sql-reference/sql/revoke-privilege
- **What Snowflake already shows for free:** I found no built-in report of unused roles or
  privileges in the documentation I read on 2026-12-01.

### AC_ACCOUNTADMIN: Who can use ACCOUNTADMIN

- **Reads:** nothing of its own. It is built from the two source queries (`AC_SRC_ROLE_EDGES`,
  `AC_SRC_USER_ROLES`), so there is no `AC_ACCOUNTADMIN.sql` in the worksheet pack. In a worksheet,
  `AC_SRC_USER_ROLES` filtered to `ROLE_NAME = 'ACCOUNTADMIN'` lists the direct holders.
  `MAX_ACCOUNTADMIN_USERS` is a parameter of `AC_SRC_USER_ROLES`, `MAX_CHAIN_DEPTH` of
  `AC_SRC_ROLE_EDGES`. If the hierarchy cannot be read, direct holders are still reported and the
  finding says inherited access is missing.
- **Counts:** active users who hold ACCOUNTADMIN directly, or hold a role that ACCOUNTADMIN has
  been granted to (any number of steps).
- **Fires when:**
  - more than `MAX_ACCOUNTADMIN_USERS` (3) users can use it (**medium**). The number is my default:
    Snowflake says "a limited number" and gives no figure;
  - exactly one user can (**medium**): Snowflake recommends at least two, because resetting a lone
    admin's password can take up to two business days;
  - a user's default role is ACCOUNTADMIN (**medium**): Snowflake advises against it;
  - a service user (`SERVICE`, `LEGACY_SERVICE`, `SERVICE_AGENT`) can use it (**high**): Snowflake
    advises another role for automated scripts.
- **Shows:** the role chain of every such user.
- **Docs:** https://docs.snowflake.com/en/user-guide/security-access-control-considerations,
  https://docs.snowflake.com/en/user-guide/security-access-control-overview,
  https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users,
  https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles,
  https://docs.snowflake.com/en/user-guide/trust-center/overview
- **What Snowflake already covers:** the Trust Center CIS Benchmarks scanner "Limit the number of
  users with ACCOUNTADMIN and SECURITYADMIN" covers the count. That package has to be enabled first,
  and its runs use serverless credits. This check also follows inherited chains, default roles and
  service users.

### AC_SRC_ROLE_EDGES and AC_SRC_USER_ROLES (source queries, no finding)

See "Where the hierarchy is walked" at the top of this section. Docs:
https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles,
https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users,
https://docs.snowflake.com/en/sql-reference/account-usage/users,
https://docs.snowflake.com/en/user-guide/security-access-control-overview

### AC_NO_MFA: People who sign in with a password and have no MFA

- **Reads:** `USERS` (`TYPE`, `HAS_PASSWORD`, `HAS_MFA`, `BYPASS_MFA_UNTIL`, `DISABLED`, `DELETED_ON`),
  `GRANTS_TO_USERS` (direct ACCOUNTADMIN or SECURITYADMIN).
- **Fires when:** an active human user (`TYPE` is `PERSON` or empty) has a password and either no
  MFA method (`HAS_MFA` false) or an MFA bypass that is still running. **High** when the user holds
  ACCOUNTADMIN or SECURITYADMIN directly, otherwise **medium**.
- **Left out:** `SERVICE` and `SERVICE_AGENT` users (they have no password; the columns are NULL for
  them, which is not the same as false). `LEGACY_SERVICE` users are left out unless
  `INCLUDE_LEGACY_SERVICE_USERS` is 1; their old passwords show up in AC_STALE_KEYS.
- **Context:** Snowflake is phasing out password-only sign-in in stages that are rolled out account
  by account. I do not assume where this account stands; the Strong Authentication Hub in Snowsight
  shows its dates.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/users,
  https://docs.snowflake.com/en/user-guide/security-mfa,
  https://docs.snowflake.com/en/user-guide/security-mfa-rollout,
  https://docs.snowflake.com/en/user-guide/admin-user-management,
  https://docs.snowflake.com/en/user-guide/trust-center/overview
- **What Snowflake already shows for free:** Trust Center Security Essentials checks MFA enrolment
  of password users, on by default and free for scheduled runs. This is the one access check that
  mostly repeats a free one; it adds the admin flag and the bypass date.

### AC_STALE_USERS: Active users with no successful login in 90 days

- **Reads:** `USERS` (`CREATED_ON`, `LAST_SUCCESS_LOGIN`, `DISABLED`, `DELETED_ON`, the three
  credential flags).
- **Fires when:** an active user was created more than `USAGE_LOOKBACK_DAYS` (90) ago and
  `LAST_SUCCESS_LOGIN` is empty or older than that. **Medium** when the user still has a password,
  a key pair or an access token on record, otherwise **low**.
- **Limits:** `LAST_SUCCESS_LOGIN` can lag by two hours, can differ from `SHOW USERS`, and is empty
  when the last login is older than the one-year history, so "no login on record" may mean never or
  more than a year ago. I use this column and not `LOGIN_HISTORY`, whose `IS_SUCCESS` values are
  not printed in the documentation.
- **Suggested statement:** a commented `ALTER USER ... SET DISABLED = TRUE`.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/users,
  https://docs.snowflake.com/en/user-guide/admin-user-management,
  https://docs.snowflake.com/en/user-guide/trust-center/overview
- **What Snowflake already covers:** the Trust Center CIS Benchmarks scanner "Ensure that users who
  did not log in for 90 days are disabled". That package has to be enabled first, and its runs use
  serverless credits.

### AC_STALE_KEYS: Keys, tokens and passwords that are unused, expired or old

- **Reads:** `CREDENTIALS` (`TYPE` in `KEYPAIR`, `PAT`; `STATUS`, `CREATED_ON`, `LAST_USED_ON`,
  `EXPIRATION_DATE`; never the key fingerprint), `USERS` (`HAS_PASSWORD`, `PASSWORD_LAST_SET_TIME`).
- **Fires when,** for an active user:
  - a key pair or programmatic access token is `ACTIVE`, was created more than
    `USAGE_LOOKBACK_DAYS` (90) ago, and was last used before that or never (**medium**);
  - a key pair or token has `STATUS = 'EXPIRED'` or an `EXPIRATION_DATE` in the past and is still
    present (**low**);
  - a password was last set more than `PASSWORD_MAX_AGE_DAYS` (365) ago (**low**).
- **About the 365 days:** Snowflake's documentation gives no rotation interval for key pairs or
  passwords and says to follow your own policy. 365 is a default so that the list is not empty;
  set the parameter to your own number. The 180-day figure some people quote is from the CIS
  benchmark, not from Snowflake.
- **Limits:** the `CREDENTIALS` view does not include deleted credentials, and the documentation
  does not say whether key pairs set through the older `RSA_PUBLIC_KEY` user property appear in it;
  for those, `DESCRIBE USER` shows when the key was set. If the view is not visible, only password
  age is checked and Coverage says so.
- **Docs:** https://docs.snowflake.com/en/sql-reference/account-usage/credentials,
  https://docs.snowflake.com/en/sql-reference/account-usage/users,
  https://docs.snowflake.com/en/user-guide/key-pair-auth,
  https://docs.snowflake.com/en/user-guide/programmatic-access-tokens
- **What Snowflake already shows for free:** `SHOW USER KEY PAIRS` and the token list per user. I
  found no account-wide report of unused keys in the documentation I read on 2026-12-01.
