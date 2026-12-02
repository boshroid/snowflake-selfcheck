-- @id: AC_SENSITIVE_REACH
-- @title: Sensitive tables that PUBLIC or many users can read
-- @category: access
-- @unit: none
-- @requires: SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES Without it tables are found through masking policies only.
-- @optional: SNOWFLAKE.ACCOUNT_USAGE.POLICY_REFERENCES Without it tables are found through column tags only.
-- @summary: A table counts as sensitive here when one of its columns carries a tag or a masking policy:
-- @summary: somebody marked that column on purpose. For each such table I take the roles that hold SELECT
-- @summary: or OWNERSHIP on it, follow every role-to-role grant upwards, and list the active users at the
-- @summary: top of each chain. Severity is high when the chain ends at PUBLIC, which every user and role
-- @summary: holds, and medium when at least WIDE_REACH_USERS users (10 by default) can read the table.
-- @summary: Tables below that produce no finding. Limits: any column tag counts, including tags that are
-- @summary: not about privacy; a tag set on the table or schema and inherited by the column is not in
-- @summary: TAG_REFERENCES, and that view only lists objects the role running this can access, so with a
-- @summary: role that holds no privilege on your databases some tagged columns may be missing from it;
-- @summary: a masking policy may hide the value from some of these roles, which this does
-- @summary: not evaluate; I do not check USAGE on the database and schema, which a role also needs;
-- @summary: privileges held by database roles and privileges granted straight to a user are not followed.
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/tag_references
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/policy_references
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles
-- @docs: https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users
-- @docs: https://docs.snowflake.com/en/user-guide/security-access-control-overview
-- @docs: https://docs.snowflake.com/en/user-guide/tag-based-masking-policies
-- @overlaps: Snowsight shows the grants on one object at a time and the roles of one user at a time. It does not put the two together into a list of who can reach each tagged or masked table.
--
-- This statement returns one row per sensitive table and role that holds SELECT or OWNERSHIP on
-- it DIRECTLY. That is the part that needs the database. The command-line tool then follows the
-- role hierarchy in Python (source queries AC_SRC_ROLE_EDGES and AC_SRC_USER_ROLES), counts the
-- users behind each table, writes the chains (USER > ROLE_A > ROLE_B) and keeps only the tables
-- that PUBLIC or WIDE_REACH_USERS users can read. In a worksheet you see the direct holders:
-- a row with SEVERITY 'high' is a direct grant to PUBLIC; the rest need the hierarchy.
-- If TAG_REFERENCES or POLICY_REFERENCES is not visible to your role, swap the two branches of
-- that optional block by hand (comment the first, uncomment the second).
-- Left out: the SNOWFLAKE database, personal databases (USER$...), dropped objects, revoked
-- grants, and the role this session runs as.
WITH params AS (
  SELECT 10 AS WIDE_REACH_USERS,     -- this many users or more is "wide reach" (your own policy)
         12 AS MAX_CHAINS_SHOWN      -- role chains listed per table (the user count is always complete)
),
tagged AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES>
    SELECT t.OBJECT_DATABASE AS DB, t.OBJECT_SCHEMA AS SCH, t.OBJECT_NAME AS TBL, t.COLUMN_NAME AS COL,
           'tag ' || t.TAG_NAME AS MARK
    FROM SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES t
    WHERE t.DOMAIN = 'COLUMN' AND t.OBJECT_DELETED IS NULL
    --<else>
    -- SELECT NULL::VARCHAR AS DB, NULL::VARCHAR AS SCH, NULL::VARCHAR AS TBL, NULL::VARCHAR AS COL, NULL::VARCHAR AS MARK FROM params WHERE 1 = 0
    --</optional>
),
masked AS (
    --<optional: SNOWFLAKE.ACCOUNT_USAGE.POLICY_REFERENCES>
    SELECT r.REF_DATABASE_NAME AS DB, r.REF_SCHEMA_NAME AS SCH, r.REF_ENTITY_NAME AS TBL, r.REF_COLUMN_NAME AS COL,
           'masking policy ' || r.POLICY_NAME AS MARK
    FROM SNOWFLAKE.ACCOUNT_USAGE.POLICY_REFERENCES r
    WHERE r.POLICY_KIND = 'MASKING_POLICY' AND r.REF_COLUMN_NAME IS NOT NULL
    --<else>
    -- SELECT NULL::VARCHAR AS DB, NULL::VARCHAR AS SCH, NULL::VARCHAR AS TBL, NULL::VARCHAR AS COL, NULL::VARCHAR AS MARK FROM params WHERE 1 = 0
    --</optional>
),
marks AS (
  SELECT DB, SCH, TBL, COL, MARK FROM tagged
  UNION ALL
  SELECT DB, SCH, TBL, COL, MARK FROM masked
),
sensitive AS (
  SELECT DB, SCH, TBL,
         COUNT(DISTINCT COL) AS SENSITIVE_COLUMNS,
         NULLIF(LISTAGG(DISTINCT MARK || ' on ' || COL, '; ') WITHIN GROUP (ORDER BY MARK || ' on ' || COL), '') AS MARKS
  FROM marks
  WHERE DB IS NOT NULL AND UPPER(DB) <> 'SNOWFLAKE' AND DB NOT LIKE 'USER$%'
  GROUP BY DB, SCH, TBL
),
read_grants AS (
  -- account roles that hold SELECT or OWNERSHIP on a table or view (the only read of GRANTS_TO_ROLES)
  SELECT DISTINCT g.TABLE_CATALOG AS DB, g.TABLE_SCHEMA AS SCH, g.NAME AS TBL, g.GRANTEE_NAME AS HOLDER
  FROM SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES g
  WHERE g.DELETED_ON IS NULL
    AND g.PRIVILEGE IN ('SELECT', 'OWNERSHIP')
    AND (g.GRANTED_ON LIKE '%TABLE%' OR g.GRANTED_ON LIKE '%VIEW%')
    AND g.GRANTED_TO IN ('ROLE', 'ACCOUNT ROLE')
    AND g.GRANTEE_NAME <> CURRENT_ROLE()
)
SELECT s.DB || '.' || s.SCH || '.' || s.TBL AS ENTITY,
       IFF(h.HOLDER = 'PUBLIC', 'high', 'low') AS SEVERITY,
       IFF(h.HOLDER = 'PUBLIC',
           'SELECT or OWNERSHIP on this table is granted to PUBLIC, which every user and role holds.',
           'Role ' || h.HOLDER || ' holds SELECT or OWNERSHIP on this table directly. Who inherits that role is worked out by the command-line tool.') AS DETAIL,
       h.HOLDER AS HOLDER_ROLE,
       s.MARKS AS SENSITIVE_BECAUSE,
       s.SENSITIVE_COLUMNS AS SENSITIVE_COLUMNS,
       p.WIDE_REACH_USERS AS WIDE_REACH_USERS,
       p.MAX_CHAINS_SHOWN AS MAX_CHAINS_SHOWN
FROM sensitive s
JOIN read_grants h ON h.DB = s.DB AND h.SCH = s.SCH AND h.TBL = s.TBL
CROSS JOIN params p
ORDER BY ENTITY, HOLDER_ROLE
;
