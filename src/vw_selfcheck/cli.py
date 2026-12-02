"""Command line: run | sql | demo | --version.

  run   connect with your own read-only role, run the checks, write report.html and findings.json
  sql   write the worksheet-ready SQL pack (no connection)
  demo  write a sample report from bundled fictional results (no connection, no extra packages)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from importlib import resources

from . import __version__
from . import findings as findings_mod
from . import guard, pricing, report, revoke, runner

PACK_README = """VibeWright Self-Check for Snowflake {version}: worksheet pack
==============================================================

Each file under checks/ is one read-only statement (WITH ... SELECT). Paste it into a worksheet and
run it with a role that can read SNOWFLAKE.ACCOUNT_USAGE. setup/selfcheck_role.sql shows one way to
create such a role; review it before running it. Nothing here changes your account.

Things to know:

1. Tunables are in the first CTE, "params". Edit the literals there (for example LOOKBACK_DAYS).
2. Files with a wh_config block read warehouse settings. Run  SHOW WAREHOUSES;  immediately before
   the statement, in the same worksheet session.
3. Blocks marked  --<optional: VIEW> ... --<else> ... --</optional>  have two branches. If the view
   (or column) named in the marker is not visible to your role, comment out the first branch and
   uncomment the second.
4. Files named AI_SRC_* are source queries: they return raw rows that the command-line tool adds up
   into the AI findings. SAFE_TO_SUM = 1 marks rows that belong in a de-duplicated total.
5. EST_UNITS_MONTH is in the unit named by "-- @unit:" (credits, AI credits or TB). Multiply by your
   own price to get dollars. Every such figure is an estimate. In a worksheet each file stands
   alone; the command-line tool also makes sure the same credit is not claimed by two findings.
6. FIX_SQL columns are suggestions as text. Review them; nothing runs them for you.
7. The access checks leave out the role and the user of the session (CURRENT_ROLE(), CURRENT_USER()),
   so the audit role does not report itself. AC_UNUSED_PRIVILEGES returns one row per grant; the
   command-line tool groups them and writes a revoke script in which every statement is commented out.
8. Role chains need the command-line tool. AC_SRC_ROLE_EDGES (role-to-role grants) and
   AC_SRC_USER_ROLES (users and their roles) are flat source queries, and AC_SENSITIVE_REACH returns
   the roles that hold SELECT or OWNERSHIP on a sensitive table directly. The tool follows the
   hierarchy from there (USER > ROLE_A > ROLE_B), counts the users behind each table, and builds the
   ACCOUNTADMIN finding, which has no file of its own. It is not done in SQL because Snowflake compiles
   the grants view again for every reference: on my test account one reference to GRANTS_TO_ROLES
   took about 9 seconds, three direct references about 50, and a recursive CTE about 27.
9. For the same reason every file reads each SNOWFLAKE view once, in one base CTE. Keep it that way
   if you edit a query.

