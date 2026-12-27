"""Integración sintética DATA-002: sin APIs, Docling ni proveedores reales."""
import json

import numpy as np
import pytest
from sqlalchemy import func, select

from public_grants.persistence.config import ApplicationConfig, CorpusManifest
from public_grants.persistence.database import initialize_application, make_engine, session_factory
from public_grants.persistence.models import (Chunk, ChunkOccurrence, DocumentObject,
    DocumentReference, DocumentRepresentation, IndexedDocument, ChunkEmbedding, Grant, GrantCapture, GrantEmbedding, GrantLexicalIndex, ChunkLexicalIndex,
    GrantSearchRepresentation, PipelineRun)
from public_grants.persistence.models import PipelineTask
from public_grants.corpus.pipeline import CorpusPipeline
from public_grants.retrieval.embeddings import DeterministicEmbeddingProvider, EmbeddingModelInfo


from corpus_fixture import BDNS, build, seed_search_scale


def test_synthetic_multisource_build_is_incremental_and_searchable(tmp_path, request):
    pipe,engine=build(tmp_path)
    request.addfinalizer(engine.dispose)
    assert pipe.acquire(dry_run=True)['count']==2
    acquired=pipe.acquire()
    assert acquired['acquired']==2 and not acquired['errors']
    with pipe.sessions() as s:
        assert s.scalar(select(func.count()).select_from(Grant))==2
        assert s.scalar(select(func.count()).select_from(DocumentObject))==2
        assert s.scalar(select(func.count()).select_from(GrantCapture))==2
        shared=list(s.scalars(select(DocumentReference).where(DocumentReference.role=='official_document')))
        assert len(shared)==2 and shared[0].object_id==shared[1].object_id
    outcome=pipe.sync()
    assert outcome['process']['representations_created']>=2
    assert outcome['chunk']['chunks_created']>=2
    assert outcome['embed']['embeddings_created_or_repaired']>=2
    assert outcome['classify']['classified']==2
    assert outcome['grant-index']['grant_vectors_created_or_repaired']==2
    with pipe.sessions() as s:
        assert s.scalar(select(func.count()).select_from(ChunkOccurrence))>=3
        assert s.scalar(select(func.count()).select_from(ChunkLexicalIndex))==s.scalar(select(func.count()).select_from(Chunk))
        assert s.scalar(select(func.count()).select_from(GrantLexicalIndex))==2
        assert s.scalar(select(func.count()).select_from(GrantSearchRepresentation))==2
        assert s.scalar(select(func.count()).select_from(GrantEmbedding))==2
    # Las etapas repetidas reutilizan representaciones, chunks y vectores válidos.
    before=pipe.embedding_provider.delegate.document_calls
    again=pipe.sync()
    assert again['process']['representations_created']==0
    assert again['embed']['embeddings_created_or_repaired']==0
    assert pipe.embedding_provider.delegate.document_calls==before
    assert len(pipe.retrieval.search_grants('energía'))==2


def test_classification_context_is_compact_and_bounded_for_large_source_metadata(tmp_path):
    from public_grants.classification.context import bounded_classification_context
    from types import SimpleNamespace
    grant=SimpleNamespace(title='Convocatoria de innovación', description='Descripción oficial. '*12000,
        program='Horizon', awarding_body='Comisión Europea', source_metadata={
            'api_response':{'payload':'irrelevante '*100000}, 'variants':[{'language':'en','description':'duplicate '*50000}],
            'primary':{'metadata':{'objectives':'Desarrollar soluciones sostenibles.'*300}}})
    context=bounded_classification_context(grant,context_window=8192,max_tokens=1200)
    assert set(context).issubset({'title','description','program','awarding_body','objectives','topic','scope'})
    assert 'api_response' not in json.dumps(context)
    assert 'irrelevante' not in json.dumps(context) and 'duplicate' not in json.dumps(context)
    from public_grants.classification.service import classification_prompt, OUTPUT_SCHEMA
    from public_grants.llm import GenerationRequest, generation_preflight
    system,user=classification_prompt(context)
    check=generation_preflight(GenerationRequest(model='',messages=[{'role':'system','content':system},
        {'role':'user','content':user}],json_schema=OUTPUT_SCHEMA,context_window=8192,max_tokens=1200))
    assert check['fits']
    assert '[recortado]' in context['description']


