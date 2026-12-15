# Resultados

## Recuperación

Las seis búsquedas produjeron 60 candidatos híbridos. Con relevancia binaria ≥1, la media macro es Precision@5=0.333 y nDCG@5=0.775; la tabla `discovery-metrics.csv` conserva denominadores y consultas definidas. El control negativo no tiene positivos conocidos, por lo que recall y MRR se dejan indefinidos. No se interpreta el top-10 como recomendación final del asistente.

## Investigación documental

Las valoraciones semánticas de conclusión fueron A: {'incorrecto': 7, 'parcialmente_correcto': 5} (n=12) y C: {'incorrecto': 4, 'correcto': 3, 'parcialmente_correcto': 3} (n=10). En C se excluyeron dos conclusiones con interrupción técnica, aunque sus resultados brutos permanecen. Se valoraron también los hallazgos por separado; consulte `research-quality.csv` y `research-claim-assessments.jsonl`. Varias salidas locales conservaron información en hallazgos que no llegó a la conclusión.

## Elegibilidad

Se generaron 14 evaluaciones de perfil de las 16 previstas; dos casos C (E05/E06) se interrumpieron antes del servicio. Se revisaron semánticamente tres pares (EUCF, vivienda, FARM2FORK) mediante el juez, excluyendo E05/E06 por incongruencia de referencia. Los resultados por etapas, requisito y decisión global están en los CSV correspondientes. En EUCF aparecen errores de cautela excesiva y decisiones globales que no reflejan de modo consistente el requisito de composición; véase `case-studies.md`.

## Conversación integrada

Se inspeccionaron 12 turnos en cuatro conversaciones locales. El bloque es exploratorio y no ofrece estimación generalizable.

## Caracterización offline

La cobertura de campos informados antes/después de RAG se muestra a continuación. El incremento es cobertura, no exactitud. EVAL-002-FINAL utilizó 110 chunks (111 excluidos), con 27,30 s de recuperación media y 10,67 s de inferencia media.

| Campo | Metadatos | RAG | Cambio (pp) |
|---|---:|---:|---:|
| summary | 100% | 100% | +0.0 |
| topics | 90% | 95% | +5.0 |
| sectors | 55% | 65% | +10.0 |
| activities | 80% | 95% | +15.0 |
| target_entities | 40% | 80% | +40.0 |
| geographic_scope | 40% | 70% | +30.0 |
| participation_mode | 0% | 20% | +20.0 |
| funding_type | 50% | 70% | +20.0 |

Los ocho clasificadores completaron 20/20 casos. Gold contiene 40 anotaciones revisadas y Silver 120 asistidas por Astra; Silver no es una referencia independiente.

| Modelo | Ejecución | Cobertura | Gold | Silver | Latencia media (s) |
|---|---:|---:|---:|---:|---:|
| qwen3.5:9b | 20/20 | 91.2% | 60.0% | 60.0% | 10.01 |
| qwen3.5:4b | 20/20 | 86.2% | 60.0% | 66.7% | 6.74 |
| qwen3.5:2b | 20/20 | 95.0% | 60.0% | 50.0% | 2.63 |
| qwen3:4b | 20/20 | 60.0% | 20.0% | 66.7% | 3.40 |
| phi4-mini:latest | 20/20 | 100.0% | 60.0% | 40.0% | 3.63 |
| gemma4:e4b | 20/20 | 82.5% | 50.0% | 73.3% | 2.99 |
| ministral-3:8b | 20/20 | 95.0% | 40.0% | 40.0% | 11.97 |
| gpt-6-luna | 20/20 | 60.0% | 70.0% | 83.3% | 5.49 |

EVAL-004A/FIX sigue siendo un piloto de calibración de 24 pares; no se extrapola a 960.

## Juicio semántico y uso

La calibración EVAL-004A cambió de {'correcto': '5', 'parcialmente_correcto': '9', 'incorrecto': '9', 'indeterminado': '1'} a {'correcto': '11', 'parcialmente_correcto': '4', 'incorrecto': '9', 'indeterminado': '0'} entre versiones del juez, en la misma muestra de 24 pares; es un cambio descriptivo, no validación. EVAL-007 usó 15 llamadas efectivas de Luna, con 262168 tokens de entrada, 22355 de salida y 446.0 s acumulados en las llamadas efectivas. Se conservan 18 intentos, incluidos fallos técnicos, dentro del límite de 24.
