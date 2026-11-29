"""Interfaz de línea de comandos para descubrimiento y corpus."""
import argparse
import json

from .bdns import BDNSClient
from .eu import EUClient
from .discovery import DiscoveryService
from .services import AcquisitionService
from .corpus import CorpusIndex
from .processing import DocumentProcessingService
from .sedia_reconciliation import reconcile_sedia
from .rag import ChunkingConfig, RAGChunkService, RAGIndex, build_catalog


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
        cmd.add_argument('--plan-out')
        cmd.add_argument('--directory', default='corpus')
        cmd.add_argument('--dry-run', action='store_true')
        if name == 'acquire':
            cmd.add_argument('--zip', action='store_true', help='solicita además el ZIP BDNS; requiere VPD')
            cmd.add_argument('--ficha-pdf', action='store_true',
                             help='solicita la ficha PDF BDNS; requiere VPD')
            cmd.add_argument('--plan', help='plan previamente guardado; obligatorio para --resume')
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument('--resume', action='store_true', help='reanuda una ejecución incompleta del mismo plan')
            mode.add_argument('--refresh', action='store_true', help='consulta de nuevo la fuente y crea otra captura')
    process = sub.add_parser('process', help='genera representaciones derivadas de capturas locales')
    process.add_argument('--source', choices=['bdns', 'sedia'], required=True)
    process.add_argument('--id', dest='identifiers', action='append', required=True)
    process.add_argument('--capture-id', help='procesa una captura concreta; por defecto usa la más reciente')
    process.add_argument('--directory', default='corpus')
    corpus = sub.add_parser('corpus').add_subparsers(dest='corpus_command', required=True)
    status = corpus.add_parser('status'); status.add_argument('--directory', default='corpus'); status.add_argument('--pending', action='store_true')
    inspect = corpus.add_parser('inspect'); inspect.add_argument('identifier'); inspect.add_argument('--source', choices=['bdns','sedia'], default='bdns'); inspect.add_argument('--directory', default='corpus')
    exp = corpus.add_parser('export'); exp.add_argument('--directory', default='corpus'); exp.add_argument('--output', required=True); exp.add_argument('--portable', action='store_true', help='copia también los objetos verificados')
    reconcile = corpus.add_parser('reconcile', help='reconstruye localmente procedencia y normalización SEDIA')
    reconcile.add_argument('--source', choices=['sedia'], required=True)
    reconcile.add_argument('--id', dest='identifiers', action='append')
    reconcile.add_argument('--capture-id')
    reconcile.add_argument('--directory', default='corpus')
    rag = sub.add_parser('rag', help='construye e inspecciona el catálogo documental RAG')
    rag_commands = rag.add_subparsers(dest='rag_command', required=True)
    rag_build = rag_commands.add_parser('build', help='sincroniza el catálogo RAG desde el corpus local')
    rag_build.add_argument('--directory', default='corpus')
    rag_build.add_argument('--source', choices=['bdns', 'sedia'])
    rag_build.add_argument('--id', dest='identifiers', action='append')
    rag_build.add_argument('--capture-id')
    rag_build.add_argument('--rebuild', action='store_true',
                           help='descarta los datos derivados del índice RAG y lo reconstruye')
    rag_status = rag_commands.add_parser('status', help='muestra el estado del catálogo RAG')
    rag_status.add_argument('--directory', default='corpus')
    rag_chunk = rag_commands.add_parser('chunk', help='genera chunks estructurales de documentos catalogados')
    rag_chunk.add_argument('--directory', default='corpus')
    rag_chunk.add_argument('--source', choices=['bdns', 'sedia'])
    rag_chunk.add_argument('--id', dest='identifiers', action='append')
    rag_chunk.add_argument('--target-tokens', type=int, default=400)
    rag_chunk.add_argument('--max-tokens', type=int, default=800)
    rag_chunk.add_argument('--overlap-tokens', type=int, default=50)
    rag_inspect = rag_commands.add_parser('inspect', help='muestra chunks y procedencia en JSON')
    rag_inspect.add_argument('--directory', default='corpus')
    rag_inspect.add_argument('--source', choices=['bdns', 'sedia'])
    rag_inspect.add_argument('--id', dest='identifiers', action='append')
    rag_inspect.add_argument('--limit', type=int, default=20)
    args = parser.parse_args(argv)
    source = getattr(args, 'source', 'bdns')
    client_type = BDNSClient if source == 'bdns' else EUClient
    if args.command == 'acquire' and args.source == 'sedia' and (args.zip or args.ficha_pdf):
        parser.error('--zip y --ficha-pdf son opciones exclusivas de BDNS')
    if (args.command == 'acquire' and (args.zip or args.ficha_pdf) and not args.plan
            and (not isinstance(args.vpd, str) or not args.vpd.strip())):
        parser.error('--zip y --ficha-pdf requieren --vpd cuando no se usa un plan')
    if args.command == 'process':
        outcome = DocumentProcessingService(args.directory).process(
            args.source, args.identifiers, capture_id=args.capture_id)
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        return 0 if outcome['status'] == 'completed' else 1
    if args.command == 'corpus':
        if args.corpus_command == 'reconcile':
            captures = []
            if args.identifiers:
                for identifier in args.identifiers:
                    captures.extend(reconcile_sedia(args.directory, source_id=identifier,
                                                    capture_id=args.capture_id)['captures'])
            else:
                captures = reconcile_sedia(args.directory, capture_id=args.capture_id)['captures']
            result = {'status': 'completed' if captures and all(item['status'] == 'complete' for item in captures) else 'partial',
                      'captures': captures}
            print(json.dumps(result, ensure_ascii=False, indent=2)); return 0 if result['status'] == 'completed' else 1
        index = CorpusIndex(args.directory)
        if args.corpus_command == 'status':
            result = {'counts': index.status(), 'states': index.status_summary(),
                      'pending_documents': index.pending_documents() if args.pending else None}
        elif args.corpus_command == 'inspect':
            result = index.inspect(args.source, args.identifier)
        else:
            result = index.export(args.output, portable=args.portable)
        print(json.dumps(result, ensure_ascii=False, indent=2)); return 0
    if args.command == 'rag':
        if args.rag_command == 'build':
            result = build_catalog(args.directory, source=args.source,
                                   identifiers=args.identifiers, capture_id=args.capture_id,
                                   rebuild=args.rebuild)
        elif args.rag_command == 'chunk':
            if args.target_tokens < 1 or args.max_tokens < args.target_tokens:
                parser.error('se requiere 1 <= --target-tokens <= --max-tokens')
            try:
                config = ChunkingConfig(args.target_tokens, args.max_tokens, args.overlap_tokens)
            except ValueError as exc:
                parser.error(str(exc))
            result = RAGChunkService(args.directory, config=config).build(
                source=args.source, identifiers=args.identifiers)
        elif args.rag_command == 'inspect':
            if args.limit < 1:
                parser.error('--limit debe ser mayor que cero')
            result = RAGChunkService(args.directory).inspect(source=args.source,
                identifiers=args.identifiers, limit=args.limit)
        else:
            result = RAGIndex(args.directory).status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'acquire' and args.plan:
        if args.latest is not None or args.identifiers:
            parser.error('--plan no se puede combinar con --latest o --id')
        plan = DiscoveryService.load_plan(args.plan)
        if plan.source != args.source:
            parser.error('--source no coincide con la fuente del plan')
        planned_vpd = plan.parameters.get('vpd')
        if args.vpd and planned_vpd not in (None, '') and args.vpd != planned_vpd:
            parser.error('--vpd no coincide con el parámetro conservado en el plan')
        if args.vpd and planned_vpd in (None, ''):
            plan.parameters['vpd'] = args.vpd
    else:
        if args.command == 'acquire' and args.resume:
            parser.error('--resume requiere un plan guardado con --plan; no repite el descubrimiento')
        if args.command == 'acquire' and not args.dry_run and not args.latest and not args.identifiers:
            parser.error('acquire requiere --plan, --latest o --id')
        with client_type() as client:
            plan = DiscoveryService({args.source: client}).discover(args.source, latest=args.latest,
                    identifiers=args.identifiers, max_calls=args.max_calls, vpd=args.vpd)
    required_vpd = plan.parameters.get('vpd')
    if (args.command == 'acquire' and (args.zip or args.ficha_pdf)
            and (not isinstance(required_vpd, str) or not required_vpd.strip())):
        parser.error('--zip y --ficha-pdf requieren --vpd o un plan que conserve vpd')
    if args.plan_out:
        plan.save(args.plan_out)
    print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
    if args.command == 'acquire' and not args.dry_run:
        with client_type() as client:
            outcome = AcquisitionService({args.source: client}, args.directory).acquire_plan(
                plan, mode='resume' if args.resume else 'refresh', download_zip=args.zip,
                download_ficha_pdf=args.ficha_pdf)
        print(json.dumps({'run_id': outcome['run_id'], 'status': outcome['status'],
                          'mode': outcome['mode'], 'resumed': outcome['resumed']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
