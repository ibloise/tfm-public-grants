# Validación acotada de CUDA sobre el corpus real — Pre-RAG-005

Fecha: 2026-12-01. No se implementó RAG-005, no se cambió la configuración semántica y no se escribieron vectores en ninguna base de datos.

## 1. Resumen ejecutivo

CUDA funciona desde el proceso Python del virtualenv cuando se ejecuta con acceso al dispositivo. El sandbox ordinario de Codex no expone `/dev/nvidia*`: allí `nvidia-smi` falla y PyTorch informa CUDA no disponible. La comprobación autorizada fuera del sandbox encontró el mismo `.venv`, el driver funcionando y la RTX 3060 visible. Es una limitación de aislamiento del sandbox, no un fallo del driver, PyTorch o del entorno Python.

Se validó el proveedor real de RAG-004 sobre una muestra reproducible de **513 chunks reales** de una copia aislada del catálogo (11.107 chunks, 11.107 embeddings CPU completos). Hubo 652 ventanas de entrada en la muestra; 93 chunks requirieron más de una ventana y ninguno se truncó. No se observaron vectores inválidos ni OOM.

En la muestra completa, GPU batch 128 alcanzó **139,9 chunks/s**, frente a 98,4 chunks/s con batch 64. Su pico fue 1,60 GiB asignados y 2,08 GiB reservados por Torch, con 4,83 GiB libres reportados después de esa configuración. Batch 256 se omitió para la muestra completa por el guardia preventivo de margen VRAM; en el subconjunto común de 96 chunks sí completó, pero fue más lento que 64/128.

La comparación numérica CPU/GPU fue estrecha y los rankings top-5/top-10 quedaron idénticos en las 15 consultas probadas. **Recomendación: CONDITIONAL GO** para continuar con RAG-005 si la generación se ejecuta desde un entorno que tenga acceso CUDA. En el sandbox ordinario de Codex, CUDA sigue aislada; hay que usar la terminal del equipo o solicitar ejecución autorizada fuera del sandbox.

## 2. Acceso CUDA desde Codex y entorno efectivo

Equipo declarado: Intel Core i7-9700F, 16 GB de RAM y NVIDIA RTX 3060 12 GB (GA106, PCI `10de:2503`), Fedora 45 KDE.

Comprobaciones dentro del sandbox:

- No encontró `/dev/nvidia*`; `nvidia-smi` no pudo comunicarse con el driver.
- `.venv/bin/python` era Python 3.13 del proyecto, Torch `2.15.0+cu132`, Sentence Transformers `5.7.0`, Transformers `5.24.1` y runtime CUDA de Torch `13.2`.
- `torch.cuda.is_available()` fue `False`; `device_count()` fue 0.

Con autorización para ejecutar fuera del sandbox:

- `/dev/nvidia0`, `/dev/nvidiactl`, `/dev/nvidia-uvm` y nodos relacionados estaban presentes.
- `nvidia-smi` detectó la NVIDIA RTX 3060, driver KMD/UMD `620.73.04`, 12.288 MiB de VRAM. Al iniciar el benchmark había 2.013 MiB usados y 9.912 MiB libres.
- El encabezado de `nvidia-smi` mostraba CUDA UMD `13.5`; los metadatos de Torch indican instalador `pip`, sin `direct_url.json`, de modo que no se conoce el índice original del wheel. No había variables de entorno `CUDA_*`/`NVIDIA_*` configuradas.
- El mismo `.venv/bin/python` informó Torch `2.15.0+cu132`, runtime `13.2`, CUDA disponible, un dispositivo y nombre `NVIDIA GeForce RTX 3060`; una multiplicación matricial `512x512` se ejecutó en `cuda:0`.
- El modelo cargó en CPU y GPU. La carga inicial medida por el runner fue 10,95 s en CPU y 3,87 s en GPU; un proceso suplementario midió 4,83 s en GPU.

