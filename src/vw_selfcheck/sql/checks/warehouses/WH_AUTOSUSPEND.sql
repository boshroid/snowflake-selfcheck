-- @id: WH_AUTOSUSPEND
-- @title: Auto-suspend is off or longer than 5 minutes
-- @category: warehouses
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY
-- @needs_show: WAREHOUSES
-- @dedup_pool: warehouse_idle
-- @dedup_order: 10
-- @summary: Idle credits are compute credits the warehouse was billed for while no query was running.
-- @summary: I estimate how many of them a 60-second auto-suspend would have avoided.
-- @summary: Trade-off: the warehouse cache is dropped every time the warehouse suspends, so the first
-- @summary: queries after a resume can run slower, and each resume is billed for at least 60 seconds.
-- @summary: If the workload has regular gaps of a few minutes, pick a value just above the gap instead of 60.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/warehouse_metering_history
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-considerations
-- @docs: https://docs.snowflake.com/en/user-guide/cost-understanding-compute
-- @overlaps: Snowsight Optimization insights flags warehouses that are idle more than 50% of their active time. It does not put a credit figure on a specific auto-suspend value.
--
-- Worksheet use: run  SHOW WAREHOUSES;  immediately before this statement.
-- Estimate = idle credits x (1 - TARGET_AUTO_SUSPEND_S / auto_suspend), or idle credits x
-- NEVER_SUSPEND_FACTOR when auto-suspend is off, scaled to a 30-day month.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,           -- days of history, ending at the last complete UTC day
         6 AS LAG_HOURS,                -- attribution can lag this long, so newer hours are skipped
         300 AS MAX_AUTO_SUSPEND_S,     -- flag auto-suspend above this many seconds
         60 AS TARGET_AUTO_SUSPEND_S,   -- the value the estimate assumes
         0.9 AS NEVER_SUSPEND_FACTOR    -- share of idle credits counted when auto-suspend is off
),
win AS (
  SELECT DATEADD('day', -LOOKBACK_DAYS, DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())))) AS WIN_START,
         DATE_TRUNC('day', DATEADD('hour', -LAG_HOURS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()))) AS WIN_END,
         30.0 / LOOKBACK_DAYS AS TO_MONTH
  FROM params
),
wh_config AS (
    --<wh_config>
    SELECT "name" AS WAREHOUSE_NAME, "type" AS WAREHOUSE_TYPE, "size" AS WAREHOUSE_SIZE, "min_cluster_count" AS MIN_CLUSTER_COUNT,
           "max_cluster_count" AS MAX_CLUSTER_COUNT, "auto_suspend" AS AUTO_SUSPEND, "scaling_policy" AS SCALING_POLICY,
           "resource_constraint" AS RESOURCE_CONSTRAINT, "generation" AS GENERATION, "enable_query_acceleration" AS ENABLE_QAS
    FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))     -- run SHOW WAREHOUSES; immediately before this statement
    --</wh_config>
),
metering AS (
  SELECT m.WAREHOUSE_NAME,
         SUM(m.CREDITS_USED_COMPUTE) AS COMPUTE_CREDITS,
         GREATEST(SUM(m.CREDITS_USED_COMPUTE) - SUM(m.CREDITS_ATTRIBUTED_COMPUTE_QUERIES), 0) AS IDLE_CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY m
  CROSS JOIN win
  WHERE m.START_TIME >= win.WIN_START AND m.START_TIME < win.WIN_END AND m.WAREHOUSE_ID > 0
  GROUP BY m.WAREHOUSE_NAME
)
SELECT w.WAREHOUSE_NAME AS ENTITY,
       ROUND(m.IDLE_CREDITS * win.TO_MONTH
             * IFF(COALESCE(w.AUTO_SUSPEND, 0) = 0, p.NEVER_SUSPEND_FACTOR, 1 - p.TARGET_AUTO_SUSPEND_S / w.AUTO_SUSPEND), 2) AS EST_UNITS_MONTH,
       'ALTER WAREHOUSE "' || REPLACE(w.WAREHOUSE_NAME, '"', '""') || '" SET AUTO_SUSPEND = 60;' AS FIX_SQL,
       IFF(COALESCE(w.AUTO_SUSPEND, 0) = 0,
           'Auto-suspend is off, so this warehouse runs until someone suspends it.',
           'Auto-suspend is ' || TO_VARCHAR(w.AUTO_SUSPEND) || ' seconds.') AS DETAIL,
       w.AUTO_SUSPEND AS AUTO_SUSPEND_SECONDS,
       w.WAREHOUSE_SIZE AS WAREHOUSE_SIZE,
       ROUND(m.COMPUTE_CREDITS, 2) AS COMPUTE_CREDITS_IN_WINDOW,
       ROUND(m.IDLE_CREDITS, 2) AS IDLE_CREDITS_IN_WINDOW,
       ROUND(100 * m.IDLE_CREDITS / NULLIF(m.COMPUTE_CREDITS, 0), 1) AS IDLE_PERCENT
FROM wh_config w
JOIN metering m ON m.WAREHOUSE_NAME = w.WAREHOUSE_NAME
CROSS JOIN params p
CROSS JOIN win
WHERE UPPER(COALESCE(w.WAREHOUSE_TYPE, 'STANDARD')) NOT IN ('ADAPTIVE', 'INTERACTIVE')
  AND (COALESCE(w.AUTO_SUSPEND, 0) = 0 OR w.AUTO_SUSPEND > p.MAX_AUTO_SUSPEND_S)
  AND m.IDLE_CREDITS > 0
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