def test_catalog_search_does_not_run_document_classification_queries(tmp_path, monkeypatch):
    pipe, engine = build(tmp_path)
    pipe.acquire()
    pipe.sync()
    calls = []
    original = pipe.retrieval.search_documents

    def tracked(*args, **kwargs):
        calls.append(kwargs.get("grant_id"))
        return original(*args, **kwargs)

    monkeypatch.setattr(pipe.retrieval, "search_documents", tracked)
    pipe.retrieval.search_grants("energía", limit=5)
    assert calls == []
    engine.dispose()


def test_classification_rag_fingerprint_tracks_selected_document_content():
    from public_grants.classification.context import classification_context_fingerprint

    context = {"metadata": {"title": "Call"}, "documents": [{"chunk_id": "c1", "text": "Text A"}]}
    trace = {
        "mode": "rag", "strategy_version": "classification-rag-v1",
        "query_set_version": "classification-query-set-v1", "queries": [],
        "retrieval_config": {"limit": 3}, "retrieval_policy_version": "policy-v1",
        "document_state": [{"chunk_id": "c1", "content_sha256": "sha-a"}],
    }
    initial = classification_context_fingerprint(context, trace)
    changed = {**context, "documents": [{"chunk_id": "c1", "text": "Text B"}]}
    changed_trace = {**trace, "document_state": [{"chunk_id": "c1", "content_sha256": "sha-b"}]}
    assert classification_context_fingerprint(changed, changed_trace) != initial


def test_generation_preflight_scales_estimate_and_keeps_other_role_defaults():
    from public_grants.llm import GenerationRequest, generation_preflight

    request = GenerationRequest(
        model="fixture",
        messages=[{"role": "user", "content": "x" * 2000}],
        max_tokens=200,
        context_window=1400,
    )
    legacy = generation_preflight(request)
    calibrated = generation_preflight(request, safety_factor=1.5, safety_margin=512)
    assert legacy["fits"]
    assert calibrated["corrected_input_tokens_estimated"] == __import__("math").ceil(
        calibrated["effective_input_tokens_estimated"] * 1.5
    )
    assert not calibrated["fits"]
    assert calibrated["generation_reserved_tokens"] == 200
    assert calibrated["safety_margin_tokens"] == 512
    assert calibrated["estimation_strategy_version"] == "estimated-input-scale-v1"


@pytest.mark.parametrize("scoped", [False, True])
def test_document_search_scales_to_operational_occurrence_count_without_loading_orm_graph(tmp_path, scoped):
    from sqlalchemy import event
    from public_grants.observability import rss_snapshot
    pipe,engine=build(tmp_path,dimensions=384);pipe.acquire();pipe.sync()
    seed_search_scale(pipe)
    with pipe.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Chunk))==31705
        assert session.scalar(select(func.count()).select_from(ChunkOccurrence))>=367957
    filters = {}
    if scoped:
        with pipe.sessions() as session:
            filters["grant_id"] = session.scalar(
                select(GrantCapture.grant_id)
                .join(ChunkOccurrence, ChunkOccurrence.capture_id == GrantCapture.id)
                .group_by(GrantCapture.grant_id)
                .order_by(func.count().desc())
                .limit(1)
            )
    statements=[]
    def count_query(connection,cursor,statement,parameters,context,executemany):
        statements.append(statement)
    event.listen(engine,'before_cursor_execute',count_query)
    before=rss_snapshot()['vmrss_bytes']
    first=pipe.retrieval.search_documents('requisitos presupuesto',limit=10, **filters)
    after_first=rss_snapshot()['vmrss_bytes']
    count_first=len(statements);statements.clear()
    second=pipe.retrieval.search_documents('requisitos presupuesto',limit=10, **filters)
    after_second=rss_snapshot()['vmrss_bytes']
    event.remove(engine,'before_cursor_execute',count_query)
    assert [x['chunk_id'] for x in first]==[x['chunk_id'] for x in second]
    assert all(x['occurrences'] and x['reference_id'] and x['capture_id'] for x in first)
    assert count_first<=20 and len(statements)<=20
    assert after_first-before<256*1024*1024
    assert after_second-after_first<64*1024*1024
    engine.dispose()


