import subprocess
import json
from pathlib import Path

from public_grants.extraction import build_prompt, load_field_catalog
from public_grants.rag.evidence import EvidenceBundle
from public_grants.llm import CodexCLIProvider, GenerationRequest, generation_preflight


def test_codex_events_flag_tool_use_and_accept_final_messages():
    events, tools = CodexCLIProvider._events(
        '{"type":"thread.started","thread_id":"t"}\n'
        '{"type":"turn.started"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"{}"}}\n'
        '{"type":"item.completed","item":{"type":"error","message":"ordinary error"}}\n'
        '{"type":"error","message":"ordinary event error"}\n'
        '{"type":"item.started","item":{"id":"i","type":"command_execution"}}\n')
    assert len(events) == 6
    assert tools == [{'event_type': 'item.started', 'item_type': 'command_execution', 'item_id': 'i'}]


def test_codex_invalid_schema_error_is_classified_as_provider_compatibility():
    raw = json.dumps({'type': 'error', 'error': {'status': 400,
        'code': 'invalid_json_schema', 'message': 'schema must specify a type'}})
    assert CodexCLIProvider._nested_error_code(raw) == 'invalid_json_schema'


def test_codex_provider_synthetic_protocol_and_usage(monkeypatch, tmp_path):
    response_path = tmp_path / 'response.json'
    def isolated(self, root, schema_path, output_path):
        return ['codex', 'exec'], {'PATH': '/usr/bin'}
    monkeypatch.setattr(CodexCLIProvider, '_isolated_command', isolated)
    def run(command, **kwargs):
        if command[-1:] == ['--version']:
            return subprocess.CompletedProcess(command, 0, 'codex-cli 0.174.0\n', '')
        # A response file is deliberately absent: the final agent_message is valid fallback.
        return subprocess.CompletedProcess(command, 0,
            '{"type":"thread.started","thread_id":"t"}\n'
            '{"type":"turn.started"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"ok\\":true}"}}\n'
            '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":20,'
            '"cache_write_input_tokens":3,"output_tokens":8,"reasoning_output_tokens":4}}\n', '')
    monkeypatch.setattr('public_grants.llm.subprocess.run', run)
    result = CodexCLIProvider().generate(GenerationRequest(model='gpt-6-luna',
        messages=[{'role':'user','content':'fixture'}], json_schema={'type':'object'}))
    assert result.error is None
    assert result.response == '{"ok":true}'
    assert result.input_tokens == 100  # cache metrics are retained separately, never added.
    assert result.cached_input_tokens == 20
    assert result.cache_write_input_tokens == 3
    assert result.output_tokens == 8
    assert result.reasoning_tokens == 4
    assert result.effective_model['cli_version'] == 'codex-cli 0.174.0'
    assert result.effective_schema == {'type': 'object', 'properties': {},
        'required': [], 'additionalProperties': False}
    assert result.effective_parameters['events'] == [
        'thread.started', 'turn.started', 'item.completed', 'turn.completed']


def test_codex_schema_transport_round_trip_preserves_dynamic_objects():
    schema = {'type': 'object', 'properties': {
        'checks': {'type': 'object', 'additionalProperties': {'type': 'string'}},
        'error': {'anyOf': [{'type': 'object', 'additionalProperties': True}, {'type': 'null'}]},
        'kind': {'const': 'fixture'}}, 'required': ['checks', 'error', 'kind'],
        'additionalProperties': False}
    transport, adaptations = CodexCLIProvider._transport_schema(schema)
    assert 'oneOf' not in str(transport)
    assert transport['properties']['kind'] == {'enum': ['fixture']}
    assert transport['properties']['checks']['type'] == 'array'
    response = '{"checks":[{"key":"value","value":"supported"}],"error":"{\\"code\\":\\"E1\\"}","kind":"fixture"}'
    restored = CodexCLIProvider._restore_transport_response(response, adaptations)
    assert __import__('json').loads(restored) == {
        'checks': {'value': 'supported'}, 'error': {'code': 'E1'}, 'kind': 'fixture'}


def test_codex_transport_restoration_preserves_null_object_and_list_subtrees():
    adaptations = [
        {'path': '$.payload.inner.value', 'change': 'flexible_json_to_text'},
        {'path': '$.items.*.payload.value', 'change': 'flexible_json_to_text'},
    ]
    response = json.dumps({'payload': None, 'items': None})
    restored = json.loads(CodexCLIProvider._restore_transport_response(response, adaptations))
    assert restored == {'payload': None, 'items': None}


def test_codex_transport_restoration_still_rejects_non_null_invalid_structures():
    adaptation = [{'path': '$.items.*.payload.value', 'change': 'flexible_json_to_text'}]
    for response in (json.dumps({'items': 'not-a-list'}), json.dumps({'items': [{}]})):
        try:
            CodexCLIProvider._restore_transport_response(response, adaptation)
        except ValueError:
            pass
        else:
            raise AssertionError('La estructura inválida no debe restaurarse silenciosamente.')


def test_codex_schema_transport_handles_catalog_flexible_nodes_and_all_fields():
    bundle = EvidenceBundle.load(Path(__file__).parents[1] /
        'reports/rag-005-close/examples/sedia-exceptions.json')
    catalog = load_field_catalog()
    for field in catalog.values():
        schema = build_prompt([field], bundle, strategy='fieldwise')['json_schema']
        transport, adaptations = CodexCLIProvider._transport_schema(schema)
        def check(node):
            if isinstance(node, dict):
                assert node, 'No deben quedar nodos de esquema vacíos en transporte'
                if 'properties' in node:
                    for child in node['properties'].values(): check(child)
                if 'items' in node: check(node['items'])
                for key in ('anyOf', 'oneOf', 'allOf'):
                    for child in node.get(key, []): check(child)
                if 'type' not in node and not any(k in node for k in ('anyOf', 'enum', '$ref')):
                    raise AssertionError(f'Nodo sin tipo explícito: {node}')
            elif isinstance(node, list):
                for child in node: check(child)
        check(transport)
    for field_id in ('eligible_countries', 'eligible_entity_types', 'entity_size_requirements'):
        original = build_prompt([catalog[field_id]], bundle, strategy='fieldwise')['json_schema']
        transport, adaptations = CodexCLIProvider._transport_schema(original)
        flexible = [item for item in adaptations if item['change'] == 'flexible_json_to_text']
        assert flexible
        assert any('.value' in item['path'] or '.items' in item['path']
            for item in flexible)
    schema = {'type': 'object', 'properties': {'flex': {}}, 'required': ['flex']}
    _, adaptations = CodexCLIProvider._transport_schema(schema)
    data = {'flex': {'$json': '"10"'}}
    restored = json.loads(CodexCLIProvider._restore_transport_response(json.dumps(data), adaptations))
    assert restored == {'flex': '10'}


def test_codex_provider_rejects_missing_schema_without_running_cli():
    result = CodexCLIProvider().generate(GenerationRequest(
        model='gpt-6-luna', messages=[{'role': 'user', 'content': 'fixture'}]))
    assert result.error['type'] == 'schema_required'


def test_shared_preflight_counts_prompt_and_reserved_generation_tokens():
    result = generation_preflight(GenerationRequest(model='gpt-6-luna',
        messages=[{'role': 'user', 'content': 'evidence'}], json_schema={'type': 'object'},
        context_window=8192, max_tokens=1024))
    assert result['fits'] is True
    assert result['generation_reserved_tokens'] == 1024
    assert result['schema_tokens_estimated_separately'] > 0
