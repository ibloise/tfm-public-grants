# EVAL-005B-FIX — estabilización y ejecución

## Estado: bloqueado (Estado B)

Se corrigió el transporte de objetos JSON abiertos de Codex CLI, la normalización de filtros opcionales y la navegación del investigador. Las pruebas unitarias pasan. El piloto corregido ejecutó 12 conversaciones y 18 turnos, pero no supera el criterio funcional de elegibilidad: ninguna configuración demostró conjuntamente evaluación, verificación y compliance sobre requisitos documentados. El smoke suplementario de E03 no pudo arrancar porque la GPU y Ollama dejaron de estar disponibles. Por la puerta de aceptación y la exigencia de GPU, no se inició el benchmark completo (90 conversaciones/114 turnos).

No se llamó a GPT-6 Astra, no se repitió clasificación, no se recalcularon embeddings documentales y no se modificaron entradas congeladas. La comparación de calidad semántica queda fuera de este trabajo.

## Ejecuciones y artefactos

- Piloto corregido: `pilot-final/` (12 conversaciones, 18 turnos y exportaciones).
- Resultados resumidos: `pilot-results.json`, `pilot-acceptance.json`.
- Comparación emparejada piloto antes/después: `before-after-comparison.json`; su alcance es D01/R01/E01/M01 y no representa el benchmark completo.
- Smoke de proveedores: `smoke-test-results.json`; las cuatro acciones sintéticas Qwen/Luna pasaron antes de la pérdida de GPU.
- Smoke de elegibilidad adicional: `eligibility-smoke/`; tres inicializaciones fallaron antes de inferencia, con cero mensajes enviados.
- Fingerprints congelados: `frozen-input-verification.json` (23 archivos, incluidas todas las entradas y cachés Astra; hashes coincidentes).
- Diagnóstico y cambios: `diagnostic-report.md`, `implementation-changes.md`.
- Pruebas: `regression-tests.json`; 235 passed, 7 skipped.

## Limitaciones

La respuesta externa de los turnos puede terminar como `completed` aunque la investigación o el inventario de elegibilidad interno sea `partial`; ambos estados están separados en las trazas. El acceso a evidencia se observa en M01, pero varias lecturas son inválidas o no producen una investigación completa. E01 obtuvo convocatoria equivocada/parcial y no ejecutó todos los roles. No se debe interpretar el piloto como una medición de calidad ni como aceptación técnica suficiente para lanzar el lote completo.
