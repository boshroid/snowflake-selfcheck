-- @id: AI_LARGE_WAREHOUSE
-- @title: AI functions called from a warehouse larger than MEDIUM
-- @category: ai
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AI_FUNCTIONS_USAGE_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.QUERY_ATTRIBUTION_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
-- @dedup_pool: warehouse_query
-- @dedup_order: 50
-- @summary: Snowflake's cost guidance for AI functions says a warehouse larger than needed does not make
-- @summary: these calls faster and only adds cost, and it recommends a size no larger than MEDIUM. The
-- @summary: guidance may change as the functions evolve. The estimate re-prices the
-- @summary: warehouse credits attributed to these queries at the MEDIUM rate. If the same query also does
-- @summary: heavy joins or scans, it may need the larger size for that part, so check before moving it.
-- @docs: https://docs.snowflake.com/en/user-guide/snowflake-cortex/aisql-cost
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/cortex_ai_functions_usage_history
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/query_attribution_history
--
-- Estimate = attributed warehouse credits of those queries x (1 - TARGET_CREDITS_PER_HOUR / credits
-- per hour of the size they ran on), scaled to a 30-day month. The ratio is the same for Gen1 and
-- Gen2, because the Gen2 multiplier is uniform across sizes.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS,
         4 AS TARGET_CREDITS_PER_HOUR      -- 4 = MEDIUM, the largest size the guidance recommends
),
win AS (
  SELECT DATEADD('day', -LOOKBACK_DAYS, DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())))) AS WIN_START,
         DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()))) AS WIN_END,
         30.0 / LOOKBACK_DAYS AS TO_MONTH
  FROM params
),
ai_queries AS (
  SELECT DISTINCT u.QUERY_ID
  FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AI_FUNCTIONS_USAGE_HISTORY u
  CROSS JOIN win
  WHERE u.START_TIME >= win.WIN_START AND u.START_TIME < win.WIN_END AND u.QUERY_ID IS NOT NULL
),
sized AS (
  SELECT qh.QUERY_ID, qh.WAREHOUSE_NAME, qh.WAREHOUSE_SIZE,
         CASE UPPER(REPLACE(qh.WAREHOUSE_SIZE, '-', ''))
           WHEN 'XSMALL' THEN 1 WHEN 'SMALL' THEN 2 WHEN 'MEDIUM' THEN 4 WHEN 'LARGE' THEN 8 WHEN 'XLARGE' THEN 16
           WHEN '2XLARGE' THEN 32 WHEN '3XLARGE' THEN 64 WHEN '4XLARGE' THEN 128 WHEN '5XLARGE' THEN 256 WHEN '6XLARGE' THEN 512
         END AS SIZE_CREDITS_PER_HOUR
  FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY qh
  JOIN ai_queries q ON q.QUERY_ID = qh.QUERY_ID
  CROSS JOIN win
  WHERE qh.START_TIME >= DATEADD('day', -1, win.WIN_START)
),
attributed AS (
  SELECT a.QUERY_ID, SUM(a.CREDITS_ATTRIBUTED_COMPUTE) AS WAREHOUSE_CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_ATTRIBUTION_HISTORY a
  JOIN ai_queries q ON q.QUERY_ID = a.QUERY_ID
  CROSS JOIN win
  WHERE a.START_TIME >= DATEADD('day', -1, win.WIN_START)
  GROUP BY a.QUERY_ID
)
SELECT s.WAREHOUSE_NAME AS ENTITY,
       ROUND(SUM(a.WAREHOUSE_CREDITS) * (1 - p.TARGET_CREDITS_PER_HOUR / s.SIZE_CREDITS_PER_HOUR) * win.TO_MONTH, 2) AS EST_UNITS_MONTH,
       TO_VARCHAR(COUNT(*)) || ' AI-function queries ran on this ' || s.WAREHOUSE_SIZE || ' warehouse. Snowflake recommends MEDIUM or smaller for these calls.' AS DETAIL,
       s.WAREHOUSE_SIZE AS WAREHOUSE_SIZE,
       COUNT(*) AS AI_FUNCTION_QUERIES,
       ROUND(SUM(a.WAREHOUSE_CREDITS), 2) AS WAREHOUSE_CREDITS_OF_THOSE_QUERIES
FROM sized s
JOIN attributed a ON a.QUERY_ID = s.QUERY_ID
CROSS JOIN params p
CROSS JOIN win
WHERE s.SIZE_CREDITS_PER_HOUR > p.TARGET_CREDITS_PER_HOUR
GROUP BY s.WAREHOUSE_NAME, s.WAREHOUSE_SIZE, s.SIZE_CREDITS_PER_HOUR, p.TARGET_CREDITS_PER_HOUR, win.TO_MONTH
HAVING SUM(a.WAREHOUSE_CREDITS) > 0
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
