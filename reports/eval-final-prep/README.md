# Preparación EVAL-FINAL-PREP

**Estado: GO CON LIMITACIONES.** La preparación y los artefactos congelados están verificados. No se ejecutaron unidades experimentales ni llamadas generativas. En este entorno `nvidia-smi -L` no pudo comunicarse con el controlador NVIDIA; por tanto, A no puede arrancar aquí y queda prohibido cualquier fallback a CPU. Iniciar A solo en Fedora tras superar el preflight local.

## Aislamiento y reproducibilidad

- Worktree: `../tfm-public-grants-eval-conversational-final`; rama `eval-conversational-final`.
- Base: `543174fb088c899c888028efc4a43549f7b54f60`, que ya contiene el revert del commit RAG-FIX-FINAL `22855716547f7b8214f2d19beba707605b6cbf87`. No se repitió.
- EVAL-004 y el worktree principal no se modificaron. Se trabajó únicamente en esta rama experimental.
- SQLite aislada creada con `sqlite3.Connection.backup()`, nunca con copia del archivo activo. SHA-256 `47cf02bc02bf16a4bef781fd9768ec53016f8df2639ce40ec728de510e312020`, 5.217.316.864 bytes, 1.273.759 páginas de 4096 bytes. No se versiona.
- Código importado desde `src/public_grants` de este worktree, usando el entorno virtual compartido sin instalar ni modificar paquetes. Config efectiva: `data/public_grants.sqlite3`; storage local: `data/storage`. El storage original no se copió ni se escribió. Antes de lanzar en Fedora, configura `storage` como ruta absoluta al storage operativo original, de solo lectura; conserva SQLite y todos los resultados en el worktree aislado. No ejecutes si no puedes garantizar esta separación.
- Las 23 entradas verificadas de `reports/eval-005b-fix/frozen-input-verification.json` coinciden por SHA-256 (23/23). No se modificaron corpus, escenarios ni referencias.
- Discovery D01–D06 se reutiliza desde EVAL-006 histórico: commit `05b0bfaef5c46661b15e2411a7a2b2656bce9c1a`, artefacto `reports/eval-006/discovery-results.jsonl` (12 filas: seis consultas en dos configuraciones). EVAL-007 conserva esa procedencia; no se presenta como inferencia de esta rama.

## Diseño congelado

Manifiesto original: `reports/eval-005b/experiment-configurations.json`. A usa Qwen 3.5 9B en orquestación, investigación, verificación y compliance, con clasificación precalculada. C usa GPT-6 Luna en esos cuatro roles, razonamiento `medium`; clasificación igualmente precalculada. No ejecutar B ni Astra. Embeddings, límites de `config/application.yaml`, corpus, perfiles y referencias se mantienen.

| Bloque | Escenarios | Unidades nuevas | Uso |
|---|---:|---:|---|
| D | 6 | 0 | Resultados históricos |
| R | 12 | 24 | A y C |
| E | 8 | 16 | A y C |
| M | 4 × 3 turnos | 12 | A |
| **Total** | | **52** | más seis escenarios D históricos |

La muestra humana preseleccionada antes de observar resultados contiene 12 respuestas: R05/R11/R12 (A y C), E01/E02 (A y C), y turnos 2–3 de M02 (A). Son siete consultas/turnos distintos; es exploratoria, no representativa. `reports/eval-007-v2/human-review.json` conserva identidad candidata y juicios automáticos ocultos; su clave separada está excluida de Git. Las respuestas candidatas quedan pendientes hasta ejecutar EVAL-006. No hay valoraciones humanas inventadas; la revisión posterior en ChatGPT requiere confirmación del usuario.

Se mantiene la exclusión metodológica E05/E06 por discrepancia congelada entre pregunta y referencia (EIBT/CEEI); las referencias no se corrigen. El juez comparte familia con C (Luna), con riesgo de sesgo. Máximo 24 llamadas, sin ejecución en esta preparación. Respuestas ausentes/invalidas no equivalen a `indeterminado`.

