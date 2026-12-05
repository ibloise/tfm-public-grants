# EXP-001-LITE-RUN — Guía de ejecución

Ejecuta los comandos desde la raíz del repositorio en la terminal de Fedora. La CLI reutiliza la configuración, muestra, índices y resultados existentes; no reconstruye los índices y reanuda los casos pendientes. Mantén una sola instancia de escritura activa.

## Activar y comprobar

```bash
source .venv/bin/activate
python scripts/exp_001_lite/run_lite.py check
```

`check` comprueba configuración, dependencias, corpus, índices, CUDA, Ollama y Codex sin generar inferencias. Se pueden seleccionar comprobaciones con `--gpu`, `--ollama`, `--codex` o `--indexes`; `--smoke` solicita explícitamente una inferencia mínima de Ollama y exige GPU confirmada.

Consulta el progreso sin modificar artefactos:

```bash
python scripts/exp_001_lite/run_lite.py status
```

Antes de una etapa, `--dry-run` muestra casos pendientes, configuración y destinos. `--limit N` restringe esa invocación; lo ejecutado se conserva y no vuelve a ejecutarse al reanudar.

## Procedimiento rápido

Completa secuencialmente las etapas pendientes para todos los modelos configurados:

```bash
python scripts/exp_001_lite/run_lite.py run
```

Para limitar la ejecución a determinados modelos:

```bash
python scripts/exp_001_lite/run_lite.py run --models qwen,ministral
python scripts/exp_001_lite/run_lite.py run --models luna
```

Un bloqueo de Luna no detiene los bloques locales. El comando usa el bloqueo de runner; si se interrumpe con Ctrl+C, conserva resultados individuales y checkpoints. Vuelve a ejecutar el mismo comando para continuar. Para reintentar errores recuperables, añade `--retry-errors`; las respuestas inválidas completadas no se repiten.

## Procedimiento controlado

1. Ejecuta las recuperaciones pendientes. BM25 ya completado se reconoce sin repetirse:

   ```bash
   python scripts/exp_001_lite/run_lite.py retrieval --retriever e5
   python scripts/exp_001_lite/run_lite.py retrieval --retriever rrf
   ```

2. Selecciona evidencias y congela los bundles RRF compartidos:

   ```bash
   python scripts/exp_001_lite/run_lite.py selection
   ```

3. Prueba cinco casos Qwen; después, el mismo comando sin límite ejecuta solo los restantes:

   ```bash
   python scripts/exp_001_lite/run_lite.py extraction --model qwen --limit 5
   python scripts/exp_001_lite/run_lite.py extraction --model qwen
   ```

4. Ejecuta los bloques restantes, cada modelo por separado:

   ```bash
   python scripts/exp_001_lite/run_lite.py extraction --model ministral
   python scripts/exp_001_lite/run_lite.py extraction --model luna
   ```

5. Ejecuta las extracciones de los ocho contextos oráculo evaluables. Los otros 22 permanecen no evaluables:

   ```bash
   python scripts/exp_001_lite/run_lite.py oracle --model qwen
   python scripts/exp_001_lite/run_lite.py oracle --model ministral
   python scripts/exp_001_lite/run_lite.py oracle --model luna
   ```

6. Ejecuta las cinco combinaciones de verificación congeladas:

   ```bash
   python scripts/exp_001_lite/run_lite.py verification --all
   ```

   Para una combinación individual usa `--extractor qwen --verifier luna` (y los identificadores de modelo admitidos).

7. Actualiza comparaciones y artefactos de informe:

   ```bash
   python scripts/exp_001_lite/run_lite.py compare
   python scripts/exp_001_lite/run_lite.py report
   ```

## Reanudación y errores

Los errores recuperables pueden reintentarse con `--retry-errors`, por ejemplo:

```bash
python scripts/exp_001_lite/run_lite.py extraction --model luna --retry-errors
```

Los intentos históricos de Luna se conservan. Los reintentos se limitan por caso; los errores definitivos, respuestas inválidas y estados no evaluables no se vuelven a generar automáticamente. Revisa `status` y `--verbose` cuando una etapa termine parcialmente. Para inspeccionar un plan sin ejecutarlo, añade `--dry-run` al comando de etapa.

## Artefactos

Los rankings, selección, bundles, extracciones, oráculo, verificaciones, comparaciones, checkpoints y resultados brutos permanecen bajo `reports/exp-001-lite/`. Los bundles RRF congelados se guardan en `reports/exp-001-lite/bundles/`; las tablas y el informe preliminar se actualizan con `report`. Los artefactos que contienen corpus o prompts siguen excluidos de Git.