def test_document_search_preserves_legacy_rrf_ranking(tmp_path):
    from sqlalchemy import text
    from public_grants.retrieval.query import lexical_terms
    pipe,engine=build(tmp_path);pipe.acquire();pipe.sync()
    query='requisitos presupuesto'
    profile_id,_=pipe._profile()
    with pipe.sessions() as session:
        rows=list(session.execute(select(Chunk,ChunkOccurrence,DocumentRepresentation,GrantCapture)
            .join(ChunkOccurrence,ChunkOccurrence.chunk_id==Chunk.id)
            .join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id)
            .join(IndexedDocument,IndexedDocument.id==Chunk.indexed_document_id)
            .join(DocumentRepresentation,DocumentRepresentation.id==IndexedDocument.representation_id)
            .where(DocumentRepresentation.processor==pipe.config.processing.processor,
                DocumentRepresentation.version==str(pipe.config.processing.version),
                DocumentRepresentation.config_hash==pipe._active_processing_hash(),
                Chunk.chunking_version==pipe._active_chunking_version())).unique())
        current={}
        for chunk,occ,rep,cap in rows:
            if session.scalar(select(GrantCapture.id).where(GrantCapture.grant_id==cap.grant_id)
                .order_by(GrantCapture.version.desc()).limit(1))==cap.id:current.setdefault(chunk.id,(chunk,occ,rep,cap))
        terms=lexical_terms(query);match=' OR '.join('"'+term.replace('"','')+'"' for term in terms)
        marks=','.join(f':c{i}' for i in range(len(current)))
        params={'q':match,**{f'c{i}':cid for i,cid in enumerate(current)}}
        lexical=[]
        if marks:
            lexical=[(cid,float(score),float(score)) for cid,score in session.execute(text(
                f'SELECT cli.chunk_id,bm25(chunk_fts) score FROM chunk_fts JOIN chunk_lexical_index cli '
                f'ON cli.rowid=chunk_fts.rowid WHERE chunk_fts MATCH :q AND cli.chunk_id IN ({marks}) ORDER BY score'),params)]
        qvec=np.asarray(pipe.embedding_provider.embed_queries([pipe.config.embedding.query_prefix+query])[0],dtype=np.float32)
        qvec=qvec/np.linalg.norm(qvec);vector=[]
        for emb in session.scalars(select(ChunkEmbedding).where(ChunkEmbedding.profile_id==profile_id,
            ChunkEmbedding.chunk_id.in_(current or {'__none__'}))):
            if pipe._valid_blob(emb.vector_blob,emb.dimensions,emb.normalized):
                vector.append((emb.chunk_id,float(np.dot(qvec,np.frombuffer(emb.vector_blob,dtype=np.float32)))))
    lex_order=sorted(lexical,key=lambda row:(row[1],row[0]))[:pipe.config.retrieval.lexical_top_k]
    vec_order=sorted(vector,key=lambda row:(-row[1],row[0]))[:pipe.config.retrieval.vector_top_k]
    scores={}
    for rows,weight in ((lex_order,pipe.config.retrieval.lexical_weight),(vec_order,pipe.config.retrieval.vector_weight)):
        for rank,row in enumerate(rows,1):scores[row[0]]=scores.get(row[0],0)+weight/(pipe.config.retrieval.rrf_k+rank)
    expected=sorted(scores,key=lambda cid:(-scores[cid],cid))[:pipe.config.retrieval.final_top_k]
    actual=pipe.retrieval.search_documents(query)
    assert [row['chunk_id'] for row in actual]==expected
    assert [row['score'] for row in actual]==[scores[cid] for cid in expected]
    engine.dispose()


