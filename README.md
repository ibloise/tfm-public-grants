# public-grants

Prototipo académico para descubrir convocatorias con selección explícita y
construir corpus documentales locales reproducibles. El único paquete Python
principal es `public_grants`. No incluye todavía extracción mediante LLM,
agentes, backend ni interfaz gráfica. RAG ofrece búsqueda léxica, vectorial e
híbrida y construcción local de bundles de evidencias.

## Instalación y pruebas

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest
```

## Descubrimiento BDNS disponible

El OpenAPI documenta `/convocatorias/ultimas` y el campo de orden `fechaRecepcion`.
`latest N` solicita `fechaRecepcion desc`; esta fecha es la recepción del registro
en BDNS, no publicación, apertura ni actualización. El cliente valida fechas,
orden monotónico, duplicados y metadatos de paginación. Si recibe menos de N o
una respuesta incoherente, no emite un plan. La API no documenta una instantánea
entre páginas ni desempate secundario para fechas iguales; el orden en empates
es el devuelto por el servicio. La operación sigue sin verificación en vivo.

```sh
public-grants discover --source bdns --latest 30 --max-calls 30 \
  --plan-out planes/bdns-ultimas.json
public-grants acquire --source bdns --plan planes/bdns-ultimas.json \
  --refresh --directory corpus
```

Los recursos complementarios BDNS son explícitos y requieren que el plan
conserve `vpd`:

```sh
public-grants acquire --source bdns --plan bdns-pilot.json \
  --vpd GE --zip --ficha-pdf --directory corpus
```

`--zip` usa `/convocatorias/zip` con el código BDNS (`id`) y `vpd`.
`--ficha-pdf` usa `/convocatorias/pdf` con el `id` numérico interno del detalle
y `vpd`. Ambos ficheros son recursos separados de los documentos individuales;
ninguno resuelve por sí solo las referencias normativas externas.

SEDIA admite selección por identificadores explícitos, sin `latest` ni búsqueda
masiva en esta fase:

```sh
public-grants acquire --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 \
  --id HORIZON-CL6-2027-02-FARM2FORK-09 \
  --id HORIZON-NATURE-2027-03-01 --directory corpus
public-grants process --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 \
  --id HORIZON-CL6-2027-02-FARM2FORK-09 \
  --id HORIZON-NATURE-2027-03-01 --directory corpus
```

La búsqueda SEDIA puede devolver varias variantes. Se conserva el sobre JSON
completo y cada variante con `identifier`, `reference`, `callIdentifier` e
idioma separados; las referencias mantienen URL, relación y ubicación JSON.
Solo se descargan PDF/DOCX directos en los hosts permitidos por EUClient. Los
demás enlaces quedan registrados sin crawling. Consulte
[integración SEDIA para el piloto](docs/development/integracion-sedia-piloto.md).

También se aceptan identificadores explícitos, sin búsqueda masiva:

```sh
public-grants acquire --source bdns --id 406718 --id 406719 \
  --directory corpus --dry-run
```

El plan se imprime en `discover`; `--plan-out` lo guarda para su posterior
reutilización. `--dry-run` imprime la selección en `acquire` sin recuperar
detalles ni documentos. `--max-calls` limita el número elegido y el valor por
defecto es 100. Si se solicita `--latest N`, N debe caber en ese límite.

### Fechas y SEDIA

No se anuncian aún `--since`, `--from/--to` ni `--date-field`: BDNS documenta
`fechaDesde/fechaHasta` como periodo de búsqueda, pero no define qué fecha de la
convocatoria comparan; por tanto no sirven para afirmar selección por
publicación. El endpoint de últimas sí ordena por `fechaRecepcion`. El buscador
SEDIA tiene filtros `startDate` y `deadlineDate`, pero el orden global y la
estabilidad entre páginas no están verificados; esta CLI rechaza esa fuente para
descubrimiento. Se migraron su cliente y descargador para conservar su uso Python.

## Corpus local

El detalle original se conserva en `calls/<id>/`; los objetos verificados se
almacenan por SHA-256 en `objects/<prefijo>/<hash>`. SQLite separa la referencia
documental, cada observación por captura y el contenido por hash. Varias
referencias pueden compartir un objeto y una referencia puede tener distintas
versiones de contenido. Las claves foráneas están activadas.

Las ejecuciones usan estados técnicos `running`, `completed`, `partial` o
`failed` (si todas las convocatorias fallan); cada convocatoria registra su
progreso. `corpus status` muestra recuentos por estado. Las observaciones
documentales usan `downloaded`, `reused`, `failed`, `inconsistent` o `pending`. `long` aparece como
entero en el OpenAPI, pero sin descripción contractual: se usa solo como
comprobación de consistencia. Si no coincide, los bytes observados no se
publican como objeto válido.

El estado técnico no mide cobertura jurídica. Anuncios y bases reguladoras
externas quedan registrados como referencias pendientes/no verificadas y no se
descargan automáticamente. Una adquisición técnica puede estar `completed`
mientras la cobertura siga `unverified`.

### Vistas SQL de trazabilidad

El índice crea vistas de solo lectura al inicializarse. `v_corpus_call_summary`
resume capturas y observaciones por identificador de convocatoria;
`v_corpus_document_trace` relaciona convocatoria, captura, referencia,
documento y contenido; `v_corpus_content_reuse` permite encontrar hashes
compartidos entre convocatorias.

```sql
SELECT source, source_id, latest_capture_id, document_count
FROM v_corpus_call_summary;

