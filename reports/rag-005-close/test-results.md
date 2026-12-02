# Reproducción del cierre RAG-005

## Entorno y suite

Entorno del proyecto: Python 3.13.5, pytest 9.2.0, Docling 2.154.0,
Sentence Transformers 5.7.0, NumPy 2.5.5 y HTTPX 0.29.0.

Instalación del extra declarado por el proyecto (una primera ejecución dentro
del sandbox no pudo resolver DNS; se repitió con autorización de red y terminó
correctamente):

```sh
.venv/bin/python -m pip install -e '.[test]'
```

Suite final ejecutada después de los cambios de código:

```sh
.venv/bin/python -m pytest -q -rs
```

Resultado: **304 passed, 7 skipped, 0 failed en 13.19 s**.

Los siete skips son integraciones HTTP externas que requieren `TFM_INTEGRATION=1`:

- `tests/integration/test_apis.py`: 2.
- `tests/integration/test_bdns_discovery_live.py`: 3.
- `tests/integration/test_eu_improvements_live.py`: 2.

No se ejecutaron integraciones reales ni se repitieron benchmarks CUDA.

## Regresiones añadidas

- Identidad local de modelos insensible a ruta y sensible a pesos, tokenizer y pooling; ubicación operativa separada y rechazo de revisión efectiva Hugging Face discordante.
- Cobertura vectorial con dimensión errónea, BLOB no finito, fingerprint obsoleto y contadores persistidos inconsistentes; perfil parcial admitido solo con estado vigente.
- Fallback Markdown modificado o desaparecido tras sincronizar catálogo; alternativa no usada, primaria recuperada y chunks de otros documentos conservados.
- Cambios de relaciones, catálogo, índice léxico y estado del perfil entre rankings híbridos; se cancela la fusión.
- RRF ponderado y desempate, consolidación conservadora, conservación de procedencia multilingüe/truncada, conteo de ocurrencias, fingerprint y resolución de citas.
- Métricas con múltiples evidencias, ranking corto y cobertura de juicio; preparación canónica y políticas no soportadas.

## Smoke test sobre corpus real

Comando reproducible (requiere una ruta de salida nueva):

```sh
.venv/bin/python reports/rag-005-close/smoke_corpus.py \
  --source corpus --work-dir /tmp/tfm-rag005-close-reproduction
```

El script copia `corpus/` a `/tmp`, excluye el índice RAG anterior, reconstruye
solo artefactos derivados en la copia y no escribe en el corpus original. La
corrida archivada está en `smoke-results.json`; generó 33 documentos, 1.790
relaciones, 11.107 chunks, 500.409 ocurrencias y FTS sincronizado. Se usaron seis
consultas (económica y beneficiarios BDNS; económica, elegibilidad, excepciones
y multi-evidencia SEDIA). BM25, vectorial e híbrido devolvieron 12 candidatos
por consulta; cada bundle seleccionó ocho evidencias, recargó desde JSON,
resolvió sus ocho citas y respetó el presupuesto de 1.800 tokens estimados.
Las limitaciones de chunking se acotaron a los documentos candidatos; las de
catálogo se conservaron por convocatoria.

El corpus no tenía embeddings RAG persistidos; por eso el smoke utilizó
`DeterministicEmbeddingProvider` en CPU y generó 11.107 vectores de prueba en la
copia. Esto valida el cableado y la integridad del contrato, no la calidad
semántica ni el perfil E5. La generación de cada bundle conservó representación,
hash, ámbito y procedencia. Hay ejemplos renderizados en `examples/`.

La primera reproducción encontró que la consolidación podía dejar el contador
de procedencias por debajo de las referencias conservadas; se corrigió,
regresionó y la reproducción final terminó correctamente en 46,37 s.
