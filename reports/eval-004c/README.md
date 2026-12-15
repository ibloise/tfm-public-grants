# EVAL-004C — Luna como juez y evaluación definitiva de extracción

## Protocolo

Se utilizó exclusivamente `gpt-6-luna` con razonamiento `medium`, comprobado antes de la ejecución en el catálogo del CLI y confirmado en las respuestas. El prompt v3, esquema, evidencias/contextos congelados y agrupación por modelo y convocatoria se conservaron. Los ratings válidos de los 48 pares se reutilizaron en el lote completo. No hubo llamadas a Astra.

El esquema v3 solo admite seis campos: `summary`, `topics`, `sectors`, `activities`, `target_entities` y `geographic_scope`. EVAL-003 incluye ocho campos. Por ello, 320 filas de `funding_type` y `participation_mode` se registran como `unsupported_by_prompt_v3` en el ledger y no reciben una valoración. No se modificó el prompt ni se asignó `indeterminado` a pares ausentes.

## Luna como juez: validación humana de 48 pares

Las valoraciones históricas de EVAL-004A se reconstruyeron desde `agreement_snapshot.judge_ratings`; se omitieron sus 12 ratings nulos. Los acuerdos y kappas se calcularon sobre ratings válidos, sin imputar ausencias.

| Juez | Cobertura | Acuerdo multicategórico | κ multicategórica | Acuerdo dicotómico | κ dicotómica | Humanos incorrecto aceptados |
|---|---:|---:|---:|---:|---:|---:|
| EVAL-004A histórico | 36/48 (75,0 %) | 63,89 % | 0,451 | 83,33 % | 0,556 | 3/9 |
| EVAL-004B Astra high | 47/48 (97,9 %) | 68,09 % | 0,532 | 78,72 % | 0,535 | 0/10 |
| EVAL-004C Luna medium | 48/48 (100 %) | **75,00 %** | **0,627** | **89,58 %** | **0,716** | 1/10 |

Para el acuerdo dicotómico, `correcto` y `parcialmente_correcto` son aceptables; `incorrecto` e `indeterminado`, no aceptables. Las matrices completas están en `judge-comparison-48.json` y `metrics.json`. En los pares comunes A/C (n=36), el acuerdo multicategórico fue 69,44 % (κ=0,515); B/C (n=47), 65,96 % (κ=0,516). El resultado de Luna supera al de Astra en acuerdo con humanos en esta muestra pequeña, aunque Luna aceptó como parcial un caso humano incorrecto.

| Caso | Humano | EVAL-004A | EVAL-004B | EVAL-004C |
|---:|---|---|---|---|
| 45 | incorrecto | parcialmente_correcto | incorrecto | parcialmente_correcto |
| 46 | incorrecto | parcialmente_correcto | incorrecto | incorrecto |
| 47 | incorrecto | parcialmente_correcto | incorrecto | incorrecto |

## Evaluación de extracción de EVAL-003

Se intentaron los 960 pares de los seis campos definidos por v3; hubo 938 ratings válidos (97,71 % de cobertura de esos pares; 73,28 % de las 1.280 filas originales). Los 22 ratings ausentes pertenecen a cuatro agrupaciones con errores de contrato por identificadores de evidencia duplicados: `phi4-mini:latest / IMCAP-2027-INFOME` (6), `ministral-3:8b / 925729` (5), `qwen3:4b / IMCAP-2027-INFOME` (6) y `qwen3:4b / 900317` (5). Cada llamada tuvo como máximo un reintento; se conservaron ambos intentos y no se asignó etiqueta a esos 22 pares.

Puntuación media: `correcto`=1, `parcialmente_correcto`=0,5 e `incorrecto`=0; se excluye `indeterminado` de la media, pero se cuenta en las categorías. La proporción aceptable es `correcto` + `parcialmente_correcto` sobre ratings válidos.

| Puesto | Modelo extractor | Aceptables | Media | Cobertura | Latencia media extractor |
|---:|---|---:|---:|---:|---:|
| 1 | gpt-6-luna | **90,0 %** | **0,742** | 120/120 | 5.488 ms |
| 2 | gemma4:e4b | 83,3 % | 0,606 | 120/120 | 2.994 ms |
| 3 | qwen3.5:4b | 83,3 % | 0,599 | 120/120 | 6.744 ms |
| 4 | phi4-mini:latest | 82,5 % | 0,523 | 114/120 | 3.625 ms |
| 5 | qwen3.5:9b | 80,0 % | 0,617 | 120/120 | 10.005 ms |
| 6 | ministral-3:8b | 80,0 % | 0,555 | 115/120 | 11.971 ms |
| 7 | qwen3.5:2b | 68,3 % | 0,462 | 120/120 | 2.630 ms |
| 8 | qwen3:4b | 10,1 % | 0,079 | 109/120 | 3.402 ms |

La latencia y tokens de extracción son las mediciones de EVAL-003 (20 inferencias por modelo, incluyendo reutilizaciones identificadas allí). El uso del juez se informa por separado en `model-ranking.csv` y `definitive-metrics.json`, sin atribuir coste monetario: 212 intentos, 2.842.491 tokens de entrada, 134.246 de salida y 6.553 tokens de razonamiento reportados; latencia acumulada 3.114 s. Los contadores de razonamiento son los que expone el adaptador y pueden no representar el razonamiento total. En las tablas por campo, el tiempo/tokens de una llamada agrupada se prorratea entre los ratings válidos de esa respuesta.

## Recomendación

Adoptar **Luna medium como juez para el conjunto definitivo**: en los 48 pares alcanzó mayor concordancia multicategórica y dicotómica que Astra high, con cobertura completa. Mantener visibles los desacuerdos humanos, en particular el falso aceptable del caso 45; este resultado no convierte al juez en verificador factual.

Para el extractor, **GPT-6 Luna** queda primero por proporción aceptable (90 %) y puntuación media (0,742). La ventaja debe interpretarse junto con la limitación de autoevaluación: Luna también juzga sus propias extracciones, aunque el nombre del modelo candidato se ocultó en los prompts. Gemma4:e4b ofrece la menor latencia (2.994 ms) con 83,3 % aceptable si se prioriza ejecución local rápida.

## Artefactos

- `judge-results.jsonl`, `judge-effective-results.jsonl`: fase de 48 pares y ratings válidos.
- `full-judge-results.jsonl`, `full-effective-results.jsonl`: llamadas incrementales/reanudables y resultados compatibles con v3.
- `all-pairs-evaluation.jsonl`: ledger de las 1.280 filas, incluidos los estados ausentes y los campos fuera del esquema.
- `judge-comparison-48.json`/`.csv`, `metrics.json`: valoraciones por par, acuerdos, kappas, matrices, casos 45–47 y cobertura.
- `definitive-results.csv`: resultados por modelo, campo, nivel Gold/Silver y categoría.
- `model-ranking.csv`: clasificación y consumo de extracción/juez por modelo.
- `definitive-metrics.json`, `model-preflight.json`, `judge-configuration.json`, `reproducibility.json`: métricas, configuración y trazabilidad.
