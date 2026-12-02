# VibeWright Self-Check for Snowflake

A local, read-only cost and access self-check for a Snowflake account. It is a set of SQL files and
a small Python command-line tool. You run it yourself, with a read-only role you create and
control; it reads account metadata (usage views, grants, table sizes), and writes one HTML report
to your disk. Nothing leaves your machine and nothing in the account is changed. It is free and
open source (MIT).

## The headline number

The report leads with one figure, in large type:

> **Estimated avoidable spend: $X a month**
> Sum of the N cost findings below (each credit counted once) at $3.00 per credit, $2.00 per AI
> credit and $23 per TB-month, list prices assumed. That is P% of the roughly $Y a month this
> account spent over the last 30 days (billed credits and stored bytes at the same prices).
> Plus N access findings (H high, M medium, L low); they carry no dollar figure.

Every dollar figure is an **estimate**: units (credits or TB) from a stated formula, times a price.
If the role cannot see the cost views, the headline says "Not estimated" instead of showing $0 as
if the account were clean. The formula for the headline and for every finding is in
[docs/CHECKS.md](docs/CHECKS.md).

To see what a report looks like without connecting to anything, open
[sample/sample-report.html](sample/sample-report.html) (fictional data: Acme Outfitters, account
DEMO1234), or run the `demo` command below.

## What it checks

**Warehouses** (savings in Platform credits)

- auto-suspend off or longer than 5 minutes, and the idle credits it costs
- a large idle share where auto-suspend is already short, or where settings are not visible
- warehouses larger than their queries need
- multi-cluster warehouses that keep extra clusters running
- cloud services billed above the daily 10% allowance
- the premium paid for Gen2 warehouses (for information)

**AI spend** (AI credits and Platform credits)

- AI spend counted once across the usage views, by feature, user, model and warehouse
- how much a dashboard that sums every AI view would overstate
- retiring AI usage views that reports may still read
- AI functions called from a warehouse larger than Medium

**Storage** (savings in TB)

- tables with no recorded read or write in 90 days (needs Enterprise Edition)
- Time Travel bytes that a 1-day retention would no longer hold
- permanent tables that look rebuildable and pay for Fail-safe

**Access** (severity, no dollars)

- tagged or masked tables that PUBLIC or many users can read, with the role chain from each user
- grants with no evidence of use in 90 days, with a commented-out revoke script and its undo
- who can use ACCOUNTADMIN, directly or through another role
- people who sign in with a password and have no MFA
- active users with no successful login in 90 days
- unused or expired key pairs and access tokens, and old passwords

## What it never does

- **No writes.** Every statement the tool sends is a single `SELECT`, `WITH` or `SHOW`. A guard
  refuses anything else before it reaches the connection. (The connection is opened with three
  session settings of its own: a query tag, the UTC time zone and a statement timeout.) Suggested fixes are text in the report.
  The revoke script is a file in which every statement is commented out; the tool never runs it.
- **No query text.** No check selects `QUERY_TEXT`, `ERROR_MESSAGE` or `BIND_VALUES`, and no check
  reads a row of your tables. It works from metadata only.
- **Nothing leaves the machine.** The tool talks to your Snowflake account and to nothing else. The
  report is one self-contained HTML file with no scripts and no external requests.
- **No wrong account.** `--expect-account` is required. The run stops before connecting if the
  connection is configured for another account, and again after connecting if the account that
  answers is not the one you named. You can also list accounts that must never be touched in the
  `VW_SELFCHECK_DENY_ACCOUNTS` environment variable.

## Install and run

You need Python 3.10 or newer (I develop and test on 3.11).

1. Clone this repository, or download and unzip it.
2. Try the demo. It needs nothing but Python and writes a sample report from fictional data:

   ```
   cd src
   python -m vw_selfcheck demo --out ../selfcheck-demo
   ```

3. For a real run, install the Snowflake connector:

   ```
   pip install snowflake-connector-python
   ```

4. Create the read-only role. Open `src/vw_selfcheck/sql/setup/selfcheck_role.sql`, **read it**,
   change the names if you like, and run it yourself as ACCOUNTADMIN. It creates a role that can
   read the metadata views and nothing else, an X-Small warehouse that suspends after 60 seconds,
   and a key-pair-only service user. The file explains every grant and ends with a commented-out
   teardown. The tool never runs this file.

5. Add a key-pair connection to `~/.snowflake/connections.toml`:

   ```toml
   [selfcheck]
   account = "YOURORG-YOURACCOUNT"
   user = "VW_SELFCHECK_SVC"
   authenticator = "SNOWFLAKE_JWT"
   private_key_file = "/path/to/vw_selfcheck_key.p8"
   role = "VW_SELFCHECK_READER"
   warehouse = "VW_SELFCHECK_WH"
   ```

6. Run it:

   ```
   cd src
   python -m vw_selfcheck run --connection selfcheck --expect-account YOURORG-YOURACCOUNT --out ../selfcheck-out
   ```

   It writes `report.html` and `findings.json`, and `revoke/revoke_DRYRUN.sql` with
   `revoke/undo_regrant.sql` when the access checks found grants with no evidence of use. It prints
   the headline and how many seconds of warehouse time the run used.

The report holds account metadata (names of warehouses, tables, roles and users). Treat it like any
internal document.

