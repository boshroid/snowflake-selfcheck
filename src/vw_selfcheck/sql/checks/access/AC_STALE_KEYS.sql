-- @id: AC_STALE_KEYS
-- @title: Keys, tokens and passwords that are unused, expired or old
-- @category: access
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.USERS
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.CREDENTIALS Without it key pairs and programmatic access tokens are not checked; only password age is.
-- @summary: Three things, for users that are neither deleted nor disabled. First, key pairs and
-- @summary: programmatic access tokens that are active, were created more than 90 days ago and have not
-- @summary: been used for 90 days (medium): a credential nobody uses is only a way in. Second, key pairs
-- @summary: and tokens that have expired and are still present (low): they no longer work, and removing
-- @summary: them keeps the list readable. Third, passwords last set more than PASSWORD_MAX_AGE_DAYS ago
-- @summary: (low). Snowflake's documentation gives no rotation interval for keys or passwords and says to
-- @summary: follow your own policy; 365 days is a default I picked so the list is not empty, so set the
-- @summary: parameter to your own number. Key pairs set through the older RSA_PUBLIC_KEY user property may
-- @summary: not appear in the CREDENTIALS view; for those, DESCRIBE USER shows when the key was set.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/credentials
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/users
-- @docs: https://docs.snowflake.com/en/user-guide/key-pair-auth
-- @docs: https://docs.snowflake.com/en/user-guide/programmatic-access-tokens
--
-- If SNOWFLAKE.ACCOUNT_USAGE.CREDENTIALS is not visible to your role, swap the two branches of the
-- optional block by hand (comment the first, uncomment the second).
-- Left out: MFA methods and workload identity (other credential types in the view), users of TYPE
-- SNOWFLAKE_SERVICE, and the user this session runs as.
WITH params AS (
  SELECT 90 AS USAGE_LOOKBACK_DAYS,       -- a key or token not used for this many days
         365 AS PASSWORD_MAX_AGE_DAYS     -- your own policy; Snowflake documents no interval
),
win AS (
  SELECT DATEADD('day', -USAGE_LOOKBACK_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS USAGE_START,
         DATEADD('day', -PASSWORD_MAX_AGE_DAYS, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS PASSWORD_CUTOFF,
         CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP()) AS NOW_UTC
  FROM params
),
active_users AS (
  SELECT u.NAME, COALESCE(UPPER(u.TYPE), 'PERSON') AS USER_TYPE, u.HAS_PASSWORD, u.PASSWORD_LAST_SET_TIME
  FROM SNOWFLAKE.ACCOUNT_USAGE.USERS u
  WHERE u.DELETED_ON IS NULL
    AND COALESCE(LOWER(TO_VARCHAR(u.DISABLED)), 'false') NOT LIKE '%true%'
    AND COALESCE(UPPER(u.TYPE), 'PERSON') <> 'SNOWFLAKE_SERVICE'
    AND u.NAME <> 'WORKSHEETS_APP_USER'
    AND u.NAME <> CURRENT_USER()
),
creds AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.CREDENTIALS>
    SELECT c.USER_NAME, c.NAME AS CREDENTIAL_NAME, UPPER(c.TYPE) AS CREDENTIAL_TYPE, UPPER(c.STATUS) AS STATUS,
           c.CREATED_ON, c.LAST_USED_ON, c.EXPIRATION_DATE
    FROM SNOWFLAKE.ACCOUNT_USAGE.CREDENTIALS c
    WHERE UPPER(c.TYPE) IN ('KEYPAIR', 'PAT')
    --<else>
    -- SELECT NULL::VARCHAR AS USER_NAME, NULL::VARCHAR AS CREDENTIAL_NAME, NULL::VARCHAR AS CREDENTIAL_TYPE, NULL::VARCHAR AS STATUS,
    --        NULL::TIMESTAMP_NTZ AS CREATED_ON, NULL::TIMESTAMP_NTZ AS LAST_USED_ON, NULL::TIMESTAMP_NTZ AS EXPIRATION_DATE
    -- FROM params WHERE 1 = 0
    --</optional>
),
findings AS (
  SELECT c.USER_NAME || ': ' || IFF(c.CREDENTIAL_TYPE = 'PAT', 'access token ', 'key pair ') || COALESCE(c.CREDENTIAL_NAME, '(unnamed)') AS ENTITY,
         IFF(c.STATUS = 'EXPIRED' OR c.EXPIRATION_DATE < win.NOW_UTC, 'low', 'medium') AS SEVERITY,
         CASE WHEN c.STATUS = 'EXPIRED' OR c.EXPIRATION_DATE < win.NOW_UTC
              THEN 'Expired' || COALESCE(' on ' || TO_VARCHAR(CAST(c.EXPIRATION_DATE AS DATE), 'YYYY-MM-DD'), '') || ' and still present.'
              WHEN c.LAST_USED_ON IS NULL
              THEN 'Active, created ' || TO_VARCHAR(CAST(c.CREATED_ON AS DATE), 'YYYY-MM-DD') || ', and no use on record.'
              ELSE 'Active, last used ' || TO_VARCHAR(CAST(c.LAST_USED_ON AS DATE), 'YYYY-MM-DD') || ', '
                   || TO_VARCHAR(DATEDIFF('day', c.LAST_USED_ON, win.NOW_UTC)) || ' days ago.' END AS DETAIL,
         u.NAME AS USER_NAME,
         u.USER_TYPE AS USER_TYPE,
         IFF(c.CREDENTIAL_TYPE = 'PAT', 'programmatic access token', 'key pair') AS CREDENTIAL,
         c.STATUS AS STATUS,
         TO_VARCHAR(CAST(c.CREATED_ON AS DATE), 'YYYY-MM-DD') AS CREATED_OR_SET_ON,
         TO_VARCHAR(CAST(c.LAST_USED_ON AS DATE), 'YYYY-MM-DD') AS LAST_USED_ON,
         TO_VARCHAR(CAST(c.EXPIRATION_DATE AS DATE), 'YYYY-MM-DD') AS EXPIRES_ON
  FROM creds c
  JOIN active_users u ON u.NAME = c.USER_NAME
  CROSS JOIN win
  WHERE c.STATUS = 'EXPIRED'
     OR c.EXPIRATION_DATE < win.NOW_UTC
     OR (c.STATUS = 'ACTIVE' AND c.CREATED_ON < win.USAGE_START
         AND (c.LAST_USED_ON IS NULL OR c.LAST_USED_ON < win.USAGE_START))
  UNION ALL
  SELECT u.NAME || ': password' AS ENTITY,
         'low' AS SEVERITY,
         'Password last set ' || TO_VARCHAR(CAST(u.PASSWORD_LAST_SET_TIME AS DATE), 'YYYY-MM-DD') || ', '
           || TO_VARCHAR(DATEDIFF('day', u.PASSWORD_LAST_SET_TIME, win.NOW_UTC)) || ' days ago. Older than the '
           || TO_VARCHAR(p.PASSWORD_MAX_AGE_DAYS) || ' days set in PASSWORD_MAX_AGE_DAYS (your own policy).' AS DETAIL,
         u.NAME AS USER_NAME,
         u.USER_TYPE AS USER_TYPE,
         'password' AS CREDENTIAL,
         CAST(NULL AS VARCHAR) AS STATUS,
         TO_VARCHAR(CAST(u.PASSWORD_LAST_SET_TIME AS DATE), 'YYYY-MM-DD') AS CREATED_OR_SET_ON,
         CAST(NULL AS VARCHAR) AS LAST_USED_ON,
         CAST(NULL AS VARCHAR) AS EXPIRES_ON
  FROM active_users u
  CROSS JOIN win
  CROSS JOIN params p
  WHERE u.HAS_PASSWORD = TRUE
    AND u.PASSWORD_LAST_SET_TIME < win.PASSWORD_CUTOFF
)
SELECT ENTITY, SEVERITY, DETAIL, USER_NAME, USER_TYPE, CREDENTIAL, STATUS, CREATED_OR_SET_ON, LAST_USED_ON, EXPIRES_ON
FROM findings
ORDER BY SEVERITY DESC, ENTITY
;
