"""findings JSON -> one self-contained HTML file.

No scripts, no external requests: the page carries a Content-Security-Policy of default-src 'none'
and only inline CSS. Every value that comes from the account is HTML-escaped.

The page leads with one headline (findings.build_headline): the estimated avoidable spend a month in
large type, one line with the formula, and one small line with the count of access findings. A
report holds account metadata, so it also carries a robots noindex tag in case it is ever put on a
web server.
"""
from __future__ import annotations

import html
import json

CATEGORY_TITLES = {
    "warehouses": "Warehouses",
    "ai": "AI spend",
    "storage": "Storage",
    "access": "Access",
}
CATEGORY_INTRO = {
    "warehouses": "Idle time, sizing, extra clusters, cloud services and the Gen2 rate.",
    "ai": "What AI features cost once each credit is counted a single time, and where the warehouse side adds to it.",
    "storage": "Tables nobody reads, and bytes held by Time Travel and Fail-safe.",
    "access": "Who can reach sensitive data, and grants and credentials with no recent use. "
              "These are ordered by severity and never mixed into the dollar ranking.",
}
UNIT_WORD = {"platform_credits": "credits", "ai_credits": "AI credits", "storage_tb": "TB", "none": ""}
PRICE_ROWS = [("platform_credit", "Platform credit (warehouse compute)"), ("ai_credit", "AI credit"),
              ("storage_tb_month", "Storage, per TB a month")]
SEV_ORDER = ["high", "medium", "low"]

CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"

CSS = """
:root{--ink:#1d2230;--mute:#5d6577;--line:#e3e6ee;--bg:#f7f8fb;--card:#fff;--acc:#2f5bd3;
--high:#b4232a;--medium:#b98900;--low:#3b7d4f;--info:#6b7280;--save:#1f6f43}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
color:var(--ink);background:var(--bg)}header{background:#141a2b;color:#fff;padding:22px 32px}
header h1{margin:0;font-size:20px;font-weight:600}header .sub{color:#b9c2da;font-size:13px;margin-top:4px}
.banner{background:#eaf1ff;border-bottom:1px solid #cfdcfb;padding:8px 32px;font-size:12.5px;color:#28407f}
.demo{background:#fff1c2;border-bottom:2px solid #e0b93f;padding:10px 32px;font-size:14px;font-weight:600;color:#5a4400}
.hero{background:#fff;border-bottom:1px solid var(--line);padding:26px 32px 20px}
.hero .big{font-size:38px;line-height:1.15;font-weight:700;letter-spacing:-.01em;margin:0;color:var(--ink)}
.hero .big.none{font-size:30px;color:var(--high)}
.hero .formula{font-size:15px;color:var(--ink);margin:10px 0 0;max-width:1050px}
.hero .acc{font-size:13px;color:var(--mute);margin:8px 0 0}
main{max-width:1180px;margin:0 auto;padding:20px 24px 60px}h2{font-size:17px;margin:34px 0 6px}
h3{font-size:14px;margin:18px 0 6px}.intro{color:var(--mute);margin:0 0 10px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-top:8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.card .n{font-size:24px;font-weight:650}.card .l{color:var(--mute);font-size:12px}
@media (max-width:700px){.hero .big{font-size:27px}.hero{padding:18px 16px}}
.pill{display:inline-block;border-radius:10px;padding:1px 9px;font-size:11.5px;font-weight:600;color:#fff;
text-transform:uppercase;letter-spacing:.03em;white-space:nowrap}
.high{background:var(--high)}.medium{background:var(--medium)}.low{background:var(--low)}
.info{background:var(--info)}.saving{background:var(--save)}
details.f{background:var(--card);border:1px solid var(--line);border-radius:8px;margin:8px 0}
details.f summary{cursor:pointer;padding:10px 14px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
details.f summary .id{color:var(--mute);font-size:12px;font-family:Consolas,Menlo,monospace}
details.f summary .ent{font-weight:600}details.f summary .amt{margin-left:auto;font-weight:650;white-space:nowrap}
details.f .body{padding:0 14px 14px}.muted{color:var(--mute)}
table{border-collapse:collapse;width:100%;font-size:12.5px;background:var(--card)}
th,td{border-bottom:1px solid var(--line);padding:5px 8px;text-align:left;vertical-align:top}
th{background:#f0f2f7;font-weight:600}td.num,th.num{text-align:right;white-space:nowrap}
.tw{overflow:auto;border:1px solid var(--line);border-radius:6px;margin:6px 0 12px}
code,.mono{font-family:Consolas,Menlo,monospace;font-size:12px}
pre.sql{background:#0f1424;color:#d6e2ff;border-radius:6px;padding:8px 10px;white-space:pre-wrap;word-break:break-word;
font-family:Consolas,Menlo,monospace;font-size:12px;margin:4px 0}
.note{background:#fff7e0;border:1px solid #f0d58a;border-radius:6px;padding:6px 10px;margin:6px 0;font-size:13px}
.empty{color:var(--mute);background:var(--card);border:1px dashed var(--line);border-radius:8px;padding:10px 14px}
ul.plain{margin:4px 0;padding-left:20px}a{color:var(--acc)}
footer{color:var(--mute);font-size:12px;margin-top:40px;border-top:1px solid var(--line);padding-top:12px}
@media print{details.f{break-inside:avoid}}
"""


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def money(v) -> str:
    if v is None:
        return ""
    v = float(v)
    return f"${v:,.0f}" if abs(v) >= 100 else f"${v:,.2f}"