Other things the command can do:

- `python -m vw_selfcheck sql --out DIR` writes the SQL pack. Each file is one statement that runs
  as it is in a Snowsight worksheet, with its tunables in the first CTE, so you can use the checks
  with no Python at all. The pack has a short README of its own.
- `--only warehouses|ai|storage|access` runs one area. `--days 14` changes the cost window.
  `--statement-timeout 120` changes how long a single statement may run.
  `--param NAME=VALUE` changes a threshold, for example `--param WIDE_REACH_USERS=25`.
- If you would rather have an installed `vw-selfcheck` command than `cd src`, the repository has a
  standard `pyproject.toml`.

## Prices, and how to override them

Dollars are units times one of three prices. For each price the tool uses, in this order:

1. your flag: `--usd-per-credit`, `--usd-per-ai-credit`, `--usd-per-tb-month`;
2. your account's own rate sheet (`SNOWFLAKE.ORGANIZATION_USAGE.RATE_SHEET_DAILY`), when the role can
   read it and it is in US dollars;
3. a list price, labelled "list price assumed" in the report: US$3.00 per Platform credit
   (Enterprise Edition, on demand, AWS US; Standard is $2.00, Business Critical $4.00), US$2.00
   per AI credit, US$23.00 per TB a month. Source: Snowflake Service Consumption Table, effective
   2026-11-20.

Your contract price may differ from the list price, so pass your own numbers when you know them.
The report shows which price was used and where it came from.

## How the estimates are made

[docs/CHECKS.md](docs/CHECKS.md) has one section per check: what it reads, the threshold, the exact
formula, the Snowflake documentation the rule rests on, the limits, and what Snowflake already
shows for free. Two rules hold everywhere. Each credit and each stored byte is claimed by one
finding only, so the estimates can be added up. And where a rule needs an assumption (for example
"half of the idle credits" when warehouse settings are not visible), the finding says so.

## How it was tested

Every check runs against fictional accounts built in DuckDB. The shipped SQL files are transpiled
from Snowflake SQL to DuckDB with sqlglot, and the results are compared with hand-calculated
numbers: for each check, an entity that must be reported and one that must stay quiet for a stated
reason. Every shipped query has also passed a parity run on a real Snowflake account, with the
fixture rows inlined as `VALUES` and the results compared with the DuckDB results. And the tool has
been run end to end against a real account with a read-only role and every cost, storage and
access view readable: every check ran without error. That account is small, with almost no
spend and no AI usage, so the savings and AI arithmetic are proven by the fixtures and the parity
run, not by live rows. That is all the testing there is.

To run the tests: `pip install duckdb sqlglot`, then `python -m unittest discover -s tests` from the
repository folder with `src` on `PYTHONPATH`. They never connect to Snowflake.

## Limits

- It reads metadata, so it sees what Snowflake records. `ACCOUNT_USAGE` views lag by up to a few
  hours, and some are not visible to every role or edition; the Coverage section of the report
  lists every check that could not run and why.
- "No recorded read or write" and "no evidence of use" mean what they say. A table used once a
  year, a role used only as a secondary role, and a table read only by a data-sharing consumer all
  look idle. Review before you drop or revoke anything.
- Estimates assume the pattern of the window continues. They come from stated formulas and are
  not a quote or a bill.
- Adaptive and Interactive warehouses are left out of the idle and auto-suspend checks, because
  they are billed differently.
- The tool looks at one account at a time.
- **Run time.** Most of a run is Snowflake compiling statements over the `ACCOUNT_USAGE` views, not
  reading rows: on my small test account one reference to `GRANTS_TO_ROLES` cost about 9 seconds
  of compilation. So every check reads each view once, and the role hierarchy is read once and
  followed in Python. Each statement is cancelled after 300 seconds (`--statement-timeout N`); a
  check that times out is listed as such in the report and the rest of the run goes on. The
  command prints each check with its seconds as it finishes, and the report's Coverage table
  shows the same, so you can see where the time went.
- Role chains, the users behind a sensitive table and the ACCOUNTADMIN count are worked out by the
  command-line tool. The SQL pack gives you the flat queries they are built from.

## What Snowflake already gives you

Look at these first; they are built in.

- **Optimization insights** in Snowsight (Admin, Cost management) flag idle warehouses, large
  tables that are never queried, tables that are written but not read, and short-lived permanent
  tables, refreshed weekly.
- **Trust Center.** The Security Essentials scanner package is on by default and its scheduled
  runs are free; it checks MFA enrolment for password users and the account network policy. The
  CIS Benchmarks package covers more (the number of ACCOUNTADMIN users, users with no login in 90
  days), but it has to be enabled first and its runs use serverless credits.

Where a check overlaps one of these, the report says so next to the finding. What this tool adds
is a credit or TB figure on each finding, AI spend counted once, the role chains to sensitive
tables, grants with no evidence of use, and one ranked list for all of it.

## Licence

MIT. See [LICENSE](LICENSE).

Not affiliated with Snowflake Inc. Snowflake is a trademark of Snowflake Inc.

## If you want a second pair of eyes

The tool is free and stays free: https://vibe-wright.com/snowflake-self-check

If you would like someone to go through the access side of your account with you, I do a
fixed-price access audit for US$750: https://vibe-wright.com/snowflake-access-map
