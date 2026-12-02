"""Run the shipped Snowflake SQL on DuckDB.

`DuckConn` is a fake DB-API connection. The real runner talks to it exactly as it talks to the
Snowflake connector, so the tests exercise the shipped check files and the shipped runner:

  * every statement is transpiled with sqlglot (read="snowflake", write="duckdb");
  * the clock expression every check uses is replaced by a fixed timestamp (FROZEN_NOW);
  * CURRENT_ROLE() and CURRENT_USER() are replaced by the fixture role and user;
  * a --<duckdb: name> fragment is replaced by its DuckDB text from duckdb_overrides.py;
  * SHOW WAREHOUSES is answered from the fixture table SNOWFLAKE.ACCOUNT_USAGE.SHOW_WAREHOUSES;
  * the view probe is answered from DuckDB's own catalog;
  * the account identity query is answered from fixtures.ACCOUNT.

Nothing in here connects to Snowflake.
"""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
for p in (HERE, SRC):
    if p not in sys.path:
        sys.path.insert(0, p)

import sqlglot  # noqa: E402

import duckdb_overrides  # noqa: E402
import fixtures  # noqa: E402
import schema  # noqa: E402
from vw_selfcheck import findings, guard, pricing, runner  # noqa: E402

FROZEN_NOW = "2026-11-30 14:00:00"                  # UTC
CLOCK_SQL = "CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())"      # the only clock a check may use
FROZEN_CLOCK_DUCK = f"CAST('{FROZEN_NOW}' AS TIMESTAMP_NTZ)"
ROLE_SQL = "CURRENT_ROLE()"                         # the role the session runs as: left out of access findings
USER_SQL = "CURRENT_USER()"

_PROBE_TABLE = "SNOWFLAKE.INFORMATION_SCHEMA.COLUMNS"
_PROBE_SUB = ("(SELECT UPPER(table_schema) AS TABLE_SCHEMA, UPPER(table_name) AS TABLE_NAME, "
              "UPPER(column_name) AS COLUMN_NAME FROM information_schema.columns "
              "WHERE UPPER(table_catalog) = 'SNOWFLAKE' AND UPPER(table_name) <> 'SHOW_WAREHOUSES' "
              "AND UPPER(table_name) NOT LIKE '%__HIDDEN')")
_DUCK_BLOCK = re.compile(r"--<duckdb:\s*(\w+)\s*>[^\n]*\n(.*?)--</duckdb>", re.S)

WH_CONFIG_FROM_FIXTURE = (
    "    SELECT " + ", ".join(f'"{col}" AS {alias}' for alias, col, _ in runner.WH_CONFIG_COLUMNS)
    + f"\n    FROM SNOWFLAKE.{schema.SHOW_WAREHOUSES_TABLE}\n")


_PLACEHOLDER = "VW_DUCKDB_OVERRIDE_"
_PLACEHOLDER_SELECT = re.compile(r"SELECT\s+1\s+AS\s+" + _PLACEHOLDER + r"(\w+)", re.I)


def mark_duckdb_overrides(sql: str) -> str:
    """Swap each --<duckdb: name> ... --</duckdb> fragment for a placeholder SELECT.

    A fragment must be one complete query (for example a whole CTE body). The placeholder goes
    through sqlglot untouched; `fill_duckdb_overrides` then puts the raw DuckDB text from
    duckdb_overrides.py in its place, so that text is never rewritten by the transpiler.
    """
    def repl(m):
        name = m.group(1)
        if name not in duckdb_overrides.OVERRIDES:
            raise KeyError(f"no DuckDB override named {name!r} in tests/duckdb_overrides.py")
        return f"SELECT 1 AS {_PLACEHOLDER}{name.upper()}\n"
    return _DUCK_BLOCK.sub(repl, sql)


