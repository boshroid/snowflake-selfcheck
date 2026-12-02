"""Check rows -> findings: dollar maths, de-duplication, ranking, and the assembled AI findings.

How a result row becomes a finding:
  ENTITY                what the row is about
  EST_UNITS_MONTH       avoidable units a month in the check's @unit (NULL or 0 = no estimate)
  OBSERVED_UNITS_MONTH  optional: spend the row describes that is NOT a saving (shown, never ranked)
  SEVERITY              optional: high | medium | low, for @unit: none
  FIX_SQL               optional: a suggested statement as text. Never executed by this tool.
  DETAIL                optional: one sentence about this row
  everything else       evidence, shown as a small table

Kinds: "saving" (a positive estimate, ranked by estimated dollars a month), "info" (no estimate),
"access" (@unit: none, ordered by severity, never mixed into the dollar ranking).

The document also carries one headline (see build_headline): the estimated avoidable spend a month,
the formula behind it in one line, and the count of access findings. When no cost check could run
the headline says "Not estimated" instead of showing $0.

Extension points for new checks:
  * drop a .sql file in sql/checks/<category>/ and it is picked up, converted and rendered;
  * @postprocess("CHECK_ID") registers a function(findings, ctx) -> findings for one check;
  * @assembler registers a function(ctx) -> findings that builds findings from several results;
  * ctx.revoke_candidates collects grants for revoke.py (see revoke.write_scripts).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

from . import __version__
from . import rolegraph
from .pricing import Prices, UNIT_PRICE_KEY, cloud_from_region
from .revoke import DRYRUN_FILE, PROTECTED_ROLES, UNDO_FILE
from .runner import CATEGORIES, Check, CheckResult, RunResult, params_of

RESERVED = ("ENTITY", "EST_UNITS_MONTH", "OBSERVED_UNITS_MONTH", "SEVERITY", "FIX_SQL", "DETAIL")
SEVERITIES = ("high", "medium", "low")
DEFAULT_LOOKBACK_DAYS = 30
MIN_UNITS = 0.005          # estimates below this are treated as zero

TOOL_URL = "https://vibe-wright.com/snowflake-self-check"
AUDIT_URL = "https://vibe-wright.com/snowflake-access-map"


@dataclass
class Finding:
    check_id: str
    title: str
    category: str
    unit: str
    kind: str                              # saving | info | access
    entity: str
    detail: str = ""
    summary: str = ""
    est_units_month: float = 0.0           # after de-duplication
    est_units_raw: float = 0.0             # what the check computed on its own
    est_usd_month: float | None = None
    observed_units_month: float | None = None
    observed_usd_month: float | None = None
    severity: str | None = None
    fix_sql: str | None = None
    evidence: dict = field(default_factory=dict)
    tables: list = field(default_factory=list)        # [{"title", "columns", "rows"}]
    notes: list = field(default_factory=list)
    docs: list = field(default_factory=list)
    overlaps: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Context:
    run: RunResult
    prices: Prices
    checks: dict[str, Check]
    lookback_days: int
    notes: list[str] = field(default_factory=list)                 # account-level coverage notes
    assembled_coverage: list[dict] = field(default_factory=list)   # coverage rows for assembled findings
    revoke_candidates: list[dict] = field(default_factory=list)    # filled by access post-processors
    _roles: object = None                                          # RoleData, built on first use

    def roles(self):
        """The role hierarchy and the users behind it, read once per run from the two access sources."""
        if self._roles is None:
            self._roles = build_role_data(self)
        return self._roles

    @property
    def to_month(self) -> float:
        return 30.0 / self.lookback_days

    def result(self, check_id: str) -> CheckResult | None:
        return self.run.results.get(check_id)

    def rows(self, check_id: str) -> list[dict] | None:
        """Rows of a check that ran, else None (skipped, failed, or not part of this run)."""
        r = self.run.results.get(check_id)
        return r.rows if r is not None and r.status == "ok" else None


POSTPROCESSORS: dict = {}
ASSEMBLERS: list = []


def postprocess(check_id: str):
    def deco(fn):
        POSTPROCESSORS[check_id] = fn
        return fn
    return deco


def assembler(fn):
    ASSEMBLERS.append(fn)
    return fn


# ---------------------------------------------------------------- rows -> findings
def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rows_to_findings(check: Check, rows: list[dict]) -> list[Finding]:
    out = []
    for row in rows:
        est = _num(row.get("EST_UNITS_MONTH")) or 0.0
        if est < MIN_UNITS:
            est = 0.0
        sev = str(row.get("SEVERITY") or "").strip().lower() or None
        if check.unit == "none":
            kind = "access"
            sev = sev if sev in SEVERITIES else "low"
            est = 0.0
        else:
            kind = "saving" if est > 0 else "info"
            sev = None
        out.append(Finding(
            check_id=check.id, title=check.title, category=check.category, unit=check.unit, kind=kind,
            entity=str(row.get("ENTITY") if row.get("ENTITY") is not None else "(unnamed)"),
            detail=str(row.get("DETAIL") or ""), summary=check.summary,
            est_units_month=round(est, 2), est_units_raw=round(est, 2),
            observed_units_month=_num(row.get("OBSERVED_UNITS_MONTH")),
            severity=sev, fix_sql=(str(row["FIX_SQL"]) if row.get("FIX_SQL") else None),
            evidence={k: v for k, v in row.items() if k not in RESERVED},
            docs=list(check.docs), overlaps=list(check.overlaps),
        ))
    return out


def apply_dedup(findings: list[Finding], checks: dict[str, Check]) -> None:
    """Make sure no credit is claimed twice.

    Checks that name a @dedup_pool are processed in @dedup_order. A finding is reduced by what
    earlier findings already claimed on the same entity in any pool it draws from, and what is left
    is recorded as its claim in each of those pools. A finding reduced to zero becomes informational.
    """
    claimed: dict[tuple[str, str], list[tuple[str, float]]] = {}
    ordered = sorted((f for f in findings if f.kind == "saving" and checks.get(f.check_id) and checks[f.check_id].dedup_pools),
                     key=lambda f: (checks[f.check_id].dedup_order, f.check_id, f.entity))
    for f in ordered:
        pools = checks[f.check_id].dedup_pools
        prior: dict[str, float] = {}
        for pool in pools:
            for cid, units in claimed.get((pool, f.entity), []):
                if cid != f.check_id:
                    prior[cid] = max(prior.get(cid, 0.0), units)
        taken = sum(prior.values())
        if taken > 0:
            left = round(max(0.0, f.est_units_raw - taken), 2)
            by = ", ".join(sorted(prior))
            storage = f.unit == "storage_tb"
            unit, thing, each = ("TB", "table", "byte") if storage else ("credits", "warehouse", "credit")
            if left < MIN_UNITS:
                f.est_units_month, f.kind = 0.0, "info"
                f.notes.append(f"No extra estimate: the {_fmt(f.est_units_raw)} {unit} {'' if storage else 'a month '}this "
                               f"check computed {'is' if storage else 'are'} already covered by {by} on the same {thing}, "
                               f"and I count each {each} once.")
            else:
                f.est_units_month = left
                f.notes.append(f"Reduced from {_fmt(f.est_units_raw)} to {_fmt(left)} {unit}{'' if storage else ' a month'}: "
                               f"{_fmt(taken)} {'was' if storage else 'were'} already claimed by {by} on the same {thing}.")
        if f.est_units_month > 0:
            for pool in pools:
                claimed.setdefault((pool, f.entity), []).append((f.check_id, f.est_units_month))


def _fmt(v: float) -> str:
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def price_findings(findings: list[Finding], prices: Prices) -> None:
    for f in findings:
        if f.unit in UNIT_PRICE_KEY:
            if f.est_usd_month is None:
                f.est_usd_month = prices.usd_for(f.unit, f.est_units_month) if f.kind == "saving" else 0.0
            if f.observed_usd_month is None and f.observed_units_month is not None:
                f.observed_usd_month = prices.usd_for(f.unit, f.observed_units_month)


def sort_findings(findings: list[Finding]) -> list[Finding]:
    kind_rank = {"saving": 0, "info": 1, "access": 2}

    def key(f: Finding):
        sev = SEVERITIES.index(f.severity) if f.severity in SEVERITIES else len(SEVERITIES)
        return (kind_rank.get(f.kind, 9), sev, -(f.est_usd_month or 0.0), -(f.observed_usd_month or 0.0),
                CATEGORIES.index(f.category), f.check_id, f.entity)
    return sorted(findings, key=key)


# ---------------------------------------------------------------- AI assembly
ASSEMBLED = {
    "AI_ALLIN": {
        "title": "AI spend, de-duplicated across the usage views",
        "category": "ai", "unit": "ai_credits",
        "summary": ("A spend overview, not a saving. Snowflake reports AI usage in more than twenty views and several "
                    "of them repeat the same credits. I add up only the views the cost documentation lists for totals, "
                    "with its stated exclusion, and then add the warehouse credits of the queries that called AI "
                    "functions, because the AI views leave those out. AI Credits and Platform Credits are priced "
                    "differently, so the two are kept apart until the dollar line."),
        "docs": ["https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance",
                 "https://docs.snowflake.com/en/user-guide/snowflake-cortex/pricing",
                 "https://docs.snowflake.com/en/sql-reference/account-usage/metering_daily_history"],
        "overlaps": ["Snowsight cost management shows AI service types in its consumption charts. It does not join the "
                     "warehouse credits of AI-function queries to the AI credits, or split the total by user and model."],
    },
    "AI_DOUBLE_COUNT": {
        "title": "Summing every AI usage view would overstate AI spend",
        "category": "ai", "unit": "ai_credits",
        "summary": ("Informational. This is the difference between adding up every AI usage view this role can see and "
                    "the de-duplicated total. It is what a home-made dashboard that unions the views would overstate. "
                    "Nothing was billed twice: the bill comes from metering, not from these views."),
        "docs": ["https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance"],
        "overlaps": [],
    },
    "AI_DEPRECATED_VIEWS": {
        "title": "Retiring AI usage views are still visible in this account",
        "category": "ai", "unit": "ai_credits",
        "summary": ("Informational. These views are frozen or slated for removal. Reports and scripts that read them "
                    "will show less and less of the real spend. For AI function credits use "
                    "CORTEX_AI_FUNCTIONS_USAGE_HISTORY (data from 2026-01-05). For dates before that, and only while "
                    "the view still exists, CORTEX_AISQL_USAGE_HISTORY fills the gap: a date cut-over, never a union."),
        "docs": ["https://docs.snowflake.com/en/user-guide/snowflake-cortex/governance-and-availability/ai-cost-management-and-governance",
                 "https://docs.snowflake.com/en/sql-reference/account-usage/cortex_ai_functions_usage_history"],
        "overlaps": [],
    },
}

ASSEMBLED["AC_ACCOUNTADMIN"] = {
    "title": "Who can use ACCOUNTADMIN",
    "category": "access", "unit": "none",
    "summary": ("I count the active users who can use ACCOUNTADMIN: those it is granted to directly, and those who "
                "hold a role that ACCOUNTADMIN has been granted to. Snowflake's access control guidance is to give "
                "the role to a limited number of people, to at least two users (a locked-out single admin can wait "
                "up to two business days for a reset), not to make it anyone's default role, and not to use it for "
                "automated scripts. So this reports four things: more than MAX_ACCOUNTADMIN_USERS users (3 is my "
                "default; Snowflake gives no number), exactly one user, a user whose default role is ACCOUNTADMIN, "
                "and a service user that holds it. Each role chain is shown as text, shortest first."),
    "docs": ["https://docs.snowflake.com/en/user-guide/security-access-control-considerations",
             "https://docs.snowflake.com/en/user-guide/security-access-control-overview",
             "https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_users",
             "https://docs.snowflake.com/en/sql-reference/account-usage/grants_to_roles",
             "https://docs.snowflake.com/en/user-guide/trust-center/overview"],
    "overlaps": ["The Trust Center CIS Benchmarks scanner package includes \"Limit the number of users with ACCOUNTADMIN "
                 "and SECURITYADMIN\". That package has to be enabled first, and its runs use serverless credits. This "
                 "check also follows inherited role chains, default roles and service users."],
}
AI_ASSEMBLED = [cid for cid, meta in ASSEMBLED.items() if meta["category"] == "ai"]

RETIRING_VIEWS = {
    "CORTEX_FUNCTIONS_USAGE_HISTORY": ("No longer updated: data ends 2025-11-21. Slated for removal on 2026-11-22.",
                                       "CORTEX_AI_FUNCTIONS_USAGE_HISTORY"),
    "CORTEX_FUNCTIONS_QUERY_USAGE_HISTORY": ("No longer updated: data ends 2025-11-21. Slated for removal on 2026-11-22.",
                                             "CORTEX_AI_FUNCTIONS_USAGE_HISTORY"),
    "CORTEX_AISQL_USAGE_HISTORY": ("Slated for deprecation on 2027-01-15.", "CORTEX_AI_FUNCTIONS_USAGE_HISTORY"),
    "CORTEX_DOCUMENT_PROCESSING_USAGE_HISTORY": ("Slated for deprecation, no date published.",
                                                 "CORTEX_AI_FUNCTIONS_USAGE_HISTORY"),
}
AI_CUTOVER = "2026-01-05"
GATEWAY_TIME_COLUMN = "SNOWFLAKE.ACCOUNT_USAGE.AI_GATEWAY_USAGE_HISTORY.START_TIME"
_AU = "SNOWFLAKE.ACCOUNT_USAGE."


def _view_of(check: Check) -> str:
    return check.requires[0][len(_AU):] if check.requires and check.requires[0].startswith(_AU) else (check.requires or ["?"])[0]


def _top(d: dict, n: int = 15) -> list:
    return sorted(d.items(), key=lambda kv: (-kv[1], str(kv[0])))[:n]


def _r(v: float) -> float:
    return round(v + 0.0, 2)


@dataclass
class AISummary:
    """Everything the three AI findings need, computed once from the source results."""
    views: list[dict] = field(default_factory=list)          # one row per source view
    dedup: dict = field(default_factory=lambda: {"ai_credits": 0.0, "platform_credits": 0.0})
    naive: dict = field(default_factory=lambda: {"ai_credits": 0.0, "platform_credits": 0.0})
    by_feature: dict = field(default_factory=dict)            # (feature, unit) -> credits
    by_user: dict = field(default_factory=dict)
    by_model: dict = field(default_factory=dict)
    by_warehouse_id: dict = field(default_factory=dict)
    warehouse: list[dict] = field(default_factory=list)       # rows of AI_SRC_QUERY_WAREHOUSE
    metering: list[dict] = field(default_factory=list)
    rest_tokens: float = 0.0
    gateway_unwindowed: float | None = None
    notes: list[str] = field(default_factory=list)
    any_usage: bool = False


def summarize_ai(ctx: Context) -> AISummary:
    s = AISummary()
    sources = [(c, ctx.run.results.get(c.id)) for c in ctx.checks.values()
               if c.kind == "source" and c.category == "ai"]
    by_id = {c.id: r for c, r in sources}

    def ran(cid):
        return by_id.get(cid) is not None and by_id[cid].status == "ok"

    coco_visible, aif_visible = ran("AI_SRC_COCO"), ran("AI_SRC_AI_FUNCTIONS")
    if not coco_visible and any(ran(i) for i in ("AI_SRC_CODE_CLI", "AI_SRC_CODE_DESKTOP", "AI_SRC_CODE_SNOWSIGHT")):
        s.notes.append("SNOWFLAKE_COCO_USAGE_HISTORY is not visible, so CoCo spend is taken from the three "
                       "CORTEX_CODE_* views instead (one or the other, never both).")
    if not aif_visible and ran("AI_SRC_AISQL"):
        s.notes.append("CORTEX_AI_FUNCTIONS_USAGE_HISTORY is not visible, so AI function spend is taken from "
                       "CORTEX_AISQL_USAGE_HISTORY for the whole window. That view leaves out AI_EXTRACT and is "
                       "slated for deprecation on 2027-01-15.")
    for check, res in sorted(sources, key=lambda cr: cr[0].id):
        role = (check.meta.get("ai_role") or ["overlap"])[0]
        note = (check.meta.get("ai_note") or [""])[0]
        if role == "metering":
            if res is not None and res.status == "ok":
                s.metering = res.rows
            continue
        if role == "warehouse":
            if res is not None and res.status == "ok":
                s.warehouse = res.rows
            continue
        view = _view_of(check)
        entry = {"view": view, "feature": "", "unit": check.unit, "credits": None, "counted": 0.0,
                 "status": "ok", "note": note}
        if res is None:
            continue
        if res.status != "ok":
            entry["status"] = "not visible" if res.status == "skipped" else "error"
            entry["note"] = res.reason
            s.views.append(entry)
            continue
        rows = res.rows
        entry["feature"] = str(rows[0].get("FEATURE")) if rows else ""
        total = sum(_num(r.get("CREDITS")) or 0.0 for r in rows)
        tokens = sum(_num(r.get("TOKENS")) or 0.0 for r in rows)
        if total > 0 or tokens > 0:
            s.any_usage = True
        entry["credits"] = _r(total)
        if role == "tokens_only":
            s.rest_tokens += tokens
            entry["credits"] = None
            entry["note"] = f"{int(tokens):,} tokens in the window. " + note
            s.views.append(entry)
            continue
        if check.id == "AI_SRC_GATEWAY" and GATEWAY_TIME_COLUMN in res.missing_optional:
            s.gateway_unwindowed = _r(total)
            entry["note"] = ("Not limited to the window (no time column), so not in the monthly figures. "
                             f"{_fmt(total)} credits over all retained history. " + note)
            entry["status"] = "not windowed"
            s.views.append(entry)
            continue
        promote = (role == "coco_part" and not coco_visible) or (check.id == "AI_SRC_AISQL" and not aif_visible)
        counted = 0.0
        for r in rows:
            credits = _num(r.get("CREDITS")) or 0.0
            safe = promote or int(_num(r.get("SAFE_TO_SUM")) or 0) == 1
            if not safe or credits == 0:
                continue
            counted += credits
            feature = str(r.get("FEATURE") or view)
            s.by_feature[(feature, check.unit)] = s.by_feature.get((feature, check.unit), 0.0) + credits
            user = r.get("USER_KEY")
            ukey = (str(user) if user not in (None, "") else "(not attributed to a user)", check.unit)
            s.by_user[ukey] = s.by_user.get(ukey, 0.0) + credits
            if r.get("MODEL_NAME"):
                mkey = (feature, str(r["MODEL_NAME"]), check.unit)
                s.by_model[mkey] = s.by_model.get(mkey, 0.0) + credits
            if r.get("WAREHOUSE_ID") not in (None, ""):
                wid = str(r["WAREHOUSE_ID"])
                s.by_warehouse_id[wid] = s.by_warehouse_id.get(wid, 0.0) + credits
        entry["counted"] = _r(counted)
        s.dedup[check.unit] += counted
        s.naive[check.unit] += total
        s.views.append(entry)
    return s


def _ai_finding(check_id: str, entity: str, **kw) -> Finding:
    meta = ASSEMBLED[check_id]
    return Finding(check_id=check_id, title=meta["title"], category=meta["category"], unit=meta["unit"], kind="info",
                   entity=entity, summary=meta["summary"], docs=list(meta["docs"]), overlaps=list(meta["overlaps"]), **kw)


@assembler
def assemble_ai(ctx: Context) -> list[Finding]:
    ai_checks = [c for c in ctx.checks.values() if c.category == "ai" and c.kind == "source"]
    if not ai_checks:
        return []
    s = summarize_ai(ctx)
    m = ctx.to_month
    prices = ctx.prices
    out: list[Finding] = []
    ai_month = _r(s.dedup["ai_credits"] * m)
    platform_month = _r(s.dedup["platform_credits"] * m)
    wh_month = _r(sum(_num(r.get("CREDITS")) or 0.0 for r in s.warehouse) * m)
    metering_ai = sum(_num(r.get("CREDITS_BILLED")) or 0.0 for r in s.metering)
    visible_sources = [v for v in s.views if v["status"] in ("ok", "not windowed")]

    def cover(cid, status, reason=""):
        ctx.assembled_coverage.append({"check_id": cid, "title": ASSEMBLED[cid]["title"], "category": "ai",
                                       "kind": "assembled", "status": status, "rows": 0, "reason": reason, "notes": [],
                                       "seconds": None})

    if not visible_sources and not s.metering:
        for cid in AI_ASSEMBLED:
            cover(cid, "skipped", "no AI usage view is visible to this role")
        return out

    # ---- AI_ALLIN
    if s.any_usage or wh_month > 0 or metering_ai > 0:
        usd_ai = prices.usd_for("ai_credits", ai_month) or 0.0
        usd_platform = prices.usd_for("platform_credits", platform_month) or 0.0
        usd_wh = prices.usd_for("platform_credits", wh_month) or 0.0
        names = {str(r.get("WAREHOUSE_ID")): str(r.get("WAREHOUSE_NAME")) for r in s.warehouse if r.get("WAREHOUSE_NAME")}
        wh_credits: dict[str, float] = {}
        for r in s.warehouse:
            n = str(r.get("WAREHOUSE_NAME") or r.get("WAREHOUSE_ID"))
            wh_credits[n] = wh_credits.get(n, 0.0) + (_num(r.get("CREDITS")) or 0.0)
        ai_by_wh: dict[str, float] = {}
        for wid, credits in s.by_warehouse_id.items():
            n = names.get(wid, f"warehouse id {wid}")
            ai_by_wh[n] = ai_by_wh.get(n, 0.0) + credits
        tables = [
            {"title": "By feature (counted once)", "columns": ["Feature", "Credits a month", "Credit type"],
             "rows": [[f, _r(c * m), _unit_word(u)] for (f, u), c in _top(s.by_feature, 30)]},
            {"title": "By user (top 15)", "columns": ["User", "Credits a month", "Credit type"],
             "rows": [[u, _r(c * m), _unit_word(unit)] for (u, unit), c in _top(s.by_user)]},
            {"title": "By warehouse", "columns": ["Warehouse", "AI credits a month", "Warehouse credits a month for the same queries"],
             "rows": [[n, _r(ai_by_wh.get(n, 0.0) * m), _r(wh_credits.get(n, 0.0) * m)]
                      for n in sorted(set(ai_by_wh) | set(wh_credits), key=lambda n: (-(ai_by_wh.get(n, 0.0)), n))]},
            {"title": "By feature and model (top 15)", "columns": ["Feature", "Model", "Credits a month", "Credit type"],
             "rows": [[f, mod, _r(c * m), _unit_word(u)] for (f, mod, u), c in _top(s.by_model)]},
            {"title": "Billing cross-check: AI service types in METERING_DAILY_HISTORY",
             "columns": ["Service type", "Credits billed in the window", "Recognised AI service type"],
             "rows": [[r.get("SERVICE_TYPE"), _r(_num(r.get("CREDITS_BILLED")) or 0.0),
                       "yes" if int(_num(r.get("KNOWN_AI_SERVICE_TYPE")) or 0) == 1 else "no: listed so it is not dropped"]
                      for r in s.metering]},
        ]
        tables = [t for t in tables if t["rows"]]
        notes = list(s.notes)
        if s.rest_tokens > 0:
            notes.append(f"Cortex REST API (direct calls): {int(s.rest_tokens):,} tokens in the window. Tokens only: "
                         "the usage view has no documented credit column, so these calls are not in the credit figures "
                         "above. Their credits are inside the AI_INFERENCE line of the billing cross-check.")
        if s.gateway_unwindowed is not None:
            notes.append(f"AI Gateway: {_fmt(s.gateway_unwindowed)} credits over all retained history. The view has no "
                         "documented time column, so I cannot limit it to the window and I leave it out of the monthly figures.")
        unknown = [str(r.get("SERVICE_TYPE")) for r in s.metering if int(_num(r.get("KNOWN_AI_SERVICE_TYPE")) or 0) != 1]
        if unknown:
            notes.append("Service types that look like AI but are not on my list: " + ", ".join(unknown)
                         + ". They are shown in the cross-check and not added to any total.")
        if s.metering:
            notes.append(f"Billing cross-check: METERING_DAILY_HISTORY shows {_fmt(metering_ai)} credits for AI-looking "
                         f"service types in the window; the usage views add up to {_fmt(s.dedup['ai_credits'] + s.dedup['platform_credits'])}. "
                         "They need not match exactly: REST API and gateway credits are only in metering, and view latency differs.")
        missing = [v["view"] for v in s.views if v["status"] == "not visible"]
        if missing:
            notes.append("Not visible to this role, so not included: " + ", ".join(sorted(missing)) + ".")
        detail = (f"About {_fmt(ai_month)} AI credits and {_fmt(platform_month)} Platform Credits a month across the AI "
                  f"features, plus {_fmt(wh_month)} warehouse credits a month for the queries that called AI functions.")
        out.append(_ai_finding(
            "AI_ALLIN", "All AI features", detail=detail,
            observed_units_month=ai_month, observed_usd_month=_r(usd_ai + usd_platform + usd_wh),
            evidence={"AI_CREDITS_A_MONTH": ai_month, "EST_USD_FOR_AI_CREDITS": usd_ai,
                      "PLATFORM_CREDITS_A_MONTH_ANALYST_API_AND_FINE_TUNING": platform_month,
                      "EST_USD_FOR_THOSE_PLATFORM_CREDITS": usd_platform,
                      "WAREHOUSE_CREDITS_A_MONTH_FOR_AI_FUNCTION_QUERIES": wh_month,
                      "EST_USD_FOR_THOSE_WAREHOUSE_CREDITS": usd_wh},
            tables=tables, notes=notes))
        cover("AI_ALLIN", "ok")
    else:
        cover("AI_ALLIN", "ok", "no AI usage in the window")

    # ---- AI_DOUBLE_COUNT
    over = {u: s.naive[u] - s.dedup[u] for u in s.naive}
    over_total = sum(over.values())
    if over_total * m >= MIN_UNITS:
        usd = (prices.usd_for("ai_credits", over["ai_credits"] * m) or 0.0) + \
              (prices.usd_for("platform_credits", over["platform_credits"] * m) or 0.0)
        naive_total = sum(s.naive.values())
        dedup_total = sum(s.dedup.values())
        rows = [[v["view"], v["credits"], v["counted"], _r((v["credits"] or 0.0) - v["counted"]), v["note"]]
                for v in s.views if v["status"] == "ok" and v["credits"] is not None]
        out.append(_ai_finding(
            "AI_DOUBLE_COUNT", "Naive sum of every AI usage view",
            detail=(f"Adding up every AI usage view gives {_fmt(naive_total)} credits for the window. Counted once, "
                    f"it is {_fmt(dedup_total)}. A dashboard that sums the views would overstate AI spend by "
                    f"{_fmt(over_total * m)} credits a month."),
            observed_units_month=_r(over_total * m), observed_usd_month=_r(usd),
            evidence={"NAIVE_SUM_CREDITS_IN_WINDOW": _r(naive_total), "DE_DUPLICATED_CREDITS_IN_WINDOW": _r(dedup_total),
                      "OVERSTATEMENT_CREDITS_A_MONTH": _r(over_total * m)},
            tables=[{"title": "View by view", "columns": ["View", "Credits in the window", "Counted in the total",
                                                          "Would be counted twice", "Why"], "rows": rows}],
            notes=[n for n in s.notes]))
    cover("AI_DOUBLE_COUNT", "ok", "" if over_total * m >= MIN_UNITS else "nothing would be counted twice")

    # ---- AI_DEPRECATED_VIEWS
    probe = ctx.run.probe
    status_by_view = {v["view"]: v for v in s.views}
    visible = []
    for view, (status, instead) in RETIRING_VIEWS.items():
        present = probe.has(_AU + view)
        if present is None:
            present = view in status_by_view and status_by_view[view]["status"] == "ok"
        if present:
            credits = status_by_view.get(view, {}).get("credits")
            visible.append([view, status, "no rows in the window" if not credits else f"{_fmt(credits)} credits in the window", instead])
    if visible and s.any_usage:
        out.append(_ai_finding(
            "AI_DEPRECATED_VIEWS", "Retiring AI usage views",
            detail=(f"{len(visible)} retiring AI usage view(s) are still visible here: "
                    + ", ".join(v[0] for v in visible) + ". Check that no report or script still reads them."),
            evidence={"RETIRING_VIEWS_VISIBLE": len(visible), "CUT_OVER_DATE_FOR_AI_FUNCTION_DATA": AI_CUTOVER},
            tables=[{"title": "Retiring views", "columns": ["View", "Status in the docs", "This account", "Use instead"],
                     "rows": visible}]))
    cover("AI_DEPRECATED_VIEWS", "ok",
          "" if visible and s.any_usage else ("no retiring view is visible" if not visible else "no AI usage in the window"))
    return out


def _unit_word(unit: str) -> str:
    return {"ai_credits": "AI Credits", "platform_credits": "Platform Credits"}.get(unit, unit)


# ---------------------------------------------------------------- access: the role hierarchy, in Python
EDGES_SOURCE = "AC_SRC_ROLE_EDGES"
USERS_SOURCE = "AC_SRC_USER_ROLES"
SERVICE_TYPES = ("SERVICE", "LEGACY_SERVICE", "SERVICE_AGENT")


@dataclass
class RoleData:
    """The two access source queries, turned into a graph once per run (see rolegraph.py)."""
    graph: rolegraph.RoleGraph            # every role-to-role grant
    graph_reach: rolegraph.RoleGraph      # the same without grants to the session's own role
    users: rolegraph.Users
    edges_ok: bool = True
    users_ok: bool = True
    notes: list = field(default_factory=list)


def _source_problem(res: CheckResult | None) -> str:
    if res is None:
        return "it was not part of this run"
    return res.reason or res.status


def build_role_data(ctx: Context) -> RoleData:
    e, u = ctx.result(EDGES_SOURCE), ctx.result(USERS_SOURCE)
    edge_rows, user_rows = ctx.rows(EDGES_SOURCE), ctx.rows(USERS_SOURCE)
    data = RoleData(graph=rolegraph.RoleGraph.from_rows(edge_rows),
                    graph_reach=rolegraph.RoleGraph.from_rows(edge_rows, skip_session_parents=True),
                    users=rolegraph.Users.from_rows(user_rows),
                    edges_ok=edge_rows is not None, users_ok=user_rows is not None)
    if not data.edges_ok:
        data.notes.append(f"The role hierarchy could not be read ({EDGES_SOURCE}: {_source_problem(e)}), so only roles "
                          "granted directly are counted here. Inherited access is missing.")
    elif e.truncated:
        data.notes.append(f"{EDGES_SOURCE} returned more than {e.check.max_rows:,} role-to-role grants and the rest were "
                          "not read, so some inherited access is missing and the counts may be low.")
    if not data.users_ok:
        data.notes.append(f"The users behind the roles could not be read ({USERS_SOURCE}: {_source_problem(u)}), so users "
                          "are not counted here.")
    elif u.truncated:
        data.notes.append(f"{USERS_SOURCE} returned more than {u.check.max_rows:,} rows and the rest were not read, so the "
                          "user counts may be low.")
    return data


@postprocess("AC_SENSITIVE_REACH")
def expand_sensitive_reach(findings: list[Finding], ctx: Context) -> list[Finding]:
    """The query returns one row per sensitive table and role that holds the privilege directly. Here the
    hierarchy is followed upwards, the users behind each table are counted, and only tables that PUBLIC
    or WIDE_REACH_USERS users can read are kept, one finding per table."""
    if not findings:
        return findings
    roles = ctx.roles()
    by_table: dict[str, list[Finding]] = {}
    for f in findings:
        by_table.setdefault(f.entity, []).append(f)
    everyone = len(roles.users)
    out: list[Finding] = []
    for entity, rows in by_table.items():
        first = rows[0]
        ev = first.evidence
        holders = sorted({str(r.evidence["HOLDER_ROLE"]) for r in rows if r.evidence.get("HOLDER_ROLE") not in (None, "")})
        wide = int(_num(ev.get("WIDE_REACH_USERS")) or 10)
        shown = int(_num(ev.get("MAX_CHAINS_SHOWN")) or 12)
        public_path = roles.graph_reach.path_to_public(holders)
        reached = rolegraph.reach(roles.graph_reach, roles.users, holders)
        if public_path is None and len(reached) < wide:
            continue
        chains = sorted(text for _, text in reached.values())[:shown]
        if public_path is not None:
            count = f": {everyone} active users" if roles.users_ok else ""
            detail = (f"PUBLIC can read this table, so every user in the account can{count}. "
                      f"Chain: every user > {public_path}.")
        else:
            detail = (f"{len(reached)} active users can read this table through their roles "
                      f"({wide} or more counts as wide reach).")
        users_n = (everyone if roles.users_ok else None) if public_path is not None else len(reached)
        out.append(Finding(
            check_id=first.check_id, title=first.title, category=first.category, unit=first.unit, kind="access",
            entity=entity, detail=detail, summary=first.summary, severity="high" if public_path is not None else "medium",
            evidence={"SENSITIVE_BECAUSE": ev.get("SENSITIVE_BECAUSE"), "SENSITIVE_COLUMNS": ev.get("SENSITIVE_COLUMNS"),
                      "PUBLIC_CAN_READ": "yes" if public_path is not None else "no", "USERS_WHO_CAN_READ": users_n,
                      "ROLES_HOLDING_SELECT_OR_OWNERSHIP": ", ".join(holders) or None,
                      "ROLE_CHAINS_SHORTEST_PER_USER": "; ".join(chains) or None},
            notes=list(roles.notes), docs=list(first.docs), overlaps=list(first.overlaps)))
    return out


@assembler
def assemble_accountadmin(ctx: Context) -> list[Finding]:
    """AC_ACCOUNTADMIN has no query of its own: it is built from the two access source queries."""
    if ctx.result(EDGES_SOURCE) is None and ctx.result(USERS_SOURCE) is None:
        return []                                                   # access was not part of this run
    meta = ASSEMBLED["AC_ACCOUNTADMIN"]
    roles = ctx.roles()

    def cover(status, reason=""):
        ctx.assembled_coverage.append({"check_id": "AC_ACCOUNTADMIN", "title": meta["title"], "category": "access",
                                       "kind": "assembled", "status": status, "rows": 0, "reason": reason,
                                       "notes": list(roles.notes) if status == "ok" else [], "seconds": None})

    if not roles.users_ok:
        cover("skipped", f"needs {USERS_SOURCE}: {_source_problem(ctx.result(USERS_SOURCE))}")
        return []
    chains = roles.graph.chains_up("ACCOUNTADMIN")
    holders: dict[str, tuple[int, str]] = {}
    for user, granted in roles.users.roles.items():
        cands = [chains[r] for r in granted if r in chains]
        if cands:
            steps, text = min(cands)
            holders[user] = (steps, user + rolegraph.SEP + text)

    def make(entity, severity, detail, evidence):
        return Finding(check_id="AC_ACCOUNTADMIN", title=meta["title"], category="access", unit="none", kind="access",
                       entity=entity, detail=detail, summary=meta["summary"], severity=severity, evidence=evidence,
                       notes=list(roles.notes), docs=list(meta["docs"]), overlaps=list(meta["overlaps"]))

    out: list[Finding] = []
    n, limit = len(holders), roles.users.max_accountadmin_users
    if n == 1 or n > limit:
        detail = ("Only 1 user can use ACCOUNTADMIN. Snowflake recommends at least two, so that one can reset the other."
                  if n == 1 else f"{n} users can use ACCOUNTADMIN, more than the {limit} set in MAX_ACCOUNTADMIN_USERS.")
        out.append(make("ACCOUNTADMIN", "medium", detail,
                        {"USERS_WHO_CAN_USE_ACCOUNTADMIN": n,
                         "ROLE_CHAINS": "; ".join(sorted(text for _, text in holders.values()))}))
    for user in sorted(holders):
        steps, chain = holders[user]
        utype = roles.users.user_type.get(user, "PERSON")
        default = roles.users.default_role.get(user)
        service, is_default = utype in SERVICE_TYPES, (default or "") == "ACCOUNTADMIN"
        if not service and not is_default:
            continue
        if service:
            detail = (f"A service user ({utype}) can use ACCOUNTADMIN ({'direct' if steps == 0 else 'inherited'}). "
                      "Snowflake advises another role for automated scripts."
                      + (" It is also the default role." if is_default else ""))
        else:
            detail = "ACCOUNTADMIN is this user's default role, so every session starts with it."
        out.append(make(user, "high" if service else "medium", detail,
                        {"ROLE_CHAINS": chain, "USER_TYPE": utype, "DEFAULT_ROLE": default}))
    cover("ok")
    return out


# ---------------------------------------------------------------- access: grants with no evidence of use
SECONDARY_ROLES_CAVEAT = ("This user's secondary roles default to ALL, so each of these roles is active in every "
                          "session and may have authorised a statement without ever being the primary role. "
                          "Snowflake does not record which role supplied a privilege.")


@postprocess("AC_UNUSED_PRIVILEGES")
def group_unused_privileges(findings: list[Finding], ctx: Context) -> list[Finding]:
    """One finding per user (roles held without evidence of use) and per role (table privileges nobody
    used), instead of one per grant. Every grant also becomes a candidate for the commented-out revoke
    script, except grants of a system role, which are reviewed by hand and never scripted."""
    groups: dict[tuple[str, str], list[Finding]] = {}
    for f in findings:
        ev = f.evidence
        kind = str(ev.get("GRANT_KIND") or "")
        if kind not in ("ROLE_GRANT", "TABLE_PRIVILEGE") or ev.get("GRANTEE_NAME") in (None, ""):
            groups.setdefault(("", f.entity), []).append(f)          # an unexpected row: keep it as it is
        else:
            groups.setdefault((kind, str(ev["GRANTEE_NAME"])), []).append(f)
    out: list[Finding] = []
    for (kind, grantee), rows in groups.items():
        if kind == "":
            out += rows
            continue
        first = rows[0]
        days = first.evidence.get("WINDOW_DAYS") or 90
        sev = min((r.severity or "low" for r in rows), key=SEVERITIES.index)
        hand_reviewed, table_rows = [], []
        for r in rows:
            ev = r.evidence
            if kind == "ROLE_GRANT":
                role = str(ev.get("ROLE_NAME"))
                table_rows.append([role, ev.get("GRANTED_ON_DATE"), r.detail])
                if role.upper() in PROTECTED_ROLES:
                    hand_reviewed.append(role)
                    continue
                ctx.revoke_candidates.append({
                    "role": role, "grantee_type": "USER", "grantee_name": grantee,
                    "reason": f"no query by this user with this role as the primary role in {days} days "
                              "(a secondary role leaves no trace)"})
            else:
                parts = [ev.get("OBJECT_DATABASE"), ev.get("OBJECT_SCHEMA"), ev.get("OBJECT_NAME")]
                full = ".".join(str(x) for x in parts)
                table_rows.append([str(ev.get("PRIVILEGE")), full, ev.get("GRANTED_ON_DATE"),
                                   "yes" if ev.get("WITH_GRANT_OPTION") else "no"])
                ctx.revoke_candidates.append({
                    "privilege": ev.get("PRIVILEGE"), "object_type": "TABLE", "object_name": parts,
                    "grantee_type": "ROLE", "grantee_name": grantee, "grant_option": bool(ev.get("WITH_GRANT_OPTION")),
                    "reason": f"no recorded read or write of this table by anyone in {days} days"})
        n = len(rows)
        notes = []
        if kind == "ROLE_GRANT":
            entity = f"{grantee} (user)"
            detail = (f"{n} role grant{'s' if n != 1 else ''} with no evidence of use in {days} days: "
                      + ", ".join(str(r.evidence.get("ROLE_NAME")) for r in rows) + ".")
            secondary = str(first.evidence.get("DEFAULT_SECONDARY_ROLES") or "none")
            evidence = {"GRANTS_WITHOUT_EVIDENCE_OF_USE": n, "DEFAULT_SECONDARY_ROLES": secondary}
            if secondary.upper() == "ALL":
                notes.append(SECONDARY_ROLES_CAVEAT)
            if hand_reviewed:
                notes.append("Not in the revoke script: " + ", ".join(hand_reviewed) + ". I never script the removal of a "
                             "system role. Check it by hand, and keep ACCOUNTADMIN with at least two people.")
            tables = [{"title": "Role grants", "columns": ["Role", "Granted on", "What I looked for"], "rows": table_rows}]
        else:
            entity = f"{grantee} (role)"
            detail = f"{n} table privilege{'s' if n != 1 else ''} on tables that nobody read or wrote in {days} days."
            evidence = {"GRANTS_WITHOUT_EVIDENCE_OF_USE": n}
            tables = [{"title": "Table privileges", "columns": ["Privilege", "Table", "Granted on", "With grant option"],
                       "rows": table_rows}]
        scripted = n - len(hand_reviewed)
        if scripted:
            many = scripted != 1
            notes.append(f"{scripted} matching statement{'s' if many else ''}, commented out, {'are' if many else 'is'} in "
                         f"revoke/{DRYRUN_FILE}; revoke/{UNDO_FILE} puts {'them' if many else 'it'} back. I ran neither file.")
        out.append(Finding(
            check_id=first.check_id, title=first.title, category=first.category, unit=first.unit, kind="access",
            entity=entity, detail=detail, summary=first.summary, severity=sev, evidence=evidence, tables=tables,
            notes=notes, docs=list(first.docs), overlaps=list(first.overlaps)))
    return out


# ---------------------------------------------------------------- the headline
CREDITS_SOURCE = "WH_SRC_ACCOUNT_CREDITS"
STORAGE_SOURCE = "ST_SRC_ACCOUNT_STORAGE"


def usd(v: float) -> str:
    """$3,541 for 100 and over, $57.50 below, $0 for nothing."""
    v = float(v or 0.0)
    if v == 0:
        return "$0"
    return f"${v:,.0f}" if abs(v) >= 100 else f"${v:,.2f}"


def _price(v: float) -> str:
    """$3.00 and $2.55 for credits; a whole storage price without cents ($23)."""
    v = float(v)
    return f"${v:,.0f}" if v >= 10 and v == int(v) else f"${v:,.2f}"


def _price_phrase(prices: Prices) -> str:
    sources = {prices.platform_credit.source, prices.ai_credit.source, prices.storage_tb_month.source}
    if sources == {"list"}:
        return "list prices assumed"
    if sources == {"flag"}:
        return "prices given on the command line"
    if sources == {"rate sheet"}:
        return "prices from this account's rate sheet"
    return "prices as listed under Prices used"


def account_spend(ctx: Context) -> dict | None:
    """What the account spent a month over the window, at the same prices. None when metering is not visible."""
    rows = ctx.rows(CREDITS_SOURCE)
    if not rows:
        return None
    platform = (_num(rows[0].get("PLATFORM_CREDITS_BILLED")) or 0.0) * ctx.to_month
    ai = (_num(rows[0].get("AI_CREDITS_BILLED")) or 0.0) * ctx.to_month
    if platform + ai <= 0:
        return None
    total = (ctx.prices.usd_for("platform_credits", platform) or 0.0) + (ctx.prices.usd_for("ai_credits", ai) or 0.0)
    out = {"platform_credits_month": _r(platform), "ai_credits_month": _r(ai), "storage_tb": None,
           "includes_storage": False}
    srows = ctx.rows(STORAGE_SOURCE)
    tb = _num(srows[0].get("AVERAGE_TB")) if srows else None
    if tb is not None and tb > 0:
        total += ctx.prices.usd_for("storage_tb", tb) or 0.0
        out["storage_tb"], out["includes_storage"] = _r(tb), True
    out["usd_month"] = round(total, 2)
    return out


def build_headline(findings: list[Finding], ctx: Context) -> dict:
    """The one number the report leads with, the formula behind it in one line, and the access line."""
    prices = ctx.prices
    cost = [r for r in ctx.run.results.values() if r.check.kind == "check" and r.check.unit != "none"]
    ran = [r for r in cost if r.status == "ok"]
    savings = [f for f in findings if f.kind == "saving"]
    total = round(sum(f.est_usd_month or 0.0 for f in savings), 2)
    at = (f"at {_price(prices.platform_credit.usd)} per credit, {_price(prices.ai_credit.usd)} per AI credit and "
          f"{_price(prices.storage_tb_month.usd)} per TB-month, {_price_phrase(prices)}")
    spend = account_spend(ctx) if ran else None
    days = ctx.lookback_days
    head = {"state": "normal", "title": "", "usd_month": None, "formula": "", "access": "",
            "cost_findings": len(savings), "cost_checks_ran": len(ran), "cost_checks_total": len(cost),
            "account_spend_usd_month": spend["usd_month"] if spend else None,
            "account_spend_includes_storage": bool(spend and spend["includes_storage"]), "percent_of_spend": None}
    skipped = len(cost) - len(ran)
    not_run = f" {skipped} of the {len(cost)} cost checks could not run; see Coverage." if skipped and ran else ""
    basis = ("billed credits and stored bytes at the same prices" if spend and spend["includes_storage"]
             else "billed credits at the same prices; storage usage was not visible")
    if not cost:
        head.update(state="not_estimated", title="Not estimated: no cost check was part of this run",
                    formula="This run covered access only, so there is no dollar figure. Run without --only to get one.")
    elif not ran:
        head.update(state="not_estimated", title="Not estimated: the cost views were not visible to this role",
                    formula=(f"None of the {len(cost)} cost checks could run, so I have no dollar figure. That is not the "
                             "same as $0: I could not look. Coverage lists the views that were missing; the setup "
                             "script grants them."))
    elif not savings:
        text = f"The {len(ran)} cost check{'s' if len(ran) != 1 else ''} that ran found nothing to add up {at}."
        if spend:
            text += (f" For scale, this account spent roughly {usd(spend['usd_month'])} a month over the last {days} "
                     f"days ({basis}).")
        head.update(state="clean", title="Estimated avoidable spend: $0 a month", usd_month=0.0, formula=text + not_run)
    else:
        n = len(savings)
        text = f"Sum of the {n} cost finding{'s' if n != 1 else ''} below (each credit counted once) {at}."
        if spend and spend["usd_month"] > 0:
            pct = 100.0 * total / spend["usd_month"]
            head["percent_of_spend"] = round(pct, 1)
            shown = "less than 1%" if pct < 1 else f"{pct:.0f}%"
            text += (f" That is {shown} of the roughly {usd(spend['usd_month'])} a month this account spent over the "
                     f"last {days} days ({basis}).")
        head.update(title=f"Estimated avoidable spend: {usd(total)} a month", usd_month=total, formula=text + not_run)

    access = [f for f in findings if f.kind == "access"]
    counts = {sev: len([f for f in access if f.severity == sev]) for sev in SEVERITIES}
    access_checks = [r for r in ctx.run.results.values() if r.check.kind == "check" and r.check.unit == "none"]
    if access:
        n = len(access)
        head["access"] = (f"Plus {n} access finding{'s' if n != 1 else ''} ({counts['high']} high, {counts['medium']} "
                          f"medium, {counts['low']} low); {'they carry' if n != 1 else 'it carries'} no dollar figure.")
    elif any(r.status == "ok" for r in access_checks):
        head["access"] = "No access findings."
    elif access_checks:
        head["access"] = "Access was not checked: the views were not visible to this role."
    else:
        head["access"] = "Access was not part of this run."
    head["access_counts"] = {"total": len(access), **counts}
    return head


# ---------------------------------------------------------------- the document
def lookback_days(run: RunResult, checks: dict[str, Check]) -> int:
    if run.lookback_days:
        return int(run.lookback_days)
    for c in checks.values():
        p = params_of(c.sql)
        if "LOOKBACK_DAYS" in p:
            try:
                return int(float(p["LOOKBACK_DAYS"]))
            except ValueError:
                pass
    return DEFAULT_LOOKBACK_DAYS


def build_document(run: RunResult, prices: Prices, identity: dict | None = None, price_notes: list[str] | None = None,
                   generated_at: str | None = None, company: str | None = None, demo: bool = False) -> dict:
    """Everything the report shows, as one JSON-friendly dict (this is findings.json)."""
    checks = {cid: r.check for cid, r in run.results.items()}
    ctx = Context(run=run, prices=prices, checks=checks, lookback_days=lookback_days(run, checks))
    findings: list[Finding] = []
    for cid, res in run.results.items():
        if res.status != "ok" or res.check.kind != "check":
            continue
        fs = rows_to_findings(res.check, res.rows)
        if cid in POSTPROCESSORS:
            fs = POSTPROCESSORS[cid](fs, ctx)
        findings += fs
    apply_dedup(findings, checks)
    for fn in ASSEMBLERS:
        findings += fn(ctx)
    price_findings(findings, prices)
    findings = sort_findings(findings)

    coverage = []
    for cid, res in run.results.items():
        coverage.append({"check_id": cid, "title": res.check.title, "category": res.check.category,
                         "kind": res.check.kind, "status": res.status, "rows": len(res.rows),
                         "reason": res.reason, "notes": list(res.notes),
                         "seconds": None if res.status == "skipped" else res.seconds})
    coverage += ctx.assembled_coverage
    coverage.sort(key=lambda c: (CATEGORIES.index(c["category"]), c["kind"] == "source", c["check_id"]))

    notes = list(ctx.notes)
    if not run.probe.known:
        notes.append("I could not list the views this role can see (" + (run.probe.error or "no answer")
                     + "), so I tried every check and recorded the ones that failed.")
    if any(c.needs_show for c in checks.values()):
        if run.show_error:
            notes.append("SHOW WAREHOUSES failed (" + run.show_error + "), so checks that need warehouse settings were skipped.")
        elif not run.show_visible:
            notes.append("SHOW WAREHOUSES returned no warehouses for this role: config not visible. Checks that need "
                         "warehouse settings were skipped, and WH_IDLE fell back to its stated assumption.")
        notes.append("Adaptive and Interactive warehouses are left out of the idle and auto-suspend checks: they are "
                     "billed differently (Interactive warehouses have a 60-minute minimum per resume, Adaptive "
                     "warehouses have no per-query attribution).")

    savings = [f for f in findings if f.kind == "saving"]
    by_cat = {cat: round(sum(f.est_usd_month or 0.0 for f in savings if f.category == cat), 2) for cat in CATEGORIES}
    headline = build_headline(findings, ctx)
    ident = dict(identity or {})
    if ident:
        ident["cloud"] = cloud_from_region(ident.get("region"))
    return {
        "tool": {"name": "VibeWright Self-Check for Snowflake", "command": "vw-selfcheck", "version": __version__,
                 "url": TOOL_URL, "audit_url": AUDIT_URL},
        "generated_at": generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "demo": bool(demo),
        "company": company,
        "account": ident,
        "window": {"lookback_days": ctx.lookback_days,
                   "note": "ends at the last complete UTC day; the most recent 6 hours are skipped because attribution lags"},
        "prices": {**prices.to_dict(), "notes": list(price_notes or [])},
        "headline": headline,
        "totals": {"est_usd_month": round(sum(by_cat.values()), 2), "est_usd_year": round(sum(by_cat.values()) * 12, 2),
                   "by_category": by_cat, "savings": len(savings),
                   "info": len([f for f in findings if f.kind == "info"]),
                   "access": len([f for f in findings if f.kind == "access"])},
        "findings": [f.to_dict() for f in findings],
        "coverage": coverage,
        "notes": notes,
        "revoke_candidates": list(ctx.revoke_candidates),
        "run": {"statements": run.statements, "warehouse_seconds": run.warehouse_seconds},
    }
