"""Check files: parse, probe which views exist, run, and degrade cleanly when something is missing.

A check is one .sql file under sql/checks/<category>/ holding exactly one WITH ... SELECT statement
and a header of `-- @key: value` lines. The same file runs as-is in a worksheet. At run time this
module only ever rewrites three things in the text, all marked in the file itself:

  * `<literal> AS <NAME>` inside the first CTE, `params` (tunables, for example --days);
  * the text between `--<wh_config>` and `--</wh_config>` (SHOW WAREHOUSES rows, inlined as VALUES);
  * `--<optional: VIEW[.COLUMN]>` A `--<else>` B `--</optional>` blocks: A is kept when the view or
    column is visible to the role, B when it is not. Whichever branch is shipped commented out is
    uncommented when it is chosen.

Nothing here writes to the account. Every statement goes through guard.assert_read_only.

Two format rules exist because of what a real account showed. Compiling a statement costs seconds
for every reference to an ACCOUNT_USAGE view (about ten for GRANTS_TO_ROLES on my test account, and
the same again for each further reference), so a check may name each SNOWFLAKE view once, in one
base CTE, and read that CTE from then on. And a recursive CTE compiles its view once per branch, so
shipped SQL has none: the role hierarchy is walked in Python (rolegraph.py).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from importlib import resources

from .guard import assert_read_only

CATEGORIES = ["warehouses", "ai", "storage", "access"]
UNITS = {"platform_credits", "ai_credits", "storage_tb", "none"}
MAX_ROWS_PER_CHECK = 5000
MAX_ROWS_LIMIT = 500000                 # the most a check may ask for with -- @max_rows:
DEFAULT_STATEMENT_TIMEOUT_S = 300
VIEW_REF = re.compile(r"\bSNOWFLAKE\.(ACCOUNT_USAGE|ORGANIZATION_USAGE)\.(\w+)", re.I)
FORBIDDEN_COLUMNS = ("QUERY_TEXT", "ERROR_MESSAGE", "BIND_VALUES")

PROBE_SQL = ("SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME FROM SNOWFLAKE.INFORMATION_SCHEMA.COLUMNS "
             "WHERE TABLE_SCHEMA IN ('ACCOUNT_USAGE', 'ORGANIZATION_USAGE')")
SHOW_WAREHOUSES_SQL = "SHOW WAREHOUSES"

# wh_config columns: (alias in the check, SHOW WAREHOUSES column, kind)
WH_CONFIG_COLUMNS = [
    ("WAREHOUSE_NAME", "name", "text"), ("WAREHOUSE_TYPE", "type", "text"), ("WAREHOUSE_SIZE", "size", "text"),
    ("MIN_CLUSTER_COUNT", "min_cluster_count", "number"), ("MAX_CLUSTER_COUNT", "max_cluster_count", "number"),
    ("AUTO_SUSPEND", "auto_suspend", "number"), ("SCALING_POLICY", "scaling_policy", "text"),
    ("RESOURCE_CONSTRAINT", "resource_constraint", "text"), ("GENERATION", "generation", "text"),
    ("ENABLE_QAS", "enable_query_acceleration", "text"),
]

_META = re.compile(r"^--\s*@(\w+):\s*(.*?)\s*$")
_WH_BLOCK = re.compile(r"(--<wh_config>[^\n]*\n)(.*?)([ \t]*--</wh_config>)", re.S)
_OPT_BLOCK = re.compile(
    r"^[ \t]*--<optional:\s*([\w.$]+)\s*>[^\n]*\n(.*?)^[ \t]*--<else>[^\n]*\n(.*?)^[ \t]*--</optional>[^\n]*\n?",
    re.S | re.M)
_PARAMS_CTE = re.compile(r"\bparams\s+AS\s*\(", re.I)
_LITERAL = r"(?:-?\d+(?:\.\d+)?|'(?:[^']|'')*')"


class CheckFormatError(ValueError):
    pass


@dataclass
class Check:
    id: str
    title: str
    category: str
    unit: str
    sql: str                      # the whole file text, header included
    kind: str = "check"           # "check" produces findings; "source" feeds an assembler
    requires: list[str] = field(default_factory=list)
    requires_notes: dict[str, str] = field(default_factory=dict)   # view -> why it may be missing
    optional: dict[str, str] = field(default_factory=dict)    # target -> what is lost without it
    needs_show: str | None = None  # None | "required" | "optional"
    docs: list[str] = field(default_factory=list)
    overlaps: list[str] = field(default_factory=list)
    summary: str = ""
    dedup_pools: list[str] = field(default_factory=list)   # credit pools this check claims from
    dedup_order: int = 100
    max_rows: int = MAX_ROWS_PER_CHECK                      # rows kept; more is reported, never silent
    meta: dict = field(default_factory=dict)
    path: str = ""

    @property
    def body(self) -> str:
        return statement_body(self.sql)


@dataclass
class CheckResult:
    check: Check
    status: str                   # "ok" | "skipped" | "error"
    rows: list[dict] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    reason: str = ""
    notes: list[str] = field(default_factory=list)
    missing_optional: list[str] = field(default_factory=list)
    truncated: bool = False
    seconds: float = 0.0


# ---------------------------------------------------------------- parsing
def parse_check(text: str, path: str = "") -> Check:
    meta: dict[str, list[str]] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if not s.startswith("--"):
            break
        m = _META.match(s)
        if m:
            meta.setdefault(m.group(1).lower(), []).append(m.group(2))

    def one(key, default=None):
        v = meta.get(key)
        return v[0] if v else default

    for key in ("id", "title", "category", "unit"):
        if not one(key):
            raise CheckFormatError(f"{path or 'check'}: missing -- @{key}:")
    category, unit = one("category"), one("unit")
    if category not in CATEGORIES:
        raise CheckFormatError(f"{path}: unknown category {category!r}")
    if unit not in UNITS:
        raise CheckFormatError(f"{path}: unknown unit {unit!r}")
    needs = None
    if one("needs_show"):
        if one("needs_show").split()[0].upper() != "WAREHOUSES":
            raise CheckFormatError(f"{path}: @needs_show supports WAREHOUSES only")
        needs = "optional" if "optional" in one("needs_show").lower() else "required"
    optional = {}
    for v in meta.get("optional", []):
        target, _, desc = v.partition(" ")
        optional[target.strip().upper()] = desc.strip()
    check = Check(
        id=one("id"), title=one("title"), category=category, unit=unit, sql=text,
        kind=(one("kind") or "check").lower(),
        requires=[v.split()[0].upper() for v in meta.get("requires", [])],
        requires_notes={v.split()[0].upper(): v.partition(" ")[2].strip()
                        for v in meta.get("requires", []) if v.partition(" ")[2].strip()},
        optional=optional, needs_show=needs,
        docs=list(meta.get("docs", [])), overlaps=list(meta.get("overlaps", [])),
        summary=" ".join(meta.get("summary", [])),
        dedup_pools=(one("dedup_pool") or "").split(), dedup_order=int(one("dedup_order") or 100),
        max_rows=int(one("max_rows") or MAX_ROWS_PER_CHECK),
        meta={k: v for k, v in meta.items()}, path=path,
    )
    validate_check(check)
    return check


def validate_check(check: Check) -> None:
    """Format rules that hold for every shipped check. Raises CheckFormatError."""
    body = check.body
    where = check.path or check.id
    try:
        assert_read_only(body)
    except Exception as ex:
        raise CheckFormatError(f"{where}: {ex}") from ex
    if not re.match(r"\s*WITH\s+params\s+AS\s*\(", _strip_comments(body), re.I):
        raise CheckFormatError(f"{where}: the statement must start with WITH params AS (")
    code = _strip_comments(body)
    if re.search(r"\bRECURSIVE\b", code, re.I):
        raise CheckFormatError(f"{where}: no recursive CTE in a check (each branch compiles its views again); "
                               "walk hierarchies in Python")
    twice = sorted(v for v, n in view_references(check.sql).items() if n > 1)
    if twice:
        raise CheckFormatError(f"{where}: {', '.join(twice)} is referenced more than once; read each SNOWFLAKE view "
                               "in one base CTE and use that CTE")
    if not 1 <= check.max_rows <= MAX_ROWS_LIMIT:
        raise CheckFormatError(f"{where}: @max_rows must be between 1 and {MAX_ROWS_LIMIT}")
    for col in FORBIDDEN_COLUMNS:
        if re.search(rf"\b{col}\b", code, re.I):
            raise CheckFormatError(f"{where}: must not read {col}")
    if re.search(r"SELECT\s+\*\s+FROM\s+SNOWFLAKE\.", code, re.I):
        raise CheckFormatError(f"{where}: select named columns, never SELECT * from a Snowflake view")
    if check.needs_show and not _WH_BLOCK.search(check.sql):
        raise CheckFormatError(f"{where}: @needs_show without a --<wh_config> block")
    if _WH_BLOCK.search(check.sql) and not check.needs_show:
        raise CheckFormatError(f"{where}: --<wh_config> block without @needs_show")
    for m in _OPT_BLOCK.finditer(check.sql):
        if m.group(1).upper() not in check.optional:
            raise CheckFormatError(f"{where}: optional block for {m.group(1)} is not declared with -- @optional:")
    if check.kind not in ("check", "source"):
        raise CheckFormatError(f"{where}: unknown kind {check.kind!r}")


def view_references(sql: str) -> dict[str, int]:
    """How often each SNOWFLAKE.ACCOUNT_USAGE / ORGANIZATION_USAGE view is named in the live code of a
    statement (comments, and so the commented-out branch of an optional block, do not count)."""
    out: dict[str, int] = {}
    for m in VIEW_REF.finditer(_strip_comments(sql)):
        key = f"{m.group(1).upper()}.{m.group(2).upper()}"
        out[key] = out.get(key, 0) + 1
    return out


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql)


def statement_body(sql: str) -> str:
    """The statement without a trailing semicolon (header comments stay; they are harmless)."""
    s = sql.rstrip()
    while s.endswith(";"):
        s = s[:-1].rstrip()
    return s


def checks_dir():
    return resources.files("vw_selfcheck").joinpath("sql", "checks")


def load_checks(only: str | None = None) -> list[Check]:
    """Every shipped check, ordered by category then id. Adding a check = adding a .sql file."""
    out, seen = [], set()
    root = checks_dir()
    for cat in CATEGORIES:
        d = root.joinpath(cat)
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir(), key=lambda p: p.name):
            if not f.name.lower().endswith(".sql"):
                continue
            c = parse_check(f.read_text(encoding="utf-8"), path=f"{cat}/{f.name}")
            if c.category != cat:
                raise CheckFormatError(f"{c.path}: @category {c.category!r} does not match its folder")
            if c.id in seen:
                raise CheckFormatError(f"duplicate check id {c.id}")
            seen.add(c.id)
            out.append(c)
    if only:
        out = [c for c in out if c.category == only]
    return out


# ---------------------------------------------------------------- params
def _params_span(sql: str) -> tuple[int, int] | None:
    m = _PARAMS_CTE.search(sql)
    if not m:
        return None
    depth, i, n = 1, m.end(), len(sql)
    in_str = False
    while i < n and depth:
        ch = sql[i]
        if in_str:
            if ch == "'":
                in_str = False
        elif ch == "'":
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return (m.end(), i - 1) if depth == 0 else None


def params_of(sql: str) -> dict[str, str]:
    """Tunables declared in the params CTE: NAME -> literal text."""
    span = _params_span(sql)
    if not span:
        return {}
    block = _strip_comments(sql[span[0]:span[1]])
    return {m.group(2).upper(): m.group(1) for m in re.finditer(rf"({_LITERAL})\s+AS\s+(\w+)", block, re.I)}


def override_params(sql: str, overrides: dict[str, object] | None) -> str:
    """Rewrite `<literal> AS <NAME>` inside the params CTE. Names a check does not declare are ignored."""
    if not overrides:
        return sql
    span = _params_span(sql)
    if not span:
        return sql
    block = sql[span[0]:span[1]]
    for name, value in overrides.items():
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"parameter {name}: value must be a number or text")
        lit = "'" + value.replace("'", "''") + "'" if isinstance(value, str) else repr(value)
        block = re.sub(rf"{_LITERAL}(\s+AS\s+{re.escape(name)}\b)", lambda m: lit + m.group(1), block, flags=re.I)
    return sql[:span[0]] + block + sql[span[1]:]


# ---------------------------------------------------------------- probe
@dataclass
class Probe:
    """Which ACCOUNT_USAGE / ORGANIZATION_USAGE views and columns the role can see."""
    views: dict[str, set[str]] = field(default_factory=dict)   # "SNOWFLAKE.ACCOUNT_USAGE.X" -> columns
    known: bool = True                                         # False when the probe itself failed
    error: str = ""

    @classmethod
    def from_rows(cls, rows: list[dict]) -> "Probe":
        p = cls()
        for r in rows:
            fq = f"SNOWFLAKE.{str(r['TABLE_SCHEMA']).upper()}.{str(r['TABLE_NAME']).upper()}"
            p.views.setdefault(fq, set()).add(str(r["COLUMN_NAME"]).upper())
        return p

    def has(self, target: str) -> bool | None:
        """True / False for a view ('DB.SCHEMA.VIEW') or column ('DB.SCHEMA.VIEW.COLUMN'); None if unknown."""
        if not self.known:
            return None
        t = target.upper()
        if t in self.views:
            return True
        view, _, col = t.rpartition(".")
        if view in self.views:
            return col in self.views[view]
        return False

    def view_names(self, schema: str = "ACCOUNT_USAGE") -> set[str]:
        prefix = f"SNOWFLAKE.{schema}."
        return {v[len(prefix):] for v in self.views if v.startswith(prefix)}


# ---------------------------------------------------------------- text rewrites
def _uncomment(branch: str) -> str:
    lines = branch.splitlines()
    live = [ln for ln in lines if ln.strip()]
    if not live or not all(ln.lstrip().startswith("--") for ln in live):
        return branch
    out = []
    for ln in lines:
        if ln.strip():
            indent = ln[:len(ln) - len(ln.lstrip())]
            rest = ln.lstrip()[2:]
            out.append(indent + (rest[1:] if rest.startswith(" ") else rest))
        else:
            out.append(ln)
    return "\n".join(out) + ("\n" if branch.endswith("\n") else "")


def resolve_optional(sql: str, probe: Probe | None) -> tuple[str, list[str]]:
    """Choose a branch of every --<optional: X> block.

    Returns (sql, targets whose "not there" branch was used). With no usable probe the file is left
    as shipped, and a target counts as missing when the shipped default is its "not there" branch.
    """
    missing: list[str] = []

    def repl(m):
        target, a, b = m.group(1).upper(), m.group(2), m.group(3)
        present = probe.has(target) if probe is not None else None
        if present is None:        # unknown: leave the file as shipped
            a_live = any(ln.strip() and not ln.lstrip().startswith("--") for ln in a.splitlines())
            if not a_live:
                missing.append(target)      # the shipped default is the "not there" branch
            return a if a_live else b
        if present:
            return _uncomment(a)
        if target not in missing:
            missing.append(target)
        return _uncomment(b)

    return _OPT_BLOCK.sub(repl, sql), missing


def _sql_literal(value, kind: str) -> str:
    if value is None or (isinstance(value, str) and value.strip() == "" and kind == "number"):
        return "NULL"
    if kind == "number":
        try:
            f = float(value)
        except (TypeError, ValueError):
            return "NULL"
        return str(int(f)) if f == int(f) else repr(f)
    if isinstance(value, bool):
        value = "true" if value else "false"
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def wh_config_select(show_rows: list[dict]) -> str:
    """SHOW WAREHOUSES rows as one inline SELECT. Columns the account does not return become NULL."""
    n = len(WH_CONFIG_COLUMNS)
    select = ", ".join(f"C{i + 1}::{'NUMBER' if kind == 'number' else 'VARCHAR'} AS {alias}"
                       for i, (alias, _, kind) in enumerate(WH_CONFIG_COLUMNS))
    names = ", ".join(f"C{i + 1}" for i in range(n))
    if not show_rows:
        tuples = "(" + ", ".join(["NULL"] * n) + ")"
        tail = " WHERE 1 = 0"
    else:
        lowered = [{str(k).lower(): v for k, v in r.items()} for r in show_rows]
        tuples = ",\n           ".join(
            "(" + ", ".join(_sql_literal(r.get(col), kind) for _, col, kind in WH_CONFIG_COLUMNS) + ")"
            for r in lowered)
        tail = ""
    return f"    SELECT {select}\n    FROM (VALUES {tuples}) AS v ({names}){tail}\n"


def inject_wh_config(sql: str, replacement: str) -> str:
    return _WH_BLOCK.sub(lambda m: m.group(1) + replacement + m.group(3), sql)


def prepare_sql(check: Check, probe: Probe | None = None, show_rows: list[dict] | None = None,
                overrides: dict | None = None, wh_replacement: str | None = None) -> tuple[str, list[str]]:
    """The statement that is actually sent for a check. Returns (sql, missing optional targets)."""
    sql = override_params(check.sql, overrides)
    sql, missing = resolve_optional(sql, probe)
    if check.needs_show:
        sql = inject_wh_config(sql, wh_replacement if wh_replacement is not None else wh_config_select(show_rows or []))
    return statement_body(sql), missing


# ---------------------------------------------------------------- session
def plain(v):
    """Result values as plain JSON-friendly scalars."""
    if isinstance(v, Decimal):
        f = float(v)
        return int(f) if v == v.to_integral_value() and abs(f) < 2 ** 53 and v.as_tuple().exponent >= 0 else f
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    if isinstance(v, (list, tuple, dict, set)):
        return str(v)
    return v


class Session:
    """A thin wrapper over a DB-API connection: guard every statement, time it, return dict rows."""

    def __init__(self, conn, statement_timeout: int | None = None):
        self.conn = conn
        self.statements = 0
        self.warehouse_seconds = 0.0
        self.statement_timeout = statement_timeout      # seconds, as set on the session at connect

    def query(self, sql: str, max_rows: int | None = None) -> tuple[list[str], list[dict], bool]:
        assert_read_only(sql)
        uses_warehouse = not re.match(r"\s*(SHOW|DESC)", sql, re.I)
        cur = self.conn.cursor()
        t0 = time.monotonic()
        try:
            cur.execute(sql)
            cols = [d[0] for d in cur.description]
            if max_rows is None:
                data, more = cur.fetchall(), False
            else:
                data = cur.fetchmany(max_rows + 1)
                more = len(data) > max_rows
                data = data[:max_rows]
        finally:
            cur.close()
            self.statements += 1
            if uses_warehouse:
                self.warehouse_seconds += time.monotonic() - t0
        return cols, [{c: plain(v) for c, v in zip(cols, t)} for t in data], more


def is_timeout(ex: Exception) -> bool:
    """True when the error is Snowflake cancelling a statement at STATEMENT_TIMEOUT_IN_SECONDS."""
    if getattr(ex, "errno", None) == 630:
        return True
    return bool(re.search(r"reached its [\w ]*timeout", str(ex), re.I))


def first_line(ex: Exception) -> str:
    """First line of an error, trimmed. SQL text is never echoed."""
    line = (str(ex).strip().splitlines() or [type(ex).__name__])[0]
    return line[:240]


# ---------------------------------------------------------------- run
@dataclass
class RunResult:
    results: dict[str, CheckResult]
    probe: Probe
    show_rows: list[dict]
    show_visible: bool
    show_error: str = ""
    lookback_days: int | None = None
    statements: int = 0
    warehouse_seconds: float = 0.0
    overrides: dict = field(default_factory=dict)      # tunables given on the command line


def run_probe(session: Session) -> Probe:
    try:
        _, rows, _ = session.query(PROBE_SQL)
        rows = [{k.upper(): v for k, v in r.items()} for r in rows]
        if not rows:
            return Probe(known=False, error="the view list came back empty")
        return Probe.from_rows(rows)
    except Exception as ex:
        return Probe(known=False, error=first_line(ex))


def run_show_warehouses(session: Session) -> tuple[list[dict], str]:
    try:
        _, rows, _ = session.query(SHOW_WAREHOUSES_SQL)
        return [{str(k).lower(): v for k, v in r.items()} for r in rows], ""
    except Exception as ex:
        return [], first_line(ex)


def run_check(session: Session, check: Check, probe: Probe, show_rows: list[dict],
              overrides: dict | None = None) -> CheckResult:
    res = CheckResult(check=check, status="ok")
    absent = [v for v in check.requires if probe.has(v) is False]
    if absent:
        res.status = "skipped"
        res.reason = "not visible to this role: " + ", ".join(
            v + (f" ({check.requires_notes[v]})" if check.requires_notes.get(v) else "") for v in absent)
        return res
    if check.needs_show == "required" and not show_rows:
        res.status = "skipped"
        res.reason = "config not visible: SHOW WAREHOUSES returned no warehouses for this role"
        return res
    sql, missing = prepare_sql(check, probe, show_rows, overrides)
    res.missing_optional = missing
    for target in missing:
        desc = check.optional.get(target, "")
        if not probe.known:
            what = "could not be looked up, so the query ran as shipped"
        else:
            what = "was not found (column)" if target.count(".") >= 3 else "is not visible to this role"
        res.notes.append(f"{target} {what}." + (f" {desc}" if desc else ""))
    if check.needs_show == "optional" and not show_rows:
        res.notes.append("Warehouse settings are not visible (SHOW WAREHOUSES returned no rows), "
                         "so this check ran without them.")
    t0 = time.monotonic()
    try:
        cols, rows, more = session.query(sql, check.max_rows)
        res.columns = [c.upper() for c in cols]
        res.rows = [{k.upper(): v for k, v in r.items()} for r in rows]
        res.truncated = more
        if more:
            res.notes.append(f"Only the first {check.max_rows:,} rows were kept; the result is incomplete.")
    except Exception as ex:
        res.status = "error"
        if is_timeout(ex):
            limit = session.statement_timeout
            res.reason = f"timed out after {limit} s" if limit else "timed out"
        else:
            res.reason = first_line(ex)
    res.seconds = round(time.monotonic() - t0, 2)
    return res


def run_all(conn, only: str | None = None, overrides: dict | None = None, checks: list[Check] | None = None,
            log=lambda msg: None, session: "Session | None" = None) -> RunResult:
    """Run every check over an open, already verified connection. Never raises for a failing check."""
    session = session or Session(conn)
    checks = load_checks(only) if checks is None else checks
    probe = run_probe(session)
    if not probe.known:
        log(f"  could not list the visible views ({probe.error}); trying every check")
    show_rows, show_error = ([], "")
    if any(c.needs_show for c in checks):
        show_rows, show_error = run_show_warehouses(session)
        log(f"  SHOW WAREHOUSES: {len(show_rows)} visible")
    results: dict[str, CheckResult] = {}
    for c in checks:
        r = run_check(session, c, probe, show_rows, overrides)
        results[c.id] = r
        tail = f"{len(r.rows)} rows" if r.status == "ok" else f"{r.status} ({r.reason})"
        log(f"  {c.id}: {tail}" + ("" if r.status == "skipped" else f", {r.seconds:.1f} s"))
    days = None
    if overrides and "LOOKBACK_DAYS" in overrides:
        days = int(overrides["LOOKBACK_DAYS"])
    return RunResult(results=results, probe=probe, show_rows=show_rows, show_visible=bool(show_rows),
                     show_error=show_error, lookback_days=days, statements=session.statements,
                     overrides=dict(overrides or {}),
                     warehouse_seconds=round(session.warehouse_seconds, 1))
