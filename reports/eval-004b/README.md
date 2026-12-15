# EVAL-004B — calibración final del juez

## Método y datos

Se cotejaron los 48 `pair_id` humanos, en orden, con `reports/eval-004a/validation-sample.json` y con EVAL-003. La anotación humana original está preservada íntegramente en `reports/eval-004a/human-validation-annotations.json`. El prompt v3 aplica equivalencia semántica, enriquecimiento documentado, conceptos de descubrimiento, omisiones esenciales/secundarias, errores materiales, descripción frente a elegibilidad y referencia no exhaustiva. Las etiquetas humanas no se incluyen en las llamadas. Modelo/configuración: `gpt-6-astra`, Codex CLI, razonamiento `high`, mismos límites/configuración de inferencia que EVAL-004A-FIX. Agrupación: una llamada por modelo candidato y convocatoria. Cinco intentos iniciales fallaron por el bloqueo de red del sandbox y se conservaron; tras autorizar el acceso se lanzó la ejecución completa. No se repitió la llamada que agotó su timeout final.

Los casos 45–47 ilustran extracciones con etiquetas genéricas o códigos que omiten el concepto central: en el 45, etiquetas de proceso de I+D/monitorización frente a actividades sobre contaminación agrícola; en el 46, el código de la convocatoria frente a recuperación europea, cooperación de clústeres e innovación empresarial; en el 47, el código general del topic frente a contaminación atmosférica y monitorización ambiental. El nuevo juez clasificó los tres como `incorrecto`, igual que la anotación humana. Es plausible que ratings previos `parcialmente_correcto` dieran demasiado peso al solapamiento léxico o a las etiquetas genéricas; no obstante, esos pair_id no tienen puntuación automática histórica en los artefactos EVAL-004A/A-FIX disponibles, así que ese diagnóstico previo no es verificable desde el repositorio.

## Incidencias de cobertura de EVAL-004A

El archivo de resultados de EVAL-004A corresponde a la muestra de calibración de 24 pares y no contiene ninguno de los 48 IDs de validación: cobertura histórica comparable de validación **0/48**. Registró 48 intentos agrupados, 12 fallidos (1 error de conectividad al descubrimiento de rutas y 11 rechazos por `uniqueItems` no soportado); después hubo resultados efectivos para los 24 pares de calibración. Por tanto, esos 12 son intentos fallidos históricos, no 12 pares de validación sin etiqueta. La solución de compatibilidad es mantener la validación de unicidad local y omitir `uniqueItems` del schema transportado; el schema vigente no incluye esa restricción ni requiere cambios de infraestructura.

## Resultados

- Cobertura EVAL-004A en validación: 0/48; EVAL-004B: 47/48 (97.9%).
- Comparación A/B sobre pares comunes: n=0. Sin pares comunes no es posible calcular acuerdo o kappa entre versiones; `metrics.json` lo registra como no disponible.
- EVAL-004B contra humanos (47 pares con salida válida): acuerdo multicategórico observado **68,09 %**; kappa de Cohen **0,5322**. Acuerdo dicotómico **78,72 %**, kappa **0,5347**. Las matrices están en `metrics.json`.
- Humanos `incorrecto` clasificados como aceptables por el juez: 0.
- Casos 45, 46 y 47: ratings nuevos en `metrics.json`; sin rating A comparable.
- Llamadas 46; entrada/salida/razonamiento reportados: 551851/11818/5037 tokens; latencia acumulada 819.3 s.

## Recomendación

Recomiendo utilizar el juez v3 para la evaluación definitiva de los 1.280 pares, como instrumento de concordancia semántica y no como prueba de corrección factual. La evidencia es favorable pero limitada: 47/48 pares evaluados, acuerdo multicategórico 68,09 %, kappa 0,5322 y ningún caso humano `incorrecto` aceptado por el juez (10/10 fueron `incorrecto`). La muestra es pequeña y no constituye una validación independiente; además, 7 de los 16 casos humanos parcialmente correctos evaluables recibieron `incorrecto`. Reportar estos desacuerdos y mantener el par fallido como ausente, sin imputarlo como `indeterminado`. No se ejecutó el benchmark de 1.280 pares ni se repetirá esta calibración para optimizar kappa.

## Artefactos

`judge-results.jsonl` conserva cada llamada; `judge-effective-results.jsonl` contiene las calificaciones válidas; `comparison.csv` alinea las 48 observaciones; `metrics.json` contiene matrices, acuerdos, kappas y desglose de fallos; `judge-configuration.json` y `reproducibility.json` conservan la configuración y huellas.
