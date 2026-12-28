"""Bounded read-only previews for Eden development. See Knowledge/Peek.md."""
import argparse
import base64
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path


def compact(value):
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes>"
    if isinstance(value, (dict, list)):
        return f"<{type(value).__name__} {len(value)}>"
    return json.dumps(value, ensure_ascii=False)


def crop(text, width, focus=0):
    text = text.rstrip("\r\n").replace("\r", r"\r").replace("\n", r"\n")
    if len(text) <= width:
        return text
    start = min(max(0, focus - width // 3), len(text) - width + 1)
    if not start:
        return text[:width-1] + "…"
    if start + width - 1 == len(text):
        return "…" + text[start:]
    return "…" + text[start:start+width-2] + "…"


def page(rows, args):
    # Keep one row of lookahead to distinguish an exact fit from a partial page.
    used = 0
    shown = 0
    for number, (label, text, focus) in enumerate(rows, 1):
        if number < args.start:
            continue
        line = crop(label, 240) + crop(text, args.width, focus)
        if shown >= args.count or used + len(line) + 1 > args.budget - 48:
            print(f"[more: -s {number}]")
            return
        print(line)
        shown += 1
        used += len(line) + 1
    if not shown:
        print("[no rows]" if args.start == 1 else "[end]")


def rg_bytes(field):
    if "text" in field:
        return field["text"].encode("utf-8")
    return base64.b64decode(field["bytes"])


def find(args):
    exe = shutil.which("rg")
    if not exe:
        raise ValueError("rg is not on PATH")
    command = [exe, "--no-config", "--json", "--sort", "path"]
    if args.fixed:
        command.append("--fixed-strings")
    for glob in args.glob:
        command.extend(["-g", glob])
    command.extend(["--", args.pattern, *args.paths])
    # A partial page deliberately ends the search. Do not retain the remaining output.
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        try:
            for raw in process.stdout:
                event = json.loads(raw)
                if event["type"] != "match":
                    continue
                data = event["data"]
                path = rg_bytes(data["path"]).decode("utf-8", "replace")
                line = rg_bytes(data["lines"])
                offset = data["submatches"][0]["start"]
                column = len(line[:offset].decode("utf-8", "replace"))
                label = f"{path}:{data['line_number']}:{column+1} "
                yield label, line.decode("utf-8", "replace"), column
            if process.wait() not in (0, 1):
                raise ValueError("rg search failed")
        finally:
            if process.poll() is None:
                process.terminate()


def lines(args):
    def numbered(stream):
        for i, line in enumerate(stream, 1):
            yield f"{i} ", line, args.column - 1

    if args.path == "-":
        yield from numbered(sys.stdin)
    else:
        with open(args.path, encoding="utf-8-sig", errors="replace") as stream:
            yield from numbered(stream)


def fields(args):
    with open(args.path, encoding="utf-8-sig") as stream:
        obj = json.load(stream)
    for key in args.keys:
        obj = obj[int(key)] if isinstance(obj, list) else obj[key]
    if isinstance(obj, (dict, list)):
        for key, value in (obj.items() if isinstance(obj, dict) else enumerate(obj)):
            yield f"{compact(key)} ", compact(value), 0
    else:
        yield "", compact(obj), 0


def authorize(action, first, second, database, source):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second.lower() not in ("load_extension", "writefile", "readfile"):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and first.lower() in ("table_info", "table_xinfo", "index_list", "index_info"):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def query(args):
    uri = Path(args.path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.set_authorizer(authorize)
        cursor = db.execute(args.statement)
        columns = [item[0] for item in cursor.description]
        for row in cursor:
            yield "", " ".join(f"{key}={compact(value)}" for key, value in zip(columns, row)), 0


def positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(required=True)
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("-s", "--start", type=positive, default=1, help="first result or line (1-based)")
    options.add_argument("-n", "--count", type=positive, default=12)
    options.add_argument("-w", "--width", type=positive, default=160)
    options.add_argument("-b", "--budget", type=positive, default=2400, help="total characters")
    search = commands.add_parser("find", parents=[options], help="search with ripgrep")
    search.add_argument("pattern")
    search.add_argument("paths", nargs="+")
    search.add_argument("-g", "--glob", action="append", default=[])
    search.add_argument("-F", "--fixed", action="store_true")
    search.set_defaults(reader=find)
    read = commands.add_parser("read", parents=[options], help="read file or - for stdin")
    read.add_argument("path")
    read.add_argument("-c", "--column", type=positive, default=1, help="show around this column")
    read.set_defaults(reader=lines)
    tree = commands.add_parser("json", parents=[options], help="preview a JSON subtree")
    tree.add_argument("path")
    tree.add_argument("keys", nargs="*")
    tree.set_defaults(reader=fields)
    sql = commands.add_parser("sql", parents=[options], help="read-only SQLite SELECT")
    sql.add_argument("path")
    sql.add_argument("statement")
    sql.set_defaults(reader=query)
    args = cli.parse_args(argv)
    if args.width + 300 > args.budget:
        cli.error("budget must allow width + 300 for labels and pagination")
    with closing(args.reader(args)) as rows:
        page(rows, args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, ValueError, LookupError, TypeError) as error:
        sys.exit(crop(f"{type(error).__name__}: {error}", 300))