SELECT source_id, capture_id, document_id, reference, relation,
       document_status, sha256, path
FROM v_corpus_document_trace
WHERE source = 'bdns' AND source_id = '945390';

SELECT sha256, related_call_count, related_reference_count, path
FROM v_corpus_content_reuse
WHERE related_call_count > 1;
```

Las vistas se pueden consultar con cualquier cliente SQLite y no cambian las
tablas ni los estados de adquisición.

`--refresh` es el modo predeterminado: consulta de nuevo el detalle, crea una
captura y vuelve a descargar los documentos para detectar cambios; el almacén
deduplica los bytes iguales. `--resume` requiere `--plan` y reabre una ejecución
incompleta con la misma identidad estable (fuente, parámetros, identificadores,
orden y opciones documentales), ignorando `generated_at`. Omite convocatorias ya
completadas y reintenta las fallidas; dentro de una convocatoria conserva la
captura y no repite documentos ya verificados. `refresh` siempre crea otra
ejecución y observación.

```sh
public-grants corpus status --directory corpus --pending
public-grants corpus inspect 406718 --source bdns --directory corpus
public-grants corpus export --directory corpus --output corpus-manifest.json
public-grants corpus export --directory corpus --output portable-manifest.json --portable
```

### Procesamiento documental explícito

El procesamiento es posterior e independiente de la adquisición. No realiza
peticiones HTTP ni cambia los estados de captura. Genera
`derived/calls/<fuente>/<id>/<captura>/` con una vista JSON que transforma
HTML en Markdown compacto y un manifiesto que enumera todos los documentos y
sus estados. Para PDF y DOCX descargados y verificados conserva JSON
estructurado y Markdown de Docling bajo `derived/documents/<sha256>/<fingerprint>/`.
La caché valida hashes de ambos artefactos; la conversión PDF tiene OCR
desactivado explícitamente. Instale el extra solo si va a convertir documentos:

```sh
python -m pip install -e '.[documents]'
public-grants process --source bdns --id 406718 --directory corpus
```

El JSON original de cada captura y los binarios se conservan sin cambios. El
manifiesto vincula las salidas derivadas a la captura y al SHA-256 del objeto
original. Las representaciones de API y del documento oficial se mantienen
como procedencias distintas; no se resuelven contradicciones. La conversión
puede requerir modelos locales y recursos de Docling según el formato y el
entorno.

La cobertura de recursos BDNS se registra separada de la cobertura normativa.
Referencias de bases reguladoras y anuncios permanecen pendientes y sin
resolución automática. Consulte los [TODOs de recuperación externa y cobertura
normativa](docs/development/recuperacion-bdns-pendiente.md).

La exportación predeterminada contiene metadatos, comprueba hashes y tamaños e
incluye errores de integridad; sus paths son relativos a la raíz del corpus.
`--portable` copia los objetos verificados a `<manifiesto>.objects/` y escribe
rutas relativas al manifiesto. No se afirma todavía que el índice completo se
pueda reconstruir desde la exportación.

### Catálogo RAG, fragmentación y búsqueda léxica

El índice RAG es derivado del corpus y se guarda en `corpus/rag/rag.sqlite3`.
`rag build` sincroniza el catálogo documental y `rag chunk` genera fragmentos
estructurales trazables. La búsqueda léxica usa SQLite FTS5 y BM25; no requiere
servicios externos ni modifica los originales. Tras cambiar documentos o
chunks, sincronice el índice antes de buscar:

```sh
public-grants rag build --directory corpus
public-grants rag chunk --directory corpus
public-grants rag index-lexical --directory corpus
public-grants rag search --directory corpus \
  --source bdns --id 945390 \
  --query "beneficiarios importe máximo subvención" --top-k 10
