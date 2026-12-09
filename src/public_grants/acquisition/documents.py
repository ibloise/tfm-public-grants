"""Referencias EU y descarga restringida; sin almacenamiento ni rastreo de enlaces."""

import ipaddress
import json
import socket
import zlib
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .http import DownloadTooLarge, NetworkError

# Hosts documentales observados en el portal y sus referencias oficiales.
DOCUMENT_HOSTS = frozenset({"ec.europa.eu", "eur-lex.europa.eu"})
REDIRECTS = frozenset({301, 302, 303, 307, 308})


class DocumentReferenceError(ValueError):
    """Referencia no interpretable: source y value conservan ubicación y original."""

    def __init__(self, source, value):
        self.source, self.value = source, value
        super().__init__(f"Referencia documental inválida en {source}")


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.current = [], None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.handle_endtag("a")
            attrs = dict(attrs)
            if attrs.get("href"):
                self.current = {
                    "url": attrs["href"],
                    "title": attrs.get("title"),
                    "_text": [],
                }

    def handle_data(self, data):
        if self.current is not None:
            self.current["_text"].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.current is not None:
            text = "".join(self.current.pop("_text")).strip()
            if not self.current["title"]:
                self.current["title"] = text or None
            self.links.append(self.current)
            self.current = None


def get_document_references(topic):
    """Lista de diccionarios con metadatos declarados y rutas de procedencia.

    No deduplica: una URL puede tener varias relaciones. No infiere formatos ni
    idiomas de nombres/URL. Una estructura desconocida o JSON inválido provoca
    DocumentReferenceError, con el valor original; nunca se ignora en silencio.
    """
    metadata = topic.get("metadata", {})
    references = []

    def walk(value, source, relation, inherited=None, depth=0):
        if depth > 32:
            raise DocumentReferenceError(source, value)
        if value is None or value == "" or value == [] or value == {}:
            return
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith(("[", "{")):
                try:
                    decoded = json.loads(stripped)
                except (ValueError, RecursionError) as exc:
                    raise DocumentReferenceError(source, value) from exc
                walk(decoded, source, relation, inherited, depth + 1)
            elif stripped.startswith("<"):
                parser = _Links()
                parser.feed(value)
                parser.close()
                parser.handle_endtag("a")
                for index, link in enumerate(parser.links):
                    walk(link, f"{source}.a[{index}]", relation, inherited, depth + 1)
            elif urlsplit(stripped).scheme in ("http", "https") or stripped.startswith(
                ("/", "./", "../", "#")
            ):
                references.append(
                    {
                        "url": value,
                        "source": source,
                        "relation": relation,
                        **(inherited or {}),
                    }
                )
            else:
                raise DocumentReferenceError(source, value)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{source}[{index}]", relation, inherited, depth + 1)
        elif isinstance(value, dict):
            info = dict(inherited or {})
            aliases = {
                "title": ("title", "wp_title"),
                "name": ("fileName", "name"),
                "document_id": ("id", "documentId"),
                "format": ("mimeType", "format"),
                "language": ("language",),
                "size": ("fileSize", "size"),
                "crc32": ("crc32",),
                "checksum": ("checksum",),
                "sha256": ("sha256",),
                "sha1": ("sha1",),
                "md5": ("md5",),
            }
            for name, keys in aliases.items():
                for key in keys:
                    if key in value and value[key] is not None:
                        info[name] = value[key]
                        break
            urls = {"url", "docPath", "href", "wp_document", "wp_website"}
            nested = False
            for key, item in value.items():
                if key in urls and item:
                    if not isinstance(item, str):
                        raise DocumentReferenceError(f"{source}.{key}", item)
                    references.append(
                        {
                            "url": item,
                            "source": f"{source}.{key}",
                            "relation": "complementary"
                            if key == "wp_website"
                            else relation,
                            **info,
                        }
                    )
                    nested = True
                elif isinstance(item, (dict, list)) or (
                    isinstance(item, str) and item.strip().startswith(("[", "{", "<"))
                ):
                    walk(item, f"{source}.{key}", relation, info, depth + 1)
                    nested = True
            if not nested:
                raise DocumentReferenceError(source, value)
        else:
            raise DocumentReferenceError(source, value)

    for field, relation in [
        ("additionalDossiers", "topic"),
        ("workProgrammepart", "work_programme"),
        ("topicConditions", "regulatory_or_complementary"),
        ("infoPackDossiers", "topic"),
        ("links", "complementary"),
    ]:
        if field in metadata:
            walk(metadata[field], f"metadata.{field}", relation)
    return references


