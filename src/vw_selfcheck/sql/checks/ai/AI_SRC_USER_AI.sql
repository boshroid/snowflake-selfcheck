-- @id: AI_SRC_USER_AI
-- @title: Per-user roll-up credits from USER_AI_USAGE_HISTORY
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.USER_AI_USAGE_HISTORY
-- @ai_role: overlap
-- @ai_note: A per-user roll-up of service types that the feature views already hold. Never added to the total.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/user_ai_usage_history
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
  SELECT u.USER_NAME AS USER_KEY,
         NULL::VARCHAR AS WAREHOUSE_ID,
         NULL::VARCHAR AS MODEL_NAME,
         u.SERVICE_TYPE AS FUNCTION_NAME,
         0 AS SAFE_TO_SUM,
         NULL::VARCHAR AS QUERY_ID,
         1 AS REQUESTS,
         NULL::NUMBER AS TOKENS,
         u.CREDITS AS CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.USER_AI_USAGE_HISTORY u
  CROSS JOIN win
  WHERE u.USAGE_HOUR >= win.WIN_START AND u.USAGE_HOUR < win.WIN_END
)
SELECT 'Per-user roll-up' AS FEATURE,
       USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM,
       SUM(REQUESTS) AS QUERY_COUNT,
       SUM(TOKENS) AS TOKENS,
       SUM(CREDITS) AS CREDITS
FROM src
GROUP BY USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
ORDER BY CREDITS DESC NULLS LAST, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
;
