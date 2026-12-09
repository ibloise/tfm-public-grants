"""Operaciones documentadas en docs/api/bdns/openapi.json."""

from datetime import date

from .http import HTTPClient, RateLimiter

ADMINISTRATION_TYPES = frozenset({"C", "A", "L", "O"})
ORGANS_PATH = "organos"


DEFAULT_BASE_URL = "https://www.infosubvenciones.es/bdnstrans/api/"
DEFAULT_PAGE_SIZE = 50
DEFAULT_REQUESTS_PER_SECOND = 2.0
_SHARED_LIMITER = RateLimiter(DEFAULT_REQUESTS_PER_SECOND)
SEARCH_PATH = "convocatorias/busqueda"
CALL_PATH = "convocatorias"
DOCUMENT_PATH = "convocatorias/documentos"
DOCUMENTS_ZIP_PATH = "convocatorias/zip"
CALL_PDF_PATH = "convocatorias/pdf"
LATEST_PATH = "convocatorias/ultimas"

SEARCH_FILTERS = frozenset(
    {
        "order",
        "direccion",
        "vpd",
        "descripcion",
        "descripcionTipoBusqueda",
        "numeroConvocatoria",
        "mrr",
        "contribucion",
        "fechaDesde",
        "fechaHasta",
        "tipoAdministracion",
        "organos",
        "regiones",
        "tiposBeneficiario",
        "instrumentos",
        "finalidad",
        "ayudaEstado",
    }
)


