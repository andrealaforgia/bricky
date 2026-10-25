import argparse
import os
import sys

DEFAULT_DB = os.environ.get("BRICKY_DB", "data/bricky.db")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="bricky")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="load Rebrickable CSV dumps into the database")
    imp.add_argument("directory")
    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    from bricky import store

    if args.command == "import":
        conn = store.connect(DEFAULT_DB)
        store.import_rebrickable(conn, args.directory)
        sets = conn.execute("SELECT COUNT(*) FROM sets").fetchone()[0]
        parts = conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0]
        print(f"Imported {sets} sets and {parts} parts into {DEFAULT_DB}")
    else:
        import uvicorn

        from bricky.api import create_app

        conn = store.connect(DEFAULT_DB, check_same_thread=False)
        uvicorn.run(create_app(conn), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    sys.exit(main())
