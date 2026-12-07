"""Estado temporal y preparación calculados sobre relaciones vigentes."""
from datetime import date, datetime
from hashlib import sha256
import json
from sqlalchemy import select
from .models import (Chunk, ChunkEmbedding, ChunkOccurrence, DocumentObject,
    DocumentReference, DocumentRepresentation, EmbeddingProfile, Grant,
    GrantCapture, GrantClassification, GrantLexicalIndex, GrantSearchRepresentation,
    IndexedDocument, LexicalDocument, ChunkLexicalIndex, ModelInference)

def _as_date(value):
    if isinstance(value,datetime):return value.date()
    if isinstance(value,date):return value
    if isinstance(value,str):
        try:return date.fromisoformat(value[:10])
        except ValueError:return None
    return None

def temporal_status(record,today:date|None=None)->str:
    """Devuelve open/upcoming/closed/unknown; cancelaciones son oficiales.

    El indicador de plazo indefinido no sustituye al estado temporal. Una sola
    fecha aporta solo esa frontera, salvo que el estado oficial confirme apertura.
    """
    today=today or date.today(); get=(lambda k:getattr(record,k,None)) if not isinstance(record,dict) else record.get
    official=str(get('official_status') or get('status') or '').strip().casefold()
    if any(x in official for x in ('cancel','anulad','revocad','retirad','desierta')):return 'closed'
    opening=_as_date(get('opening_at') or get('opening_date')); closing=_as_date(get('closing_at') or get('closing_date'))
    if opening and opening>today:return 'upcoming'
    if closing and closing<today:return 'closed'
    explicitly_open=official in {'open','abierta','abierto','open for submission','active','activo'}
    if explicitly_open:
        if opening and opening>today:return 'upcoming'
        if closing and closing<today:return 'closed'
        return 'open'
    if opening and closing:return 'open' if opening<=today<=closing else ('upcoming' if today<opening else 'closed')
    return 'unknown'

def officially_cancelled(record)->bool:
    get=(lambda k:getattr(record,k,None)) if not isinstance(record,dict) else record.get
    official=str(get('official_status') or get('status') or '').strip().casefold()
    return any(x in official for x in ('cancel','anulad','revocad','retirad','desierta'))

def _fingerprint(value):return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest()
def resolve_characterization(session, grant, application=None):
    """Devuelve solo el resultado de clasificación vigente y compatible."""
    context={k:getattr(grant,k) for k in ('title','description','program','awarding_body','official_status','budget_amount','official_url')}
    context.update(grant.source_metadata or {})
    config_fp=''
    if application:
        limits=application.inference.per_role.get('classification',{})
        config_fp=_fingerprint({'model':application.models.classification,'prompt':'agent-001-v2',
            'context_tokens':limits.get('context_tokens',application.inference.context_tokens),
            'max_output_tokens':limits.get('max_output_tokens',application.inference.max_output_tokens)})
    query=select(GrantClassification).where(GrantClassification.grant_id==grant.id,
        GrantClassification.context_fingerprint==_fingerprint(context),GrantClassification.prompt_version=='agent-001-v2',
        GrantClassification.classifier_version=='agent-001-v2',GrantClassification.status=='complete',
        GrantClassification.configuration_fingerprint==config_fp)
    rows=list(session.scalars(query.order_by(GrantClassification.created_at.desc())))
    if application:
        model=application.models.classification
        for row in rows:
            inference=session.get(ModelInference,row.inference_id) if row.inference_id else None
            if (row.model_id==model or row.model_id.startswith(model+'@')) and inference and inference.status=='complete' and inference.effective_model==row.model_id:
                return row
        return None
    return rows[0] if rows else None
def _status(total,ready):return 'unknown' if total==0 else ('ready' if ready==total else ('missing' if ready==0 else 'partial'))

