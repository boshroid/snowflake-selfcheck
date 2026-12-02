-- @id: AI_SRC_METERING
-- @title: AI service types in METERING_DAILY_HISTORY (billing cross-check)
-- @category: ai
-- @kind: source
-- @unit: ai_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.METERING_DAILY_HISTORY
-- @ai_role: metering
-- @ai_note: The billing view. It is the total the feature views should roughly add up to, never an extra to add on top.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history
-- @docs: https://docs.snowflake.com/en/sql-reference/service-types
--
-- Source query for AI_ALLIN: billed credits per AI service type, as a cross-check on the feature views.
-- Service-type names differ between doc pages, so this matches an alias set and then also keeps any
-- other service type that looks like AI (KNOWN_AI_SERVICE_TYPE = 0), so new names surface instead
-- of being dropped.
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
  SELECT UPPER(d.SERVICE_TYPE) AS SERVICE_TYPE,
         IFF(UPPER(d.SERVICE_TYPE) IN (
               'AI_SERVICES', 'AI_FUNCTIONS', 'AI_INFERENCE', 'AI_INFERENCE_TOOLS', 'AI_TRAINING',
               'AI_SENSITIVE_DATA_CLASSIFICATION', 'CORTEX_AGENTS', 'CORTEX_AI_GUARDRAILS', 'CORTEX_SEARCH',
               'BATCH_CORTEX_SEARCH', 'CORTEX_SEARCH_BATCH', 'CORTEX_SENSE', 'CORTEX_TOOLS', 'CORTEX_CODE_CLI',
               'CORTEX_CODE_SNOWSIGHT', 'CORTEX_CODE_CLI_SUBSCRIPTION', 'SNOWFLAKE_COCO', 'SNOWFLAKE_COCO_CLI',
               'SNOWFLAKE_COCO_DESKTOP', 'SNOWFLAKE_COCO_SNOWSIGHT', 'SNOWFLAKE_COWORK', 'SNOWFLAKE_INTELLIGENCE',
               'AGENT_CODE_EXECUTION'), 1, 0) AS KNOWN_AI_SERVICE_TYPE,
         d.USAGE_DATE AS USAGE_DATE,
         d.CREDITS_USED AS CREDITS_USED,
         d.CREDITS_BILLED AS CREDITS_BILLED
  FROM SNOWFLAKE.ACCOUNT_USAGE.METERING_DAILY_HISTORY d
  CROSS JOIN win
  WHERE d.USAGE_DATE >= TO_DATE(win.WIN_START) AND d.USAGE_DATE < TO_DATE(win.WIN_END)
)
SELECT SERVICE_TYPE,
       KNOWN_AI_SERVICE_TYPE,
       COUNT(DISTINCT USAGE_DATE) AS DAYS_WITH_USAGE,
       SUM(CREDITS_USED) AS CREDITS_USED,
       SUM(CREDITS_BILLED) AS CREDITS_BILLED
FROM src
WHERE KNOWN_AI_SERVICE_TYPE = 1
   OR SERVICE_TYPE LIKE '%CORTEX%'
   OR SERVICE_TYPE LIKE '%COCO%'
   OR SERVICE_TYPE LIKE '%COWORK%'
   OR SERVICE_TYPE LIKE '%INTELLIGENCE%'
   OR LEFT(SERVICE_TYPE, 3) = 'AI_'
GROUP BY SERVICE_TYPE, KNOWN_AI_SERVICE_TYPE
ORDER BY CREDITS_BILLED DESC NULLS LAST, SERVICE_TYPE
;