def test_document_search_and_expansion_filter_shared_document_applicability(tmp_path):
    import hashlib
    import uuid
    from public_grants.persistence.models import SearchRun
    from public_grants.knowledge import KnowledgeService

    pipe, engine = build(tmp_path)
    pipe.acquire()
    pipe.sync()
    target_identifier = 'HORIZON-CL6-2027-02-FARM2FORK-03'
    scopes = [
        ('target', ['HORIZON-CL6-2027-02-FARM2FORK-03', 'Topic conditions'], {}, 'Requisitos convocatoria sharedmarker'),
        ('farm02', ['HORIZON-CL6-2027-02-FARM2FORK-02-two-stage', 'Topic conditions'], {}, 'Requisitos convocatoria sharedmarker'),
        ('governance', ['HORIZON-CL6-2027-02-GOVERNANCE-01', 'Topic conditions'], {}, 'Requisitos convocatoria sharedmarker'),
        ('general', ['General conditions', 'Eligibility conditions applicable to all calls'], {}, 'Requisitos convocatoria sharedmarker'),
        ('table_other', ['Tables'], {'context_text': 'Table 7 — HORIZON-CL6-2027-02-FARM2FORK-02-two-stage specific eligibility'}, 'Requisitos convocatoria sharedmarker'),
        ('table_general', ['General conditions', 'Tables'], {'context_text': 'Common requirements applicable to all calls'}, 'Requisitos convocatoria sharedmarker'),
        ('unknown', [], {'context_text': 'Heading unavailable'}, 'Requisitos convocatoria sharedmarker'),
    ]
    with pipe.sessions() as session:
        target = session.scalar(select(Grant).where(Grant.source_id == 'sedia'))
        target.official_id = target_identifier
        target_capture = session.scalar(select(GrantCapture).where(GrantCapture.grant_id == target.id))
        target_ref = session.scalar(select(DocumentReference).where(DocumentReference.grant_id == target.id))
        other_capture = session.scalar(select(GrantCapture).where(GrantCapture.grant_id != target.id))
        other_ref = session.scalar(select(DocumentReference).where(DocumentReference.grant_id != target.id))
        # Ambas convocatorias apuntan al mismo objeto y, por tanto, a la misma representación.
        object_id = target_ref.object_id
        indexed_id = session.scalar(select(IndexedDocument.id).join(DocumentRepresentation,
            DocumentRepresentation.id == IndexedDocument.representation_id).where(DocumentRepresentation.object_id == object_id))
        profile_id, _ = pipe._profile()
        position = session.scalar(select(func.max(Chunk.position)).where(Chunk.indexed_document_id == indexed_id)) + 1
        created = []
        for offset, (name, hierarchy, locator, text_value) in enumerate(scopes):
            chunk_id = str(uuid.uuid4())
            created.append((name, chunk_id))
            session.add(Chunk(id=chunk_id, indexed_document_id=indexed_id,
                content_hash=hashlib.sha256(chunk_id.encode()).hexdigest(), text=text_value,
                position=position + offset, locator=locator, section_hierarchy=hierarchy,
                chunking_version=pipe._active_chunking_version()))
            session.flush()
            session.add(ChunkLexicalIndex(id=str(uuid.uuid4()), chunk_id=chunk_id, text=text_value, context=''))
            vector = np.asarray(pipe.embedding_provider.embed_documents([text_value])[0], dtype=np.float32)
            session.add(ChunkEmbedding(id=str(uuid.uuid4()), profile_id=profile_id, chunk_id=chunk_id,
                vector_blob=vector.tobytes(), input_hash=hashlib.sha256(text_value.encode()).hexdigest(),
                dimensions=pipe.config.embedding.dimensions, dtype='float32', normalized=True, representation_hash=''))
            for capture, reference in ((target_capture, target_ref), (other_capture, other_ref)):
                session.add(ChunkOccurrence(id=str(uuid.uuid4()), chunk_id=chunk_id, capture_id=capture.id,
                    reference_id=reference.id, relation='official_document', provenance={'page': position + offset}))
        session.commit()

    by_name = dict(created)
    results = pipe.retrieval.search_documents('requisitos convocatoria sharedmarker', grant_id=target.id, limit=20)
    result_ids = {row['chunk_id'] for row in results}
    assert by_name['target'] in result_ids
    assert by_name['general'] in result_ids and by_name['table_general'] in result_ids
    assert by_name['unknown'] in result_ids
    assert by_name['farm02'] not in result_ids
    assert by_name['governance'] not in result_ids
    assert by_name['table_other'] not in result_ids
    assert next(row for row in results if row['chunk_id'] == by_name['target'])['applicability']['classification'] == 'target_call'
    with pipe.sessions() as session:
        run = session.scalar(select(SearchRun).where(SearchRun.kind == 'document').order_by(SearchRun.created_at.desc()))
        applicability = run.filters['applicability']
        assert applicability['candidate_count'] >= len(scopes)
        assert applicability['excluded_other_call_count'] >= 3
        assert applicability['unknown_count'] >= 1

    knowledge = KnowledgeService(retrieval=pipe.retrieval, storage=pipe.storage)
    expanded = knowledge.expand_chunk(by_name['target'], grant_id=target.id, radius=10)
    expanded_ids = {item['chunk_id'] for item in expanded}
    assert by_name['general'] in expanded_ids and by_name['table_general'] in expanded_ids
    assert by_name['farm02'] not in expanded_ids and by_name['governance'] not in expanded_ids
    assert knowledge.expand_chunk(by_name['farm02'], grant_id=target.id, radius=2) == []
    # Todas las ocurrencias siguen vigentes, pero ningún fragmento resulta aplicable.
    with pipe.sessions.begin() as session:
        for chunk in session.scalars(select(Chunk)):
            chunk.section_hierarchy = ["HORIZON-CL6-2027-02-FARM2FORK-02-two-stage"]
    assert pipe.retrieval.search_documents("requisitos", grant_id=target.id) == []
    engine.dispose()


