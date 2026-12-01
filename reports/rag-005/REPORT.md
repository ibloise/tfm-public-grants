# RAG-005 — checkpoint parcial, trabajo pendiente

## 1. Resumen ejecutivo

Se avanzó una implementación parcial de RAG-005: identidad reforzada para
modelos locales, comprobación rápida de cobertura vectorial, preparación
canónica de fingerprints, fusión RRF, selector de evidencias, `EvidenceBundle`
JSON, renderer, CLI y evaluación descriptiva. La ejecución exploratoria se
hizo sobre la copia aislada `/tmp/tfm-rag005-corpus` con los 11.107 chunks y el
perfil E5 CPU existente; no escribió en `corpus/`, no regeneró embeddings ni
alteró el corpus original.

La comparación cubrió 40 consultas y tres repeticiones calientes. Medianas por
consulta: BM25 32,3 ms, vector 216,5 ms e híbrido 220,3 ms. El Jaccard medio
léxico/vector fue 0,141, 0,176 y 0,179 para top-5/10/20. Esto caracteriza
solapamiento y coste, no relevancia ni superioridad. Todas las anotaciones
siguen `pending`; no hay gold standard humano. Suite ejecutada: **268 passed,
9 skipped**.

**Estado: NO-GO para comenzar RAG-006 todavía.** No por un fallo observado de
CUDA, sino porque las correcciones y pruebas de regresión de RAG-004, la
consistencia transaccional completa, algunos contratos de selección/citas y la
revisión humana siguen pendientes. El usuario canceló la autorización para
probar el acceso CUDA del sandbox; por ello este checkpoint no afirma acceso
CUDA desde Codex. La validación host previa de CUDA se conserva sin cambios.

## 2. Estado inicial y preservación

- Checkout en `8634862` al iniciar; rama `main` alineada con `origin/main`.
- Ya existían cuatro archivos sin seguimiento: `.zip`, `bdns-pilot.json`,
  `corpus.zip` y `sedia-pilot.json`. No se incluyeron en este checkpoint.
- `corpus/rag/rag.sqlite3` tenía catálogo, pero cero chunks. Se inspeccionó una
  copia RAG-004 que conservaba 11.107 chunks, FTS5 y 11.107 embeddings CPU; se
  copiaron solo las dos bases necesarias a `/tmp/tfm-rag005-corpus`.
- No se modificó arquitectura anterior, chunker, originales ni embeddings
  persistidos. No se implementó extracción LLM ni RAG-006.

## 3. Cambios realizados

### Revisiones RAG-004 abordadas parcialmente

- **REV-001:** los modelos locales calculan una identidad SHA-256 determinista
  de sus artefactos relevantes (pesos, configuración, tokenizer, módulos y
  pooling), independiente de la ruta. Se comprueba coherencia de revisiones
  remotas suficientemente largas. Falta completar y probar toda la matriz de
  snapshots Hugging Face y fallos de identidad verificable.
- **REV-002:** `quick_status()` compara filas de embeddings con chunks actuales,
  dimensión, tipo, normalización, tamaño de BLOB y filas huérfanas. Una cobertura
  incompleta produce error explícito; `status()` no informa sincronía si ve
  vectores inválidos, fingerprints obsoletos, huérfanos o conteos divergentes.
  Falta cubrir todos los fallos exigidos (dimensión errónea, BLOB no finito,
  perfil parcial obsoleto y coberturas distintas por ámbito).
- **REV-003:** se revisó el flujo de fallback Markdown existente, que vuelve a
  comprobar hash de la representación efectiva durante `rag chunk`; no se
  cambió porque el flujo ya invalidaba el caso utilizado. Falta añadir pruebas
  de regresión específicas para cambio/no uso/desaparición/recuperación del
  fallback y política de selección.
- **REV-004:** `prepare_document_input()` y
  `document_input_fingerprint()` centralizan composición y política admitida;
  build, diagnóstico y recuperación los comparten. Se conserva el formato del
  fingerprint para reutilizar el perfil existente. Políticas desconocidas se
  rechazan.
- **REV-005:** los manifiestos de generación conservan `run_id`, revisión,
  fingerprint del código relevante y resultado; una ruta personalizada
  existente se rechaza para no sobrescribir una ejecución anterior. La
  ejecución de comparación guarda hashes de bases, consultas y script.
- **REV-006:** el manifiesto separa chunks generados/reutilizados, tokens de
  cada grupo, tokens efectivos enviados y ventanas procesadas. El throughput de
  inferencia usa solo el trabajo generado durante esa ejecución. Falta añadir
  distribuciones separadas de tokens/ventanas para cada grupo.

### Recuperación y evidencias

