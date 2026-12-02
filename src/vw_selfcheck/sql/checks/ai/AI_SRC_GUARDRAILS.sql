-- @id: AI_SRC_GUARDRAILS
-- @title: Cortex AI Guardrails credits from CORTEX_AI_GUARDRAILS_USAGE_HISTORY
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AI_GUARDRAILS_USAGE_HISTORY
-- @ai_role: total
-- @ai_note: On the docs list of views for total cost. The docs do not say whether these credits are also inside the parent agent or CoCo request.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/cortex_ai_guardrails_usage_history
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
         u.AGENTIC_SOURCE AS FUNCTION_NAME,
         1 AS SAFE_TO_SUM,
         NULL::VARCHAR AS QUERY_ID,
         1 AS REQUESTS,
         u.TOKENS AS TOKENS,
         u.TOKEN_CREDITS AS CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AI_GUARDRAILS_USAGE_HISTORY u
  CROSS JOIN win
  WHERE u.USAGE_TIME >= win.WIN_START AND u.USAGE_TIME < win.WIN_END
)
SELECT 'Cortex AI Guardrails' AS FEATURE,
       USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM,
       SUM(REQUESTS) AS QUERY_COUNT,
       SUM(TOKENS) AS TOKENS,
       SUM(CREDITS) AS CREDITS
FROM src
GROUP BY USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
ORDER BY CREDITS DESC NULLS LAST, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
;
