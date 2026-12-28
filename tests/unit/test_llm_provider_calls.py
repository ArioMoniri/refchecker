"""Every provider against a local stand-in server, through the real SDKs.

What is checked is the request that leaves the program (endpoint, model, key,
parameters) and what the user is told when the provider fails.
"""

import logging
import re
from types import SimpleNamespace

import pytest

from refchecker.llm import model_compat
from refchecker.llm.base import ReferenceExtractor, create_llm_provider
from refchecker.llm.clients import azure_resource, clean_endpoint, vllm_base_url, vllm_root
from refchecker.llm.errors import classify, redact_secrets
from refchecker.llm.hallucination_verifier import LLMHallucinationVerifier
from tests.llm_standin import StandIn, default_reply

KEY = 'sk-test-Zq81hhNotARealKey42'
BIBLIOGRAPHY = ('[1] Roe J, Doe J. Example study of nothing. Example Journal. 2020.\n'
                '[2] Example Collaboration, et al. The second example study. Journal of Examples. 2021.')
ENTRY = {'ref_title': 'Example study of nothing', 'ref_authors_cited': 'Roe J', 'ref_year_cited': 2020,
         'original_reference': {'venue': 'Example Journal'}, 'error_type': 'unverified', 'error_details': 'not found'}
PROVIDERS = ('openai', 'anthropic', 'google', 'azure', 'vllm')
PATHS = {'openai': '/v1/chat/completions', 'anthropic': '/v1/messages',
         'google': '/v1/models/example-model:generateContent',
         'azure': '/openai/deployments/example-model/chat/completions', 'vllm': '/v1/chat/completions'}


@pytest.fixture
def server(monkeypatch):
    for name in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GOOGLE_API_KEY', 'AZURE_OPENAI_API_KEY', 'OPENAI_CHAT_ENDPOINT',
                 'AZURE_OPENAI_ENDPOINT', 'AZURE_OPENAI_API_VERSION'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('NO_PROXY', '127.0.0.1')
    model_compat.reset_learned_params()
    standin = StandIn()
    monkeypatch.setenv('ANTHROPIC_BASE_URL', standin.url)
    monkeypatch.setenv('GOOGLE_GEMINI_BASE_URL', standin.url)
    monkeypatch.setattr('refchecker.llm.google_retry.time.sleep', lambda _s: None)
    yield standin
    standin.close()
    model_compat.reset_learned_params()


def route(call):
    # google-genai moved from v1beta to v1; either is right.
    return call['path'].split('?')[0].replace('/v1beta/', '/v1/')


def endpoint_for(name, server):
    return {'openai': f'{server.url}/v1', 'azure': server.url, 'vllm': server.url}.get(name)


def make(name, server, **config):
    return create_llm_provider(name, {'model': 'example-model', 'api_key': KEY, 'endpoint': endpoint_for(name, server), **config})


@pytest.mark.parametrize('name', PROVIDERS)
def test_extraction_goes_to_the_chosen_endpoint_model_and_key(name, server):
    extractor = ReferenceExtractor(make(name, server))
    references = extractor.extract_references(BIBLIOGRAPHY)
    assert len(references) == 2 and references[1].startswith('Example Collaboration*')
    [call] = server.calls
    assert route(call) == PATHS[name]
    assert call['model'] == 'example-model' and call['key'] == KEY
    assert extractor.problems == []


@pytest.mark.parametrize('name', PROVIDERS)
@pytest.mark.parametrize('mode, kind, requests', [('401', 'auth', 1), ('404', 'model_not_found', 1), ('quota', 'quota', None)])
def test_an_error_that_will_not_go_away_is_explained_without_the_key(name, mode, kind, requests, server, caplog):
    server.mode = mode
    provider = make(name, server)
    with caplog.at_level(logging.DEBUG, logger='refchecker'):
        with pytest.raises(Exception) as raised:
            provider.extract_references(BIBLIOGRAPHY)
        extractor = ReferenceExtractor(provider)
        sent = len(server.calls)
        assert extractor.extract_references(BIBLIOGRAPHY) == []
    assert classify(raised.value).kind == kind
    assert extractor.problems == [classify(raised.value).message]
    if requests:
        assert sent == requests
    assert KEY not in caplog.text and KEY not in classify(raised.value).message


