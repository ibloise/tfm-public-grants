# RAG-005-CLOSE — cierre técnico

## 1. Resumen ejecutivo

La infraestructura queda **GO para iniciar RAG-006**. Se cerraron los defectos
que podían invalidar identidad, vigencia de índices, fusión híbrida o citas.
EvidenceBundle conserva texto, estructura, representación y procedencia
resoluble, y su carga verifica el fingerprint. La suite terminó con **303
passed, 7 skipped, 0 failed**. El smoke técnico terminó sobre una copia aislada
de las bases del corpus piloto y recorrió seis consultas con BM25, vectorial,
híbrido, bundle, renderizado y roundtrip JSON.

El smoke usó embeddings deterministas porque el checkout no contenía una base
vectorial RAG previa. Prueba el funcionamiento y trazabilidad del pipeline, no
la calidad semántica. No se afirma que RRF supere a sus componentes. Las
integraciones HTTP y los benchmarks CUDA no se ejecutaron.

## 2. Correcciones realizadas

- Revisión de modelos locales por contenido de pesos, tokenizer, configuración
  y pooling; fingerprint independiente de ruta con ubicación conservada como
  dato operativo y rechazo de revisión efectiva Hugging Face discordante o
  indeterminable.
- Diagnóstico vectorial de BLOBs, dimensionalidad, finitud, fingerprints,
  cobertura y contadores. El modo parcial requiere índice documental vigente.
- Vigencia de Markdown fallback comprobada contra el hash efectivo del
  catálogo. Cambios y desaparición invalidan el chunk; alternativas no usadas
  no lo hacen. Se conserva si la primaria estaba disponible al construir y se
  prefiere cuando una primaria previamente no disponible reaparece.
- Generaciones explícitas para catálogo, relaciones, ocurrencias, chunks,
  entradas léxicas y vectores. La recuperación híbrida compara ese estado antes
  y después de ambos rankings.
- Contrato de bundle validado; el conteo de procedencias consolidadas no puede
  quedar por debajo de las referencias conservadas. Los motivos de bundle vacío
  distinguen ámbito sin documentos indexables, consulta sin candidatos y
  exclusión por selección/presupuesto. La CLI conserva limitaciones del ámbito.
- Cobertura de juicio de métricas calculada sobre candidatos devueltos; no
  sobre el K solicitado cuando la lista es más corta.

## 3. Archivos modificados

- `README.md`, `docs/development/rag-005.md`.
- `src/public_grants/cli.py`.
- `src/public_grants/rag/chunking.py`, `evaluation.py`, `evidence.py`,
  `hybrid.py`, `index.py`, `retrieval.py`, `vector.py`.
- `tests/test_rag_catalog.py`, `test_rag_hybrid_evidence.py`,
  `test_rag_retrieval.py`, `test_rag_vector.py`.
- `reports/rag-005-close/`: este informe, `test-results.md`,
  `smoke-results.json`, script de smoke y dos ejemplos JSON/renderizados.

El informe histórico de RAG-005 no se alteró. Los cuatro archivos preexistentes
sin seguimiento (`.zip`, `corpus.zip`, `bdns-pilot.json`, `sedia-pilot.json`)
permanecen intactos.

## 4. Pruebas de regresión

Se añadieron regresiones para identidad de modelo y revisión efectiva; defectos
de cobertura vectorial; fingerprints y contadores; fallback usado/modificado,
alternativo no usado, fallback desaparecido y primaria recuperada; cambios relacionales, catalogales, léxicos y
vectoriales durante la fusión; conservación exacta de cláusulas; procedencia
multilingüe/truncada; persistencia, citas y fingerprint de bundle; estados
vacíos; preparación de inputs y métricas con múltiples evidencias. El desglose
reproducible está en [test-results.md](test-results.md).

## 5. Resultado de la suite completa

Comando: `.venv/bin/python -m pytest -q -rs`.

