# Reproducción del checkpoint RAG-005

## Requisitos

- Ejecutar desde la raíz del checkout.
- Python del proyecto: `.venv/bin/python` con el extra `.[embeddings]` y acceso
  local a la revisión E5 fijada. No se necesita descarga ni CUDA para la corrida
  CPU.
- Copia aislada con `rag/rag.sqlite3`, `rag/embeddings.sqlite3`, FTS5 y el
  perfil completo `emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`.
  La base del checkout actual no tiene chunks; no la uses como sustituto.

## Copia usada para esta corrida

En la máquina de referencia ya existía `/tmp/tfm-rag004-corpus`, con catálogo,
11.107 chunks, FTS5 y embeddings CPU de RAG-004. Se creó la copia aislada con:

```sh
mkdir -p /tmp/tfm-rag005-corpus/rag
cp /tmp/tfm-rag004-corpus/rag/rag.sqlite3 /tmp/tfm-rag005-corpus/rag/
cp /tmp/tfm-rag004-corpus/rag/embeddings.sqlite3 /tmp/tfm-rag005-corpus/rag/
```

No se abrió para escritura la copia de origen. El benchmark crea instancias de
índice en la copia destino; no se debe apuntar a `corpus/` original.

## Corrida CPU

Cada ejecución debe utilizar un directorio nuevo. La herramienta rechaza
directorios de salida no vacíos:

```sh
.venv/bin/python reports/rag-005/scripts/evaluate_corpus.py \
  --directory /tmp/tfm-rag005-corpus \
  --profile emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27 \
  --device cpu --repetitions 3 \
  --output-dir reports/rag-005/runs/cpu-<run-id>
```

La corrida carga el modelo una vez, calienta cada recuperador, mide tres
repeticiones, genera rankings K=5/10/20, compara Jaccard, mide selección con
2k/4k/8k y guarda candidatos/bundles de muestra. No escribe embeddings.

## Corrida CUDA

Solo desde un proceso autorizado con acceso real a `/dev/nvidia*`, manteniendo
el mismo snapshot y configuración:

```sh
.venv/bin/python reports/rag-005/scripts/evaluate_corpus.py \
  --directory /tmp/tfm-rag005-corpus \
  --profile emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27 \
  --device cuda --repetitions 3 \
  --output-dir reports/rag-005/runs/cuda-<run-id>
```

No cambiar modelos, revisión ni corpus para comparar. Esta corrida CUDA queda
pendiente porque la solicitud de acceso fuera del sandbox fue cancelada.

## Pruebas

```sh
python -m pytest -q
```

El Python de sistema debe disponer de dependencias de pruebas y Docling que
correspondan. En el checkpoint, `.venv/bin/python -m pytest` no funcionó porque
pytest no está instalado en `.venv`; `python -m pytest -q` dio 266 passed y 9
skipped. No ejecutar las integraciones reales como parte de esta reproducción.
