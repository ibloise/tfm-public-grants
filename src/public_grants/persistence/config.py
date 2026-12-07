"""Configuración validada en YAML para la aplicación operativa."""
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, model_validator
import yaml

class StrictModel(BaseModel):
    model_config=ConfigDict(extra='forbid')

class EmbeddingConfig(StrictModel):
    model: str
    revision: str|None=None

class ModelsConfig(StrictModel):
    classification: str
    orchestration: str
    investigation: str
    verification: str
    compliance: str

class ProcessingConfig(StrictModel):
    processor: str
    version: str
    options: dict=Field(default_factory=dict)

class RetrievalConfig(StrictModel):
    lexical_top_k: int=20
    vector_top_k: int=20
    final_top_k: int=10
    @model_validator(mode='after')
    def positive(self):
        if min(self.lexical_top_k,self.vector_top_k,self.final_top_k)<1: raise ValueError('Los límites de recuperación deben ser positivos.')
        return self

class InferenceConfig(StrictModel):
    context_tokens: int=16000
    max_output_tokens: int=2048
    timeout_seconds: int=120

class ApplicationConfig(StrictModel):
    version: int=1
    database: str='data/public_grants.sqlite3'
    storage: str='data/storage'
    embedding: EmbeddingConfig
    models: ModelsConfig
    processing: ProcessingConfig
    retrieval: RetrievalConfig=Field(default_factory=RetrievalConfig)
    inference: InferenceConfig=Field(default_factory=InferenceConfig)

    @classmethod
    def load(cls,path='config/application.yaml'):
        data=yaml.safe_load(Path(path).read_text(encoding='utf-8'))
        return cls.model_validate(data)

class SourceSelection(StrictModel):
    enabled: bool=True
    selection: dict
    @model_validator(mode='after')
    def check_selection(self):
        if set(self.selection)-{'mode','identifiers'}: raise ValueError('Claves de selección no admitidas.')
        if self.selection.get('mode')!='explicit': raise ValueError("El único modo DATA-001 permitido es 'explicit'.")
        ids=self.selection.get('identifiers')
        if not isinstance(ids,list) or any(not isinstance(x,(str,int)) or not str(x).strip() for x in ids):
            raise ValueError('identifiers debe ser una lista de identificadores no vacíos.')
        if len(set(map(str,ids)))!=len(ids): raise ValueError('identifiers no puede contener duplicados.')
        return self

class CorpusManifest(StrictModel):
    version: int
    sources: dict[str,SourceSelection]
    @model_validator(mode='after')
    def check_sources(self):
        if self.version!=1: raise ValueError('Versión de manifiesto no soportada.')
        if set(self.sources)-{'sedia','bdns'}: raise ValueError('Fuentes admitidas: sedia y bdns.')
        if set(self.sources)!={'sedia','bdns'}: raise ValueError('El manifiesto debe declarar sedia y bdns.')
        return self
    @classmethod
    def load(cls,path='config/corpus.yaml'):
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding='utf-8')))