@pytest.mark.parametrize('name', PROVIDERS)
@pytest.mark.parametrize('mode', ['429', '500'])
def test_a_passing_error_is_retried(name, mode, server):
    server.mode, server.fail_times = mode, 1
    assert len(make(name, server).extract_references(BIBLIOGRAPHY)) == 2
    assert len(server.calls) == 2


@pytest.mark.parametrize('name', PROVIDERS)
def test_a_cut_off_answer_is_asked_again_in_parts_or_reported(name, server):
    text = '\n'.join(f'[{n}] Roe J. Example study number {n} of nothing at all. Example Journal. 2020.' for n in range(1, 41))

    def one_line_each(system, user):
        return '\n'.join(f'J Roe#Example study number {n} of nothing at all#Example Journal#2020' for n in re.findall(r'^\[(\d+)\]', user, re.M))

    server.reply = one_line_each
    server.mode, server.fail_times = 'truncated', 1
    extractor = ReferenceExtractor(make(name, server))
    assert len(extractor.extract_references(text)) == 40
    assert extractor.problems == []
    server.mode, server.fail_times = 'truncated', None
    assert len(extractor.extract_references(text)) < 40
    assert any('cut off' in problem for problem in extractor.problems)


def test_a_failed_part_of_a_long_list_is_reported(server):
    text = '\n'.join(f'[{n}] Roe J. Example study number {n} of nothing at all. Example Journal. 2020.' for n in range(1, 401))
    server.reply = lambda _s, user: '\n'.join(
        f'J Roe#Example study number {n} of nothing at all#Example Journal#2020' for n in re.findall(r'^\[(\d+)\]', user, re.M))
    server.mode, server.fail_times = '404', 0
    extractor = ReferenceExtractor(make('openai', server))
    whole = extractor.extract_references(text)
    assert len(whole) == 400 and extractor.problems == []
    parts = len(server.calls)
    assert parts > 2
    # One part fails with an error that later parts do not have.
    provider, real, failed = extractor.llm_provider, extractor.llm_provider._call_llm, []

    def flaky(prompt):
        if '[1] Roe' in prompt:
            failed.append(1)
            raise TimeoutError('timed out')
        return real(prompt)

    provider._call_llm = flaky
    assert 0 < len(extractor.extract_references(text)) < 400
    assert failed and extractor.problems == [f'1 of {parts} parts of the reference list could not be read. The provider did not answer in time.']


def test_an_unreachable_server_is_named_as_such():
    provider = create_llm_provider('openai', {'model': 'example-model', 'api_key': KEY, 'endpoint': 'http://127.0.0.1:9/v1'})
    extractor = ReferenceExtractor(provider)
    assert extractor.extract_references(BIBLIOGRAPHY) == []
    assert 'could not be reached' in extractor.problems[0]


def test_reasoning_models_get_room_for_their_reasoning(server):
    make('openai', server, model='gpt-6-luna').extract_references(BIBLIOGRAPHY)
    make('anthropic', server, model='claude-opus-5-6').extract_references(BIBLIOGRAPHY)
    make('google', server, model='gemini-3.6-flash').extract_references(BIBLIOGRAPHY)
    openai, anthropic, google = (call['body'] for call in server.calls)
    assert openai['max_completion_tokens'] >= 25000 and 'temperature' not in openai and 'max_tokens' not in openai
    assert anthropic['max_tokens'] >= 16000 and 'temperature' not in anthropic
    assert google['generationConfig']['maxOutputTokens'] >= 16000


def test_a_rejected_parameter_is_left_out_once_and_remembered(server):
    server.rejected_params = ('temperature',)
    provider = make('openai', server)
    provider.extract_references(BIBLIOGRAPHY)
    provider.extract_references(BIBLIOGRAPHY)
    assert ['temperature' in call['body'] for call in server.calls] == [True, False, False]


# --- endpoints as people paste them ------------------------------------------

@pytest.mark.parametrize('suffix', ['', '/', '/v1', '/v1/', '/v1/chat/completions'])
def test_a_local_server_works_with_or_without_v1(suffix, server):
    provider = create_llm_provider('vllm', {'model': 'example-model', 'endpoint': server.url + suffix})
    assert provider.is_available()
    assert len(provider.extract_references(BIBLIOGRAPHY)) == 2
    assert server.calls[0]['path'] == '/v1/chat/completions'


