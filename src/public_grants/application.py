"""Servicios de lectura y operación para CLI y la interfaz Streamlit."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import json, threading

from sqlalchemy import select, func

from .persistence.config import ApplicationConfig, CorpusManifest
from .persistence.database import initialize_application, make_engine, session_factory
from .knowledge import KnowledgeService
from .persistence.models import (ActionExecution, AcquisitionError, ApplicantProfile, Chunk, Conversation,
    ConversationResult, DocumentObject, DocumentReference, DocumentRepresentation, EligibilityEvaluation,
    Evidence, Finding, Grant, GrantCapture, GrantClassification, GrantSearchRepresentation,
    IndexedDocument, Investigation, Message, ModelConfiguration, ModelInference, PipelineTask,
    RequirementAssessment, SearchResult, SearchRun, ToolExecution, Turn, Verification)
from .corpus.pipeline import CorpusPipeline
from .documents.storage import DocumentStorage


class ApplicationService:
    """Fachada sin SQL de negocio en las vistas de Streamlit."""
    _pipeline_lock=threading.Lock()
    def __init__(self,config,manifest,sessions,*,pipeline=None):
        self.config=config;self.manifest=manifest;self.sessions=sessions
        self.pipeline=pipeline or CorpusPipeline(config,manifest,sessions)
        self.knowledge=KnowledgeService(pipeline=self.pipeline)
        self.storage=self.pipeline.storage
        self._embedding_provider=None

    @classmethod
    def open(cls,config_path='config/application.yaml',manifest_path='config/corpus.yaml',*,initialize=True):
        config=ApplicationConfig.load(config_path);manifest=CorpusManifest.load(manifest_path)
        if initialize:initialize_application(config.database,config.storage)
        engine=make_engine(config.database);return cls(config,manifest,session_factory(engine))

    def catalog(self,*,source=None,identifier=None,program=None,query=None,filters=None,limit=50,offset=0):
        if query and query.strip():
            rows=self.search_grants(query,source=source,identifier=identifier,limit=max(limit+offset,limit),**(filters or {}))
            grants=[self._catalog_row(self.knowledge._grant_dict(x['grant'])) for x in rows]
            if program:grants=[x for x in grants if (x.get('program') or '').casefold()==program.casefold()]
            return grants[offset:offset+limit]
        if filters:
            rows=[self.knowledge._grant_dict(x) for x in self.pipeline.catalog_grants(source=source,identifier=identifier,**filters)]
        elif identifier is not None:
            with self.sessions() as s:
                rows=[self.knowledge._grant_dict(x) for x in s.scalars(select(Grant).where(Grant.official_id==str(identifier),
                    *([Grant.source_id==source] if source else [])))]
        else:rows=self.knowledge.list_grants(source=source)
        if program:rows=[x for x in rows if (x.get('program') or '').casefold()==program.casefold()]
        return [self._catalog_row(x) for x in rows[offset:offset+limit]]

    def _catalog_row(self,row):
        characterization=self.knowledge.get_grant(row['source_id'],row['official_id']).get('characterization')
        return {**row,'characterization':characterization,'preparation':self.knowledge.preparation(row['id'])}

    def ensure_embedding_provider(self):
        if self.pipeline.embedding_provider is not None:return self.pipeline.embedding_provider
        from .retrieval.embeddings import SentenceTransformerProvider
        cfg=self.config.embedding
        provider=SentenceTransformerProvider(cfg.model,revision=cfg.revision,device=cfg.device,allow_download=False,
            max_sequence_length=cfg.max_sequence_length,length_policy=cfg.length_policy,
            document_prefix=cfg.document_prefix,query_prefix=cfg.query_prefix)
        actual=str(getattr(provider.model,'device',''))
        if cfg.device=='cuda' and not actual.startswith('cuda'):
            raise RuntimeError(f'El modelo de embeddings se cargó en {actual}; la configuración requiere CUDA.')
        self._embedding_provider=provider;self.pipeline.embedding_provider=provider
        return provider

    def search_grants(self,query,**filters):
        self.ensure_embedding_provider();return self.knowledge.search_grants(query,**filters)

    def search_chunks(self,query,**filters):
        self.ensure_embedding_provider();return self.knowledge.search_chunks(query,**filters)

    def grant_detail(self,source,identifier):
        grant=self.knowledge.get_grant(source,identifier);grant_id=grant['id']
        with self.sessions() as s:
            captures=self.knowledge.grant_documents(grant_id)
            investigations=list(s.scalars(select(Investigation).where(Investigation.grant_id==grant_id).order_by(Investigation.created_at.desc())))
            findings=[];evidences=[];verifications=[];assessments=[]
            for inv in investigations:
                finding_rows=list(s.scalars(select(Finding).where(Finding.investigation_id==inv.id)))
                findings.extend({'investigation_id':inv.id,'id':f.id,'kind':f.kind,'text':f.text,'status':f.status,'attributes':f.attributes} for f in finding_rows)
                for evidence in s.scalars(select(Evidence).where(Evidence.investigation_id==inv.id)):
                    chunk=self.knowledge.get_chunk(evidence.chunk_id)
                    evidences.append({'id':evidence.id,'quote':evidence.quote,'locator':evidence.locator,'chunk':chunk,
                        'capture_id':evidence.capture_id,'reference_id':evidence.reference_id})
                verifications.extend({'id':v.id,'finding_id':v.finding_id,'model':v.verifier_model,'status':v.status,'result':v.result}
                    for v in s.scalars(select(Verification).where(Verification.investigation_id==inv.id)))
            evaluations=list(s.scalars(select(EligibilityEvaluation).where(EligibilityEvaluation.grant_id==grant_id).order_by(EligibilityEvaluation.created_at.desc())))
            for evaluation in evaluations:
                assessments.extend({'evaluation_id':evaluation.id,'status':x.status,'detail':x.detail}
                    for x in s.scalars(select(RequirementAssessment).where(RequirementAssessment.evaluation_id==evaluation.id)))
        return {**grant,'preparation':self.knowledge.preparation(grant_id),'captures':captures,
            'investigations':[{'id':x.id,'status':x.status,'objective':x.objective,'scope':x.scope,'memory':x.memory,
                'document_fingerprint':x.document_fingerprint,'configuration_fingerprint':x.configuration_fingerprint} for x in investigations],
            'findings':findings,'evidences':evidences,'verifications':verifications,'eligibility_evaluations':[
                {'id':x.id,'status':x.status,'profile_id':x.profile_id,'result':x.result,'created_at':x.created_at} for x in evaluations],
            'requirement_assessments':assessments}

    def catalog_filters(self):
        with self.sessions() as s:
            return {'sources':list(s.scalars(select(Grant.source_id).distinct().order_by(Grant.source_id))),
                'programs':list(s.scalars(select(Grant.program).where(Grant.program.is_not(None)).distinct().order_by(Grant.program)))}

    def corpus_overview(self):
        grants=self.knowledge.list_grants();statuses=self.pipeline.status()
        counts=Counter(x.get('acquisition') for x in statuses)
        coverage={key:sum(int(x.get(key,0) or 0) for x in statuses) for key in
            ('known_references','downloaded_documents','pending_external_references','excluded_policy_references',
             'processable_documents','pending_documents','failed_conversions','unsupported_documents','excluded_web_pages',
             'processed_documents','chunks','lexical_chunks','vector_chunks')}
        coverage['characterized_grants']=sum(x.get('characterization')=='ready' for x in statuses)
        coverage['prepared_for_discovery']=sum(x.get('discovery')=='ready' for x in statuses)
        coverage['prepared_for_investigation']=sum(x.get('documentary_investigation')=='ready' for x in statuses)
        return {'database':str(Path(self.config.database).resolve()),'storage':str(Path(self.config.storage).resolve()),
            'grant_count':len(grants),'recoverable':sum(bool(x.get('discovery')=='ready') for x in statuses),
            'pending':sum(bool(x.get('discovery')!='ready') for x in statuses),'statuses':statuses,
            'by_source':{source:{'grants':sum(x['source_id']==source for x in grants),
                'recoverable':sum(x.get('source_id')==source and x.get('discovery')=='ready' for x in statuses),
                **{key:sum(int(x.get(key,0) or 0) for x in statuses if x.get('source_id')==source) for key in
                    ('known_references','downloaded_documents','pending_external_references','excluded_policy_references',
                     'processable_documents','pending_documents','failed_conversions','unsupported_documents','excluded_web_pages',
                     'processed_documents','chunks','lexical_chunks','vector_chunks')},
                'characterized_grants':sum(x.get('source_id')==source and x.get('characterization')=='ready' for x in statuses),
                'investigation_ready':sum(x.get('source_id')==source and x.get('documentary_investigation')=='ready' for x in statuses)}
                for source in sorted({g['source_id'] for g in grants})},
            'counts':self._entity_counts(),'coverage':coverage,'acquisition_states':dict(counts),'errors':self._pending_errors()}

    def _entity_counts(self):
        models={'captures':GrantCapture,'references':DocumentReference,'objects':DocumentObject,
            'representations':DocumentRepresentation,'chunks':Chunk,'indexed_documents':IndexedDocument,
            'characterizations':GrantClassification,'investigations':Investigation,'findings':Finding,
            'evidences':Evidence,'verifications':Verification,'evaluations':EligibilityEvaluation,
            'inferences':ModelInference,'actions':ActionExecution,'tools':ToolExecution}
        with self.sessions() as s:return {k:s.scalar(select(func.count()).select_from(v)) for k,v in models.items()}

    def _pending_errors(self):
        with self.sessions() as s:
            acquisition=list(s.scalars(select(AcquisitionError).order_by(AcquisitionError.occurred_at.desc()).limit(100)))
            pipeline=list(s.scalars(select(PipelineTask).where(PipelineTask.status.in_(['failed','error']))
                .order_by(PipelineTask.updated_at.desc()).limit(100)))
        return [{'kind':'acquisition','id':x.id,'code':x.code,'detail':x.detail,'grant_id':x.grant_id} for x in acquisition]+[
            {'kind':'pipeline','id':x.id,'stage':x.stage,'detail':x.error,'grant_id':x.grant_id} for x in pipeline]

    def conversation_data(self,conversation_id):
        from .assistant.service import ConversationStore
        store=ConversationStore(self.sessions);state=store.load(conversation_id)
        with self.sessions() as s:
            turns=list(s.scalars(select(Turn).where(Turn.conversation_id==conversation_id).order_by(Turn.sequence)))
            messages=list(s.scalars(select(Message).where(Message.conversation_id==conversation_id).order_by(Message.created_at)))
            profiles=list(s.scalars(select(ApplicantProfile).where(ApplicantProfile.conversation_id==conversation_id).order_by(ApplicantProfile.version)))
            results=list(s.scalars(select(ConversationResult).where(ConversationResult.conversation_id==conversation_id).order_by(ConversationResult.created_at)))
            actions=list(s.scalars(select(ActionExecution).where(ActionExecution.conversation_id==conversation_id).order_by(ActionExecution.created_at)))
            events=list(s.scalars(select(ToolExecution).where(ToolExecution.conversation_id==conversation_id).order_by(ToolExecution.created_at)))
            inferences=list(s.scalars(select(ModelInference).where(ModelInference.conversation_id==conversation_id).order_by(ModelInference.created_at)))
            investigations=list(s.scalars(select(Investigation).join(Grant,Investigation.grant_id==Grant.id)
                .join(EligibilityEvaluation,EligibilityEvaluation.grant_id==Grant.id)
                .where(EligibilityEvaluation.conversation_id==conversation_id).distinct()))
            summaries=[]
            for turn in turns:
                turn_actions=[x for x in actions if x.turn_id==turn.id]
                turn_inferences=[x for x in inferences if x.turn_id==turn.id]
                summaries.append({'turn_id':turn.id,'status':turn.status,'actions':len(turn_actions),
                    'recoveries':sum(x.status in {'recovered','retried'} for x in turn_actions),
                    'terminal_failures':sum(x.status in {'failed','error'} for x in turn_actions),
                    'inferences':len(turn_inferences),'tokens_input':sum(x.tokens_input or 0 for x in turn_inferences),
                    'tokens_output':sum(x.tokens_output or 0 for x in turn_inferences),
                    'latency_ms':sum(x.latency_ms or 0 for x in turn_inferences)})
            investigation_metrics=[]
            for investigation in {x.id:x for x in investigations}.values():
                inv_actions=[x for x in actions if (x.input or {}).get('investigation_id')==investigation.id]
                inv_inferences=[x for x in inferences if any((attempt.get('trace_context') or {}).get('investigation_id')==investigation.id
                    or attempt.get('investigation_id')==investigation.id for attempt in (x.attempts or []))]
                investigation_metrics.append({'investigation_id':investigation.id,'status':investigation.status,
                    'actions':len(inv_actions),'inferences':len(inv_inferences),
                    'tokens_input':sum(x.tokens_input or 0 for x in inv_inferences),
                    'tokens_output':sum(x.tokens_output or 0 for x in inv_inferences),
                    'latency_ms':sum(x.latency_ms or 0 for x in inv_inferences),
                    'errors':sum(x.status in {'failed','error'} for x in inv_actions)+sum(x.status in {'failed','error'} for x in inv_inferences)})
            conversation_metrics={'turns':len(turns),'actions':len(actions),'inferences':len(inferences),
                'tokens_input':sum(x.tokens_input or 0 for x in inferences),'tokens_output':sum(x.tokens_output or 0 for x in inferences),
                'latency_ms':sum(x.latency_ms or 0 for x in inferences),
                'recoveries':sum(x.status in {'recovered','retried'} for x in actions),
                'terminal_failures':sum(x.status in {'failed','error'} for x in actions)+sum(x.status in {'failed','error'} for x in inferences)}
        return {'state':state,'turns':turns,'messages':messages,'profiles':profiles,'results':results,'actions':actions,
            'events':events,'inferences':inferences,'conversation_metrics':conversation_metrics,
            'turn_metrics':summaries,'investigation_metrics':investigation_metrics}

    def list_conversations(self):
        with self.sessions() as s:
            return [{'id':x.id,'updated_at':x.updated_at,'status':x.status,'state':x.state} for x in s.scalars(select(Conversation).order_by(Conversation.updated_at.desc()))]

    def reference_detail(self,conversation_id,label):
        from .assistant.service import ConversationStore
        store=ConversationStore(self.sessions);ref=store.reference(conversation_id,label)
        if ref['kind']=='call':
            return {'kind':'call','reference':label,'results':[store.result(conversation_id,x)[1] for x in ref.get('result_ids',[])]}
        details=[]
        for result_id in ref.get('result_ids',[]):
            _,artifact=store.result(conversation_id,result_id)
            for finding in artifact.get('findings',[]):
                if label in finding.get('evidence_references',[]):details.append(finding)
            evidence_ids=ref.get('evidence_ids') or []
            evaluation_id=ref.get('evaluation_id')
            if evaluation_id and evidence_ids:
                from .investigation.service import InvestigationStore
                for evidence in InvestigationStore(self.sessions,self.knowledge).evidences(evaluation_id):
                    if evidence['evidence_id'] in evidence_ids:
                        with self.sessions() as s:
                            inv=s.get(Investigation,evaluation_id);db_eid=(inv.scope or {}).get('evidence_ids',{}).get(evidence['evidence_id']) if inv else None
                            db_evidence=s.get(Evidence,db_eid) if db_eid else None
                            docref=s.get(DocumentReference,db_evidence.reference_id) if db_evidence and db_evidence.reference_id else None
                            obj=s.get(DocumentObject,docref.object_id) if docref and docref.object_id else None
                            cap=s.get(GrantCapture,db_evidence.capture_id) if db_evidence and db_evidence.capture_id else None
                            rep=s.get(DocumentRepresentation,db_evidence.representation_id) if db_evidence else None
                        evidence={**evidence,'original_path':obj.original_path if obj else None,
                            'document_label':docref.label if docref else None,'capture_version':cap.version if cap else None,
                            'representation_path':rep.path if rep else None}
                        details.append({'evidence':evidence,'expanded':self.knowledge.get_chunk(evidence['chunk_ids'][0])})
        return {'kind':'evidence','reference':label,'details':details}

    def open_original(self,relative_path):
        path=Path(relative_path);path=path if path.is_absolute() else self.storage.root/path
        resolved=path.resolve();root=self.storage.root.resolve()
        if root not in resolved.parents:raise ValueError('Ruta fuera del almacén documental.')
        return resolved.read_bytes()

    def update_models(self,models,*,config_path='config/application.yaml'):
        """Escritura explícita de perfiles en el único YAML operativo."""
        import yaml
        path=Path(config_path);raw=yaml.safe_load(path.read_text(encoding='utf-8'))
        if set(models)!=set(raw['models']):raise ValueError('Se requiere un modelo explícito para cada función configurada.')
        if any(not isinstance(value,str) or not value.strip() for value in models.values()):raise ValueError('Los nombres de modelo no pueden estar vacíos.')
        raw['models']={key:value.strip() for key,value in models.items()}
        candidate=ApplicationConfig.model_validate(raw)
        path.write_text(yaml.safe_dump(candidate.model_dump(mode='json'),allow_unicode=True,sort_keys=False),encoding='utf-8')
        self.config=candidate;self.pipeline.config=candidate
        return candidate

    def operation_lock(self):return self._pipeline_lock

    def manifest_preview(self):
        return {source:{'enabled':setting.enabled,'mode':setting.selection['mode'],
            'identifiers':list(setting.selection['identifiers'])} for source,setting in self.manifest.sources.items()}

    def close(self):
        bind=self.sessions.kw.get('bind')
        if bind:bind.dispose()

    def acquire(self,*,source=None,identifier=None,dry_run=False,progress=None):
        if not self._pipeline_lock.acquire(blocking=False):raise RuntimeError('Ya hay una operación incompatible del corpus en curso.')
        try:
            from .acquisition.bdns import BDNSClient
            from .acquisition.sedia import EUClient
            from contextlib import ExitStack
            with ExitStack() as stack:
                names=[source] if source else [n for n,x in self.manifest.sources.items() if x.enabled]
                clients={name:stack.enter_context(BDNSClient() if name=='bdns' else EUClient()) for name in names}
                operation=CorpusPipeline(self.config,self.manifest,self.sessions,clients=clients,storage=self.storage)
                result=operation.acquire(source=source,identifier=identifier,dry_run=dry_run,progress=progress)
            return result
        finally:self._pipeline_lock.release()

    def sync(self,*,source=None,identifier=None,stages=None,dry_run=False,progress=None):
        if not self._pipeline_lock.acquire(blocking=False):raise RuntimeError('Ya hay una operación incompatible del corpus en curso.')
        try:
            processor=embedding_provider=classifier=None
            requested=set(stages or ['process','chunk','lexical','embed','classify','grant-index'])
            if not dry_run and 'process' in requested:
                config=self.config
                class DoclingProcessor:
                    def validate(self):
                        from docling.datamodel.base_models import InputFormat
                        from docling.datamodel.pipeline_options import PdfPipelineOptions
                        from docling.document_converter import DocumentConverter,PdfFormatOption,WordFormatOption
                        return InputFormat, PdfPipelineOptions, DocumentConverter, PdfFormatOption, WordFormatOption
                    def process(self,path):
                        from docling.datamodel.base_models import InputFormat
                        from docling.datamodel.pipeline_options import PdfPipelineOptions
                        from docling.document_converter import DocumentConverter,PdfFormatOption,WordFormatOption
                        pdf=PdfPipelineOptions();pdf.do_ocr=bool(config.processing.options.get('pdf',{}).get('do_ocr',False))
                        converter=DocumentConverter(allowed_formats=[InputFormat.PDF,InputFormat.DOCX],format_options={
                            InputFormat.PDF:PdfFormatOption(pipeline_options=pdf),InputFormat.DOCX:WordFormatOption()})
                        document=converter.convert(str(path)).document
                        return {'document_json':document.export_to_dict(),'markdown':document.export_to_markdown(),
                            'language':None,'version':config.processing.version}
                processor=DoclingProcessor()
            if not dry_run and ({'embed','grant-index'}&requested):embedding_provider=self.ensure_embedding_provider()
            if not dry_run and 'classify' in requested:
                from .classification.service import classify_context
                from .llm.runtime import ModelRuntime
                runtime=ModelRuntime(self.config,self.sessions)
                class Classifier:
                    def classify(self,context,model):
                        limits=self.config.inference.per_role.get('classification',{})
                        provider,_=runtime.role_provider('classification',record=False)
                        result=classify_context(context,model,provider,
                            max_tokens=limits.get('max_output_tokens',self.config.inference.max_output_tokens),
                            context_window=limits.get('context_tokens',self.config.inference.context_tokens))
                        if result.get('status')!='completed':raise ValueError(f"Caracterización no completada: {result.get('error')}")
                        return {'result':result['characterization'],'model':model,'prompt_version':'classification-v2',
                            'classifier_version':'classification-v2','input_tokens':result.get('input_tokens'),
                            'output_tokens':result.get('output_tokens'),'latency_ms':result.get('latency_ms'),
                            'effective_model':result.get('effective_model'),'preflight':result.get('preflight')}
                Classifier.config=self.config
                classifier=Classifier()
            operation=CorpusPipeline(self.config,self.manifest,self.sessions,processor=processor,
                embedding_provider=embedding_provider,classifier=classifier,storage=self.storage)
            return operation.sync(source=source,identifier=identifier,stages=stages,dry_run=dry_run,progress=progress)
        finally:self._pipeline_lock.release()

    def check(self,*,source=None,identifier=None):return self.pipeline.check(source=source,identifier=identifier)

    def reclassify_objects(self,*,source=None,identifier=None,progress=None):
        if not self._pipeline_lock.acquire(blocking=False):raise RuntimeError('Ya hay una operación incompatible del corpus en curso.')
        try:return self.pipeline.reclassify_objects(source=source,identifier=identifier,progress=progress)
        finally:self._pipeline_lock.release()

    def export_conversation(self,conversation_id):
        from .persistence.exports import export_conversation_bundle
        return export_conversation_bundle(self,conversation_id)
