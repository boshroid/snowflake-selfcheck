-- @id: AC_SRC_ROLE_EDGES
-- @title: Role-to-role grants (the role hierarchy)
-- @category: access
-- @kind: source
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES
-- @max_rows: 200000
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles
-- @docs: https://docs.snowflake.com/en/user-guide/security-access-control-overview
--
-- Source query for AC_ACCOUNTADMIN and AC_SENSITIVE_REACH: every active grant of one account role
-- to another. CHILD_ROLE has been granted to PARENT_ROLE, so PARENT_ROLE can do everything
-- CHILD_ROLE can. It makes no finding by itself.
--
-- The command-line tool runs this once and walks the hierarchy in Python (who inherits what, and
-- the chain text USER > ROLE_A > ROLE_B). It is not done in SQL on purpose: on my test account
-- every reference to GRANTS_TO_ROLES added 9 to 12 seconds of compilation, a recursive CTE over
-- it took about 27 seconds, and a statement naming the view three times took about 50, on an
-- account with 8 roles. In a worksheet you get the edges; following them is up to you.
--
-- Membership rows are PRIVILEGE = 'USAGE' on a role. (OWNERSHIP on a role is its owner, not a
-- member, and is left out.) The documentation writes the grantee kind as 'ACCOUNT ROLE'; accounts
-- return 'ROLE'. Both are accepted. Database, application and instance roles are not followed.
WITH params AS (
  SELECT 10 AS MAX_CHAIN_DEPTH     -- role-to-role steps the command-line tool follows upwards
),
role_grants AS (
  SELECT g.NAME AS CHILD_ROLE, g.GRANTEE_NAME AS PARENT_ROLE, g.GRANTED_ON, g.GRANTED_TO
  FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES g
  WHERE g.DELETED_ON IS NULL
    AND g.PRIVILEGE = 'USAGE'
    AND g.GRANTED_ON IN ('ROLE', 'ACCOUNT ROLE')
    AND g.GRANTED_TO IN ('ROLE', 'ACCOUNT ROLE')
)
SELECT DISTINCT r.CHILD_ROLE,
       r.PARENT_ROLE,
       r.GRANTED_ON,
       r.GRANTED_TO,
       IFF(r.PARENT_ROLE = CURRENT_ROLE(), 1, 0) AS PARENT_IS_SESSION_ROLE,
       p.MAX_CHAIN_DEPTH AS MAX_CHAIN_DEPTH
FROM role_grants r
CROSS JOIN params p
ORDER BY CHILD_ROLE, PARENT_ROLE
;
