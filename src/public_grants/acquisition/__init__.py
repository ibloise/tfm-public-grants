"""Clientes para fuentes oficiales y adquisición controlada."""

from .bdns import BDNSClient
from .http import HTTPClient, HTTPError, NetworkError
from .sedia import EUClient

__all__ = ["BDNSClient", "EUClient", "HTTPClient", "HTTPError", "NetworkError"]
