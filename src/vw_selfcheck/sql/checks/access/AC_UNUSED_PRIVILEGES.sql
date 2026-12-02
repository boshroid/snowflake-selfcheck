-- @id: AC_UNUSED_PRIVILEGES
-- @title: Grants with no evidence of use in 90 days
-- @category: access
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_USERS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.USERS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.TABLES
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY Without it (the view needs Enterprise Edition or higher) table privileges are not checked; only role grants to users are.
-- @summary: Two kinds of grant, both older than 90 days. (a) A role granted to a user who ran no query
-- @summary: with that role as the primary role in 90 days. (b) A privilege on a table that appears in no
-- @summary: ACCESS_HISTORY row of the last 90 days, so nobody used any grant on it. This is "no evidence of
-- @summary: use", not proof that a grant is unneeded. The main caveat is secondary roles: a user's secondary
-- @summary: roles default to ALL, and then any granted role can authorise a statement while QUERY_HISTORY
-- @summary: records only the primary role. Snowflake does not record which role supplied a privilege, so a
-- @summary: role listed under (a) may still be in use that way; the finding shows the user's setting.
-- @summary: Other gaps: jobs that run less often than every 90 days, break-glass access, failed queries,
-- @summary: and reads made by a data-sharing consumer leave no trace here. Grants held by ACCOUNTADMIN,
-- @summary: SECURITYADMIN, SYSADMIN, USERADMIN, ORGADMIN and PUBLIC, and OWNERSHIP, are never listed under (b).
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/query_history
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/access_history
-- @docs: https://docs.snowflake.com/en/user-guide/security-access-control-overview
-- @docs: https://docs.snowflake.com/en/sql-reference/sql/use-secondary-roles
-- @docs: https://docs.snowflake.com/en/sql-reference/sql/revoke-role
-- @docs: https://docs.snowflake.com/en/sql-reference/sql/revoke-privilege
--
-- One row per grant. The command-line tool groups the rows by user and by role, and writes the
-- matching statements, every one commented out, to revoke/revoke_DRYRUN.sql with an undo file.
-- If SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY is not visible to your role, swap the two branches of
-- the optional block by hand (comment the first, uncomment the second).
-- Left out: deleted and disabled users, users of TYPE SNOWFLAKE_SERVICE, revoked and expired
-- grants, grants and users younger than the window, the SNOWFLAKE database, personal databases
-- (USER$...), views (ACCESS_HISTORY does not record a view that sits between two others), database
-- roles, and the role and user this session runs as.
WITH params AS (
  SELECT 90 AS USAGE_LOOKBACK_DAYS     -- no evidence of use for this many days
),
win AS (
  SELECT DATEADD('day', -USAGE_LOOKBACK_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS USAGE_START,
         CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()) AS NOW_UTC
  FROM params
),
active_users AS (
  SELECT u.NAME, u.CREATED_ON, COALESCE(u.DEFAULT_SECONDARY_ROLE, 'none') AS SECONDARY_ROLES
  FROM SNOWFLAKE.ACCOUNT_USAGE.USERS u
  WHERE u.DELETED_ON IS NULL
    AND COALESCE(LOWER(TO_VARCHAR(u.DISABLED)), 'false') NOT LIKE '%true%'
    AND COALESCE(UPPER(u.TYPE), 'PERSON') <> 'SNOWFLAKE_SERVICE'
    AND u.NAME <> 'WORKSHEETS_APP_USER'
    AND u.NAME <> CURRENT_USER()
),
role_use AS (
  SELECT q.USER_NAME, q.ROLE_NAME
  FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY q
  CROSS JOIN win
  WHERE q.START_TIME >= win.USAGE_START AND q.ROLE_NAME IS NOT NULL
  GROUP BY q.USER_NAME, q.ROLE_NAME
),
role_grants AS (
  SELECT 'ROLE_GRANT' AS GRANT_KIND,
         'USER' AS GRANTEE_TYPE,
         g.GRANTEE_NAME AS GRANTEE_NAME,
         g.ROLE AS ROLE_NAME,
         CAST(NULL AS VARCHAR) AS PRIVILEGE,
         CAST(NULL AS VARCHAR) AS OBJECT_DATABASE,
         CAST(NULL AS VARCHAR) AS OBJECT_SCHEMA,
         CAST(NULL AS VARCHAR) AS OBJECT_NAME,
         FALSE AS WITH_GRANT_OPTION,
         g.CREATED_ON AS GRANTED_AT,
         u.SECONDARY_ROLES AS DEFAULT_SECONDARY_ROLES
  FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_USERS g
  JOIN active_users u ON u.NAME = g.GRANTEE_NAME
  CROSS JOIN win
  LEFT JOIN role_use ru ON ru.USER_NAME = g.GRANTEE_NAME AND ru.ROLE_NAME = g.ROLE
  WHERE g.DELETED_ON IS NULL
    AND (g.EXPIRES_ON IS NULL OR g.EXPIRES_ON > win.NOW_UTC)
    AND g.CREATED_ON < win.USAGE_START
    AND u.CREATED_ON < win.USAGE_START
    AND ru.USER_NAME IS NULL
    AND UPPER(g.ROLE) NOT IN ('PUBLIC', 'APPADMIN', 'WORKSHEETS_APP_RL')
    AND g.ROLE <> CURRENT_ROLE()
),
ah AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY>
    SELECT 1 AS HISTORY_VISIBLE, a.DIRECT_OBJECTS_ACCESSED, a.BASE_OBJECTS_ACCESSED, a.OBJECTS_MODIFIED
    FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY a
    CROSS JOIN win
    WHERE a.QUERY_START_TIME >= win.USAGE_START
    --<else>
    -- SELECT 0 AS HISTORY_VISIBLE, PARSE_JSON(NULL) AS DIRECT_OBJECTS_ACCESSED, PARSE_JSON(NULL) AS BASE_OBJECTS_ACCESSED,
    --        PARSE_JSON(NULL) AS OBJECTS_MODIFIED
    -- FROM params WHERE 1 = 0
    --</optional>
),
history AS (
  -- 1 only when ACCESS_HISTORY is visible and has rows in the window: an empty history is no evidence
  SELECT COALESCE(MAX(HISTORY_VISIBLE), 0) AS HAS_ROWS FROM ah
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
quiet_tables AS (
  -- base tables older than the window that no recorded query read or wrote
  SELECT t.TABLE_CATALOG, t.TABLE_SCHEMA, t.TABLE_NAME
  FROM SNOWFLAKE.ACCOUNT_USAGE.TABLES t
  CROSS JOIN win
  CROSS JOIN history h
  LEFT JOIN used_ids ui ON ui.OBJECT_ID = t.TABLE_ID
  LEFT JOIN used_names un ON un.OBJECT_NAME = t.TABLE_CATALOG || '.' || t.TABLE_SCHEMA || '.' || t.TABLE_NAME
  WHERE h.HAS_ROWS = 1
    AND t.DELETED IS NULL
    AND t.TABLE_TYPE = 'BASE TABLE'
    AND t.CREATED < win.USAGE_START
    AND UPPER(t.TABLE_CATALOG) <> 'SNOWFLAKE'
    AND t.TABLE_CATALOG NOT LIKE 'USER$%'
    AND ui.OBJECT_ID IS NULL
    AND un.OBJECT_NAME IS NULL
),
table_grants AS (
  SELECT 'TABLE_PRIVILEGE' AS GRANT_KIND,
         'ROLE' AS GRANTEE_TYPE,
         g.GRANTEE_NAME AS GRANTEE_NAME,
         CAST(NULL AS VARCHAR) AS ROLE_NAME,
         g.PRIVILEGE AS PRIVILEGE,
         g.TABLE_CATALOG AS OBJECT_DATABASE,
         g.TABLE_SCHEMA AS OBJECT_SCHEMA,
         g.NAME AS OBJECT_NAME,
         COALESCE(g.GRANT_OPTION, FALSE) AS WITH_GRANT_OPTION,
         g.CREATED_ON AS GRANTED_AT,
         CAST(NULL AS VARCHAR) AS DEFAULT_SECONDARY_ROLES
  FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES g
  JOIN quiet_tables t ON t.TABLE_CATALOG = g.TABLE_CATALOG AND t.TABLE_SCHEMA = g.TABLE_SCHEMA AND t.TABLE_NAME = g.NAME
  CROSS JOIN win
  WHERE g.DELETED_ON IS NULL
    AND g.GRANTED_ON = 'TABLE'
    AND g.GRANTED_TO IN ('ROLE', 'ACCOUNT ROLE')
    AND g.PRIVILEGE <> 'OWNERSHIP'
    AND g.CREATED_ON < win.USAGE_START
    AND UPPER(g.GRANTEE_NAME) NOT IN ('ACCOUNTADMIN', 'SECURITYADMIN', 'SYSADMIN', 'USERADMIN', 'ORGADMIN', 'GLOBALORGADMIN', 'PUBLIC',
                                      'APPADMIN', 'WORKSHEETS_APP_RL')      -- the last two are internal Snowsight roles
    AND g.GRANTEE_NAME <> CURRENT_ROLE()
),
grants AS (
  SELECT GRANT_KIND, GRANTEE_TYPE, GRANTEE_NAME, ROLE_NAME, PRIVILEGE, OBJECT_DATABASE, OBJECT_SCHEMA, OBJECT_NAME,
         WITH_GRANT_OPTION, GRANTED_AT, DEFAULT_SECONDARY_ROLES
  FROM role_grants
  UNION ALL
  SELECT GRANT_KIND, GRANTEE_TYPE, GRANTEE_NAME, ROLE_NAME, PRIVILEGE, OBJECT_DATABASE, OBJECT_SCHEMA, OBJECT_NAME,
         WITH_GRANT_OPTION, GRANTED_AT, DEFAULT_SECONDARY_ROLES
  FROM table_grants
)
SELECT IFF(g.GRANT_KIND = 'ROLE_GRANT',
           'Role ' || g.ROLE_NAME || ' granted to user ' || g.GRANTEE_NAME,
           g.PRIVILEGE || ' on ' || g.OBJECT_DATABASE || '.' || g.OBJECT_SCHEMA || '.' || g.OBJECT_NAME || ' granted to role ' || g.GRANTEE_NAME) AS ENTITY,
       IFF(g.GRANT_KIND = 'ROLE_GRANT' AND UPPER(g.ROLE_NAME) IN ('ACCOUNTADMIN', 'SECURITYADMIN', 'SYSADMIN', 'USERADMIN', 'ORGADMIN', 'GLOBALORGADMIN'),
           'medium', 'low') AS SEVERITY,
       IFF(g.GRANT_KIND = 'ROLE_GRANT',
           'No query with ' || g.ROLE_NAME || ' as the primary role in the last ' || TO_VARCHAR(p.USAGE_LOOKBACK_DAYS) || ' days.',
           'No recorded read or write of this table by anyone in the last ' || TO_VARCHAR(p.USAGE_LOOKBACK_DAYS) || ' days.') AS DETAIL,
       g.GRANT_KIND AS GRANT_KIND,
       g.GRANTEE_TYPE AS GRANTEE_TYPE,
       g.GRANTEE_NAME AS GRANTEE_NAME,
       g.ROLE_NAME AS ROLE_NAME,
       g.PRIVILEGE AS PRIVILEGE,
       g.OBJECT_DATABASE AS OBJECT_DATABASE,
       g.OBJECT_SCHEMA AS OBJECT_SCHEMA,
       g.OBJECT_NAME AS OBJECT_NAME,
       g.WITH_GRANT_OPTION AS WITH_GRANT_OPTION,
       TO_VARCHAR(CAST(g.GRANTED_AT AS DATE), 'YYYY-MM-DD') AS GRANTED_ON_DATE,
       g.DEFAULT_SECONDARY_ROLES AS DEFAULT_SECONDARY_ROLES,
       p.USAGE_LOOKBACK_DAYS AS WINDOW_DAYS
FROM grants g
CROSS JOIN params p
ORDER BY GRANT_KIND, GRANTEE_NAME, ENTITY
;
