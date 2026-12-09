"""Primitivas compartidas de memoria de investigación."""
from __future__ import annotations
import hashlib,json,re
from datetime import datetime,timezone

class InvestigationToolSupport:
    def restore_actions(self, actions):
        for row in actions:
            name=row.get('action');result=row.get('result') or {}
            if name in {'search_evidence','read_evidence','expand_evidence'} and row.get('status') in {'completed','repeated'}:
                self.research_actions_since_update+=1
            if name=='update_memory' and row.get('status')=='completed':
                self.research_actions_since_update=0;self.searched_evidence_since_update.clear()
            if name=='search_evidence' and row.get('status') in {'completed','repeated'}:
                query=row.get('arguments',{}).get('query');ids=list(result.get('evidence_ids',[]))
                if query:self.searches[self._query_key(query)]=ids
                self.search_history.append({'query':query or '', 'evidence_ids':ids,
                    'new_evidence_count':len(set(ids)-self.seen_search_evidence),
                    'overlap_ratio':_overlap(ids,self.seen_search_evidence)})
                self.seen_search_evidence.update(ids)
            if name=='read_evidence' and row.get('status') in {'completed','repeated'}:
                ids=row.get('arguments',{}).get('evidence_ids',[])
                if ids:self.read_evidence_sets.append(set(ids))

    @staticmethod
    def _query_key(query):return hashlib.sha256(" ".join(query.casefold().split()).encode()).hexdigest()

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


    def read_evidence(self,evidence_ids):
            missing=[item for item in evidence_ids if item not in self.evidence_by_id]
            if missing:raise KeyError(f'Evidencias no disponibles en esta evaluación: {missing}')
            ids=list(dict.fromkeys(evidence_ids));requested=set(ids)
            if requested and any(_overlap(requested,prior)>=0.8 for prior in self.read_evidence_sets):
                self._record_research_action(ids)
                return {'repeated':True,'evidence_ids':ids,'evidence':[],
                    'message':'Estas evidencias ya se leyeron; registra hallazgos o finaliza.'}
            self.read_evidence_sets.append(requested)
            self._record_research_action(ids)
            budget=max(0,self._available_evidence_budget('read_evidence'))
            selected=[];omitted=[];used=0
            for eid in evidence_ids:
                item=self._for_model(self.evidence_by_id[eid]);tokens=self.token_estimator.count(json.dumps(item,ensure_ascii=False))
                if len(selected)<4 and used+tokens<=budget:selected.append(eid);used+=tokens
                else:omitted.append(eid)
            return {'repeated':False,'evidence_ids':ids,
                'evidence':[self._for_model(self.evidence_by_id[item]) for item in selected],
                'omitted_evidence_ids':omitted,'token_estimate':used,
                'message':'Resultados paginados por presupuesto; solicita los IDs omitidos en otra llamada.' if omitted else None}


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
            before=_memory_projection(self.memory)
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
                    signature=_finding_signature({'statement':item['statement'].strip(),'kind':kind,
                        'obligation':obligation,'conditions':_strings(item.get('conditions',[])),
                        'exceptions':_strings(item.get('exceptions',[])),'evidence_ids':list(dict.fromkeys(evidence_ids))})
                    finding_id=next((prior['id'] for prior in findings.values()
                        if _finding_signature(prior)==signature),None)
                    if finding_id is None:finding_id=f'F{next_number:03d}';next_number+=1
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
            after=_memory_projection(self.memory)
            changed_fields=[key for key in before if before[key]!=after[key]]
            material_change=bool(changed_fields)
            if material_change:
                self.research_actions_since_update=0;self.searched_evidence_since_update.clear()
            return {'findings_registered':added,'findings_retired':retired_ids,
                'finding_count':len(self.memory['findings']),
                'pending_question_count':len(self.memory.get('pending_questions',[])),
                'material_change':material_change,'changed_fields':changed_fields,'repeated':not material_change}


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

    def progress_summary(self):
            return {'research_actions_since_memory_update':self.research_actions_since_update,
                'available_evidence_ids':list(self.evidence_by_id)[-24:],
                'new_evidence_ids_since_memory_update':sorted(self.searched_evidence_since_update)[-12:],
                'recent_searches':[{'query':row['query'][:120],'new_evidence_count':row['new_evidence_count'],
                    'overlap_ratio':round(row['overlap_ratio'],2),'evidence_ids':row['evidence_ids'][:8]}
                    for row in self.search_history[-6:]]}

    def _record_research_action(self,evidence_ids=()):
            self.research_actions_since_update+=1
            self.searched_evidence_since_update.update(evidence_ids)


def _strings(value):
    if not isinstance(value,list):raise ValueError('El valor debe ser una lista de textos.')
    if any(not isinstance(item,str) for item in value):raise ValueError('La lista solo puede contener textos.')
    return list(dict.fromkeys(item.strip() for item in value if item.strip()))


def _finding_signature(item):
    return (" ".join(str(item.get('statement') or '').casefold().split()),item.get('kind','requirement'),
        item.get('obligation','unknown'),tuple(sorted(_strings(item.get('conditions',[])))),
        tuple(sorted(_strings(item.get('exceptions',[])))),tuple(sorted(set(item.get('evidence_ids',[])))))


def _memory_projection(memory):
    findings=[]
    for item in memory.get('findings',[]):
        findings.append({key:item.get(key) for key in ('id','statement','kind','obligation','verification_status')})
        findings[-1].update(conditions=sorted(_strings(item.get('conditions',[]))),
            exceptions=sorted(_strings(item.get('exceptions',[]))),
            evidence_ids=sorted(set(item.get('evidence_ids',[]))))
    return {'findings':sorted(findings,key=lambda item:item.get('id') or ''),
        'retired_finding_ids':sorted(set(memory.get('retired_finding_ids',[]))),
        'pending_questions':sorted(_strings(memory.get('pending_questions',[]))),
        'contradictions':sorted(_strings(memory.get('contradictions',[]))),
        'coverage_limitations':sorted(_strings(memory.get('coverage_limitations',[]))),
        'coverage_status':memory.get('coverage_status','unknown')}


def _now():return datetime.now(timezone.utc).isoformat()

def _overlap(evidence_ids,prior_ids):
    current=set(evidence_ids)
    if not current:return 0.0
    return len(current & set(prior_ids))/len(current)