public-grants rag status --directory corpus
```

Se puede reconstruir solo FTS5 con `rag index-lexical --rebuild`. Los filtros
de ámbito se aplican antes del límite de resultados; un chunk compartido se
clasifica una vez y las ocurrencias compatibles aportan la procedencia. La
captura predeterminada es la materializada actualmente en el catálogo RAG; no
se consulta implícitamente todo el historial. El contrato, la semántica BM25,
las limitaciones y la reproducción se describen en
[RAG-003](docs/development/rag-003.md).

La recuperación vectorial usa un perfil local explícito y Sentence Transformers
como extra opcional (`pip install -e '.[embeddings]'`). Requiere preparar los
embeddings antes de buscar; la consulta nunca los genera implícitamente. El
modelo y revisión deben seleccionarse explícitamente y la descarga solo se
permite con `--allow-download`:

```sh
public-grants rag embed --directory corpus \
  --model intfloat/multilingual-e5-small --revision d2648e2 \
  --device cpu --batch-size 32 --allow-download
public-grants rag profiles --directory corpus
public-grants rag search --directory corpus --retriever vector \
  --profile emb-<sha256-completo> --source bdns --id 945390 \
  --query 'quién puede solicitar esta ayuda' --top-k 10
public-grants rag embedding-status --directory corpus \
  --profile emb-<sha256-completo>
```

El almacén `corpus/rag/embeddings.sqlite3` es independiente del índice RAG y
puede conservar múltiples perfiles. La documentación está en
[RAG-004](docs/development/rag-004.md).

La búsqueda híbrida fusiona BM25 y coseno mediante RRF (`k=60`, pesos `1/1`);
ambos rankings deben corresponder al mismo estado del catálogo, relaciones,
chunks, FTS y perfil vectorial. `rag evidence` puede guardar un
`EvidenceBundle` JSON sin invocar un LLM. Cada cita local `E001` conserva chunk,
documento, representación efectiva y hash, texto y contexto, localizador,
página si existe, procedencias (también si están truncadas), recuperación y
decisión de selección. El renderer contabiliza sus etiquetas y separadores con
el estimador aproximado `utf8-bytes-div-4-v1`; RAG-006 debe verificar el
tokenizer real del modelo generativo.

```sh
public-grants rag search --directory corpus --retriever hybrid \
  --profile emb-<sha256-completo> --source bdns --id 945390 \
  --query 'beneficiarios e importe máximo' --lexical-top-k 30 \
  --vector-top-k 30 --rrf-k 60 --top-k 10
public-grants rag evidence --directory corpus --retriever hybrid \
  --profile emb-<sha256-completo> --source bdns --id 945390 \
  --query 'beneficiarios e importe máximo' --candidate-top-k 30 \
  --max-evidence 12 --token-budget 4000 --output evidence.json
public-grants rag evidence-render --input evidence.json
```

Las decisiones, exclusiones, citas resolubles y limitaciones quedan en el
bundle. La descripción de alcance y el estado de validación experimental se
documentan en [RAG-005](docs/development/rag-005.md) y
[`reports/rag-005/`](reports/rag-005/REPORT.md).

Ejemplo mínimo para una futura interfaz Python; el extractor recibe el bundle
y el texto renderizado, sin acceso a SQLite ni a los recuperadores:

```python
from public_grants.rag import (
    EvidenceRenderer, EvidenceSelectionConfig, EvidenceSelector,
    HybridRetriever, RetrievalQuery, RetrievalScope, RAGIndex,
)

