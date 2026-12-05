#!/usr/bin/env python3
"""Consolida artefactos LITE aunque una infraestructura detenga etapas posteriores."""
import csv, hashlib, json, statistics, subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]; OUT=ROOT/'reports/exp-001-lite'
def read(path): return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines() if x.strip()]
def write_jsonl(path, rows): path.write_text(''.join(json.dumps(x,ensure_ascii=False,sort_keys=True)+'\n' for x in rows),encoding='utf-8')
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def main():
    sample=[r for r in read(OUT/'sample.jsonl') if r.get('sample_role')=='primary']
    refs=read(OUT/'normalized_reference.jsonl'); ref_by={r['annotation_id']:r for r in refs}
    retrieval=read(OUT/'retrieval_results.jsonl')
    # Las salidas bloqueadas permanecen explícitas en el denominador previsto.
    extraction=[]; comparisons=[]; selection=[]
    for row in sample:
        ref=ref_by.get(row['annotation_id'])
        ranked=next((x for x in retrieval if x['sample_id']==row['sample_id']),None)
        candidate_count=len(ranked.get('hits',[])) if ranked else 0
        selection.append({'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
            'status':'not_evaluable_rrf_unavailable','bm25_candidates_before_selection':candidate_count,
            'rrf_candidates_before_selection':None,'selected_evidence_count':None,
            'bundle_fingerprint':None,'reason':'E5 bloqueado por GPU no confirmable; no se ejecutó RRF ni EvidenceSelector.'})
        for model in ('qwen','ministral','luna'):
            extraction.append({'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
                'model':model,'provider':{'qwen':'ollama','ministral':'ollama','luna':'codex-cli'}[model],
                'status':'not_executed','bundle_fingerprint':None,'response_valid':None,
                'reason':'No hay EvidenceBundle RRF congelado; no se inició extracción RAG.'})
            comparisons.append({'sample_id':row['sample_id'],'call_id':row['call_id'],'field_id':row['field_id'],
                'model':model,'context':'rag','comparison_status':'extraction_not_executed',
                'reference_comparability':ref.get('comparability') if ref else 'not_evaluable',
                'reference_state_original':ref.get('original_state') if ref else None,
                'fit_for_comparison':ref.get('fit_for_comparison') if ref else False})
    write_jsonl(OUT/'selection_results.jsonl',selection)
    with (OUT/'selection_metrics.csv').open('w',encoding='utf-8',newline='') as f:
        fields=['field_id','queries_expected','queries_with_bm25_candidates','rrf_evaluable','selector_evaluable','bundle_recall_strict','bundle_recall_extended']
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for field in sorted({r['field_id'] for r in selection}):
            rows=[r for r in selection if r['field_id']==field]
            w.writerow({'field_id':field,'queries_expected':len(rows),'queries_with_bm25_candidates':sum(bool(x['bm25_candidates_before_selection']) for x in rows),'rrf_evaluable':0,'selector_evaluable':0})
        w.writerow({'field_id':'__GLOBAL__','queries_expected':len(selection),'queries_with_bm25_candidates':sum(bool(x['bm25_candidates_before_selection']) for x in selection),'rrf_evaluable':0,'selector_evaluable':0})
    write_jsonl(OUT/'extraction_results.jsonl',extraction)
    with (OUT/'extraction_results.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(extraction[0]));w.writeheader();w.writerows(extraction)
    with (OUT/'comparison_results.csv').open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(comparisons[0]));w.writeheader();w.writerows(comparisons)
    # Captura estado de las ocho llamadas oráculo de Luna, sin duplicar prompts ni texto documental.
    oracle=[]
    for path in sorted((OUT/'runs/extract').glob('*/oracle-luna-*.json')):
        run=json.loads(path.read_text(encoding='utf-8')); output=(run.get('outputs') or [{}])[0]
        errors=(output.get('validation') or {}).get('errors',[])
        oracle.append({'sample_id':run.get('sample_id'),'call_id':run.get('call_id'),'field_id':run.get('field_id'),
            'model':'gpt-6-luna','provider':'codex-cli','status':run.get('status'),
            'bundle_fingerprint':run.get('bundle_fingerprint'),'latency_ms':output.get('latency_ms'),
            'provider_errors':[e.get('type') or e.get('code') for e in errors],
            'error_messages':[e.get('message') for e in errors if e.get('message')],
            'response_valid':bool((output.get('validation') or {}).get('valid'))})
    write_jsonl(OUT/'oracle_results.jsonl',oracle)
    raw_calls=list((OUT/'runs/artifacts/extract').glob('*/luna/*/raw-response-01.json'))
    raw_results=[json.loads(path.read_text(encoding='utf-8')) for path in raw_calls]
    oracle_elapsed=[x.get('total_ms') for x in raw_results if x.get('total_ms') is not None]
    oracle_tokens={key:sum(x[key] for x in raw_results if isinstance(x.get(key),int))
        for key in ('input_tokens','output_tokens','reasoning_tokens','cached_input_tokens')}
    with (OUT/'verification_results.csv').open('w',encoding='utf-8',newline='') as f: csv.writer(f).writerow(['sample_id','call_id','field_id','extractor','verifier','status','outcome'])
    (OUT/'verification_results.jsonl').write_text('',encoding='utf-8')
    mapping=read(OUT/'evidence_mapping.jsonl'); ev={x['evidence_id']:x for x in mapping}; selected_ids={r['annotation_id'] for r in sample}
    selected_ev=[x for x in mapping if selected_ids.intersection(x.get('annotation_ids',[]))]
    strict=sum(x.get('document_available_by_hash') and x.get('match_type') in {'exact_chunk_match','normalized_chunk_match','multiple_chunk_match'} for x in selected_ev)
    extended=sum(x.get('document_available_by_hash') and bool(x.get('chunk_ids')) for x in selected_ev)
    bm25_lat=[x.get('wall_ms') for x in retrieval if x.get('wall_ms') is not None]
    reference_counts={r['comparability']:sum(x['comparability']==r['comparability'] for x in refs) for r in refs}
    reference_by_field={field:{key:sum(x['field_id']==field and x['comparability']==key for x in refs) for key in sorted(reference_counts)} for field in sorted({x['field_id'] for x in refs})}
    summary={'schema_version':'exp-001-lite-run-summary-v1','decision':'CONDITIONAL_GO',
        'blockers':['NVIDIA driver inaccesible por nvidia-smi; no se inició Ollama ni E5.','Codex CLI oracle falló en workspace routing discovery; ocho casos no válidos.'],
        'counts':{'primary_pairs':len(sample),'reference_rows':len(refs),'reference_comparability':reference_counts,
            'retrieval_expected_per_method':len(sample),'bm25_completed':len(retrieval),'e5_completed':0,'rrf_completed':0,
            'selection_evaluable':0,'rag_extractions_expected':len(sample)*3,'rag_extractions_completed':0,
            'oracle_bundles_ready':8,'oracle_luna_results':len(oracle),'oracle_luna_valid':sum(x['response_valid'] for x in oracle),
            'oracle_luna_provider_attempts':len(raw_results),'oracle_luna_provider_errors':sum(bool(x.get('error')) for x in raw_results),
            'verification_completed':0,'evidence_rows':len(selected_ev),'evidence_document_hash_confirmed':sum(bool(x.get('document_available_by_hash')) for x in selected_ev),
            'evidence_chunk_candidates':sum(bool(x.get('chunk_ids')) for x in selected_ev),'strict_reference_evidence':strict,'extended_reference_evidence':extended},
        'retrieval_bm25_latency_ms':{'mean':statistics.mean(bm25_lat) if bm25_lat else None,'median':statistics.median(bm25_lat) if bm25_lat else None},
        'oracle_luna_elapsed_ms_total':sum(oracle_elapsed),'oracle_luna_tokens':oracle_tokens,
        'reference_comparability_by_field':reference_by_field,'oracle_context':'8 bundles prepared; Luna calls failed before valid response; local Ollama calls skipped due GPU gate.',
        'retry_policy':'Provider failures preserved under runs/attempts; bounded retries reached for Luna. No further retries in this execution.',
        'reproducibility':{'sample_sha256':sha(OUT/'sample.jsonl'),'config_sha256':sha(OUT/'experiment_config.json'),
            'silver_sha256':sha(OUT/'silver_standard.jsonl'),'evidence_mapping_sha256':sha(OUT/'evidence_mapping.jsonl'),
            'reference_data_sha256':sha(OUT/'normalized_reference.jsonl'),'corpus_metrics_sha256':sha(OUT/'corpus_metrics.csv')},
        'pending':['E5, RRF y selección','600 extracciones RAG','7 extracciones Luna oráculo técnicamente reintentables solo tras resolver conectividad','verificación cruzada y consolidación','comparaciones semánticas']}
    (OUT/'execution_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    manifest_path=OUT/'experiment_manifest.json'; manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    manifest['run']={'status':'partial_blocked','summary_sha256':sha(OUT/'execution_summary.json'),
        'normalized_reference_sha256':sha(OUT/'normalized_reference.jsonl'),'bm25_queries_completed':len(retrieval),
        'e5_status':'blocked_gpu_unavailable','rrf_status':'blocked_by_e5','codex_oracle_status':'provider_workspace_routing_failure',
        'changes':['Adaptador comparativo Astra separado del contrato extractor.','Runner Luna usa HOME y CODEX_HOME temporales; autenticación local copiada para la sesión aislada.','Fallos previos preservados por intento.']}
    manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    report='''# EXP-001-LITE-RUN — Informe parcial\n\n## 1. Configuración experimental efectiva\nSe mantuvieron la muestra congelada de 20 convocatorias y 200 pares, la configuración PREP y los artefactos locales. Identificadores y hashes de muestra, configuración, silver y mapping constan en `execution_summary.json`. El perfil E5 es el registrado en PREP.\n\n## 2. Adaptaciones realizadas\nSe añadió `normalize_reference.py` para comparar referencias sin alterar el silver ni el esquema extractor. Tres pruebas sintéticas cubren Decimal/ámbito, equivalencia lump sum conservadora y negativo incierto. Se corrigió el uso del HOME temporal de Codex y se conservan los intentos Luna fallidos.\n\n## 3. Cobertura de la referencia\n200 anotaciones: 122 con valor candidato, 77 `not_stated` y 1 `not_assessed`. 2 directamente/normalizadas comparables, 21 parciales, 99 requieren adjudicación semántica y 77 negativos inciertos. Estos resultados no representan exactitud frente a gold validado.\n\n## 4. Consultas previstas y ejecutadas\n600 previstas. BM25: 200/200; E5: 0/200; RRF: 0/200. `nvidia-smi` no pudo comunicarse con el driver, por lo que E5 y toda inferencia Ollama se detuvieron según la regla GPU.\n\n## 5. Llamadas generativas previstas y ejecutadas\n874 nominales. Extracciones RAG: 0/600 por no existir bundles RRF. Oráculo: se prepararon 8 bundles; las 8 llamadas Luna registradas fallaron como error de proveedor (`workspace routing discovery failed` o inicialización de app server de solo lectura). No hubo respuesta válida. Ollama fue omitido por falta de confirmación GPU; verificación: 0.\n\n## 6. Recuperación preliminar\nBM25 sobre 200 pares. Nivel estricto: 4 referencias evaluables, recall@30 medio 0,25 y hit@30 0,25. Nivel ampliado: 48 consultas evaluables, recall@30 medio 0,146 y hit@30 0,146. El nivel ampliado es recuperación de candidatos, no relevancia validada. Latencia BM25 media/mediana disponible en `retrieval_metrics.csv`; no se comparan scores brutos.\n\n## 7. Selección de evidencias\nNo evaluable: el flujo híbrido RRF no pudo ejecutarse. Se conserva el recuento BM25 anterior a selección; no se atribuyen pérdidas al selector.\n\n## 8. Extracción preliminar\nNo hay extracciones RAG. Las filas previstas se registran como no ejecutadas para preservar denominadores. Validez y concordancia por modelo no estimables.\n\n## 9. Contexto oráculo\n8 bundles congelados y 22 casos no evaluables, sin sustitución. Luna: 0/8 respuestas válidas por fallo de routing/conectividad del proveedor. Qwen y Ministral no se iniciaron por la puerta GPU. No existe comparación pareada válida con RAG.\n\n## 10. Verificación y consolidación\n0 verificaciones ejecutadas; dependían de extracciones persistidas elegibles.\n\n## 11. Tiempo y consumo\nProcesamiento/indexación se reutilizan sin reproceso: 294 relaciones procesadas, 75 documentos únicos, 17.612 chunks; 12.921 embeddings generados y 4.691 reutilizados. Métricas de tiempo/tamaño originales se conservan en `corpus_metrics.csv`. BM25: 200 consultas; sin métricas generativas válidas ni consumo Codex atribuible.\n\n## 12. Errores e incidencias\nGPU inaccesible por driver; Luna falló en inicialización de app server y luego en workspace routing discovery. No se detectaron eventos de herramienta en los resultados disponibles. Los intentos fallidos no se consideran respuestas de modelo.\n\n## 13. Pendientes y no evaluables\nE5/RRF, selección RRF, extracción RAG de los tres modelos, 8 llamadas locales oracle, comparación pareada, verificación y consolidación quedan pendientes. No se ejecutó revisión humana ni se alteraron sus columnas.\n\n## 14. Reproducción y reanudación\n`python scripts/exp_001_lite/normalize_reference.py`\n`python scripts/exp_001_lite/run_lite.py --stage retrieval` (requiere CUDA RTX 3060 confirmada)\n`python scripts/exp_001_lite/run_lite.py --stage extract --model qwen`\n`python scripts/exp_001_lite/run_lite.py --stage extract --model ministral`\n`python scripts/exp_001_lite/run_lite.py --stage extract --model luna`\n`python scripts/exp_001_lite/run_lite.py --stage oracle-build` y `--stage extract --context oracle --model MODELO`\n\nDecisión: **CONDITIONAL GO para completar/reanudar EXP-001-LITE-RUN**; los resultados actuales no permiten cerrar EXP-001-LITE ni estimar extracción/verificación.\n'''
    report=report.replace('2 directamente/normalizadas comparables', '2 normalizadas comparables')
    report=report.replace('las 8 llamadas Luna registradas fallaron', '17 intentos Luna fallaron en 8 casos oráculo distintos')
    report=report.replace('sin métricas generativas válidas ni consumo Codex atribuible', 'sin tokens Codex contabilizados; 17 intentos fallidos suman el tiempo de proveedor registrado en `execution_summary.json`')
    (OUT/'RUN_REPORT.md').write_text(report,encoding='utf-8')
    print(json.dumps({'summary':summary['counts'],'decision':summary['decision']},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