def test_all_classification_inferences_failed_marks_pipeline_task_failed(tmp_path):
    pipe,engine=build(tmp_path)
    pipe.acquire()
    class Broken:
        def classify(self,context,model): raise RuntimeError('fallo simulado')
    pipe.classifier=Broken()
    result=pipe.sync(stages=['classify'])
    assert result['status_summary']['final_status']=='partial'
    with pipe.sessions() as session:
        task=session.scalar(select(PipelineTask).where(PipelineTask.stage=='classify'))
        assert task.status=='failed'
    # Prepara el índice documental con dobles para comprobar su independencia.
    pipe.sync(stages=['process','chunk','lexical','embed','grant-index'])
    assert len(pipe.retrieval.search_grants('energía',temporal='open'))==2
    assert pipe.retrieval.search_documents('requisitos')
    # BM25 se calcula por fragmento en FTS5; la procedencia procede de las ocurrencias vigentes.
    result=pipe.retrieval.search_documents('presupuesto técnico',grant_id=None)
    assert all(item['capture_id'] and item['reference_id'] and item['representation_id'] for item in result)
    assert pipe.retrieval.search_grants('energía',temporal_states={'closed'},include_historical=True,reference_date='2028-01-01')
    assert pipe.check()['ok']
    statuses=pipe.status()
    assert len(statuses)==2 and all(x['discovery']=='ready' for x in statuses)
    engine.dispose()


def test_metadata_recovery_without_classification_and_selective_change(tmp_path):
    pipe,engine=build(tmp_path)
    pipe.acquire()
    pipe.sync(stages=['process','chunk','lexical','embed','grant-index'])
    assert len(pipe.retrieval.search_grants('energía'))==2
    with pipe.sessions() as s:
        original={g.official_id:g.id for g in s.scalars(select(Grant))}
        versions={g.official_id:s.scalar(select(func.max(GrantCapture.version)).where(GrantCapture.grant_id==g.id)) for g in s.scalars(select(Grant))}
        original_chunks={g:s.scalar(select(func.count()).select_from(ChunkOccurrence).join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id).where(GrantCapture.grant_id==gid)) for g,gid in original.items()}
    assert versions=={'B-1':1,'S-1':1}
    # Una nueva captura documental de B-1 no invalida captura, chunks ni cobertura de S-1.
    pipe.clients['bdns'].description_suffix=' edición publicada'
    pipe.acquire(source='bdns',identifier='B-1')
    pipe.sync(source='bdns',identifier='B-1')
    with pipe.sessions() as s:
        captures={g.official_id:s.scalar(select(func.max(GrantCapture.version)).where(GrantCapture.grant_id==g.id)) for g in s.scalars(select(Grant))}
        new_sedia=s.scalar(select(func.count()).select_from(ChunkOccurrence).join(GrantCapture,GrantCapture.id==ChunkOccurrence.capture_id).where(GrantCapture.grant_id==original['S-1']))
    assert captures=={'B-1':2,'S-1':1}
    assert new_sedia==original_chunks['S-1']
    state=pipe.status(source='sedia')[0]
    assert state['documentary_investigation']=='ready', state
    engine.dispose()