scope = RetrievalScope(calls=(('bdns', '945390'),))
result = HybridRetriever(lexical, vector).retrieve(
    RetrievalQuery('beneficiarios e importe máximo', scope, top_k=30)
)
bundle = EvidenceSelector(config=EvidenceSelectionConfig(
    max_evidence=12, token_budget=4000
)).select(result, limitations=RAGIndex(directory).limitations_for_scope(scope))
context = EvidenceRenderer().render(bundle)
evidence_for_e001 = bundle.resolve_citation('E001')
```

El texto no es garantía de literalidad del PDF. El bundle es una instantánea
histórica y cargarlo no lo valida contra el catálogo actual. El estado del
hito, el comando de construcción y los pendientes experimentales están en la
documentación [RAG-005](docs/development/rag-005.md).

### Extracción estructurada (RAG-006)

`extract` consume `EvidenceBundle` y separa proveedor, prompt, validación y
persistencia. El catálogo inicial versionado contiene campos económicos,
duración y elegibilidad. Los valores conservan forma original, estructura,
estado, citas e incidencias; la validación de una cita confirma que existe en
el bundle, no que semánticamente respalde la afirmación.

```sh
public-grants extract fields
public-grants extract run --directory corpus --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 --field max_grant \
  --retriever hybrid --profile emb-<sha256-completo> --model qwen3.5:9b \
  --evidence-token-budget 4000 --context-window 4096
public-grants extract from-evidence --input evidence.json \
  --field project_duration --model qwen3.5:9b --dry-run
public-grants extract inspect --run <run_id>
```

Las ejecuciones escriben artefactos JSON bajo
`corpus/rag/extraction-runs/<run_id>/`. `from-evidence` reutiliza exactamente
el bundle suministrado. Ollama usa su API HTTP local y no descarga modelos;
antes de inferir, comprueba `/api/ps` y exige que el modelo solicitado esté
cargado en GPU; si no puede confirmarlo, falla sin llamar al modelo. Cárguelo y
verifique `ollama ps` primero. El CLI exige además que el contexto solicitado
coincida con el ya cargado; por defecto usa 4.096 tokens de contexto y 768 de
salida, valores comprobados con `qwen3.5:9b` en la RTX 3060. La recuperación
vectorial/híbrida también usa CUDA y libera el modelo de embeddings antes de
cargar la inferencia Ollama. El CLI no permite forzar inferencia en CPU. El
tamaño estimado usa el estimador UTF-8 de
EvidenceBundle y no sustituye al tokenizer real. Consulte
[RAG-006](docs/development/rag-006.md) para estados, contratos, preparación y
límites.

RAG-007 añade verificación determinista y semántica y una consolidación
conservadora inspeccionable sin LLM:

```sh
public-grants verify run --input <extraction-run> --model qwen3.5:9b
public-grants verify run --input <extraction-run> --deterministic-only
public-grants consolidate run --source bdns --id 945390 \
  --extraction <extraction-run> --verification <verification-run>
```

Los estados de extracción, verificación y consolidación son independientes.
Una respuesta no respaldada o no verificada no se consolida como valor
resuelto. La consola requiere contexto 4.096 y confirmación de GPU íntegra en
Ollama. El informe de alcance y limitaciones está en
[RAG-007](docs/development/rag-007.md).

## Clientes migrados

```python
from public_grants import BDNSClient, EUClient

with BDNSClient() as client:
    page = client.search_calls(page=0, page_size=1, numeroConvocatoria='406718')
    detail = client.get_call('406718')

with EUClient() as client:
    response = client.search_topics(text='artificial intelligence', language='en', page=1, page_size=2)
```

Los clientes HTTP, BDNS y SEDIA, políticas de consumo, contratos documentales y
pruebas originales se migraron desde `tfm-acquisition`; imports usan ahora
`public_grants`. No hay historial Git previo en esta carpeta, así que no fue
posible conservar commits anteriores.

## Estado de implementación

BDNS soporta planes por identificadores y modalidad `latest`. La base SQLite
anterior se migra conservando las tablas históricas de capturas, documentos,
relaciones y ejecuciones bajo nombres `legacy_*_v1` y
marcando como inconsistentes los objetos ausentes o corruptos; no se borran
datos silenciosamente. La integración SEDIA en estos servicios, selección
temporal inclusiva y reconstrucción completa desde la exportación siguen
pendientes. Fechas ausentes o inválidas impiden emitir un plan `latest`.

RAG-001 y RAG-002 proporcionan catálogo y chunks estructurales; RAG-003 añade
recuperación léxica FTS5/BM25; RAG-004 añade embeddings locales y recuperación
vectorial exacta. RAG-005 cierra la infraestructura de recuperación y
EvidenceBundle como entrada trazable para comenzar RAG-006. No ejecuta
extracción LLM ni reranking neuronal.

Referencias oficiales y evidencia: [contrato BDNS](docs/api/bdns/README.md),
[contrato SEDIA](docs/api/eu/README.md), [políticas HTTP](docs/api/CONSUMPTION.md).
