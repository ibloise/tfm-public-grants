# Reproducir RAG-004

## Suite unitaria

Desde la raíz del repositorio, con dependencias de prueba y Docling disponibles:

```sh
PYTHONPATH="$PWD/.venv/lib/python3.13/site-packages:$HOME/.local/lib/python3.13/site-packages:$PWD/src" python3 -m pytest -q -rs
```

Las pruebas de integración externa permanecen omitidas salvo encargo explícito.

## Corpus piloto aislado

La evaluación se ejecuta en una copia del directorio `corpus/`, no sobre el índice de trabajo:

```sh
cp -a corpus /tmp/tfm-rag004-corpus
.venv/bin/python -m public_grants.cli rag build --directory /tmp/tfm-rag004-corpus
.venv/bin/python -m public_grants.cli rag chunk --directory /tmp/tfm-rag004-corpus
.venv/bin/python -m public_grants.cli rag index-lexical --directory /tmp/tfm-rag004-corpus
```

## Perfil y embeddings

La corrida documentada fija la revisión `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`, usa CPU, longitud máxima efectiva de 512, ventanas sin solapamiento, agregación media normalizada y lotes de 128. Si los pesos ya están en caché, el modo offline evita intentos de red:

```sh
HF_HUB_OFFLINE=1 .venv/bin/python -m public_grants.cli rag embed \
  --directory /tmp/tfm-rag004-corpus \
  --model intfloat/multilingual-e5-small \
  --revision d2648e288f5fe1641aeab663a7fa6d1f0d1daff2 \
  --device cpu --batch-size 128 \
  --manifest-out /tmp/tfm-rag004-corpus/rag/embedding-manifests/rag-004-evaluation.json
```

En una máquina sin el modelo en caché, quitar `HF_HUB_OFFLINE=1` y añadir `--allow-download` para autorizar explícitamente la descarga desde Hugging Face. El resto del flujo de adquisición y las pruebas ordinarias no necesita el modelo.

La identidad calculada de la corrida es `emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`. La inferencia puede reanudarse; la cobertura debe comprobarse con:

```sh
.venv/bin/python -m public_grants.cli rag embedding-status \
  --directory /tmp/tfm-rag004-corpus \
  --profile emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27
```

No se debe evaluar recuperación completa mientras el estado no sea `complete` y sincronizado. El informe indica explícitamente el estado final alcanzado y cualquier limitación del entorno.

## Consultas y comparación

Con el perfil completo, ejecutar:

```sh
.venv/bin/python reports/rag-004/scripts/assess.py \
  /tmp/tfm-rag004-corpus \
  emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27
```

El script utiliza consultas exploratorias de RAG-003 y casos adicionales en ambos idiomas. La intersección/Jaccard describe solapamiento de rankings, no relevancia. No calcular métricas de calidad formal sin anotaciones suficientes.