def test_manifest_is_acquisition_scope_not_catalog_filter(tmp_path):
    pipe,engine=build(tmp_path)
    pipe.acquire(source='bdns')
    assert len(pipe.status())==1
    assert pipe.acquire(source='bdns',identifier='not-selected')['acquired']==0
    engine.dispose()


def test_pipeline_progress_is_incremental_and_precedes_expensive_calls(tmp_path):
    pipe,engine=build(tmp_path); events=[]
    pipe.acquire(source='bdns',progress=events.append)
    statuses=[(event['stage'],event['status']) for event in events]
    assert statuses.index(('acquire','api_started')) < statuses.index(('acquire','metadata_retrieved'))
    assert ('acquire','document_download_started') in statuses
    assert ('acquire','document_downloaded') in statuses
    assert ('acquire','progress') in statuses
    events.clear();pipe.sync(source='bdns',stages=['process','chunk','embed'],progress=events.append)
    statuses=[(event['stage'],event['status']) for event in events]
    assert statuses.index(('process','object_started')) < statuses.index(('process','object_complete'))
    assert statuses.index(('embed','model_loading')) < statuses.index(('embed','vectorization_started'))
    assert ('embed','batch_complete') in statuses
    engine.dispose()


def test_sync_marks_interruption_without_leaving_running_pipeline(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire(source='bdns')
    def interrupt(event):
        if event['stage']=='process' and event['status']=='object_started':raise KeyboardInterrupt
    try:pipe.sync(source='bdns',stages=['process'],progress=interrupt)
    except KeyboardInterrupt:pass
    else:raise AssertionError('Se esperaba interrupción')
    with pipe.sessions() as session:
        assert session.scalar(select(PipelineRun.status).order_by(PipelineRun.started_at.desc()))=='interrupted'
    engine.dispose()


def test_incomplete_acquisition_resumes_capture_without_refetching_metadata(tmp_path):
    class FlakyBDNS(BDNS):
        def __init__(self):self.details=0;self.document_attempts=0
        def get_call(self,identifier):self.details+=1;return super().get_call(identifier)
        def download_document(self,identifier):
            self.document_attempts+=1
            if self.document_attempts==1:raise OSError('fallo sintético temporal')
            return super().download_document(identifier)
    pipe,engine=build(tmp_path);client=FlakyBDNS();pipe.clients['bdns']=client
    first=pipe.acquire(source='bdns')
    assert first['acquired']==1 and client.details==1
    second=pipe.acquire(source='bdns')
    assert second['acquired']==1 and client.details==1 and client.document_attempts==2
    with pipe.sessions() as s:
        assert s.scalar(select(func.count()).select_from(GrantCapture))==1
        assert s.scalar(select(func.count()).select_from(DocumentReference).where(DocumentReference.object_id.is_(None)))==0
        assert s.scalar(select(func.count()).select_from(GrantCapture).where(GrantCapture.technical_status=='acquired'))==1
    engine.dispose()


def test_exact_catalog_lookup_never_substitutes_a_similar_identifier(tmp_path):
    pipe, engine = build(tmp_path)
    pipe.acquire(source="sedia")
    with pipe.sessions.begin() as session:
        grant = session.scalar(select(Grant).where(Grant.source_id == "sedia"))
        grant.official_id = "HORIZON-CL6-2027-02-FARM2FORK-02-two-stage"
    assert pipe.retrieval.catalog_grants(
        source="sedia", identifier="HORIZON-CL6-2027-02-FARM2FORK-03"
    ) == []
    engine.dispose()
