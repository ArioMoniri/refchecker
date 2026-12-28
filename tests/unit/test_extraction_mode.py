"""The LLM-only extraction mode means the same on every path."""

import asyncio

import pytest

from backend.refchecker_wrapper import ProgressRefChecker
from refchecker.core.bulk_pipeline import BulkLLMExtractionBatcher, parse_references_bulk
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.llm.base import create_llm_provider
from tests.llm_standin import StandIn

BIB = '@article{roe2020,\n  author = {Roe, Jane and Doe, John},\n  title = {Example study of nothing},\n  journal = {Example Journal},\n  year = {2020}\n}\n'
BBL = ('\\begin{thebibliography}{1}\n\\bibitem{roe2020} Jane Roe and John Doe. \\newblock Example study of nothing. '
       '\\newblock {\\em Example Journal}, 2020.\n\\end{thebibliography}\n')


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv('NO_PROXY', '127.0.0.1')
    standin = StandIn()
    yield standin
    standin.close()


def llm(server):
    return create_llm_provider('openai', {'model': 'example-model', 'api_key': 'sk-test-NotARealKey42', 'endpoint': f'{server.url}/v1'})


def read(path, text, server):
    """Number of references each path reads from *text*."""
    provider = llm(server)
    if path == 'webui':
        checker = ProgressRefChecker(llm_provider=None, use_llm=False)
        checker.llm = provider
        return len(asyncio.run(checker._extract_references_from_bibtex(text))[0])
    from backend.refchecker_wrapper import _make_cli_checker
    checker = _make_cli_checker(provider)
    assert isinstance(checker, ArxivReferenceChecker)
    if path == 'bulk':
        return len(parse_references_bulk(checker, text, BulkLLMExtractionBatcher()))
    return len(checker.extract_references_llm_only(text) or checker.parse_references(text))


@pytest.mark.parametrize('path', ['cli', 'bulk', 'webui'])
@pytest.mark.parametrize('text', [BIB, BBL], ids=['bib', 'bbl'])
def test_llm_only_asks_the_model_once(path, text, server, monkeypatch):
    monkeypatch.setenv('REFCHECKER_EXTRACTION_MODE', 'llm-only')
    assert read(path, text, server) == 2       # the stand-in always answers with two
    assert len(server.calls) == 1


@pytest.mark.parametrize('path', ['cli', 'bulk', 'webui'])
def test_bibtex_is_parsed_without_a_model_by_default(path, server, monkeypatch):
    monkeypatch.setenv('REFCHECKER_EXTRACTION_MODE', 'cascade')
    assert read(path, BIB, server) == 1
    assert server.calls == []


def test_a_failing_model_falls_back_to_the_parser(server, monkeypatch):
    monkeypatch.setenv('REFCHECKER_EXTRACTION_MODE', 'llm-only')
    server.mode = '401'
    assert read('webui', BIB, server) == 1


def test_only_the_chosen_model_judges_a_reference(monkeypatch):
    """No second search by a default model of whichever provider has a key in the environment."""
    for name in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GOOGLE_API_KEY'):
        monkeypatch.setenv(name, 'sk-test-NotARealKey42')
    checker = ArxivReferenceChecker(llm_config={'provider': 'vllm', 'model': 'm', 'hallucination_provider': 'openai',
                                                'hallucination_model': 'example-model', 'skip_initialization': True, 'disabled': False})
    assert checker.report_builder.llm_verifier.model == 'example-model'
    assert checker.report_builder.web_searcher is None
