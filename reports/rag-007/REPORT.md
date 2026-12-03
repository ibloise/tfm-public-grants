# RAG-007 — Verificación, consolidación y cierre

## 1. Resumen ejecutivo

Se implementaron los controles de RAG-006, la verificación determinista y por
LLM, la consolidación conservadora y una CLI independiente por etapa. Se
materializó `corpus/` con FTS5 vigente y perfil E5 real completo. La inferencia
se hizo con `qwen3.5:9b` Q4_K_M en RTX 3060, digest
`56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`, contexto
4096, confirmación Ollama `100% GPU`.

El caso histórico BDNS de `total_budget = 1.817.944 EUR`, cita E003, pasó
validación determinista y obtuvo `supported` del verificador; su representación
consolidada conserva el ámbito histórico y selecciona el valor conforme a la
política. En la extracción nueva de BDNS, el modelo no volvió a localizar ese
importe; una justificación citó E-codes sin declararlos. Para SEDIA, las
respuestas actuales de max grant, duración y tipos de entidad alcanzaron el
límite de generación. Se conservaron como truncadas. La consolidación SEDIA
queda `unknown`.

**Recomendación: CONDITIONAL GO para ELIG-001.** La cadena funciona y es
trazable, pero la recuperación/extracción piloto produce resultados parciales
y no demuestra completitud. ELIG-001 debe tratar campos desconocidos e
incidencias como indeterminados y consumir evidencias/candidatos, nunca asumir
ausencia o certeza jurídica.

## 2. Correcciones de RAG-006

- Catálogo activo `grant-field-catalog-v2`; se conservó el JSON v1 histórico.
  Modelos Pydantic y JSON Schema derivan del mismo registro por tipo. Decimal
  excluye floats/no finitos; duración, enteros, listas, categorías, condiciones,
  cardinalidades, estados y moneda se validan explícitamente. Los campos de
  tipo `list` del v2 usan un `ListValue` único con elementos internos.
- Alternativas tipadas con citas propias, ámbito y condiciones. Se rechazan
  alternativas no fundadas, inválidas o duplicadas con normalización decimal.
- La tarea declara bundle compartido o mapa por grupo. Se comprueba fingerprint,
  convocatoria, captura y procedencia. No hay fallback posicional.
- Preflight de contexto separa componentes estimados y margen; tokens reales
  Ollama se archivan. El estimador es aproximado; se informa `length` aunque
  JSON fuera recuperable. No hay recorte silencioso.
- Ollama exige GPU íntegra según `size_vram / size`, contexto efectivo presente
  y coincidente, con comprobación pre/post. La identidad se cachea por digest.
  El método GPU es una señal de Ollama, no una prueba física absoluta.
- El hash del prompt cubre mensajes efectivos y esquema. La persistencia guarda
  manifiesto inicial y artefactos de llamada incrementalmente; una interrupción
  conserva las llamadas previas.
- La validación revisa citas en justificaciones, citas individuales de
  alternativas y presencia literal conservadora de `original_value`.

Los artefactos históricos no se reescribieron. El informe de pruebas registra
compatibilidad y revisión determinista sobre ellos.

## 3. Corpus operativo

`corpus/` contiene 33 documentos, 1.790 relaciones, 11.107 chunks y 500.409
ocurrencias. FTS5 tiene 11.107 entradas vigentes y ninguna pendiente. El perfil
E5 usa `intfloat/multilingual-e5-small`, revisión
`d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`, 384 dimensiones, float32, L2,
`chunk-context-v1`, `window_mean`. Cobertura 11.107/11.107, sin errores ni
vectores inválidos; lote 128, CUDA, sin descargas.

La primera pasada se interrumpió con 7.936 embeddings válidos ya persistidos y
manifiesto aún `building`. Se reanudó: 10.880 vectores se reutilizaron y 227
se generaron, completando la cobertura. Los dos manifiestos se conservan; el
completo es `e5-build-resume.json`. Los originales documentales no se
modificaron; SQLite y vectores permanecen locales y no se añaden al repositorio.

## 4. Verificación y consolidación

`DeterministicVerifier` vuelve a ejecutar validación actual de forma por campo,
comprueba referencias, transcripción y compatibilidad documental, y retiene
fallos globales si el JSON no parsea. `SemanticVerifier` evalúa un candidato
por llamada, usa sólo las citas, omite la justificación del extractor y guarda
prompt y respuesta original. Los estados de extracción y verificación no se
fusionan.

`ConsolidatedCall` incluye todos los campos pedidos, valores candidatos,
procedencia, estados, capturas y política aplicada. Sólo selecciona candidato
válido `supported` sin discrepancia respaldada. No usa mayoría. El ejemplo
BDNS histórico resuelto es
[`bdns-945390-f1c13bc8c95b.json`](examples/bdns-945390-f1c13bc8c95b.json).
El resultado BDNS del smoke nuevo conserva incertidumbre en
[`bdns-945390-2adeba20c13b.json`](examples/bdns-945390-2adeba20c13b.json);
SEDIA queda en unknown en
[`sedia-HORIZON-CL6-2027-02-FARM2FORK-03-36033c9fc5b6.json`](examples/sedia-HORIZON-CL6-2027-02-FARM2FORK-03-36033c9fc5b6.json).

## 5. Regresiones históricas

- **BDNS total_budget:** el artefacto histórico conserva 1.817.944,00 EUR y
  E003. La revalidación da `normalized_match`; Qwen verifica `supported`. Este
  artefacto no tiene captura fijada en su tarea histórica.
- **BDNS grouped max_grant:** la salida histórica `ambiguous` incluía una
  alternativa `null` con propiedad ajena `reasoning`, no alternativas tipadas.
  El esquema actual la rechaza como fallo global; no se convierte en
  `not_found` ni se corrige automáticamente.
