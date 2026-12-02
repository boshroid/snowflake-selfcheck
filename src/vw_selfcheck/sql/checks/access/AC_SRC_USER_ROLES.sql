-- @id: AC_SRC_USER_ROLES
-- @title: Active users and the roles granted to them directly
-- @category: access
-- @kind: source
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.USERS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_USERS
-- @max_rows: 200000
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/users
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users
--
-- Source query for AC_ACCOUNTADMIN and AC_SENSITIVE_REACH: one row per active user and role
-- granted to that user (a user with no role still gets one row, with ROLE_NAME empty, so that the
-- number of active users is right). It makes no finding by itself.
--
-- In a worksheet, WHERE ROLE_NAME = 'ACCOUNTADMIN' on this result lists the users who hold
-- ACCOUNTADMIN directly. Users who inherit it through another role need the role hierarchy
-- (AC_SRC_ROLE_EDGES), which the command-line tool walks.
-- Left out: deleted and disabled users, users of TYPE SNOWFLAKE_SERVICE, the internal
-- WORKSHEETS_APP_USER, revoked and expired grants, and the user this session runs as.
WITH params AS (
  SELECT 3 AS MAX_ACCOUNTADMIN_USERS    -- AC_ACCOUNTADMIN reports more users than this (your own policy)
),
win AS (
  SELECT CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()) AS NOW_UTC
  FROM params
),
active_users AS (
  SELECT u.NAME, COALESCE(UPPER(u.TYPE), 'PERSON') AS USER_TYPE, u.DEFAULT_ROLE
  FROM SNOWFLAKE.ACCOUNT_USAGE.USERS u
  WHERE u.DELETED_ON IS NULL
    AND COALESCE(LOWER(TO_VARCHAR(u.DISABLED)), 'false') NOT LIKE '%true%'
    AND COALESCE(UPPER(u.TYPE), 'PERSON') <> 'SNOWFLAKE_SERVICE'
    AND u.NAME <> 'WORKSHEETS_APP_USER'
    AND u.NAME <> CURRENT_USER()
),
role_grants AS (
  SELECT DISTINCT g.GRANTEE_NAME AS USER_NAME, g.ROLE AS ROLE_NAME
  FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_USERS g
  CROSS JOIN win
  WHERE g.DELETED_ON IS NULL
    AND (g.EXPIRES_ON IS NULL OR g.EXPIRES_ON > win.NOW_UTC)
)
SELECT u.NAME AS USER_NAME,
       u.USER_TYPE AS USER_TYPE,
       u.DEFAULT_ROLE AS DEFAULT_ROLE,
       g.ROLE_NAME AS ROLE_NAME,
       p.MAX_ACCOUNTADMIN_USERS AS MAX_ACCOUNTADMIN_USERS
FROM active_users u
CROSS JOIN params p
LEFT JOIN role_grants g ON g.USER_NAME = u.NAME
ORDER BY USER_NAME, ROLE_NAME
;
