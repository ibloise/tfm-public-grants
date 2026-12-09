"""Consultas EU: se conserva siempre el sobre JSON original del buscador."""

from .documents import download_document, get_document_references
from .http import HTTPClient
from .serialization import dumps

DEFAULT_BASE_URL = "https://api.tech.ec.europa.eu/search-api/prod/rest/"
SEARCH_PATH = "search"
PUBLIC_API_KEY = "SEDIA"
MATCH_ALL_TEXT = "***"
GRANT_TYPES = ("1", "2", "8")
JSON_MEDIA_TYPE = "application/json"


def _positive_integer(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} debe ser entero positivo")


class EUClient(HTTPClient):
    def __init__(self, base_url=DEFAULT_BASE_URL, **kwargs):
        super().__init__(base_url, **kwargs)

    def search_topics(
        self,
        *,
        text=MATCH_ALL_TEXT,
        query=None,
        language=None,
        page=None,
        page_size=None,
        statuses=None,
        programmes=None,
        start_date=None,
        deadline_date=None,
        display_fields=None,
    ):
        """Busca ayudas de DATASOURCE=SEDIA; devuelve el JSON sin transformarlo.

        query añade DSL a las restricciones de fuente y tipos 1/2/8. Los códigos
        de status/frameworkProgramme se pasan sin traducir. start_date y
        deadline_date aceptan gte/lte en milisegundos Unix, sin conversión de zona.
        page comienza en 1; no hay recorrido automático. display_fields reduce
        metadata (el servidor conserva algunos campos propios).
        """
        filters = [
            {"terms": {"type": list(GRANT_TYPES)}},
            {"terms": {"DATASOURCE": ["SEDIA"]}},
        ]
        if query is not None:
            filters.append(query)
        for field, values in [("status", statuses), ("frameworkProgramme", programmes)]:
            if values is not None:
                if (
                    not isinstance(values, (list, tuple))
                    or not values
                    or not all(isinstance(v, str) and v for v in values)
                ):
                    raise ValueError(f"{field} requiere una lista no vacía de códigos")
                filters.append({"terms": {field: list(values)}})
        for field, bounds in [
            ("startDate", start_date),
            ("deadlineDate", deadline_date),
        ]:
            if bounds is not None:
                if (
                    not isinstance(bounds, dict)
                    or not bounds
                    or set(bounds) - {"gte", "lte"}
                    or any(
                        isinstance(v, bool) or not isinstance(v, int)
                        for v in bounds.values()
                    )
                ):
                    raise ValueError(
                        f"{field} requiere gte/lte enteros en milisegundos Unix"
                    )
                if (
                    "gte" in bounds
                    and "lte" in bounds
                    and bounds["gte"] > bounds["lte"]
                ):
                    raise ValueError("Intervalo de fechas invertido")
                filters.append({"range": {field: dict(bounds)}})
        params = {"apiKey": PUBLIC_API_KEY, "text": text}
        for key, value in [("pageNumber", page), ("pageSize", page_size)]:
            if value is not None:
                _positive_integer(value, key)
                params[key] = value
        files = {
            "query": ("query.json", dumps({"bool": {"must": filters}}), JSON_MEDIA_TYPE)
        }
        if language is not None:
            if not isinstance(language, str) or not language.strip():
                raise ValueError("language debe ser una cadena no vacía")
            # Se conserva el parámetro histórico y se añade el filtro multipart
            # que usa el portal y que sí restringe los documentos indexados.
            params["language"] = language
            files["languages"] = ("languages.json", dumps([language]), JSON_MEDIA_TYPE)
        if display_fields is not None:
            if (
                not isinstance(display_fields, (list, tuple))
                or not display_fields
                or not all(isinstance(v, str) and v for v in display_fields)
            ):
                raise ValueError("display_fields requiere una lista no vacía de campos")
            files["displayFields"] = (
                "fields.json",
                dumps(list(display_fields)),
                JSON_MEDIA_TYPE,
            )
        return self.post_json(SEARCH_PATH, params=params, files=files)

    def search_topic_by_identifier(self, identifier, *, language=None, **kwargs):
        """Consulta exacta por identifier; devuelve cero, uno o varios documentos.

        No es un endpoint de detalle. reference identifica el documento indexado,
        language su idioma y callIdentifier la convocatoria, distintos de identifier.
        """
        if (
            not isinstance(identifier, str)
            or not identifier.strip()
            or '"' in identifier
        ):
            raise ValueError("Se requiere un identificador de topic sin comillas")
        return self.search_topics(
            text=f'"{identifier}"',
            query={"term": {"identifier": identifier}},
            language=language,
            **kwargs,
        )

    def search_topic_by_identifier_all_pages(
        self, identifier, *, page_size=10, max_pages=5
    ):
        """Recupera páginas acotadas; las capturas originales quedan separadas."""
        _positive_integer(page_size, "page_size")
        _positive_integer(max_pages, "max_pages")
        if max_pages > 20:
            raise ValueError("max_pages no puede superar 20")
        pages, results, variant_pages, signatures, references = [], [], [], set(), set()
        declared_total = None
        complete, reason = False, None
        for page in range(1, max_pages + 1):
            raw = self.search_topic_by_identifier(
                identifier, page=page, page_size=page_size
            )
            if not isinstance(raw, dict) or not isinstance(raw.get("results"), list):
                reason = "invalid_page_response"
                break
            pages.append({"page": page, "page_size": page_size, "response": raw})
            signature = dumps(raw)
            if signature in signatures:
                reason = "repeated_page"
                break
            signatures.add(signature)
            if declared_total is None:
                declared_total = raw.get("totalResults")
            new_count = 0
            for item in raw["results"]:
                ref = item.get("reference") if isinstance(item, dict) else None
                if ref is not None and ref in references:
                    reason = "duplicate_reference"
                    continue
                if ref is not None:
                    references.add(ref)
                results.append(item)
                variant_pages.append(page)
                new_count += 1
            if isinstance(declared_total, int) and len(results) >= declared_total:
                complete = True
                break
            if not raw["results"] or new_count == 0:
                reason = reason or "no_progress"
                break
        if not complete and reason is None:
            reason = "page_limit"
        if not pages:
            raise ValueError(
                f"La primera página SEDIA no contiene una respuesta válida para {identifier}"
            )
        first = pages[0]["response"]
        return {
            **first,
            "results": results,
            "_sedia_pagination": {
                "pages": pages,
                "declared_total": declared_total,
                "recovered": len(results),
                "complete": complete,
                "incomplete_reason": reason,
                "variant_pages": variant_pages,
            },
        }

    def get_topic(self, identifier, *, language=None):
        """Alias compatible de search_topic_by_identifier; no garantiza unicidad."""
        return self.search_topic_by_identifier(identifier, language=language)

    def get_document_references(self, topic):
        """Extrae referencias sin red ni modificación del registro original."""
        return get_document_references(topic)

    def download_document(
        self,
        url,
        *,
        max_bytes=None,
        expected_size=None,
        expected_content_type=None,
        expected_crc32=None,
    ):
        """Devuelve bytes intactos tras descarga acotada y verificaciones opcionales.

        Solo hosts oficiales permitidos, con HTTPS y redirecciones validadas.
        No guarda archivos. Los errores de validación son ValueError.
        """
        return download_document(
            self,
            url,
            max_bytes=max_bytes,
            expected_size=expected_size,
            expected_content_type=expected_content_type,
            expected_crc32=expected_crc32,
        )

    def download_document_with_metadata(
        self,
        url,
        *,
        max_bytes=None,
        expected_size=None,
        expected_content_type=None,
        expected_crc32=None,
    ):
        """Devuelve bytes intactos y Content-Type observado en la respuesta."""
        return download_document(
            self,
            url,
            max_bytes=max_bytes,
            expected_size=expected_size,
            expected_content_type=expected_content_type,
            expected_crc32=expected_crc32,
            include_metadata=True,
        )
