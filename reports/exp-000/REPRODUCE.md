# Reproducción de EXP-000

## Requisitos

- Checkout del proyecto y `.venv` coherentes con el manifiesto.
- `corpus/` ya materializado; no ejecutar adquisición, Docling ni reconstrucción de embeddings.
- Perfil E5 `emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`, completo y vigente.
- Ollama local y `qwen3.5:9b` ya disponible. No se descargan modelos.
- NVIDIA GPU accesible. Verificar digest y GPU íntegra en `/api/ps`; las llamadas reales rechazan CPU/GPU parcial.

Los scripts crean rutas con `exist_ok=False` en varios pasos. Para reproducir íntegramente, utilice un checkout de trabajo separado o una carpeta de resultados nueva. No sobrescriba los resultados de esta calibración.

## Validar corpus

```bash
.venv/bin/public-grants rag status --directory corpus
.venv/bin/public-grants rag embedding-status --directory corpus \
  --profile emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27
```

## Recuperación BDNS

El script compara BM25, E5 vectorial y RRF con la misma consulta, convocatoria y captura. Ejecuta las búsquedas vectorial e híbrida con `--device cuda`; libera el modelo generativo antes de cargar E5 si comparte GPU.

```bash
ollama stop qwen3.5:9b
.venv/bin/python reports/exp-000/scripts/retrieval_diagnostic.py
```

Los resultados y rangos se guardan bajo `runs/bdns-budget-retrieval/`.

## Contexto y truncamientos

```bash
.venv/bin/python reports/exp-000/scripts/truncation_calibration.py
```

El script verifica el digest, sondea 4096/8192 con una salida mínima, revisa `/api/ps` y exige `size_vram == size` antes de las extracciones. Ejecuta cuatro variantes de `max_grant` y una llamada efectiva de `project_duration`; la variante de 1024 para duración se rechaza por preflight y queda registrada sin invocar Ollama.

## Comparación prompt/esquema

```bash
.venv/bin/python reports/exp-000/scripts/prompt_schema_cross.py
```

Usa el mismo EvidenceBundle BDNS histórico y genera una llamada con el prompt archivado RAG-006 y otra con el template actual. Cambia simultáneamente prompt y esquema; no interpretar como efecto aislado de una sola pieza.

## Verificación diagnóstica

```bash
.venv/bin/python reports/exp-000/scripts/verifier_diagnostic.py
.venv/bin/python reports/exp-000/scripts/linkage_audit.py
```

El verificador evalúa cuatro casos, incluidos dos contrafactuales identificados expresamente y un estado `insufficient_evidence`. La auditoría recalcula huellas desde el contenido del prompt; no modifica los JSON originales. No se debe consumir este juicio como gold standard.

## Pruebas

```bash
.venv/bin/python -m pytest -q -rs
```

Resultado del estado de código correctivo documentado: 351 pasadas, 7 integraciones HTTP omitidas. Para evitar llamadas o duplicados, no ejecutar los scripts de inferencia salvo que se quiera repetir el experimento en una carpeta nueva.
