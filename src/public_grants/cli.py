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
    evaluation = commands.add_parser("evaluation", help="Caracterización experimental aislada.")
    evaluation.add_argument("--config", default="config/application.yaml")
    evaluation.add_argument("--corpus-manifest", default="config/corpus.yaml")
    evaluation.add_argument("--selection", default="config/evaluation.yaml")
    evaluation_commands = evaluation.add_subparsers(dest="evaluation_command", required=True)
    evaluation_commands.add_parser("prepare")
    run = evaluation_commands.add_parser("run")
    run.add_argument("--model", required=True)
    run.add_argument("--id", action="append")
    run.add_argument("--reasoning-effort", choices=("low", "medium", "high", "xhigh"))
    run.add_argument("--context-mode", choices=("metadata", "rag"), default="metadata")
    run.add_argument("--max-tokens", type=int)
    run.add_argument("--context-window", type=int)
    run.add_argument("--retry-failed", action="store_true")
    run.add_argument("--run-id", default="eval-001")
    run.add_argument("--context-reference", help="JSON de referencia con contextos RAG congelados.")
    state = evaluation_commands.add_parser("status")
    state.add_argument("--model")
    state.add_argument("--experiment-id")
    state.add_argument("--configuration-fingerprint")
    state.add_argument("--run-id")
    state.add_argument("--context-mode", choices=("metadata", "rag"))
    export = evaluation_commands.add_parser("export")
    export.add_argument("--output", required=True)
    export.add_argument("--model")
    export.add_argument("--experiment-id")
    export.add_argument("--configuration-fingerprint")
    export.add_argument("--run-id")
    export.add_argument("--context-mode", choices=("metadata", "rag"))
    export.add_argument("--id", action="append")
    export.add_argument("--allow-incomplete", action="store_true")
    export.add_argument("--review-xlsx")
    export.add_argument("--report-output")
    export.add_argument("--seed", type=int, default=20261212)
    args = parser.parse_args(argv)
    app = ApplicationService.open(args.config, args.corpus_manifest, initialize=True)
    progress = _progress_writer(
        quiet=getattr(args, "quiet", False), verbose=getattr(args, "verbose", False)
    )
    try:
        if args.command == "evaluation":
            from .classification.evaluation import ClassificationEvaluation

            operation = ClassificationEvaluation(app, args.selection)
            if args.evaluation_command == "prepare":
                result = operation.inspect()
            elif args.evaluation_command == "run":
                result = operation.run(model=args.model, grant_ids=args.id, reasoning_effort=args.reasoning_effort, max_tokens=args.max_tokens, context_window=args.context_window, retry_failed=args.retry_failed, run_id=args.run_id, context_mode=args.context_mode, context_reference=args.context_reference)
            elif args.evaluation_command == "status":
                result = operation.status(
                    experiment_id=args.experiment_id,
                    model=args.model,
                    configuration_fingerprint=args.configuration_fingerprint,
                    run_id=args.run_id,
                    context_mode=args.context_mode,
                )
            else:
                result = operation.export(
                    args.output,
                    experiment_id=args.experiment_id,
                    model=args.model,
                    configuration_fingerprint=args.configuration_fingerprint,
                    run_id=args.run_id,
                    context_mode=args.context_mode,
                    identifiers=args.id,
                    strict=not args.allow_incomplete,
                    review_xlsx=args.review_xlsx,
                    report_path=args.report_output,
                    seed=args.seed,
                )
        elif args.command == "init":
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
