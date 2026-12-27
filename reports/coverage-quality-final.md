# Cobertura de la última iteración de calidad

Medición con pytest-cov sobre `src/public_grants` y exclusión de la marca `integration`. Las celdas muestran porcentaje, elementos cubiertos y total. El guion indica que el módulo carece de elementos de ese tipo.

- Referencia. 295 superadas, 7 excluidas y 2 avisos de recursos en 93,68 s.
- Última ejecución. 313 superadas, 7 excluidas y ningún aviso en 101,57 s.

```sh
PYTHONPATH=scripts .venv/bin/python -m pytest -q -m 'not integration' \
  -W always::ResourceWarning --cov=src/public_grants --cov-branch
```

| Medición | Líneas antes | Líneas después | Ramas antes | Ramas después |
|---|---:|---:|---:|---:|
| **Global** | 75,94 % (7538/9926) | 77,89 % (7642/9811) | 59,15 % (2179/3684) | 61,32 % (2231/3638) |
| **Global sin el módulo retirado en ambos lados** | 76,79 % (7538/9817) | 77,89 % (7642/9811) | 59,86 % (2179/3640) | 61,32 % (2231/3638) |

## Correcciones y pruebas

- Se eliminó `catalog/context.py` tras confirmar que sus símbolos solo aparecían en el propio módulo y que la otra mención era documentación histórica.
- La inicialización cierra la conexión de comprobación de integridad aun cuando detecta una clave foránea huérfana. Una prueba inserta datos huérfanos en SQLite temporal, verifica que se rechazan y comprueba el cierre físico de la conexión y la conservación de los datos.
- Se cerraron recursos de las pruebas: una conexión de `sqlite3`, el motor de la prueba de corpus sintético, la sesión de la prueba de ámbito y los libros de trabajo temporales abiertos para inspección.
- El selector RAG comprueba la identidad exacta del modelo o su identidad con revisión, el estado de la inferencia, su modelo efectivo y su modo de contexto. Las pruebas verifican la selección de una caracterización válida en presencia de registros más recientes incompatibles y el rechazo de manifiestos congelados inconsistentes.
- La cobertura de recuperación incluye fallos de herramienta que conservan las búsquedas persistidas y respetan el presupuesto de reintentos, además de la recuperación documental desde Markdown verificado, con cabeceras, filas y procedencia preservadas.

## Ramas pendientes con mayor volumen

| Módulo | Ramas sin cubrir |
|---|---:|
| `documents/chunking.py` | 132 |
| `acquisition/bdns.py` | 117 |
| `llm/providers.py` | 105 |
| `assistant/tools.py` | 97 |
| `ui/streamlit_app.py` | 75 |
| `ui/chat.py` | 57 |
| `documents/text.py` | 55 |
| `investigation/tools.py` | 50 |
| `investigation/controller.py` | 49 |
| `classification/evaluation.py` | 41 |

Siguen pendientes variantes de fragmentación y tablas de Docling, rutas de adquisición BDNS, respuestas anómalas de los adaptadores de modelos y operaciones de herramientas conversacionales. La suite utiliza bases y documentos temporales. Las consultas reales, la GPU y la calidad semántica de los resultados quedan fuera de la validación.

## Comparación por módulo

