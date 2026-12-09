"""Adaptador Docling con ciclo de vida acotado a una etapa de procesamiento."""

from __future__ import annotations

import gc
import inspect
import time

from ..corpus.progress import emit_progress


class DoclingProcessor:
    """Inicializa el conversor cuando hace falta y lo comparte entre documentos."""

    def __init__(
        self,
        config,
        *,
        progress=None,
        bindings_factory=None,
        converter_factory=None,
        device_resolver=None,
    ):
        self.config = config
        self.progress = progress
        self._bindings_factory = bindings_factory
        self._converter_factory = converter_factory
        self._device_resolver = device_resolver
        self._converter = None
        self._effective_device = None
        self._pdf_options = None

    def _bindings(self):
        if self._bindings_factory:
            return self._bindings_factory()
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import (
            DocumentConverter,
            PdfFormatOption,
            WordFormatOption,
        )
        from docling.utils.accelerator_utils import decide_device

        return (
            InputFormat,
            PdfPipelineOptions,
            DocumentConverter,
            PdfFormatOption,
            WordFormatOption,
            decide_device,
        )

    def validate(self):
        """Prepara una única instancia al llegar al primer objeto PDF/DOCX."""
        if self._converter is not None:
            return
        started = time.monotonic()
        emit_progress(
            self.progress,
            "process",
            "docling_initialization_started",
            processor="docling",
        )
        try:
            bindings = self._bindings()
            if len(bindings) == 5:
                (
                    InputFormat,
                    PdfPipelineOptions,
                    DocumentConverter,
                    PdfFormatOption,
                    WordFormatOption,
                ) = bindings
                device_resolver = self._device_resolver
            else:
                (
                    InputFormat,
                    PdfPipelineOptions,
                    DocumentConverter,
                    PdfFormatOption,
                    WordFormatOption,
                    default_resolver,
                ) = bindings
                device_resolver = self._device_resolver or default_resolver
            options = self.config.processing.options
            pdf_options = PdfPipelineOptions()
            pdf_options.do_ocr = bool(options.get("pdf", {}).get("do_ocr", False))
            accelerator = options.get("accelerator", {})
            if isinstance(accelerator, dict) and accelerator.get("device"):
                pdf_options.accelerator_options.device = accelerator["device"]
            requested_device = str(pdf_options.accelerator_options.device)
            effective_device = (
                device_resolver(requested_device)
                if device_resolver
                else requested_device
            )
            allowed_names = options.get("allowed_formats", ["pdf", "docx"])
            formats = {"pdf": InputFormat.PDF, "docx": InputFormat.DOCX}
            if (
                not isinstance(allowed_names, (tuple, list))
                or not allowed_names
                or any(name not in formats for name in allowed_names)
            ):
                raise ValueError(
                    f"Formatos Docling no admitidos en configuración: {allowed_names!r}"
                )
            converter = DocumentConverter(
                allowed_formats=[formats[name] for name in allowed_names],
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options),
                    InputFormat.DOCX: WordFormatOption(),
                },
            )
        except Exception as exc:
            emit_progress(
                self.progress,
                "process",
                "docling_initialization_failed",
                processor="docling",
                error=str(exc),
                duration_seconds=time.monotonic() - started,
            )
            raise
        self._converter = converter
        self._pdf_options = pdf_options
        self._effective_device = str(effective_device)
        emit_progress(
            self.progress,
            "process",
            "docling_initialized",
            processor="docling",
            requested_device=requested_device,
            effective_device=self._effective_device,
            duration_seconds=time.monotonic() - started,
        )

    def process(self, path):
        self.validate()
        result = self._converter.convert(str(path))
        document = result.document
        output = {
            "document_json": document.export_to_dict(),
            "markdown": document.export_to_markdown(),
            "language": None,
            "version": self.config.processing.version,
        }
        del document, result
        gc.collect()
        return output

    def page_count(self, path):
        """Cuenta páginas con el mismo backend PDF que emplea Docling."""
        import pypdfium2

        document = pypdfium2.PdfDocument(str(path))
        try:
            return len(document)
        finally:
            document.close()

    def process_pages(
        self,
        path,
        *,
        page_start,
        page_end,
        batch_number,
        total_batches,
        total_pages,
    ):
        """Procesa un rango inclusivo con el filtro nativo de Docling."""
        self.validate()
        if "page_range" not in inspect.signature(self._converter.convert).parameters:
            raise RuntimeError(
                "La versión instalada de Docling no admite convert(page_range=...)."
            )
        from ..observability import log_rss

        started = time.monotonic()
        fields = {
            "batch_number": batch_number,
            "total_batches": total_batches,
            "page_start": page_start,
            "page_end": page_end,
            "total_pages": total_pages,
        }
        log_rss("docling_batch_started", **fields)
        result = self._converter.convert(str(path), page_range=(page_start, page_end))
        document = result.document
        output = {
            "document_json": document.export_to_dict(),
            "markdown": document.export_to_markdown(),
            "language": None,
            "version": self.config.processing.version,
            "page_start": page_start,
            "page_end": page_end,
        }
        log_rss(
            "docling_batch_exported",
            **fields,
            duration_seconds=time.monotonic() - started,
        )
        del document, result
        gc.collect()
        log_rss(
            "docling_batch_released",
            **fields,
            duration_seconds=time.monotonic() - started,
        )
        return output

    def close(self):
        """Libera las tuberías y modelos retenidos por el conversor de esta etapa."""
        converter = self._converter
        self._converter = None
        self._pdf_options = None
        if converter is not None:
            pipelines = getattr(converter, "initialized_pipelines", None)
            if isinstance(pipelines, dict):
                for pipeline in tuple(pipelines.values()):
                    close = getattr(pipeline, "close", None)
                    if callable(close):
                        close()
                pipelines.clear()
        self._effective_device = None
        gc.collect()
