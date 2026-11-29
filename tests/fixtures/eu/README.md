# Respuesta real EU

`search.json` es la única copia íntegra incorporada. No se encontró el
`results.json` mencionado en la petición dentro del repositorio.

Adquirida el 10 de noviembre de 2026 mediante POST Search API, apiKey=SEDIA,
text="ICT-26-2018-2020", pageSize=2, multipart languages=["en"] y query:

```json
{"bool":{"must":[{"terms":{"type":["1"]}},{"terms":{"DATASOURCE":["SEDIA"]}},{"term":{"identifier":"ICT-26-2018-2020"}}]}}
```

Contiene un topic y su sobre original, serializado con indentación sin eliminar
campos. Las pruebas leen este archivo directamente. La identidad y los metadatos
documentales son evidencia puntual; no se presupone que el servicio sea inmutable.
Reproducción explícita: `tools/inspect_eu_contract.py` (requiere red).
