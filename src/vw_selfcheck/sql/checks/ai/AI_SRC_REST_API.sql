-- @id: AI_SRC_REST_API
-- @title: Cortex REST API (direct) credits from CORTEX_REST_API_USAGE_HISTORY
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.CORTEX_REST_API_USAGE_HISTORY
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.USERS Without it users are shown by numeric id instead of name.
-- @ai_role: tokens_only
-- @ai_note: Tokens only: the reference page documents no credit column for this view. The credit figure for direct REST calls is in METERING_DAILY_HISTORY under AI_INFERENCE, together with AI Gateway usage.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/cortex_rest_api_usage_history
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
         NULL::VARCHAR AS WAREHOUSE_ID,
         u.MODEL_NAME AS MODEL_NAME,
         NULL::VARCHAR AS FUNCTION_NAME,
         0 AS SAFE_TO_SUM,
         NULL::VARCHAR AS QUERY_ID,
         1 AS REQUESTS,
         u.TOKENS AS TOKENS,
         NULL::NUMBER AS CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_REST_API_USAGE_HISTORY u
  CROSS JOIN win
  LEFT JOIN users usr ON usr.USER_ID = u.USER_ID
  WHERE u.START_TIME >= win.WIN_START AND u.START_TIME < win.WIN_END
)
SELECT 'Cortex REST API (direct)' AS FEATURE,
       USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM,
       SUM(REQUESTS) AS QUERY_COUNT,
       SUM(TOKENS) AS TOKENS,
       SUM(CREDITS) AS CREDITS
FROM src
GROUP BY USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
ORDER BY CREDITS DESC NULLS LAST, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
;
