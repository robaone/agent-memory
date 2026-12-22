import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from db_init import CONFIG_PATH_ENV_VAR, DEFAULT_CONFIG_PATH, get_connection
from remote_api import post_json, resolve_api_url

_DISALLOWED_KEYWORDS = {
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "replace",
    "attach",
    "detach",
    "pragma",
    "vacuum",
    "reindex",
}


def validate_select_only(sql: str) -> None:
    stripped = sql.strip()
    if not stripped:
        raise ValueError("sql must be a non-empty string.")

    tokens: List[str] = []
    current: List[str] = []
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False
    seen_semicolon = False

    def flush_token() -> None:
        nonlocal current
        if current:
            tokens.append("".join(current).lower())
            current = []

    i = 0
    while i < len(stripped):
        ch = stripped[i]
        nxt = stripped[i + 1] if i + 1 < len(stripped) else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if not in_single and not in_double:
            if ch == "-" and nxt == "-":
                flush_token()
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                flush_token()
                in_block_comment = True
                i += 2
                continue

        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        # Not in a string/comment at this point.
        if seen_semicolon:
            if ch.isspace():
                i += 1
                continue
            # Allow trailing comments after the semicolon.
            if ch == "-" and nxt == "-":
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            raise ValueError("Only a single SQL statement is allowed.")

        if ch == "'":
            flush_token()
            in_single = True
            i += 1
            continue

        if ch == '"':
            flush_token()
            in_double = True
            i += 1
            continue

        if ch == ";":
            flush_token()
            seen_semicolon = True
            i += 1
            continue

        if ch.isalnum() or ch == "_":
            current.append(ch)
        else:
            flush_token()

        i += 1

    flush_token()

    if in_single or in_double or in_block_comment:
        raise ValueError("sql must not contain unterminated strings or comments.")

    first_word = tokens[0] if tokens else ""
    if first_word not in {"select", "with"}:
        raise ValueError(
            f"Only SELECT (or WITH ... SELECT) statements are allowed, got statement starting with '{first_word}'."
        )

    disallowed = sorted(_DISALLOWED_KEYWORDS.intersection(tokens))
    if disallowed:
        raise ValueError(f"Statement must not contain disallowed keyword: '{disallowed[0]}'.")


DEFAULT_ROW_LIMIT = 100


def query_database(
    sql: str,
    params: Optional[List[Any]] = None,
    limit: int = DEFAULT_ROW_LIMIT,
    config_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    validate_select_only(sql)

    if params is None:
        params = []
    if not isinstance(params, list):
        raise ValueError("params must be a JSON array (Python list) used positionally with '?' placeholders.")

    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit must be a positive integer.")

    body = sql.strip()
    if body.endswith(";"):
        body = body[:-1]
    wrapped_sql = f"SELECT * FROM ({body}) LIMIT ?"
    exec_params = params + [limit]

    with get_connection(read_only=True, config_path=config_path) as conn:
        try:
            rows = conn.execute(wrapped_sql, exec_params).fetchall()
        except sqlite3.Error as err:
            raise ValueError(f"Query failed: {err}") from err

    return {
        "count": len(rows),
        "rows": [dict(row) for row in rows],
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a read-only SQL query against assistant memory.")
    parser.add_argument(
        "--sql",
        dest="sql",
        required=True,
        help="A single read-only SQL statement (SELECT or WITH ... SELECT).",
    )
    parser.add_argument(
        "--params",
        dest="params_json",
        default="[]",
        help='Optional JSON array of bind parameters, for example ["expense"].',
    )
    parser.add_argument(
        "--limit",
        dest="limit",
        type=int,
        default=DEFAULT_ROW_LIMIT,
        help=f"Maximum number of rows to return. Defaults to {DEFAULT_ROW_LIMIT}.",
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        help=(
            "Path to config JSON. Optional. If omitted, reads from env var "
            f"{CONFIG_PATH_ENV_VAR}, then defaults to {DEFAULT_CONFIG_PATH}."
        ),
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    params = json.loads(args.params_json)
    if not isinstance(params, list):
        raise ValueError("params must be a JSON array.")
    api_url = resolve_api_url(args.config_path)
    if api_url:
        result = post_json(api_url, "/sql", {"sql": args.sql, "params": params, "limit": args.limit})
        print(json.dumps(result, indent=2))
        return
    result = query_database(sql=args.sql, params=params, limit=args.limit, config_path=args.config_path)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
