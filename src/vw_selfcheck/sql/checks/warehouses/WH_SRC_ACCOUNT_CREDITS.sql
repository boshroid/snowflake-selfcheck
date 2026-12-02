-- @id: WH_SRC_ACCOUNT_CREDITS
-- @title: Credits billed to the account (for the headline percentage)
-- @category: warehouses
-- @kind: source
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.METERING_DAILY_HISTORY
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history
-- @docs: https://docs.snowflake.com/en/sql-reference/service-types
--
-- Source query for the headline: every credit billed in the window, split into AI service types
-- (priced per AI credit) and everything else (priced per Platform credit). It makes no finding.
-- The AI service types are the same alias set and the same name patterns as AI_SRC_METERING.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS
),
win AS (
  SELECT DATEADD('day', -LOOKBACK_DAYS, DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())))) AS WIN_START,
         DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()))) AS WIN_END
  FROM params
),
src AS (
  SELECT d.USAGE_DATE AS USAGE_DATE,
         d.CREDITS_BILLED AS CREDITS_BILLED,
         IFF(UPPER(d.SERVICE_TYPE) IN (
               'AI_SERVICES', 'AI_FUNCTIONS', 'AI_INFERENCE', 'AI_INFERENCE_TOOLS', 'AI_TRAINING',
               'AI_SENSITIVE_DATA_CLASSIFICATION', 'CORTEX_AGENTS', 'CORTEX_AI_GUARDRAILS', 'CORTEX_SEARCH',
               'BATCH_CORTEX_SEARCH', 'CORTEX_SEARCH_BATCH', 'CORTEX_SENSE', 'CORTEX_TOOLS', 'CORTEX_CODE_CLI',
               'CORTEX_CODE_SNOWSIGHT', 'CORTEX_CODE_CLI_SUBSCRIPTION', 'SNOWFLAKE_COCO', 'SNOWFLAKE_COCO_CLI',
               'SNOWFLAKE_COCO_DESKTOP', 'SNOWFLAKE_COCO_SNOWSIGHT', 'SNOWFLAKE_COWORK', 'SNOWFLAKE_INTELLIGENCE',
               'AGENT_CODE_EXECUTION')
             OR UPPER(d.SERVICE_TYPE) LIKE '%CORTEX%'
             OR UPPER(d.SERVICE_TYPE) LIKE '%COCO%'
             OR UPPER(d.SERVICE_TYPE) LIKE '%COWORK%'
             OR UPPER(d.SERVICE_TYPE) LIKE '%INTELLIGENCE%'
             OR LEFT(UPPER(d.SERVICE_TYPE), 3) = 'AI_', 1, 0) AS IS_AI
  FROM SNOWFLAKE.ACCOUNT_USAGE.METERING_DAILY_HISTORY d
  CROSS JOIN win
  WHERE d.USAGE_DATE >= TO_DATE(win.WIN_START) AND d.USAGE_DATE < TO_DATE(win.WIN_END)
)
SELECT COUNT(DISTINCT USAGE_DATE) AS DAYS_SEEN,
       ROUND(COALESCE(SUM(IFF(IS_AI = 0, CREDITS_BILLED, 0)), 0), 2) AS PLATFORM_CREDITS_BILLED,
       ROUND(COALESCE(SUM(IFF(IS_AI = 1, CREDITS_BILLED, 0)), 0), 2) AS AI_CREDITS_BILLED
FROM src
;
