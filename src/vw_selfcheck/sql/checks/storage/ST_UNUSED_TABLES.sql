-- @id: ST_UNUSED_TABLES
-- @title: Tables with no recorded read or write in 90 days
-- @category: storage
-- @unit: storage_tb
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLE_STORAGE_METRICS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLES
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY ACCESS_HISTORY needs Enterprise Edition or higher
-- @dedup_pool: table_time_travel table_failsafe
-- @dedup_order: 10
-- @summary: These tables are at least 1 GB, were created more than 90 days ago, and appear in no
-- @summary: ACCESS_HISTORY row of the last 90 days, neither as an object read (directly or underneath a
-- @summary: view) nor as an object written. "No recorded read or write" is not proof that nobody needs the
-- @summary: table. ACCESS_HISTORY does not record queries that failed, reads made by a data-sharing consumer
-- @summary: in their own account, or replication, and a table used once a quarter or kept for disaster
-- @summary: recovery looks the same as a forgotten one. The estimate is what the table stores today (active,
-- @summary: Time Travel and Fail-safe bytes). Dropping it frees the active bytes after the Time Travel and
-- @summary: Fail-safe periods have passed, not on the same day. Bytes kept because a clone still points at
-- @summary: them are shown and are not part of the estimate.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/access_history
-- @docs: https://docs.snowflake.com/en/user-guide/access-history
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/table_storage_metrics
-- @docs: https://docs.snowflake.com/en/user-guide/cost-insights
-- @overlaps: Snowsight Optimization insights lists "Large tables that are never queried" (not queried in the last week) and "Tables over 100 GB from which data is written but not read". This check uses a 90-day window, starts at 1 GB, and puts a storage figure on each table.
--
-- Estimate = (ACTIVE_BYTES + TIME_TRAVEL_BYTES + FAILSAFE_BYTES) in TB (1 TB = 1024^4 bytes).
-- A table counts as used when its id or its full name appears in BASE_OBJECTS_ACCESSED,
-- DIRECT_OBJECTS_ACCESSED or OBJECTS_MODIFIED of any query in the window.
-- If ACCESS_HISTORY returns no rows at all for the window, the check lists no table and says so:
-- an empty history is no evidence.
-- Left out: dropped tables, the SNOWFLAKE database, personal databases (USER$...), Iceberg tables
-- (their bytes can sit on your own cloud storage, which Snowflake does not bill).
WITH params AS (
  SELECT 90 AS USAGE_LOOKBACK_DAYS,     -- no recorded read or write for this many days
         1 AS MIN_GB                    -- ignore tables that store less than this (active + Time Travel + Fail-safe)
),
win AS (
  SELECT DATEADD('day', -USAGE_LOOKBACK_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS USAGE_START
  FROM params
),
ah AS (
  SELECT a.DIRECT_OBJECTS_ACCESSED, a.BASE_OBJECTS_ACCESSED, a.OBJECTS_MODIFIED
  FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY a
  CROSS JOIN win
  WHERE a.QUERY_START_TIME >= win.USAGE_START
),
history AS (
  SELECT COUNT(*) AS QUERIES_RECORDED FROM ah
),
touched AS (
  --<duckdb: access_history_objects>
  SELECT TRY_TO_NUMBER(f.VALUE:"objectId"::VARCHAR) AS OBJECT_ID, f.VALUE:"objectName"::VARCHAR AS OBJECT_NAME
  FROM ah, LATERAL FLATTEN(INPUT => ah.BASE_OBJECTS_ACCESSED) f
  UNION ALL
  SELECT TRY_TO_NUMBER(f.VALUE:"objectId"::VARCHAR) AS OBJECT_ID, f.VALUE:"objectName"::VARCHAR AS OBJECT_NAME
  FROM ah, LATERAL FLATTEN(INPUT => ah.DIRECT_OBJECTS_ACCESSED) f
  UNION ALL
  SELECT TRY_TO_NUMBER(f.VALUE:"objectId"::VARCHAR) AS OBJECT_ID, f.VALUE:"objectName"::VARCHAR AS OBJECT_NAME
  FROM ah, LATERAL FLATTEN(INPUT => ah.OBJECTS_MODIFIED) f
  --</duckdb>
),
used_ids AS (
  SELECT DISTINCT OBJECT_ID FROM touched WHERE OBJECT_ID > 0
),
used_names AS (
  SELECT DISTINCT OBJECT_NAME FROM touched WHERE OBJECT_NAME IS NOT NULL
),
live_tables AS (
  SELECT t.ID AS TABLE_ID,
         t.TABLE_CATALOG, t.TABLE_SCHEMA, t.TABLE_NAME,
         t.TABLE_CATALOG || '.' || t.TABLE_SCHEMA || '.' || t.TABLE_NAME AS FULL_NAME,
         t.IS_TRANSIENT, t.TABLE_CREATED,
         COALESCE(t.ACTIVE_BYTES, 0) AS ACTIVE_BYTES,
         COALESCE(t.TIME_TRAVEL_BYTES, 0) AS TIME_TRAVEL_BYTES,
         COALESCE(t.FAILSAFE_BYTES, 0) AS FAILSAFE_BYTES,
         COALESCE(t.RETAINED_FOR_CLONE_BYTES, 0) AS RETAINED_FOR_CLONE_BYTES
  FROM SNOWFLAKE.ACCOUNT_USAGE.TABLE_STORAGE_METRICS t
  LEFT JOIN SNOWFLAKE.ACCOUNT_USAGE.TABLES tb ON tb.TABLE_ID = t.ID
  WHERE COALESCE(t.DELETED, FALSE) = FALSE
    AND t.TABLE_DROPPED IS NULL
    AND t.TABLE_NAME IS NOT NULL
    AND UPPER(t.TABLE_CATALOG) <> 'SNOWFLAKE'
    AND t.TABLE_CATALOG NOT LIKE 'USER$%'
    AND COALESCE(tb.IS_ICEBERG, 'NO') <> 'YES'
),
unused AS (
  SELECT t.TABLE_CATALOG, t.TABLE_SCHEMA, t.TABLE_NAME, t.FULL_NAME, t.IS_TRANSIENT, t.TABLE_CREATED,
         t.ACTIVE_BYTES, t.TIME_TRAVEL_BYTES, t.FAILSAFE_BYTES, t.RETAINED_FOR_CLONE_BYTES
  FROM live_tables t
  CROSS JOIN params p
  CROSS JOIN win
  CROSS JOIN history h
  LEFT JOIN used_ids ui ON ui.OBJECT_ID = t.TABLE_ID
  LEFT JOIN used_names un ON un.OBJECT_NAME = t.FULL_NAME
  WHERE h.QUERIES_RECORDED > 0
    AND ui.OBJECT_ID IS NULL
    AND un.OBJECT_NAME IS NULL
    AND t.TABLE_CREATED < win.USAGE_START
    AND t.ACTIVE_BYTES + t.TIME_TRAVEL_BYTES + t.FAILSAFE_BYTES >= p.MIN_GB * POWER(1024, 3)
),
findings AS (
  SELECT u.FULL_NAME AS ENTITY,
         ROUND((u.ACTIVE_BYTES + u.TIME_TRAVEL_BYTES + u.FAILSAFE_BYTES) / POWER(1024, 4), 3) AS EST_UNITS_MONTH,
         '-- Check data sharing, disaster recovery and yearly jobs first. Then, only if nobody needs it: DROP TABLE "'
           || REPLACE(u.TABLE_CATALOG, '"', '""') || '"."' || REPLACE(u.TABLE_SCHEMA, '"', '""') || '"."'
           || REPLACE(u.TABLE_NAME, '"', '""') || '";' AS FIX_SQL,
         'No recorded read or write in the last ' || TO_VARCHAR(p.USAGE_LOOKBACK_DAYS) || ' days. Created '
           || TO_VARCHAR(CAST(u.TABLE_CREATED AS DATE), 'YYYY-MM-DD') || '.' AS DETAIL,
         ROUND(u.ACTIVE_BYTES / POWER(1024, 3), 1) AS ACTIVE_GB,
         ROUND(u.TIME_TRAVEL_BYTES / POWER(1024, 3), 1) AS TIME_TRAVEL_GB,
         ROUND(u.FAILSAFE_BYTES / POWER(1024, 3), 1) AS FAILSAFE_GB,
         ROUND(u.RETAINED_FOR_CLONE_BYTES / POWER(1024, 3), 1) AS RETAINED_FOR_CLONE_GB_NOT_IN_THE_ESTIMATE,
         u.IS_TRANSIENT AS TRANSIENT_TABLE
  FROM unused u
  CROSS JOIN params p
  UNION ALL
  SELECT 'ACCESS_HISTORY' AS ENTITY,
         0 AS EST_UNITS_MONTH,
         CAST(NULL AS VARCHAR) AS FIX_SQL,
         'ACCESS_HISTORY returned no rows for the last ' || TO_VARCHAR(p.USAGE_LOOKBACK_DAYS)
           || ' days, so I cannot tell which tables are unused and I list none. The view is filled on Enterprise Edition or higher.' AS DETAIL,
         CAST(NULL AS DOUBLE) AS ACTIVE_GB,
         CAST(NULL AS DOUBLE) AS TIME_TRAVEL_GB,
         CAST(NULL AS DOUBLE) AS FAILSAFE_GB,
         CAST(NULL AS DOUBLE) AS RETAINED_FOR_CLONE_GB_NOT_IN_THE_ESTIMATE,
         CAST(NULL AS VARCHAR) AS TRANSIENT_TABLE
  FROM history h
  CROSS JOIN params p
  WHERE h.QUERIES_RECORDED = 0
)
SELECT ENTITY, EST_UNITS_MONTH, FIX_SQL, DETAIL, ACTIVE_GB, TIME_TRAVEL_GB, FAILSAFE_GB,
       RETAINED_FOR_CLONE_GB_NOT_IN_THE_ESTIMATE, TRANSIENT_TABLE
FROM findings
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