def test_endpoint_spellings():
    portal = 'https://name.openai.azure.com/openai/deployments/x/chat/completions?api-version=2024-10-21'
    assert azure_resource(portal) == azure_resource('https://name.openai.azure.com/openai/v1/') == 'https://name.openai.azure.com'
    assert clean_endpoint('https://api.example/v1/chat/completions') == 'https://api.example/v1'
    assert vllm_root('http://localhost:8000/v1/') == 'http://localhost:8000' and vllm_base_url('http://localhost:8000') == 'http://localhost:8000/v1'


def test_azure_v1_endpoint_is_used_as_given(server):
    provider = make('azure', server, endpoint=f'{server.url}/openai/v1/')
    assert len(provider.extract_references(BIBLIOGRAPHY)) == 2
    assert server.calls[0]['path'] == '/openai/v1/chat/completions'


# --- hallucination check -----------------------------------------------------

@pytest.mark.parametrize('name, path, tool', [
    ('anthropic', '/v1/messages', 'web_search_20250305'),
    ('azure', '/openai/v1/responses', 'web_search'),
    ('google', PATHS['google'], None),
])
def test_the_hallucination_check_searches_the_web(name, path, tool, server):
    verifier = LLMHallucinationVerifier(provider=name, api_key=KEY, endpoint=endpoint_for(name, server), model='example-model')
    result = verifier.assess(ENTRY)
    assert result['verdict'] == 'UNCERTAIN' and 'failed' not in result['explanation']
    [call] = server.calls
    assert route(call) == path and call['key'] == KEY and call['model'] == 'example-model'
    if tool:
        assert call['body']['tools'][0]['type'] == tool
    else:
        assert 'googleSearch' in str(call['body']['tools'])


def test_openai_uses_the_current_search_tool(server, monkeypatch):
    monkeypatch.setenv('OPENAI_BASE_URL', f'{server.url}/v1')
    LLMHallucinationVerifier(provider='openai', api_key=KEY, model='gpt-6-luna').assess(ENTRY)
    assert server.calls[0]['path'] == '/v1/responses' and server.calls[0]['body']['tools'] == [{'type': 'web_search'}]


def test_azure_without_the_responses_api_answers_without_search(server):
    server.missing = '/responses$'
    server.reply = lambda system, _user: 'EXPLANATION: Not in any database.\nVERDICT: LIKELY' if 'NO WEB SEARCH' in system else default_reply(system, _user)
    verifier = LLMHallucinationVerifier(provider='azure', api_key=KEY, endpoint=server.url, model='example-model')
    result = verifier.assess(ENTRY)
    # A model that cannot search must not turn "not found" into "fabricated".
    assert result['verdict'] == 'UNCERTAIN' and 'no web search' in result['explanation']
    assert server.calls[-1]['path'].split('?')[0] == PATHS['azure']
    verifier.assess(ENTRY)
    assert sum(call['path'].endswith('/responses') for call in server.calls) == 1


@pytest.mark.parametrize('name', ['anthropic', 'azure', 'google'])
@pytest.mark.parametrize('mode, words', [('401', 'did not accept the API key'), ('quota', 'quota or credit')])
def test_a_failed_check_says_why_and_does_not_ask_again(name, mode, words, server, caplog):
    server.mode = mode
    verifier = LLMHallucinationVerifier(provider=name, api_key=KEY, endpoint=endpoint_for(name, server), model='example-model')
    with caplog.at_level(logging.DEBUG, logger='refchecker'):
        result = verifier.assess(ENTRY)
    assert result['verdict'] == 'UNCERTAIN' and words in result['explanation']
    assert KEY not in caplog.text + str(result)
    assert len({call['path'] for call in server.calls}) == 1


def _likely(blocks):
    text = 'EXPLANATION: No such paper.\nLINK: NONE\nVERDICT: LIKELY'
    return SimpleNamespace(
        content=[*blocks, SimpleNamespace(type='text', text=text, citations=None)],                             # Anthropic
        output=[*blocks, SimpleNamespace(type='message', content=[SimpleNamespace(text=text, annotations=[])])])     # OpenAI


