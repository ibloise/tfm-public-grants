"""Contratos y proveedores locales de embeddings; imports pesados siempre opcionales."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol, Sequence

import numpy as np


@dataclass(frozen=True)
class EmbeddingModelInfo:
    provider: str
    model: str
    requested_revision: str | None
    effective_revision: str | None
    dimensions: int
    max_sequence_length: int
    semantic_configuration: dict[str, Any] = field(default_factory=dict)
    operational_configuration: dict[str, Any] = field(default_factory=dict)

    @property
    def semantic_fingerprint(self) -> str:
        value = asdict(self)
        value.pop("operational_configuration", None)
        value.pop("requested_revision", None)
        if str(value.get("effective_revision") or "").startswith("local:"):
            value["model"] = "local-model-content"
        return hashlib.sha256(
            json.dumps(
                value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            ).encode()
        ).hexdigest()

    @property
    def profile_id(self) -> str:
        return "emb-" + self.semantic_fingerprint


class EmbeddingProvider(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> np.ndarray: ...
    def embed_queries(self, texts: Sequence[str]) -> np.ndarray: ...
    def describe(self) -> EmbeddingModelInfo: ...
    def token_count(self, text: str, *, task: str) -> int: ...


@dataclass(frozen=True)
class PreparedEmbeddingInput:
    text: str
    input_fingerprint: str
    token_count: int
    window_count: int = 1


def compose_document_input(text: str, context_text: str = "") -> str:
    """Composición canónica sin IDs ni procedencia relacional."""
    context = " ".join((context_text or "").split())
    content = text or ""
    return f"{context}\n{content}" if context else content


def prepare_document_input(
    text: str,
    context_text: str,
    provider: EmbeddingProvider,
    *,
    input_policy="chunk-context-v1",
) -> PreparedEmbeddingInput:
    if input_policy != "chunk-context-v1":
        raise ValueError(
            f"Política de preparación documental no soportada: {input_policy}"
        )
    composed = compose_document_input(text, context_text)
    fingerprint = document_input_fingerprint(
        provider.describe().profile_id, input_policy, composed
    )
    count = provider.token_count(composed, task="document")
    return PreparedEmbeddingInput(composed, fingerprint, count)


def document_input_fingerprint(
    profile_id: str, input_policy: str, text: str, context_text: str = ""
) -> str:
    if input_policy != "chunk-context-v1":
        raise ValueError(
            f"Política de preparación documental no soportada: {input_policy}"
        )
    composed = compose_document_input(text, context_text)
    return hashlib.sha256(
        (profile_id + "\0" + input_policy + "\0" + composed).encode()
    ).hexdigest()


class SentenceTransformerProvider:
    """Adaptador Sentence Transformers; carga una vez por instancia y no confía en remote code."""

    ADAPTER_VERSION = "sentence-transformers-adapter-v1"

    def __init__(
        self,
        model: str,
        *,
        revision: str | None = None,
        device: str = "cpu",
        batch_size: int = 32,
        allow_download: bool = False,
        max_sequence_length: int | None = None,
        length_policy: str = "window_mean",
        document_prefix: str = "passage: ",
        query_prefix: str = "query: ",
        input_policy: str = "chunk-context-v1",
    ):
        if batch_size < 1:
            raise ValueError("batch_size debe ser mayor que cero")
        if length_policy not in {"window_mean", "reject", "truncate"}:
            raise ValueError("length_policy debe ser window_mean, reject o truncate")
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "Instale el extra opcional con `pip install -e '.[embeddings]'`"
            ) from exc
        self.model_name = model
        self.requested_revision = revision
        self.device = device
        self.batch_size = batch_size
        self.allow_download = allow_download
        self.length_policy = length_policy
        self.document_prefix = document_prefix
        self.query_prefix = query_prefix
        self.input_policy = input_policy
        self.model = SentenceTransformer(
            model,
            revision=revision,
            device=device,
            local_files_only=not allow_download,
            trust_remote_code=False,
        )
        self.tokenizer = self.model.tokenizer
        model_limit = int(self.model.max_seq_length)
        self.max_sequence_length = int(max_sequence_length or model_limit)
        if not 2 <= self.max_sequence_length <= model_limit:
            raise ValueError(
                f"max_sequence_length debe estar entre 2 y el límite del modelo ({model_limit})"
            )
        first = self.model._first_module()
        auto_model = getattr(first, "auto_model", None)
        config = getattr(auto_model, "config", None)
        effective_revision = getattr(config, "_commit_hash", None)
        if effective_revision is None:
            try:
                from huggingface_hub import try_to_load_from_cache

                cached_config = try_to_load_from_cache(
                    model, "config.json", revision=revision or "main"
                )
                if isinstance(cached_config, str):
                    snapshot = Path(cached_config).parent
                    if snapshot.parent.name == "snapshots":
                        effective_revision = snapshot.name
            except (ImportError, OSError, ValueError):
                pass
        local_path = Path(model)
        if local_path.is_dir():
            local_identity = "local:" + self._local_config_hash(local_path)
            if effective_revision is not None and not str(
                effective_revision
            ).startswith("local:"):
                raise RuntimeError(
                    "El modelo fue resuelto como snapshot remoto, pero se solicitó una ruta local"
                )
            effective_revision = local_identity
        if effective_revision is None:
            raise RuntimeError(
                "No se pudo resolver una revisión inmutable del modelo; fije --revision a un commit o use un snapshot local"
            )
        if revision and not local_path.is_dir() and len(str(revision)) >= 12:
            if not str(effective_revision).startswith(str(revision)) and not str(
                revision
            ).startswith(str(effective_revision)):
                raise RuntimeError(
                    f"La revisión cargada ({effective_revision}) no coincide con la solicitada ({revision})"
                )
        self.effective_revision = effective_revision
        dimension_getter = (
            getattr(self.model, "get_embedding_dimension", None)
            or self.model.get_sentence_embedding_dimension
        )
        self.dimensions = int(dimension_getter())
        if self.dimensions < 1:
            raise ValueError("El proveedor no informó dimensionalidad válida")
        self.last_document_stats: list[dict[str, int]] = []
        self.last_query_stats: list[dict[str, int]] = []
        self._semantic_config = {
            "adapter_version": (
                "sentence-transformers-adapter-v2"
                if length_policy == "truncate"
                else self.ADAPTER_VERSION
            ),
            "input_policy": input_policy,
            "document_prefix": document_prefix,
            "query_prefix": query_prefix,
            "length_policy": length_policy,
            "max_sequence_length": self.max_sequence_length,
            "special_tokens": True,
            "normalization": "l2-float32",
            "dtype": "float32",
            "window_aggregation": "mean-then-l2",
            "dependency_versions": dependency_versions(),
        }
        self._operational_config = {
            "device": device,
            "batch_size": batch_size,
            "allow_download": allow_download,
            "model_location": model,
        }

    @staticmethod
    def _local_config_hash(path: Path) -> str:
        """Identifica el contenido local relevante, no la ruta ni solo config.json."""
        relevant_suffixes = {
            ".safetensors",
            ".bin",
            ".pt",
            ".pth",
            ".json",
            ".txt",
            ".model",
            ".vocab",
            ".merges",
            ".tiktoken",
        }
        relevant_names = {
            "config.json",
            "modules.json",
            "sentence_bert_config.json",
            "model.safetensors.index.json",
            "pytorch_model.bin.index.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "special_tokens_map.json",
            "added_tokens.json",
            "vocab.txt",
            "vocab.json",
            "merges.txt",
            "spiece.model",
            "sentencepiece.bpe.model",
            "1_Pooling/config.json",
        }
        entries = []
        for item in sorted(path.rglob("*")):
            if (
                not item.is_file()
                or ".git" in item.parts
                or "__pycache__" in item.parts
            ):
                continue
            relative = item.relative_to(path).as_posix()
            if (
                item.name not in relevant_names
                and item.suffix.lower() not in relevant_suffixes
            ):
                continue
            digest = hashlib.sha256()
            with item.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            entries.append((relative, item.stat().st_size, digest.hexdigest()))
        if not entries:
            raise RuntimeError(f"No hay artefactos de modelo verificables en {path}")
        manifest = json.dumps(
            entries, ensure_ascii=False, separators=(",", ":")
        ).encode()
        return hashlib.sha256(manifest).hexdigest()

    def describe(self) -> EmbeddingModelInfo:
        return EmbeddingModelInfo(
            "sentence-transformers",
            self.model_name,
            self.requested_revision,
            self.effective_revision,
            self.dimensions,
            self.max_sequence_length,
            dict(self._semantic_config),
            dict(self._operational_config),
        )

    def _prefix(self, task: str) -> str:
        if task == "document":
            return self.document_prefix
        if task == "query":
            return self.query_prefix
        raise ValueError(f"Tarea de embedding desconocida: {task}")

    def token_count(self, text: str, *, task: str) -> int:
        ids = self.tokenizer.encode(self._prefix(task) + text, add_special_tokens=True)
        return len(ids)

    def _windows(self, text: str, task: str) -> tuple[list[str], int, int]:
        prefix = self._prefix(task)
        encoded = self.tokenizer.encode(prefix + text, add_special_tokens=True)
        total_tokens = len(encoded)
        if total_tokens <= self.max_sequence_length:
            return [prefix + text], total_tokens, 0
        if self.length_policy == "reject":
            raise ValueError(
                f"Input de {total_tokens} tokens supera max_sequence_length={self.max_sequence_length}"
            )
        if self.length_policy == "truncate":
            width = self.max_sequence_length - self.tokenizer.num_special_tokens_to_add(
                pair=False
            )
            input_ids = self.tokenizer.encode(prefix + text, add_special_tokens=False)
            for end in range(width, -1, -1):
                truncated = self.tokenizer.decode(
                    input_ids[:end], skip_special_tokens=True
                )
                token_count = len(
                    self.tokenizer.encode(truncated, add_special_tokens=True)
                )
                if token_count <= self.max_sequence_length:
                    return [truncated], total_tokens, 1
            raise ValueError("No se pudo truncar el input al límite del modelo")
        prefix_ids = self.tokenizer.encode(prefix, add_special_tokens=False)
        content_ids = self.tokenizer.encode(text, add_special_tokens=False)
        special = self.tokenizer.num_special_tokens_to_add(pair=False)
        width = self.max_sequence_length - len(prefix_ids) - special
        if width < 1:
            raise ValueError(
                "El prefijo del modelo no cabe en la longitud máxima configurada"
            )
        windows = []
        cursor = 0
        while cursor < len(content_ids):
            end = min(cursor + width, len(content_ids))
            while end > cursor:
                decoded = self.tokenizer.decode(
                    content_ids[cursor:end],
                    skip_special_tokens=True,
                    clean_up_tokenization_spaces=False,
                )
                candidate = prefix + decoded
                if self.token_count(decoded, task=task) <= self.max_sequence_length:
                    windows.append(candidate)
                    break
                end -= 1
            if end == cursor:
                raise ValueError(
                    "No se pudo formar una ventana compatible con el límite del modelo"
                )
            cursor = end
        if not windows:
            windows = [prefix]
        return windows, total_tokens, 0

    def _embed(self, texts: Sequence[str], task: str) -> np.ndarray:
        if not texts:
            self.last_document_stats = (
                [] if task == "document" else self.last_document_stats
            )
            self.last_query_stats = [] if task == "query" else self.last_query_stats
            return np.empty((0, self.dimensions), dtype=np.float32)
        windows_by_item = []
        flat = []
        stats = []
        for text in texts:
            windows, token_count, truncated = self._windows(str(text), task)
            start = len(flat)
            flat.extend(windows)
            windows_by_item.append((start, len(flat)))
            effective_tokens = sum(
                len(self.tokenizer.encode(window, add_special_tokens=True))
                for window in windows
            )
            stats.append(
                {
                    "token_count": token_count,
                    "window_count": len(windows),
                    "effective_token_count": effective_tokens,
                    "truncated": truncated,
                }
            )
        values = self.model.encode(
            flat,
            batch_size=self.batch_size,
            convert_to_numpy=True,
            normalize_embeddings=False,
            show_progress_bar=False,
        )
        values = np.asarray(values, dtype=np.float32)
        if values.ndim != 2 or values.shape != (len(flat), self.dimensions):
            raise ValueError(f"Respuesta del modelo con forma inválida: {values.shape}")
        vectors = []
        for start, end in windows_by_item:
            vector = values[start:end].mean(axis=0, dtype=np.float32)
            norm = float(np.linalg.norm(vector))
            if not np.isfinite(norm) or norm == 0:
                raise ValueError("El modelo produjo un vector agregado no normalizable")
            vectors.append(vector / norm)
        if task == "document":
            self.last_document_stats = stats
        else:
            self.last_query_stats = stats
        return np.asarray(vectors, dtype=np.float32)

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed(texts, "document")

    def embed_queries(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed(texts, "query")


class DeterministicEmbeddingProvider:
    """Proveedor de pruebas; hashing de tokens reproducible, no semántico."""

    def __init__(
        self,
        dimensions=8,
        *,
        model="deterministic-test-v1",
        revision="fixture-v1",
        mapping: dict[str, Sequence[float]] | None = None,
        fail_on: set[str] | None = None,
    ):
        if dimensions < 1:
            raise ValueError("dimensions debe ser positivo")
        self.dimensions = dimensions
        self.model_name = model
        self.revision = revision
        self.mapping = {
            k: np.asarray(v, dtype=np.float32) for k, v in (mapping or {}).items()
        }
        self.fail_on = set(fail_on or ())
        self.document_calls = 0
        self.query_calls = 0
        self.batches: list[tuple[str, ...]] = []
        self.last_document_stats: list[dict[str, int]] = []
        self.last_query_stats: list[dict[str, int]] = []

    def describe(self):
        return EmbeddingModelInfo(
            "deterministic-test",
            self.model_name,
            self.revision,
            self.revision,
            self.dimensions,
            512,
            {"adapter_version": "deterministic-v1", "normalization": "l2-float32"},
            {"device": "cpu", "batch_size": None},
        )

    def token_count(self, text, *, task):
        return len(text.split()) + (1 if task == "query" else 0)

    def _embed(self, texts, task):
        if task == "document":
            self.document_calls += 1
        else:
            self.query_calls += 1
        self.batches.append(tuple(texts))
        rows = []
        for text in texts:
            if text in self.fail_on:
                raise RuntimeError("fallo sintético de proveedor")
            if text in self.mapping:
                row = self.mapping[text]
            else:
                row = np.zeros(self.dimensions, dtype=np.float32)
                for token in text.casefold().split():
                    digest = hashlib.sha256(token.encode()).digest()
                    index = int.from_bytes(digest[:4], "little") % self.dimensions
                    row[index] += 1 if digest[4] % 2 else -1
            rows.append(row)
        result = np.asarray(rows, dtype=np.float32)
        stats = [
            {
                "token_count": self.token_count(text, task=task),
                "window_count": 1,
                "effective_token_count": self.token_count(text, task=task),
                "truncated": 0,
            }
            for text in texts
        ]
        if task == "document":
            self.last_document_stats = stats
        else:
            self.last_query_stats = stats
        return result

    def embed_documents(self, texts):
        return self._embed(texts, "document")

    def embed_queries(self, texts):
        return self._embed(texts, "query")


def dependency_versions() -> dict[str, str | None]:
    versions = {}
    for name in (
        "sentence-transformers",
        "transformers",
        "torch",
        "numpy",
        "huggingface-hub",
    ):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return versions
