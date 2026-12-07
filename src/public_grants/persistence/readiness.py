"""Cálculo verificable de preparación por convocatoria."""
from datetime import date
from sqlalchemy import func, select
from .models import (Chunk, ChunkEmbedding, DocumentObject,
                     DocumentReference, DocumentRepresentation,
                     Grant, GrantCapture, GrantClassification,
                     GrantSearchRepresentation, IndexedDocument, LexicalDocument)

def temporal_status(grant: Grant, today: date|None=None) -> str:
    """Calcula vigencia temporal; no interpreta campos originales como `abierto`."""
    today=today or date.today()
    if grant.indefinite_deadline is True: return 'indefinite'
    opening=grant.opening_at.date() if grant.opening_at else None
    closing=grant.closing_at.date() if grant.closing_at else None
    if opening and today<opening: return 'upcoming'
    if closing and today>closing: return 'closed'
    if opening or closing: return 'open'
    return 'unknown'

def _status(total:int, ready:int)->str:
    if total==0 or ready==0: return 'missing'
    return 'ready' if ready==total else 'partial'

def preparation_status(session, grant_id:str)->dict:
    """Devuelve cobertura derivada de filas enlazadas; no persiste flags duplicados."""
    grant=session.get(Grant,grant_id)
    if grant is None: raise KeyError(f'Convocatoria inexistente: {grant_id}')
    capture_count=session.scalar(select(func.count()).select_from(GrantCapture).where(GrantCapture.grant_id==grant_id)) or 0
    completed_captures=session.scalar(select(func.count()).select_from(GrantCapture).where(GrantCapture.grant_id==grant_id,GrantCapture.technical_status=='completed')) or 0
    object_ids=select(DocumentReference.object_id).where(DocumentReference.grant_id==grant_id,DocumentReference.object_id.is_not(None)).distinct()
    object_count=session.scalar(select(func.count()).select_from(DocumentObject).where(DocumentObject.id.in_(object_ids))) or 0
    successful_reps=select(DocumentRepresentation.object_id).join(DocumentReference,DocumentReference.object_id==DocumentRepresentation.object_id).where(DocumentReference.grant_id==grant_id).distinct()
    processed=session.scalar(select(func.count()).select_from(DocumentObject).where(DocumentObject.id.in_(successful_reps))) or 0
    indexed_ids=select(IndexedDocument.id).join(DocumentRepresentation).join(DocumentReference,DocumentReference.object_id==DocumentRepresentation.object_id).where(DocumentReference.grant_id==grant_id).distinct()
    indexed_count=session.scalar(select(func.count()).select_from(IndexedDocument).where(IndexedDocument.id.in_(indexed_ids))) or 0
    fragmented=session.scalar(select(func.count(func.distinct(Chunk.indexed_document_id))).where(Chunk.indexed_document_id.in_(indexed_ids))) or 0
    lexical=session.scalar(select(func.count(func.distinct(LexicalDocument.indexed_document_id))).where(LexicalDocument.indexed_document_id.in_(indexed_ids))) or 0
    chunk_ids=select(Chunk.id).where(Chunk.indexed_document_id.in_(indexed_ids))
    vectorized=session.scalar(select(func.count(func.distinct(ChunkEmbedding.chunk_id))).where(ChunkEmbedding.chunk_id.in_(chunk_ids))) or 0
    classified=session.scalar(select(func.count()).select_from(GrantClassification).where(GrantClassification.grant_id==grant_id)) or 0
    represented=session.scalar(select(func.count()).select_from(GrantSearchRepresentation).where(GrantSearchRepresentation.grant_id==grant_id)) or 0
    coverage={
      'acquisition': _status(capture_count,completed_captures),
      'document_processing': _status(object_count,processed),
      'fragmentation': _status(indexed_count,fragmented),
      'lexical_index': _status(indexed_count,lexical),
      'vector_index': _status(session.scalar(select(func.count()).select_from(Chunk).where(Chunk.indexed_document_id.in_(indexed_ids))) or 0,vectorized),
      'characterization': 'ready' if classified else 'missing',
      'discovery': 'ready',
      'documentary_investigation': 'ready' if fragmented and lexical else 'missing',
    }
    return coverage
