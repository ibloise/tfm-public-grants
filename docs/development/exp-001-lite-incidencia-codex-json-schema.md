# Incidencia metodológica — compatibilidad del esquema JSON de Codex

## Hallazgo

Tres extracciones de Luna (`eligible_countries`, `eligible_entity_types` y
`entity_size_requirements`) fueron rechazadas con HTTP 400 y código
`invalid_json_schema` antes de producir una respuesta del modelo. El esquema
Pydantic original representa `Any` como `{}` en `ListValue.items`,
`ListValue.exclusions` y `StructuredCondition.value`. El adaptador anterior
conservaba esos nodos sin tipo, incompatibles con el subconjunto requerido por
el transporte Codex.

## Corrección y tratamiento experimental

El adaptador asigna a cada nodo flexible un envoltorio JSON tipado (`{"$json":
"..."}`), que se restaura a su valor JSON original antes de validar con el
contrato semántico sin cambios. La versión `codex-json-schema-v3` falla de forma
explícita ante wrappers o JSON restaurado malformados; ya no conserva el texto
malformado como si fuera el valor original. Registra el nodo, la versión y el
error junto con la respuesta de transporte. También conserva los esquemas
original y de transporte y la respuesta restaurada por separado.

El cambio de restauración no altera el esquema de transporte. Los rechazos HTTP
400 `invalid_json_schema` siguen siendo incompatibilidad del proveedor, no
conectividad transitoria, y no generan una respuesta terminal del modelo.

Los artefactos históricos se mantienen. La reanudación explícita de Luna se
limita a los tres campos afectados, conserva las respuestas terminales y admite
hasta dos intentos con el adaptador corregido por caso. Cada resultado nuevo
registra versión del adaptador, fingerprint y esquemas original/de transporte.
No se modificaron prompts, contratos semánticos, catálogo, muestra ni bundles.
Las respuestas históricas que solo conservaron la respuesta ya restaurada no se
pueden reconstruir offline como respuestas de transporte; no se reejecutan para
intentar recuperarlas.