def number(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".") if v != int(v) else f"{int(v):,}"
    return str(v)


def _seconds(v) -> str:
    """Elapsed seconds of one statement, one decimal; blank when nothing was sent."""
    return "" if v is None else f"{float(v):,.1f}"


def label(key: str) -> str:
    words = str(key).replace("_", " ").strip().lower()
    return words[:1].upper() + words[1:]


def _link(url: str) -> str:
    u = str(url).strip()
    if u.startswith("https://"):
        return f'<a href="{esc(u)}" rel="noopener noreferrer">{esc(u)}</a>'
    return esc(u)


def _table(columns: list, rows: list) -> str:
    head = "".join(f"<th>{esc(c)}</th>" for c in columns)
    body = []
    for r in rows:
        cells = "".join(f'<td class="num">{esc(number(c))}</td>' if isinstance(c, (int, float)) and not isinstance(c, bool)
                        else f"<td>{esc(number(c))}</td>" for c in r)
        body.append(f"<tr>{cells}</tr>")
    return f'<div class="tw"><table><tr>{head}</tr>{"".join(body)}</table></div>'


def _amount(f: dict) -> str:
    if f["kind"] == "saving":
        return f'est. {esc(money(f.get("est_usd_month")))} a month'
    if f["kind"] == "access":
        return ""
    if f.get("observed_usd_month"):
        return f'<span class="muted">{esc(money(f["observed_usd_month"]))} a month observed (est., not a saving)</span>'
    return '<span class="muted">no dollar estimate</span>'


