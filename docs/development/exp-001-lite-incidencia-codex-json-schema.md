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
contrato semántico sin cambios. También normaliza uniones de tipos y conserva
las transformaciones de alternativas ya existentes. Los rechazos se clasifican
como incompatibilidad del esquema del proveedor; no son conectividad transitoria
y no provocan reintentos automáticos.

Los artefactos históricos se mantienen. La reanudación explícita de Luna se
limita a los tres campos afectados, conserva las respuestas terminales y admite
hasta dos intentos con el adaptador corregido por caso. Cada resultado nuevo
registra versión del adaptador, fingerprint y esquemas original/de transporte.
No se modificaron prompts, contratos semánticos, catálogo, muestra ni bundles.