Resultado: **304 passed, 7 skipped, 0 failed en 13.19 s**. Los skips son
integraciones HTTP que requieren `TFM_INTEGRATION=1`; no se ejecutaron. Docling,
Sentence Transformers y las dependencias de proyecto estaban instaladas en el
`.venv`. No se repitió CUDA.

## 6. Smoke test real

Script reproducible: `smoke_corpus.py`. Salida archivada en
`smoke-results.json`; tiempo total: **46.37 s**. La copia aislada obtuvo 33
documentos, 1.790 relaciones, 11.107 chunks, 500.409 ocurrencias y FTS vigente.
Se probaron seis consultas BDNS/SEDIA. Cada recuperador devolvió 12 candidatos
por consulta; cada bundle conservó ocho evidencias, resolvió ocho citas tras
cargar el JSON y respetó un presupuesto de 1.800 tokens estimados. Las
limitaciones de chunking se acotaron a documentos candidatos; se conservaron
las limitaciones catalogales de cada convocatoria.

El smoke usó `DeterministicEmbeddingProvider` de 384 dimensiones y generó
11.107 vectores únicamente en la copia bajo `/tmp`. No existían embeddings
persistidos que pudieran reutilizarse en el checkout. La limitación se registra
explícitamente: este smoke verifica el cableado de vectorial e híbrido, no el
perfil E5 ni la relevancia semántica. Los ejemplos BDNS y SEDIA están en
[`examples/`](examples/).

## 7. Estado de EvidenceBundle

Cada `E001` se resuelve dentro del bundle y conserva identidad de chunk y
documento, texto canónico, contexto estructural, representación/hash,
localizador, páginas conocidas, procedencias y su posible truncamiento,
recuperación y selección. El renderer cuenta el contenido completo. JSON
histórico se valida por esquema y fingerprint; cargarlo no lo declara vigente.
La identidad reproducible incluye procedencia y excluye timestamps, latencias e
ID aleatorio. Los casos vacíos y limitaciones quedan explícitos.

El estimador `utf8-bytes-div-4-v1` es aproximado. RAG-006 debe usar o verificar
el tokenizer generativo real. La ausencia de evidencia no se interpreta como
ausencia de requisito.

## 8. Pendientes no bloqueantes

- Evaluación formal de BM25, vectorial e híbrido.
- Validación humana de anotaciones y gold standard.
- Comparación de modelos de embeddings.
- Optimización de profundidades y parámetros RRF.
- Optimización del presupuesto de contexto.
- Deduplicación por solapamiento parcial.
- Diversidad documental avanzada.
- Optimización de almacenamiento de ocurrencias.
- Reranking.
- Manifiestos experimentales definitivos.
- Benchmark GPU completo de recuperación híbrida.

Las 40 consultas y propuestas siguen disponibles, sin presentarlas como juicios
humanos ni como evidencia de superioridad.

## 9. Limitaciones

- La corrida vectorial real con E5 no se repitió: el checkout contenía catálogo
  v1 y cero chunks/embeddings; la base histórica RAG-004 en `/tmp` tampoco
  estaba disponible. La generación de E5 debe hacerse con `rag embed` antes de
  consumir el corpus desde un despliegue nuevo.
- El smoke usó vectores deterministas, por lo que no mide ranking semántico.
- La fidelidad literal del texto frente al PDF depende del procesamiento y de
  la representación efectiva; el bundle registra esa representación.
- El presupuesto de tokens es una estimación UTF-8 y no un tokenizer LLM.

## 10. Recomendación final para RAG-006

**GO.** No quedan defectos conocidos que comprometan identidad, cobertura,
vigencia híbrida, trazabilidad o resolución de citas. La suite completa y el
smoke sobre corpus real validan los contratos técnicos; el perfil E5 se genera
explícitamente en el entorno de ejecución que vaya a usar RAG-006. Los
pendientes experimentales están aplazados y no bloquean comenzar la extracción
estructurada.
