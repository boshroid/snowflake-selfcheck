"""Dev-only: prove that every check parses and behaves the same on real Snowflake as on DuckDB.

    python tests/live_parity.py --connection NAME --expect-account ACCT [--only CHECK_ID ...]

For each check this script
  1. runs it on the DuckDB fixture account (the expected rows), exactly as the unit tests do;
  2. takes the same prepared Snowflake statement and replaces every SNOWFLAKE.ACCOUNT_USAGE.<VIEW>
     reference with an inline subquery built from the same fixture rows
     ((SELECT $1::TYPE AS COL, ... FROM VALUES (...), (...))), freezes the clock and the region
     the same way the test harness does, and runs it on the real account;
  3. compares the two result sets.

It reads no account data: the only objects touched are the inlined VALUES, plus four small probes
(the clock, region, role and user expressions, the view probe, SHOW WAREHOUSES and the worksheet
form of wh_config). Semi-structured columns (the ACCESS_HISTORY object arrays, USERS.DISABLED) are
inlined as PARSE_JSON(text), so LATERAL FLATTEN and the VARIANT comparisons run on the real engine;
a --<duckdb: name> fragment is sent exactly as shipped. The access source queries
(AC_SRC_ROLE_EDGES, AC_SRC_USER_ROLES) and the flat AC_SENSITIVE_REACH query are check files like any
other and are compared statement by statement; what the tool builds from their rows in Python (the
role chains, AC_ACCOUNTADMIN) is covered by the unit tests, not here. The table at the end also shows
the seconds each statement took on the real engine: watch the ones that read GRANTS_TO_ROLES. It needs
no privilege beyond USAGE on a warehouse. It goes through the same guard as the tool: the account
check before and after connecting, and assert_read_only on every statement.

The unit tests never call main() and never connect. tests/test_live_parity_offline.py imports the
helpers here to check, on DuckDB, that the inlined statements are built correctly.
"""
from __future__ import annotations

import argparse
import math
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fixtures  # noqa: E402
import harness  # noqa: E402  (also puts src on sys.path)
import schema  # noqa: E402
from vw_selfcheck import guard, runner  # noqa: E402

FROZEN_CLOCK_LIVE = f"'{harness.FROZEN_NOW.replace(' ', 'T')}+00:00'::TIMESTAMP_TZ"
REGION_SQL = "CURRENT_REGION()"
APPROXIMATE_COLUMNS = {"P95_EXECUTION_SECONDS": 0.05}      # APPROX_PERCENTILE: allow 5% between engines
ABS_TOL = 0.011                                            # two-decimal rounding can land either side
_VIEW_REF = re.compile(r"\bSNOWFLAKE\.(ACCOUNT_USAGE|ORGANIZATION_USAGE)\.(\w+)\b", re.I)


