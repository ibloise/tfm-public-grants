# Reproducir la validación CUDA

Desde la raíz del proyecto y con el modelo ya presente en caché:

```bash
HF_HUB_OFFLINE=1 PYTHONPATH=src .venv/bin/python \
  reports/cuda-validation/scripts/validate_cuda.py \
  --corpus /tmp/tfm-rag004-corpus \
  --out reports/cuda-validation \
  --cpu-repeats 2 \
  --gpu-repeats 3

HF_HUB_OFFLINE=1 PYTHONPATH=src .venv/bin/python \
  reports/cuda-validation/scripts/benchmark_strata_128.py \
  /tmp/tfm-rag004-corpus reports/cuda-validation
```

El directorio indicado en `--corpus` debe contener `rag/rag.sqlite3` con los chunks y `rag/embeddings.sqlite3` con el perfil CPU completo `emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`. El runner abre ambas SQLite en modo solo lectura; guarda solo `sample.json` (IDs y medidas, sin texto ni vectores) y `metrics.json` dentro del directorio de salida.

La copia `/tmp/tfm-rag004-corpus` utilizada en esta validación ya existía y no se modificó. Si no está disponible, se puede preparar una copia desechable dentro del repositorio —nunca usar el catálogo original directamente—:

```bash
mkdir -p reports/cuda-validation/.work/run-01
cp -a corpus reports/cuda-validation/.work/run-01/corpus
.venv/bin/python -m public_grants.cli rag build --directory reports/cuda-validation/.work/run-01/corpus
.venv/bin/python -m public_grants.cli rag chunk --directory reports/cuda-validation/.work/run-01/corpus
.venv/bin/python -m public_grants.cli rag index-lexical --directory reports/cuda-validation/.work/run-01/corpus
HF_HUB_OFFLINE=1 .venv/bin/python -m public_grants.cli rag embed \
  --directory reports/cuda-validation/.work/run-01/corpus \
  --model intfloat/multilingual-e5-small \
  --revision d2648e288f5fe1641aeab663a7fa6d1f0d1daff2 \
  --device cpu --batch-size 128
```

La preparación del perfil CPU completo puede tardar varios minutos. Si `run-01` ya existe, elige otro identificador de corrida para evitar anidar copias. Estos comandos modifican únicamente la copia `.work/run-01/corpus`, no `corpus/` original.

Los dos comandos de benchmark requieren el dispositivo CUDA visible para el proceso. En el sandbox ordinario de Codex `/dev/nvidia*` no está expuesto. Ejecútalos desde la terminal del equipo o solicita autorización para la ejecución fuera del sandbox; no alteres políticas ni permisos del sandbox. `HF_HUB_OFFLINE=1` evita descargas. La selección de la muestra usa la semilla fija `20261201`; los tiempos pueden variar con carga, temperatura y procesos gráficos concurrentes.

Batch 256 puede quedar omitido para la muestra GPU completa si el guardia preventivo estima que no conservará 3 GiB libres. No se fuerza un OOM. Las métricas se sobrescriben al repetir la corrida principal y el script estratificado complementario actualiza la estimación batch 128.
