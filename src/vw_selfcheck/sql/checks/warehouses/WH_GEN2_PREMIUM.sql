-- @id: WH_GEN2_PREMIUM
-- @title: Gen2 warehouses and the rate premium they pay
-- @category: warehouses
-- @unit: platform_credits
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY
-- @needs_show: WAREHOUSES
-- @summary: Informational, not a saving. A Gen2 standard warehouse is billed 1.35 times the Gen1 rate on
-- @summary: AWS and GCP and 1.25 times on Azure, at every size. Gen2 pays for itself only when the same
-- @summary: work finishes enough faster: about 26% less run time on AWS and GCP, 20% on Azure. New standard
-- @summary: warehouses default to Gen2 where the region supports it, so a warehouse can be on Gen2 without
-- @summary: anyone having chosen it. The premium shown is the part of the compute credits that comes from
-- @summary: the higher rate; compare run times before and after before changing anything.
-- @docs: https://docs.snowflake.com/en/user-guide/warehouses-gen2
-- @docs: https://docs.snowflake.com/en/sql-reference/sql/show-warehouses
-- @docs: https://www.snowflake.com/legal-files/CreditConsumptionTable.pdf
-- @overlaps: Snowsight Optimization insights does not compare Gen1 and Gen2 rates as of the docs I read on 2026-12-01.
--
-- Worksheet use: run  SHOW WAREHOUSES;  immediately before this statement.
-- Premium = compute credits x (1 - 1 / multiplier), scaled to a 30-day month. EST_UNITS_MONTH is 0.
-- Multipliers: Snowflake Service Consumption Table, Table 1(b), effective 2026-11-20.
WITH params AS (
  SELECT 30 AS LOOKBACK_DAYS,
         6 AS LAG_HOURS,
         1.35 AS GEN2_MULTIPLIER_AWS_GCP,
         1.25 AS GEN2_MULTIPLIER_AZURE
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
cloud AS (
  SELECT CASE WHEN UPPER(CURRENT_REGION()) LIKE '%AZURE%' THEN 'Azure'
              WHEN UPPER(CURRENT_REGION()) LIKE '%AWS%' THEN 'AWS'
              WHEN UPPER(CURRENT_REGION()) LIKE '%GCP%' THEN 'GCP' END AS CLOUD,
         CASE WHEN UPPER(CURRENT_REGION()) LIKE '%AZURE%' THEN GEN2_MULTIPLIER_AZURE
              WHEN UPPER(CURRENT_REGION()) LIKE '%AWS%' OR UPPER(CURRENT_REGION()) LIKE '%GCP%' THEN GEN2_MULTIPLIER_AWS_GCP END AS MULTIPLIER
  FROM params
),
wh AS (
  SELECT WAREHOUSE_NAME, WAREHOUSE_SIZE,
         CASE WHEN TO_VARCHAR(GENERATION) = '2' OR UPPER(RESOURCE_CONSTRAINT) = 'STANDARD_GEN_2' THEN '2'
              WHEN TO_VARCHAR(GENERATION) = '1' OR UPPER(RESOURCE_CONSTRAINT) = 'STANDARD_GEN_1' THEN '1'
              ELSE 'unknown' END AS GENERATION
  FROM wh_config
  WHERE UPPER(COALESCE(WAREHOUSE_TYPE, 'STANDARD')) = 'STANDARD'
),
metering AS (
  SELECT m.WAREHOUSE_NAME, SUM(m.CREDITS_USED_COMPUTE) AS COMPUTE_CREDITS
  FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY m
  CROSS JOIN win
  WHERE m.START_TIME >= win.WIN_START AND m.START_TIME < win.WIN_END AND m.WAREHOUSE_ID > 0
  GROUP BY m.WAREHOUSE_NAME
)
SELECT w.WAREHOUSE_NAME AS ENTITY,
       0 AS EST_UNITS_MONTH,
       IFF(w.GENERATION = '2', ROUND(m.COMPUTE_CREDITS * (1 - 1 / c.MULTIPLIER) * win.TO_MONTH, 2), NULL) AS OBSERVED_UNITS_MONTH,
       CASE WHEN w.GENERATION = 'unknown' THEN 'Generation unknown: SHOW WAREHOUSES does not report a generation for this warehouse, so I do not guess a rate.'
            WHEN c.MULTIPLIER IS NULL THEN 'Gen2 warehouse. Cloud unknown, so I cannot tell which multiplier applies.'
            ELSE 'Gen2 warehouse on ' || c.CLOUD || ': billed at ' || TO_VARCHAR(c.MULTIPLIER) || ' times the Gen1 rate. It pays off if the same work runs about '
                 || TO_VARCHAR(CAST(ROUND(100 * (1 - 1 / c.MULTIPLIER), 0) AS INTEGER)) || '% faster.' END AS DETAIL,
       w.GENERATION AS GENERATION,
       w.WAREHOUSE_SIZE AS WAREHOUSE_SIZE,
       c.CLOUD AS CLOUD,
       IFF(w.GENERATION = '2', c.MULTIPLIER, NULL) AS GEN2_RATE_MULTIPLIER,
       ROUND(m.COMPUTE_CREDITS, 2) AS COMPUTE_CREDITS_IN_WINDOW
FROM wh w
JOIN metering m ON m.WAREHOUSE_NAME = w.WAREHOUSE_NAME
CROSS JOIN cloud c
CROSS JOIN win
WHERE w.GENERATION IN ('2', 'unknown')
  AND m.COMPUTE_CREDITS > 0
ORDER BY OBSERVED_UNITS_MONTH DESC NULLS LAST, ENTITY
;