- `HybridRetriever` recibe recuperadores léxico/vectorial por composición y
  aplica RRF ponderado por `chunk_id`; conserva BM25, coseno, rangos y
  contribuciones. Rechaza `raw_match`, errores se propagan y comprueba la
  generación de chunks antes/después.
- `HybridConfig` es serializable y valida profundidades, `rrf_k`, pesos,
  versión y política de error.
- `EvidenceSelector` implementa `ranked-budget-v1`, límite de evidencias,
  estimación explícita de tokens, exclusiones auditables y continuación con
  candidatos posteriores. Consolida solo duplicación de chunk y texto/contexto
  normalizados idénticos; las procedencias se conservan. No hace deduplicación
  semántica ni fusión de solapamiento parcial.
- `EvidenceBundle` incluye consulta/ámbito, perfil y configuración, origen,
  evidencias con identificadores `E001…`, citas resolubles, decisión y coste.
  Tiene identidad de ejecución y fingerprint de contenido sin timestamp,
  latencias ni UUID. La persistencia JSON es explícita.
- `EvidenceRenderer` cuenta etiquetas, contexto y separadores con el mismo
  estimador reproducible. El estimador `utf8-bytes-div-4-v1` es aproximado y
  no representa un tokenizer LLM.
- `rag search` admite lexical/vector/hybrid conservando lexical como valor por
  defecto. Se añadieron `rag evidence`, `evidence-inspect` y `evidence-render`.
- `evaluate_retrieval()` ofrece Recall sobre unidades positivas conocidas,
  Precision solo sobre `judged_chunk_ids`, Hit Rate, MRR, nDCG y cobertura de
  evidencia múltiple; excluye propuestas no validadas.

## 4. Configuración experimental

- Modelo/revisión: `intfloat/multilingual-e5-small`,
  `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`.
- Perfil: `emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`,
  384 dimensiones, float32 L2, input `chunk-context-v1`, `window_mean`.
- 11.107 chunks, 11.107 embeddings CPU completos y vigentes. Fueron reutilizados
  sin regeneración.
- 40 consultas: 27 del conjunto exploratorio RAG-004 revisadas para redundancia
  y 13 propuestas nuevas. La lista cubre español/inglés, BDNS/SEDIA, importes,
  plazos, elegibilidad, identificadores, normas, paráfrasis y un caso no
  localizado. Todas están pendientes de juicio humano.
- Recuperación top-k 50, comparación descriptiva en K=5/10/20, RRF `k=60`,
  pesos 1/1; selección con presupuestos 2k/4k/8k y hasta 12 evidencias.
- Modelo cargado una vez en CPU. Un calentamiento no contabilizado y tres
  repeticiones por consulta/configuración. CUDA no fue evaluada desde Codex.

## 5. Resultados de recuperación

| Recuperador | Mediana de medianas por consulta | p95 entre estadísticas p95 por consulta | Candidatos medianos |
|---|---:|---:|---:|
| BM25 | 32,3 ms | 54,7 ms | 50 |
| E5 cosine exacto, CPU | 216,5 ms | 803,7 ms | 50 |
| RRF híbrido, CPU | 220,3 ms | 923,1 ms | 50 |

Jaccard medio entre conjuntos de resultados:

| K | Léxico–vector | Léxico–híbrido | Vector–híbrido |
|---:|---:|---:|---:|
| 5 | 0,141 | 0,346 | 0,358 |
| 10 | 0,176 | 0,408 | 0,386 |
| 20 | 0,179 | 0,428 | 0,480 |

La similitud mayor del híbrido respecto a ambos componentes es consecuencia de
la fusión de sus listas y no prueba recuperación mejor. No hay Recall, Precision,
MRR ni nDCG empíricos porque no hay anotaciones humanas validadas. El candidato
`not-in-corpus` no fue etiquetado automáticamente como irrespondible.

## 6. Selección y presupuesto

| Método | Presupuesto | Evidencias medias | Tokens estimados medios | Documentos medios |
|---|---:|---:|---:|---:|
| BM25 | 2.000 | 9,50 | 1.817 | 3,33 |
| Vector | 2.000 | 9,05 | 1.873 | 3,58 |
| Híbrido | 2.000 | 9,50 | 1.934 | 3,53 |
| BM25 | 4.000 | 11,15 | 2.489 | 3,58 |
| Vector | 4.000 | 11,53 | 2.953 | 4,10 |
| Híbrido | 4.000 | 11,68 | 2.858 | 3,88 |
| BM25 | 8.000 | 11,23 | 2.701 | 3,58 |
| Vector | 8.000 | 11,98 | 3.528 | 4,05 |
| Híbrido | 8.000 | 12,00 | 3.226 | 3,95 |

El número máximo de evidencias explica que la media no aumente linealmente con
el presupuesto. Las exclusiones incluyen candidatos que no caben aun cuando
otros posteriores sí se seleccionen. Estos valores describen volumen y coste,
no retención de evidencia relevante.

