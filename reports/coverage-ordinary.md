# Cobertura de la suite ordinaria

Comparación con pytest-cov sobre `src/public_grants` y exclusión de la marca `integration` en ambas ejecuciones.
Cada celda indica porcentaje y elementos cubiertos sobre el total medido. El guion indica que el módulo carece de elementos de ese tipo.
La medición previa con integración fue del 73,71 % de líneas y del 56,93 % de ramas.

| Módulo | Líneas antes | Líneas después | Ramas antes | Ramas después |
|---|---:|---:|---:|---:|
| **Global** | 73,52 % (7293/9920) | 75,94 % (7538/9926) | 56,49 % (2079/3680) | 59,15 % (2179/3684) |
| `__init__.py` | — | — | — | — |
| `acquisition/__init__.py` | 100,00 % (4/4) | 100,00 % (4/4) | — | — |
| `acquisition/bdns.py` | 39,27 % (86/219) | 39,27 % (86/219) | 22,00 % (33/150) | 22,00 % (33/150) |
| `acquisition/documents.py` | 91,33 % (137/150) | 91,33 % (137/150) | 83,72 % (72/86) | 83,72 % (72/86) |
| `acquisition/http.py` | 90,08 % (109/121) | 90,08 % (109/121) | 76,09 % (35/46) | 76,09 % (35/46) |
| `acquisition/repair.py` | 95,83 % (23/24) | 95,83 % (23/24) | 90,00 % (9/10) | 90,00 % (9/10) |
| `acquisition/sedia.py` | 57,28 % (59/103) | 57,28 % (59/103) | 57,14 % (32/56) | 57,14 % (32/56) |
| `acquisition/serialization.py` | 100,00 % (5/5) | 100,00 % (5/5) | — | — |
| `acquisition/service.py` | 92,38 % (279/302) | 92,38 % (279/302) | 84,48 % (98/116) | 84,48 % (98/116) |
| `application.py` | 71,47 % (233/326) | 71,47 % (233/326) | 48,68 % (37/76) | 48,68 % (37/76) |
| `assistant/__init__.py` | — | — | — | — |
| `assistant/artifacts.py` | 50,00 % (30/60) | 50,00 % (30/60) | 52,50 % (21/40) | 52,50 % (21/40) |
| `assistant/context.py` | 63,84 % (113/177) | 66,67 % (118/177) | 51,22 % (42/82) | 52,44 % (43/82) |
| `assistant/contracts.py` | 68,14 % (77/113) | 72,57 % (82/113) | 58,97 % (46/78) | 62,82 % (49/78) |
| `assistant/controller.py` | 76,59 % (229/299) | 87,63 % (262/299) | 68,63 % (70/102) | 78,43 % (80/102) |
| `assistant/service.py` | 80,30 % (53/66) | 80,30 % (53/66) | 62,50 % (15/24) | 62,50 % (15/24) |
| `assistant/store.py` | 92,45 % (196/212) | 92,92 % (197/212) | 79,27 % (65/82) | 80,49 % (66/82) |
| `assistant/tools.py` | 76,34 % (384/503) | 76,54 % (385/503) | 58,82 % (140/238) | 59,24 % (141/238) |
| `catalog/__init__.py` | — | — | — | — |
| `catalog/context.py` | 0,00 % (0/109) | 0,00 % (0/109) | 0,00 % (0/44) | 0,00 % (0/44) |
| `catalog/normalization.py` | 75,00 % (48/64) | 75,00 % (48/64) | 67,86 % (19/28) | 67,86 % (19/28) |
| `catalog/temporal.py` | 65,79 % (25/38) | 65,79 % (25/38) | 50,00 % (10/20) | 50,00 % (10/20) |
| `classification/__init__.py` | — | — | — | — |
| `classification/compatibility.py` | 48,89 % (22/45) | 48,89 % (22/45) | 27,27 % (6/22) | 27,27 % (6/22) |
| `classification/context.py` | 87,41 % (125/143) | 87,41 % (125/143) | 70,00 % (35/50) | 70,00 % (35/50) |
| `classification/evaluation.py` | 83,82 % (316/377) | 83,82 % (316/377) | 70,71 % (99/140) | 70,71 % (99/140) |
| `classification/semantic_evaluation.py` | 84,38 % (54/64) | 84,38 % (54/64) | 72,22 % (26/36) | 72,22 % (26/36) |
| `classification/service.py` | 55,77 % (29/52) | 55,77 % (29/52) | 50,00 % (9/18) | 50,00 % (9/18) |
| `cli.py` | 74,17 % (89/120) | 74,17 % (89/120) | 50,00 % (21/42) | 50,00 % (21/42) |
| `corpus/__init__.py` | — | — | — | — |
| `corpus/pipeline.py` | 83,77 % (258/308) | 83,77 % (258/308) | 68,42 % (52/76) | 68,42 % (52/76) |
| `corpus/progress.py` | 100,00 % (7/7) | 100,00 % (7/7) | 100,00 % (2/2) | 100,00 % (2/2) |
| `documents/__init__.py` | — | — | — | — |
| `documents/chunking.py` | 45,99 % (241/524) | 45,99 % (241/524) | 25,45 % (56/220) | 25,45 % (56/220) |
| `documents/docling.py` | 86,87 % (86/99) | 86,87 % (86/99) | 65,00 % (13/20) | 65,00 % (13/20) |
| `documents/formats.py` | 95,65 % (44/46) | 95,65 % (44/46) | 87,50 % (14/16) | 87,50 % (14/16) |
| `documents/processing.py` | 86,48 % (371/429) | 86,48 % (371/429) | 82,29 % (79/96) | 82,29 % (79/96) |
| `documents/readiness.py` | 86,96 % (100/115) | 86,96 % (100/115) | 71,15 % (37/52) | 71,15 % (37/52) |
| `documents/storage.py` | 93,51 % (72/77) | 93,51 % (72/77) | 72,22 % (13/18) | 72,22 % (13/18) |
| `documents/text.py` | 47,45 % (65/137) | 47,45 % (65/137) | 29,49 % (23/78) | 29,49 % (23/78) |
| `documents/tokens.py` | 100,00 % (5/5) | 100,00 % (5/5) | — | — |
| `eligibility/__init__.py` | — | — | — | — |
| `eligibility/contracts.py` | 80,43 % (37/46) | 80,43 % (37/46) | 70,00 % (7/10) | 70,00 % (7/10) |
| `eligibility/decision.py` | 71,15 % (37/52) | 94,23 % (49/52) | 61,76 % (21/34) | 91,18 % (31/34) |
| `eligibility/service.py` | 87,38 % (180/206) | 93,69 % (193/206) | 68,06 % (49/72) | 76,39 % (55/72) |
| `investigation/__init__.py` | — | — | — | — |
| `investigation/contracts.py` | 76,04 % (73/96) | 76,04 % (73/96) | 67,65 % (46/68) | 67,65 % (46/68) |
| `investigation/controller.py` | 83,59 % (387/463) | 88,12 % (408/463) | 72,92 % (140/192) | 74,48 % (143/192) |
| `investigation/service.py` | 88,11 % (126/143) | 88,11 % (126/143) | 71,43 % (40/56) | 71,43 % (40/56) |
| `investigation/store.py` | 91,18 % (155/170) | 91,18 % (155/170) | 67,31 % (35/52) | 67,31 % (35/52) |
| `investigation/tools.py` | 81,54 % (296/363) | 81,54 % (296/363) | 60,94 % (78/128) | 60,94 % (78/128) |
| `knowledge.py` | 87,88 % (232/264) | 87,88 % (232/264) | 69,00 % (69/100) | 69,00 % (69/100) |
| `llm/__init__.py` | 100,00 % (1/1) | 100,00 % (1/1) | — | — |
| `llm/providers.py` | 36,71 % (152/414) | 36,71 % (152/414) | 26,06 % (37/142) | 26,06 % (37/142) |
| `llm/runtime.py` | 64,23 % (79/123) | 64,23 % (79/123) | 39,47 % (15/38) | 39,47 % (15/38) |
| `observability.py` | 91,30 % (21/23) | 91,30 % (21/23) | 75,00 % (6/8) | 75,00 % (6/8) |
| `persistence/__init__.py` | 100,00 % (4/4) | 100,00 % (4/4) | — | — |
| `persistence/config.py` | 85,07 % (114/134) | 85,07 % (114/134) | 47,22 % (17/36) | 47,22 % (17/36) |
| `persistence/database.py` | 83,33 % (40/48) | 97,92 % (47/48) | 50,00 % (3/6) | 83,33 % (5/6) |
| `persistence/exports.py` | 83,51 % (81/97) | 98,97 % (96/97) | 60,71 % (17/28) | 85,71 % (24/28) |
| `persistence/identity.py` | 100,00 % (12/12) | 100,00 % (12/12) | — | — |
| `persistence/models.py` | 100,00 % (443/443) | 100,00 % (443/443) | — | — |
| `retrieval/__init__.py` | 100,00 % (3/3) | 100,00 % (3/3) | — | — |
| `retrieval/applicability.py` | 93,75 % (30/32) | 93,75 % (30/32) | 85,71 % (12/14) | 85,71 % (12/14) |
| `retrieval/embeddings.py` | 32,58 % (86/264) | 76,30 % (206/270) | 12,22 % (11/90) | 58,51 % (55/94) |
| `retrieval/indexing.py` | 88,31 % (136/154) | 88,31 % (136/154) | 78,00 % (39/50) | 78,00 % (39/50) |
| `retrieval/query.py` | 100,00 % (30/30) | 100,00 % (30/30) | 83,33 % (5/6) | 83,33 % (5/6) |
| `retrieval/service.py` | 86,07 % (315/366) | 89,34 % (327/366) | 69,28 % (115/166) | 76,51 % (127/166) |
| `ui/chat.py` | 57,14 % (128/224) | 57,14 % (128/224) | 52,50 % (63/120) | 52,50 % (63/120) |
| `ui/streamlit_app.py` | 40,07 % (121/302) | 40,07 % (121/302) | 25,00 % (25/100) | 25,00 % (25/100) |

