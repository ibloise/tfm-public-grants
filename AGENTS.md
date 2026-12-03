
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
- No introducir lógica de extracción semántica ni LLMs en esta fase.
- SQLite local está permitido exclusivamente como índice del corpus documental.
- No desarrollar todavía un backend de servidor ni crawler.
- La prioridad es adquisición controlada, integridad documental y reproducibilidad.
- La CLI delega en servicios reutilizables por una futura interfaz web mínima.
- No introducir dependencias sin justificación.
- Documenta en español
- El usuario autoriza el uso de GPU para ejecutar modelos. Ejecutar los modelos en GPU y verificar que el runtime confirma su uso efectivo; no iniciar inferencias en CPU ni permitir que caigan silenciosamente a CPU. Si la GPU no está disponible o no se puede confirmar su uso, detenerse y explicar el bloqueo antes de ejecutar el modelo.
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
- No ejecutar pruebas de integración reales sin encargo explícito.
