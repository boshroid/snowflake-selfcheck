-- @id: ST_SRC_ACCOUNT_STORAGE
-- @title: Average stored bytes of the account (for the headline percentage)
-- @category: storage
-- @kind: source
-- @unit: storage_tb
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.STORAGE_USAGE
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/storage_usage
-- @docs: https://docs.snowflake.com/en/user-guide/cost-understanding-data-storage
--
-- Source query for the headline: the daily average of table, stage and Fail-safe bytes over the
-- window, in TB (1 TB = 1024^4 bytes). It makes no finding. STORAGE_USAGE is measured differently
-- from the invoice, so this is a scale for the headline percentage, not the billed amount.
-- Hybrid table storage is priced differently and is left out.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS
),
win AS (
  SELECT DATEADD('day', -LOOKBACK_DAYS, DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())))) AS WIN_START,
         DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()))) AS WIN_END
  FROM params
)
SELECT COUNT(*) AS DAYS_SEEN,
       ROUND(AVG(COALESCE(s.STORAGE_BYTES, 0) + COALESCE(s.STAGE_BYTES, 0) + COALESCE(s.FAILSAFE_BYTES, 0)) / POWER(1024, 4), 3) AS AVERAGE_TB
FROM SNOWFLAKE.ACCOUNT_USAGE.STORAGE_USAGE s
CROSS JOIN win
WHERE s.USAGE_DATE >= TO_DATE(win.WIN_START) AND s.USAGE_DATE < TO_DATE(win.WIN_END)
;