def fill_duckdb_overrides(duck_sql: str) -> str:
    by_upper = {k.upper(): v for k, v in duckdb_overrides.OVERRIDES.items()}
    return _PLACEHOLDER_SELECT.sub(lambda m: by_upper[m.group(1).upper()].strip(), duck_sql)


def transpile(sql: str) -> str:
    """Snowflake -> DuckDB for one statement, with the --<duckdb: name> fragments swapped."""
    out = sqlglot.transpile(mark_duckdb_overrides(sql), read="snowflake", write="duckdb")
    out = [s for s in out if s and s.strip()]
    if len(out) != 1:
        raise ValueError(f"expected one statement, got {len(out)}")
    return fill_duckdb_overrides(out[0])


def session_literals(sql: str) -> str:
    """CURRENT_ROLE() and CURRENT_USER() as the fixture literals (the tool's own role and user)."""
    return (sql.replace(ROLE_SQL, "'" + fixtures.ACCOUNT["role"] + "'")
               .replace(USER_SQL, "'" + fixtures.SESSION_USER + "'"))


def to_duckdb(sql: str) -> str:
    """Snowflake SQL text -> DuckDB SQL text (one statement)."""
    sql = sql.replace(CLOCK_SQL, FROZEN_CLOCK_DUCK)
    sql = session_literals(sql)
    sql = sql.replace(_PROBE_TABLE, _PROBE_SUB + " AS probe_columns")
    return transpile(sql)


class _Cursor:
    def __init__(self, conn: "DuckConn"):
        self.conn = conn
        self.description = None
        self._rows: list[tuple] = []

    def execute(self, sql: str):
        self.conn.statements.append(sql)
        guard.assert_read_only(sql)          # belt and braces: the fake refuses what Snowflake must never get
        if sql.strip() == guard.IDENTITY_SQL:
            a = self.conn.identity
            self._set(["CURRENT_ACCOUNT()", "CURRENT_ACCOUNT_NAME()", "CURRENT_ORGANIZATION_NAME()",
                       "CURRENT_ROLE()", "CURRENT_REGION()"],
                      [(a["locator"], a["name"], a["organization"], a["role"], a["region"])])
            return self
        if re.match(r"\s*SHOW\s+WAREHOUSES\s*;?\s*$", sql, re.I):
            cols = [c for c, _ in schema.SHOW_WAREHOUSES]
            if self.conn.show_error:
                raise RuntimeError(self.conn.show_error)
            if not self.conn.show_visible:
                self._set(cols, [])
                return self
            cur = self.conn.con.execute(
                "SELECT " + ", ".join(f'"{c}"' for c in cols) + f" FROM SNOWFLAKE.{schema.SHOW_WAREHOUSES_TABLE}")
            self._set(cols, cur.fetchall())
            return self
        if self.conn.fail_probe and _PROBE_TABLE in sql:
            raise RuntimeError("SQL compilation error: Object 'SNOWFLAKE.INFORMATION_SCHEMA.COLUMNS' does not exist or not authorized.")
        cur = self.conn.con.execute(to_duckdb(sql))
        self._set([d[0] for d in cur.description], cur.fetchall())
        return self

    def _set(self, cols, rows):
        self.description = [(c,) for c in cols]
        self._rows = list(rows)

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, n):
        rows, self._rows = self._rows[:n], self._rows[n:]
        return rows

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def close(self):
        pass


class DuckConn:
    """Looks like a Snowflake connection to runner.py and guard.py; answers from a DuckDB fixture."""

    def __init__(self, con, identity: dict | None = None, show_visible: bool = True, show_error: str = "",
                 fail_probe: bool = False):
        self.con = con
        self.identity = dict(identity or fixtures.ACCOUNT)
        self.show_visible = show_visible
        self.show_error = show_error
        self.fail_probe = fail_probe
        self.statements: list[str] = []
        self.closed = False

    def cursor(self):
        return _Cursor(self)

    def close(self):
        self.closed = True


