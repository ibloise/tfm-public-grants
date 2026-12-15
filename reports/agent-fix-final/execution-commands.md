# Comandos para Fedora

## EVAL-006 en directorio independiente

```bash
.venv/bin/python scripts/run_eval006.py --block R --block E --block M --config A --config C --output-dir reports/eval-006-v2
```

Consultar el avance:

```bash
.venv/bin/python scripts/run_eval006.py --status --output-dir reports/eval-006-v2
```

Después de una suspensión de infraestructura, reanudar con los mismos bloques, configuraciones y entradas, agregando `--resume`:

```bash
.venv/bin/python scripts/run_eval006.py --block R --block E --block M --config A --config C --output-dir reports/eval-006-v2 --resume
```

Una reanudación con otra entrada, configuración, selección o código se rechaza por fingerprint. Los intentos fallidos permanecen en JSONL y en la traza de inferencias.

## EVAL-007 usando la salida independiente EVAL-006

```bash
.venv/bin/python scripts/evaluate_eval007.py --judge --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
```

El comando consolida los resultados técnicos, ejecuta el juez EVAL-007 configurado y guarda todas sus salidas en `reports/eval-007-v2/`. No modifica el EVAL-006 de entrada.
