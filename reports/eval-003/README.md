# EVAL-003 — benchmark técnico del clasificador

Estado: **ejecución completa**. La referencia Gold/Silver y las predicciones quedan preparadas para evaluación semántica posterior; esta carpeta no contiene puntuaciones semánticas.

## Ejecución

Se usaron los 20 contextos RAG completos de `eval-002-final/reference-v2-rag.json`. Antes de procesar cada convocatoria, el ejecutor comprobó el fingerprint; la validación final comparó también el contenido JSON de cada contexto con Astra. Los ocho modelos coinciden exactamente en las 20 convocatorias. No se repitió recuperación documental.

Los ocho lotes terminaron con 20/20 inferencias completas, contrato válido y sin errores de exportación. Se reutilizaron 11 inferencias compatibles (4 de Qwen 3.5 9B y el piloto BDNS 918664 de cada otro modelo); las restantes 149 se ejecutaron durante el lote. Se generaron 1.280 filas candidato-referencia: 320 Gold y 960 Silver. No hubo modelos excluidos.

| Modelo | Informados / 160 campos | Listas vacías | `unknown` | Media latencia (ms) |
|---|---:|---:|---:|---:|
| qwen3.5:9b | 153 | 0 | 7 | 10005 |
| qwen3.5:4b | 149 | 1 | 10 | 6744 |
| qwen3.5:2b | 156 | 0 | 4 | 2630 |
| qwen3:4b | 128 | 13 | 19 | 3402 |
| phi4-mini:latest | 160 | 0 | 0 | 3625 |
| gemma4:e4b | 146 | 2 | 12 | 2994 |
| ministral-3:8b | 156 | 4 | 0 | 11971 |
| gpt-6-luna | 128 | 14 | 18 | 5488 |

Los valores informados no son una medida de exactitud. Una lista vacía o `unknown` se conserva como salida del modelo. Las latencias y tokens por inferencia están en `technical-metrics.json`; los datos por fuente/campo y medidas de dispersión también están allí.

## Gold/Silver

La consolidación se hizo enlazando identificadores de anotación del XLSX con la referencia Astra. Hay 40 anotaciones Gold revisadas (38 correctas y dos parcialmente correctas corregidas) y 120 Silver no revisadas. Las dos correcciones de `geographic_scope` para BDNS 882064 y 918664 son `['España']`. El archivo de referencia Astra original no se modificó.

## Identidad, parámetros y límites

Las identidades, digests, metadatos de Ollama disponibles, parámetros efectivos, GPU y versiones están en `model-manifest.json`. Todos los modelos locales completaron con ejecución verificada al 100 % en GPU y ventana efectiva 8192. Codex CLI registró GPT-6 Luna y versión 0.177.3; no informa una ventana efectiva comparable ni garantiza temperatura cero. El presupuesto 8192 es común para construir los contextos; no se atribuye como ventana efectiva de Codex.

Los fingerprints de configuración difieren entre SEDIA y BDNS porque las consultas de recuperación de contexto registradas tienen variantes idiomáticas por fuente. En este benchmark no se usó esa configuración para volver a recuperar: los contextos congelados y su contenido sí son idénticos a los de Astra convocatoria por convocatoria. Los parámetros efectivos de inferencia se conservan en cada exportación.

Las mediciones de Ollama y Codex CLI proceden de contadores reportados por proveedores distintos y no son directamente equivalentes en todos sus componentes. Las métricas se limitan a inferencia del clasificador, sin latencia histórica de recuperación. Reutilizaciones mantienen su latencia original y están identificadas como tales.

La configuración operativa sigue seleccionando `qwen3.5:9b`; los registros `classification_experiment` permanecen inactivos. No se modificaron prompts, contrato, recuperación, embeddings ni corpus. El estado original operativo no se sobrescribió.

## Artefactos

- `reference-gold-silver.json`: referencia lógica consolidada.
- `human-review-completed.xlsx`: copia del archivo de revisión recibido.
- `model-manifest.json`: identidades y parámetros disponibles.
- `execution-status.json`: avance, reutilización y configuración por modelo.
- `technical-metrics.json`: métricas técnicas globales, por modelo, fuente y campo.
- `model-comparison.csv`: resumen técnico tabular.
- `predictions.jsonl`: 1.280 pares por campo, con referencia Gold/Silver y trazabilidad documental.
- `reproducibility.json`: revisión, configuración y fingerprints de contexto.
- `runs/`: exportación completa de cada modelo.

No se implementó el evaluador semántico automático ni se inició otro hito.
