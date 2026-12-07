"""Interfaz de línea de comandos para descubrimiento y corpus."""
import argparse
import json
import time

from .bdns import BDNSClient
from .eu import EUClient
from .discovery import DiscoveryService
from .services import AcquisitionService
from .corpus import CorpusIndex
from .processing import DocumentProcessingService
from .sedia_reconciliation import reconcile_sedia
from .call_context import resolve_call_context, call_context_from_bundle
from .rag import (ChunkingConfig, LexicalConfig, LexicalIndex, LexicalRetriever, RAGChunkService,
                  RAGIndex, RetrievalQuery, RetrievalScope, build_catalog,
                  EmbeddingBuildService, EmbeddingStore, SentenceTransformerProvider,
                  VectorRetriever)
from .rag.hybrid import HybridConfig, HybridRetriever
from .rag.evidence import EvidenceBundle, EvidenceRenderer, EvidenceSelectionConfig, EvidenceSelector
from dataclasses import asdict


def main(argv=None):
    parser = argparse.ArgumentParser(prog='public-grants')
    sub = parser.add_subparsers(dest='command', required=True)
    init_cmd=sub.add_parser('init', help='inicializa la base operativa vacía y el almacén documental')
    init_cmd.add_argument('--config',default='config/application.yaml')
    init_cmd.add_argument('--corpus-manifest',default='config/corpus.yaml')
    init_cmd.add_argument('--database')
    init_cmd.add_argument('--storage')
    # Las operaciones DATA-002 usan la persistencia unificada y nunca los
    # argumentos --directory ni los almacenes históricos de los comandos legados.
    sync_cmd=sub.add_parser('sync',help='completa localmente las etapas pendientes del corpus operativo')
    status_cmd=sub.add_parser('status',help='muestra preparación del catálogo operativo')
    check_cmd=sub.add_parser('check',help='verifica integridad del almacén operativo')
    for cmd in (sync_cmd,status_cmd,check_cmd):
        cmd.add_argument('--config',default='config/application.yaml')
        cmd.add_argument('--corpus-manifest',default='config/corpus.yaml')
        cmd.add_argument('--source',choices=['bdns','sedia'])
        cmd.add_argument('--id')
        if cmd is sync_cmd:
            cmd.add_argument('--stage',action='append',choices=['process','chunk','lexical','embed','classify','grant-index'])
            cmd.add_argument('--dry-run',action='store_true')
    agent_cmd=sub.add_parser('agent',help='consulta persistencia y conversaciones de los agentes operativos')
    agent_cmd.add_argument('agent_command',choices=['status','conversation'])
    agent_cmd.add_argument('--config',default='config/application.yaml')
    agent_cmd.add_argument('--id',dest='conversation_id')
    cmd = sub.add_parser('discover')
    for name in ('discover',):
        cmd = sub.choices[name]
        cmd.add_argument('--source', choices=['bdns', 'sedia'], required=True)
        cmd.add_argument('--latest', type=int)
        cmd.add_argument('--id', dest='identifiers', action='append')
        cmd.add_argument('--max-calls', type=int, default=100)
        cmd.add_argument('--vpd')
        cmd.add_argument('--plan-out')
        cmd.add_argument('--directory', default='corpus')
        cmd.add_argument('--dry-run', action='store_true')
    acquire_cmd=sub.add_parser('acquire',help='adquiere exclusivamente los identificadores seleccionados en corpus.yaml')
    acquire_cmd.add_argument('--config',default='config/application.yaml')
    acquire_cmd.add_argument('--corpus-manifest',default='config/corpus.yaml')
    acquire_cmd.add_argument('--source',choices=['bdns','sedia'])
    acquire_cmd.add_argument('--id',dest='identifiers',action='append')
    acquire_cmd.add_argument('--dry-run',action='store_true')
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
    rag_lexical = rag_commands.add_parser('index-lexical', help='sincroniza el índice léxico SQLite FTS5')
    rag_lexical.add_argument('--directory', default='corpus')
    rag_lexical.add_argument('--rebuild', action='store_true', help='reconstruye solo FTS5 desde chunks vigentes')
    rag_lexical.add_argument('--text-weight', type=float, default=1.0)
    rag_lexical.add_argument('--context-weight', type=float, default=0.5)
    rag_search = rag_commands.add_parser('search', help='recupera chunks mediante BM25 léxico')
    rag_search.add_argument('--directory', default='corpus')
    rag_search.add_argument('--query', required=True)
    rag_search.add_argument('--source', choices=['bdns', 'sedia'])
    rag_search.add_argument('--id', dest='identifiers', action='append')
    rag_search.add_argument('--capture-id', dest='capture_ids', action='append')
    rag_search.add_argument('--document-id', dest='document_ids', action='append')
    rag_search.add_argument('--corpus-document-id', dest='corpus_document_ids', type=int, action='append')
    rag_search.add_argument('--representation-type', dest='representation_types', action='append')
    rag_search.add_argument('--block-type', dest='block_types', action='append')
    rag_search.add_argument('--document-language', dest='document_languages', action='append')
    rag_search.add_argument('--variant-language', dest='variant_languages', action='append')
    rag_search.add_argument('--top-k', type=int, default=10)
    rag_search.add_argument('--max-occurrences', type=int, default=10)
    rag_search.add_argument('--all-provenance', action='store_true')
    rag_search.add_argument('--raw-match', action='store_true', help='habilita explícitamente la sintaxis MATCH de FTS5')
    rag_search.add_argument('--text-weight', type=float, default=1.0)
    rag_search.add_argument('--context-weight', type=float, default=0.5)
    rag_search.add_argument('--retriever', choices=['lexical','vector','hybrid'], default='lexical')
    rag_search.add_argument('--profile')
    rag_search.add_argument('--device', default='cpu')
    rag_search.add_argument('--batch-size', type=int, default=32)
    rag_search.add_argument('--allow-download', action='store_true')
    rag_search.add_argument('--lexical-top-k', type=int, default=30)
    rag_search.add_argument('--vector-top-k', type=int, default=30)
    rag_search.add_argument('--rrf-k', type=int, default=60)
    rag_search.add_argument('--lexical-weight', type=float, default=1.0)
    rag_search.add_argument('--vector-weight', type=float, default=1.0)

    def add_evidence_scope_options(command):
        command.add_argument('--directory', default='corpus')
        command.add_argument('--query', required=True)
        command.add_argument('--source', choices=['bdns', 'sedia'])
        command.add_argument('--id', dest='identifiers', action='append')
        command.add_argument('--capture-id', dest='capture_ids', action='append')
        command.add_argument('--document-id', dest='document_ids', action='append')
        command.add_argument('--corpus-document-id', dest='corpus_document_ids', type=int, action='append')
        command.add_argument('--representation-type', dest='representation_types', action='append')
        command.add_argument('--block-type', dest='block_types', action='append')
        command.add_argument('--document-language', dest='document_languages', action='append')
        command.add_argument('--variant-language', dest='variant_languages', action='append')
        command.add_argument('--retriever', choices=['lexical','vector','hybrid'], default='hybrid')
        command.add_argument('--profile')
        command.add_argument('--device', default='cpu')
        command.add_argument('--batch-size', type=int, default=32)
        command.add_argument('--allow-download', action='store_true')
        command.add_argument('--candidate-top-k', type=int, default=30)
        command.add_argument('--lexical-top-k', type=int, default=30)
        command.add_argument('--vector-top-k', type=int, default=30)
        command.add_argument('--rrf-k', type=int, default=60)
        command.add_argument('--lexical-weight', type=float, default=1.0)
        command.add_argument('--vector-weight', type=float, default=1.0)
        command.add_argument('--text-weight', type=float, default=1.0)
        command.add_argument('--context-weight', type=float, default=0.5)
        command.add_argument('--max-evidence', type=int, default=12)
        command.add_argument('--token-budget', type=int, default=4000)
        command.add_argument('--output')
        command.add_argument('--render', action='store_true')

    rag_evidence = rag_commands.add_parser('evidence', help='recupera y selecciona evidencias sin invocar un LLM')
    add_evidence_scope_options(rag_evidence)
    rag_evidence_inspect = rag_commands.add_parser('evidence-inspect', help='inspecciona un EvidenceBundle JSON')
    rag_evidence_inspect.add_argument('--input', required=True)
    rag_evidence_render = rag_commands.add_parser('evidence-render', help='renderiza un EvidenceBundle JSON')
    rag_evidence_render.add_argument('--input', required=True)
    rag_embed = rag_commands.add_parser('embed', help='genera o reanuda embeddings documentales de un perfil')
    rag_embed.add_argument('--directory', default='corpus')
    rag_embed.add_argument('--model', default='intfloat/multilingual-e5-small')
    rag_embed.add_argument('--revision')
    rag_embed.add_argument('--profile', help='verifica el ID de perfil resultante')
    rag_embed.add_argument('--device', default='cpu')
    rag_embed.add_argument('--batch-size', type=int, default=32)
    rag_embed.add_argument('--allow-download', action='store_true',
                           help='permite carga/descarga explícita desde Hugging Face')
    rag_embed.add_argument('--max-sequence-length', type=int)
    rag_embed.add_argument('--length-policy', choices=['window_mean','reject','truncate'], default='window_mean')
    rag_embed.add_argument('--limit', type=int, help='límite diagnóstico; deja el perfil parcial')
    rag_embed.add_argument('--rebuild', action='store_true', help='regenera solo este perfil')
    rag_embed.add_argument('--manifest-out')
    rag_profiles = rag_commands.add_parser('profiles', help='enumera perfiles de embeddings')
    rag_profiles.add_argument('--directory', default='corpus')
    rag_embedding_status = rag_commands.add_parser('embedding-status', help='diagnostica un perfil vectorial')
    rag_embedding_status.add_argument('--directory', default='corpus')
    rag_embedding_status.add_argument('--profile', required=True)
    extract = sub.add_parser('extract', help='extrae información estructurada desde evidencias RAG')
    extract_commands = extract.add_subparsers(dest='extract_command', required=True)
    fields_cmd = extract_commands.add_parser('fields', help='enumera los campos del catálogo')
    fields_cmd.add_argument('--field')
    inspect_run = extract_commands.add_parser('inspect', help='inspecciona una ejecución persistida')
    inspect_run.add_argument('--run', required=True)
    inspect_run.add_argument('--directory', default='corpus/rag/extraction-runs')
    for command_name in ('run', 'from-evidence'):
        run_cmd = extract_commands.add_parser(command_name, help='prepara o ejecuta una extracción')
        if command_name == 'run':
            run_cmd.add_argument('--directory', default='corpus')
            run_cmd.add_argument('--source', choices=['bdns', 'sedia'], required=True)
            run_cmd.add_argument('--id', required=True)
            run_cmd.add_argument('--capture-id')
            run_cmd.add_argument('--retriever', choices=['lexical', 'vector', 'hybrid'], default='hybrid')
            run_cmd.add_argument('--profile')
            run_cmd.add_argument('--device', choices=['cuda'], default='cuda',
                                 help='dispositivo para recuperación vectorial/híbrida')
        else:
            run_cmd.add_argument('--input', required=True)
        run_cmd.add_argument('--field', action='append')
        run_cmd.add_argument('--group', choices=['financial', 'temporal', 'eligibility'])
        run_cmd.add_argument('--strategy', choices=['fieldwise', 'grouped'], default='fieldwise')
        run_cmd.add_argument('--provider', choices=['ollama', 'codex-cli', 'synthetic'], default='ollama')
        run_cmd.add_argument('--model', default='qwen3.5:9b')
        run_cmd.add_argument('--base-url', default='http://127.0.0.1:11434')
        run_cmd.add_argument('--output-directory', default='corpus/rag/extraction-runs')
        run_cmd.add_argument('--dry-run', action='store_true')
        run_cmd.add_argument('--max-tokens', type=int, default=768)
        run_cmd.add_argument('--context-window', type=int, default=4096)
        run_cmd.add_argument('--temperature', type=float, default=0.0)
        run_cmd.add_argument('--seed', type=int, default=42)
        run_cmd.add_argument('--max-evidence', type=int, default=12)
        run_cmd.add_argument('--evidence-token-budget', type=int, default=4000)
    verify = sub.add_parser('verify', help='verifica extracciones sin modificar sus artefactos')
    verify_commands = verify.add_subparsers(dest='verify_command', required=True)
    verify_run = verify_commands.add_parser('run')
    verify_run.add_argument('--input', required=True, help='directorio de extraction run')
    verify_run.add_argument('--provider', choices=['ollama', 'codex-cli', 'synthetic'], default='ollama')
    verify_run.add_argument('--model', default='qwen3.5:9b')
    verify_run.add_argument('--base-url', default='http://127.0.0.1:11434')
    verify_run.add_argument('--output-directory', default='corpus/rag/verification-runs')
    verify_run.add_argument('--deterministic-only', action='store_true',
                            help='valida y verifica estructura/citas sin ejecutar un LLM')
    verify_inspect = verify_commands.add_parser('inspect')
    verify_inspect.add_argument('--input', required=True)
    consolidate = sub.add_parser('consolidate', help='consolida candidatos de extracción')
    consolidate_commands = consolidate.add_subparsers(dest='consolidate_command', required=True)
    consolidate_run = consolidate_commands.add_parser('run')
    consolidate_run.add_argument('--source', choices=['bdns', 'sedia'], required=True)
    consolidate_run.add_argument('--id', required=True)
    consolidate_run.add_argument('--extraction', action='append', required=True)
    consolidate_run.add_argument('--verification', action='append', default=[])
    consolidate_run.add_argument('--capture-id', action='append')
    consolidate_run.add_argument('--field', action='append')
    consolidate_run.add_argument('--output-directory', default='corpus/rag/consolidated-calls')
    consolidate_inspect = consolidate_commands.add_parser('inspect')
    consolidate_inspect.add_argument('--input', required=True)
    args = parser.parse_args(argv)
    if args.command=='agent':
        from sqlalchemy import func,select
        from .persistence.config import ApplicationConfig
        from .persistence.database import make_engine,session_factory
        from .persistence.models import (ActionExecution,Conversation,EligibilityEvaluation,Evidence,
            Finding,Investigation,Message,ModelInference)
        from .agent004.operational import SQLConversationStore
        config=ApplicationConfig.load(args.config);engine=make_engine(config.database);sessions=session_factory(engine)
        try:
            if args.agent_command=='conversation':
                if not args.conversation_id:parser.error('agent conversation requiere --id.')
                result=SQLConversationStore(sessions).load(args.conversation_id)
            else:
                with sessions() as session:
                    result={'database':config.database,'agents':['AGENT-001','AGENT-002','AGENT-003','AGENT-004'],
                        'counts':{name:session.scalar(select(func.count()).select_from(model)) for name,model in (
                            ('conversations',Conversation),('messages',Message),('investigations',Investigation),
                            ('evidences',Evidence),('findings',Finding),('eligibility_evaluations',EligibilityEvaluation),
                            ('inferences',ModelInference),('actions',ActionExecution))}}
            print(json.dumps(result,ensure_ascii=False,indent=2,default=str));return 0
        finally:engine.dispose()
    if args.command in {'init','acquire','sync','status','check'}:
        from .persistence.config import ApplicationConfig, CorpusManifest
        from .persistence.database import initialize_application, make_engine, session_factory
        from .persistence.pipeline import OperationalPipeline
        config=ApplicationConfig.load(getattr(args,'config','config/application.yaml'))
        manifest=CorpusManifest.load(getattr(args,'corpus_manifest','config/corpus.yaml'))
        if args.command=='init':
            path=initialize_application(args.database or config.database,args.storage or config.storage)
            print(json.dumps({'database':str(path),'storage':args.storage or config.storage,'status':'ready'},ensure_ascii=False))
            return 0
        engine=make_engine(config.database); sessions=session_factory(engine)
        clients={}
        if args.command=='acquire':
            sources=[args.source] if args.source else [name for name,setting in manifest.sources.items() if setting.enabled]
            clients={name:(BDNSClient() if name=='bdns' else EUClient()) for name in sources}
        processor=embedding_provider=classifier=None
        if args.command=='sync' and not args.dry_run:
            requested=set(args.stage or ['process','chunk','lexical','embed','classify','grant-index'])
            if 'embed' in requested or 'grant-index' in requested:
                from .rag.embeddings import SentenceTransformerProvider
                embedding_provider=SentenceTransformerProvider(config.embedding.model,revision=config.embedding.revision,
                    device=config.embedding.device,allow_download=config.embedding.allow_download,
                    max_sequence_length=config.embedding.max_sequence_length,length_policy=config.embedding.length_policy,
                    document_prefix=config.embedding.document_prefix,query_prefix=config.embedding.query_prefix)
            if 'process' in requested:
                class DoclingProcessor:
                    def process(self,path):
                        from docling.datamodel.base_models import InputFormat
                        from docling.datamodel.pipeline_options import PdfPipelineOptions
                        from docling.document_converter import DocumentConverter, PdfFormatOption, WordFormatOption
                        opts=config.processing.options;pdf=PdfPipelineOptions();pdf.do_ocr=bool(opts.get('pdf',{}).get('do_ocr',False))
                        converter=DocumentConverter(allowed_formats=[InputFormat.PDF,InputFormat.DOCX],format_options={
                            InputFormat.PDF:PdfFormatOption(pipeline_options=pdf),InputFormat.DOCX:WordFormatOption()})
                        converted=converter.convert(str(path)); document=converted.document
                        return {'document_json':document.export_to_dict(),'markdown':document.export_to_markdown(),
                                'language':None,'version':config.processing.version}
                processor=DoclingProcessor()
            if 'classify' in requested:
                from .llm import OllamaProvider
                from .agent001.classification import classify_context
                class Classifier:
                    def __init__(self): self.provider=OllamaProvider()
                    def classify(self,context,model):
                        result=classify_context(context,model,self.provider,
                            max_tokens=config.inference.per_role.get('classification',{}).get('max_output_tokens',1200),
                            context_window=config.inference.per_role.get('classification',{}).get('context_tokens',config.inference.context_tokens))
                        if result.get('status')!='completed':raise ValueError(f"Caracterización no completada: {result.get('error')}")
                        return {'result':result['characterization'],'model':model,'prompt_version':'agent-001-v2',
                            'input_tokens':result.get('input_tokens'),'output_tokens':result.get('output_tokens'),
                            'latency_ms':result.get('latency_ms'),'effective_model':result.get('effective_model'),
                            'preflight':result.get('preflight')}
                classifier=Classifier()
        pipeline=OperationalPipeline(config,manifest,sessions,clients=clients,processor=processor,
                                     embedding_provider=embedding_provider,classifier=classifier)
        source=getattr(args,'source',None); identifier=getattr(args,'id',None)
        identifiers=getattr(args,'identifiers',None)
        try:
            if args.command=='acquire': result=pipeline.acquire(source=source,identifier=identifier,identifiers=identifiers,dry_run=args.dry_run)
            elif args.command=='sync': result=pipeline.sync(source=source,identifier=identifier,stages=args.stage,dry_run=args.dry_run)
            elif args.command=='status': result=pipeline.status(source=source,identifier=identifier)
            else: result=pipeline.check(source=source,identifier=identifier)
            print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
            return 0 if not isinstance(result,dict) or result.get('ok',True) else 1
        finally:
            for client in clients.values():client.close()
            engine.dispose()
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
    if args.command == 'extract':
        from .extraction import (ExtractionTask, build_prompt, group_fields, load_field_catalog,
                                 run_from_evidence)
        from .llm import CodexCLIProvider, OllamaProvider, SyntheticProvider
        catalog = load_field_catalog()
        if args.extract_command == 'fields':
            selected = [catalog[args.field]] if args.field else catalog.values()
            print(json.dumps({'schema_version': 'grant-field-catalog-v2',
                              'fields': [item.model_dump() for item in selected]}, ensure_ascii=False, indent=2))
            return 0
        if args.extract_command == 'inspect':
            try:
                run_path = __import__('pathlib').Path(args.directory) / args.run
                manifest = json.loads((run_path / 'manifest.json').read_text(encoding='utf-8'))
                task = json.loads((run_path / 'task.json').read_text(encoding='utf-8'))
                outputs = []
                for index, call in enumerate(manifest.get('calls', []), 1):
                    prefix = f'{index:02}'
                    item = dict(call)
                    item['prompt'] = json.loads((run_path / f'prompt-{prefix}.json').read_text(encoding='utf-8'))
                    item['provider'] = json.loads((run_path / f'raw-response-{prefix}.json').read_text(encoding='utf-8'))
                    item['validation'] = json.loads((run_path / f'validation-{prefix}.json').read_text(encoding='utf-8'))
                    item['result'] = json.loads((run_path / f'result-{prefix}.json').read_text(encoding='utf-8'))
                    outputs.append(item)
                print(json.dumps({'manifest': manifest, 'task': task, 'outputs': outputs},
                                 ensure_ascii=False, indent=2))
                return 0
            except (OSError, ValueError) as exc:
                parser.error(f'No se puede inspeccionar la ejecución: {exc}')
        try:
            requested = list(args.field or [])
            groups = {'financial': ['total_budget', 'topic_budget', 'min_grant', 'max_grant', 'expected_grants', 'funding_model'],
                      'temporal': ['project_duration'],
                      'eligibility': ['eligible_countries', 'eligible_entity_types', 'entity_size_requirements']}
            if args.group:
                requested.extend(item for item in groups[args.group] if item not in requested)
            if not requested:
                parser.error('indica --field o --group')
            unknown = set(requested) - set(catalog)
            if unknown:
                parser.error(f'Campos desconocidos: {sorted(unknown)}')
            if args.extract_command == 'from-evidence':
                bundles = [EvidenceBundle.load(args.input)]
                scope = bundles[0].data.get('query', {}).get('scope', {})
                call = (scope.get('calls') or [[None, None]])[0]
                source, call_id = call[0], call[1]
                capture_id = (scope.get('capture_ids') or [None])[0]
                shared_bundle_fingerprint = bundles[0].data['identity']['content_fingerprint']
                call_context=call_context_from_bundle(bundles[0])
                bundle_assignments = {}
            else:
                source, call_id, capture_id = args.source, args.id, args.capture_id
                call_context=resolve_call_context(args.directory,source,call_id)
                query_map = {name: catalog[name].queries for name in requested}
                bundles = []
                if args.retriever != 'lexical' and not args.profile:
                    parser.error(f'--retriever {args.retriever} requiere --profile vigente')
                scope = RetrievalScope(calls=((source, call_id),), capture_ids=(capture_id,) if capture_id else ())
                # Cada unidad fieldwise recupera con su consulta propia; agrupado usa una consulta explícita
                # de unión fijada por el catálogo, sin planificación generativa.
                retrieval_groups = group_fields(requested) if args.strategy == 'grouped' else [[name] for name in requested]
                bundle_assignments = {}
                shared_bundle_fingerprint = None
                for names in retrieval_groups:
                    query_text = ' '.join(dict.fromkeys(q for name in names for q in catalog[name].queries))
                    query = RetrievalQuery(query_text, scope, top_k=30,call_context=call_context)
                    if args.retriever == 'lexical':
                        retriever = LexicalRetriever(args.directory)
                    else:
                        store = EmbeddingStore(args.directory); profile = store.profile(args.profile)
                        if not profile:
                            parser.error(f'No existe el perfil {args.profile}')
                        semantic = json.loads(profile['semantic_config_json']); operational = json.loads(profile['operational_config_json'])
                        provider = SentenceTransformerProvider(operational.get('model_location') or profile['model'],
                            revision=profile['effective_revision'], device=args.device, allow_download=False,
                            max_sequence_length=semantic.get('max_sequence_length'),
                            length_policy=semantic.get('length_policy', 'window_mean'),
                            document_prefix=semantic.get('document_prefix', ''), query_prefix=semantic.get('query_prefix', ''),
                            input_policy=semantic.get('input_policy', 'chunk-context-v1'))
                        vector = VectorRetriever(args.directory, args.profile, provider)
                        if args.retriever == 'vector':
                            retriever = vector
                        else:
                            retriever = HybridRetriever(LexicalRetriever(args.directory), vector,
                                config=HybridConfig(top_k=30, lexical_top_k=30, vector_top_k=30))
                    retrieved = retriever.retrieve(query)
                    rag_index = RAGIndex(args.directory)
                    with rag_index.connect() as db:
                        cat = db.execute("SELECT value FROM rag_meta WHERE key='catalog_generation'").fetchone()
                        chunks = db.execute("SELECT value FROM rag_meta WHERE key='chunk_generation'").fetchone()
                    limitations = rag_index.limitations_for_scope(scope,
                        document_ids={hit.document_id for hit in retrieved.hits})
                    bundles.append(EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=args.max_evidence,
                        token_budget=args.evidence_token_budget)).select(
                        retrieved, catalog_generation=int(cat['value']) if cat else 0,
                        chunk_generation=int(chunks['value']) if chunks else 0,
                        snapshots=(capture_id,) if capture_id else (), limitations=limitations))
                    bundle_assignments['|'.join(names)] = bundles[-1].data['identity']['content_fingerprint']
                    if args.retriever != 'lexical':
                        del retriever, vector, provider, store
                        import torch
                        if torch.cuda.is_available():
                            torch.cuda.empty_cache()
            task = ExtractionTask(source=source, call_id=call_id, capture_id=capture_id, fields=requested,
                call_context=call_context.to_dict() if call_context else None,
                strategy=args.strategy, retriever='prebuilt' if args.extract_command == 'from-evidence' else args.retriever,
                queries=query_map if args.extract_command == 'run' else {}, model=args.model,
                temperature=args.temperature, seed=args.seed, max_tokens=args.max_tokens,
                context_window=args.context_window,
                provider_options={'think': False},
                evidence_mode='prebuilt_snapshot' if args.extract_command == 'from-evidence' else 'retrieved',
                bundle_fingerprints=[b.data['identity']['content_fingerprint'] for b in bundles],
                bundle_assignments=bundle_assignments,
                shared_bundle_fingerprint=shared_bundle_fingerprint)
            if args.dry_run:
                group_bundle = ({key: next(b for b in bundles
                    if b.data['identity']['content_fingerprint'] == fingerprint)
                    for key, fingerprint in bundle_assignments.items()} if bundle_assignments else
                    {('|'.join(group)): bundles[0] for group in
                     (group_fields(requested) if args.strategy == 'grouped' else [[name] for name in requested])})
                output = {'task': task.model_dump(mode='json'), 'bundles': [b.to_dict() for b in bundles],
                          'prompts': [build_prompt([catalog[field_name] for field_name in group],
                            group_bundle['|'.join(group)], strategy=args.strategy)
                            for group in (group_fields(requested) if args.strategy == 'grouped' else [[name] for name in requested])],
                          'model_requested': args.model, 'inference': 'not_executed'}
                print(json.dumps(output, ensure_ascii=False, indent=2)); return 0
            provider = (OllamaProvider(args.base_url) if args.provider == 'ollama' else
                        CodexCLIProvider(model=args.model) if args.provider == 'codex-cli' else
                        SyntheticProvider('{}'))
            result = run_from_evidence(task, bundles, provider,
                persist_dir=args.output_directory)
            print(json.dumps(result, ensure_ascii=False, indent=2)); return 0 if result['status'] == 'completed' else 1
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            parser.error(str(exc))
    if args.command == 'verify':
        from pathlib import Path
        if args.verify_command == 'inspect':
            target = Path(args.input)
            if target.is_dir():
                document = {'manifest': json.loads((target / 'manifest.json').read_text(encoding='utf-8')),
                    'results': [json.loads(path.read_text(encoding='utf-8'))
                                for path in sorted(target.glob('field-*.json'))]}
                deterministic = target / 'deterministic.json'
                if deterministic.exists():
                    document['deterministic'] = json.loads(deterministic.read_text(encoding='utf-8'))
                print(json.dumps(document, ensure_ascii=False, indent=2)); return 0
            print(target.read_text(encoding='utf-8')); return 0
        from .verification import DeterministicVerifier, SemanticVerifier, run_semantic_verification
        from .llm import CodexCLIProvider, OllamaProvider, SyntheticProvider
        root = Path(args.input)
        try:
            manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
            task = json.loads((root / 'task.json').read_text(encoding='utf-8'))
            fields = []
            global_issues = []
            bundle_map = {}
            calls = list(manifest.get('calls', []))
            if not calls:
                for path in sorted(root.glob('manifest-output-*.json')):
                    calls.append(json.loads(path.read_text(encoding='utf-8')))
            for index, call in enumerate(calls, 1):
                bundle_path = root / call['bundle_file']
                bundle = EvidenceBundle.load(bundle_path)
                bundle_map[call['bundle_fingerprint']] = bundle
                validation = json.loads((root / f"validation-{index:02}.json").read_text(encoding='utf-8'))
                fake_extraction = {'run_id': manifest['run_id'], 'outputs': [
                    {'validation': validation, 'bundle_fingerprint': call['bundle_fingerprint'],
                     'provider': json.loads((root / f"raw-response-{index:02}.json").read_text(encoding='utf-8')),
                     'fields': call.get('fields', [])}]}
                checked = DeterministicVerifier().verify(fake_extraction, bundle, task)
                global_issues.extend(checked.get('global_issues', []))
                for item in checked['fields']:
                    item['source_run_id'] = manifest['run_id']
                    item['bundle_fingerprint'] = call['bundle_fingerprint']
                fields.extend(checked['fields'])
            if args.deterministic_only:
                from .extraction import _write_json_atomic
                out_root = Path(args.output_directory) / f"deterministic-{manifest['run_id']}"
                out_root.mkdir(parents=True, exist_ok=False)
                deterministic = {'schema_version': 'deterministic-verification-v1',
                    'source_run_id': manifest['run_id'], 'task': task, 'fields': fields,
                    'global_issues': global_issues}
                _write_json_atomic(out_root / 'deterministic.json', deterministic)
                _write_json_atomic(out_root / 'manifest.json', {
                    'run_id': out_root.name, 'schema_version': 'deterministic-verification-run-v1',
                    'status': 'completed_with_issues' if global_issues or any(item['issues'] for item in fields)
                              else 'completed',
                    'source_run_id': manifest['run_id'],
                    'bundle_fingerprints': sorted(bundle_map),
                    'field_count': len(fields), 'global_issue_count': len(global_issues)})
                print(json.dumps({'path': str(out_root), 'fields': fields,
                    'global_issues': global_issues}, ensure_ascii=False, indent=2)); return 0
            if args.provider == 'synthetic':
                parser.error('El proveedor sintético requiere inyección desde Python; use --deterministic-only')
            provider = (OllamaProvider(args.base_url) if args.provider == 'ollama' else
                        CodexCLIProvider(model=args.model))
            verifier = SemanticVerifier(provider, model=args.model)
            candidates = [item for item in fields if item['semantic_eligible']]
            fingerprint = __import__('hashlib').sha256((root / 'manifest.json').read_bytes() +
                (root / 'task.json').read_bytes()).hexdigest()
            result = run_semantic_verification(candidates, bundle_map, verifier,
                args.output_directory, source_run_id=manifest['run_id'],
                extraction_fingerprint=fingerprint)
            from .extraction import _write_json_atomic
            _write_json_atomic(Path(args.output_directory) / result['manifest']['run_id'] /
                'deterministic.json', {'source_run_id': manifest['run_id'],
                    'extraction_fingerprint': fingerprint, 'fields': fields,
                    'global_issues': global_issues})
            result['deterministic'] = fields
            print(json.dumps(result, ensure_ascii=False, indent=2)); return 0
        except (OSError, ValueError, KeyError) as exc:
            parser.error(f'No se puede verificar la ejecución: {exc}')
    if args.command == 'consolidate':
        from pathlib import Path
        from .consolidation import consolidate_call, persist_consolidated
        if args.consolidate_command == 'inspect':
            print(Path(args.input).read_text(encoding='utf-8')); return 0
        def read_run(path):
            root = Path(path); manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
            task = json.loads((root / 'task.json').read_text(encoding='utf-8'))
            outputs = []
            for index, call in enumerate(manifest.get('calls', []), 1):
                record = dict(call)
                record['extraction_run_directory'] = str(root)
                record['validation'] = json.loads((root / f'validation-{index:02}.json').read_text(encoding='utf-8'))
                outputs.append(record)
            if not outputs:
                from .extraction import ExtractionTask, ExtractionValidator
                for index, path_item in enumerate(sorted(root.glob('manifest-output-*.json')), 1):
                    record = json.loads(path_item.read_text(encoding='utf-8'))
                    bundle = EvidenceBundle.load(root / record['bundle_file'])
                    provider_response = json.loads((root / f'raw-response-{index:02}.json').read_text(encoding='utf-8'))
                    record['extraction_run_directory'] = str(root)
                    record['validation'] = ExtractionValidator().validate(
                        provider_response.get('response', ''), record['fields'], bundle,
                        task=ExtractionTask.model_validate(task))
                    outputs.append(record)
            return {'run_id': manifest['run_id'], 'task': task, 'outputs': outputs}
        try:
            extractions = [read_run(path) for path in args.extraction]
            verifications = []
            for path in args.verification:
                root = Path(path); manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
                results = []
                for index, result_path in enumerate(sorted(root.glob('field-*.json')), 1):
                    result = json.loads(result_path.read_text(encoding='utf-8'))
                    call = next((item for item in manifest.get('calls', [])
                                 if item.get('index') == index), {})
                    result.setdefault('source_run_id', manifest.get('source_run_id'))
                    result.setdefault('bundle_fingerprint', call.get('bundle_fingerprint'))
                    results.append(result)
                verifications.append({'manifest': manifest, 'results': results})
            result = consolidate_call(source=args.source, call_id=args.id, extractions=extractions,
                verifications=verifications, capture_ids=args.capture_id, fields=args.field)
            target = persist_consolidated(result, args.output_directory)
            print(json.dumps({'path': str(target), 'result': result}, ensure_ascii=False, indent=2)); return 0
        except (OSError, ValueError, KeyError) as exc:
            parser.error(f'No se puede consolidar: {exc}')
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
        elif args.rag_command == 'index-lexical':
            result = LexicalIndex(args.directory, config=LexicalConfig(
                text_weight=args.text_weight, context_weight=args.context_weight)).sync(rebuild=args.rebuild)
        elif args.rag_command == 'search':
            if args.identifiers and not args.source:
                parser.error('--id requiere --source para evitar colisiones entre fuentes')
            try:
                scope = RetrievalScope(
                    sources=(args.source,) if args.source and not args.identifiers else (),
                    calls=tuple((args.source, str(identifier)) for identifier in args.identifiers or []),
                    capture_ids=tuple(args.capture_ids or ()),
                    document_ids=tuple(args.document_ids or ()),
                    corpus_document_ids=tuple(args.corpus_document_ids or ()),
                    representation_types=tuple(args.representation_types or ()),
                    block_types=tuple(args.block_types or ()),
                    document_languages=tuple(args.document_languages or ()),
                    variant_languages=tuple(args.variant_languages or ()))
                call_context=(resolve_call_context(args.directory,*scope.calls[0])
                    if len(scope.calls)==1 else None)
                query = RetrievalQuery(args.query, scope, args.top_k, args.raw_match,
                    args.max_occurrences, False if not args.all_provenance else True,
                    call_context=call_context)
                if args.retriever in {'vector', 'hybrid'}:
                    if not args.profile:
                        parser.error('--retriever vector requiere --profile')
                    store=EmbeddingStore(args.directory)
                    profile=store.profile(args.profile)
                    if not profile:
                        parser.error(f'No existe el perfil de embeddings {args.profile}')
                    semantic=json.loads(profile['semantic_config_json'])
                    operational=json.loads(profile['operational_config_json'])
                    provider=SentenceTransformerProvider(operational.get('model_location') or profile['model'],
                        revision=profile['effective_revision'], device=args.device,
                        batch_size=args.batch_size, allow_download=args.allow_download,
                        max_sequence_length=semantic.get('max_sequence_length'),
                        length_policy=semantic.get('length_policy','window_mean'),
                        document_prefix=semantic.get('document_prefix',''),
                        query_prefix=semantic.get('query_prefix',''),
                        input_policy=semantic.get('input_policy','chunk-context-v1'))
                    if provider.describe().profile_id != args.profile:
                        parser.error('El modelo/dependencias locales no coinciden con la identidad del perfil')
                    vector_retriever = VectorRetriever(args.directory,args.profile,provider)
                    if args.retriever == 'hybrid':
                        lexical_retriever = LexicalRetriever(args.directory, config=LexicalConfig(
                            text_weight=args.text_weight, context_weight=args.context_weight))
                        hybrid = HybridRetriever(lexical_retriever, vector_retriever, config=HybridConfig(
                            lexical_top_k=args.lexical_top_k, vector_top_k=args.vector_top_k,
                            rrf_k=args.rrf_k, lexical_weight=args.lexical_weight,
                            vector_weight=args.vector_weight, top_k=args.top_k))
                        result=asdict(hybrid.retrieve(query))
                    else:
                        result=asdict(vector_retriever.retrieve(query))
                else:
                    result = asdict(LexicalRetriever(args.directory, config=LexicalConfig(
                        text_weight=args.text_weight, context_weight=args.context_weight)).retrieve(query))
            except (ValueError, RuntimeError) as exc:
                parser.error(str(exc))
        elif args.rag_command == 'evidence':
            try:
                if args.identifiers and not args.source:
                    parser.error('--id requiere --source para evitar colisiones entre fuentes')
                scope = RetrievalScope(
                    sources=(args.source,) if args.source and not args.identifiers else (),
                    calls=tuple((args.source, str(identifier)) for identifier in args.identifiers or []),
                    capture_ids=tuple(args.capture_ids or ()), document_ids=tuple(args.document_ids or ()),
                    corpus_document_ids=tuple(args.corpus_document_ids or ()),
                    representation_types=tuple(args.representation_types or ()),
                    block_types=tuple(args.block_types or ()),
                    document_languages=tuple(args.document_languages or ()),
                    variant_languages=tuple(args.variant_languages or ()))
                store=EmbeddingStore(args.directory)
                if args.retriever == 'lexical':
                    retriever=LexicalRetriever(args.directory, config=LexicalConfig(
                        text_weight=args.text_weight, context_weight=args.context_weight))
                    call_context=(resolve_call_context(args.directory,*scope.calls[0])
                        if len(scope.calls)==1 else None)
                    query=RetrievalQuery(args.query,scope,args.candidate_top_k,
                                         max_occurrences_per_hit=10,call_context=call_context)
                else:
                    if not args.profile:
                        parser.error(f'--retriever {args.retriever} requiere --profile')
                    profile=store.profile(args.profile)
                    if not profile:
                        parser.error(f'No existe el perfil de embeddings {args.profile}')
                    semantic=json.loads(profile['semantic_config_json'])
                    operational=json.loads(profile['operational_config_json'])
                    provider=SentenceTransformerProvider(operational.get('model_location') or profile['model'],revision=profile['effective_revision'],
                        device=args.device,batch_size=args.batch_size,allow_download=args.allow_download,
                        max_sequence_length=semantic.get('max_sequence_length'),
                        length_policy=semantic.get('length_policy','window_mean'),
                        document_prefix=semantic.get('document_prefix',''),query_prefix=semantic.get('query_prefix',''),
                        input_policy=semantic.get('input_policy','chunk-context-v1'))
                    if provider.describe().profile_id != args.profile:
                        parser.error('El modelo/dependencias locales no coinciden con la identidad del perfil')
                    vector=VectorRetriever(args.directory,args.profile,provider)
                    call_context=(resolve_call_context(args.directory,*scope.calls[0])
                        if len(scope.calls)==1 else None)
                    query=RetrievalQuery(args.query,scope,args.candidate_top_k,
                                         max_occurrences_per_hit=100,call_context=call_context)
                    if args.retriever == 'hybrid':
                        lexical=LexicalRetriever(args.directory,config=LexicalConfig(
                            text_weight=args.text_weight,context_weight=args.context_weight))
                        retriever=HybridRetriever(lexical,vector,config=HybridConfig(
                            lexical_top_k=args.lexical_top_k,vector_top_k=args.vector_top_k,
                            rrf_k=args.rrf_k,lexical_weight=args.lexical_weight,
                            vector_weight=args.vector_weight,top_k=args.candidate_top_k))
                    else:
                        retriever=vector
                retrieved=retriever.retrieve(query)
                rag_index=RAGIndex(args.directory)
                limitations=rag_index.limitations_for_scope(
                    scope, document_ids={hit.document_id for hit in retrieved.hits})
                with rag_index.connect() as db:
                    catalog_row=db.execute("SELECT value FROM rag_meta WHERE key='catalog_generation'").fetchone()
                    chunk_row=db.execute("SELECT value FROM rag_meta WHERE key='chunk_generation'").fetchone()
                selection=EvidenceSelectionConfig(max_evidence=args.max_evidence,
                                                   token_budget=args.token_budget)
                bundle=EvidenceSelector(config=selection).select(retrieved,
                    catalog_generation=int(catalog_row['value']) if catalog_row else 0,
                    chunk_generation=int(chunk_row['value']) if chunk_row else 0,
                    snapshots=args.capture_ids or (), limitations=limitations)
                if args.output:
                    bundle.save(args.output)
                if args.render:
                    print(EvidenceRenderer().render(bundle))
                else:
                    print(json.dumps(bundle.to_dict(),ensure_ascii=False,indent=2))
                return 0
            except (ValueError, RuntimeError, OSError) as exc:
                parser.error(str(exc))
        elif args.rag_command in {'evidence-inspect','evidence-render'}:
            try:
                bundle=EvidenceBundle.load(args.input)
                if args.rag_command == 'evidence-render':
                    print(EvidenceRenderer().render(bundle))
                else:
                    print(json.dumps(bundle.to_dict(),ensure_ascii=False,indent=2))
                return 0
            except (ValueError, OSError, KeyError) as exc:
                parser.error(str(exc))
        elif args.rag_command == 'embed':
            try:
                model_load_start=time.perf_counter()
                provider=SentenceTransformerProvider(args.model,revision=args.revision,device=args.device,
                    batch_size=args.batch_size,allow_download=args.allow_download,
                    max_sequence_length=args.max_sequence_length,length_policy=args.length_policy)
                model_load_ms=(time.perf_counter()-model_load_start)*1000
                service=EmbeddingBuildService(args.directory,provider)
                if args.profile and args.profile!=service.profile_id:
                    parser.error(f"El perfil calculado es {service.profile_id}, no {args.profile}")
                result=service.build(rebuild=args.rebuild,batch_size=args.batch_size,limit=args.limit,
                                     manifest_path=args.manifest_out,model_load_ms=model_load_ms)
            except (ValueError, RuntimeError) as exc:
                parser.error(str(exc))
        elif args.rag_command == 'profiles':
            store=EmbeddingStore(args.directory)
            result=[{**profile,'semantic_config_json':json.loads(profile['semantic_config_json']),
                     'operational_config_json':json.loads(profile['operational_config_json'])}
                    for profile in store.profiles()]
        elif args.rag_command == 'embedding-status':
            store=EmbeddingStore(args.directory)
            result=store.status(args.profile,RAGIndex(args.directory))
        elif args.rag_command == 'inspect':
            if args.limit < 1:
                parser.error('--limit debe ser mayor que cero')
            result = RAGChunkService(args.directory).inspect(source=args.source,
                identifiers=args.identifiers, limit=args.limit)
        else:
            result = RAGIndex(args.directory).status()
            try:
                result['lexical_index'] = LexicalIndex(args.directory, initialize=False).status()
            except RuntimeError as exc:
                result['lexical_index'] = {'fts5_available': False, 'error': str(exc)}
            embedding_path=__import__('pathlib').Path(args.directory)/'rag'/'embeddings.sqlite3'
            result['embedding_store_exists']=embedding_path.exists()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'init':
        from .persistence.cli import main as init_main
        return init_main(['--config',args.config,'--corpus-manifest',args.corpus_manifest])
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