class BDNSClient(HTTPClient):
    def __init__(
        self,
        base_url=DEFAULT_BASE_URL,
        *,
        requests_per_second=DEFAULT_REQUESTS_PER_SECOND,
        **kwargs,
    ):
        if requests_per_second is not None:
            if requests_per_second <= 0:
                raise ValueError("requests_per_second debe ser positivo o None")
            # La configuración más conservadora solicitada prevalece en el proceso.
            configured = RateLimiter(requests_per_second)
            _SHARED_LIMITER.interval = max(
                _SHARED_LIMITER.interval, configured.interval
            )
        if "rate_limiter" in kwargs:
            raise ValueError("BDNS utiliza siempre el limitador compartido del proceso")
        kwargs["rate_limiter"] = _SHARED_LIMITER
        super().__init__(base_url, **kwargs)

    def search_calls(self, *, page=0, page_size=DEFAULT_PAGE_SIZE, **filters):
        """Una página; los filtros conservan sus nombres oficiales."""
        if filters.keys() - SEARCH_FILTERS:
            raise ValueError(f"Filtros desconocidos: {filters.keys() - SEARCH_FILTERS}")
        if page < 0 or page_size < 1:
            raise ValueError("page debe ser >= 0 y page_size > 0")
        return self.get_json(
            SEARCH_PATH, params=dict(page=page, pageSize=page_size, **filters)
        )

    def search_latest_calls(
        self,
        *,
        page=0,
        page_size=DEFAULT_PAGE_SIZE,
        order="fechaRecepcion",
        direccion="desc",
        vpd=None,
    ):
        """Consulta la operación oficial de últimas convocatorias.

        El OpenAPI documenta `fechaRecepcion` como orden, pero no promete una
        instantánea entre páginas. La fecha es de recepción en BDNS, no fecha
        de publicación ni apertura.
        """
        if page < 0 or page_size < 1:
            raise ValueError("page debe ser >= 0 y page_size > 0")
        if order not in {
            "numeroConvocatoria",
            "mrr",
            "nivel1",
            "nivel2",
            "nivel3",
            "fechaRecepcion",
            "descripcion",
            "descripcionLeng",
        }:
            raise ValueError("order no admitido por el OpenAPI BDNS")
        if direccion not in {"asc", "desc"}:
            raise ValueError("direccion debe ser asc o desc")
        params = {
            "page": page,
            "pageSize": page_size,
            "order": order,
            "direccion": direccion,
        }
        if vpd is not None:
            params["vpd"] = vpd
        return self.get_json(LATEST_PATH, params=params)

    def _iter_latest_calls(
        self, *, max_records, page_size=DEFAULT_PAGE_SIZE, max_pages=100, vpd=None
    ):
        """Recorre páginas acotadas y valida fecha, orden y metadatos de página.

        Exige `fechaRecepcion` ISO válida y orden descendente monotónico. La API
        no documenta estabilidad entre páginas ni desempate secundario.
        """
        if type(max_records) is not int or max_records < 0:
            raise ValueError("max_records debe ser entero >= 0")
        if type(max_pages) is not int or max_pages < 0:
            raise ValueError("max_pages debe ser entero >= 0")
        if type(page_size) is not int or page_size < 1:
            raise ValueError("page_size debe ser positivo")
        seen, yielded, previous_date = {}, 0, None
        for page in range(max_pages):
            if yielded >= max_records:
                return
            result = self.search_latest_calls(page=page, page_size=page_size, vpd=vpd)
            content = result.get("content") if isinstance(result, dict) else None
            if not isinstance(content, list):
                raise ValueError("Respuesta de últimas sin content válido")
            number = result.get("number")
            pageable = result.get("pageable")
            if number is not None and (type(number) is not int or number != page):
                raise ValueError("Número de página de últimas inconsistente")
            if isinstance(pageable, dict):
                returned_page = pageable.get("pageNumber", page)
                if type(returned_page) is not int or returned_page != page:
                    raise ValueError("pageable.pageNumber de últimas inconsistente")
            total_pages, total_elements, last = (
                result.get("totalPages"),
                result.get("totalElements"),
                result.get("last"),
            )
            if total_pages is not None and (
                type(total_pages) is not int or total_pages < 0
            ):
                raise ValueError("totalPages de últimas inválido")
            if total_elements is not None and (
                type(total_elements) is not int or total_elements < 0
            ):
                raise ValueError("totalElements de últimas inválido")
            if last is not None and type(last) is not bool:
                raise ValueError("last de últimas inválido")
            if len(content) > page_size:
                raise ValueError("Página de últimas mayor que el tamaño solicitado")
            count = result.get("numberOfElements")
            if count is not None and (type(count) is not int or count != len(content)):
                raise ValueError("numberOfElements no coincide con content")
            if (
                total_pages is not None
                and last is not None
                and total_pages > 0
                and last != (page >= total_pages - 1)
            ):
                raise ValueError("last y totalPages de últimas se contradicen")
            if content and total_pages == 0:
                raise ValueError("Página con contenido y totalPages=0 en últimas")
            if content and total_elements == 0:
                raise ValueError("Página con contenido y totalElements=0 en últimas")
            if total_elements is not None and total_elements < len(content):
                raise ValueError(
                    "totalElements menor que el contenido de página latest"
                )
            if not content:
                if last is False or (
                    total_pages is not None and page < total_pages - 1
                ):
                    raise ValueError(
                        "Página vacía antes del final declarado por últimas"
                    )
                raise ValueError(
                    f"BDNS devolvió menos de {max_records} convocatorias latest"
                )
            page_records = []
            for item in content:
                if not isinstance(item, dict) or not item.get("numeroConvocatoria"):
                    raise ValueError("Convocatoria sin numeroConvocatoria")
                code = str(item["numeroConvocatoria"])
                raw_date = item.get("fechaRecepcion")
                if not isinstance(raw_date, str):
                    raise ValueError(f"fechaRecepcion ausente para {code}")
                try:
                    received = date.fromisoformat(raw_date)
                except ValueError as exc:
                    raise ValueError(
                        f"fechaRecepcion inválida para {code}: {raw_date!r}"
                    ) from exc
                if previous_date is not None and received > previous_date:
                    raise ValueError(
                        "Orden fechaRecepcion ascendente o no monótono en endpoint latest"
                    )
                previous_date = received
                if code in seen:
                    if seen[code] != item:
                        raise ValueError(
                            f"Registro duplicado contradictorio para convocatoria {code}"
                        )
                    continue
                seen[code] = item
                page_records.append(item)
            for item in page_records:
                if yielded >= max_records:
                    break
                yield item
                yielded += 1
            if yielded >= max_records:
                return
            if last is True or (total_pages is not None and page >= total_pages - 1):
                raise ValueError(
                    f"BDNS devolvió {yielded} convocatorias; se solicitaron {max_records}"
                )
            if len(content) < page_size and last is False:
                raise ValueError("Página latest incompleta marcada como no final")
            if (
                len(content) < page_size
                and total_pages is not None
                and page < total_pages - 1
            ):
                raise ValueError("Página latest incompleta antes del final declarado")
            if last is None and total_pages is None and len(content) < page_size:
                raise ValueError(
                    "No hay metadatos para garantizar el final de paginación latest"
                )
        if yielded < max_records:
            raise ValueError(
                f"Límite de páginas alcanzado: {yielded} de {max_records} convocatorias latest"
            )

    def get_organs(self, administration, *, vpd=None):
        """Árbol oficial de órganos; devuelve None si el servicio responde 204."""
        if administration not in ADMINISTRATION_TYPES:
            raise ValueError("administration debe ser C, A, L u O")
        params = {"idAdmon": administration}
        if vpd is not None:
            params["vpd"] = vpd
        response = self.request("GET", ORGANS_PATH, params=params)
        return None if response.status_code == 204 else response.json()

    def iter_calls(
        self,
        *,
        page=0,
        page_size=DEFAULT_PAGE_SIZE,
        max_records=None,
        max_pages=100,
        **filters,
    ):
        """Recorre páginas sin normalizar; elimina duplicados por código BDNS.

        Ante metadatos inconsistentes lanza ValueError. max_pages tiene un
        límite inicial propio de 100; None requiere max_records explícito.
        Solo mantiene en memoria una página y los códigos ya entregados.
        """
        for name, value in [("max_records", max_records), ("max_pages", max_pages)]:
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{name} debe ser entero >= 0 o None")
        if max_records is None and max_pages is None:
            raise ValueError("Se requiere al menos un límite explícito")
        if (
            type(page) is not int
            or page < 0
            or type(page_size) is not int
            or page_size < 1
        ):
            raise ValueError("Paginación inválida")
        seen = set()
        yielded = 0
        pages = 0
        while (max_pages is None or pages < max_pages) and (
            max_records is None or yielded < max_records
        ):
            result = self.search_calls(page=page, page_size=page_size, **filters)
            if not isinstance(result, dict) or not isinstance(
                result.get("content"), list
            ):
                raise ValueError("Respuesta paginada sin content válido")
            content = result["content"]
            number = result.get("number")
            if number is not None and (type(number) is not int or number != page):
                raise ValueError("Número de página inconsistente")
            pageable = result.get("pageable")
            if isinstance(pageable, dict) and pageable.get("pageNumber", page) != page:
                raise ValueError("pageable.pageNumber inconsistente")
            last = result.get("last")
            total_pages = result.get("totalPages")
            if last is not None and type(last) is not bool:
                raise ValueError("last debe ser booleano")
            if total_pages is not None and (
                type(total_pages) is not int or total_pages < 0
            ):
                raise ValueError("totalPages inválido")
            if len(content) > page_size:
                raise ValueError("Página mayor que el tamaño solicitado")
            if total_pages is not None:
                if content and page >= total_pages:
                    raise ValueError("Contenido fuera de totalPages")
                if (
                    last is not None
                    and total_pages > 0
                    and last != (page >= total_pages - 1)
                ):
                    raise ValueError("last y totalPages contradictorios")
            if not content:
                if last is False or (
                    total_pages is not None and page < total_pages - 1
                ):
                    raise ValueError("Página vacía antes del final declarado")
                return
            codes = []
            for item in content:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("numeroConvocatoria"), str)
                    or not item["numeroConvocatoria"]
                ):
                    raise ValueError("Convocatoria sin código BDNS válido")
                codes.append(item["numeroConvocatoria"])
            if all(code in seen for code in codes):
                raise ValueError("Página repetida o sin códigos nuevos")
            for item, code in zip(content, codes):
                if code in seen:
                    continue
                seen.add(code)
                yield item
                yielded += 1
                if max_records is not None and yielded >= max_records:
                    return
            pages += 1
            if last is True or (total_pages is not None and page >= total_pages - 1):
                return
            if len(content) < page_size:
                if last is False or (
                    total_pages is not None and page < total_pages - 1
                ):
                    raise ValueError("Página incompleta antes del final declarado")
                return
            page += 1

    def get_call(self, number, *, vpd=None):
        params = {"numConv": str(number)}
        if vpd is not None:
            params["vpd"] = vpd
        return self.get_json(CALL_PATH, params=params)

    def get_documents(self, number, *, vpd=None):
        """Lista original incluida en el detalle; no hay endpoint de listado."""
        return self.get_call(number, vpd=vpd)["documentos"]

    def download_document(self, document_id):
        if type(document_id) is not int:
            raise ValueError("idDocumento debe ser entero según el OpenAPI")
        return self.get_bytes(DOCUMENT_PATH, params={"idDocumento": document_id})

    def download_documents(self, number, *, vpd):
        """ZIP; id corresponde al número de convocatoria según OpenAPI."""
        if not isinstance(vpd, str) or not vpd.strip():
            raise ValueError("vpd es obligatorio para descargar el ZIP BDNS")
        return self.get_bytes(
            DOCUMENTS_ZIP_PATH, params={"id": str(number), "vpd": vpd}
        )

    def download_call_pdf(self, call_id, *, vpd):
        """Ficha PDF; ``id`` es el identificador numérico interno del detalle."""
        if type(call_id) is not int:
            raise ValueError("id de convocatoria debe ser entero según el OpenAPI")
        if not isinstance(vpd, str) or not vpd.strip():
            raise ValueError("vpd es obligatorio para descargar la ficha PDF BDNS")
        return self.get_bytes(CALL_PDF_PATH, params={"id": call_id, "vpd": vpd})