## Comportamientos incorporados a la suite

- Recuperación documental por captura y representación, con aislamiento del ámbito experimental. Los vectores de consulta nulos, no finitos o de dimensión incorrecta se rechazan sin registrar una búsqueda exitosa; se puede reintentar.
- Adaptador de embeddings con tokenizador y modelo de prueba. Se verifica la agregación de ventanas, el límite con truncamiento, el rechazo antes de codificar, la validación del vector devuelto y la identidad del perfil.
- Orquestación con reparación o rechazo de citas, recomendaciones desconocidas, presupuesto insuficiente y acciones inválidas.
- Investigación con evidencia preservada ante un error del proveedor y rechazo previo a la inferencia cuando el contexto excede el presupuesto.
- Verificación y elegibilidad. Se valida el reintento de verificación, el tratamiento conservador de las respuestas de cumplimiento inválidas y las diferencias entre requisitos opcionales, condicionales y obligatorios.
- Persistencia. Se comprueba el rollback ante violaciones de clave foránea y la correspondencia entre una cita y su fragmento, captura, referencia y representación en el ZIP exportado.

## Defecto corregido

La política `truncate` podía producir texto que, al tokenizarse de nuevo, excedía el límite del modelo y registraba un recuento efectivo demasiado alto. El adaptador reserva espacio para los tokens especiales y comprueba la longitud tras la recodificación. La política corregida tiene una versión de adaptador propia en la huella del perfil, para que los vectores anteriores no se reutilicen bajo esa política. La configuración operativa emplea `window_mean`.

## Límites de la validación

- `catalog/context.py` parece residual. La búsqueda de importaciones y de los símbolos `CallContext`, `resolve_call_context` y `call_context_from_bundle` en el repositorio solo encontró sus propias definiciones y usos internos. Se conservó el archivo y sigue incluido en el denominador.
- Quedan sin cubrir rutas como los errores repetidos de herramientas y la recuperación de resultados tras esos errores, las inconsistencias de caracterizaciones congeladas y algunas comprobaciones de integridad al inicializar SQLite con datos históricos.
- Los runtimes locales, la ejecución real en GPU y las APIs externas quedan fuera de esta medición. La cobertura de ramas describe caminos del código y no valida la calidad semántica de las respuestas.

## Resultados de pytest

- Antes. 262 passed, 7 deselected, 2 warnings in 87.76s (0:01:27)
- Después. 295 passed, 7 deselected, 2 warnings in 93.68s (0:01:33)
