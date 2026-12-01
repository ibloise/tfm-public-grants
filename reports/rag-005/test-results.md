# Resultado de pruebas — checkpoint RAG-005

## Suite

Comando: `python -m pytest -q`

Resultado final: **268 passed, 9 skipped in 11.53s**. La suite se ejecutó
después de los cambios de código; modificaciones posteriores fueron
documentación/manifiesto del benchmark.

Las pruebas omitidas son integraciones externas. No se ejecutaron. El comando
`.venv/bin/python -m pytest -q` no arrancó porque pytest no está instalado en
el virtualenv; la suite se ejecutó con el Python de sistema que sí ofrece las
dependencias del proyecto.

## Verificaciones acotadas

- `py_compile` sobre `hybrid.py`, `evidence.py`, `evaluation.py` y
  `evaluate_corpus.py`.
- CLI `rag search --retriever hybrid` contra la copia aislada del corpus:
  perfil E5 CPU vigente, filtros BDNS, top-k 3 y contribuciones lexical/vector
  presentes en los resultados.
- Benchmark de 40 consultas: retrieval lexical/vector/hybrid, tres
  repeticiones calientes, perfiles de selección 2k/4k/8k y bundles de muestra.
- Quick status real: 11.107 vectores válidos / 11.107 chunks, cero huérfanos.
- Bases de origen `corpus/` no se abrieron para escritura ni se alteraron.

## Límites

No están cubiertos aún todos los casos exigidos para RAG004-REV-001…006,
consistencia ante cambios relacionales concurrentes, solapamiento parcial,
procedencia SEDIA truncada ni el conjunto completo de escenarios de cita. No
hay evaluación de calidad con gold humano y no se ejecutó CUDA desde Codex.