El kernel y driver vistos en el diagnóstico anterior eran Fedora `7.3.6-300.fc45.x86_64` y NVIDIA `620.73.04`; Secure Boot estaba desactivado. No se reinstalaron ni modificaron drivers, CUDA o paquetes Python. La metadata indica instalación por pip y build `+cu132`; no permite recuperar el índice exacto que instaló el wheel.

## 3. Configuración y metodología

Se usó `SentenceTransformerProvider` de `public_grants.rag.embeddings`, con modelo local y revisión inmutable `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`. El perfil es `emb-85e62122d1201e444c16e0acc25c399c8fa02ef36e87065e5a64935c8454ff27`, igual al perfil CPU preexistente. Configuración semántica efectiva: `chunk-context-v1`, prefijos `passage: ` / `query: `, `window_mean`, máximo 512 tokens, agregación media de ventanas, Float32 y normalización L2. No se habilitó autocast ni precisión reducida; parámetros del modelo `torch.float32`, `torch.backends.cuda.matmul.allow_tf32=False`. Sentence Transformers pone el modelo en modo evaluación dentro de `encode()`; no se alteraron estas opciones.

Se abrió en modo solo lectura la copia aislada `/tmp/tfm-rag004-corpus` que ya contenía el catálogo y el perfil CPU completo de RAG-004. El `corpus/rag/rag.sqlite3` del checkout no contiene chunks. Se mantuvo la base original del checkout y la copia RAG-004 sin escrituras. Los vectores CPU y GPU regenerados para la muestra vivieron en memoria; los informes no almacenan vectores.

El tokenizer real de E5 midió todos los 11.107 chunks usando `compose_document_input(context,text)`, prefijo y tokens especiales. `window_mean` calculó las ventanas; los estratos son por longitud efectiva inicial. La muestra se seleccionó con semilla `20261201`, asignación por raíz cuadrada de población con mínimo de 16 por estrato cuando disponible y selección determinista para cubrir fuentes, representaciones y tipos de bloque. La cobertura añadió un chunk, dando 513. El subconjunto común CPU/GPU tiene 96 chunks, 16 por estrato. CPU usó dos repeticiones por configuración para acotar duración; GPU usó tres. Hubo calentamiento previo y sincronización CUDA antes/después de mediciones.

## 4. Caracterización del corpus y de la muestra

Distribución efectiva del corpus completo y muestra:

| Estrato tokenizer E5 | Corpus: chunks | Muestra: chunks |
|---|---:|---:|
| 1–32 | 3.963 (35,7 %) | 130 |
| 33–128 | 3.654 (32,9 %) | 125 |
| 129–256 | 1.770 (15,9 %) | 90 |
| 257–512 | 1.100 (9,9 %) | 75 |
| 513–1.024 | 321 (2,9 %) | 47 |
| >1.024 | 299 (2,7 %) | 46 |
| **Total** | **11.107** | **513** |

La muestra deliberadamente sobrerrepresenta entradas largas: contiene 93 chunks multiventana y 46 de más de 1.024 tokens. Incluye SEDIA (493) y BDNS (20); `docling_json` (310), `normalized_sedia_consolidated_capture` (200) y `normalized_json` (3); tipos de bloque `field` (203), `paragraph` (177), `list` (93), `table` (30), `footnote` (9) y `unknown` (1). Se incluyen así campos JSON, párrafos, listas, tablas y notas al pie disponibles en el catálogo.

En el corpus completo hay 10.593 chunks SEDIA y 514 BDNS; 7.040 `docling_json`, 3.967 `normalized_sedia_consolidated_capture` y 100 `normalized_json`. Los bloques son 4.148 párrafos, 4.067 campos, 2.012 listas, 577 tablas, 301 notas al pie y 2 desconocidos.

La muestra suma 138.400 tokens del texto original, 144.854 tokens preparados incluyendo contexto, prefijo y especiales, y 145.419 tokens efectivos sumando las ventanas. Su mediana preparada fue 130 tokens, p95 1.074 y máximo 1.489. Hubo 652 ventanas: 420 chunks usaron una, 47 usaron dos y 46 usaron tres. Cero entradas truncadas. La tabla y los IDs de muestra están en [sample.json](sample.json); el archivo contiene metadatos de selección y no texto ni vectores.

