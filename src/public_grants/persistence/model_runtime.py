"""Selección explícita de proveedores y trazabilidad conforme a application.yaml."""
from __future__ import annotations

from datetime import datetime, timezone
import json, time, uuid
import httpx

from ..llm import CodexCLIProvider, GenerationRequest, OllamaProvider
from .models import ModelConfiguration, ModelInference


class OperationalModelService:
    ROLE_TO_CONFIG={'classification':'classification','orchestration':'orchestration','investigation':'investigation',
        'verification':'verification','compliance':'compliance'}
    def __init__(self,config,sessions,*,ollama_factory=OllamaProvider,codex_factory=CodexCLIProvider):
        self.config=config;self.sessions=sessions;self.ollama_factory=ollama_factory;self.codex_factory=codex_factory
    def select(self,role):
        if role not in self.ROLE_TO_CONFIG:raise ValueError(f'Rol de modelo desconocido: {role}')
        purpose=self.ROLE_TO_CONFIG[role];model=getattr(self.config.models,purpose)
        limits=self.config.inference.per_role.get(role,{})
        spec={'role':role,'context_tokens':limits.get('context_tokens',self.config.inference.context_tokens),
            'max_output_tokens':limits.get('max_output_tokens',self.config.inference.max_output_tokens),
            'timeout_seconds':self.config.inference.timeout_seconds}
        fingerprint=json.dumps(spec,sort_keys=True,separators=(',',':'))
        config_id=f'{role}-{__import__("hashlib").sha256((model+fingerprint).encode()).hexdigest()[:24]}'
        with self.sessions.begin() as s:
            row=s.get(ModelConfiguration,config_id)
            if row is None:
                # La selección viene del rol explícito de application.yaml, no de la creación más reciente.
                row=ModelConfiguration(id=config_id,purpose=role,model=model,config=spec,
                    prompt_version=None,contract_version=None,active=True);s.add(row)
            for other in s.query(ModelConfiguration).filter(ModelConfiguration.purpose==role,ModelConfiguration.active.is_(True)).all():
                if other.id!=config_id:other.active=False
        return {'id':config_id,'purpose':role,'model':model,'limits':spec}
    def provider(self,role):
        selected=self.select(role);name=selected['model']
        provider=self.codex_factory(model=name) if name.startswith('gpt-') or name=='luna' else self.ollama_factory()
        return provider,selected
    def prepare(self,role):
        """Carga un modelo Ollama local y verifica VRAM/contexto antes de usarlo."""
        provider,selected=self.provider(role);name=selected['model'];limits=selected['limits']
        if not isinstance(provider,OllamaProvider):return {'provider':type(provider).__name__,'model':name,'prepared':True}
        known=provider.list_models()
        if not any(x.get('name')==name or x.get('model')==name for x in known):
            raise RuntimeError(f'El modelo {name} no está instalado localmente; no se descargará automáticamente.')
        provider.unload_other_models(name)
        status=provider._loaded_model_status(name)
        if not status or status.get('processor')!='100% GPU' or status.get('context_length')!=limits['context_tokens']:
            if status:provider.unload(name)
            response=httpx.post(f'{provider.base_url}/api/generate',json={'model':name,'prompt':'','stream':False,
                'keep_alive':'5m','options':{'num_predict':0,'num_ctx':limits['context_tokens']}},timeout=limits['timeout_seconds'])
            response.raise_for_status()
            status=provider._loaded_model_status(name)
        if not status or status.get('processor')!='100% GPU':
            raise RuntimeError(f'Ollama no confirma GPU íntegra para {name}; no se iniciará la inferencia: {status!r}.')
        if status.get('context_length')!=limits['context_tokens']:
            raise RuntimeError(f'Ollama confirma contexto {status.get("context_length")}, requerido {limits["context_tokens"]}.')
        return status
    def role_provider(self,role,*,conversation_id=None,turn_id=None):
        runtime=self;provider,selected=self.provider(role)
        class BoundProvider:
            model=selected['model']
            model_identity={'model':selected['model']}
            model_service_traced=True
            def generate(self,request):
                return runtime.generate(role,request,conversation_id=conversation_id,turn_id=turn_id,
                    prompt_version=request.prompt_id,contract_version=request.prompt_id)
        return BoundProvider(),selected
    def generate(self,role,request,*,conversation_id=None,turn_id=None,prompt_version=None,contract_version=None):
        provider,selected=self.provider(role);limits=selected['limits'];model=selected['model']
        self.prepare(role)
        if request.model!=model:raise ValueError(f'El modelo solicitado {request.model} no coincide con {role} configurado ({model}).')
        context=limits['context_tokens'];output=min(request.max_tokens or limits['max_output_tokens'],limits['max_output_tokens'])
        if context<=output:raise ValueError('La reserva de salida debe ser inferior al contexto activo.')
        bounded=GenerationRequest(model=model,messages=request.messages,json_schema=request.json_schema,
            parameters=request.parameters,prompt_id=request.prompt_id,timeout_seconds=limits['timeout_seconds'],
            context_window=context,seed=request.seed,max_tokens=output)
        started=time.perf_counter()
        try:
            result=provider.generate(bounded);status='failed' if result.error else 'complete';error=result.error
        except Exception as exc:
            result=None;status='failed';error={'type':type(exc).__name__,'message':str(exc)}
        latency=(time.perf_counter()-started)*1000
        effective=result.effective_model if result else {}
        if isinstance(effective,dict):effective=effective.get('name') or effective.get('model')
        with self.sessions.begin() as s:
            s.add(ModelInference(id=str(uuid.uuid4()),conversation_id=conversation_id,turn_id=turn_id,
                configuration_id=selected['id'],requested_model=model,effective_model=effective,
                tokens_input=result.input_tokens if result else None,tokens_output=result.output_tokens if result else None,
                latency_ms=result.total_ms if result else latency,status=status,
                error=json.dumps(error,ensure_ascii=False) if error else None,attempts=[{'prompt_version':prompt_version,
                    'contract_version':contract_version,'prompt_id':request.prompt_id,'selected_context':context,
                    'selected_output':output,'provider':type(provider).__name__}]))
        if result is None:
            from ..llm import GenerationResult
            return GenerationResult(response='',provider=type(provider).__name__,requested_model=model,error=error,total_ms=latency)
        return result
