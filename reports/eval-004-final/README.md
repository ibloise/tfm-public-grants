# EVAL-004-FINAL — Cierre de evaluación experimental

## Estado y recomendación

EVAL-004 queda cerrado. No se repitieron caracterizaciones, contextos RAG ni embeddings documentales; se conservaron las muestras congeladas y la memoria del TFM no se modificó. Se mantiene **Qwen 3.5 9B como modelo operativo provisional**, conforme al criterio de continuidad fijado: la comparación muestra intercambios entre calidad, latencia y recursos, sin una dimensión única ni evidencia suficiente para sustituirlo por otra opción. Qwen 3.5 4B y Gemma 4 E4B son alternativas plausibles para una evaluación posterior, pero esta intervención no abre nuevos experimentos. La evaluación semántica mide concordancia con Gold/Silver, no corrección factual.

| Componente | Estado | Cobertura |
|---|---|---:|
| Concordancia semántica determinista | Completa | 960/960 |
| Evaluación categórica existente | Completa | 320/320 |
| Anotaciones humanas y concordancia Astra V1/V2 | Completa | 24/24 |
| Calibración Luna | Completa | 24/24; 18 llamadas |
| Juez Luna sobre los pares semánticos | Parcial | 742/960; 218 pendientes por límite temporal |
| Validación independiente con anotación humana | No ejecutada | 48 pares congelados sin etiquetas humanas |

## Anotación humana y jueces

Se persistieron las 24 valoraciones por `pair_id`: 12 correctas, 8 parcialmente correctas, 3 incorrectas y 1 indeterminada. Las observaciones de los casos 7, 9, 11 y 12 se conservan en `human-annotations.json`.

| Juez | Acuerdo exacto | Acuerdo observado | Kappa de Cohen |
|---|---:|---:|---:|
| Astra V1 | 13/24 | 54.2% | 0.3654 |
| Astra V2 / FIX | 9/24 | 37.5% | 0.0649 |
| Luna (calibración) | 17/24 | 70.8% | 0.5447 |
| Luna sin sus predicciones | 15/21 | 71.4% | 0.5610 |

La calibración Luna superó los umbrales preestablecidos (70 % de acuerdo y κ ≥ 0,50), con 18 llamadas y 138 s. Luna juzgó 742/960 pares semánticos; evaluación **parcial** tras alcanzar el límite temporal adicional: 123 llamadas completas, 9 errores y 218 pares pendientes. Dentro de la muestra independiente de 48, Luna evaluó 36 y dejó 12 pendientes; no hay etiquetas humanas. Se excluyen sus propias predicciones en el desglose de sesgo de autoevaluación (`luna-semantic-metrics.json`). La muestra independiente congelada de 48 pares sigue sin anotaciones humanas; por tanto, no es una validación independiente completada.

## Métricas comparativas de los ocho modelos

| Modelo | Coseno summary (macro Gold/Silver) | F1 suave de listas (macro campo/nivel) | Coincidencia exacta de listas (macro) | Exactitud categórica micro | Latencia media | Entrada media (tokens) | Salida media (tokens) | Ejecución GPU | VRAM máxima observada |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| qwen3.5:9b | 0.937 | 0.586 | 0.076 | 60.0% | 10.01 s | 5477 | 316 | 100% GPU | 5.46 GiB |
| qwen3.5:4b | 0.938 | 0.576 | 0.050 | 65.0% | 6.74 s | 5477 | 298 | 100% GPU | 3.13 GiB |
| qwen3.5:2b | 0.935 | 0.534 | 0.092 | 52.5% | 2.63 s | 5477 | 158 | 100% GPU | 2.31 GiB |
| qwen3:4b | 0.820 | 0.393 | 0.000 | 55.0% | 3.40 s | 5483 | 88 | 100% GPU | 3.61 GiB |
| phi4-mini:latest | 0.917 | 0.596 | 0.108 | 45.0% | 3.63 s | 4420 | 153 | 100% GPU | 3.47 GiB |
| gemma4:e4b | 0.940 | 0.550 | 0.074 | 67.5% | 2.99 s | 5607 | 207 | 100% GPU | 0.51 GiB |
| ministral-3:8b | 0.935 | 0.544 | 0.008 | 40.0% | 11.97 s | 5481 | 420 | 100% GPU | 5.92 GiB |
| gpt-6-luna | 0.959 | 0.677 | 0.255 | 80.0% | 5.49 s | 12900 | 136 | — | — |

