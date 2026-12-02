"""Safety guards: read-only statements, the account check and the deny list.

Rules enforced in code:
  * every statement the tool sends passes assert_read_only (SELECT / WITH / SHOW / DESCRIBE only,
    one statement, no write or session keyword anywhere outside string literals and comments);
  * the connection's configured account is checked against the deny list and --expect-account
    BEFORE connecting;
  * after connecting, CURRENT_ACCOUNT() / CURRENT_ACCOUNT_NAME() must match --expect-account and
    must not be on the deny list, or the tool disconnects without reading any view;
  * credentials are handled only by the Snowflake connector (connection_name=...). This module
    reads a single key, "account", from connections.toml and never prints anything else.
"""
from __future__ import annotations

import os
import re

DENY_ENV = "VW_SELFCHECK_DENY_ACCOUNTS"
DENY_FILE = os.path.join(os.path.expanduser("~"), ".vw-selfcheck", "deny_accounts.txt")
QUERY_TAG = "vw-selfcheck (read-only)"

IDENTITY_SQL = ("SELECT CURRENT_ACCOUNT(), CURRENT_ACCOUNT_NAME(), CURRENT_ORGANIZATION_NAME(), "
                "CURRENT_ROLE(), CURRENT_REGION()")


class AccountGuardError(RuntimeError):
    """The connection points at the wrong account, or at a denied one."""


class NotReadOnlyError(RuntimeError):
    """A statement is not a single read-only statement."""


# ---------------------------------------------------------------- read-only statement guard
_ALLOWED_FIRST_WORDS = {"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC"}
_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|GRANT|REVOKE|TRUNCATE|COPY|PUT|"
    r"CALL|EXECUTE|UNDROP|USE|SET|UNSET|COMMIT|ROLLBACK)\b",
    re.IGNORECASE,
)


def strip_comments_and_strings(sql: str) -> str:
    """Remove comments, string literals and quoted identifiers so keywords can be searched safely."""
    out, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
            continue
        if ch == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                if sql[j] == "\\" and ch == "'" and j + 1 < n:
                    j += 2
                    continue
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            out.append(ch + ch)
            i = j + 1
            continue
        if ch == "$" and sql.startswith("$$", i):
            j = sql.find("$$", i + 2)
            i = n if j < 0 else j + 2
            out.append("''")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def assert_read_only(sql: str) -> None:
    """Raise NotReadOnlyError unless sql is one SELECT / WITH / SHOW / DESCRIBE statement."""
    body = strip_comments_and_strings(sql).strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    if not body:
        raise NotReadOnlyError("empty statement")
    if ";" in body:
        raise NotReadOnlyError("multiple statements are not allowed")
    first = re.split(r"[\s(]", body, maxsplit=1)[0].upper()
    if first not in _ALLOWED_FIRST_WORDS:
        raise NotReadOnlyError(f"statement starts with {first!r}; only SELECT, WITH, SHOW and DESCRIBE are allowed")
    m = _FORBIDDEN.search(body)
    if m:
        raise NotReadOnlyError(f"forbidden keyword {m.group(1).upper()!r} in a read-only statement")


