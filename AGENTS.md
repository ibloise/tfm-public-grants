
# public-grants

## Objetivo

Desarrollar clientes Python para adquirir datos y
documentos de convocatorias públicas de ayudas.

Fuentes iniciales:
- BDNS / SNPSAP
- EU Funding & Tenders Portal

## Principios

- Código Python sencillo, legible y mantenible.
- Evitar sobreingeniería y abstracciones innecesarias.
- Reutilizar una capa HTTP común.
- Mantener independientes los clientes específicos.
- Conservar los datos originales de las APIs.
- No introducir lógica de extracción semántica ni LLMs.
- No desarrollar todavía base de datos, backend o crawler.
- No introducir dependencias sin justificación.
- Documenta en español
## Documentación de referencia

BDNS:
- docs/api/bdns/openapi.json
- https://www.infosubvenciones.es/bdnstrans/doc/swagger

EU:
- docs/api/eu/README.md
- https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/support/apis

Las especificaciones oficiales prevalecen sobre ejemplos
de terceros.

No inventar endpoints, parámetros ni esquemas.
Documentar cualquier ambigüedad de las APIs.

## Pruebas

- pytest.
- Pruebas unitarias sin conexión externa.
- Pruebas de integración separadas y opcionales.
- No ejecutar consultas masivas.
- No realizar cambios fuera del repositorio.
