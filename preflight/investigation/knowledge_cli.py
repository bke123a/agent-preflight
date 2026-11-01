"""Import, inspect, search or evaluate incident evidence in the configured database."""

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

from preflight.database import connect
from preflight.investigation.documents import available_time, parse_document
from preflight.investigation.evaluation import MODES, EvaluationCase, evaluate
from preflight.investigation.memory import IncidentMemory


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_subparsers(dest="action", required=True)
    ingest = actions.add_parser("import", help="Import one or more Markdown reports")
    ingest.add_argument("files", metavar="FILE", nargs="+")
    show = actions.add_parser("show", help="Show the exact stored Markdown revision")
    show.add_argument("source")
    show.add_argument("version")
    search = actions.add_parser("search", help="Search incident evidence with a historical cutoff")
    search.add_argument("service")
    search.add_argument("signals", nargs="*")
    search.add_argument("--query", default="")
    search.add_argument("--dependency", action="append", default=[])
    search.add_argument("--as-of", type=available_time)
    search.add_argument("--mode", choices=MODES, default="hybrid")
    search.add_argument("--top-k", type=int, default=3)
    measure = actions.add_parser("evaluate", help="Compare retrieval modes against labeled cases")
    measure.add_argument("file", type=Path)
    measure.add_argument("--top-k", type=int, default=3)
    return cli


def main() -> None:
    cli = parser()
    args = cli.parse_args()
    url = os.getenv("PREFLIGHT_KNOWLEDGE_URL")
    if not url:
        cli.error("Set PREFLIGHT_KNOWLEDGE_URL to the pgvector database URL")
    sessions = connect(url)
    memory = IncidentMemory(sessions)
    try:
        memory.setup(seed=False)
        if args.action == "import":
            if args.files.count("-") > 1:
                raise ValueError("Specify stdin at most once")
            documents = [
                parse_document(sys.stdin.read() if path == "-" else Path(path).read_text("utf-8"))
                for path in args.files
            ]
            result = {"imported": memory.import_documents(documents), "received": len(documents)}
        elif args.action == "show":
            content = memory.get(args.source, args.version)
            if content is None:
                raise ValueError("Incident revision not found")
            print(content, end="")
            return
        elif args.action == "search":
            result = memory.find(
                args.service,
                args.signals,
                as_of=args.as_of,
                query=args.query,
                dependencies=args.dependency,
                mode=args.mode,
                top_k=args.top_k,
            )
        else:
            payload = yaml.safe_load(args.file.read_text("utf-8"))
            cases = [EvaluationCase.model_validate(item) for item in payload]
            result = evaluate(memory, cases, args.top_k)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, yaml.YAMLError) as error:
        cli.exit(1, f"{error}\n")
    finally:
        sessions.kw["bind"].dispose()


if __name__ == "__main__":
    main()
