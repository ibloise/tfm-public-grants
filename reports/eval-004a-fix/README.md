# EVAL-004A-FIX

Corrección metodológica y técnica del juez semántico de EVAL-004A. Los artefactos EVAL-004A, las muestras congeladas y los XLSX se leyeron sin modificarlos.

## Integridad de los datos congelados

- 24 pares de calibración y 48 pares de validación leídos y cotejados con las predicciones, referencias y contextos RAG de EVAL-003.
- Identificadores únicos y consistentes con `sample-id-manifest.json`; fingerprints validados.
- No hay convocatorias compartidas entre calibración y validación.
- IDs de los dos XLSX verificados en orden y cardinalidad. No se reescribieron ni se añadieron resultados del juez al XLSX de validación.
- SHA-256 de muestras, manifiesto y XLSX en `reproducibility.json`.

## Resultados del piloto

Se ejecutaron los 24 pares de calibración con `gpt-6-astra`, Codex CLI, razonamiento `high` y schema `semantic-judge-v2-full-context-completeness`, agrupados en 18 llamadas. Juicios vigentes: 24; distribución: correcto 11, parcialmente_correcto 4, incorrecto 9, indeterminado 0. Puntuación ordinal media excluyendo indeterminados: 0.542. Tokens de entrada/salida/razonamiento por llamada efectiva: 250121/5394/1749; latencia efectiva acumulada: 177.7 s.

La serie anterior, resuelta como último resultado completo compatible con semantic-judge-v1, tenía 24 pares, distribución correcto 5, parcialmente_correcto 9, incorrecto 9, indeterminado 1, 18 llamadas únicas, 212397 tokens de entrada y 206.1 s. Transiciones de rating: correcto→correcto: 5; parcialmente_correcto→correcto: 5; parcialmente_correcto→parcialmente_correcto: 4; incorrecto→correcto: 1; incorrecto→incorrecto: 8; indeterminado→incorrecto: 1. Cambió la categoría en 7 pares. Etiquetas antes→después: omission: 10→5 (ratings changed on 5 pairs); unjustified_abstention: 1→1 (ratings changed on 0 pairs); wrong_applicability: 6→6 (ratings changed on 1 pairs); role_confusion: 1→1 (ratings changed on 0 pairs). La relación `candidate_more_informative` apareció en 8→8 pares; se aceptó con rating correcto/parcial en 4 casos nuevos. Son descripciones de los juicios, no evidencia de mejora del evaluador.

El contexto nuevo se pasa completo desde el objeto congelado: metadata y chunks íntegros, incluidas referencias, URLs, páginas, localizadores y demás atributos. Las URLs solo son metadatos; Codex no tiene herramientas de navegación. La configuración corrige el umbral de completitud para descubrimiento, aclara abstenciones y separa elegibilidad de entidad/modalidad. No se atribuye causalmente ningún cambio a una sola modificación, porque cambiaron contexto e instrucciones.

Los juicios históricos permanecen en `reports/eval-004a/calibration-judge-results.jsonl`. El nuevo `calibration-judge-results.jsonl` conserva todos los intentos FIX, incluidos fallos y resultados incompatibles; solo los éxitos compatibles con el fingerprint, schema, proveedor, juez, esfuerzo, entradas y parámetros vigentes contribuyen a métricas. Un fallo posterior no invalida un éxito compatible. `calibration-effective-results.jsonl` contiene exactamente un resultado por par. En total, ambos historiales conservan 66 llamadas únicas (estados: `{"complete": 54, "error": 12}`); el agregado acumulado es 675120 tokens de entrada, 17297 de salida y 622.8 s. Las métricas separan llamadas efectivas, todos los intentos FIX, intentos históricos y el total acumulado entre versiones. Latencia/tokens se agregan por llamada única, no por campo.

## Limitaciones

- El piloto no es validación humana y no demuestra mejora del juez.
- Las métricas acumuladas de intentos se separan de las métricas de llamadas/resultados vigentes.
- Codex CLI `codex-cli 0.177.3`; `CodexCLIProvider` no permite confirmar límite efectivo de tokens ni temperatura, documentados en la configuración.
- No se ejecutó validación (48) ni evaluación completa (960); no se eligió modelo.

## Artefactos

- Configuración: `judge-configuration.json`.
- Intentos y resultados vigentes: `calibration-judge-results.jsonl`, `calibration-effective-results.jsonl`.
- Métricas: `calibration-metrics.json`.
- Comparación y transición: `calibration-before-after.csv`, `rating-transition-matrix.json`.
- Huellas y comprobaciones: `reproducibility.json`.
- Muestras y hojas humanas referenciadas sin copia: `../eval-004a/calibration-sample.json`, `../eval-004a/validation-sample.json`, `../eval-004a/sample-id-manifest.json`, `../eval-004a/calibration-human-review.xlsx`, `../eval-004a/validation-human-review.xlsx`.
