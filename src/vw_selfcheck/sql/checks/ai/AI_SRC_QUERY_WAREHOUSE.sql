-- @id: AI_SRC_QUERY_WAREHOUSE
-- @title: Warehouse credits of the queries that called AI functions
-- @category: ai
-- @kind: source
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AI_FUNCTIONS_USAGE_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.QUERY_ATTRIBUTION_HISTORY
-- @ai_role: warehouse
-- @ai_note: The AI views exclude warehouse credits. This is the compute attributed to the same queries, joined on QUERY_ID. Idle time and Adaptive warehouses are not in QUERY_ATTRIBUTION_HISTORY.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/query_attribution_history
-- @docs: https://docs.snowflake.com/en/user-guide/snowflake-cortex/aisql-cost
--
-- Source query for AI_ALLIN: the warehouse side of AI-function queries, by warehouse and user.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS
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
)
SELECT 'Warehouse compute for AI-function queries' AS FEATURE,
       a.USER_NAME AS USER_KEY,
       TO_VARCHAR(a.WAREHOUSE_ID) AS WAREHOUSE_ID,
       a.WAREHOUSE_NAME AS WAREHOUSE_NAME,
       COUNT(DISTINCT a.QUERY_ID) AS QUERY_COUNT,
       SUM(a.CREDITS_ATTRIBUTED_COMPUTE) AS CREDITS
FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_ATTRIBUTION_HISTORY a
JOIN ai_queries q ON q.QUERY_ID = a.QUERY_ID
CROSS JOIN win
WHERE a.START_TIME >= DATEADD('day', -1, win.WIN_START)
GROUP BY a.USER_NAME, a.WAREHOUSE_ID, a.WAREHOUSE_NAME
ORDER BY CREDITS DESC NULLS LAST, WAREHOUSE_NAME, USER_KEY
;