Transformers imprimió avisos al contar algunos inputs completos por encima de 512 tokens (por ejemplo 962 y 1.003). Ese conteo inicial es necesario para elegir `window_mean`; el proveedor dividió esos inputs antes de `model.encode()`. No fueron secuencias largas enviadas directamente al modelo y el contador `truncated` quedó en cero.

En todo el catálogo, el texto original suma 1.496.082 tokens, los inputs preparados 1.637.637 y las ventanas efectivas 1.640.116 tokens en 12.034 ventanas.

Por el muestreo desproporcional, no se extrapola el throughput bruto de las 513 entradas. Se usa una estimación ponderada por estrato, descrita en la sección 10.

## 5. Benchmark documental

Los tres CPU tamaños se midieron sobre los mismos 96 chunks comunes (144 ventanas; 39.501 tokens originales; 40.746 preparados; 40.947 efectivos). GPU midió cada lote sobre la muestra completa de 513 y, por separado, sobre esos mismos 96 chunks para equivalencia directa.

| Dispositivo / conjunto | Lote | Repeticiones | Mediana total | Chunks/s | Ventanas/s | Tokens efectivos/s | Preparación + agregación | Inferencia |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| CPU / 96 común | 16 | 2 | 53,266 s | 1,80 | 2,70 | 769 | 0,465 s | 52,800 s |
| CPU / 96 común | 32 | 2 | 36,945 s | 2,60 | 3,90 | 1.108 | 0,612 s | 36,332 s |
| CPU / 96 común | 64 | 2 | 25,768 s | 3,73 | 5,59 | 1.589 | 0,215 s | 25,554 s |
| GPU / 513 estratificados | 32 | 3 | 5,082 s | 100,9 | 128,3 | 28.614 | 0,548 s | 4,457 s |
| GPU / 513 estratificados | 64 | 3 | 5,216 s | 98,4 | 125,0 | 27.881 | 0,553 s | 4,435 s |
| GPU / 513 estratificados | 128 | 3 | 3,666 s | **139,9** | **177,9** | **39.668** | 1,047 s | 2,638 s |
| GPU / 96 común | 32 | 3 | 1,080 s | 88,9 | 133,4 | 37.930 | 0,284 s | 0,779 s |
| GPU / 96 común | 64 | 3 | 1,002 s | 95,8 | 143,8 | 40.876 | 0,180 s | 0,822 s |
| GPU / 96 común | 128 | 3 | 1,018 s | 94,3 | 141,4 | 40.204 | 0,168 s | 0,832 s |
| GPU / 96 común | 256 | 3 | 1,082 s | 88,7 | 133,1 | 37.835 | 0,165 s | 0,919 s |

No se ejecutó batch 256 sobre los 513 chunks: tras el pico medido en 128, la predicción conservadora no preservaba el margen de 3 GiB libres establecido para esta prueba. En el subconjunto de 96 sí se pudo medir 256 sin OOM, pero no mejoró el throughput frente a 64/128. No se provocó deliberadamente ningún OOM. Las dos repeticiones CPU y la muestra larga explican que las cifras CPU no sean directamente comparables con el piloto sintético anterior.

## 6. Consumo de VRAM

| Configuración GPU | Pico asignado por Torch | Pico reservado por Torch | VRAM libre tras configuración |
|---|---:|---:|---:|
| 32, muestra de 513 | 0,73 GiB | 0,91 GiB | 7,68 GiB |
| 64, muestra de 513 | 1,02 GiB | 1,33 GiB | 5,58 GiB |
| 128, muestra de 513 | 1,60 GiB | 2,08 GiB | 4,83 GiB |
| 256, subconjunto común de 96 | 1,63 GiB | 2,93 GiB | 7,88 GiB |

