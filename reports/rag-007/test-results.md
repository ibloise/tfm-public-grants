# Pruebas RAG-007

## Suite

Comando: `.venv/bin/python -m pytest -q -rs`

Resultado final: **338 passed, 7 skipped, 0 failed en 14.44 s**.

Los siete skips requieren `TFM_INTEGRATION=1` y corresponden a integraciones
HTTP BDNS/UE; no se ejecutaron.

Cobertura añadida para contratos de campo, Decimal y cardinalidad, alternativas
duplicadas/tipadas, asignación explícita de EvidenceBundle, compatibilidad de
convocatoria/captura, preflight de contexto, respuesta truncada, persistencia
incremental tras interrupción, GPU parcial/ausente, contexto Ollama ausente y
cambio de GPU posterior, verificador semántico con citas limitadas,
consolidación sin selección por mayoría y rechazo de mezcla de capturas sin
asignación explícita. Las alternativas ambiguas/conflictivas se envían a
llamadas semánticas separadas con sus propias citas.

Prueba focal: `.venv/bin/python -m pytest -q tests/test_extraction.py tests/test_rag007.py -rs`.

## Comprobaciones operativas

- `public-grants rag status --directory corpus`: 33 documentos, 1.790
  relaciones, 11.107 chunks, 500.409 ocurrencias; todas las ocurrencias
  actuales.
- `public-grants rag index-lexical --directory corpus`: FTS5 sincronizado,
  11.107 entradas, 0 pendientes y 0 stale.
- `public-grants rag embedding-status --directory corpus --profile emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`:
  cobertura E5 11.107/11.107, 384 dimensiones, cero vectores inválidos y cero
  errores.
- `public-grants verify run --input <run> --deterministic-only`: inspección de
  cuatro regresiones históricas RAG-006 sin cambiar sus archivos.
- Help de `public-grants`, `verify run` y `consolidate run`: opciones y parser
  comprobados.

La primera suite completa detectó una comparación decimal no normalizada en
alternativas duplicadas (327 passed, 1 failed, 7 skipped); se corrigió y la
suite final quedó verde.
