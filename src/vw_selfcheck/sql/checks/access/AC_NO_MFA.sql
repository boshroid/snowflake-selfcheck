-- @id: AC_NO_MFA
-- @title: People who sign in with a password and have no MFA
-- @category: access
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.USERS
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_USERS
-- @summary: Active human users (TYPE is PERSON or empty) who have a password and no second factor
-- @summary: enrolled, or whose MFA is bypassed right now. Severity is high when the user also holds
-- @summary: ACCOUNTADMIN or SECURITYADMIN directly, otherwise medium. Snowflake is phasing out
-- @summary: password-only sign-in account by account; the Strong Authentication Hub in Snowsight shows the
-- @summary: dates for this account. A user who always signs in through single sign-on can still be listed
-- @summary: here if a password is also set: removing the password is the fix in that case. Service users
-- @summary: (SERVICE, SERVICE_AGENT) have no password and are left out; LEGACY_SERVICE users are left out
-- @summary: unless INCLUDE_LEGACY_SERVICE_USERS is set to 1.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/users
-- @docs: https://docs.snowflake.com/en/user-guide/security-mfa
-- @docs: https://docs.snowflake.com/en/user-guide/security-mfa-rollout
-- @docs: https://docs.snowflake.com/en/user-guide/admin-user-management
-- @docs: https://docs.snowflake.com/en/user-guide/trust-center/overview
-- @overlaps: The Trust Center Security Essentials scanner package is on by default, its scheduled runs are free, and it checks that password users are enrolled in MFA. This check adds the admin-role flag and puts the result next to the other access findings.
--
-- Left out: deleted and disabled users, users of TYPE SNOWFLAKE_SERVICE, the internal
-- WORKSHEETS_APP_USER, and the user this session runs as.
WITH params AS (
  SELECT 0 AS INCLUDE_LEGACY_SERVICE_USERS    -- 1 = also list LEGACY_SERVICE users that have a password
),
win AS (
  SELECT CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()) AS NOW_UTC
  FROM params
),
people AS (
  SELECT u.NAME, COALESCE(UPPER(u.TYPE), 'PERSON') AS USER_TYPE, u.HAS_MFA, u.BYPASS_MFA_UNTIL,
         u.LAST_SUCCESS_LOGIN, u.PASSWORD_LAST_SET_TIME, u.DEFAULT_ROLE
  FROM SNOWFLAKE.ACCOUNT_USAGE.USERS u
  CROSS JOIN params p
  WHERE u.DELETED_ON IS NULL
    AND COALESCE(LOWER(TO_VARCHAR(u.DISABLED)), 'false') NOT LIKE '%true%'
    AND u.HAS_PASSWORD = TRUE
    AND (COALESCE(UPPER(u.TYPE), 'PERSON') = 'PERSON'
         OR (p.INCLUDE_LEGACY_SERVICE_USERS = 1 AND UPPER(u.TYPE) = 'LEGACY_SERVICE'))
    AND u.NAME <> 'WORKSHEETS_APP_USER'
    AND u.NAME <> CURRENT_USER()
),
admins AS (
  SELECT g.GRANTEE_NAME AS USER_NAME, MIN(g.ROLE) AS ADMIN_ROLE
  FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_USERS g
  CROSS JOIN win
  WHERE g.DELETED_ON IS NULL
    AND (g.EXPIRES_ON IS NULL OR g.EXPIRES_ON > win.NOW_UTC)
    AND g.ROLE IN ('ACCOUNTADMIN', 'SECURITYADMIN')
  GROUP BY g.GRANTEE_NAME
)
SELECT u.NAME AS ENTITY,
       IFF(a.USER_NAME IS NOT NULL, 'high', 'medium') AS SEVERITY,
       IFF(COALESCE(u.HAS_MFA, FALSE) = FALSE,
           'Has a password and no MFA method enrolled.',
           'MFA is enrolled but bypassed until ' || TO_VARCHAR(CAST(u.BYPASS_MFA_UNTIL AS DATE), 'YYYY-MM-DD') || '.')
         || IFF(a.USER_NAME IS NOT NULL, ' Holds ' || a.ADMIN_ROLE || ' directly.', '') AS DETAIL,
       u.USER_TYPE AS USER_TYPE,
       COALESCE(a.ADMIN_ROLE, 'none') AS ADMIN_ROLE_HELD_DIRECTLY,
       u.DEFAULT_ROLE AS DEFAULT_ROLE,
       TO_VARCHAR(CAST(u.LAST_SUCCESS_LOGIN AS DATE), 'YYYY-MM-DD') AS LAST_SUCCESSFUL_LOGIN,
       TO_VARCHAR(CAST(u.PASSWORD_LAST_SET_TIME AS DATE), 'YYYY-MM-DD') AS PASSWORD_LAST_SET
FROM people u
CROSS JOIN win
LEFT JOIN admins a ON a.USER_NAME = u.NAME
WHERE COALESCE(u.HAS_MFA, FALSE) = FALSE
   OR u.BYPASS_MFA_UNTIL > win.NOW_UTC
ORDER BY SEVERITY, ENTITY
;
