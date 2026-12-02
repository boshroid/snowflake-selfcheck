-- @id: AI_SRC_FUNCTIONS_LEGACY
-- @title: AI functions (legacy view) credits from CORTEX_FUNCTIONS_USAGE_HISTORY
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.CORTEX_FUNCTIONS_USAGE_HISTORY
-- @ai_role: retiring
-- @ai_note: No longer updated: data ends 2025-11-21, and the view was slated for removal on 2026-11-22. Never added to the total.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/cortex_functions_usage_history
-- @docs: https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance
--
-- Source query for the AI spend findings (AI_ALLIN, AI_DOUBLE_COUNT). It produces no finding on its own.
-- Common shape: FEATURE, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM, QUERY_COUNT,
-- TOKENS, CREDITS. CREDITS is the sum inside the window, not scaled to a month. SAFE_TO_SUM = 1 marks
-- rows that belong in a de-duplicated total; 0 marks rows that would count the same spend twice.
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
src AS (
  SELECT NULL::VARCHAR AS USER_KEY,
         TO_VARCHAR(u.WAREHOUSE_ID) AS WAREHOUSE_ID,
         u.MODEL_NAME AS MODEL_NAME,
         u.FUNCTION_NAME AS FUNCTION_NAME,
         0 AS SAFE_TO_SUM,
         NULL::VARCHAR AS QUERY_ID,
         1 AS REQUESTS,
         u.TOKENS AS TOKENS,
         u.TOKEN_CREDITS AS CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_FUNCTIONS_USAGE_HISTORY u
  CROSS JOIN win
  WHERE u.START_TIME >= win.WIN_START AND u.START_TIME < win.WIN_END
)
SELECT 'AI functions (legacy view)' AS FEATURE,
       USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM,
       SUM(REQUESTS) AS QUERY_COUNT,
       SUM(TOKENS) AS TOKENS,
       SUM(CREDITS) AS CREDITS
FROM src
GROUP BY USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
ORDER BY CREDITS DESC NULLS LAST, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
;
