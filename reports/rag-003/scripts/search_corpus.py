"""Ejecuta un conjunto reproducible de consultas exploratorias sobre una copia."""
import json, sys
from dataclasses import asdict
from public_grants.rag import LexicalRetriever, RetrievalQuery, RetrievalScope

root = sys.argv[1]
retriever = LexicalRetriever(root)
cases = [
    ('bdns-beneficiarios','beneficiarios subvención importe máximo',('bdns','945390'),()),
    ('bdns-plazo','plazo de solicitud convocatoria',('bdns','945390'),()),
    ('bdns-costes','50% financiación coste proyecto',('bdns','945390'),()),
    ('bdns-justificacion','justificación tres meses desviación presupuestaria',('bdns','945390'),()),
    ('bdns-entidades','organizaciones beneficiarias sindicales empresariales',('bdns','945390'),()),
    ('sedia-eligibility','eligible applicants funding conditions',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-rate','maximum funding rate',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-consortium','consortium member countries',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-duration','duration of project in months',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-deadline','call deadline submission',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-exceptions','funding conditions exceptions',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-budget','budget financial support',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-reporting','reporting obligations payment',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),()),
    ('sedia-variant-en','eligible applicants',('sedia','HORIZON-CL6-2027-02-FARM2FORK-03'),('en',)),
    ('global-ai','AI eligibility deadline',None,()),
]
output=[]
for name,text,call,variant_languages in cases:
    scope=RetrievalScope(calls=(call,) if call else (),
                         variant_languages=variant_languages)
    result=retriever.retrieve(RetrievalQuery(text,scope,top_k=3,max_occurrences_per_hit=3))
    output.append({'name':name,'original_query':result.original_query,
        'executed_query':result.executed_query,'scope':asdict(result.scope),
        'elapsed_ms':result.elapsed_ms,'retriever':result.retriever,
        'configuration':result.configuration,'hits':[{
            'rank':hit.rank,'chunk_id':hit.chunk_id,'document_id':hit.document_id,
            'score':hit.score,'score_order':hit.score_order,
            'text':hit.text[:900],'text_truncated':len(hit.text)>900,
            'context_text':hit.context_text,'block_type':hit.block_type,
            'locator':hit.locator,'document_page_start':hit.document_page_start,
            'document_page_end':hit.document_page_end,
            'representation_type':hit.representation_type,
            'representation_sha256':hit.representation_sha256,
            'document_language':hit.document_language,
            'occurrence_count':hit.occurrence_count,
            'occurrences_truncated':hit.occurrences_truncated,
            'occurrences':hit.occurrences,
        } for hit in result.hits]})
print(json.dumps({'corpus_copy':root,'queries':output},ensure_ascii=False,indent=2))
