"""Interfaz de línea de comandos para descubrimiento y corpus."""
import argparse
import json

from .bdns import BDNSClient
from .discovery import DiscoveryService
from .services import AcquisitionService
from .corpus import CorpusIndex


def main(argv=None):
    parser = argparse.ArgumentParser(prog='public-grants')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('discover', 'acquire'):
        cmd = sub.add_parser(name)
        cmd.add_argument('--source', choices=['bdns', 'sedia'], required=True)
        cmd.add_argument('--latest', type=int)
        cmd.add_argument('--id', dest='identifiers', action='append')
        cmd.add_argument('--max-calls', type=int, default=100)
        cmd.add_argument('--vpd')
        cmd.add_argument('--plan')
        cmd.add_argument('--plan-out')
        cmd.add_argument('--directory', default='corpus')
        cmd.add_argument('--dry-run', action='store_true')
    corpus = sub.add_parser('corpus').add_subparsers(dest='corpus_command', required=True)
    status = corpus.add_parser('status'); status.add_argument('--directory', default='corpus'); status.add_argument('--pending', action='store_true')
    inspect = corpus.add_parser('inspect'); inspect.add_argument('identifier'); inspect.add_argument('--source', choices=['bdns','sedia'], default='bdns'); inspect.add_argument('--directory', default='corpus')
    exp = corpus.add_parser('export'); exp.add_argument('--directory', default='corpus'); exp.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    if args.command == 'corpus':
        index = CorpusIndex(args.directory)
        if args.corpus_command == 'status':
            result = {'counts': index.status(), 'pending_documents': index.pending_documents() if args.pending else None}
        elif args.corpus_command == 'inspect':
            result = index.inspect(args.source, args.identifier)
        else:
            result = index.export(args.output)
        print(json.dumps(result, ensure_ascii=False, indent=2)); return 0
    if args.command == 'acquire' and args.plan:
        plan = DiscoveryService.load_plan(args.plan)
        if plan.source != args.source:
            parser.error('--source no coincide con la fuente del plan')
    else:
        if args.command == 'acquire' and not args.dry_run and not args.latest and not args.identifiers:
            parser.error('acquire requiere --plan, --latest o --id')
        with BDNSClient() as client:
            plan = DiscoveryService({'bdns': client}).discover(args.source, latest=args.latest,
                    identifiers=args.identifiers, max_calls=args.max_calls, vpd=args.vpd)
    if args.command == 'discover' and args.plan_out:
        plan.save(args.plan_out)
    print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
    if args.command == 'acquire' and not args.dry_run:
        with BDNSClient() as client:
            outcome = AcquisitionService({'bdns': client}, args.directory).acquire_plan(plan)
        print(json.dumps({'run_id': outcome['run_id'], 'status': outcome['status']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
