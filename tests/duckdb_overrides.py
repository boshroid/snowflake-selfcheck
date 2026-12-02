"""DuckDB replacements for Snowflake fragments that sqlglot cannot transpile.

A check wraps such a fragment like this:

    --<duckdb: name>
    ...Snowflake SQL...
    --</duckdb>

The fragment must be one complete query (for example a whole CTE body). The harness swaps it for
a placeholder before transpiling and puts OVERRIDES["name"] in its place afterwards, so the text
here is raw DuckDB SQL and is never rewritten. Every entry MUST also be covered by live_parity.py,
which runs the untouched Snowflake fragment on a real account with the fixture rows inlined.

access_history_objects
    Used by ST_UNUSED_TABLES and AC_UNUSED_PRIVILEGES. The Snowflake fragment flattens the three
    object arrays of ACCESS_HISTORY (LATERAL FLATTEN over BASE_OBJECTS_ACCESSED,
    DIRECT_OBJECTS_ACCESSED and OBJECTS_MODIFIED) and returns OBJECT_ID and OBJECT_NAME. sqlglot
    30 writes that as "FROM ah,  CROSS JOIN UNNEST(INPUT => ...)", which DuckDB cannot parse, and
    the fixture holds the arrays as JSON text anyway. The DuckDB text reads the same CTE (`ah`)
    with json_each. A non-numeric objectId becomes NULL on both engines.
"""
from __future__ import annotations

_FLATTEN_ONE = """SELECT TRY_CAST(f.value ->> '$.objectId' AS BIGINT) AS OBJECT_ID, f.value ->> '$.objectName' AS OBJECT_NAME
FROM ah, json_each(CAST(ah.{column} AS JSON)) AS f"""

OVERRIDES: dict[str, str] = {
    "access_history_objects": "\nUNION ALL\n".join(
        _FLATTEN_ONE.format(column=c) for c in ("BASE_OBJECTS_ACCESSED", "DIRECT_OBJECTS_ACCESSED", "OBJECTS_MODIFIED")),
}