def lit(value, typ: str) -> str:
    """One fixture value as a Snowflake literal (cast happens in the outer SELECT)."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def inline_view(view: str, rows: list[dict], cols: list[tuple[str, str]], used: set[str]) -> str:
    """(SELECT $1::TYPE AS COL, ... FROM VALUES ...) holding the fixture rows of one view.

    Only columns the statement mentions are inlined, to keep the statement small. A view with no
    rows becomes a typed SELECT with WHERE 1 = 0.
    """
    keep = [(c, t) for c, t in cols if c.upper() in used] or cols[:1]

    def cast(i: int, c: str, t: str) -> str:
        src = f"${i + 1}"
        expr = f"PARSE_JSON({src})" if schema.is_semi_structured(t) else f"{src}::{schema.live_type(t)}"
        return f'{expr} AS "{c}"'
    if not rows:
        nulls = ", ".join(f'NULL::{"VARIANT" if schema.is_semi_structured(t) else schema.live_type(t)} AS "{c}"' for c, t in keep)
        return f"(SELECT {nulls} WHERE 1 = 0)"
    select = ", ".join(cast(i, c, t) for i, (c, t) in enumerate(keep))
    values = ",\n  ".join("(" + ", ".join(lit(r.get(c), t) for c, t in keep) + ")" for r in rows)
    return f"(SELECT {select} FROM VALUES\n  {values})"


def to_live_sql(sql: str, data: dict[str, list[dict]], gateway_time_column: bool = False) -> str:
    """The prepared Snowflake statement with fixture rows inlined and the clock and region frozen."""
    # --<duckdb: name> fragments are left alone: on a real account the Snowflake text inside them is what runs
    code = runner._strip_comments(sql).upper()
    used = set(re.findall(r"[A-Z_][A-Z0-9_$]*", code))

    def repl(m):
        key = f"{m.group(1).upper()}.{m.group(2).upper()}"
        if key not in schema.VIEWS:
            raise KeyError(f"no fixture schema for {key}")
        cols = fixtures.view_columns(key, gateway_time_column)
        rows = fixtures.RATE_SHEET_ROWS if key == "ORGANIZATION_USAGE.RATE_SHEET_DAILY" else data.get(key, [])
        return inline_view(key, rows, cols, used)

    # header comments mention view names too: rewrite code lines only
    out = []
    for line in sql.splitlines():
        if line.lstrip().startswith("--"):
            out.append(line)
            continue
        code_part, sep, comment = line.partition("--")
        if "'" in code_part and code_part.count("'") % 2:      # a "--" inside a string literal: leave the line whole
            code_part, sep, comment = line, "", ""
        out.append(_VIEW_REF.sub(repl, code_part) + sep + comment)
    live = "\n".join(out)
    live = live.replace(harness.CLOCK_SQL, FROZEN_CLOCK_LIVE)
    live = live.replace(REGION_SQL, "'" + fixtures.ACCOUNT["region"] + "'")
    # the access checks leave out the session's own role and user: pin both to the fixture names
    live = live.replace(harness.ROLE_SQL, "'" + fixtures.ACCOUNT["role"] + "'")
    live = live.replace(harness.USER_SQL, "'" + fixtures.SESSION_USER + "'")
    return live


def norm(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return str(v)


def rows_match(expected: list[dict], actual: list[dict]) -> tuple[bool, str]:
    if len(expected) != len(actual):
        return False, f"{len(expected)} rows expected, {len(actual)} returned"
    if expected and set(expected[0]) != set(actual[0]):
        return False, f"columns differ: {sorted(set(expected[0]) ^ set(actual[0]))}"

    def key(r):
        # text columns first (they identify the row), then numbers rounded so tiny differences do not reorder rows
        text = [f"{k}={r[k]}" for k in sorted(r) if isinstance(r[k], str)]
        nums = [f"{k}={'~' if r[k] is None else format(float(r[k]), '.1f')}" for k in sorted(r) if not isinstance(r[k], str)]
        return "|".join(text + nums)
    exp = sorted(expected, key=key)
    act = sorted(actual, key=key)
    for i, (e, a) in enumerate(zip(exp, act)):
        for col in e:
            ev, av = norm(e[col]), norm(a.get(col))
            if isinstance(ev, float) and isinstance(av, float):
                rel = APPROXIMATE_COLUMNS.get(col, 1e-6)
                if not (math.isclose(ev, av, rel_tol=rel, abs_tol=ABS_TOL)):
                    return False, f"row {i + 1} {col}: expected {ev}, got {av}"
            elif ev != av:
                return False, f"row {i + 1} {col}: expected {ev!r}, got {av!r}"
    return True, ""


def expected_results():
    """Run the fixture account on DuckDB through the real runner (this is what the unit tests check)."""
    _doc, run, _conn = harness.run_fixture("demo")
    return run


def probes(session: runner.Session) -> list[tuple[str, bool, str, float]]:
    """Small statements that the DuckDB tests cannot prove because the harness replaces them."""
    out = []

    def one(name, fn):
        t0 = time.monotonic()
        try:
            detail = fn() or ""
            out.append((name, True, detail, time.monotonic() - t0))
        except Exception as ex:
            out.append((name, False, runner.first_line(ex), time.monotonic() - t0))

    def clock():
        _, rows, _ = session.query(f"SELECT DATE_TRUNC('day', DATEADD('hour', -6, {harness.CLOCK_SQL})) AS WIN_END, "
                                   f"{REGION_SQL} AS REGION, {harness.ROLE_SQL} AS ROLE_NAME, "
                                   f"{harness.USER_SQL} IS NOT NULL AS HAS_USER")
        vals = list(rows[0].values())
        return f"window end {vals[0]}, region {vals[1]}, role {vals[2]}, user expression answered: {vals[3]}"

    def view_probe():
        _, rows, _ = session.query(runner.PROBE_SQL)
        p = runner.Probe.from_rows([{k.upper(): v for k, v in r.items()} for r in rows])
        needed = sorted({v for c in runner.load_checks() for v in c.requires})
        missing = [v.split(".")[-1] for v in needed if not p.has(v)]
        return f"{len(p.views)} views visible" + (f"; not visible: {', '.join(missing)}" if missing else "; every required view is visible")

    def show():
        _, rows, _ = session.query(runner.SHOW_WAREHOUSES_SQL)
        cols = {str(k).lower() for k in rows[0]} if rows else set()
        absent = [c for _, c, _ in runner.WH_CONFIG_COLUMNS if rows and c not in cols]
        if absent:
            raise RuntimeError("SHOW WAREHOUSES lacks columns: " + ", ".join(absent))
        return f"{len(rows)} warehouses" + ("" if rows else " (none visible: column names not verified)")

    def worksheet_wh_config():
        # the fragment shipped between the wh_config markers, right after SHOW WAREHOUSES in the same session
        check = next(c for c in runner.load_checks() if c.needs_show)
        fragment = runner._WH_BLOCK.search(check.sql).group(2)
        session.query(runner.SHOW_WAREHOUSES_SQL)
        _, rows, _ = session.query("WITH wh_config AS (\n" + fragment + ")\nSELECT COUNT(*) AS N FROM wh_config")
        return f"{list(rows[0].values())[0]} rows through RESULT_SCAN"

    one("clock, region, role and user expressions", clock)
    one("view probe (INFORMATION_SCHEMA.COLUMNS)", view_probe)
    one("SHOW WAREHOUSES columns", show)
    one("worksheet wh_config fragment", worksheet_wh_config)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run every check on a real account with fixture rows inlined, and compare with DuckDB.")
    ap.add_argument("--connection", required=True)
    ap.add_argument("--expect-account", required=True)
    ap.add_argument("--only", nargs="*", default=None, help="check ids to run (default: all)")
    ap.add_argument("--show-sql", action="store_true", help="print the statement of every failing check")
    args = ap.parse_args(argv)
    only = {c.upper() for c in args.only} if args.only else None

    t_start = time.monotonic()
    data = fixtures.rows_for("demo")
    show_rows = fixtures.show_rows_for("demo")
    run = expected_results()                           # DuckDB side, including the fixture probe
    # the gateway source has a second shape (a START_TIME column): prove that branch too
    _, run_gw, _ = harness.run_fixture("demo", only="ai", gateway_time_column=True)

    try:
        conn, identity = guard.open_connection(args.connection, args.expect_account)
    except guard.AccountGuardError as ex:
        print(f"stopped: {ex}")
        return 2
    print(f"connected: account {identity['locator']}, role {identity['role']} (read-only parity run)")
    results = []
    try:
        session = runner.Session(conn)
        results += [(name, "probe", ok, detail, secs) for name, ok, detail, secs in probes(session)]
        jobs = [(c, run, False) for c in runner.load_checks()]
        jobs.append((run_gw.results["AI_SRC_GATEWAY"].check, run_gw, True))
        for check, source, gw in jobs:
            label = check.id + (" [with START_TIME]" if gw else "")
            if only and check.id not in only:
                continue
            expected = source.results[check.id]
            if expected.status != "ok":
                results.append((label, "check", False, f"DuckDB side did not run: {expected.reason}", 0.0))
                continue
            sql, _ = runner.prepare_sql(check, source.probe, show_rows)
            live = to_live_sql(sql, data, gateway_time_column=gw)
            t0 = time.monotonic()
            try:
                _, rows, _ = session.query(live, check.max_rows)
                actual = [{k.upper(): v for k, v in r.items()} for r in rows]
                ok, detail = rows_match(expected.rows, actual)
                detail = detail or f"{len(actual)} rows match"
            except Exception as ex:
                ok, detail = False, runner.first_line(ex)
            results.append((label, "check", ok, detail, time.monotonic() - t0))
            if not ok and args.show_sql:
                print(f"\n---- {label} ----\n{live}\n")
    finally:
        conn.close()

    width = max(len(r[0]) for r in results)
    print(f"\n{'what'.ljust(width)}  result  seconds  detail")
    for name, _kind, ok, detail, secs in results:
        print(f"{name.ljust(width)}  {'PASS' if ok else 'FAIL'}    {secs:7.1f}  {detail}")
    failed = [r for r in results if not r[2]]
    overrides = sorted(harness.duckdb_overrides.OVERRIDES)
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed, "
          f"{time.monotonic() - t_start:.1f} seconds elapsed, about {session.warehouse_seconds:.0f} of them on the warehouse.")
    print("DuckDB overrides in use: " + (", ".join(overrides) if overrides else "none") + ".")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
