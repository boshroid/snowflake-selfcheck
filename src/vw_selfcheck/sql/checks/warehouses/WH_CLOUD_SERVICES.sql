-- @id: WH_CLOUD_SERVICES
-- @title: Cloud services billed above the 10% allowance
-- @category: warehouses
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.METERING_DAILY_HISTORY
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY Without it the list of warehouses with the highest cloud services share is left out.
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY Without it the list of query types that use the most cloud services is left out.
-- @summary: Cloud services (compiling queries, metadata, SHOW commands, logins) are billed only on days when
-- @summary: they exceed 10% of that day's warehouse compute. This is what was actually billed above the
-- @summary: allowance. The usual causes are very many small or metadata-only statements, heavy use of
-- @summary: INFORMATION_SCHEMA, tools that poll with SHOW commands, and very complex queries. The estimate
-- @summary: is the whole billed amount; how much of it can be removed depends on the cause.
-- @docs: https://docs.snowflake.com/en/user-guide/cost-understanding-compute
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history
-- @overlaps: Snowsight cost management shows cloud services as a service type in its consumption charts. It does not list the warehouses and query types behind the billed part.
--
-- Estimate = sum over days of (CREDITS_USED_CLOUD_SERVICES + CREDITS_ADJUSTMENT_CLOUD_SERVICES),
-- scaled to a 30-day month. One row, and only when something was billed.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS,
         0.01 AS MIN_BILLED_CREDITS_MONTH    -- stay quiet below this
),
win AS (
  SELECT DATEADD('day', -LOOKBACK_DAYS, DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())))) AS WIN_START,
         DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()))) AS WIN_END,
         30.0 / LOOKBACK_DAYS AS TO_MONTH
  FROM params
),
daily AS (
  SELECT d.USAGE_DATE,
         SUM(d.CREDITS_USED_CLOUD_SERVICES) AS USED_CLOUD_SERVICES,
         SUM(d.CREDITS_USED_CLOUD_SERVICES + d.CREDITS_ADJUSTMENT_CLOUD_SERVICES) AS BILLED_CLOUD_SERVICES
  FROM SNOWFLAKE.ACCOUNT_USAGE.METERING_DAILY_HISTORY d
  CROSS JOIN win
  WHERE d.USAGE_DATE >= TO_DATE(win.WIN_START) AND d.USAGE_DATE < TO_DATE(win.WIN_END)
  GROUP BY d.USAGE_DATE
),
total AS (
  SELECT SUM(USED_CLOUD_SERVICES) AS USED_CLOUD_SERVICES,
         SUM(BILLED_CLOUD_SERVICES) AS BILLED_CLOUD_SERVICES,
         COUNT_IF(BILLED_CLOUD_SERVICES > 0) AS DAYS_OVER
  FROM daily
),
wh_ranked AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY>
    SELECT m.WAREHOUSE_NAME,
           SUM(m.CREDITS_USED_CLOUD_SERVICES) AS CLOUD_SERVICES_CREDITS,
           CAST(ROUND(100 * SUM(m.CREDITS_USED_CLOUD_SERVICES) / NULLIF(SUM(m.CREDITS_USED_COMPUTE), 0), 0) AS INTEGER) AS RATIO_PERCENT,
           ROW_NUMBER() OVER (ORDER BY SUM(m.CREDITS_USED_CLOUD_SERVICES) / NULLIF(SUM(m.CREDITS_USED_COMPUTE), 0) DESC NULLS LAST, m.WAREHOUSE_NAME) AS RN
    FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY m
    CROSS JOIN win
    WHERE m.START_TIME >= win.WIN_START AND m.START_TIME < win.WIN_END AND m.WAREHOUSE_ID > 0
    GROUP BY m.WAREHOUSE_NAME
    HAVING SUM(m.CREDITS_USED_CLOUD_SERVICES) > 0
    --<else>
    -- SELECT NULL::VARCHAR AS WAREHOUSE_NAME, NULL::NUMBER AS CLOUD_SERVICES_CREDITS, NULL::NUMBER AS RATIO_PERCENT, NULL::NUMBER AS RN FROM params WHERE 1 = 0
    --</optional>
),
wh_top AS (
  SELECT NULLIF(LISTAGG(WAREHOUSE_NAME || ' ' || TO_VARCHAR(RATIO_PERCENT) || '% of its compute (' || TO_VARCHAR(CAST(ROUND(CLOUD_SERVICES_CREDITS, 1) AS NUMBER(18, 1))) || ' credits)', '; ')
           WITHIN GROUP (ORDER BY RN), '') AS TOP_WAREHOUSES
  FROM wh_ranked
  WHERE RN <= 3
),
qt_ranked AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY>
    SELECT q.QUERY_TYPE,
           SUM(q.CREDITS_USED_CLOUD_SERVICES) AS CLOUD_SERVICES_CREDITS,
           ROW_NUMBER() OVER (ORDER BY SUM(q.CREDITS_USED_CLOUD_SERVICES) DESC, q.QUERY_TYPE) AS RN
    FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY q
    CROSS JOIN win
    WHERE q.START_TIME >= win.WIN_START AND q.START_TIME < win.WIN_END
    GROUP BY q.QUERY_TYPE
    HAVING SUM(q.CREDITS_USED_CLOUD_SERVICES) > 0
    --<else>
    -- SELECT NULL::VARCHAR AS QUERY_TYPE, NULL::NUMBER AS CLOUD_SERVICES_CREDITS, NULL::NUMBER AS RN FROM params WHERE 1 = 0
    --</optional>
),
qt_top AS (
  SELECT NULLIF(LISTAGG(QUERY_TYPE || ' (' || TO_VARCHAR(CAST(ROUND(CLOUD_SERVICES_CREDITS, 1) AS NUMBER(18, 1))) || ' credits)', '; ')
           WITHIN GROUP (ORDER BY RN), '') AS TOP_QUERY_TYPES
  FROM qt_ranked
  WHERE RN <= 3
)
SELECT 'This account' AS ENTITY,
       ROUND(t.BILLED_CLOUD_SERVICES * win.TO_MONTH, 2) AS EST_UNITS_MONTH,
       'Cloud services went over the daily 10% allowance on ' || TO_VARCHAR(t.DAYS_OVER) || ' day(s) in the window.' AS DETAIL,
       t.DAYS_OVER AS DAYS_OVER_ALLOWANCE,
       ROUND(t.USED_CLOUD_SERVICES, 2) AS CLOUD_SERVICES_CREDITS_USED_IN_WINDOW,
       ROUND(t.BILLED_CLOUD_SERVICES, 2) AS CLOUD_SERVICES_CREDITS_BILLED_IN_WINDOW,
       wt.TOP_WAREHOUSES AS TOP_WAREHOUSES_BY_CLOUD_SERVICES_SHARE,
       qt.TOP_QUERY_TYPES AS TOP_QUERY_TYPES_BY_CLOUD_SERVICES
FROM total t
CROSS JOIN win
CROSS JOIN params p
CROSS JOIN wh_top wt
CROSS JOIN qt_top qt
WHERE t.BILLED_CLOUD_SERVICES * win.TO_MONTH >= p.MIN_BILLED_CREDITS_MONTH
;
