"""Transporte síncrono con políticas acotadas de consumo."""

import math
import time
from email.utils import parsedate_to_datetime

import httpx

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_USER_AGENT = "public-grants/0.1.0"
DEFAULT_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
TRANSIENT_STATUS = frozenset({429, 502, 503, 504})
TRANSIENT_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


class HTTPError(Exception):
    """Respuesta HTTP no satisfactoria, disponible en response."""

    def __init__(self, response):
        self.response = response
        super().__init__(f"HTTP {response.status_code}: {response.request.url.path}")


class NetworkError(Exception):
    """Fallo de transporte (incluidos los timeouts)."""


class DownloadTooLarge(ValueError):
    """La descarga supera el límite configurado."""


class RateLimiter:
    """Espaciado mínimo entre peticiones; uso síncrono en un proceso."""

    def __init__(self, requests_per_second, *, clock=time.monotonic, sleep=time.sleep):
        if not math.isfinite(requests_per_second) or requests_per_second <= 0:
            raise ValueError("requests_per_second debe ser positivo y finito")
        self.interval = 1 / requests_per_second
        self.clock, self.sleep = clock, sleep
        self.last_request = None

    def wait(self):
        if self.last_request is not None:
            delay = self.interval - (self.clock() - self.last_request)
            if delay > 0:
                self.sleep(delay)
        self.last_request = self.clock()


class HTTPClient:
    def __init__(
        self,
        base_url,
        *,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        headers=None,
        transport=None,
        follow_redirects=False,
        rate_limiter=None,
        requests_per_second=None,
        max_retries=2,
        retry_delay=1.0,
        max_retry_wait=30.0,
        max_download_bytes=DEFAULT_MAX_DOWNLOAD_BYTES,
        user_agent=DEFAULT_USER_AGENT,
        sleep=time.sleep,
        wall_clock=time.time,
    ):
        if not isinstance(max_retries, int) or max_retries < 0:
            raise ValueError("max_retries debe ser entero >= 0")
        if any(not math.isfinite(v) or v < 0 for v in (retry_delay, max_retry_wait)):
            raise ValueError("Las esperas deben ser finitas y >= 0")
        if not isinstance(max_download_bytes, int) or max_download_bytes < 1:
            raise ValueError("max_download_bytes debe ser entero positivo")
        if rate_limiter is not None and requests_per_second is not None:
            raise ValueError("Usar rate_limiter o requests_per_second, no ambos")
        self.rate_limiter = rate_limiter
        if requests_per_second is not None:
            self.rate_limiter = RateLimiter(requests_per_second, sleep=sleep)
        self.max_retries, self.retry_delay = max_retries, retry_delay
        self.max_retry_wait, self.max_download_bytes = (
            max_retry_wait,
            max_download_bytes,
        )
        self.sleep, self.wall_clock = sleep, wall_clock
        configured_headers = httpx.Headers({"User-Agent": user_agent})
        configured_headers.update(headers or {})
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            headers=configured_headers,
            transport=transport,
            follow_redirects=follow_redirects,
            event_hooks={"request": [self._before_request]},
        )

    def _before_request(self, request):
        # El hook se ejecuta también para cada salto de redirección y reintento.
        if self.rate_limiter is not None:
            self.rate_limiter.wait()

    def _retry_wait(self, response, attempt):
        delay = min(self.retry_delay * (2**attempt), self.max_retry_wait)
        if response is not None and "Retry-After" in response.headers:
            value = response.headers["Retry-After"].strip()
            try:
                seconds = (
                    float(value)
                    if value.isdigit()
                    else parsedate_to_datetime(value).timestamp() - self.wall_clock()
                )
                if not math.isfinite(seconds):
                    return None
                if seconds > self.max_retry_wait:
                    return None
                delay = max(delay, max(0, seconds))
            except (ValueError, TypeError, OverflowError):
                pass
        return delay

    def _send(
        self,
        method,
        path,
        *,
        params=None,
        json=None,
        data=None,
        files=None,
        idempotent=False,
        stream=False,
        follow_redirects=None,
        accepted_statuses=(),
        headers=None,
        extensions=None,
    ):
        method = method.upper()
        retryable = method in SAFE_METHODS or idempotent
        # Los archivos tipo stream no se pueden reproducir de forma segura.
        if files and retryable:
            raise ValueError("Los reintentos con files no están soportados")
        if retryable and data is not None and not isinstance(data, (dict, str, bytes)):
            raise ValueError("El cuerpo debe ser reproducible para permitir reintentos")
        for attempt in range(self.max_retries + 1):
            response = None
            try:
                request = self._client.build_request(
                    method,
                    path,
                    params=params,
                    json=json,
                    data=data,
                    files=files,
                    headers=headers,
                    extensions=extensions,
                )
                send_options = (
                    {}
                    if follow_redirects is None
                    else {"follow_redirects": follow_redirects}
                )
                response = self._client.send(request, stream=stream, **send_options)
            except httpx.RequestError as exc:
                if not (
                    retryable
                    and isinstance(exc, TRANSIENT_ERRORS)
                    and attempt < self.max_retries
                ):
                    raise NetworkError("Fallo de transporte HTTP") from exc
            else:
                if response.is_success or response.status_code in accepted_statuses:
                    return response
                if not (
                    retryable
                    and response.status_code in TRANSIENT_STATUS
                    and attempt < self.max_retries
                ):
                    response.close()
                    raise HTTPError(response)
            delay = self._retry_wait(response, attempt)
            if response is not None:
                response.close()
            if delay is None:
                raise HTTPError(response)
            self.sleep(delay)

    def request(
        self,
        method,
        path,
        *,
        params=None,
        json=None,
        data=None,
        files=None,
        idempotent=False,
    ):
        return self._send(
            method,
            path,
            params=params,
            json=json,
            data=data,
            files=files,
            idempotent=idempotent,
        )

    def get_json(self, path, *, params=None):
        return self.request("GET", path, params=params).json()

    def post_json(
        self, path, *, params=None, json=None, data=None, files=None, idempotent=False
    ):
        return self.request(
            "POST",
            path,
            params=params,
            json=json,
            data=data,
            files=files,
            idempotent=idempotent,
        ).json()

    def iter_bytes(self, path, *, params=None, max_bytes=None):
        """Streaming GET; cerrar el generador si se interrumpe su consumo.

        Un fallo tras recibir cabeceras no se reintenta para no duplicar bytes.
        El límite se aplica a bytes decodificados, incluso sin Content-Length.
        """
        limit = self.max_download_bytes if max_bytes is None else max_bytes
        if not isinstance(limit, int) or limit < 1:
            raise ValueError("max_bytes debe ser entero positivo")
        response = self._send("GET", path, params=params, stream=True)
        try:
            total = 0
            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                total += len(chunk)
                if total > limit:
                    raise DownloadTooLarge(f"Descarga superior a {limit} bytes")
                yield chunk
        except httpx.RequestError as exc:
            raise NetworkError("Fallo durante la descarga HTTP") from exc
        finally:
            response.close()

    def get_bytes(self, path, *, params=None):
        return b"".join(self.iter_bytes(path, params=params))

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
