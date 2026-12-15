# RAG-FIX-FINAL

## Causa

El recuperador clasificaba cada fragmento por aplicabilidad y excluía `other_call`, pero luego fusionaba las listas léxica y vectorial sobre todo el corpus de la convocatoria y truncaba el resultado global a `final_top_k`. La clasificación `target_call` no intervenía en la selección final, así que cientos o miles de fragmentos generales podían desplazar todos los fragmentos específicos.

En `InvestigationTools.search_evidence`, `document_ids` se convertía directamente en un filtro de representaciones. La herramienta no detectaba que ese subconjunto hubiera dejado fuera `target_call`, ni avisaba de la pérdida de cobertura. Además, si los documentos elegidos no tenían representaciones procesadas, terminaba sin posibilidad de recuperar evidencia específica.

## Cambios

- El recuperador conserva el ranking híbrido global y calcula también el ranking híbrido entre fragmentos `target_call`, usando los mismos índices léxicos, embeddings y fórmula RRF. Si ningún fragmento específico aparece en el top solicitado, reserva el último puesto para el mejor fragmento específico. Registra su presencia y prioridad en las métricas de aplicabilidad.
- `general_conditions` y `unknown` siguen participando en la recuperación; solo se excluye `other_call`.
- Si una búsqueda del investigador limitada por el propio agente no devuelve evidencia `target_call`, se hace una búsqueda complementaria acotada al corpus y se añade como máximo un fragmento específico, respetando el `top_k`. La respuesta y las limitaciones explican la ampliación.
- Si el objetivo del usuario expresa una restricción documental (por ejemplo, «usa solo estos documentos»), se respeta: no se consulta fuera de ellos y se informa de que el conjunto solicitado no devolvió evidencia clasificada como `target_call`.
- Se actualizaron `POLICY_VERSION` a `call-section-applicability-v3-target-priority` y `TOOL_BEHAVIOR_VERSION` a `document-navigation-v4-target-call-complement`. La huella de configuración de investigación ya incorpora ambas versiones, evitando reutilizar silenciosamente investigaciones bajo el comportamiento anterior.

No se modificaron fragmentación, Docling, embeddings documentales, índices, BM25, pesos/modelo RRF, prompts de compliance, datos ni resultados históricos. No hubo llamadas a modelos generativos.

## Archivos

- `src/public_grants/retrieval/applicability.py`
- `src/public_grants/retrieval/service.py`
- `src/public_grants/investigation/tools.py`
- `tests/test_rag_scope_priority.py`

## Validación

Se ejecutaron únicamente cuatro nodos deterministas, con límite de 90 segundos:

```bash
timeout 90s .venv/bin/python -m pytest -q \
  tests/test_rag_scope_priority.py::test_target_call_is_reserved_while_general_and_unknown_keep_their_order \
  tests/test_rag_scope_priority.py::test_no_target_keeps_legacy_order_and_scope_categories_remain_distinct \
  tests/test_rag_scope_priority.py::test_restricted_search_adds_bounded_target_call_evidence_and_explains_it \
  tests/test_rag_scope_priority.py::test_explicit_document_limit_is_respected_and_missing_target_keeps_old_results
```

Resultado: **4 passed en 0,38 s**. Cubren reserva de evidencia específica, conservación de ámbitos general/desconocido y exclusión de otro topic, ampliación acotada, respeto de restricciones explícitas y comportamiento sin fragmentos específicos. `git diff --check` y `py_compile` de los archivos Python modificados también pasan. No se ejecutó ninguna suite de módulo ni integración que procese documentos.

## Comprobación operativa

No se repitió la consulta histórica. El SQLite y el modelo `intfloat/multilingual-e5-small` ya existen localmente, pero la configuración operativa exige CUDA efectiva y `nvidia-smi` no pudo comunicarse con el driver NVIDIA. Por ello, no se cargó el proveedor ni se ejecutó una inferencia de embeddings. No se midió el nuevo top-5 en el corpus real.

## Limitaciones

- La priorización solo puede elegir fragmentos que el ranking híbrido específico encuentre para la consulta; no fuerza texto sin señal léxica ni vectorial.
- La decisión de respetar una selección de documentos expresada por el usuario usa patrones deterministas en español e inglés. Formulaciones inusuales podrían no reconocerse como una restricción explícita.
- La recuperación complementaria no se probó contra la base operativa por la indisponibilidad de CUDA. Su verificación en esta intervención fue determinista y simulada.