La ocupación global inicial fue 2.013 MiB según `nvidia-smi`; la memoria inicial libre vista por Torch fue 9,58 GiB. La memoria reservada por Torch incluye el pool del allocator y puede quedar retenida entre configuraciones; no equivale a VRAM activa del modelo. El lote 128 dejó 4,83 GiB libres en la ejecución medida. Si otras aplicaciones reducen mucho la memoria libre, usar 64; evitar forzar 256 sobre entradas largas y con muchas ventanas.

En la medición suplementaria batch 128 por estrato, el pico asignado llegó a 1,50 GiB para el estrato `>1.024`, con un máximo reservado de 2,89 GiB. El mayor reservado entre todas las configuraciones completadas fue 2,93 GiB en batch 256 sobre los 96 chunks comunes.

## 7. Equivalencia numérica CPU/GPU

La comparación documental usa los mismos 96 chunks ordenados por ID, incluyendo los seis estratos y entradas multiventana. CPU batch 32 y GPU batch 64 como referencia: forma `(96, 384)`, Float32, cero NaN/Inf, cero vectores inválidos y normas dentro de `1e-4` de 1.

- Diferencia absoluta máxima: `1,42e-7`; media: `2,35e-8`; RMSE: `2,98e-8`.
- Similitud coseno CPU/GPU: mínimo `0,999999999999676`, mediana `0,999999999999835`.
- Al cruzar todos los pares de lotes CPU 16/32/64 frente a GPU 32/64/128/256 sobre los mismos 96 inputs, la máxima diferencia absoluta se mantuvo en `1,42e-7`; el peor RMSE fue `2,98e-8`.

Estos resultados no muestran un cambio numérico atribuible al lote, TF32 o agregación. Ambos dispositivos usan el mismo proveedor, tokenizer, ventanas, agregación media y normalización. Es razonable mantener dispositivo y lote como parámetros operativos del mismo perfil semántico, como establece RAG-004.

## 8. Latencia de embeddings de consulta

Se usaron 13 consultas españolas e inglesas textuales de los ejemplos RAG-003/RAG-004, con consultas cortas, naturales, económicas y normativas; se añadieron dos variantes con los identificadores BDNS `945390` y SEDIA `HORIZON-CL6-2027-02-FARM2FORK-03`. Cada consulta se calentó y se midió siete veces con el modelo residente. No se incluyó la carga inicial.

| Dispositivo | Mediana de medianas por consulta | p95 de medianas por consulta | Máximo individual observado |
|---|---:|---:|---:|
| CPU | 9,46 ms | 16,29 ms | 17,72 ms |
| GPU | 6,99 ms | 7,29 ms | 8,35 ms |

La equivalencia de las 15 consultas tuvo dimensión 384, sin NaN/Inf, diferencia máxima `1,42e-7`, diferencia media `2,09e-8`, RMSE `2,66e-8` y coseno mínimo `0,999999999999785`. La carga inicial (3,87–4,83 s GPU) domina ampliamente una consulta caliente; mantener el modelo residente resulta conveniente en sesiones con consultas consecutivas.

## 9. Estabilidad de rankings

Se generaron consulta CPU y GPU sobre los mismos 15 casos y se usó coseno exacto, candidatos de ámbito idéntico y desempate estable por `chunk_id`.

- Con los 11.107 embeddings documentales CPU ya existentes: top-5 y top-10 fueron idénticos en las 15 consultas; Jaccard mínimo y medio 1,0, cero cambios de posición. Máxima delta de puntuación compartida `1,19e-7`.
- Sobre los 96 chunks regenerados en memoria, comparando extremo a extremo embeddings documentales CPU/GPU y consultas CPU/GPU: top-5 y top-10 también idénticos en las 15; Jaccard 1,0 y cero cambios de posición. Máxima delta de puntuación `2,38e-7`.
- El menor margen entre los puestos 5 y 6 en corpus completo fue `4,89e-6`, superior a las diferencias observadas; no se detectaron inversiones asociadas a empates próximos.

Esta prueba describe estabilidad numérica/funcional, no relevancia, precisión ni recall.

## 10. Configuración operativa recomendada

