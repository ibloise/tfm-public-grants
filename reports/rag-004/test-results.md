# Resultados de pruebas RAG-004

## Suite unitaria

Comando ejecutado desde la raíz con las dependencias de `.venv` visibles para el Python del sistema:

```sh
PYTHONPATH=/home/ibloise/Programming/TFM/tfm-public-grants/.venv/lib/python3.13/site-packages:/home/ibloise/.local/lib/python3.13/site-packages:/home/ibloise/Programming/TFM/tfm-public-grants/src python3 -m pytest -q -rs
```

Resultado: **262 passed, 7 skipped in 15.14s**. Las omitidas requieren `TFM_INTEGRATION=1` y realizan integraciones externas; no se ejecutaron. Una primera ejecución con el Python del sistema sin las dependencias de `.venv` omitió además dos pruebas que necesitan `docling_core`; la ejecución registrada arriba las incluye.

## Alcance relevante

- Regresión completa de catálogo, chunking y recuperación léxica RAG-003.
- Identidad de perfil, proveedor determinista, preparación de inputs y longitud.
- Serialización, validación e integridad de vectores Float32.
- Reanudación, idempotencia, cobertura y detección de obsolescencia.
- Ranking coseno, desempate determinista y filtros relacionales previos al top-k.
- CLI de embeddings, estado, perfiles y recuperación vectorial.

Las pruebas unitarias no descargan el modelo ni representan evidencia de calidad semántica. La ejecución con el proveedor real se registra por separado en `REPORT.md` y `metrics.json`.