def _finding(f: dict, n: int) -> str:
    kind = f["kind"]
    pill = f.get("severity") if kind == "access" else kind
    pill_text = {"saving": "saving", "info": "info"}.get(pill, pill)
    unit = UNIT_WORD.get(f["unit"], "")
    parts = []
    if f.get("detail"):
        parts.append(f"<p>{esc(f['detail'])}</p>")
    if kind == "saving":
        line = (f"<b>Estimate:</b> {esc(number(f['est_units_month']))} {esc(unit)} a month, about "
                f"{esc(money(f.get('est_usd_month')))} a month ({esc(money((f.get('est_usd_month') or 0) * 12))} a year). "
                f"This is an estimate, not a quote.")
        parts.append(f"<p>{line}</p>")
    elif kind == "info" and f.get("observed_units_month") is not None:
        parts.append(f"<p><b>Observed:</b> {esc(number(round(f['observed_units_month'], 2)))} {esc(unit)} a month"
                     + (f", about {esc(money(f['observed_usd_month']))} a month (estimate)" if f.get("observed_usd_month") else "")
                     + ". This is spend I am describing, not a saving.</p>")
    for note in f.get("notes") or []:
        parts.append(f'<div class="note">{esc(note)}</div>')
    if f.get("summary"):
        parts.append(f'<p class="muted">{esc(f["summary"])}</p>')
    ev = f.get("evidence") or {}
    if ev:
        rows = "".join(f"<tr><td>{esc(label(k))}</td><td>{esc(number(v))}</td></tr>" for k, v in ev.items() if v is not None)
        if rows:
            parts.append(f'<div class="tw"><table><tr><th>Evidence</th><th>Value</th></tr>{rows}</table></div>')
    for t in f.get("tables") or []:
        parts.append(f"<h3>{esc(t.get('title'))}</h3>" + _table(t.get("columns") or [], t.get("rows") or []))
    if f.get("fix_sql"):
        parts.append('<p><b>Suggested statement</b> <span class="muted">(review it first; this tool did not run it and never '
                     f'changes anything)</span></p><pre class="sql">{esc(f["fix_sql"])}</pre>')
    if f.get("overlaps"):
        parts.append('<p class="muted"><b>What Snowflake already shows for free:</b> '
                     + " ".join(esc(o) for o in f["overlaps"]) + "</p>")
    if f.get("docs"):
        parts.append('<p class="muted">Docs this rests on:</p><ul class="plain">'
                     + "".join(f"<li>{_link(d)}</li>" for d in f["docs"]) + "</ul>")
    return (f'<details class="f" id="f{n}"><summary><span class="pill {esc(pill)}">{esc(pill_text)}</span>'
            f'<span class="id">{esc(f["check_id"])}</span><span class="ent">{esc(f["entity"])}</span>'
            f'<span class="muted">{esc(f["title"])}</span><span class="amt">{_amount(f)}</span></summary>'
            f'<div class="body">{"".join(parts)}</div></details>')


def _headline(doc: dict) -> str:
    """The block the page leads with. Older documents without a headline get one built from the totals."""
    h = doc.get("headline")
    if not h:
        total = (doc.get("totals") or {}).get("est_usd_month", 0)
        h = {"state": "normal", "title": f"Estimated avoidable spend: {money(total)} a month",
             "formula": "Sum of the cost findings below (each credit counted once) at the prices listed under Prices used.",
             "access": ""}
    cls = "big none" if h.get("state") == "not_estimated" else "big"
    out = f'<section class="hero" id="headline"><p class="{cls}">{esc(h.get("title"))}</p>'
    if h.get("formula"):
        out += f'<p class="formula">{esc(h["formula"])}</p>'
    if h.get("access"):
        out += f'<p class="acc">{esc(h["access"])}</p>'
    return out + "</section>"


