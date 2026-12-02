-- @id: WH_IDLE
-- @title: A large share of the warehouse bill is idle time
-- @category: warehouses
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_EVENTS_HISTORY Without it the resume count is left out.
-- @needs_show: WAREHOUSES optional
-- @dedup_pool: warehouse_idle
-- @dedup_order: 20
-- @summary: This covers warehouses that WH_AUTOSUSPEND did not flag. When I cannot see the warehouse
-- @summary: settings, I assume half of the idle credits are avoidable and say so. When auto-suspend is
-- @summary: already 5 minutes or less, I give no dollar estimate: the idle time then comes from short gaps
-- @summary: between queries and from the 60-second minimum billed on every resume, and the fix is a
-- @summary: scheduling question (batch the work, or share a warehouse), not a setting.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/warehouse_metering_history
-- @docs: https://docs.snowflake.com/en/user-guide/cost-understanding-compute
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/warehouse_events_history
-- @overlaps: Snowsight Optimization insights flags warehouses idle more than 50% of active time. This check starts at 25% and shows the idle credits.
--
-- Worksheet use: run  SHOW WAREHOUSES;  immediately before this statement.
-- If SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_EVENTS_HISTORY is not visible to your role, swap the two
-- branches of the optional block by hand (comment the first, uncomment the second).
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS,
         300 AS MAX_AUTO_SUSPEND_S,        -- above this the warehouse belongs to WH_AUTOSUSPEND
         25 AS MIN_IDLE_PERCENT,           -- idle credits as a percent of compute credits
         1 AS MIN_IDLE_CREDITS_MONTH,      -- ignore warehouses with less idle than this
         0.5 AS UNKNOWN_CONFIG_FACTOR      -- share of idle assumed avoidable when settings are not visible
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
  -- CREDITS_ATTRIBUTED_COMPUTE_QUERIES is NULL for Adaptive warehouses; those drop out below.
  SELECT m.WAREHOUSE_NAME,
         SUM(m.CREDITS_USED_COMPUTE) AS COMPUTE_CREDITS,
         SUM(m.CREDITS_ATTRIBUTED_COMPUTE_QUERIES) AS QUERY_CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY m
  CROSS JOIN win
  WHERE m.START_TIME >= win.WIN_START AND m.START_TIME < win.WIN_END AND m.WAREHOUSE_ID > 0
  GROUP BY m.WAREHOUSE_NAME
),
idle AS (
  SELECT WAREHOUSE_NAME, COMPUTE_CREDITS, GREATEST(COMPUTE_CREDITS - QUERY_CREDITS, 0) AS IDLE_CREDITS
  FROM metering
  WHERE QUERY_CREDITS IS NOT NULL AND COMPUTE_CREDITS > 0
),
resumes AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_EVENTS_HISTORY>
    SELECT e.WAREHOUSE_NAME, COUNT(*) AS RESUMES
    FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_EVENTS_HISTORY e
    CROSS JOIN win
    WHERE e."TIMESTAMP" >= win.WIN_START AND e."TIMESTAMP" < win.WIN_END
      AND e.EVENT_NAME = 'RESUME_WAREHOUSE' AND e.EVENT_STATE = 'STARTED'
    GROUP BY e.WAREHOUSE_NAME
    --<else>
    -- SELECT NULL::VARCHAR AS WAREHOUSE_NAME, NULL::NUMBER AS RESUMES FROM params WHERE 1 = 0
    --</optional>
)
SELECT i.WAREHOUSE_NAME AS ENTITY,
       ROUND(IFF(w.WAREHOUSE_NAME IS NULL, i.IDLE_CREDITS * p.UNKNOWN_CONFIG_FACTOR * win.TO_MONTH, 0), 2) AS EST_UNITS_MONTH,
       ROUND(i.IDLE_CREDITS * win.TO_MONTH, 2) AS OBSERVED_UNITS_MONTH,
       IFF(w.WAREHOUSE_NAME IS NULL,
           'Warehouse settings are not visible to this role, so I assume half of the idle credits are avoidable.',
           'Auto-suspend is already ' || TO_VARCHAR(w.AUTO_SUSPEND) || ' seconds. The idle time comes from short gaps between queries and the 60-second minimum on each resume. No dollar estimate.') AS DETAIL,
       w.AUTO_SUSPEND AS AUTO_SUSPEND_SECONDS,
       ROUND(i.COMPUTE_CREDITS, 2) AS COMPUTE_CREDITS_IN_WINDOW,
       ROUND(i.IDLE_CREDITS, 2) AS IDLE_CREDITS_IN_WINDOW,
       ROUND(100 * i.IDLE_CREDITS / i.COMPUTE_CREDITS, 1) AS IDLE_PERCENT,
       r.RESUMES AS RESUMES_IN_WINDOW
FROM idle i
LEFT JOIN wh_config w ON w.WAREHOUSE_NAME = i.WAREHOUSE_NAME
LEFT JOIN resumes r ON r.WAREHOUSE_NAME = i.WAREHOUSE_NAME
CROSS JOIN params p
CROSS JOIN win
WHERE 100 * i.IDLE_CREDITS / i.COMPUTE_CREDITS >= p.MIN_IDLE_PERCENT
  AND i.IDLE_CREDITS * win.TO_MONTH >= p.MIN_IDLE_CREDITS_MONTH
  AND (w.WAREHOUSE_NAME IS NULL
       OR (UPPER(COALESCE(w.WAREHOUSE_TYPE, 'STANDARD')) NOT IN ('ADAPTIVE', 'INTERACTIVE')
           AND w.AUTO_SUSPEND > 0 AND w.AUTO_SUSPEND <= p.MAX_AUTO_SUSPEND_S))
ORDER BY EST_UNITS_MONTH DESC, OBSERVED_UNITS_MONTH DESC, ENTITY
;
