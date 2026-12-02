"""Dev helper: run every check on the fictional fixture account through DuckDB and write the report.

    python tests/build_fixture_report.py --out fixture-report            (report.html + findings.json)
    python tests/build_fixture_report.py --out fixture-report --kind clean
    python tests/build_fixture_report.py --update-demo                   (also refresh the bundled demo
                                                                         results and sample/sample-report.html)

Needs duckdb and sqlglot on PYTHONPATH. Never connects to Snowflake.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness  # noqa: E402  (also puts src on sys.path)
from vw_selfcheck import cli, report  # noqa: E402

REPO = os.path.dirname(HERE)
DEMO_JSON = os.path.join(REPO, "src", "vw_selfcheck", "demo", "findings.json")
SAMPLE_HTML = os.path.join(REPO, "sample", "sample-report.html")


FICTIONAL_WAREHOUSE_SECONDS = 42.0      # the fixture ran on DuckDB; a real run reports its own figure
FICTIONAL_CHECK_SECONDS = 0.9


def build(kind: str = "demo") -> dict:
    doc, _run, _conn = harness.run_fixture(kind)
    doc["demo"] = True
    doc["run"]["warehouse_seconds"] = FICTIONAL_WAREHOUSE_SECONDS
    for c in doc["coverage"]:                    # DuckDB timings differ from run to run; the bundle must not
        if c.get("seconds") is not None:
            c["seconds"] = FICTIONAL_CHECK_SECONDS
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=os.path.join(REPO, "fixture-report"))
    ap.add_argument("--kind", choices=["demo", "clean"], default="demo")
    ap.add_argument("--update-demo", action="store_true",
                    help="also write src/vw_selfcheck/demo/findings.json and sample/sample-report.html")
    args = ap.parse_args(argv)
    doc = build(args.kind)
    paths = cli.write_outputs(doc, args.out)
    print(f"{len(doc['findings'])} findings; estimated ${doc['totals']['est_usd_month']:,.2f} a month")
    for p in paths.values():
        print("wrote", p)
    if args.update_demo:
        if args.kind != "demo":
            raise SystemExit("--update-demo only makes sense with --kind demo")
        os.makedirs(os.path.dirname(DEMO_JSON), exist_ok=True)
        with open(DEMO_JSON, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.makedirs(os.path.dirname(SAMPLE_HTML), exist_ok=True)
        with open(SAMPLE_HTML, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(report.render(doc))
        print("wrote", DEMO_JSON)
        print("wrote", SAMPLE_HTML)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
