# Trabajo pendiente: recuperación externa y cobertura normativa

La adquisición BDNS cubre únicamente recursos servidos por sus endpoints
documentales. Una cobertura técnica completa de esos recursos no demuestra que
se haya reunido toda la documentación jurídicamente relevante.

- **TODO-EXT-01 — Recuperación de bases reguladoras externas.** Resolver las
  URLs declaradas en `urlBasesReguladoras`, incluidas páginas HTML y documentos
  PDF. Conservar URL original, redirecciones, fecha de consulta y documento.
- **TODO-EXT-02 — Recuperación de anuncios oficiales.** Recuperar publicaciones
  de boletines y sedes electrónicas referenciadas por BDNS cuando no estén
  disponibles en sus endpoints documentales.
- **TODO-EXT-03 — Resolución de páginas HTML.** Identificar documentación
  enlazada desde páginas oficiales mediante un mecanismo controlado, sin
  crawling indiscriminado.
- **TODO-EXT-04 — Equivalencia documental semántica.** Comparar documentos de
  distintas fuentes, formatos o versiones cuando sus hashes difieran, y
  distinguir identidad binaria, equivalencia de contenido y relación normativa.
- **TODO-EXT-05 — Vigencia y modificaciones normativas.** Identificar bases
  reguladoras, convocatorias, correcciones, ampliaciones de plazo y
  modificaciones posteriores. No inferir vigencia solo de metadatos originales.
- **TODO-EXT-06 — Medición de cobertura normativa.** Definir criterios para
  estimar suficiencia documental antes de la evaluación mediante LLM, separando
  cobertura técnica y normativa.
