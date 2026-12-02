-- @id: WH_OVERSIZED
-- @title: Warehouse looks larger than its queries need
-- @category: warehouses
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_LOAD_HISTORY
-- @needs_show: WAREHOUSES
-- @dedup_pool: warehouse_idle warehouse_query
-- @dedup_order: 30
-- @summary: Every signal that a warehouse is working hard is absent here: no spilling to disk, no queueing,
-- @summary: short queries, and an average load under one running query. One size down halves the credits
-- @summary: per hour. The estimate is half of the compute credits and assumes run time does not double;
-- @summary: if queries take twice as long on the smaller size, the saving is zero. Test on a quiet day and
-- @summary: watch for spilling and queueing afterwards. Remote spill is ignored when query acceleration is
-- @summary: on, because acceleration itself writes a little data to remote storage.
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-load-monitoring
-- @docs: https://docs.snowflake.com/en/user-guide/performance-query-warehouse-size
-- @docs: https://docs.snowflake.com/en/user-guide/performance-query-warehouse-memory
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-overview
-- @overlaps: Snowsight Optimization insights does not include a right-sizing insight as of the docs I read on 2026-12-01.
--
-- Worksheet use: run  SHOW WAREHOUSES;  immediately before this statement.
-- Estimate = SAVING_FACTOR x compute credits, scaled to a 30-day month. The report then subtracts
-- whatever an idle finding (WH_AUTOSUSPEND, WH_IDLE) already claimed on the same warehouse.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS,
         4 AS MIN_SIZE_CREDITS_PER_HOUR,   -- 4 = MEDIUM; smaller warehouses are not considered
         200 AS MIN_QUERIES,               -- need at least this many queries to judge
         10000 AS MAX_P95_EXECUTION_MS,    -- 95th percentile execution time must be under this
         1 AS MAX_AVG_LOAD,                -- average running queries must be under this
         0.5 AS SAVING_FACTOR              -- one size down halves the rate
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
wh AS (
  SELECT WAREHOUSE_NAME, WAREHOUSE_SIZE,
         UPPER(COALESCE(TO_VARCHAR(ENABLE_QAS), 'FALSE')) = 'TRUE' AS QAS_ENABLED,
         CASE UPPER(REPLACE(WAREHOUSE_SIZE, '-', ''))
           WHEN 'XSMALL' THEN 1 WHEN 'SMALL' THEN 2 WHEN 'MEDIUM' THEN 4 WHEN 'LARGE' THEN 8 WHEN 'XLARGE' THEN 16
           WHEN '2XLARGE' THEN 32 WHEN '3XLARGE' THEN 64 WHEN '4XLARGE' THEN 128 WHEN '5XLARGE' THEN 256 WHEN '6XLARGE' THEN 512
         END AS SIZE_CREDITS_PER_HOUR
  FROM wh_config
  WHERE UPPER(COALESCE(WAREHOUSE_TYPE, 'STANDARD')) = 'STANDARD'
),
metering AS (
  SELECT m.WAREHOUSE_NAME, SUM(m.CREDITS_USED_COMPUTE) AS COMPUTE_CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY m
  CROSS JOIN win
  WHERE m.START_TIME >= win.WIN_START AND m.START_TIME < win.WIN_END AND m.WAREHOUSE_ID > 0
  GROUP BY m.WAREHOUSE_NAME
),
queries AS (
  SELECT q.WAREHOUSE_NAME,
         COUNT(*) AS QUERY_COUNT,
         SUM(COALESCE(q.BYTES_SPILLED_TO_LOCAL_STORAGE, 0)) AS LOCAL_SPILL_BYTES,
         SUM(COALESCE(q.BYTES_SPILLED_TO_REMOTE_STORAGE, 0)) AS REMOTE_SPILL_BYTES,
         SUM(COALESCE(q.QUEUED_OVERLOAD_TIME, 0)) AS QUEUED_OVERLOAD_MS,
         APPROX_PERCENTILE(q.EXECUTION_TIME, 0.95) AS P95_EXECUTION_MS
  FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY q
  CROSS JOIN win
  WHERE q.START_TIME >= win.WIN_START AND q.START_TIME < win.WIN_END
    AND q.WAREHOUSE_SIZE IS NOT NULL
  GROUP BY q.WAREHOUSE_NAME
),
load AS (
  SELECT l.WAREHOUSE_NAME, AVG(l.AVG_RUNNING) AS AVG_LOAD
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_LOAD_HISTORY l
  CROSS JOIN win
  WHERE l.START_TIME >= win.WIN_START AND l.START_TIME < win.WIN_END
  GROUP BY l.WAREHOUSE_NAME
)
SELECT w.WAREHOUSE_NAME AS ENTITY,
       ROUND(m.COMPUTE_CREDITS * p.SAVING_FACTOR * win.TO_MONTH, 2) AS EST_UNITS_MONTH,
       '-- ALTER WAREHOUSE "' || REPLACE(w.WAREHOUSE_NAME, '"', '""') || '" SET WAREHOUSE_SIZE = '''
         || CASE w.SIZE_CREDITS_PER_HOUR WHEN 4 THEN 'SMALL' WHEN 8 THEN 'MEDIUM' WHEN 16 THEN 'LARGE' WHEN 32 THEN 'XLARGE'
              WHEN 64 THEN 'XXLARGE' WHEN 128 THEN 'XXXLARGE' WHEN 256 THEN 'X4LARGE' ELSE 'X5LARGE' END
         || ''';   -- test first: one size down' AS FIX_SQL,
       'Size ' || w.WAREHOUSE_SIZE || ': ' || TO_VARCHAR(q.QUERY_COUNT) || ' queries, no spilling, no queueing, short queries and low load.' AS DETAIL,
       w.WAREHOUSE_SIZE AS WAREHOUSE_SIZE,
       q.QUERY_COUNT AS QUERIES_IN_WINDOW,
       ROUND(q.P95_EXECUTION_MS / 1000, 1) AS P95_EXECUTION_SECONDS,
       ROUND(l.AVG_LOAD, 2) AS AVG_RUNNING_LOAD,
       q.LOCAL_SPILL_BYTES AS LOCAL_SPILL_BYTES,
       q.REMOTE_SPILL_BYTES AS REMOTE_SPILL_BYTES,
       IFF(w.QAS_ENABLED, 'on', 'off') AS QUERY_ACCELERATION,
       ROUND(m.COMPUTE_CREDITS, 2) AS COMPUTE_CREDITS_IN_WINDOW
FROM wh w
JOIN metering m ON m.WAREHOUSE_NAME = w.WAREHOUSE_NAME
JOIN queries q ON q.WAREHOUSE_NAME = w.WAREHOUSE_NAME
JOIN load l ON l.WAREHOUSE_NAME = w.WAREHOUSE_NAME
CROSS JOIN params p
CROSS JOIN win
WHERE w.SIZE_CREDITS_PER_HOUR >= p.MIN_SIZE_CREDITS_PER_HOUR
  AND q.QUERY_COUNT >= p.MIN_QUERIES
  AND q.LOCAL_SPILL_BYTES = 0
  AND (q.REMOTE_SPILL_BYTES = 0 OR w.QAS_ENABLED)
  AND q.QUEUED_OVERLOAD_MS = 0
  AND q.P95_EXECUTION_MS < p.MAX_P95_EXECUTION_MS
  AND l.AVG_LOAD < p.MAX_AVG_LOAD
  AND m.COMPUTE_CREDITS > 0
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