| Módulo | Líneas antes | Líneas después | Ramas antes | Ramas después |
|---|---:|---:|---:|---:|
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
| `assistant/context.py` | 66,67 % (118/177) | 66,67 % (118/177) | 52,44 % (43/82) | 52,44 % (43/82) |
| `assistant/contracts.py` | 72,57 % (82/113) | 72,57 % (82/113) | 62,82 % (49/78) | 62,82 % (49/78) |
| `assistant/controller.py` | 87,63 % (262/299) | 90,30 % (270/299) | 78,43 % (80/102) | 81,37 % (83/102) |
| `assistant/service.py` | 80,30 % (53/66) | 80,30 % (53/66) | 62,50 % (15/24) | 62,50 % (15/24) |
| `assistant/store.py` | 92,92 % (197/212) | 92,92 % (197/212) | 80,49 % (66/82) | 80,49 % (66/82) |
| `assistant/tools.py` | 76,54 % (385/503) | 76,54 % (385/503) | 59,24 % (141/238) | 59,24 % (141/238) |
| `catalog/__init__.py` | — | — | — | — |
| `catalog/context.py` | 0,00 % (0/109) | Retirado | 0,00 % (0/44) | Retirado |
| `catalog/normalization.py` | 75,00 % (48/64) | 75,00 % (48/64) | 67,86 % (19/28) | 67,86 % (19/28) |
| `catalog/temporal.py` | 65,79 % (25/38) | 65,79 % (25/38) | 50,00 % (10/20) | 50,00 % (10/20) |
| `classification/__init__.py` | — | — | — | — |
| `classification/compatibility.py` | 48,89 % (22/45) | 89,47 % (34/38) | 27,27 % (6/22) | 75,00 % (15/20) |
| `classification/context.py` | 87,41 % (125/143) | 87,41 % (125/143) | 70,00 % (35/50) | 70,00 % (35/50) |
| `classification/evaluation.py` | 83,82 % (316/377) | 83,82 % (316/377) | 70,71 % (99/140) | 70,71 % (99/140) |
| `classification/semantic_evaluation.py` | 84,38 % (54/64) | 84,38 % (54/64) | 72,22 % (26/36) | 72,22 % (26/36) |
| `classification/service.py` | 55,77 % (29/52) | 55,77 % (29/52) | 50,00 % (9/18) | 50,00 % (9/18) |
| `cli.py` | 74,17 % (89/120) | 74,17 % (89/120) | 50,00 % (21/42) | 50,00 % (21/42) |
| `corpus/__init__.py` | — | — | — | — |
| `corpus/pipeline.py` | 83,77 % (258/308) | 83,77 % (258/308) | 68,42 % (52/76) | 68,42 % (52/76) |
| `corpus/progress.py` | 100,00 % (7/7) | 100,00 % (7/7) | 100,00 % (2/2) | 100,00 % (2/2) |
| `documents/__init__.py` | — | — | — | — |
| `documents/chunking.py` | 45,99 % (241/524) | 59,73 % (313/524) | 25,45 % (56/220) | 40,00 % (88/220) |
| `documents/docling.py` | 86,87 % (86/99) | 86,87 % (86/99) | 65,00 % (13/20) | 65,00 % (13/20) |
| `documents/formats.py` | 95,65 % (44/46) | 95,65 % (44/46) | 87,50 % (14/16) | 87,50 % (14/16) |
| `documents/processing.py` | 86,48 % (371/429) | 86,48 % (371/429) | 82,29 % (79/96) | 82,29 % (79/96) |
| `documents/readiness.py` | 86,96 % (100/115) | 86,96 % (100/115) | 71,15 % (37/52) | 71,15 % (37/52) |
| `documents/storage.py` | 93,51 % (72/77) | 93,51 % (72/77) | 72,22 % (13/18) | 72,22 % (13/18) |
| `documents/text.py` | 47,45 % (65/137) | 47,45 % (65/137) | 29,49 % (23/78) | 29,49 % (23/78) |
| `documents/tokens.py` | 100,00 % (5/5) | 100,00 % (5/5) | — | — |
| `eligibility/__init__.py` | — | — | — | — |
| `eligibility/contracts.py` | 80,43 % (37/46) | 80,43 % (37/46) | 70,00 % (7/10) | 70,00 % (7/10) |
| `eligibility/decision.py` | 94,23 % (49/52) | 94,23 % (49/52) | 91,18 % (31/34) | 91,18 % (31/34) |
| `eligibility/service.py` | 93,69 % (193/206) | 93,69 % (193/206) | 76,39 % (55/72) | 76,39 % (55/72) |
| `investigation/__init__.py` | — | — | — | — |
| `investigation/contracts.py` | 76,04 % (73/96) | 76,04 % (73/96) | 67,65 % (46/68) | 67,65 % (46/68) |
| `investigation/controller.py` | 88,12 % (408/463) | 88,12 % (408/463) | 74,48 % (143/192) | 74,48 % (143/192) |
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
| `persistence/database.py` | 97,92 % (47/48) | 100,00 % (49/49) | 83,33 % (5/6) | 100,00 % (6/6) |
| `persistence/exports.py` | 98,97 % (96/97) | 98,97 % (96/97) | 85,71 % (24/28) | 85,71 % (24/28) |
| `persistence/identity.py` | 100,00 % (12/12) | 100,00 % (12/12) | — | — |
| `persistence/models.py` | 100,00 % (443/443) | 100,00 % (443/443) | — | — |
| `retrieval/__init__.py` | 100,00 % (3/3) | 100,00 % (3/3) | — | — |
| `retrieval/applicability.py` | 93,75 % (30/32) | 93,75 % (30/32) | 85,71 % (12/14) | 85,71 % (12/14) |
| `retrieval/embeddings.py` | 76,30 % (206/270) | 76,30 % (206/270) | 58,51 % (55/94) | 58,51 % (55/94) |
| `retrieval/indexing.py` | 88,31 % (136/154) | 88,31 % (136/154) | 78,00 % (39/50) | 78,00 % (39/50) |
| `retrieval/query.py` | 100,00 % (30/30) | 100,00 % (30/30) | 83,33 % (5/6) | 83,33 % (5/6) |
| `retrieval/service.py` | 89,34 % (327/366) | 92,08 % (337/366) | 76,51 % (127/166) | 80,72 % (134/166) |
| `ui/chat.py` | 57,14 % (128/224) | 57,14 % (128/224) | 52,50 % (63/120) | 52,50 % (63/120) |
| `ui/streamlit_app.py` | 40,07 % (121/302) | 40,07 % (121/302) | 25,00 % (25/100) | 25,00 % (25/100) |