- **BDNS fieldwise max_grant:** `not_found` permanece limitado a su bundle; no
  demuestra ausencia en la convocatoria.
- **SEDIA eligible_entity_types:** la salida histórica mencionaba E005 en la
  justificación, pero declaró sólo E004. El nuevo validador marca
  `justification_mentions_undeclared_citation`; además el valor anterior no
  corresponde al contrato de lista v2.
- **SEDIA project_duration:** `not_found` se conserva como estado semántico,
  con evidencias de plantilla sin plazo numérico; no se promociona a
  `not_stated` ni a ausencia documental.

Los resultados detallados están bajo `historical-validation/`. Las
consolidaciones actuales no heredan automáticamente capturas históricas.

## 6. Smoke funcional real

Se construyeron seis EvidenceBundle con recuperación híbrida y E5 real: tres
por convocatoria (económico, duración y elegibilidad), con ocho evidencias y
presupuesto de bundle de 2.400 tokens. Los artefactos persistidos están en
`evidence-runs/`. La extracción intentó cuatro campos SEDIA y dos campos BDNS,
además de una llamada grouped BDNS. Las corridas están en
`extraction-runs/`; se mantuvieron resultados negativos.

| Caso | Resultado determinista | Verificación/consolidación |
|---|---|---|
| BDNS total_budget nuevo | `not_found` con E001/E002/E003/E005 mencionadas pero no declaradas en citas; rechazado | No seleccionable |
| BDNS max_grant nuevo | `insufficient_evidence`, formato/citas válidas; explica porcentaje y remisión a anexo | `unsupported`; campo consolidado `unknown` |
| SEDIA total_budget | `not_found`; referencias en justificación no declaradas | No seleccionable |
| SEDIA max_grant | Respuesta truncada con `num_predict=512` (segunda llamada fieldwise con 768 también truncada) | No verificada |
| SEDIA project_duration | Respuesta truncada con `num_predict=256` | No verificada |
| SEDIA eligible_entity_types | Respuesta truncada con `num_predict=768` | No verificada |
| BDNS total_budget histórico | 1.817.944 EUR, cita E003, transcripción normalizada encontrada | `supported`, ejemplo histórico `resolved` |

El verificador etiquetó `unsupported` el candidato BDNS actual `max_grant`.
Sus checks (`value_extractable=false`) y explicación dicen que las citas no
permiten obtener importe monetario fijo; por ello, el resultado parece
coherente con la extracción `insufficient_evidence`, pero la etiqueta
`unsupported` evalúa de forma ambigua el estado (ausencia de valor) en vez de
un valor afirmado. Se conserva como posible inconsistencia del verificador, no
como rechazo de un importe concreto. La consolidación queda `unknown`. Esto no
afirma que el documento completo carezca de otros importes; el verificador sólo
vio las citas proporcionadas.

## 7. Coste y estado del modelo

Las ocho llamadas de extracción consumieron 18.066 tokens de entrada, 3.816 de
salida y 93,66 s de tiempo de proveedor. Cinco terminaron por `length`; una
llamada adicional grouped BDNS quedó igualmente truncada. Dos verificaciones
semánticas consumieron 1.961 tokens de entrada, 643 de salida y 16,28 s: una
`supported`, una `unsupported`. Ollama informó contexto 4.096, Q4_K_M, digest
esperado y 100% GPU antes/después; memoria GPU observada llegó a 7.253 MiB.

Se produjo un fallo de ejecución al verificar que Ollama había descargado el
modelo: `_loaded_model_status` mantenía un retorno posicional anterior. Se
arregló para devolver estado ausente explícito, se añadió regresión y el
reintento solicitado sobre el caso histórico terminó en `supported`. El
intento fallido, sin inferencia, permanece en `verification-runs/`. Una primera
consolidación previa a corregir el lector CLI se conserva en `intermediate/` y
no forma parte de los ejemplos evaluativos.

Los tokens reportados por el proveedor y el estimador UTF-8 no son idénticos;
se guardan por separado. Los tiempos de recuperación de `metrics.json` incluyen
carga de proceso/modelo E5 y no deben leerse como latencia pura del ranking.

## 8. Pruebas y artefactos

`.venv/bin/python -m pytest -q -rs`: **338 passed, 7 skipped, 0 failed en
14.44 s**. Los skips son integraciones HTTP opcionales. Detalle en
[`test-results.md`](test-results.md).

- `metrics.json`: métricas estructuradas.
- `REPRODUCE.md`: comandos y condiciones reproducibles.
- `evidence-runs/`, `extraction-runs/`, `verification-runs/` y `examples/`:
  bundles, respuestas crudas, validaciones y consolidados.
- `experiment-manifest.json`: identidad de código, corpus, perfiles y modelos.

## 9. Limitaciones y ELIG-001

El piloto no ofrece precisión estadística ni revisión humana exhaustiva. La
recuperación puede no seleccionar el documento o fragmento definitivo; el
corpus conserva 27 limitaciones catalogales y 582 limitaciones de chunking.
El formato estructurado no hace que una cita sea semánticamente suficiente.
El mismo modelo puede compartir errores entre extracción y verificación. Las
salidas truncadas no se repararon y los campos sin valor no se rellenaron.

**CONDITIONAL GO para ELIG-001.** Puede consumir `ConsolidatedCall` si exige
separar valor seleccionado, alternativas, unknown, estado de verificación,
evidencias y limitaciones. Los campos `unknown` o candidatos no respaldados
deben producir elegibilidad indeterminada, no cumplimiento/incumplimiento.
No se implementó evaluación de elegibilidad en este hito.