Documentation for every check (thresholds, formulas, doc links, limits): docs/CHECKS.md in the
repository, or https://vibe-wright.com/snowflake-self-check
"""


def _positive(text: str) -> float:
    v = float(text)
    if v <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return v


def _timeout(text: str) -> int:
    v = int(text)
    if not 5 <= v <= 86400:
        raise argparse.ArgumentTypeError("must be between 5 and 86400 seconds")
    return v


def say(*args, **kwargs) -> None:
    """print, flushed: each check line appears when the check finishes, also through a pipe."""
    print(*args, **{"flush": True, **kwargs})


def _days(text: str) -> int:
    v = int(text)
    if not 1 <= v <= 365:
        raise argparse.ArgumentTypeError("must be between 1 and 365")
    return v


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vw-selfcheck",
                                description="VibeWright Self-Check for Snowflake: a local, read-only cost and access self-check.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command")
    r = sub.add_parser("run", help="run the checks with your own read-only role and write the report")
    r.add_argument("--connection", required=True, help="name of a connection in your Snowflake connections.toml")
    r.add_argument("--expect-account", required=True, help="the account you mean to check; the run stops if it is another one")
    r.add_argument("--out", default="selfcheck-out", help="output folder (default: selfcheck-out)")
    r.add_argument("--days", type=_days, default=None, help="cost look-back in days (default 30)")
    r.add_argument("--usd-per-credit", type=_positive, default=None, help="your price per Platform credit")
    r.add_argument("--usd-per-ai-credit", type=_positive, default=None, help="your price per AI credit")
    r.add_argument("--usd-per-tb-month", type=_positive, default=None, help="your storage price per TB a month")
    r.add_argument("--only", choices=runner.CATEGORIES, default=None, help="run one category only")
    r.add_argument("--statement-timeout", type=_timeout, default=runner.DEFAULT_STATEMENT_TIMEOUT_S, metavar="SECONDS",
                   help="cancel any single statement after this many seconds and go on with the next check (default 300)")
    r.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                   help="override a tunable in every check that declares it (repeatable)")
    s = sub.add_parser("sql", help="write the worksheet-ready SQL pack")
    s.add_argument("--out", default="selfcheck-sql", help="output folder (default: selfcheck-sql)")
    d = sub.add_parser("demo", help="write a sample report from bundled fictional results")
    d.add_argument("--out", default="selfcheck-demo", help="output folder (default: selfcheck-demo)")
    return p


def parse_params(pairs: list[str], days: int | None) -> dict:
    out: dict = {}
    for item in pairs:
        name, sep, value = item.partition("=")
        if not sep or not name.strip():
            raise SystemExit(f"--param expects NAME=VALUE, got {item!r}")
        value = value.strip()
        try:
            out[name.strip().upper()] = int(value)
        except ValueError:
            try:
                out[name.strip().upper()] = float(value)
            except ValueError:
                out[name.strip().upper()] = value
    if days is not None:
        out["LOOKBACK_DAYS"] = days
    return out


def read_rate_sheet(session: runner.Session, locator: str, probe: runner.Probe) -> list[dict] | None:
    """Rows of the latest rate-sheet day for this account, or None when the role cannot read it."""
    if probe.has("SNOWFLAKE.ORGANIZATION_USAGE.RATE_SHEET_DAILY") is False:
        return None
    try:
        _, rows, _ = session.query(pricing.rate_sheet_sql(locator), 500)
    except Exception:
        return None
    return [{k.upper(): v for k, v in r.items()} for r in rows] or None


def write_outputs(doc: dict, out_dir: str) -> dict:
    """Write report.html and findings.json (and the revoke scripts when there are candidates)."""
    os.makedirs(out_dir, exist_ok=True)
    paths = {"report": os.path.join(out_dir, "report.html"), "findings": os.path.join(out_dir, "findings.json")}
    with open(paths["findings"], "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    with open(paths["report"], "w", encoding="utf-8", newline="\n") as fh:
        fh.write(report.render(doc))
    if doc.get("revoke_candidates"):
        res = revoke.write_scripts(doc["revoke_candidates"], out_dir, __version__)
        paths.update(res["paths"])
    return paths


def print_headline(doc: dict, log=print) -> None:
    """The same headline the report leads with: the number, the formula, the access line."""
    h = doc.get("headline") or {}
    if not h:
        return
    log("")
    log(h.get("title", ""))
    if h.get("formula"):
        log("  " + h["formula"])
    if h.get("access"):
        log("  " + h["access"])
    if h.get("state") != "not_estimated":
        log("  (an estimate; the report lists every finding behind it and the prices used)")
    log("")


def cmd_run(args, log=say) -> int:
    overrides = parse_params(args.param, args.days)
    try:
        conn, identity = guard.open_connection(args.connection, args.expect_account,
                                               statement_timeout=args.statement_timeout)
    except guard.AccountGuardError as ex:
        log(f"stopped: {ex}")
        return 2
    log(f"connected: account {identity['locator']} ({identity['organization']}-{identity['name']}), role {identity['role']}")
    try:
        log(f"running the checks (each statement is cancelled after {args.statement_timeout} s):")
        session = runner.Session(conn, statement_timeout=args.statement_timeout)
        run = runner.run_all(conn, only=args.only, overrides=overrides or None, log=log, session=session)
        rate_rows = None
        if None in (args.usd_per_credit, args.usd_per_ai_credit, args.usd_per_tb_month):
            rate_rows = read_rate_sheet(session, identity["locator"], run.probe)
        run.statements, run.warehouse_seconds = session.statements, round(session.warehouse_seconds, 1)
    finally:
        conn.close()
    prices, price_notes = pricing.resolve_prices(args.usd_per_credit, args.usd_per_ai_credit, args.usd_per_tb_month, rate_rows)
    doc = findings_mod.build_document(run, prices, identity=identity, price_notes=price_notes)
    paths = write_outputs(doc, args.out)
    t = doc["totals"]
    print_headline(doc, log)
    log(f"findings: {t['savings']} with a dollar estimate, {t['info']} informational, {t['access']} access")
    for name, path in paths.items():
        log(f"wrote {path}")
    log(f"this run used your warehouse for {run.warehouse_seconds:g} seconds")
    return 0


def cmd_sql(args, log=print) -> int:
    out = args.out
    root = resources.files("vw_selfcheck").joinpath("sql")
    n = 0
    os.makedirs(os.path.join(out, "setup"), exist_ok=True)
    setup = root.joinpath("setup", "selfcheck_role.sql")
    with open(os.path.join(out, "setup", "selfcheck_role.sql"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(setup.read_text(encoding="utf-8"))
    for check in runner.load_checks():
        folder = os.path.join(out, "checks", check.category)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, check.id + ".sql"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(check.sql)
        n += 1
    with open(os.path.join(out, "README.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(PACK_README.format(version=__version__))
    log(f"wrote {n} check files, the setup script and README.txt to {out}")
    return 0


def load_demo_document() -> dict | None:
    f = resources.files("vw_selfcheck").joinpath("demo", "findings.json")
    if not f.is_file():
        return None
    return json.loads(f.read_text(encoding="utf-8"))


def cmd_demo(args, log=print) -> int:
    doc = load_demo_document()
    if doc is None:
        log("the bundled demo results are missing from this install")
        return 1
    doc["demo"] = True
    paths = write_outputs(doc, args.out)
    print_headline(doc, log)
    log(f"wrote the sample report (fictional data) to {paths['report']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "sql":
        return cmd_sql(args)
    if args.command == "demo":
        return cmd_demo(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
