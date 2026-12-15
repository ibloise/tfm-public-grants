# Auditoría de integridad

Las 23 entradas congeladas de EVAL-005B-FIX2 coinciden con sus SHA-256; EVAL-006 reporta también 23/23 coincidentes. La matriz de relevancia contiene exactamente 120 pares únicos (6×20), las seis consultas D tienen 10 resultados cada una (60 filas), las 8 corridas del clasificador completaron 20/20 y EVAL-004A contiene 320 comparaciones categóricas.

Se reconstruyen unidades efectivas mediante los evaluation_id/conversation_id de `execution-status.json`. En R hay 24 resultados efectivos pese a 28 filas históricas; los reintentos de R04/R05 no se cuentan dos veces. En elegibilidad hay 14 evaluaciones, de 16 previstas; C/E05 y C/E06 no llegaron al servicio por interrupción de Luna. Para descubrimiento hubo un intento fallido previo por consulta, seguido por los seis resultados completados.

La referencia E05/E06 no corresponde a la convocatoria preguntada (EIBT frente a CEEI/929253), y ambas quedan fuera de la evaluación semántica de elegibilidad. La matriz de descubrimiento fue anotada el 13-12-2026 y las búsquedas se ejecutaron el 14-12-2026; el universo temporal reconstruido desde los metadatos no presenta diferencia material entre fechas. La lista detallada está en `discovery-sensitivity.csv`.
{
  "checks": [
    {
      "check": "EVAL-005B-FIX2 frozen 23 files",
      "expected": 23,
      "actual": 23,
      "passed": true,
      "mismatches": []
    },
    {
      "check": "EVAL-006 frozen inputs",
      "expected": 23,
      "actual": 23,
      "passed": true
    },
    {
      "check": "discovery relevance matrix",
      "expected": 120,
      "actual": 120,
      "unique_pairs": 120,
      "all_queries_exist": true,
      "passed": true
    },
    {
      "check": "D result identities/rankings",
      "effective_queries": 6,
      "ranked_rows": 60,
      "duplicate_ids": false,
      "out_of_scope_ids": [],
      "passed": true
    },
    {
      "check": "EVAL-004A categorical comparisons",
      "expected": 320,
      "actual": 320,
      "passed": true
    },
    {
      "check": "EVAL-003 completed classifier runs",
      "models": 8,
      "each_20_of_20": true,
      "passed": true
    }
  ],
  "issues": [],
  "effective_eval006": {
    "D_queries": 6,
    "R_attempt_rows": 28,
    "R_status_entries": 24,
    "E_profile_status_entries": 16,
    "eligibility_result_rows": 14,
    "M_conversations": 4,
    "M_turns": 12
  },
  "limitations": [
    "EVAL-003 Gold/Silver inputs are frozen; Silver is not an independent gold standard.",
    "EVAL-004 semantic ratings are calibration pilots only; no extrapolation to 960 pairs.",
    "EVAL-006 is component-conditioned; M is an exploratory integrated slice."
  ]
}