La tabla separa dimensiones y no combina resultados en una puntuación ponderada. Los resultados detallados por modelo, campo y nivel están en `semantic-metrics.csv`; las métricas categóricas originales y sus matrices se preservan en los artefactos asociados.

### Fórmulas y normalización semántica

- **Summary:** similitud coseno del embedding de predicción y referencia, usando `intfloat/multilingual-e5-small`, revisión `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`, 384 dimensiones, prefijo `passage:` simétrico para ambos textos. Se promedia solo cuando ambos textos son no vacíos.
- **Normalización de listas para exactitud:** Unicode NFKD, `casefold`, eliminación de diacríticos, extracción de secuencias alfanuméricas y unión por espacios; se comparan multiconjuntos ordenados (se conservan duplicados).
- **Correspondencia uno a uno:** similitud coseno entre cada elemento normalizado de predicción y referencia, luego asignación de peso máximo mediante algoritmo húngaro. Las similitudes negativas se sustituyen por 0 antes de sumar. Precisión suave = suma emparejada / número de elementos predichos; exhaustividad suave = suma / número de referencia; F1 es su media armónica.
- **Listas vacías:** ambos vacíos se cuentan por separado y se excluyen de coincidencia exacta y P/R/F1. Si solo uno está vacío, el caso se cuenta en `one_empty_pairs` y aporta cero a P/R/F1. La cobertura de vacíos se informa por separado. No se optimizaron umbrales.
- Los promedios de F1 y coincidencia exacta en la tabla resumen son medias macro sobre campos y niveles con datos; los datos desglosados retienen los denominadores. No se interpretan como veracidad documental.

## Recursos y consumo

Las caracterizaciones y métricas de latencia/tokens corresponden a las ejecuciones existentes de EVAL-003; no se atribuyen a este cierre. Consulta `inference-usage.json` para contadores Luna, estimaciones conservadoras y tiempo de pared. No se invocó Astra durante este cierre. El encoder se ejecutó localmente en CPU sobre entradas de evaluación; no se generaron embeddings nuevos del corpus.

## Limitaciones

- Gold y Silver son referencias con cobertura y certeza diferentes; incluso Silver no reemplaza verificación factual exhaustiva.
- Similitud de embeddings puede no distinguir contradicciones, elegibilidad, alcance o relaciones entre conceptos.
- Los agregados macro no ponderan cobertura ni relevancia de cada campo para un caso de uso concreto.
- Luna es juez generativo calibrado con una muestra pequeña; la propia predicción del modelo se marca y se presenta separada, pero su evaluación sigue expuesta a sesgo.
- La muestra independiente de 48 pares permanece sin etiquetas humanas.
- Los contadores de tokens reportados por Codex CLI se complementan con estimaciones conservadoras; los estimados no son tokens exactos del modelo.

## Artefactos principales

- `human-annotations.json`, `human-judge-agreement.json`.
- `semantic-metrics.json`, `semantic-metrics.csv`, `eight-model-summary.csv`.
- `categorical-metrics.json`, `categorical-confusion-matrices.json`, `categorical-model-comparison.csv`.
- `luna-calibration-attempts.jsonl`, `luna-calibration-metrics.json`, `luna-full-attempts.jsonl`, `luna-full-metrics.json`, `luna-semantic-metrics.json`.
- `inference-usage.json`, `luna-preflight.json`, `luna-full-preflight.json`, `independent-validation-identifiers.json`.
- `reproducibility.json` contiene huellas SHA-256 de las fuentes congeladas y artefactos generados.
- Los scripts de reproducción se incluyen en el directorio. Las entradas congeladas se referencian en `../eval-003/` y `../eval-004a/` sin alterarlas.