def preparation_status(session,grant_id,*,application=None,storage=None):
    grant=session.get(Grant,grant_id)
    if grant is None:raise KeyError(f'Convocatoria inexistente: {grant_id}')
    capture=session.scalar(select(GrantCapture).where(GrantCapture.grant_id==grant_id).order_by(GrantCapture.version.desc(),GrantCapture.captured_at.desc()).limit(1))
    base={'temporal_state':temporal_status(grant),'official_cancellation':officially_cancelled(grant),'discovery':'ready' if grant.official_id else 'partial'}
    if capture is None:return {**base,'capture_id':None,'acquisition':'missing','document_coverage':'unknown','regulatory_coverage':'unknown','known_references':0,'downloaded_documents':0,'pending_external_references':0,'processed_documents':0,'processing':'missing','chunks':0,'fragmentation':'missing','lexical_chunks':0,'lexical_index':'missing','vector_chunks':0,'vector_index':'missing','characterization':'missing','documentary_investigation':'unavailable','errors':[],'limitations':['No existe captura adquirida.']}
    refs=list(session.scalars(select(DocumentReference).where(DocumentReference.capture_id==capture.id)))
    downloaded_refs=[];errors=[];pending=0
    for ref in refs:
        if not ref.object_id:
            if ref.url:pending+=1
            continue
        obj=session.get(DocumentObject,ref.object_id)
        if obj and (storage is None or storage.verify_path(obj.original_path,obj.sha256,obj.size_bytes)):downloaded_refs.append((ref,obj))
        else:errors.append(f'objeto_ausente_o_hash_invalido:{ref.id}')
    object_ids={obj.id for _,obj in downloaded_refs}
    processing=application.processing.model_dump() if application else {'processor':'docling','version':'2','options':{}}
    processing_hash=_fingerprint({**processing.get('options',{}),'processor':processing['processor'],'version':processing['version']})
    reps=list(session.scalars(select(DocumentRepresentation).where(DocumentRepresentation.object_id.in_(object_ids or {'__none__'}),DocumentRepresentation.processor==processing['processor'],DocumentRepresentation.version==str(processing['version']),DocumentRepresentation.config_hash==processing_hash)))
    valid_rep_ids=set()
    for rep in reps:
        path=(storage.root/rep.path) if storage else None
        if path is None or not path.is_file():errors.append(f'representacion_ausente:{rep.id}');continue
        if sha256(path.read_bytes()).hexdigest()!=rep.content_sha256:errors.append(f'representacion_hash_invalido:{rep.id}');continue
        valid_rep_ids.add(rep.id)
    indexed=list(session.scalars(select(IndexedDocument).where(IndexedDocument.representation_id.in_(valid_rep_ids or {'__none__'}))))
    indexed_by_rep={x.representation_id:x for x in indexed};indexed_ids={x.id for x in indexed}
    if application:
        from ..rag.chunking import ChunkingConfig
        chunking=application.chunking
        active_chunk_version=ChunkingConfig(target_tokens=chunking.target_tokens,max_tokens=chunking.max_tokens,
          overlap_tokens=chunking.overlap_tokens).fingerprint
    else:active_chunk_version=None
    chunk_query=select(Chunk).where(Chunk.indexed_document_id.in_(indexed_ids or {'__none__'}))
    if active_chunk_version:chunk_query=chunk_query.where(Chunk.chunking_version==active_chunk_version)
    chunks=list(session.scalars(chunk_query))
    current_occurrences=list(session.scalars(select(ChunkOccurrence).where(ChunkOccurrence.capture_id==capture.id,ChunkOccurrence.reference_id.in_({r.id for r in refs} or {'__none__'}))))
    occurrence_ids={o.chunk_id for o in current_occurrences};accessible={c.id for c in chunks}&occurrence_ids
    lexical_chunk_ids=set(session.scalars(select(ChunkLexicalIndex.chunk_id).where(ChunkLexicalIndex.chunk_id.in_(accessible or {'__none__'}))))
    lexical_chunks={c.id for c in chunks if c.id in accessible and c.id in lexical_chunk_ids}
    profile_ids=set()
    if application:
        expected={'model':application.embedding.model,'revision':application.embedding.revision,'dimensions':application.embedding.dimensions,
          'normalization':application.embedding.normalization,'dtype':application.embedding.dtype,'document_prefix':application.embedding.document_prefix,
          'length_policy':application.embedding.length_policy,'max_sequence_length':application.embedding.max_sequence_length}
        for profile in session.scalars(select(EmbeddingProfile)):
            if all(v is None or profile.config.get(k)==v for k,v in expected.items()):profile_ids.add(profile.id)
    vector_chunks=set()
    if profile_ids:
        for emb in session.scalars(select(ChunkEmbedding).where(ChunkEmbedding.profile_id.in_(profile_ids),ChunkEmbedding.chunk_id.in_(accessible or {'__none__'}))):
            prof=session.get(EmbeddingProfile,emb.profile_id)
            if prof and emb.dtype=='float32' and emb.dimensions==prof.dimensions and len(emb.vector_blob)==4*prof.dimensions:
                import numpy as np
                vec=np.frombuffer(emb.vector_blob,dtype=np.float32)
                if np.isfinite(vec).all() and (not emb.normalized or abs(float(np.linalg.norm(vec))-1)<1e-4):vector_chunks.add(emb.chunk_id)
    compatible=resolve_characterization(session,grant,application) is not None
    # Una convocatoria puede descubrirse por metadatos aunque todavía no tenga LLM.
    search_rep=session.scalar(select(GrantSearchRepresentation.id).where(GrantSearchRepresentation.grant_id==grant_id).limit(1))
    search_lex=bool(session.scalar(select(GrantLexicalIndex.id).where(GrantLexicalIndex.grant_id==grant_id).limit(1)))
    tech='ready' if capture.technical_status in {'acquired','completed','complete'} else capture.technical_status
    all_refs_downloaded=bool(refs) and len(downloaded_refs)==len(refs)
    # Cada referencia descargada debe poder llegar a un chunk actual, léxico y vectorial.
    occurrence_map={}
    for occ in current_occurrences:occurrence_map.setdefault(occ.reference_id,set()).add(occ.chunk_id)
    reps_by_object={rep.object_id:rep.id for rep in reps if rep.id in valid_rep_ids}
    refs_have_chunks=all(r.object_id and r.object_id in reps_by_object and reps_by_object[r.object_id] in indexed_by_rep
        and any(c.indexed_document_id==indexed_by_rep[reps_by_object[r.object_id]].id and c.id in occurrence_map.get(r.id,set()) for c in chunks) for r in refs) if refs else False
    fully_indexed=bool(accessible) and accessible.issubset(lexical_chunks) and accessible.issubset(vector_chunks)
    investigable=all_refs_downloaded and refs_have_chunks and fully_indexed
    limitations=[]
    if not refs:limitations.append('La fuente no proporcionó referencias documentales; no se infiere ausencia de requisitos.')
    if pending:limitations.append(f'{pending} referencias externas siguen pendientes.')
    return {**base,'capture_id':capture.id,'acquisition':tech,'document_coverage':capture.document_coverage or 'unknown','regulatory_coverage':capture.regulatory_coverage or 'unknown',
      'known_references':len(refs),'downloaded_documents':len(downloaded_refs),'pending_external_references':pending,
      'processed_documents':len(valid_rep_ids),'processing':_status(len(object_ids),len(valid_rep_ids)),
      'chunks':len(accessible),'fragmentation':_status(len(indexed_ids),len({c.indexed_document_id for c in chunks if c.id in accessible})),
      'lexical_chunks':len(lexical_chunks),'lexical_index':_status(len(accessible),len(lexical_chunks)),
      'vector_chunks':len(vector_chunks),'vector_index':_status(len(accessible),len(vector_chunks)),
      'characterization':'ready' if compatible else 'missing','search_representation':'ready' if search_rep else 'missing','discovery':'ready' if search_rep and search_lex else 'partial',
      'documentary_investigation':'ready' if investigable else ('unavailable' if not refs else 'partial'),'errors':errors,'limitations':limitations}
