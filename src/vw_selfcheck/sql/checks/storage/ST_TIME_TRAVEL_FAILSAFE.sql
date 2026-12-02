-- @id: ST_TIME_TRAVEL_FAILSAFE
-- @title: Time Travel and Fail-safe hold as much as the table itself, or more
-- @category: storage
-- @unit: storage_tb
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLE_STORAGE_METRICS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLES
-- @dedup_pool: table_time_travel
-- @dedup_order: 20
-- @summary: Storage is billed for active bytes, for changed or deleted bytes still inside the Time Travel
-- @summary: retention period, and for the 7 days of Fail-safe that follow it. On these tables the two
-- @summary: history parts together are at least as large as the active data. I only put a figure on the
-- @summary: part a concrete change would remove: when the Time Travel retention is longer than 1 day, the
-- @summary: Time Travel bytes that a 1-day retention would no longer hold, assuming the changes are spread
-- @summary: evenly over the retention period. Fail-safe is always 7 days on a permanent table and no
-- @summary: setting changes it, so it is not in this estimate (see ST_TRANSIENT_CANDIDATES). When the
-- @summary: retention is already 1 day or less the finding is informational. Two cautions: a shorter
-- @summary: retention means older versions can no longer be queried or restored, and plain loading (INSERT,
-- @summary: COPY, Snowpipe) also creates Time Travel and Fail-safe bytes when Snowflake rewrites small
-- @summary: files, so history bytes are not proof of updates or deletes.
-- @docs: https://docs.snowflake.com/en/user-guide/data-time-travel
-- @docs: https://docs.snowflake.com/en/user-guide/data-failsafe
-- @docs: https://docs.snowflake.com/en/user-guide/data-cdp-storage-costs
-- @docs: https://docs.snowflake.com/en/user-guide/tables-storage-considerations
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/table_storage_metrics
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/tables
-- @overlaps: Snowsight shows Time Travel and Fail-safe bytes per table and per database under Admin, Cost management. It does not say how much of it a shorter retention would remove.
--
-- Estimate = TIME_TRAVEL_BYTES x (1 - TARGET_RETENTION_DAYS / RETENTION_TIME) in TB (1 TB = 1024^4
-- bytes), only when RETENTION_TIME > TARGET_RETENTION_DAYS. Otherwise 0.
-- Left out: dropped tables, the SNOWFLAKE database, personal databases (USER$...), and tables
-- younger than MIN_TABLE_AGE_DAYS (their history has not settled yet).
WITH params AS (
  SELECT 1.0 AS MIN_HISTORY_TO_ACTIVE_RATIO,   -- (Time Travel + Fail-safe) / active bytes at or above this
         1 AS MIN_HISTORY_GB,                  -- and at least this much history
         1 AS TARGET_RETENTION_DAYS,           -- the retention the estimate assumes
         8 AS MIN_TABLE_AGE_DAYS               -- 1 day of Time Travel + 7 days of Fail-safe
),
win AS (
  SELECT DATEADD('day', -MIN_TABLE_AGE_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS CREATED_BEFORE
  FROM params
),
live_tables AS (
  SELECT t.TABLE_CATALOG, t.TABLE_SCHEMA, t.TABLE_NAME,
         t.TABLE_CATALOG || '.' || t.TABLE_SCHEMA || '.' || t.TABLE_NAME AS FULL_NAME,
         t.IS_TRANSIENT,
         tb.RETENTION_TIME,
         COALESCE(t.ACTIVE_BYTES, 0) AS ACTIVE_BYTES,
         COALESCE(t.TIME_TRAVEL_BYTES, 0) AS TIME_TRAVEL_BYTES,
         COALESCE(t.FAILSAFE_BYTES, 0) AS FAILSAFE_BYTES
  FROM SNOWFLAKE.ACCOUNT_USAGE.TABLE_STORAGE_METRICS t
  JOIN SNOWFLAKE.ACCOUNT_USAGE.TABLES tb ON tb.TABLE_ID = t.ID AND tb.DELETED IS NULL
  CROSS JOIN win
  WHERE COALESCE(t.DELETED, FALSE) = FALSE
    AND t.TABLE_DROPPED IS NULL
    AND t.TABLE_NAME IS NOT NULL
    AND UPPER(t.TABLE_CATALOG) <> 'SNOWFLAKE'
    AND t.TABLE_CATALOG NOT LIKE 'USER$%'
    AND COALESCE(tb.IS_ICEBERG, 'NO') <> 'YES'
    AND t.TABLE_CREATED < win.CREATED_BEFORE
)
SELECT t.FULL_NAME AS ENTITY,
       ROUND(IFF(t.RETENTION_TIME > p.TARGET_RETENTION_DAYS,
                 t.TIME_TRAVEL_BYTES * (1 - 1.0 * p.TARGET_RETENTION_DAYS / t.RETENTION_TIME), 0) / POWER(1024, 4), 3) AS EST_UNITS_MONTH,
       IFF(t.RETENTION_TIME > p.TARGET_RETENTION_DAYS,
           '-- Older versions can then no longer be queried or restored. ALTER TABLE "' || REPLACE(t.TABLE_CATALOG, '"', '""')
             || '"."' || REPLACE(t.TABLE_SCHEMA, '"', '""') || '"."' || REPLACE(t.TABLE_NAME, '"', '""')
             || '" SET DATA_RETENTION_TIME_IN_DAYS = ' || TO_VARCHAR(p.TARGET_RETENTION_DAYS) || ';',
           CAST(NULL AS VARCHAR)) AS FIX_SQL,
       IFF(t.RETENTION_TIME > p.TARGET_RETENTION_DAYS,
           'Time Travel retention is ' || TO_VARCHAR(t.RETENTION_TIME) || ' days. Time Travel holds '
             || TO_VARCHAR(CAST(ROUND(t.TIME_TRAVEL_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB and Fail-safe '
             || TO_VARCHAR(CAST(ROUND(t.FAILSAFE_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB, against '
             || TO_VARCHAR(CAST(ROUND(t.ACTIVE_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB of active data.',
           'Time Travel retention is already ' || TO_VARCHAR(COALESCE(t.RETENTION_TIME, 0)) || ' day(s), so no setting shrinks this. Time Travel holds '
             || TO_VARCHAR(CAST(ROUND(t.TIME_TRAVEL_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB and Fail-safe '
             || TO_VARCHAR(CAST(ROUND(t.FAILSAFE_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB, against '
             || TO_VARCHAR(CAST(ROUND(t.ACTIVE_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB of active data. No dollar estimate.') AS DETAIL,
       t.RETENTION_TIME AS TIME_TRAVEL_RETENTION_DAYS,
       ROUND(t.ACTIVE_BYTES / POWER(1024, 3), 1) AS ACTIVE_GB,
       ROUND(t.TIME_TRAVEL_BYTES / POWER(1024, 3), 1) AS TIME_TRAVEL_GB,
       ROUND(t.FAILSAFE_BYTES / POWER(1024, 3), 1) AS FAILSAFE_GB,
       ROUND((t.TIME_TRAVEL_BYTES + t.FAILSAFE_BYTES) / NULLIF(t.ACTIVE_BYTES, 0), 1) AS HISTORY_TO_ACTIVE_RATIO,
       t.IS_TRANSIENT AS TRANSIENT_TABLE
FROM live_tables t
CROSS JOIN params p
WHERE t.TIME_TRAVEL_BYTES + t.FAILSAFE_BYTES >= p.MIN_HISTORY_GB * POWER(1024, 3)
  AND t.TIME_TRAVEL_BYTES + t.FAILSAFE_BYTES >= p.MIN_HISTORY_TO_ACTIVE_RATIO * t.ACTIVE_BYTES
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
