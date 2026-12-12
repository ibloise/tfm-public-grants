"""Configuración validada en YAML para la aplicación operativa."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmbeddingConfig(StrictModel):
    model: str
    revision: str | None = None
    dimensions: int = 384
    device: str = "cuda"
    allow_download: bool = False
    document_prefix: str = "passage: "
    query_prefix: str = "query: "
    max_sequence_length: int = 512
    length_policy: str = "window_mean"
    normalization: str = "l2-float32"
    dtype: str = "float32"

    @model_validator(mode="after")
    def valid_embedding(self):
        if self.dimensions < 1 or self.max_sequence_length < 2:
            raise ValueError("Dimensiones y longitud de embeddings no válidas.")
        if self.device != "cuda" and self.model != "synthetic":
            raise ValueError(
                "La aplicación operativa exige embeddings CUDA explícitos."
            )
        if self.allow_download:
            raise ValueError("Los modelos operativos no se descargan durante sync.")
        return self


class ModelsConfig(StrictModel):
    classification: str
    orchestration: str
    investigation: str
    verification: str
    compliance: str


class ProcessingConfig(StrictModel):
    processor: str
    version: str
    page_batch_size: int = 50
    options: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_page_batch_size(self):
        if self.page_batch_size < 1:
            raise ValueError("page_batch_size debe ser positivo")
        return self


class ChunkingConfig(StrictModel):
    target_tokens: int = 400
    max_tokens: int = 800
    overlap_tokens: int = 50

    @model_validator(mode="after")
    def valid_window(self):
        if not (1 <= self.target_tokens <= self.max_tokens) or not (
            0 <= self.overlap_tokens < self.max_tokens
        ):
            raise ValueError("Configuración de fragmentación no válida.")
        return self


class RetrievalConfig(StrictModel):
    lexical_top_k: int = 20
    vector_top_k: int = 20
    final_top_k: int = 10
    rrf_k: int = 60
    lexical_weight: float = 1.0
    vector_weight: float = 1.0

    @model_validator(mode="after")
    def positive(self):
        if (
            min(self.lexical_top_k, self.vector_top_k, self.final_top_k, self.rrf_k) < 1
            or min(self.lexical_weight, self.vector_weight) <= 0
        ):
            raise ValueError("Los límites de recuperación deben ser positivos.")
        return self


class InferenceConfig(StrictModel):
    context_tokens: int = 8192
    max_output_tokens: int = 2048
    timeout_seconds: int = 300
    per_role: dict[str, dict] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_limits(self):
        if min(self.context_tokens, self.max_output_tokens, self.timeout_seconds) < 1:
            raise ValueError("Límites de inferencia deben ser positivos.")
        for role, limits in self.per_role.items():
            if (
                not limits
                or set(limits) - {"context_tokens", "max_output_tokens"}
                or min(limits.values()) < 1
            ):
                raise ValueError(f"Límites incorrectos para {role}.")
            context = limits.get("context_tokens", self.context_tokens)
            output = limits.get("max_output_tokens", self.max_output_tokens)
            if output >= context:
                raise ValueError(
                    f"La generación de {role} debe ser menor que su contexto."
                )
        return self


class ClassificationContextConfig(StrictModel):
    mode: Literal["metadata", "rag"] = "metadata"
    documents_per_query: int = 3

    @model_validator(mode="after")
    def valid_context(self):
        if self.documents_per_query < 1:
            raise ValueError("documents_per_query debe ser positivo.")
        return self


class ApplicationConfig(StrictModel):
    version: int = 1
    database: str = "data/public_grants.sqlite3"
    storage: str = "data/storage"
    embedding: EmbeddingConfig
    models: ModelsConfig
    processing: ProcessingConfig
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    classification_context: ClassificationContextConfig = Field(
        default_factory=ClassificationContextConfig
    )

    @classmethod
    def load(cls, path="config/application.yaml"):
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(data)


class SourceSelection(StrictModel):
    enabled: bool = True
    selection: dict

    @model_validator(mode="after")
    def check_selection(self):
        if set(self.selection) - {"mode", "identifiers"}:
            raise ValueError("Claves de selección no admitidas.")
        if self.selection.get("mode") != "explicit":
            raise ValueError("El único modo DATA-001 permitido es 'explicit'.")
        ids = self.selection.get("identifiers")
        if not isinstance(ids, list) or any(
            not isinstance(x, (str, int)) or not str(x).strip() for x in ids
        ):
            raise ValueError(
                "identifiers debe ser una lista de identificadores no vacíos."
            )
        if len(set(map(str, ids))) != len(ids):
            raise ValueError("identifiers no puede contener duplicados.")
        return self


class CorpusManifest(StrictModel):
    version: int
    sources: dict[str, SourceSelection]

    @model_validator(mode="after")
    def check_sources(self):
        if self.version != 1:
            raise ValueError("Versión de manifiesto no soportada.")
        if set(self.sources) - {"sedia", "bdns"}:
            raise ValueError("Fuentes admitidas: sedia y bdns.")
        if set(self.sources) != {"sedia", "bdns"}:
            raise ValueError("El manifiesto debe declarar sedia y bdns.")
        return self

    @classmethod
    def load(cls, path="config/corpus.yaml"):
        return cls.model_validate(
            yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        )
