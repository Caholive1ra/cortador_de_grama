"""Etapa 2: contratos simulados; nunca mede disponibilidade/latencia do provedor.

Executar da raiz: .venv/Scripts/python.exe docs/auditoria/test_model_contracts.py
Saida: evidencias_modelos_mock.json. Nenhum prompt real ou segredo e registrado.
"""
import hashlib
import io
import json
import socket
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
import editorial_ai as ai

GOOD = '{"discard":[],"review":[]}'
models = [("gemini", m) for m in dict.fromkeys(ai.GEMINI_AUDIO_MODELS + ai.GEMINI_TEXT_MODELS + ai.GEMINI_OPENING_MODELS)]
models += [("gemma", ai.GEMMA_MODEL)] + [("nvidia", m) for m in ai.NVIDIA_MODELS]
models += [("nvidia", "mistralai/mistral-large-4-1t-a52b"), ("ollama", ai.OLLAMA_MODEL)]
records, checks = [], []


def blocked(*args, **kwargs):
    raise AssertionError('Rede real proibida nesta auditoria')


def run_case(provider, model, case):
    content = {'valid': GOOD, 'truncated': GOOD, 'missing_finish': GOOD,
               'invalid_json': '{', 'invalid_editorial': '{"discard":[{"i":999,"reason":"erro"}]}',
               'empty_final': ''}.get(case, GOOD)
    finish = None if case == 'missing_finish' else ('length' if case == 'truncated' else 'stop')
    google_finish = None if finish is None else ('MAX_TOKENS' if finish == 'length' else 'STOP')
    calls, sleeps = [], []
    endpoint = (f'{ai.GEMINI_URL}/{model}:generateContent' if provider in ('gemini', 'gemma')
                else f'{ai.NVIDIA_BASE_URL}/chat/completions' if provider == 'nvidia'
                else f'{ai.OLLAMA_URL}/api/generate')

    def response(*args, **kwargs):
        calls.append({'timeout': kwargs.get('timeout'), 'payload': args[2]})
        if case in ('503', '410'):
            raise HTTPError('https://mock.invalid', int(case), 'mock', {}, io.BytesIO(b'{}'))
        if case == 'timeout':
            raise TimeoutError('simulated timeout')
        if provider in ('gemini', 'gemma'):
            return {'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 5,
                    'thoughtsTokenCount': 3, 'totalTokenCount': 18},
                    'candidates': [{'finishReason': google_finish, 'content': {'parts': [{'text': content}]}}]}
        if provider == 'nvidia':
            return {'usage': {'prompt_tokens': 10, 'completion_tokens': 8, 'total_tokens': 18,
                             'completion_tokens_details': {'reasoning_tokens': 3}},
                    'choices': [{'finish_reason': finish, 'message': {'content': content}}]}
        return {'response': content, 'done': case != 'truncated', 'done_reason': finish,
                'prompt_eval_count': 10, 'eval_count': 5}

    error, accepted, editorial_valid = None, False, False
    with ExitStack() as stack:
        for name, value in [('GEMINI_API_KEY', 'mock'), ('NVIDIA_API_KEY', 'mock'),
                            ('NVIDIA_MODELS', (model,)), ('GEMMA_MODEL', model),
                            ('MODELOS_EM_COOLDOWN_ATE', {})]:
            stack.enter_context(patch.object(ai, name, value))
        stack.enter_context(patch.object(ai, '_request_url', side_effect=response))
        stack.enter_context(patch.object(ai, '_request', side_effect=response))
        stack.enter_context(patch.object(ai.time, 'sleep', side_effect=sleeps.append))
        started = time.perf_counter()
        try:
            with ai.limitar_chamadas_remotas(True, limite=10):
                if provider == 'gemini':
                    result = ai._gemini_request('Sonda sintetica', modelos=(model,))
                elif provider == 'gemma':
                    result = ai._gemma_request('Sonda sintetica')
                elif provider == 'nvidia':
                    result = ai._nvidia_request('Sonda sintetica')
                else:
                    result = ai.solicitar_json_ollama_local('Sonda sintetica')
            accepted = True
            ai._validar_indices_resposta(json.loads(result), {0, 1})
            editorial_valid = True
        except Exception as exc:
            error = type(exc).__name__ + ': ' + str(exc)[:400]
        elapsed = round((time.perf_counter() - started) * 1000, 3)
    try:
        json.loads(content)
        json_valid = True
    except ValueError:
        json_valid = False
    transport_failed = case in ('503', '410', 'timeout')
    expected = case in ('valid', 'invalid_editorial', 'missing_finish') or (provider == 'ollama' and case == 'truncated')
    assert accepted == expected, (provider, model, case, error)
    assert editorial_valid == (expected and case != 'invalid_editorial')
    records.append({'model': model, 'provider': provider, 'endpoint': endpoint, 'case': case,
                    'historical_only': 'mistral' in model, 'http_status_mock': None if case == 'timeout' else int(case) if case in ('503', '410') else 200,
                    'local_execution_ms': elapsed, 'provider_latency_ms': None,
                    'tokens_mock': None if transport_failed else {'input': 10, 'output': 5 if provider != 'nvidia' else 8,
                                      'reasoning': None if provider == 'ollama' else 3, 'total': 15 if provider == 'ollama' else 18},
                    'finish_reason_mock': None if transport_failed else google_finish if provider in ('gemini', 'gemma') else finish,
                    'json_valid': None if transport_failed else json_valid, 'editorial_schema_valid': editorial_valid,
                    'adapter_accepted': accepted, 'failure': error, 'attempts': len(calls),
                    'configured_timeouts': [c['timeout'] for c in calls], 'backoff_seconds_simulated': sleeps})


