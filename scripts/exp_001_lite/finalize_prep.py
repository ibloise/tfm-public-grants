#!/usr/bin/env python3
"""Consolida artefactos, checksums y el informe EXP-001-LITE-PREP."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'reports/exp-001-lite'


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): h.update(block)
    return h.hexdigest()


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]


def main():
    config_path=OUT/'experiment_config.json'
    config=json.loads(config_path.read_text(encoding='utf-8'))
    models=config.setdefault('models',{
        'qwen':{'provider':'ollama','name':'qwen3.5:9b','digest':'56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90','quantization':'Q4_K_M'},
        'ministral':{'provider':'ollama','name':'ministral-3:8b','digest':'1922accd5827ebe6829e536369195db25eaf664528dc66206d646ea3bb386b71','quantization':'Q4_K_M'},
        'luna':{'provider':'codex-cli','name':'gpt-6-luna','cli':'codex-cli 0.174.0','reasoning_effort':'medium'}})
    smoke=jsonl(OUT/'provider_smoke_tests.jsonl')
    last={}
    for row in smoke: last[row['model_key']]=row
    models['qwen']['smoke_status']='operational_gpu_schema_valid'
    models['qwen']['status']='operational'
    models['qwen']['smoke_digest']=last['qwen']['gpu']['model_digest']
    models['ministral']['smoke_status']='operational_gpu_response_invalid_schema_or_semantics'
    models['ministral']['status']='operational_with_invalid_smoke_responses'
    models['ministral']['smoke_digest']=last['ministral']['gpu']['model_digest']
    models['luna']['status']='blocked_remote_cli_network_and_noninteractive_approval'
    models['luna']['blocking_observation']='La CLI no completó la sesión: falló la actualización del catálogo de modelos y Codex rechazó solicitudes de aprobación en modo no interactivo. Se deshabilitaron apps/shell/code mode/búsqueda en configuración del proveedor, pero no se repitió la inferencia.'
    config_path.write_text(json.dumps(config,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')

    sample=jsonl(OUT/'sample.jsonl')
    primary=[r for r in sample if r.get('sample_role')=='primary']
    silver=jsonl(OUT/'silver_standard.jsonl')
    structural_valid=sum((row.get('structural_validation') or {}).get('valid') is True for row in silver)
    compatibility={key:sum(row.get('catalog_compatibility')==key for row in silver)
        for key in sorted({row.get('catalog_compatibility') for row in silver})}
    corpus=jsonl(OUT/'corpus_mapping.jsonl')
    evidence=jsonl(OUT/'evidence_mapping.jsonl')
    oracle=jsonl(OUT/'oracle_context_plan.jsonl') if (OUT/'oracle_context_plan.jsonl').is_file() else []
    oracle_ready=sum(row.get('status')=='ready' for row in oracle)
    oracle_noeval=sum(row.get('status')=='no_evaluable' for row in oracle)
    config['oracle_context'].update({'selected_candidates':len(oracle),'ready_bundles':oracle_ready,
        'not_evaluable':oracle_noeval,'not_evaluable_candidates_retained':True})
    config_path.write_text(json.dumps(config,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    ref=json.loads((OUT/'reference_refresh_metrics.json').read_text(encoding='utf-8'))
    processing=json.loads((OUT/'processing_metrics.json').read_text(encoding='utf-8'))
    index=json.loads((OUT/'experiment_manifest.json').read_text(encoding='utf-8'))['index_build']
    metric_rows=list(csv.DictReader((OUT/'corpus_metrics.csv').open(encoding='utf-8')))
    total=next(row for row in metric_rows if row['call_id']=='__TOTAL__')
    review=load_workbook(OUT/'manual_review.xlsx',read_only=True,data_only=True)
    human_sheet=review['Revisión LITE (40)']
    human_rows=list(human_sheet.iter_rows(min_row=2,values_only=True))
    human_decisions=[row[11] for row in human_rows]
    human_validated=[row[12] for row in human_rows]
    human_values=[row[13] for row in human_rows]
    local_git_status=subprocess.run(['git','-C',str(ROOT),'status','--porcelain'],capture_output=True,text=True,check=True).stdout.splitlines()
    ignored_tracked=subprocess.run(['git','-C',str(ROOT),'ls-files','-ci','--exclude-standard'],capture_output=True,text=True,check=True).stdout.splitlines()
    staged_additions=subprocess.run(['git','-C',str(ROOT),'diff','--cached','--name-only','--diff-filter=A'],capture_output=True,text=True,check=True).stdout.splitlines()
    staged_deletions=subprocess.run(['git','-C',str(ROOT),'diff','--cached','--name-only','--diff-filter=D'],capture_output=True,text=True,check=True).stdout.splitlines()
    old_artifacts=[p for p in (ROOT/'reports/exp-000/runs/extractions',ROOT/'reports/rag-006/runs',ROOT/'reports/rag-007/extraction-runs') if p.exists()]
    retained_local=sum(1 for root in old_artifacts for path in root.rglob('*') if path.is_file())
    checks={
        'sample_ids_unique':len({r['sample_id'] for r in primary})==len(primary),
        'sample_pairs_unique':len({(r['call_id'],r['field_id']) for r in primary})==len(primary)==200,
        'silver_has_all_selected_pairs':len(silver)==len(primary) and {(r['call_id'],r['current_field_id']) for r in silver}=={(r['call_id'],r['field_id']) for r in primary},
        'all_selected_calls_identity_hash_confirmed':len(corpus)==20 and all(r['document_correspondence']=='exact_by_identity_and_hash' for r in corpus),
        'evidence_mapping_references_selected_calls':all(r['call_id'] in {x['call_id'] for x in primary} for r in evidence),
        'review_sample_size_40':len(human_rows)==40,
        'oracle_subsample_retained_without_replacement':len(oracle)==30 and oracle_ready+oracle_noeval==30,
        'no_human_decisions_invented':all(x=='Pendiente' for x in human_decisions) and all(x is None for x in human_validated+human_values),
        'fts5_synchronized':index['lexical_status'].get('synchronized') is True,
        'e5_complete':index['vector_status'].get('status')=='complete',
        'protected_ignored_tracked_paths_empty':not ignored_tracked,
        'no_protected_files_staged_for_addition':not staged_additions,
        'tracked_document_runs_removed_from_index':len(staged_deletions)>=277,
        'historical_local_run_copies_retained':retained_local>0,
    }
    quality={'schema_version':'exp-001-lite-quality-v1','checks':checks,'all_passed':all(checks.values()),
        'counts':{'calls':20,'pairs':len(primary),'silver_rows':len(silver),'selected_evidences':len(evidence),
            'evidence_docs_hash_available':ref['evidence_documents_hash_available'],
            'evidence_linked_chunks':ref['evidence_linked_to_chunks'],'human_review_rows':len(human_rows),
            'oracle_context_ready':oracle_ready,'oracle_context_no_evaluable':oracle_noeval,
            'silver_structural_valid':structural_valid,
            'retained_local_historical_run_files':retained_local,
            'ignored_tracked_paths':len(ignored_tracked),'staged_deletions_protective_runs':len(staged_deletions)},
        'git':{'head':subprocess.run(['git','-C',str(ROOT),'rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip(),
            'staged_additions':staged_additions,'staged_deletions':staged_deletions}}
    (OUT/'quality_checks.json').write_text(json.dumps(quality,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')

    scripts={}
    for path in sorted((ROOT/'scripts/exp_001_lite').glob('*.py')):
        scripts[str(path.relative_to(ROOT))]={'version':path.name,'sha256':sha(path)}
    manifest_path=OUT/'experiment_manifest.json'
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
    manifest.update({'local_head':quality['git']['head'],'local_repo_dirty':bool(local_git_status),
        'local_git_status':local_git_status,'capture_ids':[r['capture_id'] for r in corpus for r in r.get('captures',[])],
        'corpus_mapping':ref,'provider_smoke':{key:{'provider':value['provider'],'model':value['model'],
            'extraction':value['extraction'],'verification':value['verification'],'gpu':value['gpu']} for key,value in last.items()},
        'model_statuses':{key:row['status'] for key,row in models.items()},
        'silver_structural_validation':{'valid':structural_valid,'compatibility':compatibility},
        'metrics':{'documents_available_per_call_relation':int(total['available_documents']),
            'documents_processed_per_call_relation':int(total['processed_documents']),
            'unique_indexed_documents':int(total['indexed_documents']),'chunks':int(total['chunks']),
            'occurrences_per_call_relation':int(total['occurrences']),
            'embeddings_generated':int(total['embeddings_generated']),'embeddings_reused':int(total['embeddings_reused']),
            'processing_time_ms':float(total['processing_ms']),'indexing_time_ms':float(total['indexing_ms']),
            'embedding_time_ms':float(total['embedding_ms']),'rag_index_bytes':int(total['index_bytes']),
            'embedding_index_bytes':int(total['embedding_index_bytes'])},
        'scripts':scripts,'quality_checks':checks,
        'artifacts_sha256':{str(path.relative_to(OUT)):sha(path) for path in sorted(OUT.rglob('*')) if path.is_file()
            and path.name not in {'experiment_manifest.json'}}})
    manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')

    report=f'''# EXP-001-LITE-PREP\n\n## Decisión: CONDITIONAL GO\n\nEl entorno local está listo para ejecutar recuperación y los modelos Ollama. La comparación con Astra es un silver standard con cobertura de evidencia limitada. GPT-6 Luna queda bloqueado por la sesión Codex no interactiva y fallos de conexión al catálogo remoto; no se ha completado inferencia Luna. No se ejecutó el experimento completo.\n\n## Muestra y corpus\n\n- 20 convocatorias europeas seleccionadas con semilla `20261205`, 200 pares campo-convocatoria y 10 campos activos. La selección está congelada en `sample.jsonl`; seis casos usados durante EXP-000/desarrollo permanecen identificados como diagnósticos excluidos.\n- Correspondencia de convocatoria confirmada por identidad documental y hash: 20/20.\n- Documentos disponibles/procesados contabilizados por relación convocatoria-documento: {total['available_documents']}/{total['processed_documents']}. Son relaciones duplicadas entre convocatorias; hay {total['indexed_documents']} documentos indexados únicos. Errores de procesamiento: {total['processing_errors']}.\n- Se crearon {total['chunks']} chunks y {total['occurrences']} ocurrencias por relación; FTS5 sincronizado y E5 completo. Embeddings generados/reutilizados: {total['embeddings_generated']}/{total['embeddings_reused']}. E5 `multilingual-e5-small`, revisión fijada, 384 dimensiones, float32 L2, `window_mean`, CUDA `NVIDIA GeForce RTX 3060`. No se modificaron los parámetros RAG.\n- Tiempo Docling acumulado registrado por relaciones: {float(total['processing_ms'])/1000:.1f} s; último pase de sincronización catálogo/chunks/FTS5: {float(total['indexing_ms'])/1000:.1f} s; embeddings: {float(total['embedding_ms'])/1000:.1f} s. Tamaños SQLite RAG/E5: {int(total['index_bytes'])/1024/1024:.1f}/{int(total['embedding_index_bytes'])/1024/1024:.1f} MiB.\n\n## Silver standard y revisión\n\n- Se conservaron los 200 pares seleccionados y {len(evidence)} evidencias asociadas; todos los registros mantienen referencia a Astra sin adjudicación automática.\n- Validación estructural candidata: {structural_valid}/{len(silver)} válidas; compatibilidad de catálogo `{json.dumps(compatibility,ensure_ascii=False)}`. Los valores originales se conservan como anotados y no se convierten; por ello no hay todavía pares de extracción formalmente evaluables sin revisión.\n- Documentos hash-disponibles para {ref['evidence_documents_hash_available']}/{len(evidence)} evidencias; {ref['evidence_linked_to_chunks']}/{len(evidence)} se vincularon con al menos un chunk. Clasificación: `{json.dumps(ref['evidence_correspondence'],ensure_ascii=False)}`. Solo {ref['evidence_exact_or_normalized_chunk']} tienen match exacto/normalizado/múltiple. Las relaciones ambiguas/parciales no se tratan como confirmación semántica.\n- La hoja `Revisión LITE (40)` conserva 40 filas aleatorias sin reemplazar casos difíciles: {sum(bool(r[8]) for r in human_rows)} tienen al menos un documento hash-disponible; las restantes requieren documentación local adicional o quedan no evaluables. Todas las decisiones siguen en Pendiente. Estimación de revisión: 2.7–5.3 horas.\n\n- Contexto oráculo: 30 anotaciones quedaron fijadas antes de respuestas; se generaron {oracle_ready} bundles desde chunks vinculados y {oracle_noeval} casos se conservaron como no evaluables, sin sustitución.\n\n## Proveedores\n\n- **Qwen** `qwen3.5:9b`, Ollama Q4_K_M, digest `{models['qwen']['digest']}`: smoke en RTX 3060, 100% GPU, contexto efectivo 8192; extracción parseada y validada, verificación recibida.\n- **Ministral** `ministral-3:8b`, Ollama Q4_K_M, digest `{models['ministral']['digest']}`: 100% GPU y contexto 8192; extracción y verificación recibidas, pero respuestas con incidencias de validación. Operativo como proveedor; las respuestas quedan inválidas para análisis estructurado hasta observar el runner, sin cambiar prompts.\n- **Luna** `gpt-6-luna`, Codex CLI 0.174.0, razonamiento medium: dos intentos mínimos fallaron antes de una respuesta debido a errores de conexión al catálogo/modelo y a aprobación no interactiva; estado bloqueado. Proveedor endurecido para ejecutar en workspace temporal aislado, sin repositorio, shell, apps/MCP, code mode ni búsqueda; referencias `Documento:` se eliminan del prompt remoto.\n\n## Carga prevista y ejecución\n\nMáximo configurado: 600 recuperaciones (BM25/E5/RRF × 200), 600 extracciones RAG (3 modelos × 200), 24 extracciones de contexto de referencia (3 × 8 bundles listos; 22 de 30 candidatos quedan no evaluables) y 250 verificaciones cruzadas (5 × 50): 874 llamadas como máximo. Con Luna bloqueado, el máximo local previsto es 516 llamadas de generación (400 RAG + 16 oracle + 100 verificaciones cruzadas locales); 150 verificaciones que requieren Luna quedan pendientes. Por Luna bloqueado, inicialmente se podrán completar comparaciones Qwen/Ministral; la carga local aproximada es 1–2 horas de GPU más recuperación/indexación ya completadas, sujeta al tiempo real de los modelos.\n\nUna vez autorizada EXP-001-LITE-R, los comandos preparados son:\n\n```bash\npython scripts/exp_001_lite/run_lite.py --stage retrieval\npython scripts/exp_001_lite/run_lite.py --stage oracle-build\npython scripts/exp_001_lite/run_lite.py --stage extract --model qwen\npython scripts/exp_001_lite/run_lite.py --stage extract --model ministral\npython scripts/exp_001_lite/run_lite.py --stage extract --context oracle --subsample oracle_context --model qwen\npython scripts/exp_001_lite/run_lite.py --stage extract --context oracle --subsample oracle_context --model ministral\npython scripts/exp_001_lite/run_lite.py --stage verify --extractor qwen --verifier ministral --subsample verification\n```\n\nCada par se persiste antes de continuar y las salidas completadas se omiten al reanudar. Ejecutar por bloque de modelo; no alternar modelos en GPU. No ejecutar el comando de Luna mientras siga bloqueado.\n\n## Git y limitaciones\n\nLas rutas de corpus y reportes experimentales quedan ignoradas por Git. Detecté artefactos documentales rastreados en EXP-000 y RAG-005/006/007: bundles, prompts y respuestas, además de muestras de evidencia. Se retiraron 277 entradas del índice y se mantuvieron sus copias locales; las rutas específicas están excluidas en `.gitignore`. No se hizo commit ni push. La limpieza solo protege commits futuros; el historial remoto previo no se reescribió.\n\nEl índice refleja una importación retrospectiva de Astra, no adquisiciones contemporáneas. Aunque las convocatorias tienen identidad hash confirmada, una pequeña fracción de citas se ubica literal en chunks. Este límite debe estar visible en cualquier métrica frente al silver. Ministral requiere revisión de resultados inválidos; Luna no participa por ahora.\n\n## Artefactos principales\n\n`experiment_config.json`, `sample.jsonl`, `experiment_manifest.json`, `corpus_metrics.csv`, `provider_smoke_tests.jsonl`, `manual_review.xlsx`, `silver_standard.jsonl`, `corpus_mapping.jsonl`, `evidence_mapping.jsonl`, `quality_checks.json` y scripts en `scripts/exp_001_lite/`.\n'''
    (OUT/'PREP_REPORT.md').write_text(report,encoding='utf-8')
    reproduce='''# Reproducción de EXP-001-LITE-PREP

La muestra congelada no se vuelve a seleccionar ni se sobrescribe. Los resultados están en `reports/exp-001-lite/`; los corpus y reportes están excluidos por `.gitignore`.

```bash
.venv/bin/python scripts/exp_001_lite/process_selected.py
.venv/bin/python scripts/exp_001_lite/build_indexes.py
.venv/bin/python scripts/exp_001_prep/prepare_reference.py --zip audit_v2.zip --corpus corpus_exp001 --output reports/exp-001-lite/reproduction/prep-refresh
.venv/bin/python scripts/exp_001_lite/refresh_reference.py --source reports/exp-001-lite/reproduction/prep-refresh --output reports/exp-001-lite/reproduction
.venv/bin/python scripts/exp_001_lite/make_review_view.py --source reports/exp-001-lite/reproduction/prep-refresh/manual_review.xlsx --evidence reports/exp-001-lite/reproduction/prep-refresh/evidence_mapping.jsonl --output reports/exp-001-lite/reproduction/manual_review.xlsx
.venv/bin/python scripts/exp_001_lite/provider_smoke.py --models qwen ministral
.venv/bin/python scripts/exp_001_lite/finalize_prep.py
```

`process_selected.py` reanuda por convocatoria y omite manifests completados. `build_indexes.py` exige RTX 3060/CUDA y reutiliza el manifest E5 completo al repetir la preparación. El smoke de Luna es opcional mientras siga bloqueado. `oracle-build` ya se ejecutó como preparación determinista: generó 8 bundles y retuvo 22 casos no evaluables. Las etapas retrieval, extract y verify no se ejecutaron.
'''
    (OUT/'REPRODUCE.md').write_text(reproduce,encoding='utf-8')
    manifest=json.loads((OUT/'experiment_manifest.json').read_text(encoding='utf-8'))
    manifest.setdefault('artifacts_sha256',{})['PREP_REPORT.md']=sha(OUT/'PREP_REPORT.md')
    manifest['artifacts_sha256']['REPRODUCE.md']=sha(OUT/'REPRODUCE.md')
    (OUT/'experiment_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print(json.dumps({'quality_all_passed':quality['all_passed'],'checks':checks,
        'calls':20,'pairs':len(silver),'evidences':len(evidence),'review_rows':len(human_rows),
        'report':str(OUT/'PREP_REPORT.md')},ensure_ascii=False,indent=2))
    return 0 if quality['all_passed'] else 1


if __name__=='__main__':
    raise SystemExit(main())