def run_fixture(kind: str = "demo", only: str | None = None, overrides: dict | None = None,
                show_visible: bool = True, fail_probe: bool = False, prices: "pricing.Prices | None" = None,
                read_rate_sheet: bool = False, **build_kwargs):
    """Build a fixture account, run every check through the real runner, return (document, run, conn)."""
    con = fixtures.build(kind, **build_kwargs)
    conn = DuckConn(con, show_visible=show_visible, fail_probe=fail_probe)
    identity = guard.verify_identity(conn, fixtures.ACCOUNT["locator"], deny=[])
    run = runner.run_all(conn, only=only, overrides=overrides)
    price_notes: list[str] = []
    if prices is None:
        rows = None
        if read_rate_sheet:
            rows = read_rate_sheet_rows(conn, identity["locator"], run.probe)
        prices, price_notes = pricing.resolve_prices(rate_sheet_rows=rows)
    doc = findings.build_document(run, prices, identity=identity, price_notes=price_notes,
                                  generated_at=FROZEN_NOW + " UTC", company=fixtures.COMPANY)
    return doc, run, conn


def read_rate_sheet_rows(conn, locator: str, probe) -> list[dict] | None:
    from vw_selfcheck import cli
    return cli.read_rate_sheet(runner.Session(conn), locator, probe)


def run_check_sql(con, check, probe=None, overrides: dict | None = None) -> list[dict]:
    """Spec mode: wh_config is read FROM the fixture table instead of inlined VALUES. Returns dict rows."""
    sql, _ = runner.prepare_sql(check, probe, None, overrides, wh_replacement=WH_CONFIG_FROM_FIXTURE)
    cur = con.execute(to_duckdb(sql))
    cols = [d[0].upper() for d in cur.description]
    return [{c: runner.plain(v) for c, v in zip(cols, t)} for t in cur.fetchall()]


_CACHE: dict = {}


def cached_fixture(kind: str = "demo"):
    """(document, run, conn) for an unmodified fixture account, built once per test process. Read only."""
    if kind not in _CACHE:
        _CACHE[kind] = run_fixture(kind)
    return _CACHE[kind]


class hidden_view:
    """Context manager: make one fixture view invisible (as if the role had no access), then put it back."""

    def __init__(self, con, view: str):
        self.con = con
        self.name = "SNOWFLAKE." + (view if "." in view else "ACCOUNT_USAGE." + view)
        self.short = self.name.split(".")[-1]

    def __enter__(self):
        self.con.execute(f"ALTER TABLE {self.name} RENAME TO {self.short}__HIDDEN")
        return self

    def __exit__(self, *exc):
        self.con.execute(f"ALTER TABLE {self.name}__HIDDEN RENAME TO {self.short}")
        return False


def run_on(con, **kwargs):
    """Run every check on an existing fixture database. Returns (document, run, conn)."""
    conn = DuckConn(con, **{k: v for k, v in kwargs.items() if k in ("show_visible", "show_error", "fail_probe")})
    identity = guard.verify_identity(conn, fixtures.ACCOUNT["locator"], deny=[])
    run = runner.run_all(conn, only=kwargs.get("only"), overrides=kwargs.get("overrides"))
    prices, notes = pricing.resolve_prices()
    doc = findings.build_document(run, prices, identity=identity, price_notes=notes,
                                  generated_at=FROZEN_NOW + " UTC", company=fixtures.COMPANY)
    return doc, run, conn


def by_check(doc: dict, check_id: str) -> list[dict]:
    return [f for f in doc["findings"] if f["check_id"] == check_id]


def finding(doc: dict, check_id: str, entity: str) -> dict | None:
    for f in by_check(doc, check_id):
        if f["entity"] == entity:
            return f
    return None


def coverage(doc: dict, check_id: str) -> dict:
    for c in doc["coverage"]:
        if c["check_id"] == check_id:
            return c
    raise KeyError(check_id)
