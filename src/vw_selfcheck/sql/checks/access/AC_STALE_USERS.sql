-- @id: AC_STALE_USERS
-- @title: Active users with no successful login in 90 days
-- @category: access
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.USERS
-- @summary: Users that are neither deleted nor disabled, were created more than 90 days ago, and have no
-- @summary: successful login in the last 90 days according to USERS.LAST_SUCCESS_LOGIN. Severity is
-- @summary: medium when the user still has a credential on record (a password, a key pair or an access
-- @summary: token), otherwise low. LAST_SUCCESS_LOGIN can lag by up to two hours, can differ from SHOW
-- @summary: USERS, and is empty when the last login is older than the one-year history, so "no login on
-- @summary: record" may mean "never" or "more than a year ago". A break-glass account is expected to look
-- @summary: like this; that is a reason to keep it on a short list, not to ignore the list.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/users
-- @docs: https://docs.snowflake.com/en/user-guide/admin-user-management
-- @docs: https://docs.snowflake.com/en/user-guide/trust-center/overview
-- @overlaps: The Trust Center CIS Benchmarks scanner package includes "Ensure that users who did not log in for 90 days are disabled". That package has to be enabled first, and its runs use serverless credits. This check reads the same signal from the USERS view.
--
-- Left out: deleted and disabled users, users of TYPE SNOWFLAKE_SERVICE, the internal
-- WORKSHEETS_APP_USER, and the user this session runs as.
WITH params AS (
  SELECT 90 AS USAGE_LOOKBACK_DAYS     -- no successful login for this many days
),
win AS (
  SELECT DATEADD('day', -USAGE_LOOKBACK_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS USAGE_START,
         CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()) AS NOW_UTC
  FROM params
),
active_users AS (
  SELECT u.NAME, COALESCE(UPPER(u.TYPE), 'PERSON') AS USER_TYPE, u.CREATED_ON, u.LAST_SUCCESS_LOGIN, u.DEFAULT_ROLE,
         COALESCE(u.HAS_PASSWORD, FALSE) AS HAS_PASSWORD,
         COALESCE(u.HAS_RSA_PUBLIC_KEY, FALSE) AS HAS_KEY_PAIR,
         COALESCE(u.HAS_PAT, FALSE) AS HAS_ACCESS_TOKEN
  FROM SNOWFLAKE.ACCOUNT_USAGE.USERS u
  WHERE u.DELETED_ON IS NULL
    AND COALESCE(LOWER(TO_VARCHAR(u.DISABLED)), 'false') NOT LIKE '%true%'
    AND COALESCE(UPPER(u.TYPE), 'PERSON') <> 'SNOWFLAKE_SERVICE'
    AND u.NAME <> 'WORKSHEETS_APP_USER'
    AND u.NAME <> CURRENT_USER()
)
SELECT u.NAME AS ENTITY,
       IFF(u.HAS_PASSWORD OR u.HAS_KEY_PAIR OR u.HAS_ACCESS_TOKEN, 'medium', 'low') AS SEVERITY,
       IFF(u.LAST_SUCCESS_LOGIN IS NULL,
           'No successful login on record (the login history covers one year). Created ' || TO_VARCHAR(CAST(u.CREATED_ON AS DATE), 'YYYY-MM-DD') || '.',
           'Last successful login ' || TO_VARCHAR(CAST(u.LAST_SUCCESS_LOGIN AS DATE), 'YYYY-MM-DD') || ', '
             || TO_VARCHAR(DATEDIFF('day', u.LAST_SUCCESS_LOGIN, win.NOW_UTC)) || ' days ago.') AS DETAIL,
       '-- If the account is no longer needed: ALTER USER "' || REPLACE(u.NAME, '"', '""') || '" SET DISABLED = TRUE;' AS FIX_SQL,
       u.USER_TYPE AS USER_TYPE,
       TO_VARCHAR(CAST(u.LAST_SUCCESS_LOGIN AS DATE), 'YYYY-MM-DD') AS LAST_SUCCESSFUL_LOGIN,
       TO_VARCHAR(CAST(u.CREATED_ON AS DATE), 'YYYY-MM-DD') AS CREATED_ON,
       u.DEFAULT_ROLE AS DEFAULT_ROLE,
       u.HAS_PASSWORD AS HAS_PASSWORD,
       u.HAS_KEY_PAIR AS HAS_KEY_PAIR,
       u.HAS_ACCESS_TOKEN AS HAS_ACCESS_TOKEN
FROM active_users u
CROSS JOIN win
WHERE u.CREATED_ON < win.USAGE_START
  AND (u.LAST_SUCCESS_LOGIN IS NULL OR u.LAST_SUCCESS_LOGIN < win.USAGE_START)
ORDER BY SEVERITY DESC, ENTITY
;
