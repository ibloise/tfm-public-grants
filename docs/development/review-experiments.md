# Visor documental y experimental

## Fuentes identificadas

- `corpus/index.sqlite3`: convocatorias (`calls`), capturas y payload original, documentos, relaciones, observaciones de descarga, hashes, ocurrencias documentales y ejecuciones de adquisición. Los objetos descargados se guardan bajo `corpus/objects/` y las capturas normalizadas bajo `corpus/calls/`.
- `corpus/rag/rag.sqlite3`: `IndexedDocument`, relaciones, chunks, `ChunkOccurrence`, estados/limitaciones de chunking e índice FTS5. El almacén de vectores se mantiene aparte en `corpus/rag/vectors/`; esta primera vista muestra la cobertura/indexación disponible sin cargar vectores.
- `corpus_exp001/`: corpus y RAG independientes usados en EXP-001. Los manifiestos de procesamiento y representaciones (Docling, Markdown y texto cuando existan) son archivos, no columnas de las bases SQLite.
- `reports/exp-001-lite/` a `reports/exp-005-lite/`: manifiestos y formatos heterogéneos JSON, JSONL y CSV. EXP-005 conserva candidatos deduplicados y procedencia en `manifest-derived-v2.json`, bundles históricos en los directorios referidos por el manifiesto y resultados/verificaciones técnicos en los intentos y el ZIP diagnóstico. La cola `adjudication_queue.jsonl` pertenece al runner y el visor escribe separadamente `adjudications-human.jsonl`.

La aplicación consulta SQLite con URI `mode=ro` y `PRAGMA query_only=ON`; no instancia los constructores que crean/migran índices. Los bundles mantienen prioridad como fuente de verdad histórica. La resolución de archivos limita las rutas a las raíces configuradas.

## Uso

Instalar el extra opcional desde el entorno del proyecto:

```bash
.venv/bin/pip install -e '.[review]'
.venv/bin/streamlit run scripts/review_experiments.py --server.address 127.0.0.1
```

Rutas configurables mediante `--corpus`, `--experiments`, `--adjudications` y `--rag-index`, o las variables `PUBLIC_GRANTS_CORPUS`, `PUBLIC_GRANTS_REPORTS`, `PUBLIC_GRANTS_ADJUDICATIONS` y `PUBLIC_GRANTS_RAG_INDEX`. El runner EXP-005 reconoce además `EXP005_HUMAN_ADJUDICATIONS` al generar su informe.

La búsqueda de chunks requiere pulsar **Buscar chunks**, no se dispara durante un rerun. Actualizar datos relee las fuentes. La adjudicación permanece en modo ciego hasta guardar; al guardar registra el alcance documental, la consulta explícita de Astra y conserva versiones previas.

## Alcance actual y límites

Incluye resumen, exploración de convocatorias/documentos, chunks y ocurrencias, navegación experimental EXP-005, extracción con procedencias, EvidenceBundle, asignaciones de verificador, logs JSON originales y persistencia de adjudicaciones humanas. Se muestran contratos anteriores como métricas/artefactos disponibles, pero la comparación detallada se centra en el contrato de candidatos EXP-005.

La revisión actual no integra búsqueda vectorial, no carga embeddings ni inicia procesamiento. La vista PDF ofrece descarga local; no incorpora visor PDF embebido. La asociación automática bundle-chunk solo se ofrece por identificador cuando existe; las diferencias históricas deben interpretarse con el hash y fingerprint del artefacto. Los intentos completos de verificación pueden estar dentro de los ZIP históricos y se muestran cuando el artefacto está expuesto como archivo JSON accesible.