def check_gaps():
    response = SimpleNamespace(parsed={'discard': [], 'review': []}, text='',
                               candidates=[SimpleNamespace(finish_reason='MAX_TOKENS')])
    assert json.loads(ai._extrair_json_da_resposta_gemini(response)) == {'discard': [], 'review': []}
    checks.append('Gemini SDK aceita parsed mesmo com MAX_TOKENS: lacuna reproduzida')
    for provider, model in [('nvidia', ai.NVIDIA_MODELS[0]), ('gemma', ai.GEMMA_MODEL)]:
        with patch.object(ai, 'MODELOS_EM_COOLDOWN_ATE', {model: time.monotonic() + 600}), \
             patch.object(ai, 'GEMINI_API_KEY', 'mock'), patch.object(ai, 'NVIDIA_API_KEY', 'mock'), \
             patch.object(ai, 'NVIDIA_MODELS', (model,)), \
             patch.object(ai, '_request_url', side_effect=ValueError('sentinel')) as request:
            try:
                (ai._nvidia_request if provider == 'nvidia' else ai._gemma_request)('mock')
            except Exception:
                pass
            assert request.call_count == 1
        checks.append(provider + ': cooldown registrado nao impede nova chamada')
    with patch.object(ai, 'GEMINI_API_KEY', 'mock'), patch.object(ai, '_request_url') as request:
        result = ai.diagnosticar_provedor_editorial('gemini', executar=True)
        assert result['executed'] and not result['allowed_model'] and request.call_count == 0
        checks.append('Sonda Gemini padrao declara executed=True sem executar: modelo de audio fora da allowlist textual')
    with patch.object(ai.time, 'sleep'), ai.limitar_chamadas_remotas(True, limite=1):
        try:
            ai._com_retry_remoto(lambda: (_ for _ in ()).throw(TimeoutError('mock')), 'mock')
        except ai.RemoteCallLimitError:
            checks.append('Retry consome reserva global: fallback sem chamada disponivel')
        else:
            raise AssertionError('Orcamento deveria impedir a segunda chamada')
    with patch.object(ai, '_lotes_textuais_completos', return_value=[[{'i': 0}], [{'i': 1}]]), \
         patch.object(ai, '_transcricao_editorial', return_value='[]'), \
         patch.object(ai, 'solicitar_json_textual', side_effect=[GOOD, ai.GemmaReviewError('late failure')]), \
         patch.object(ai, '_decisao_de_resposta_editorial', return_value=ai.EditorialDecision({0}, {0: 'erro'})):
        decision = ai._decidir_cortes_textuais_completos([], 'gemma')
        assert decision.discard_indexes == set() and ai.ULTIMO_DIAGNOSTICO['status'] == 'failed'
        assert len(ai.ULTIMO_DIAGNOSTICO['batches']) == 1
        checks.append('Falha no segundo lote elimina decisao retornada do primeiro lote aprovado')
    import learning_agent as learning
    body = {'choices': [{'finish_reason': 'length', 'message': {'tool_calls': [{'function': {
        'name': learning.PROPOSAL_TOOL_NAME, 'arguments': '{"synthetic":true}'}}]}}],
        'usage': {'prompt_tokens': 10, 'completion_tokens': 8, 'total_tokens': 18}}
    response = SimpleNamespace(is_error=False, raise_for_status=lambda: None, json=lambda: body)
    with patch.dict('os.environ', {'NVIDIA_LEARNING_API_KEY': 'mock'}):
        started = time.perf_counter()
        payload, telemetry = learning.ask_nemotron('mock', request=lambda *a, **k: response)
        assert payload == {'synthetic': True}
        checks.append('Learning aceita arguments JSON com finish_reason=length; schema posterior continua separado')
        records.append({'model': learning.NEMOTRON_MODEL, 'provider': 'nvidia_learning',
                        'endpoint': 'https://integrate.api.nvidia.com/v1/chat/completions',
                        'case': 'truncated_tool_arguments', 'http_status_mock': 200,
                        'local_execution_ms': round((time.perf_counter()-started)*1000, 3),
                        'provider_latency_ms': None, 'tokens_mock': telemetry['usage'],
                        'finish_reason_mock': 'length', 'json_valid': True,
                        'editorial_schema_valid': None, 'adapter_accepted': True,
                        'failure': 'finish_reason ignorado; nao executa validacao de proposta neste caso'})


if __name__ == '__main__':
    with patch.object(socket.socket, 'connect', blocked), patch.object(socket, 'create_connection', blocked):
        for provider, model in models:
            for case in ('valid', 'truncated', 'missing_finish', 'invalid_json', 'invalid_editorial', 'empty_final', '503', '410', 'timeout'):
                run_case(provider, model, case)
        check_gaps()
    files = ['backend/editorial_ai.py', 'backend/learning_agent.py', 'backend/quality_audit.py',
             'backend/lettering_ai.py', 'backend/mba_direction.py', 'backend/main.py']
    output = {'scope': 'SIMULATED CONTRACTS ONLY; no provider connectivity or billing measured',
              'source_sha256': {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in files},
              'records': records, 'gap_checks': checks}
    Path(__file__).with_name('evidencias_modelos_mock.json').write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'{len(records)} contratos simulados e {len(checks)} verificacoes de lacunas aprovados')
