-- VibeWright Self-Check for Snowflake: read-only role setup
-- =========================================================
--
-- REVIEW BEFORE RUNNING. The self-check tool never runs this file; it is here so an account
-- administrator can read every line, change the names, and run it by hand with ACCOUNTADMIN.
-- (Granting SNOWFLAKE database roles and MONITOR USAGE needs ACCOUNTADMIN.)
--
-- What it creates:
--   role       VW_SELFCHECK_READER   read-only: metadata views and one tiny warehouse, nothing else
--   warehouse  VW_SELFCHECK_WH       X-Small, suspends after 60 seconds, starts suspended
--   user       VW_SELFCHECK_SVC      TYPE = SERVICE, key-pair only (a service user has no password)
--
-- What the role can see, and why:
--   SNOWFLAKE.USAGE_VIEWER        metering, warehouse load and events, storage metrics, AI usage views
--   SNOWFLAKE.GOVERNANCE_VIEWER   QUERY_HISTORY, ACCESS_HISTORY, tag and policy references
--   SNOWFLAKE.SECURITY_VIEWER     USERS, ROLES, GRANTS_TO_ROLES, GRANTS_TO_USERS, LOGIN_HISTORY, CREDENTIALS
--   SNOWFLAKE.OBJECT_VIEWER       TABLES, DATABASES, COLUMNS
--   MONITOR USAGE ON ACCOUNT      so that SHOW WAREHOUSES lists every warehouse (settings such as
--                                 auto-suspend and cluster counts are in no ACCOUNT_USAGE view)
--
-- What the role cannot do: read your table data, change a warehouse, or change a grant. It holds no
-- privilege on your databases and no MODIFY or OPERATE on any warehouse.
--
-- Things to know before you grant:
--   * QUERY_HISTORY holds query text. The self-check never selects QUERY_TEXT, ERROR_MESSAGE or
--     BIND_VALUES, but the role itself could. Treat the key for this user like any credential.
--   * MONITOR USAGE also lets the role run SHOW DATABASES for every database, SHOW MANAGED ACCOUNTS,
--     and the Information Schema usage table functions (warehouse metering, warehouse load, storage
--     usage). It carries no MODIFY or OPERATE. If that is more than you want, leave the grant out:
--     the warehouse checks then cover only the warehouses this role can otherwise see, and say so.
--   * The AI_GATEWAY_USAGE_HISTORY view and the three CORTEX_CODE_*_USAGE_HISTORY views are not
--     listed under any SNOWFLAKE database role in the documentation I read on 2026-12-01. With the
--     grants below they may show up as "not visible" in the report. The documented way to see
--     them is IMPORTED PRIVILEGES on the SNOWFLAKE database, which is much broader (it equals every
--     SNOWFLAKE database role). That grant is left commented out near the end; the report works
--     without it and tells you which views it could not read.
--   * Docs: https://docs.snowflake.com/en/sql-reference/account-usage
--           https://docs.snowflake.com/en/user-guide/security-access-control-configure
--           https://docs.snowflake.com/en/sql-reference/snowflake-db-roles

USE ROLE ACCOUNTADMIN;

-- 1. The role ---------------------------------------------------------------------------------
CREATE ROLE IF NOT EXISTS VW_SELFCHECK_READER
  COMMENT = 'Read-only role for VibeWright Self-Check. Metadata only; no access to table data.';

GRANT DATABASE ROLE SNOWFLAKE.USAGE_VIEWER      TO ROLE VW_SELFCHECK_READER;
GRANT DATABASE ROLE SNOWFLAKE.GOVERNANCE_VIEWER TO ROLE VW_SELFCHECK_READER;
GRANT DATABASE ROLE SNOWFLAKE.SECURITY_VIEWER   TO ROLE VW_SELFCHECK_READER;
GRANT DATABASE ROLE SNOWFLAKE.OBJECT_VIEWER     TO ROLE VW_SELFCHECK_READER;

-- Lets SHOW WAREHOUSES return every warehouse. See "Things to know" above for what else it allows.
GRANT MONITOR USAGE ON ACCOUNT TO ROLE VW_SELFCHECK_READER;

-- Optional: your own contract prices instead of list prices. Only works in the organization
-- account or an ORGADMIN-enabled account, and not for reseller contracts. Without it, pass
-- --usd-per-credit (and the other price flags) on the command line, or accept list prices.
-- GRANT DATABASE ROLE SNOWFLAKE.ORGANIZATION_BILLING_VIEWER TO ROLE VW_SELFCHECK_READER;

-- 2. A tiny warehouse for the metadata queries ------------------------------------------------
CREATE WAREHOUSE IF NOT EXISTS VW_SELFCHECK_WH
  WAREHOUSE_SIZE = XSMALL
  AUTO_SUSPEND = 60
  AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE
  COMMENT = 'VibeWright Self-Check metadata queries. A full run is normally a minute or two.';

GRANT USAGE ON WAREHOUSE VW_SELFCHECK_WH TO ROLE VW_SELFCHECK_READER;

-- 3. A key-pair-only service user -------------------------------------------------------------
-- Generate a key pair on your own machine first, for example:
--   openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out vw_selfcheck_key.p8 -nocrypt
--   openssl rsa -in vw_selfcheck_key.p8 -pubout -out vw_selfcheck_key.pub
-- Then paste the public key body (without the BEGIN / END lines) in place of the placeholder.
CREATE USER IF NOT EXISTS VW_SELFCHECK_SVC
  TYPE = SERVICE
  DEFAULT_ROLE = VW_SELFCHECK_READER
  DEFAULT_WAREHOUSE = VW_SELFCHECK_WH
  RSA_PUBLIC_KEY = '<paste the public key here>'
  COMMENT = 'Service user for VibeWright Self-Check. Key-pair authentication only.';

GRANT ROLE VW_SELFCHECK_READER TO USER VW_SELFCHECK_SVC;

-- So that a person can also use the role from a worksheet (optional):
-- GRANT ROLE VW_SELFCHECK_READER TO USER <your own user>;

-- 4. Optional and much broader: every SNOWFLAKE database role at once ---------------------------
-- Only if you want the AI Gateway and CORTEX_CODE_* views in the report and accept that this role
-- can then read every view in the SNOWFLAKE database.
-- GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE TO ROLE VW_SELFCHECK_READER;

-- 5. Check what was granted ---------------------------------------------------------------------
SHOW GRANTS TO ROLE VW_SELFCHECK_READER;

-- ================================================================================================
-- TEARDOWN (commented out). Run these when you are done, in this order.
-- ================================================================================================
-- USE ROLE ACCOUNTADMIN;
-- DROP USER IF EXISTS VW_SELFCHECK_SVC;
-- DROP WAREHOUSE IF EXISTS VW_SELFCHECK_WH;
-- DROP ROLE IF EXISTS VW_SELFCHECK_READER;