def render(doc: dict) -> str:
    """Render the findings document (see findings.build_document) as one HTML page."""
    findings = [dict(f, _n=i + 1) for i, f in enumerate(doc.get("findings") or [])]
    acct = doc.get("account") or {}
    totals = doc.get("totals") or {}
    prices = doc.get("prices") or {}
    tool = doc.get("tool") or {}
    out = []
    title = "VibeWright Self-Check for Snowflake"
    out.append("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
               f'<meta http-equiv="Content-Security-Policy" content="{esc(CSP)}">'
               '<meta name="viewport" content="width=device-width, initial-scale=1">'
               '<meta name="referrer" content="no-referrer">'
               '<meta name="robots" content="noindex">'
               f"<title>{esc(title)}</title><style>{CSS}</style></head><body>")
    who = " &middot; ".join(x for x in [
        esc(doc.get("company")) if doc.get("company") else "",
        f"account {esc(acct.get('locator'))}" if acct.get("locator") else "",
        f"role {esc(acct.get('role'))}" if acct.get("role") else "",
        esc(acct.get("region")) if acct.get("region") else "",
        f"{esc((doc.get('window') or {}).get('lookback_days'))}-day window" if doc.get("window") else "",
        f"generated {esc(doc.get('generated_at'))}",
    ] if x)
    out.append(f"<header><h1>{esc(title)}: cost and access</h1><div class=\"sub\">{who}</div></header>")
    if doc.get("demo"):
        who_demo = " ".join(x for x in [
            f"Demo data for {esc(doc.get('company'))}," if doc.get("company") else "Demo data,",
            f"account {esc(acct.get('locator'))}." if acct.get("locator") else "a made-up account."])
        out.append('<div class="demo">Sample report. The company, the account and every number on this page are fictional. '
                   + who_demo + "</div>")
    out.append(_headline(doc))
    out.append('<div class="banner">Local and read-only. This report was built on your machine from your own account '
               "metadata; nothing was sent anywhere and nothing in the account was changed. Every dollar figure is an "
               "estimate. Not affiliated with Snowflake Inc.</div>")
    out.append("<main>")

    # ---- summary
    savings = [f for f in findings if f["kind"] == "saving"]
    estimated = (doc.get("headline") or {}).get("state") != "not_estimated"
    out.append("<h2>Summary</h2><div class=\"cards\">")
    if estimated:
        out.append(f'<div class="card"><div class="n">{esc(money(totals.get("est_usd_year", 0)))}</div>'
                   '<div class="l">the headline figure over a year (estimate)</div></div>')
        for cat in ("warehouses", "ai", "storage"):
            out.append(f'<div class="card"><div class="n">{esc(money((totals.get("by_category") or {}).get(cat, 0)))}</div>'
                       f'<div class="l">a month from {esc(CATEGORY_TITLES[cat].lower() if cat != "ai" else "AI spend")} (estimate)</div></div>')
    out.append(f'<div class="card"><div class="n">{len(savings)}</div><div class="l">findings with a dollar estimate</div></div>')
    out.append(f'<div class="card"><div class="n">{esc(totals.get("info", 0))}</div><div class="l">informational findings</div></div>')
    out.append(f'<div class="card"><div class="n">{esc(totals.get("access", 0))}</div><div class="l">access findings</div></div>')
    out.append("</div>")
    out.append('<p class="muted">Each credit and each stored byte is claimed by one finding only, so the estimates can be added up. '
               "They assume the pattern seen in the window continues. They are estimates from stated formulas, not a bill.</p>")

    # ---- prices
    out.append("<h2>Prices used</h2>")
    rows = []
    for key, text in PRICE_ROWS:
        p = prices.get(key) or {}
        src = {"flag": "command line", "rate sheet": "this account's rate sheet", "list": "list price assumed"}.get(p.get("source"), p.get("source"))
        rows.append(f"<tr><td>{esc(text)}</td><td class=\"num\">{esc(money(p.get('usd')))}</td><td>{esc(src)}</td><td>{esc(p.get('note'))}</td></tr>")
    out.append('<div class="tw"><table><tr><th>Price</th><th class="num">US dollars</th><th>Source</th><th>Note</th></tr>'
               + "".join(rows) + "</table></div>")
    extra = [esc(n) for n in prices.get("notes") or []]
    src_doc = f"{esc(prices.get('source_document'))} ({_link(prices.get('source_url'))})" if prices.get("source_document") else ""
    out.append('<p class="muted">List prices come from the ' + src_doc + ". Pass your own prices on the command line to "
               "replace them." + (" " + " ".join(extra) if extra else "") + "</p>")

    # ---- ranking
    out.append("<h2>Savings, ranked by estimated dollars a month</h2>")
    if savings:
        rows = []
        for rank, f in enumerate(savings, 1):
            rows.append(f'<tr><td class="num">{rank}</td><td class="num">{esc(money(f.get("est_usd_month")))}</td>'
                        f'<td class="num">{esc(number(f.get("est_units_month")))} {esc(UNIT_WORD.get(f["unit"], ""))}</td>'
                        f'<td>{esc(CATEGORY_TITLES.get(f["category"], f["category"]))}</td>'
                        f'<td><a href="#f{f["_n"]}">{esc(f["entity"])}</a></td><td>{esc(f["title"])}</td>'
                        f'<td class="mono">{esc(f["check_id"])}</td></tr>')
        out.append('<div class="tw"><table><tr><th class="num">#</th><th class="num">Est. a month</th><th class="num">Units a month</th>'
                   "<th>Area</th><th>What</th><th>Finding</th><th>Check</th></tr>" + "".join(rows) + "</table></div>")
    else:
        out.append('<div class="empty">No finding has a dollar estimate. Either the account is tidy on these checks, '
                   "or the checks could not see enough (the headline and Coverage say which).</div>")

    # ---- categories
    coverage = doc.get("coverage") or []
    for cat, cat_title in CATEGORY_TITLES.items():
        out.append(f'<h2 id="cat-{esc(cat)}">{esc(cat_title)}</h2><p class="intro">{esc(CATEGORY_INTRO[cat])}</p>')
        mine = [f for f in findings if f["category"] == cat]
        ran = [c for c in coverage if c["category"] == cat and c.get("kind") != "source"]
        if not mine:
            if not ran:
                out.append('<div class="empty">No checks in this category were part of this run.</div>')
            else:
                out.append('<div class="empty">No findings in this category.</div>')
            continue
        if cat == "access" or any(f["kind"] == "access" for f in mine):
            for sev in SEV_ORDER:
                group = [f for f in mine if f["kind"] == "access" and f.get("severity") == sev]
                if group:
                    out.append(f"<h3>{esc(sev.capitalize())} severity</h3>")
                    out += [_finding(f, f["_n"]) for f in group]
        sv = [f for f in mine if f["kind"] == "saving"]
        if sv:
            out.append("<h3>With a dollar estimate</h3>")
            out += [_finding(f, f["_n"]) for f in sv]
        info = [f for f in mine if f["kind"] == "info"]
        if info:
            out.append("<h3>For information (no saving claimed)</h3>")
            out += [_finding(f, f["_n"]) for f in info]

    # ---- coverage
    out.append('<h2 id="coverage">Coverage: what ran and what did not</h2>')
    for note in doc.get("notes") or []:
        out.append(f'<div class="note">{esc(note)}</div>')
    rows = []
    for c in coverage:
        status = {"ok": "ran", "skipped": "skipped", "error": "failed"}.get(c["status"], c["status"])
        why = " ".join([c.get("reason") or ""] + list(c.get("notes") or [])).strip()
        kind = {"source": "source query", "assembled": "built from source queries"}.get(c.get("kind"), "check")
        rows.append(f'<tr><td class="mono">{esc(c["check_id"])}</td><td>{esc(c["title"])}</td><td>{esc(kind)}</td>'
                    f'<td>{esc(status)}</td><td class="num">{esc(c.get("rows", 0))}</td>'
                    f'<td class="num">{esc(_seconds(c.get("seconds")))}</td><td>{esc(why)}</td></tr>')
    out.append('<div class="tw"><table><tr><th>Check</th><th>Title</th><th>Kind</th><th>Status</th><th class="num">Rows</th>'
               '<th class="num">Seconds</th><th>Reason and notes</th></tr>' + "".join(rows) + "</table></div>")
    run = doc.get("run") or {}
    if run:
        out.append(f'<p class="muted">This run sent {esc(run.get("statements"))} read-only statements and used your warehouse '
                   f'for about {esc(number(run.get("warehouse_seconds")))} seconds.</p>')

    out.append("<footer><p>" + esc(tool.get("name") or title) + " " + esc(tool.get("version") or "")
               + ". Free and open source (MIT). Not affiliated with Snowflake Inc. Snowflake is a trademark of Snowflake Inc.</p>"
               "<p>The tool and its documentation: " + _link(tool.get("url") or "https://vibe-wright.com/snowflake-self-check")
               + ". If you would like a second pair of eyes on access, I do a fixed-price access audit: "
               + _link(tool.get("audit_url") or "https://vibe-wright.com/snowflake-access-map") + ".</p></footer>")
    out.append("</main></body></html>")
    return "".join(out)


def render_file(findings_path: str, out_path: str) -> None:
    with open(findings_path, encoding="utf-8") as fh:
        doc = json.load(fh)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render(doc))