## 7. Bundles y citas

Se generaron seis bundles híbridos de muestra (beneficiarios, plazo, presupuesto,
elegibilidad, excepciones y consulta multi-evidencia) en la corrida CPU. El
renderer mantiene contexto y texto separados; `E001` se resuelve en el bundle
local. En el smoke test de beneficiarios/importe uno de los candidatos mejor
posicionados contiene contenido de justificación; se conserva como ejemplo
negativo de que el ranking y el bundle no equivalen a evidencia jurídicamente
validada. El texto se etiqueta como representación canónica procesada/fallback,
no como cita literal garantizada del PDF. No se resuelven contradicciones ni se
infieren jerarquías jurídicas.

La CLI híbrida se probó de extremo a extremo con una consulta BDNS dentro de la
copia temporal; el perfil estaba completo, y BM25/coseno/híbrido devolvieron
candidatos con contribuciones individuales y procedencia.

## 8. Pruebas

Comando: `python -m pytest -q` (Python de sistema con dependencias de prueba;
`.venv/bin/python -m pytest` no se pudo usar porque pytest no está instalado en
el virtualenv). Resultado: **268 passed, 9 skipped**. Las omitidas son pruebas
de integración externas y no se ejecutaron. Además, `py_compile` se ejecutó
sobre los nuevos módulos y script de benchmark.

Casos nuevos incluyen matemática RRF, pesos, top-k, identidad local con pesos,
tokenizer y pooling distintos, detección de embedding eliminado, inmutabilidad
del manifiesto, consolidación exacta, presupuesto, serialización, citas y
política de métricas pendientes. La cobertura de los seis hallazgos de revisión
no es completa; la suite no satisface todos los criterios del encargo original.

## 9. Artefactos reproducibles

- [Métricas resumidas](metrics.json)
- [Comparación de rankings y solapamiento](retrieval-comparison.json)
- [Manifiesto principal](experiment-manifest.json)
- [Consultas propuestas](evaluation/queries.json)
- [Anotaciones pendientes](evaluation/annotations-proposed.json)
- [Candidatos para revisión humana](runs/cpu-baseline/candidate-review.json)
- [Rankings completos](runs/cpu-baseline/retrieval-comparison.json)
- [Manifiesto de ejecución CPU](runs/cpu-baseline/experiment-manifest.json)
- [Bundles y renderizados](evidence-examples/)
- [Comandos de reproducción](REPRODUCE.md)

La corrida completa y sus salidas están en `runs/cpu-baseline/`. El manifiesto
registra hashes de la copia de las bases y consultas, commit base, working tree,
script, perfil, dependencias, configuración y latencias.

## 10. Pendientes explícitos

1. Completar las regresiones de RAG004-REV-001…006 y la suite ampliada de los
   casos de corrupción/cobertura, referencias alternativas y throughput.
2. Comprobar coherencia de generaciones relacionales y FTS en toda la ventana
   de recuperación híbrida y fallos por estado durante la fusión.
3. Implementar/validar deduplicación de solapamiento parcial y pruebas que
   conserven cláusulas con importes, fechas y excepciones distintas.
4. Completar motivos de bundle vacío/cobertura, limitaciones de procesamiento y
   estructura documental; probar referencias SEDIA, fallback y procedencia
   múltiple/truncada.
5. Completar evaluación de métricas contra fixtures para todos los casos y
   generar el formato de revisión con cobertura de candidatos juzgados.
6. Ejecutar el mismo benchmark GPU en un proceso autorizado con acceso a
   `/dev/nvidia*`; la solicitud fue cancelada por el usuario. No repetir la
   auditoría host ni modificar sandbox.
7. Anotar manualmente evidencia desde fuentes, validar parte del conjunto y
   después evaluar BM25/vector/RRF sin circularidad. La superioridad de RRF
   queda indeterminada.
8. Revisar rendimiento/selección y terminar documentación del flujo completo
   antes de recomendar RAG-006. No se recomienda GO todavía.
9. En la corrida CPU archivada, el manifiesto registra el hash del script,
   commit y estado dirty, pero no el fingerprint de contenido de todos los
   módulos RAG medidos como exige REV-005. El runner ahora añade ese fingerprint
   para nuevas corridas; regenerar una ejecución final para asociar las medidas
   a esa identidad completa de código.

## 11. Conclusión

El prototipo híbrido y EvidenceBundle funcionan en el corpus RAG-004 aislado y
los artefactos de CPU son reproducibles. Esta entrega es deliberadamente un
checkpoint, no una declaración de cumplimiento integral de RAG-005. Resultado:
**NO-GO para RAG-006 hasta completar los pendientes y revisar los bundles y las
anotaciones**.