@pytest.mark.parametrize('name, blocks, verdict', [
    ('anthropic', [], 'UNCERTAIN'),
    ('anthropic', [SimpleNamespace(type='web_search_tool_result', content=SimpleNamespace(error_code='unavailable'))], 'UNCERTAIN'),
    ('anthropic', [SimpleNamespace(type='web_search_tool_result', content=[])], 'LIKELY'),
    ('openai', [], 'UNCERTAIN'), ('openai', [SimpleNamespace(type='web_search_call', status='failed')], 'UNCERTAIN'),
    ('openai', [SimpleNamespace(type='web_search_call', status='completed')], 'LIKELY'),
])
@pytest.mark.parametrize('entry', [ENTRY, {**ENTRY, 'error_type': 'multiple', '_original_errors': [
    {'error_type': 'unverified'}, {'error_type': 'doi', 'error_details': 'DOI is not registered'}]}])
def test_a_model_that_did_not_use_its_search_cannot_accuse(name, blocks, verdict, entry, monkeypatch):
    """Offering the search tool is not a search: the model may skip it, or the search may fail."""
    verifier = LLMHallucinationVerifier(provider=name, api_key=KEY, model='example-model')
    answer = _likely(blocks)
    if name == 'anthropic':
        monkeypatch.setattr('refchecker.llm.providers.anthropic_message', lambda *_a, **_k: answer)
    else:
        client = SimpleNamespace(responses=SimpleNamespace(create=lambda **_k: answer))
        client.with_options = lambda **_k: client
        verifier.client = verifier._responses_client = client
    assert verifier.assess(entry)['verdict'] == verdict


@pytest.mark.parametrize('queries, verdict', [(None, 'UNCERTAIN'), (['"Example study of nothing"'], 'LIKELY')])
def test_gemini_must_have_searched_before_it_accuses(queries, verdict, monkeypatch):
    verifier = LLMHallucinationVerifier(provider='google', api_key=KEY, model='example-model')
    answer = SimpleNamespace(text='EXPLANATION: No such paper.\nVERDICT: LIKELY', candidates=[SimpleNamespace(
        grounding_metadata=SimpleNamespace(grounding_chunks=None, search_entry_point=None, web_search_queries=queries), content=None)])
    monkeypatch.setattr(verifier, '_google_generate_content_with_retry', lambda **_k: answer)
    monkeypatch.setattr('refchecker.llm.hallucination_verifier.extract_google_response_text', lambda response: response.text)
    assert verifier.assess(ENTRY)['verdict'] == verdict


def test_an_author_conflict_is_evidence_without_a_search():
    downgrade = LLMHallucinationVerifier._downgrade_unsearched_likely
    entry = {'error_type': 'multiple', '_original_errors': [{'error_type': 'unverified'}], 'ref_authors_correct': 'Ben Doe'}
    assert downgrade('LIKELY', '', entry)[0] == 'LIKELY'


# --- redaction ---------------------------------------------------------------

@pytest.mark.parametrize('text', [
    'Incorrect API key provided: sk-proj-abcdefghijkl1234', 'Authorization: Bearer abcdef1234567890', '{"api_key": "0123456789abcdef"}',
    'GET https://x.example/v1beta/models?key=AIzaSyExample1234567&x=1', "x-api-key: 0123456789abcdef", 'api-key=0123456789abcdef'])
def test_anything_that_looks_like_a_key_is_removed(text):
    cleaned = redact_secrets(text)
    assert '[key removed]' in cleaned
    assert not re.search(r'abcdefghijkl1234|abcdef1234567890|0123456789abcdef|AIzaSyExample', cleaned)


def test_a_given_key_is_removed_whatever_it_looks_like():
    assert redact_secrets('failed for plainword', 'plainword') == 'failed for [key removed]'
    assert redact_secrets('Incorrect API key provided: sk-example0123') == 'Incorrect API key provided: [key removed]'
    assert redact_secrets('The model example-model does not exist') == 'The model example-model does not exist'


def test_vllm_server_with_a_key_and_without_the_model(server):
    config = {'model': 'example-model', 'endpoint': server.url, 'api_key': KEY}
    assert create_llm_provider('vllm', config).is_available()
    assert [call['key'] for call in server.requests if '/models' in call['path']] == [KEY]
    assert not create_llm_provider('vllm', {**config, 'model': 'not-served'}).is_available()
