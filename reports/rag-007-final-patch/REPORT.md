# RAG-007 — Parche final previo a la congelación del baseline

## Defectos confirmados

- La consolidación sustituía veredictos desfavorables de estados de extracción por `state_supported`.
- La comparación de duraciones comparaba en algunos casos cadenas y no validaba conjuntamente los límites.
- La comparación de listas esperaba listas simples y no preservaba todas las dimensiones de `ListValue` v2.
- La verificación de alternativas recalculaba fingerprints con metadatos inconsistentes y omitía ámbito y condiciones del candidato.

## Correcciones realizadas

- Se conserva el veredicto; `state_supported` se deriva solo de `supported`. `not_applicable` exige validación positiva, respaldo semántico y ausencia de errores, truncamiento e incidencias operativas.
- Las duraciones se validan y comparan con `Decimal`; los valores no interpretables o no finitos resultan indeterminados. Se comparan los límites disponibles y se conservan unidad y operador.
- Las listas v2 se comparan por elementos sin atender al orden, preservando inclusiones, exclusiones, condiciones y ámbito. Se mantiene compatibilidad explícita con listas históricas.
- Cada alternativa recibe una sola identidad canónica, reutilizada en candidato, verificación, artefactos de llamada, resultado agrupado y manifiesto. El candidato conserva ámbito y condiciones.

## Archivos modificados

- `src/public_grants/consolidation.py`
- `src/public_grants/verification.py`
- `tests/test_rag007.py`
- `reports/rag-007-final-patch/REPORT.md`

## Pruebas añadidas

- Veredictos negativos y requisitos estructurales y operativos de `not_applicable`.
- Límites de duración, equivalencia Decimal, unidades, intervalos disjuntos y valores inválidos.
- `ListValue` v2, orden, exclusiones, condiciones, ámbito, listas históricas y esquema inválido.
- Huellas por alternativa, su persistencia y conservación ante interrupciones parciales.

Pruebas específicas: `43 passed`.

## Resultado de la suite completa

`.venv/bin/python -m pytest -q -rs`: **367 passed, 7 skipped**. Las siete integraciones HTTP se omitieron porque requieren `TFM_INTEGRATION=1`.

## Limitaciones residuales

- La suite no ejecutó integraciones HTTP externas. Las comparaciones conservadoras pueden devolver `indeterminate` cuando los datos no permiten demostrar compatibilidad con seguridad.
- No se ejecutaron inferencias ni se modificaron corpus, configuraciones o artefactos históricos.

## Decisión

**GO** para congelar el baseline técnico y preparar EXP-001.