# ---------------------------------------------------------------- deny list and account matching
def load_deny_list() -> list[str]:
    out = []
    env = os.environ.get(DENY_ENV, "")
    out += [x.strip().upper() for x in re.split(r"[,;\s]+", env) if x.strip()]
    if os.path.isfile(DENY_FILE):
        with open(DENY_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if line:
                    out.append(line.upper())
    return out


def denied(value: str | None, deny: list[str]) -> str | None:
    """Return the deny-list entry that value matches (substring, case-insensitive), else None."""
    v = (value or "").upper()
    for d in deny:
        if d and d.upper() in v:
            return d
    return None


def account_matches(expect: str, locator: str | None, name: str | None, org: str | None) -> bool:
    e = (expect or "").strip().upper().replace("_", "-")
    if not e:
        return False
    cands = {(locator or "").upper(), (name or "").upper()}
    if org and name:
        cands |= {f"{org}-{name}".upper(), f"{org}.{name}".upper()}
    cands = {c.replace("_", "-") for c in cands if c}
    return e in cands or any(c.endswith("-" + e) for c in cands)


def _read_toml(path: str) -> dict | None:
    """Parse a TOML file. tomllib is in the standard library from Python 3.11; on 3.10 fall back to
    tomli, then to tomlkit (which the Snowflake connector installs). None when nothing can parse it."""
    try:
        import tomllib as parser
    except ImportError:
        try:
            import tomli as parser  # type: ignore
        except ImportError:
            parser = None
    try:
        if parser is not None:
            with open(path, "rb") as fh:
                return parser.load(fh)
        import tomlkit  # type: ignore
        with open(path, encoding="utf-8") as fh:
            return tomlkit.parse(fh.read()).unwrap()
    except Exception:
        return None


def configured_account(connection_name: str) -> str | None:
    """Return ONLY the 'account' value of a named connection in connections.toml / config.toml."""
    home = os.environ.get("SNOWFLAKE_HOME") or os.path.join(os.path.expanduser("~"), ".snowflake")
    for fname, section in (("connections.toml", None), ("config.toml", "connections")):
        p = os.path.join(home, fname)
        if not os.path.isfile(p):
            continue
        data = _read_toml(p)
        if data is None:
            continue
        conns = data.get(section, {}) if section else data
        c = conns.get(connection_name) if isinstance(conns, dict) else None
        if isinstance(c, dict) and c.get("account"):
            return str(c["account"])
    return None


def preflight(connection_name: str, expect_account: str, deny: list[str] | None = None,
              configured: str | None = None) -> None:
    """Checks made BEFORE connecting. Raises AccountGuardError; never opens a connection."""
    if not (expect_account or "").strip():
        raise AccountGuardError("--expect-account is required; not connecting")
    deny = load_deny_list() if deny is None else deny
    acct = configured_account(connection_name) if configured is None else configured
    hit = denied(acct, deny) or denied(connection_name, deny) or denied(expect_account, deny)
    if hit:
        raise AccountGuardError(f"connection {connection_name!r} points at a denied account ({hit}); not connecting")
    if acct and not account_matches(expect_account, acct, acct, None) \
            and expect_account.strip().upper() not in acct.upper():
        raise AccountGuardError(f"connection {connection_name!r} is configured for account {acct}, "
                                f"not {expect_account}; not connecting. If they are the same account, pass "
                                f"--expect-account in the form the connection uses")


def verify_identity(conn, expect_account: str, deny: list[str] | None = None) -> dict:
    """First statement on a new connection. Raises AccountGuardError before any view is read."""
    deny = load_deny_list() if deny is None else deny
    assert_read_only(IDENTITY_SQL)
    cur = conn.cursor()
    try:
        cur.execute(IDENTITY_SQL)
        row = cur.fetchone()
    finally:
        cur.close()
    locator, name, org, role, region = (list(row) + [None] * 5)[:5]
    for v in (locator, name, f"{org}-{name}"):
        hit = denied(v, deny)
        if hit:
            raise AccountGuardError(f"connected account matches deny-list entry {hit!r}; stopping without reading")
    if not account_matches(expect_account, locator, name, org):
        raise AccountGuardError(f"connected to account {locator} ({org}-{name}), expected {expect_account}; "
                                f"stopping without reading")
    return {"locator": locator, "name": name, "organization": org, "role": role, "region": region}


def connect_options(statement_timeout: int | None = 300) -> dict:
    """Connection options: query tag, UTC session, and explicit keep-alive settings.

    The run is a handful of short synchronous queries followed by a clean logout, so there is no
    client keep-alive heartbeat. The server-side auto-detection option only exists in newer
    connectors, so it is passed only when the connector supports it.
    """
    params = {"QUERY_TAG": QUERY_TAG, "TIMEZONE": "UTC"}
    if statement_timeout:
        # one slow view must not hold the warehouse: Snowflake cancels the statement, the run goes on
        params["STATEMENT_TIMEOUT_IN_SECONDS"] = int(statement_timeout)
    opts = {"session_parameters": params,
            "client_session_keep_alive": False}
    try:
        # look for the module file instead of importing it, so nothing loads the connector early
        import importlib.util
        spec = importlib.util.find_spec("snowflake")
        for loc in (spec.submodule_search_locations or []) if spec else []:
            if os.path.isfile(os.path.join(loc, "connector", "_internal", "logout_config_mapping.py")):
                opts["enable_server_session_keep_alive_auto_detection"] = False
                break
    except Exception:
        pass
    return opts


def open_connection(connection_name: str, expect_account: str, deny: list[str] | None = None,
                    connect_fn=None, configured: str | None = None,
                    statement_timeout: int | None = 300):
    """Run the pre-connection checks, connect, verify the account. Returns (conn, identity).

    connect_fn exists so tests can pass a fake; by default it is snowflake.connector.connect.
    On any guard failure after connecting, the connection is closed before the error is raised.
    """
    deny = load_deny_list() if deny is None else deny
    preflight(connection_name, expect_account, deny, configured)
    if connect_fn is None:
        try:
            import snowflake.connector  # type: ignore
        except ImportError as ex:
            raise RuntimeError("the run command needs the Snowflake connector: "
                               "pip install 'vw-selfcheck[live]'") from ex
        connect_fn = snowflake.connector.connect
    conn = connect_fn(connection_name=connection_name, **connect_options(statement_timeout))
    try:
        identity = verify_identity(conn, expect_account, deny)
    except Exception:
        conn.close()
        raise
    return conn, identity
