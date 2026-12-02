-- @id: AI_SRC_GATEWAY
-- @title: AI Gateway credits from AI_GATEWAY_USAGE_HISTORY
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY.START_TIME The reference page documents no time column for this view, so its credits cannot be limited to the window. They are shown for all retained history and left out of the monthly total.
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.USERS Without it users are shown by numeric id instead of name.
-- @ai_role: total
-- @ai_note: Gateway-routed requests only. Direct REST API calls are in CORTEX_REST_API_USAGE_HISTORY. Not listed under any SNOWFLAKE database role in the docs, so it may need IMPORTED PRIVILEGES to be visible.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/ai_gateway_usage_history
-- @docs: https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance
--
-- Source query for the AI spend findings (AI_ALLIN, AI_DOUBLE_COUNT). It produces no finding on its own.
-- Common shape: FEATURE, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM, QUERY_COUNT,
-- TOKENS, CREDITS. As shipped there is no time filter, because the documented columns include no
-- time column. If your account's view has START_TIME, swap the two branches of the first optional
-- block (the tool does this by itself when it sees the column).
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
         NULL::VARCHAR AS MODEL_NAME,
         u.GATEWAY_NAME AS FUNCTION_NAME,
         1 AS SAFE_TO_SUM,
         NULL::VARCHAR AS QUERY_ID,
         1 AS REQUESTS,
         NULL::NUMBER AS TOKENS,
         u.CREDITS AS CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY u
  CROSS JOIN win
  LEFT JOIN users usr ON usr.USER_ID = u.USER_ID
  WHERE u.CREDITS IS NOT NULL
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY.START_TIME>
    -- AND u.START_TIME >= win.WIN_START AND u.START_TIME < win.WIN_END
    --<else>
    AND win.WIN_END IS NOT NULL
    --</optional>
)
SELECT 'AI Gateway' AS FEATURE,
       USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM,
       SUM(REQUESTS) AS QUERY_COUNT,
       SUM(TOKENS) AS TOKENS,
       SUM(CREDITS) AS CREDITS
FROM src
GROUP BY USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
ORDER BY CREDITS DESC NULLS LAST, USER_KEY, WAREHOUSE_ID, MODEL_NAME, FUNCTION_NAME, SAFE_TO_SUM
;
