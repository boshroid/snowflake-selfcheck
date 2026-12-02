# Changelog

## 0.1.0 (2026-12-02)

First release.

The report leads with one headline: the estimated avoidable spend a month, the formula behind it
in one line, and the count of access findings. When no cost check can run it says "Not estimated"
instead of $0.

Commands: `run`, `sql`, `demo`.

Built for the compile time of the `ACCOUNT_USAGE` views: every query reads each view once, the role
hierarchy is read once per run and followed in Python (no recursive SQL), every statement has a
timeout (`--statement-timeout`, default 300 seconds) after which the run goes on, and each check is
printed with its elapsed seconds as it finishes.

### Warehouses

- WH_AUTOSUSPEND: auto-suspend is off or longer than 5 minutes
- WH_IDLE: a large share of the warehouse bill is idle time
- WH_OVERSIZED: warehouse looks larger than its queries need
- WH_MULTICLUSTER: multi-cluster warehouse keeps extra clusters running
- WH_CLOUD_SERVICES: cloud services billed above the 10% allowance
- WH_GEN2_PREMIUM: Gen2 warehouses and the rate premium they pay (for information)

### AI spend

- AI_ALLIN: AI spend, de-duplicated across the usage views
- AI_DOUBLE_COUNT: what summing every AI usage view would overstate (for information)
- AI_DEPRECATED_VIEWS: retiring AI usage views still visible in the account (for information)
- AI_LARGE_WAREHOUSE: AI functions called from a warehouse larger than MEDIUM

### Storage

- ST_UNUSED_TABLES: tables with no recorded read or write in 90 days
- ST_TIME_TRAVEL_FAILSAFE: Time Travel and Fail-safe hold as much as the table itself, or more
- ST_TRANSIENT_CANDIDATES: permanent tables that look rebuildable and pay for Fail-safe

### Access

- AC_SENSITIVE_REACH: sensitive tables that PUBLIC or many users can read, with role chains
- AC_UNUSED_PRIVILEGES: grants with no evidence of use in 90 days, with a commented-out revoke
  script and its undo script
- AC_ACCOUNTADMIN: who can use ACCOUNTADMIN (built from the source queries AC_SRC_ROLE_EDGES and
  AC_SRC_USER_ROLES)
- AC_NO_MFA: people who sign in with a password and have no MFA
- AC_STALE_USERS: active users with no successful login in 90 days
- AC_STALE_KEYS: keys, tokens and passwords that are unused, expired or old

### Known limits of this release

- Tested on DuckDB fixtures, by a parity run of every shipped query on a real Snowflake account
  (fixture rows inlined as `VALUES`), and by an end-to-end run against a real account with a
  read-only role. No figures from other accounts.
- Role chains and the ACCOUNTADMIN count need the command-line tool; the worksheet pack has the
  flat queries they are built from.
- One account at a time. Adaptive and Interactive warehouses are left out of the idle checks.
