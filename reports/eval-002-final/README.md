# EVAL-002-FINAL — referencia Astra RAG

## Resultado

Referencia provisional pendiente de revisión humana. Se completaron las 20 convocatorias del manifiesto (10 SEDIA y 10 BDNS), con 160 anotaciones estructuralmente válidas en los ocho campos. No hubo errores de inferencia, convocatorias ausentes, duplicadas ni resultados ambiguos.

Se reutilizaron cuatro inferencias Astra del piloto RAG con el presupuesto corregido (DIGITAL-ECCC…, HORIZON-CL6…FARM2FORK…, BDNS 918664 y 896999); se generaron 16 inferencias nuevas. Las 20 usan Astra, Codex CLI 0.177.3 y razonamiento alto.

La latencia media persistida de inferencia fue 10,67 s; el contador medio de entrada informado por Codex fue 13 527 tokens (salida: 286). Se seleccionaron 110 chunks en total (media 5,5) y se excluyeron 111 por presupuesto (media 5,55). La recuperación registró 27,30 s de media; para los cuatro resultados reutilizados, esa latencia corresponde a su ejecución piloto original. Desgloses por SEDIA/BDNS y conteos de errores están en `quality.json`.

## Cobertura

| Campo | Informados | Listas vacías | unknown |
|---|---:|---:|---:|
| summary | 20/20 (100 %) | 0 | 0 |
| topics | 19/20 (95 %) | 1 | 0 |
| sectors | 13/20 (65 %) | 7 | 0 |
| activities | 19/20 (95 %) | 1 | 0 |
| target_entities | 16/20 (80 %) | 4 | 0 |
| geographic_scope | 14/20 (70 %) | 6 | 0 |
| participation_mode | 4/20 (20 %) | 0 | 16 |
| funding_type | 14/20 (70 %) | 0 | 6 |

La cobertura RAG supera descriptivamente el baseline metadata en topics (+1), sectors (+2), activities (+3), target_entities (+8), geographic_scope (+6), participation_mode (+4) y funding_type (+4); summary permanece igual. Esta diferencia no mide exactitud: la aplicabilidad de la evidencia y la corrección de cada campo requieren revisión humana. La comparación detallada por campo y fuente está en `metadata-vs-rag.json`.

## Muestra humana

`human-review-sample.xlsx` contiene 40 anotaciones, cinco por campo y reparto 20 SEDIA/20 BDNS, con semilla 20261212. La hoja principal incluye el contexto exacto; la pestaña `Fragmentos y referencias` presenta cada chunk y su referencia documental mediante el ID de anotación. La valoración inicia como `pendiente`; las opciones controladas incluyen `parcialmente_correcto`. La muestra incorpora valores informados y abstenciones cuando estaban disponibles en los estratos. No se incluyen resultados de otros modelos.

## Reproducibilidad y límites

La configuración registrada está en `reproducibility.json`; las trazas completas, prompts, contextos, chunks, fingerprints e identidades están en `reference-v2-rag.json`. 8192 tokens es el presupuesto común de contexto y preflight. Codex no expone en este contrato un límite efectivo de ventana de 8192; los contadores de entrada de Astra no deben compararse directamente con esa ventana local. La solicitud de temperatura fue 0, pero CodexCLIProvider no informa ni garantiza ese parámetro como efectivo.

Los dos fingerprints de configuración reflejan las consultas multilingües ya existentes: consultas inglesas para SEDIA y españolas para BDNS. El resto de los parámetros congelados coincide. La base operativa conserva `qwen3.5:9b` y modalidad `metadata`; la ejecución experimental no activó configuraciones de Astra ni cambió esa selección.

Artefactos previos de metadata, pilotos RAG y RAG con presupuesto corregido permanecen intactos. No se alteró la configuración operativa ni la caracterización operativa. No se ejecutó el lote mediante otros modelos.