- **Generación documental GPU: lote 128** como valor inicial recomendado. Fue el más rápido en la muestra real completa (139,9 chunks/s), su pico reservado fue 2,08 GiB y dejó 4,83 GiB libres. Lote 256 no se validó en la muestra completa por el guardia de memoria y no aportó beneficio en el subconjunto común.
- **CPU alternativa: lote 64** en la comparación acotada. Fue el más rápido de los tres lotes probados en los mismos 96 chunks. El rendimiento CPU medido en Codex no debe extrapolarse directamente a la terminal del usuario.
- Mantener alrededor de **3 GiB de VRAM libre** como reserva operativa para el escritorio y otras aplicaciones. Si la memoria libre inicial está cerca de ese límite o hay carga GPU concurrente, bajar de 128 a 64.
- Si ocurre OOM en una generación real, reducir lote a 64 y reanudar sin `--rebuild`; RAG-004 conserva lotes completos y el lote no es parte de la identidad semántica. No se observó OOM en esta validación.
- Mantener el proveedor/modelo residente para consultas repetidas. La latencia caliente GPU fue ~7 ms; la carga inicial fue varios segundos.
- Usar CPU si el proceso de trabajo no tiene acceso al dispositivo. En el sandbox de Codex ordinario se requiere ejecutar desde terminal local o usar la autorización para ejecución fuera del sandbox.

Estimación ponderada para los 11.107 chunks con GPU lote 128: **32,1 s de preparación e inferencia del proveedor**, calculados por estrato usando tiempos reales del proveedor, efectivos tokens/windows y población del catálogo. Añadiendo ~4,8 s de carga GPU, se esperan del orden de **40 s más lectura/persistencia/orquestación**. No es una corrida de generación completa; SQLite y manifiesto no se incluyeron en este tiempo. Como referencia CPU, RAG-004 midió 802,5 s para 9.603 pendientes a 11,91 chunks/s con lote 128; eso sitúa una corrida CPU completa en torno a 15–18 minutos, dependiendo de lote y carga del equipo.

## 11. Limitaciones

- La muestra es reproducible y cubre los estratos, pero sobrerrepresenta los chunks largos; el throughput agregado crudo no representa la mezcla del corpus. La estimación de 32,1 s usa ponderación por estrato y sigue siendo aproximada.
- CPU recibió dos repeticiones y solo 96 chunks para limitar el coste; GPU recibió tres repeticiones sobre 513 chunks. Para comparaciones numéricas/rankings se usaron estrictamente los mismos 96 chunks.
- Batch 256 no se midió sobre toda la muestra. No hubo errores OOM observados, pero no se recomienda extrapolar su resultado en el subconjunto a documentos con más ventanas.
- La ejecución autorizada fuera del sandbox accedió a la misma GPU. La ejecución ordinaria del sandbox continúa aislando los dispositivos.
- No se modificaron ni validaron nuevamente todas las filas del perfil; se inspeccionó el estado completo existente y se compararon rankings usando esos vectores CPU como referencia.
- El tiempo total del pipeline real incluirá carga de catálogo y persistencia SQLite, no medidas aquí.

## 12. Integridad y cambios

No se escribieron en el corpus original ni en la copia RAG-004: `rag.sqlite3` y `embeddings.sqlite3` se abrieron en modo SQLite `mode=ro`. No se generaron embeddings persistentes, no se instaló software y no se ejecutaron pruebas unitarias. Los únicos artefactos nuevos son el informe, métricas, muestra sin texto, instrucciones y scripts de benchmark de este directorio.

## 13. Conclusión

**CONDITIONAL GO.** La RTX 3060, el driver, PyTorch y el proveedor RAG-004 funcionan correctamente cuando el proceso puede acceder a `/dev/nvidia*`. La equivalencia numérica y rankings fueron estables; lote GPU 128 es un punto de partida adecuado, con 64 como reducción de memoria. La condición concreta es operativa: el sandbox ordinario de Codex no expone CUDA, por lo que la generación GPU desde ese contexto requiere ejecución autorizada fuera del sandbox o ejecutarse desde la terminal local. No se necesita modificar el proyecto para habilitar CUDA en el host.
