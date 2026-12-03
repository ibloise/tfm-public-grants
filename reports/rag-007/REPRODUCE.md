# Reproducción RAG-007

## Requisitos locales

- `.venv` del repositorio con extras de embeddings y tests.
- Corpus local en `corpus/` y originales disponibles; no ejecutar adquisición.
- Checkpoint E5 ya presente en la caché local, revisión fija
  `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`.
- Ollama local y `qwen3.5:9b` ya descargado. Digest esperado
  `56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`.
- Para este flujo, GPU NVIDIA visible y confirmación de `100% GPU`; no se
  permite continuar en CPU o descarga parcial.

No se descargan modelos. Si falta un modelo, detenga el flujo y resuelva la
preparación local por separado.

## Materializar y comprobar corpus

```sh
.venv/bin/public-grants rag build --directory corpus --source bdns --id 945390
.venv/bin/public-grants rag build --directory corpus --source sedia --id HORIZON-CL6-2027-02-FARM2FORK-03
.venv/bin/public-grants rag chunk --directory corpus
.venv/bin/public-grants rag index-lexical --directory corpus
```

El segundo comando usa las capturas locales. Compruebe `rag status` y
`corpus status`; no reconstruya originales ni añada capturas automáticamente.

Si no existe el perfil E5 completo y la revisión ya está en caché:

```sh
CUDA_VISIBLE_DEVICES=0 .venv/bin/public-grants rag embed \
  --directory corpus --model intfloat/multilingual-e5-small \
  --revision d2648e288f5fe1641aeab663a7fa6d1f0d1daff2 \
  --device cuda --batch-size 128 --manifest-out reports/rag-007/e5-build.json
```

Verifique el estado con el perfil indicado en `metrics.json`. El comando puede
reanudarse tras una interrupción; use un nuevo `--manifest-out` porque los
manifiestos son inmutables. Si la memoria GPU no admite lote 128, use 64 y
conserve la configuración efectiva en el manifiesto. En la ejecución de este
hito se completaron 11.107 vectores, sin descargas.

## Recuperación con bundle persistente

Ejemplo real (ajuste `source`, `id`, `capture-id`, texto de consulta y nombre
del archivo para cada campo/grupo):

```sh
.venv/bin/public-grants rag evidence --directory corpus \
  --source bdns --id 945390 --capture-id 20261129T142156042109+0000 \
  --query 'importe total presupuesto máximo de ayuda por proyecto' \
  --retriever hybrid \
  --profile emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27 \
  --device cuda --batch-size 64 --candidate-top-k 30 \
  --max-evidence 8 --token-budget 2400 \
  --output reports/rag-007/evidence-runs/bdns-financial.json
```

Construya bundles para todas las consultas antes de cargar Qwen en VRAM. Los
artefactos de esta ejecución están en `evidence-runs/`.

## Preparar Ollama sin reemplazar el modelo

Compruebe digest local con `/api/tags`. Solicite el modelo existente en contexto
4096 mediante `/api/chat` con `stream:false`, `think:false` y opciones
`num_ctx:4096`, `temperature:0`; confirme `ollama ps` con el digest, contexto
4096 y `100% GPU`. El proveedor también realiza comprobaciones antes y después
de cada llamada. No continúe si Ollama informa CPU, GPU parcial, contexto
ausente o digest inesperado.

## Extraer, verificar y consolidar

```sh
.venv/bin/public-grants extract from-evidence \
  --input reports/rag-007/evidence-runs/bdns-financial.json \
  --field total_budget --field max_grant --strategy fieldwise \
  --provider ollama --model qwen3.5:9b --context-window 4096 \
  --output-directory reports/rag-007/extraction-runs

.venv/bin/public-grants verify run \
  --input reports/rag-007/extraction-runs/<run_id> \
  --provider ollama --model qwen3.5:9b \
  --output-directory reports/rag-007/verification-runs

.venv/bin/public-grants consolidate run --source bdns --id 945390 \
  --extraction reports/rag-007/extraction-runs/<run_id> \
  --verification reports/rag-007/verification-runs/<verify_id> \
  --capture-id 20261129T142156042109+0000 --field total_budget --field max_grant \
  --output-directory reports/rag-007/consolidated-calls
```

La modalidad `verify run --deterministic-only` no requiere GPU. Extracción,
verificación y consolidación son fases separadas; cada directorio de ejecución
es inmutable. La inferencia registra respuestas truncadas y errores, que no
deben reemplazarse en el informe por reintentos favorables.

## Artefactos de referencia

- Perfil E5: `e5-build-resume.json`.
- Bundles: `evidence-runs/`.
- Ejecuciones completas y parciales: `extraction-runs/` y `verification-runs/`.
- Consolidaciones de ejemplo: `examples/`.
- Métricas agregadas y limitaciones: `metrics.json` y `REPORT.md`.
