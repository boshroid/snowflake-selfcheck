-- @id: AI_SRC_AISQL
-- @title: AI functions credits from CORTEX_AISQL_USAGE_HISTORY
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AISQL_USAGE_HISTORY
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.USERS Without it users are shown by numeric id instead of name.
-- @ai_role: retiring
-- @ai_note: Slated for deprecation on 2027-01-15. It repeats the AI functions view from 2026-01-05 on, so only rows before that date are flagged SAFE_TO_SUM = 1. A date cut-over, never a union.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/cortex_aisql_usage_history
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
users AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.USERS>
    SELECT TO_VARCHAR(USER_ID) AS USER_ID, MAX(NAME) AS USER_NAME
    FROM SNOWFLAKE.ACCOUNT_USAGE.USERS
    GROUP BY USER_ID
    --<else>
    -- SELECT NULL::VARCHAR AS USER_ID, NULL::VARCHAR AS USER_NAME FROM params WHERE 1 = 0
    --</optional>
),
src AS (
  SELECT COALESCE(usr.USER_NAME, 'user id ' || u.USER_ID) AS USER_KEY,
         u.WAREHOUSE_ID AS WAREHOUSE_ID,
         u.MODEL_NAME AS MODEL_NAME,
         u.FUNCTION_NAME AS FUNCTION_NAME,
         IFF(u.USAGE_TIME < '2026-01-05T00:00:00+00:00'::TIMESTAMP_TZ, 1, 0) AS SAFE_TO_SUM,
         u.QUERY_ID AS QUERY_ID,
         1 AS REQUESTS,
         u.TOKENS AS TOKENS,
         u.TOKEN_CREDITS AS CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_AISQL_USAGE_HISTORY u
  CROSS JOIN win
  LEFT JOIN users usr ON usr.USER_ID = u.USER_ID
  WHERE u.USAGE_TIME >= win.WIN_START AND u.USAGE_TIME < win.WIN_END
)
SELECT 'AI functions' AS FEATURE,
       USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM,
       COUNT(DISTINCT QUERY_ID) AS QUERY_COUNT,
       SUM(TOKENS) AS TOKENS,
       SUM(CREDITS) AS CREDITS
FROM src
GROUP BY USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
ORDER BY CREDITS DESC NULLS LAST, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
;
