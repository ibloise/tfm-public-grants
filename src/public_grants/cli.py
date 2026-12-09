"""CLI operativa para inicializar, adquirir y comprobar el corpus común."""

from __future__ import annotations

import argparse
import json
import sys

from .application import ApplicationService
from .acquisition.repair import repair_bdns_identifiers


def _progress_writer(*, quiet=False, verbose=False):
    write_state = {"last_event": None}

    def write(event):
        write_state["last_event"] = event
        if quiet:
            return
        stage = event.get("stage", "corpus")
        status = event.get("status", "")
        identifier = (
            event.get("identifier")
            or event.get("object_id")
            or event.get("indexed_document_id")
        )
        text = (
            f"[{event.get('timestamp', '')[:19].replace('T', ' ')}] {stage}: {status}"
        )
        if identifier:
            text += f" · {identifier}"
        if verbose:
            details = {
                k: v
                for k, v in event.items()
                if k not in {"event", "timestamp", "stage", "status"}
            }
            if details:
                text += " · " + json.dumps(details, ensure_ascii=False, default=str)
        else:
            for key in (
                "processed",
                "total",
                "reused",
                "pending",
                "failed",
                "size_bytes",
                "duration_seconds",
                "error",
            ):
                if key in event:
                    text += f" · {key}={event[key]}"
        print(text, file=sys.stderr, flush=True)

    write.state = write_state
    return write


def main(argv=None):
    parser = argparse.ArgumentParser(prog="public-grants")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in (
        "init",
        "acquire",
        "sync",
        "status",
        "check",
        "classify-objects",
        "repair-bdns-identifiers",
    ):
        command = commands.add_parser(name)
        command.add_argument("--config", default="config/application.yaml")
        command.add_argument("--corpus-manifest", default="config/corpus.yaml")
        command.add_argument("--source", choices=("bdns", "sedia"))
        command.add_argument("--id")
        if name in {"acquire", "sync"}:
            command.add_argument("--dry-run", action="store_true")
        if name == "sync":
            command.add_argument(
                "--stage",
                action="append",
                choices=(
                    "process",
                    "chunk",
                    "lexical",
                    "embed",
                    "classify",
                    "grant-index",
                ),
            )
        if name in {"acquire", "sync", "check", "classify-objects"}:
            verbosity = command.add_mutually_exclusive_group()
            verbosity.add_argument(
                "--quiet", action="store_true", help="Suprime el progreso ordinario."
            )
            verbosity.add_argument(
                "--verbose",
                action="store_true",
                help="Muestra detalles diagnósticos de progreso.",
            )
    args = parser.parse_args(argv)
    app = ApplicationService.open(args.config, args.corpus_manifest, initialize=True)
    progress = _progress_writer(
        quiet=getattr(args, "quiet", False), verbose=getattr(args, "verbose", False)
    )
    try:
        if args.command == "init":
            result = {
                "database": str(app.config.database),
                "storage": str(app.config.storage),
                "initialized": True,
            }
        elif args.command == "acquire":
            result = app.acquire(
                source=args.source,
                identifier=args.id,
                dry_run=args.dry_run,
                progress=progress,
            )
        elif args.command == "sync":
            result = app.sync(
                source=args.source,
                identifier=args.id,
                stages=args.stage,
                dry_run=args.dry_run,
                progress=progress,
            )
        elif args.command == "classify-objects":
            result = app.reclassify_objects(
                source=args.source, identifier=args.id, progress=progress
            )
        elif args.command == "repair-bdns-identifiers":
            result = repair_bdns_identifiers(app.sessions)
        elif args.command == "status":
            result = app.status(source=args.source, identifier=args.id)
        else:
            progress({"stage": "check", "status": "started"})
            result = app.check(source=args.source, identifier=args.id)
            progress(
                {
                    "stage": "check",
                    "status": "complete",
                    "issues": len(result.get("issues", [])),
                    "ok": result.get("ok"),
                }
            )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except KeyboardInterrupt:
        event = progress.state.get("last_event") or {}
        last = {
            key: event[key]
            for key in (
                "stage",
                "status",
                "identifier",
                "processed",
                "total",
                "reused",
                "pending",
                "failed",
            )
            if key in event
        }
        result = {
            "status": "interrupted",
            "message": "Operación interrumpida por el usuario.",
            "last_progress": last,
        }
        print(
            json.dumps(result, ensure_ascii=False, indent=2),
            file=sys.stdout,
            flush=True,
        )
        print("Operación interrumpida.", file=sys.stderr, flush=True)
        return 130
    finally:
        app.close()


if __name__ == "__main__":
    raise SystemExit(main())
