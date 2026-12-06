#!/usr/bin/env python3
"""Smoke lexical de ámbito de convocatoria; no carga embeddings ni LLM."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))

from public_grants.call_context import resolve_call_context
from public_grants.extraction import load_field_catalog
from public_grants.rag.evidence import EvidenceSelector
from public_grants.rag.retrieval import LexicalRetriever, RetrievalQuery, RetrievalScope


CASES=(
    ('corpus_exp001','sedia','HORIZON-HLTH-2027-03-TOOL-08','expected_grants'),
    ('corpus_exp001','sedia','HORIZON-CL6-2027-02-FARM2FORK-01','topic_budget'),
    ('corpus_exp001','sedia','HORIZON-MISS-2027-05-SOIL-02-two-stage','eligible_entity_types'),
    ('corpus_exp001','sedia','HORIZON-CL2-2027-01-TRANSFO-05','project_duration'),
    ('corpus','bdns','945390','total_budget'),
)


def run_smoke():
    if len(CASES)>5 or not any(source=='bdns' for _,source,_,_ in CASES):
        raise RuntimeError('El smoke debe limitarse a cinco pares e incluir BDNS.')
    catalog=load_field_catalog();results=[]
    for corpus,source,identifier,field_id in CASES:
        root=ROOT/corpus
        context=resolve_call_context(root,source,identifier)
        scope=RetrievalScope(calls=((source,identifier),))
        query=' '.join(catalog[field_id].queries)
        retrieved=LexicalRetriever(root).retrieve(RetrievalQuery(query,scope,top_k=30,
            call_context=context))
        bundle=EvidenceSelector().select(retrieved,purpose=f'field:{field_id}')
        evidence=bundle.data.get('evidence',[])
        case={'corpus':corpus,'source':source,'identifier':identifier,'field_id':field_id,
            'call_context':context.to_dict(),'retriever':retrieved.retriever,
            'query':retrieved.original_query,'query_count':1,'hits_returned':len(retrieved.hits),
            'identity_candidates':(retrieved.configuration.get('identity_retrieval') or {}).get('candidates_found',0),
            'applicability_counts':{},'selected_evidence_count':len(evidence),
            'selected_evidence_ids':[item['evidence_id'] for item in evidence],
            'bundle_fingerprint':bundle.data['identity']['content_fingerprint'],
            'selected_target_row_excerpt':False,'target_row_chunk_id':None,
            'excluded_other_topic_count':sum(item.get('decision')=='excluded_other_topic'
                for item in bundle.data['selection']['decisions'])}
        for hit in retrieved.hits:
            label=(hit.retrieval_details.get('call_applicability') or {}).get('classification','unclassified')
            case['applicability_counts'][label]=case['applicability_counts'].get(label,0)+1
        if source=='sedia' and identifier=='HORIZON-HLTH-2027-03-TOOL-08' and field_id=='expected_grants':
            selected=next((item for item in evidence if item.get('applicability',{}).get('excerpt_applied')
                and 'expectedGrants' in item.get('text','')),None)
            if selected:
                case['selected_target_row_excerpt']=True
                case['target_row_chunk_id']=selected['chunk_ids'][0]
        results.append(case)
    return {'schema_version':'rag-call-scope-smoke-v1','context_version':'call-context-v1',
        'applicability_version':'call-applicability-v1','max_pairs':5,'executed_pairs':len(results),
        'models_invoked':False,'embedding_generation':False,'index_rebuild':False,'cases':results}


if __name__=='__main__':
    print(json.dumps(run_smoke(),ensure_ascii=False,indent=2))
