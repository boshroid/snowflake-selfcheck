-- @id: ST_TRANSIENT_CANDIDATES
-- @title: Permanent tables that look rebuildable and pay for Fail-safe
-- @category: storage
-- @unit: storage_tb
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLE_STORAGE_METRICS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLES
-- @dedup_pool: table_failsafe
-- @dedup_order: 30
-- @summary: A permanent table keeps every changed or deleted byte for 7 days of Fail-safe after Time
-- @summary: Travel ends. A transient table has no Fail-safe. These permanent tables look like data that can
-- @summary: be rebuilt from its source: either the name says staging, temporary or scratch, or the
-- @summary: Fail-safe bytes are several times the active bytes, which is the high-churn signal the
-- @summary: Snowflake storage guide describes. The estimate is the Fail-safe bytes the table holds today.
-- @summary: Read this before acting: a table cannot be converted, it has to be recreated as transient and
-- @summary: reloaded; Snowflake recommends transient tables only for data that needs no protection or can be
-- @summary: rebuilt outside Snowflake, and keeping long-lived tables such as fact tables permanent; the name
-- @summary: test is a guess; and plain loading (INSERT, COPY, Snowpipe) also creates Fail-safe bytes, so
-- @summary: the ratio is not proof of updates or deletes.
-- @docs: https://docs.snowflake.com/en/user-guide/tables-temp-transient
-- @docs: https://docs.snowflake.com/en/user-guide/tables-storage-considerations
-- @docs: https://docs.snowflake.com/en/user-guide/data-cdp-storage-costs
-- @docs: https://docs.snowflake.com/en/user-guide/data-failsafe
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/table_storage_metrics
-- @overlaps: Snowsight Optimization insights lists "Short-lived permanent tables" (over 100 GB, dropped within 24 hours of creation). This check looks at tables that still exist, from 1 GB of Fail-safe.
--
-- Estimate = FAILSAFE_BYTES in TB (1 TB = 1024^4 bytes). Time Travel bytes are never claimed here,
-- so nothing is counted twice with ST_TIME_TRAVEL_FAILSAFE.
-- Staging-style words are matched as whole words between underscores, in the schema name or the
-- table name. Edit the list in the staging_words CTE to fit your naming.
-- Left out: transient and temporary tables, dropped tables (and replaced versions of a table), the
-- SNOWFLAKE database, personal databases (USER$...), Iceberg tables, tables younger than
-- MIN_TABLE_AGE_DAYS.
WITH params AS (
  SELECT 5 AS MIN_FAILSAFE_TO_ACTIVE_RATIO,    -- high churn: Fail-safe bytes at least this many times the active bytes
         1 AS MIN_FAILSAFE_GB,                 -- ignore tables with less Fail-safe than this
         8 AS MIN_TABLE_AGE_DAYS               -- 1 day of Time Travel + 7 days of Fail-safe
),
win AS (
  SELECT DATEADD('day', -MIN_TABLE_AGE_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS CREATED_BEFORE
  FROM params
),
staging_words AS (
  SELECT v.WORD
  FROM (VALUES ('STG'), ('STAGE'), ('STAGING'), ('TMP'), ('TEMP'), ('SCRATCH'), ('WORK')) AS v (WORD)
),
live_tables AS (
  SELECT t.ID AS TABLE_ID,
         t.TABLE_CATALOG, t.TABLE_SCHEMA, t.TABLE_NAME,
         t.TABLE_CATALOG || '.' || t.TABLE_SCHEMA || '.' || t.TABLE_NAME AS FULL_NAME,
         tb.RETENTION_TIME,
         COALESCE(t.ACTIVE_BYTES, 0) AS ACTIVE_BYTES,
         COALESCE(t.TIME_TRAVEL_BYTES, 0) AS TIME_TRAVEL_BYTES,
         COALESCE(t.FAILSAFE_BYTES, 0) AS FAILSAFE_BYTES
  FROM SNOWFLAKE.ACCOUNT_USAGE.TABLE_STORAGE_METRICS t
  LEFT JOIN SNOWFLAKE.ACCOUNT_USAGE.TABLES tb ON tb.TABLE_ID = t.ID
  CROSS JOIN win
  WHERE COALESCE(t.DELETED, FALSE) = FALSE
    AND t.TABLE_DROPPED IS NULL
    AND t.TABLE_NAME IS NOT NULL
    AND UPPER(COALESCE(t.IS_TRANSIENT, 'NO')) = 'NO'
    AND UPPER(t.TABLE_CATALOG) <> 'SNOWFLAKE'
    AND t.TABLE_CATALOG NOT LIKE 'USER$%'
    AND COALESCE(tb.IS_ICEBERG, 'NO') <> 'YES'
    AND t.TABLE_CREATED < win.CREATED_BEFORE
),
staging_named AS (
  SELECT t.TABLE_ID, MIN(w.WORD) AS MATCHED_WORD
  FROM live_tables t
  JOIN staging_words w
    ON CONTAINS('_' || UPPER(t.TABLE_SCHEMA) || '_', '_' || w.WORD || '_')
    OR CONTAINS('_' || UPPER(t.TABLE_NAME) || '_', '_' || w.WORD || '_')
  GROUP BY t.TABLE_ID
)
SELECT t.FULL_NAME AS ENTITY,
       ROUND(t.FAILSAFE_BYTES / POWER(1024, 4), 3) AS EST_UNITS_MONTH,
       '-- A table is not converted in place. Recreate it as transient and reload it, for example: CREATE TRANSIENT TABLE ... AS SELECT ... ; then swap the names. Only for data you can rebuild.' AS FIX_SQL,
       IFF(t.FAILSAFE_BYTES >= p.MIN_FAILSAFE_TO_ACTIVE_RATIO * t.ACTIVE_BYTES,
           'High churn: Fail-safe holds ' || TO_VARCHAR(CAST(ROUND(t.FAILSAFE_BYTES / POWER(1024, 3), 0) AS INTEGER))
             || ' GB against ' || TO_VARCHAR(CAST(ROUND(t.ACTIVE_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB of active data.',
           'Staging-style name (' || s.MATCHED_WORD || '): Fail-safe holds '
             || TO_VARCHAR(CAST(ROUND(t.FAILSAFE_BYTES / POWER(1024, 3), 0) AS INTEGER))
             || ' GB against ' || TO_VARCHAR(CAST(ROUND(t.ACTIVE_BYTES / POWER(1024, 3), 0) AS INTEGER)) || ' GB of active data.') AS DETAIL,
       IFF(t.FAILSAFE_BYTES >= p.MIN_FAILSAFE_TO_ACTIVE_RATIO * t.ACTIVE_BYTES, 'high churn', 'staging-style name') AS WHY_IT_LOOKS_REBUILDABLE,
       ROUND(t.ACTIVE_BYTES / POWER(1024, 3), 1) AS ACTIVE_GB,
       ROUND(t.TIME_TRAVEL_BYTES / POWER(1024, 3), 1) AS TIME_TRAVEL_GB,
       ROUND(t.FAILSAFE_BYTES / POWER(1024, 3), 1) AS FAILSAFE_GB,
       ROUND(t.FAILSAFE_BYTES / NULLIF(t.ACTIVE_BYTES, 0), 1) AS FAILSAFE_TO_ACTIVE_RATIO,
       t.RETENTION_TIME AS TIME_TRAVEL_RETENTION_DAYS
FROM live_tables t
CROSS JOIN params p
LEFT JOIN staging_named s ON s.TABLE_ID = t.TABLE_ID
WHERE t.FAILSAFE_BYTES >= p.MIN_FAILSAFE_GB * POWER(1024, 3)
  AND (t.FAILSAFE_BYTES >= p.MIN_FAILSAFE_TO_ACTIVE_RATIO * t.ACTIVE_BYTES OR s.TABLE_ID IS NOT NULL)
ORDER BY EST_UNITS_MONTH DESC, ENTITY
;