## Ejecución y reanudación

Desde la raíz del worktree, con el entorno ya existente:

```bash
source ../tfm-public-grants/.venv/bin/activate
export PYTHONPATH="$PWD/src:$PWD/scripts"
```

En Fedora, prepara la copia SQLite consistente si aún no existe (sustituye `MAIN` por la ruta absoluta del worktree principal; no uses `cp`):

```bash
python - <<'PY'
import sqlite3
from pathlib import Path
src = Path("MAIN/data/public_grants.sqlite3")
dst = Path("data/public_grants.sqlite3")
if dst.exists():
    raise SystemExit(f"Ya existe {dst}; verificar antes de reemplazar")
dst.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as source, sqlite3.connect(dst) as target:
    source.backup(target)
PY
```

Configura en `config/application.yaml` la clave `storage` a la ruta absoluta del `data/storage` operativo, garantizando que el runner solo lo lea. No cambies modelos ni parámetros. Comprueba `nvidia-smi`, Ollama/GPU y modelos instalados antes de comenzar. Usa una única salida nueva `reports/eval-006-v2`:

```bash
python scripts/run_eval006.py --input-dir reports/eval-005b --output-dir reports/eval-006-v2 --block R --config A
python scripts/run_eval006.py --input-dir reports/eval-005b --output-dir reports/eval-006-v2 --block E --config A --resume
python scripts/run_eval006.py --input-dir reports/eval-005b --output-dir reports/eval-006-v2 --block M --config A --resume
python scripts/run_eval006.py --input-dir reports/eval-005b --output-dir reports/eval-006-v2 --block R --config C --resume
python scripts/run_eval006.py --input-dir reports/eval-005b --output-dir reports/eval-006-v2 --block E --config C --resume
python scripts/run_eval006.py --input-dir reports/eval-005b --output-dir reports/eval-006-v2 --export
```

`--resume` valida el fingerprint común del plan congelado R/E/M y añade la fase al manifiesto. En fallo operativo, inspecciona `execution-status.json` y las trazas; reanuda explícitamente con `--resume`, no dupliques procesos ni cuentes intentos como unidades distintas. Discovery no se solicita al runner.

Tras finalizar A/C, ejecutar en orden (sin `--judge` antes de revisar los resultados):

```bash
python scripts/evaluate_eval007.py --deterministic --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
python scripts/evaluate_eval007.py --judge --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
python scripts/evaluate_eval007.py --prepare-human-review --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
# Después de la revisión humana confirmada:
python scripts/evaluate_eval007.py --import-human reports/eval-007-v2/human-review.json --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
python scripts/evaluate_eval007.py --finalize --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
```

El juez tiene un máximo de 24 invocaciones; persistir/reanudar desde el mismo output. Los errores no se reintentan automáticamente como juicios válidos. No ejecutar las 52 unidades en esta intervención.

## Cambios y comprobaciones

Cambios acotados: `scripts/run_eval006.py` (fingerprint estable entre fases, intentos, selección efectiva y suspensión técnica); `scripts/evaluate_eval007.py` (Discovery histórico trazable, resultados efectivos, métricas dinámicas y revisión JSON ciega); `.gitignore` (excluye resultados privados, SQLite y clave ciega); cuatro pruebas deterministas focalizadas.

Las cuatro pruebas focalizadas pasaron: **4 passed en 0,49 s** (timeout aplicado: 90 s). Hubo una advertencia inocua porque pytest no pudo escribir su caché. Se ejecutaron además `git diff --check` y compilación sintáctica de los dos runners. Sin modelos, procesamiento documental, inferencias, pruebas conversacionales o suite completa.

Limitaciones: falta verificar GPU/proveedor en Fedora; el storage original debe configurarse como solo lectura antes de la ejecución; los contadores de Luna y local no son plenamente comparables; la muestra humana es exploratoria. Los outputs EVAL-006/007 permanecen locales e ignorados. La ejecución A debe detenerse ante cualquier fallo de preflight, sin fallback.
