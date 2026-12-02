-- @id: WH_MULTICLUSTER
-- @title: Multi-cluster warehouse keeps extra clusters running
-- @category: warehouses
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_LOAD_HISTORY
-- @needs_show: WAREHOUSES
-- @dedup_pool: warehouse_idle
-- @dedup_order: 40
-- @summary: A minimum cluster count above 1 keeps that many clusters billed whenever the warehouse is up,
-- @summary: whether or not there is work for them. When the minimum equals the maximum the warehouse is in
-- @summary: Maximized mode and every cluster starts with it. I count the 5-minute intervals in which the
-- @summary: whole warehouse had less than one running query and nothing queued; in those intervals the extra
-- @summary: clusters did nothing. A minimum above 1 can be a deliberate choice for availability.
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-multicluster
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-load-monitoring
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-considerations
-- @overlaps: Snowsight Optimization insights flags multi-cluster warehouses whose minimum equals the maximum. This check also covers a minimum above 1 in Auto-scale mode and estimates the credits.
--
-- Worksheet use: run  SHOW WAREHOUSES;  immediately before this statement.
-- Estimate = compute credits x (min - 1) / min x share of low-load intervals, scaled to a 30-day month.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS,
         1 AS MAX_AVG_RUNNING              -- an interval is low-load when AVG_RUNNING is under this and nothing queued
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
  SELECT m.WAREHOUSE_NAME, SUM(m.CREDITS_USED_COMPUTE) AS COMPUTE_CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY m
  CROSS JOIN win
  WHERE m.START_TIME >= win.WIN_START AND m.START_TIME < win.WIN_END AND m.WAREHOUSE_ID > 0
  GROUP BY m.WAREHOUSE_NAME
),
load AS (
  SELECT l.WAREHOUSE_NAME,
         COUNT(*) AS INTERVALS,
         COUNT_IF(l.AVG_RUNNING < p.MAX_AVG_RUNNING AND COALESCE(l.AVG_QUEUED_LOAD, 0) = 0) AS LOW_LOAD_INTERVALS
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_LOAD_HISTORY l
  CROSS JOIN win
  CROSS JOIN params p
  WHERE l.START_TIME >= win.WIN_START AND l.START_TIME < win.WIN_END
  GROUP BY l.WAREHOUSE_NAME
)
SELECT w.WAREHOUSE_NAME AS ENTITY,
       ROUND(m.COMPUTE_CREDITS * (w.MIN_CLUSTER_COUNT - 1) / w.MIN_CLUSTER_COUNT
             * l.LOW_LOAD_INTERVALS / l.INTERVALS * win.TO_MONTH, 2) AS EST_UNITS_MONTH,
       '-- ALTER WAREHOUSE "' || REPLACE(w.WAREHOUSE_NAME, '"', '""') || '" SET MIN_CLUSTER_COUNT = 1;   -- keep a higher minimum if you need it for availability' AS FIX_SQL,
       IFF(w.MIN_CLUSTER_COUNT = w.MAX_CLUSTER_COUNT,
           'Maximized mode: minimum and maximum are both ' || TO_VARCHAR(w.MIN_CLUSTER_COUNT) || ' clusters.',
           'Auto-scale mode with a minimum of ' || TO_VARCHAR(w.MIN_CLUSTER_COUNT) || ' clusters (maximum ' || TO_VARCHAR(w.MAX_CLUSTER_COUNT) || ').') AS DETAIL,
       w.MIN_CLUSTER_COUNT AS MIN_CLUSTER_COUNT,
       w.MAX_CLUSTER_COUNT AS MAX_CLUSTER_COUNT,
       w.SCALING_POLICY AS SCALING_POLICY,
       w.WAREHOUSE_SIZE AS WAREHOUSE_SIZE,
       ROUND(100 * l.LOW_LOAD_INTERVALS / l.INTERVALS, 1) AS LOW_LOAD_INTERVAL_PERCENT,
       ROUND(m.COMPUTE_CREDITS, 2) AS COMPUTE_CREDITS_IN_WINDOW
FROM wh_config w
JOIN metering m ON m.WAREHOUSE_NAME = w.WAREHOUSE_NAME
JOIN load l ON l.WAREHOUSE_NAME = w.WAREHOUSE_NAME
CROSS JOIN win
WHERE w.MIN_CLUSTER_COUNT > 1
  AND UPPER(COALESCE(w.WAREHOUSE_TYPE, 'STANDARD')) NOT IN ('ADAPTIVE', 'INTERACTIVE')
  AND l.LOW_LOAD_INTERVALS > 0
  AND m.COMPUTE_CREDITS > 0
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
