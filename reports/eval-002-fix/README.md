# EVAL-002-FIX — piloto RAG

## Resultado

El modo `rag` reutiliza `CorpusRetrieval.search_documents()` con cuatro consultas fijas por idioma y `grant_id` explícito. El buscador aplica las capturas vigentes, la aplicabilidad existente y la fusión híbrida. Los resultados se deduplican por `chunk_id`, se distribuyen por grupo de consulta y se incorporan al contexto común bajo el mismo preflight y contrato de ocho campos. La configuración operativa conserva `classification_context.mode: metadata`.

La caracterización operativa y la experimental utilizan el mismo constructor. Las búsquedas documentales ocurren al clasificar explícitamente; las representaciones e indexación de convocatorias y las búsquedas normales del catálogo mantienen el contexto de metadatos y no disparan consultas RAG. No se modificaron prompts, documentos, chunks, embeddings ni índices.

## Ejecución

Commit de partida: `99946a7eb362f15717526cefa9424deee8cc9cb1`. Lote piloto: cuatro convocatorias solicitadas. Astra metadata reutilizó las cuatro inferencias previas de EVAL-002. Qwen metadata se ejecutó para las cuatro convocatorias. Se completaron cuatro resultados Astra RAG y tres Qwen RAG; Qwen RAG para BDNS `918664` produjo JSON inválido en dos intentos explícitos, conservados como fallidos.

Identidades verificadas:

- Astra: `gpt-6-astra`, Codex CLI `0.177.3`, razonamiento `high`.
- Qwen: `qwen3.5:9b`, digest `56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`, Ollama `0.40.17`, ejecución `100% GPU`.
- Contexto/limites: contexto máximo `8192`, salida máxima `1200`; sin cambio de configuración operativa.

| Modelo / contexto | Convocatorias completas | Informados | Abstenciones | Fragmentos únicos medios | Tokens estimados de fragmentos medios | Recuperación media | Inferencia media | Total medio |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Astra / metadata | 4 | 15/32 | 17/32 | 0 | 0 | 0 s | 9.78 s | 9.78 s |
| Astra / RAG | 4 | 28/32 | 4/32 | 7.75 | 2,405 | 26.79 s | 10.26 s | 37.05 s |
| Qwen / metadata | 4 | 17/32 | 15/32 | 0 | 0 | 0 s | 3.72 s | 3.72 s |
| Qwen / RAG | 3 de 4 | 23/24 | 1/24 | 7.33 | 2,437 | 26.87 s | 11.16 s | 38.02 s |

La comparación dispone de 56 pares convocatoria-campo-modelo con ambos resultados; 47 valores difieren. Astra pasa de 15/32 a 28/32 campos informados (+13). Para las tres convocatorias con Qwen RAG completado, metadata tenía 12/24 y RAG 23/24 (+11). El resultado ausente de BDNS `918664` no se cuenta como abstención.

### Campos prioritarios

| Modelo / modalidad | `target_entities` informados | `geographic_scope` informados | `participation_mode` | `funding_type` informados |
|---|---:|---:|---|---:|
| Astra / metadata | 1/4 | 1/4 | 0/4 (4 `unknown`) | 2/4 |
| Astra / RAG | 4/4 | 3/4 (1 lista vacía) | 1/4 (3 `unknown`) | 4/4 |
| Qwen / metadata | 1/4 | 1/4 | 0/4 (4 `unknown`) | 2/4 |
| Qwen / RAG | 3/3 | 3/3 | 2/3 (1 `unknown`) | 3/3 |

`unknown` y las listas vacías se contabilizan aparte y no se tratan como error.

## Inspección cualitativa y límites

- En DIGITAL ECCC, los fragmentos del documento de convocatoria incluyen las secciones sobre tipo de acción, financiación y condiciones de admisibilidad. Ambos modelos pasan `funding_type` de `unknown` a `grant`; Qwen añade `consortium`. Hay evidencia de roles de beneficiario y co-solicitantes, pero la condición exacta de obligatoriedad debe cotejarse con las secciones completas antes de aceptar esa clasificación.
- En HORIZON FARM2FORK, ambos modelos identifican participación `consortium`, entidades destinatarias y ámbito geográfico a partir de fragmentos del programa de trabajo y del anexo general. Esa evidencia es potencialmente pertinente, pero su aplicación al topic específico debe confirmarse en revisión humana.
- En BDNS `896999`, ambos modelos extraen pequeñas empresas/entidades beneficiarias y España a partir del extracto y de la convocatoria NEOTEC. Las anotaciones amplían cobertura, aunque la exportación conserva los chunks exactos para revisar condiciones y alcance.
- En BDNS `918664`, Astra aporta entidades beneficiarias y alcance a partir del texto de requisitos de participación. Qwen produjo una cadena JSON truncada dos veces; no se reparó ni normalizó automáticamente.
- Algunos chunks heredados contienen envoltorios serializados como texto (`{'text': ...}`). Se conservan tal cual para no introducir una normalización documental fuera de alcance. Deben considerarse al revisar la calidad de la evidencia.

RAG aumenta la cobertura observada, pero añade unos 27 segundos de recuperación por convocatoria y no demuestra por sí mismo que cada etiqueta sea correcta o aplicable. Se recomienda revisar las referencias antes de cambiar el modo operativo. `metadata` sigue activo y no se regeneró el corpus completo.

## Artefactos

- `astra-metadata.json`, `astra-rag.json`, `qwen-metadata.json`, `qwen-rag.json`: exportaciones persistidas con IDs de caracterización/inferencia y configuración; la de Qwen RAG incluye los errores y la convocatoria incompleta.
- `comparison.json`: comparación por convocatoria, campo, modelo y modalidad; incluye valores y contexto documental/evidencia seleccionados.
- `metrics.json`: distribución de cobertura, abstenciones, fragmentos, tokens, latencias e incidencias.
- `reproducibility.json`: commit de partida, lote, ejecución e identidades de modelo.

## Comandos

Ejecutar el lote completo (20 convocatorias del manifiesto experimental) con Astra RAG:

```bash
public-grants evaluation run \
  --model gpt-6-astra \
  --reasoning-effort high \
  --context-mode rag \
  --run-id reference-v1-rag
```

Con Qwen en GPU:

```bash
public-grants evaluation run \
  --model qwen3.5:9b \
  --context-mode rag \
  --run-id qwen-v1-rag
```

Filtrar estado/exportación por modo con `--context-mode metadata|rag`; para reintentar fallos se requiere `--retry-failed`. Las exportaciones parciales aceptan `--allow-incomplete`.

## Validación

Suite unitaria completa sin integración externa: **189 pasadas**. No se ejecutaron pruebas externas. El piloto real verificó Astra por Codex CLI y Qwen sobre Ollama/GPU; el único fallo de inferencia fue Qwen RAG para `918664`.