def _document_target(url):
    """Valida y fija una IP pública para evitar cambios DNS entre control y conexión."""
    if not isinstance(url, str) or any(ord(c) < 33 for c in url) or "\\" in url:
        raise ValueError("URL documental inválida")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.hostname not in DOCUMENT_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or (parsed.scheme == "http" and parsed.port is not None)
    ):
        raise ValueError("Se requiere HTTPS y un host documental oficial permitido")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise NetworkError("No se pudo resolver el host documental") from exc
    ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
    if not ips or any(not ip.is_global for ip in ips):
        raise ValueError("El host documental no resuelve exclusivamente a IP públicas")
    # Referencias históricas HTTP se solicitan por HTTPS, sin enviar tráfico claro.
    target = httpx.URL(url).copy_with(scheme="https", host=str(ips[0]))
    return target, parsed.hostname


def download_document(
    client,
    url,
    *,
    max_bytes=None,
    expected_size=None,
    expected_content_type=None,
    expected_crc32=None,
    include_metadata=False,
):
    limit = client.max_download_bytes if max_bytes is None else max_bytes
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("max_bytes debe ser entero positivo")
    if expected_size is not None and (
        isinstance(expected_size, bool)
        or not isinstance(expected_size, int)
        or expected_size < 0
    ):
        raise ValueError("expected_size debe ser entero no negativo")
    if expected_crc32 is not None and (
        isinstance(expected_crc32, bool)
        or not isinstance(expected_crc32, int)
        or not 0 <= expected_crc32 <= 0xFFFFFFFF
    ):
        raise ValueError("expected_crc32 debe ser entero sin signo de 32 bits")
    if expected_content_type is not None and (
        not isinstance(expected_content_type, str) or "/" not in expected_content_type
    ):
        raise ValueError("expected_content_type debe ser un tipo MIME")
    if expected_size is not None and expected_size > limit:
        raise DownloadTooLarge(f"Tamaño declarado superior a {limit} bytes")
    for hop in range(6):
        target, hostname = _document_target(url)
        response = client._send(
            "GET",
            target,
            stream=True,
            follow_redirects=False,
            accepted_statuses=REDIRECTS,
            headers={"Host": hostname, "Accept-Encoding": "identity"},
            extensions={"sni_hostname": hostname},
        )
        try:
            if response.status_code in REDIRECTS:
                location = response.headers.get("location")
                if not location or hop == 5:
                    raise ValueError(
                        "Redirección documental inválida o demasiados saltos"
                    )
                url = urljoin(url, location)
                continue
            if (
                response.headers.get("content-encoding", "identity").lower()
                != "identity"
            ):
                raise ValueError(
                    "Codificación de transporte inesperada; se requieren bytes intactos"
                )
            length = response.headers.get("content-length")
            if length is not None and int(length) > limit:
                raise DownloadTooLarge(f"Descarga superior a {limit} bytes")
            actual_type = (
                response.headers.get("content-type", "").split(";")[0].strip().lower()
            )
            if (
                expected_content_type is not None
                and actual_type != expected_content_type.split(";")[0].strip().lower()
            ):
                raise ValueError("El tipo de contenido no coincide con el declarado")
            data, size, crc = [], 0, 0
            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                size += len(chunk)
                if size > limit:
                    raise DownloadTooLarge(f"Descarga superior a {limit} bytes")
                data.append(chunk)
                crc = zlib.crc32(chunk, crc)
            if expected_size is not None and size != expected_size:
                raise ValueError("El tamaño no coincide con el declarado")
            if expected_crc32 is not None and crc != expected_crc32:
                raise ValueError("El CRC32 no coincide con el declarado")
            payload = b"".join(data)
            return (payload, actual_type) if include_metadata else payload
        except httpx.RequestError as exc:
            raise NetworkError("Fallo durante la descarga documental") from exc
        finally:
            response.close()
