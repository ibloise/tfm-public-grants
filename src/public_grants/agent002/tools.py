"""Herramientas acotadas del evaluador documental."""
from __future__ import annotations
import hashlib,json,re,sqlite3
from datetime import datetime,timezone
from pathlib import Path

from ..rag.evidence import TokenEstimator
from ..rag.applicability import classify_applicability


def _json(value,default):
    if not value:return default
    try:return json.loads(value)
    except (ValueError,TypeError):return default


class EvaluationTools:
    def __init__(self,*,corpus,store,evaluation_id,source,call_id,call_context,retriever,memory,
                 objective='',context_window=8192,max_generation_tokens=1200):
        from ..rag.evidence import EvidenceSelectionConfig,EvidenceSelector
        from ..rag.index import RAGIndex
        self.corpus=Path(corpus).resolve();self.store=store;self.evaluation_id=evaluation_id
        self.source=str(source);self.call_id=str(call_id);self.call_context=call_context
        self.retriever=retriever;self.memory=memory;self.rag=RAGIndex(self.corpus,read_only=True)
        self.token_estimator=TokenEstimator();self.evidence_read_budget=3000
        self.objective=objective;self.context_window=context_window;self.max_generation_tokens=max_generation_tokens
        self.evidence_by_id={};self.evidence_keys={}
        for item in store.evidences(evaluation_id):
            evidence_id=item.get('evidence_id')
            key=item.get('identity_key')
            if evidence_id and key:
                self.evidence_by_id[evidence_id]=item;self.evidence_keys[key]=evidence_id
        self.searches={}

    def restore_actions(self,actions):
        for row in actions:
            if row.get('action')=='search_evidence' and row.get('status')=='completed':
                query=row.get('arguments',{}).get('query')
                if query:self.searches[self._query_key(query)]=list(row.get('result',{}).get('evidence_ids',[]))

    @staticmethod
    def _query_key(query):return hashlib.sha256(' '.join(query.casefold().split()).encode()).hexdigest()

    def _available_evidence_budget(self,extra=''):
        memory_projection={'findings':[{'id':x.get('id'),'statement':x.get('statement'),
            'obligation':x.get('obligation'),'evidence_count':len(x.get('evidence_ids',[]))}
            for x in self.memory.get('findings',[])[-20:]],
            'pending_questions':self.memory.get('pending_questions',[])[:20],
            'contradictions':self.memory.get('contradictions',[])[:10]}
        call_context=getattr(self.call_context,'to_dict',lambda:self.call_context)()
        fixed=self.token_estimator.count(json.dumps({'instruction':'document investigation actions',
            'objective':self.objective,'call_context':call_context,'memory':memory_projection,
            'extra':extra},ensure_ascii=False)) + 700
        return min(self.evidence_read_budget,self.context_window-self.max_generation_tokens-512-fixed)

    def search_evidence(self,query,top_k=5):
        from ..rag.evidence import EvidenceSelectionConfig,EvidenceSelector
        from ..rag.retrieval import RetrievalQuery,RetrievalScope
        key=self._query_key(query)
        if key in self.searches:
            return {'repeated':True,'message':'Consulta repetida. Revisa las evidencias previas o formula una búsqueda distinta.',
                    'evidence_ids':self.searches[key]}
        scope=RetrievalScope(calls=((self.source,self.call_id),))
        retrieval=self.retriever.retrieve(RetrievalQuery(query,scope=scope,top_k=top_k,
            max_occurrences_per_hit=10,call_context=self.call_context))
        # Reserva el contexto fijo y de trabajo antes de asignar presupuesto a contenido documental.
        budget=self._available_evidence_budget(query)
        if budget<128:
            return {'query':query,'evidence':[],'evidence_ids':[],'candidate_count':0,
                'limitations':['Contexto insuficiente para agregar evidencia sin exceder la ventana; no se truncó el contenido.'],
                'empty_reason':'context_budget_exhausted','token_budget_available':max(0,budget)}
        bundle=EvidenceSelector(config=EvidenceSelectionConfig(max_evidence=top_k,
            token_budget=budget)).select(retrieval,purpose='agent-002-document-investigation')
        rows=[]
        for selected in bundle.data.get('evidence',[]):
            applicability=(selected.get('retrieval') or {}).get('call_applicability')
            if applicability:selected['applicability']=applicability
            rows.append(self._for_model(self._register(selected,origin='search')))
        ids=[item['evidence_id'] for item in rows]
        if ids and any(previous and set(previous)==set(ids) for previous in self.searches.values()):
            self.searches[key]=ids
            return {'query':query,'evidence_ids':ids,'repeated':True,
                'message':'La búsqueda devuelve las mismas evidencias que una búsqueda anterior; consulta las evidencias existentes.'}
        self.searches[key]=ids
        return {'query':query,'evidence':rows,'evidence_ids':ids,
                'candidate_count':bundle.data.get('retrieval',{}).get('candidate_count',len(rows)),
                'limitations':bundle.data.get('limitations',[]),'empty_reason':bundle.data.get('empty_reason')}

    def read_evidence(self,evidence_ids):
        missing=[item for item in evidence_ids if item not in self.evidence_by_id]
        if missing:raise KeyError(f'Evidencias no disponibles en esta evaluación: {missing}')
        budget=max(0,self._available_evidence_budget('read_evidence'))
        selected=[];omitted=[];used=0
        for eid in evidence_ids:
            item=self._for_model(self.evidence_by_id[eid]);tokens=self.token_estimator.count(json.dumps(item,ensure_ascii=False))
            if len(selected)<4 and used+tokens<=budget:selected.append(eid);used+=tokens
            else:omitted.append(eid)
        return {'evidence':[self._for_model(self.evidence_by_id[item]) for item in selected],
            'omitted_evidence_ids':omitted,'token_estimate':used,
            'message':'Resultados paginados por presupuesto; solicita los IDs omitidos en otra llamada.' if omitted else None}

    def expand_evidence(self,evidence_id):
        if evidence_id not in self.evidence_by_id:raise KeyError(f'Evidencia desconocida: {evidence_id}')
        original=self.evidence_by_id[evidence_id]
        chunk_id=(original.get('chunk_ids') or [None])[0]
        if not chunk_id:raise ValueError('La evidencia no contiene un chunk expandible.')
        with self.rag.connect() as db:
            center=db.execute('SELECT indexed_document_id,position FROM chunks WHERE chunk_id=?',(chunk_id,)).fetchone()
            if not center:raise KeyError(f'El chunk ya no existe en el índice actual: {chunk_id}')
            rows=[dict(row) for row in db.execute('''SELECT c.*,d.language AS document_language,
                o.capture_id,o.corpus_document_id,o.relation,o.provenance_json
                FROM chunks c JOIN indexed_documents d ON d.document_id=c.indexed_document_id
                JOIN chunk_occurrences o ON o.chunk_id=c.chunk_id
                WHERE c.indexed_document_id=? AND c.position BETWEEN ? AND ?
                  AND o.source=? AND o.source_id=? ORDER BY c.position,o.capture_id''',
                (center['indexed_document_id'],max(0,center['position']-2),center['position']+2,
                 self.source,self.call_id))]
        budget=max(0,self._available_evidence_budget('expand_evidence'))
        neighbors=[];omitted=[];seen=set()
        for row in rows:
            if row['chunk_id']==chunk_id or row['chunk_id'] in seen:continue
            seen.add(row['chunk_id'])
            item=self._from_chunk_row(row,origin='expand',expanded_from=evidence_id)
            item['applicability']=classify_applicability(item,self.call_context)
            formatted=self._for_model(self._register(item,origin='expand',expanded_from=evidence_id))
            estimate=sum(self.token_estimator.count(json.dumps(x,ensure_ascii=False)) for x in neighbors)
            if len(neighbors)>=4 or estimate+self.token_estimator.count(json.dumps(formatted,ensure_ascii=False))>budget:
                omitted.append(formatted['evidence_id']);continue
            neighbors.append(formatted)
        return {'evidence_id':evidence_id,'expanded_evidence':neighbors,
                'omitted_evidence_ids':omitted,'token_estimate':sum(self.token_estimator.count(json.dumps(x,ensure_ascii=False)) for x in neighbors),
                'message':('No se encontraron chunks adyacentes asociados a la convocatoria.' if not neighbors and not omitted
                    else 'Ampliación paginada; solicita los IDs omitidos con read_evidence.' if omitted else None)}

    def read_memory(self, finding_ids=None, offset=0, limit=20):
        findings=self.memory.get('findings',[])
        if finding_ids is not None:
            if not isinstance(finding_ids,list) or any(not isinstance(x,str) for x in finding_ids):
                raise ValueError('finding_ids debe ser una lista de IDs.')
            selected=[x for x in findings if x.get('id') in finding_ids]
        else:
            if not isinstance(offset,int) or offset<0 or not isinstance(limit,int) or not 1<=limit<=50:
                raise ValueError('offset/limit inválidos; limit debe estar entre 1 y 50.')
            selected=findings[offset:offset+limit]
        return {'finding_count':len(findings), 'findings':selected,
            'offset':offset,'returned_count':len(selected),
            'pending_question_count':len(self.memory.get('pending_questions',[])),
            'contradiction_count':len(self.memory.get('contradictions',[])),
            'coverage_limitation_count':len(self.memory.get('coverage_limitations',[]))}

    def update_memory(self,changes):
        if not isinstance(changes,dict):raise ValueError('changes debe ser un objeto.')
        findings={item['id']:item for item in self.memory.get('findings',[])}
        retired=changes.get('retire_findings',[])
        if not isinstance(retired,list) or any(not isinstance(x,str) for x in retired):
            raise ValueError('retire_findings debe ser una lista de IDs.')
        retired_ids=list(dict.fromkeys(retired))
        if any(finding_id not in findings for finding_id in retired_ids):
            raise ValueError('No se puede retirar un hallazgo inexistente.')
        for finding_id in retired_ids: findings.pop(finding_id)
        updates=changes.get('findings',changes.get('upsert_findings',[]))
        if not isinstance(updates,list):raise ValueError('findings debe ser una lista.')
        current_max=max([int(match.group(1)) for key in findings
            if (match:=re.fullmatch(r'F(\d+)',key))]+[0])
        next_number=max(int(self.memory.get('finding_sequence',0)),current_max)+1
        added=[];used_ids={x['id'] for x in self.memory.get('findings',[])}|set(self.memory.get('retired_finding_ids',[]))
        validated=[]
        for item in updates:
            if not isinstance(item,dict) or not isinstance(item.get('statement'),str) or not item['statement'].strip():
                raise ValueError('Cada hallazgo requiere statement no vacío.')
            evidence_ids=item.get('evidence_ids',[])
            if not isinstance(evidence_ids,list) or not evidence_ids or any(not isinstance(x,str) or x not in self.evidence_by_id for x in evidence_ids):
                raise ValueError('Los hallazgos solo pueden citar evidence_ids registrados en esta evaluación.')
            obligation=item.get('obligation','unknown')
            if obligation not in {'mandatory','optional','conditional','unknown'}:
                raise ValueError(f'Obligation no admitida: {obligation}')
            kind=item.get('kind','requirement')
            if kind not in {'requirement','condition','exception','other'}:
                raise ValueError(f'Categoría de hallazgo no admitida: {kind}')
            finding_id=item.get('id')
            if finding_id is None:
                finding_id=f'F{next_number:03d}';next_number+=1
            if not isinstance(finding_id,str) or not re.fullmatch(r'F\d{3,}',finding_id):
                raise ValueError('El ID del hallazgo debe seguir el formato F001.')
            if finding_id in used_ids and finding_id not in findings:
                raise ValueError(f'No se puede reutilizar un identificador retirado: {finding_id}')
            if finding_id in used_ids and finding_id not in {x['id'] for x in self.memory.get('findings',[])}:
                raise ValueError(f'Identificador repetido en la actualización: {finding_id}')
            if any(x['id']==finding_id for x in validated):raise ValueError(f'Identificador duplicado: {finding_id}')
            prior=findings.get(finding_id,{})
            finding={'id':finding_id,'statement':item['statement'].strip(),
                'kind':kind,'obligation':obligation,
                'conditions':_strings(item.get('conditions',[])),
                'exceptions':_strings(item.get('exceptions',[])),
                'evidence_ids':list(dict.fromkeys(evidence_ids)),
                'verification_status':'unverified','created_at':prior.get('created_at') or _now(),
                'updated_at':_now() if prior else None}
            validated.append(finding)
            match=re.fullmatch(r'F(\d+)',finding_id)
            if match:current_max=max(current_max,int(match.group(1)))
        pending=_strings(changes['pending_questions']) if 'pending_questions' in changes else self.memory.get('pending_questions',[])
        contradictions=_strings(changes['contradictions']) if 'contradictions' in changes else self.memory.get('contradictions',[])
        limitations=_strings(changes['coverage_limitations']) if 'coverage_limitations' in changes else self.memory.get('coverage_limitations',[])
        coverage_status=changes.get('coverage_status',self.memory.get('coverage_status','unknown'))
        if coverage_status not in {'sufficient','insufficient','unknown'}:
            raise ValueError('coverage_status debe ser sufficient, insufficient o unknown.')
        for finding in validated:findings[finding['id']]=finding;added.append(finding['id'])
        self.memory['pending_questions']=pending
        self.memory['contradictions']=contradictions
        self.memory['coverage_limitations']=limitations
        self.memory['coverage_status']=coverage_status
        self.memory['findings']=sorted(findings.values(),key=lambda x:x['id'])
        self.memory['retired_finding_ids']=list(dict.fromkeys(self.memory.get('retired_finding_ids',[])+retired_ids))
        self.memory['finding_sequence']=max(int(self.memory.get('finding_sequence',0)),current_max,next_number-1)
        return {'findings_registered':added,'findings_retired':retired_ids,
            'finding_count':len(self.memory['findings']),
            'pending_question_count':len(self.memory.get('pending_questions',[]))}

    def _register(self,item,*,origin,expanded_from=None):
        identity_key=hashlib.sha256(json.dumps({'chunks':item.get('chunk_ids'),
            'representation_sha256':item.get('representation_sha256'),
            'text_fingerprint':item.get('text_fingerprint')},sort_keys=True,separators=(',',':')).encode()).hexdigest()
        existing=self.evidence_keys.get(identity_key)
        if existing:return self.evidence_by_id[existing]
        index=len(self.evidence_by_id)+1;evidence_id=f'E{index:03d}'
        saved={**item,'evidence_id':evidence_id,'identity_key':identity_key,
            'origin':origin,'expanded_from':expanded_from}
        self.store.append_evidence(self.evaluation_id,saved)
        self.evidence_by_id[evidence_id]=saved;self.evidence_keys[identity_key]=evidence_id
        return saved

    @staticmethod
    def _for_model(item):
        refs=[]
        for ref in item.get('document_references',[]):
            provenance=ref.get('provenance') or {}
            refs.append({'source':ref.get('source'),'source_id':ref.get('source_id'),
                'reference':ref.get('reference') or provenance.get('reference') or provenance.get('variant_reference'),
                'file_name':ref.get('file_name') or provenance.get('file_name') or provenance.get('nombreFic')})
        locator=item.get('locator') or {}
        result={'evidence_id':item['evidence_id'],'text':item.get('text',''),
            'context_text':item.get('context_text',''),
            'section_hierarchy':item.get('section_hierarchy') or locator.get('section_hierarchy',[]),
            'locator':{'label':locator.get('label'),'section':locator.get('section')},
            'page_start':item.get('page_start'),'page_end':item.get('page_end'),
            'block_type':item.get('block_type'),'document_references':refs}
        applicability=item.get('applicability')
        if applicability:
            result['applicability']={k:applicability.get(k) for k in ('classification','basis','directly_applicable')}
        return result

    def _from_chunk_row(self,row,*,origin,expanded_from=None):
        occurrence={'source':self.source,'source_id':self.call_id,'capture_id':row.get('capture_id'),
            'corpus_document_id':row.get('corpus_document_id'),'relation':row.get('relation'),
            'provenance':_json(row.get('provenance_json'),{})}
        return {'chunk_ids':[row['chunk_id']],'document_id':row['indexed_document_id'],
            'text':row['text'],'context_text':row['context_text'],'block_type':row['block_type'],
            'representation_type':row['representation_type'],'representation_sha256':row['representation_sha256'],
            'text_fingerprint':hashlib.sha256(row['text'].encode()).hexdigest(),
            'locator':_json(row['locator_json'],{}),'section_hierarchy':_json(row['section_hierarchy_json'],[]),
            'page_start':row['page_start'],'page_end':row['page_end'],'document_language':row.get('document_language'),
            'document_references':[{'source':self.source,'source_id':self.call_id,
                'capture_id':row.get('capture_id'),'corpus_document_id':row.get('corpus_document_id'),
                'relation':row.get('relation'),'provenance':occurrence['provenance']}],
            'occurrences':[occurrence],'retrieval':{},'origin':origin,'expanded_from':expanded_from}


def _strings(value):
    if not isinstance(value,list):raise ValueError('El valor debe ser una lista de textos.')
    if any(not isinstance(item,str) for item in value):raise ValueError('La lista solo puede contener textos.')
    return list(dict.fromkeys(item.strip() for item in value if item.strip()))


def _now():return datetime.now(timezone.utc).isoformat()
