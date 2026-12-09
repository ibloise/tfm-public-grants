"""Identificación del formato documental basada primero en el contenido."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class FormatDetection:
    format: str
    mime_type: str
    source: str


_MIME_FORMATS = {
    "application/pdf": ("pdf", "application/pdf"),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "text/html": ("html", "text/html"),
    "application/xhtml+xml": ("html", "application/xhtml+xml"),
    "text/plain": ("text", "text/plain"),
    "application/zip": ("zip", "application/zip"),
}
_EXTENSION_FORMATS = {
    ".pdf": ("pdf", "application/pdf"),
    ".docx": (
        "docx",
        _MIME_FORMATS[
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ][1],
    ),
    ".html": ("html", "text/html"),
    ".htm": ("html", "text/html"),
    ".txt": ("text", "text/plain"),
    ".zip": ("zip", "application/zip"),
}


def identify_format(path, *, content_type=None, original_name=None) -> FormatDetection:
    """Detecta PDF/DOCX/HTML/text/ZIP/unknown y conserva la procedencia.

    Las firmas y estructura real prevalecen frente al MIME y la extensión.
    """
    path = Path(path)
    with path.open("rb") as stream:
        head = stream.read(16384)
    stripped = head.lstrip(b"\xef\xbb\xbf\x00\t\r\n ")
    if b"%PDF-" in head[:1024]:
        return FormatDetection("pdf", "application/pdf", "signature")
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
            if "[Content_Types].xml" in names and "word/document.xml" in names:
                return FormatDetection(
                    "docx",
                    _MIME_FORMATS[
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    ][1],
                    "container_structure",
                )
            return FormatDetection("zip", "application/zip", "container_structure")
        except (OSError, zipfile.BadZipFile):
            return FormatDetection("zip", "application/zip", "signature")
    sample = stripped[:8192].decode("utf-8", errors="ignore").lstrip().casefold()
    if re.match(r"^(?:<!doctype\s+html|<html\b|<head\b|<body\b)", sample):
        return FormatDetection("html", "text/html", "html_structure")
    if (
        "\x00" not in sample
        and sample
        and sum(ch.isprintable() or ch in "\r\n\t" for ch in sample) / len(sample)
        >= 0.9
    ):
        return FormatDetection("text", "text/plain", "text_heuristic")
    declared = (content_type or "").split(";", 1)[0].strip().lower()
    if declared in _MIME_FORMATS:
        fmt, mime = _MIME_FORMATS[declared]
        return FormatDetection(fmt, mime, "content_type")
    hinted_name = original_name or path.name
    if "://" in str(hinted_name):
        hinted_name = urlsplit(str(hinted_name)).path
    suffix = Path(hinted_name).suffix.lower()
    if suffix in _EXTENSION_FORMATS:
        fmt, mime = _EXTENSION_FORMATS[suffix]
        return FormatDetection(fmt, mime, "extension")
    return FormatDetection("unknown", "application/octet-stream", "unknown")
