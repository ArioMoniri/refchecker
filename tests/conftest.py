"""
pytest configuration and shared fixtures for RefChecker tests.
"""

import pytest
import tempfile
import os
import sys
import threading
from pathlib import Path
from unittest.mock import Mock, MagicMock

# Add src to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

# Tests that call the CLI entry points / start the backend would otherwise
# install the crash hooks process-wide and write crash reports into the real
# ~/.cache/refchecker. Crash-report tests opt back in with monkeypatch.delenv
# and a temporary REFCHECKER_CRASH_DIR.
os.environ.setdefault("REFCHECKER_NO_CRASH_REPORTS", "1")

# The backend opens its database when it is imported. Without this the suite
# would read and write the history and cache of whoever runs it.
if "REFCHECKER_DATA_DIR" not in os.environ:
    _data_dir = tempfile.TemporaryDirectory(prefix="refchecker-tests-")
    os.environ["REFCHECKER_DATA_DIR"] = _data_dir.name


@pytest.fixture(autouse=True)
def no_pause_before_asking_again(monkeypatch):
    """A refused paper is asked for again at the end of a bulk run; tests do not wait for it."""
    from refchecker.core import bulk_pipeline
    monkeypatch.setattr(bulk_pipeline, 'ASK_AGAIN_SECONDS', 0.0)


def pytest_addoption(parser):
    """Register opt-in flags for live network and LLM test paths."""
    parser.addoption(
        "--run-network",
        action="store_true",
        default=False,
        help="run tests that make live network calls",
    )
    parser.addoption(
        "--run-llm",
        action="store_true",
        default=False,
        help="run tests that require a live LLM provider",
    )


def pytest_collection_modifyitems(config, items):
    """Skip live-path tests by default so the standard suite stays deterministic."""
    run_llm = config.getoption("--run-llm")
    run_network = config.getoption("--run-network") or run_llm
    has_llm_key = any(
        os.environ.get(name)
        for name in (
            "ANTHROPIC_API_KEY",
            "REFCHECKER_ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "REFCHECKER_OPENAI_API_KEY",
            "OPENAI_CHAT_KEY",
            "GOOGLE_API_KEY",
            "REFCHECKER_GOOGLE_API_KEY",
            "AZURE_OPENAI_API_KEY",
            "REFCHECKER_AZURE_OPENAI_API_KEY",
        )
    )

    skip_network = pytest.mark.skip(reason="need --run-network to run live network tests")
    skip_llm = pytest.mark.skip(reason="need --run-llm to run live LLM tests")
    missing_llm_key = pytest.mark.skip(reason="live LLM test requested, but no LLM API key is configured")

    for item in items:
        if "llm" in item.keywords:
            if "llm_auto_keyed" in item.keywords:
                if not has_llm_key:
                    item.add_marker(missing_llm_key)
                continue
            if not run_llm:
                item.add_marker(skip_llm)
                continue
            if not has_llm_key:
                item.add_marker(missing_llm_key)
                continue

        if "network" in item.keywords and not run_network:
            item.add_marker(skip_network)

@pytest.fixture
def temp_dir():
    """Create a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)

@pytest.fixture
def sample_bibliography():
    """Sample bibliography text for testing."""
    return """
References

[1] Attention Is All You Need. Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Lukasz Kaiser, Illia Polosukhin. Neural Information Processing Systems, 2017. https://arxiv.org/abs/1706.03762

[2] BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding. Jacob Devlin, Ming-Wei Chang, Kenton Lee, Kristina Toutanova. 2018. https://arxiv.org/abs/1810.04805

[3] Language Models are Few-Shot Learners. Tom B. Brown, Benjamin Mann, Nick Ryder, Melanie Subbiah, Jared Kaplan, Prafulla Dhariwal, Arvind Neelakantan, Pranav Shyam, Girish Sastry, Amanda Askell, Sandhini Agarwal, Ariel Herbert-Voss, Gretchen Krueger, Tom Henighan, Rewon Child, Aditya Ramesh, Daniel M. Ziegler, Jeffrey Wu, Clemens Winter, Christopher Hesse, Mark Chen, Eric Sigler, Mateusz Litwin, Scott Gray, Benjamin Chess, Jack Clark, Christopher Berner, Sam McCandlish, Alec Radford, Ilya Sutskever, Dario Amodei. Neural Information Processing Systems, 2020.
"""

@pytest.fixture
def sample_references():
    """Sample parsed reference data for testing."""
    return [
        {
            'title': 'Attention Is All You Need',
            'authors': ['Ashish Vaswani', 'Noam Shazeer', 'Niki Parmar', 'Jakob Uszkoreit', 'Llion Jones', 'Aidan N. Gomez', 'Lukasz Kaiser', 'Illia Polosukhin'],
            'year': 2017,
            'venue': 'Neural Information Processing Systems',
            'url': 'https://arxiv.org/abs/1706.03762',
            'raw_text': '[1] Attention Is All You Need. Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Lukasz Kaiser, Illia Polosukhin. Neural Information Processing Systems, 2017. https://arxiv.org/abs/1706.03762',
            'type': 'arxiv'
        },
        {
            'title': 'BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding',
            'authors': ['Jacob Devlin', 'Ming-Wei Chang', 'Kenton Lee', 'Kristina Toutanova'],
            'year': 2018,
            'url': 'https://arxiv.org/abs/1810.04805',
            'raw_text': '[2] BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding. Jacob Devlin, Ming-Wei Chang, Kenton Lee, Kristina Toutanova. 2018. https://arxiv.org/abs/1810.04805',
            'type': 'arxiv'
        }
    ]

@pytest.fixture
def mock_semantic_scholar_response():
    """Mock Semantic Scholar API response."""
    return {
        'title': 'Attention Is All You Need',
        'authors': [
            {'name': 'Ashish Vaswani'},
            {'name': 'Noam Shazeer'},
            {'name': 'Niki Parmar'},
            {'name': 'Jakob Uszkoreit'},
            {'name': 'Llion Jones'},
            {'name': 'Aidan N. Gomez'},
            {'name': 'Lukasz Kaiser'},
            {'name': 'Illia Polosukhin'}
        ],
        'year': 2017,
        'venue': 'Neural Information Processing Systems',
        'url': 'https://arxiv.org/abs/1706.03762',
        'doi': '10.48550/arXiv.1706.03762'
    }

@pytest.fixture
def mock_requests_session():
    """Mock requests session for API calls."""
    session = Mock()
    response = Mock()
    response.status_code = 200
    response.json.return_value = {}
    response.text = ""
    session.get.return_value = response
    return session

@pytest.fixture
def sample_pdf_content():
    """Sample PDF content for testing."""
    return """
    A Test Paper

    Abstract
    This is a test paper for validating reference checking.

    1. Introduction
    This paper demonstrates reference validation.

    References

    [1] Attention Is All You Need. Vaswani et al. 2017.
    [2] BERT: Pre-training of Deep Bidirectional Transformers. Devlin et al. 2018.
    """

@pytest.fixture
def sample_web_page_html():
    """Sample HTML content for web page testing."""
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Test Documentation Page</title>
        <meta name="description" content="This is a test documentation page for RefChecker.">
    </head>
    <body>
        <h1>Test Documentation</h1>
        <p>This is test content for web page verification testing.</p>
    </body>
    </html>
    """

@pytest.fixture
def github_repository_response():
    """Mock GitHub repository API response."""
    return {
        'name': 'pytorch',
        'full_name': 'pytorch/pytorch',
        'description': 'Tensors and Dynamic neural networks in Python with strong GPU acceleration',
        'html_url': 'https://github.com/pytorch/pytorch',
        'owner': {
            'login': 'pytorch'
        },
        'created_at': '2016-08-13T11:14:46Z',
        'updated_at': '2023-12-01T10:30:00Z'
    }

@pytest.fixture
def disable_network_calls(monkeypatch):
    """Disable all network calls during testing."""
    def mock_get(*args, **kwargs):
        raise RuntimeError("Network calls disabled in tests")
    
    def mock_post(*args, **kwargs):
        raise RuntimeError("Network calls disabled in tests")
    
    monkeypatch.setattr("requests.get", mock_get)
    monkeypatch.setattr("requests.post", mock_post)

@pytest.fixture
def test_data_dir():
    """Path to test data directory."""
    return Path(__file__).parent / "fixtures"

@pytest.fixture
def arxiv_paper_ids():
    """Sample arXiv paper IDs for testing."""
    return [
        "1706.03762",  # Attention Is All You Need
        "1810.04805",  # BERT
        "2005.14165",  # GPT-3
    ]

class MockLLMProvider:
    """Mock LLM provider for testing."""
    
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.call_count = 0
    
    def generate(self, prompt, **kwargs):
        self.call_count += 1
        return self.responses.get(prompt, "Mock LLM response")

@pytest.fixture
def mock_llm_provider():
    """Mock LLM provider for testing."""
    return MockLLMProvider()

@pytest.fixture
def clean_environment(monkeypatch):
    """Clean environment variables for testing."""
    env_vars_to_clean = [
        'SEMANTIC_SCHOLAR_API_KEY',
        'OPENAI_API_KEY',
        'ANTHROPIC_API_KEY',
        'GOOGLE_API_KEY',
        'REFCHECKER_USE_LLM',
        'REFCHECKER_LLM_PROVIDER'
    ]
    
    for var in env_vars_to_clean:
        monkeypatch.delenv(var, raising=False)

@pytest.fixture(autouse=True)
def _no_real_semantic_scholar_waits(monkeypatch):
    """Per-host pacing and Semantic Scholar back-off never sleep for real in unit tests.

    Every S2 request goes through the shared limiter (1 req/s with a key), so
    tests that drive a checker through several mocked requests would otherwise
    wait. Tests that check the spacing inject their own clock and sleep.

    The S2 limiter runs on virtual time that only sleeping advances. With the
    wall clock, whether a 429 pause from one mocked request was still in
    force at the next lookup depended on how fast the machine ran the test,
    and a lookup made during a pause asks the other sources first.
    """
    try:
        from refchecker.utils import http_throttle, semantic_scholar_http
    except Exception:  # pragma: no cover - partial installs
        yield
        return
    virtual = {'now': 1000.0}
    virtual_lock = threading.Lock()

    def virtual_time():
        with virtual_lock:
            return virtual['now']

    def virtual_sleep(seconds):
        with virtual_lock:
            virtual['now'] += max(0.0, float(seconds or 0.0))

    monkeypatch.setattr(semantic_scholar_http, '_throttle',
                        http_throttle.HostThrottle(clock=virtual_time, sleep=virtual_sleep))
    monkeypatch.setattr(semantic_scholar_http, '_sleep', virtual_sleep)
    # The per-host spacing shared by DBLP, PubMed and the corpus fetchers.
    monkeypatch.setattr(http_throttle.HOST_THROTTLE, 'sleep', lambda _s: None)
    # Structured-source (Crossref / OpenAlex / PMC) retry back-off.
    try:
        from refchecker.core import corpus as _corpus
        monkeypatch.setattr(_corpus, '_sleep', lambda _s: None)
    except Exception:  # pragma: no cover - partial installs
        pass
    semantic_scholar_http.configure(None, None)
    try:
        from refchecker.checkers.dblp import DBLPReferenceChecker
        DBLPReferenceChecker.reset_non_json_state()
    except Exception:  # pragma: no cover
        DBLPReferenceChecker = None
    yield
    semantic_scholar_http.configure(None, None)
    if DBLPReferenceChecker is not None:
        DBLPReferenceChecker.reset_non_json_state()


@pytest.fixture(autouse=True)
def _no_live_locator_lookups(request, monkeypatch):
    """Keep the occupied-locator check off the network in unit tests.

    Pipeline tests mock the verification sources but not the locator
    lookups; without this they would ask PubMed and Crossref for real. The
    lookups raise, so such rows record ``locator_check = failed``. The tests
    of the check itself (test_locator_check.py) inject fake PubMed and
    Crossref clients instead; live tests (``-m network``) keep the real ones.
    """
    if "network" in request.keywords or request.module.__name__.endswith("test_locator_check"):
        return
    from refchecker.core import locator_check

    def _offline(self, *args, **kwargs):
        raise ConnectionError("live locator lookups are disabled in unit tests")

    monkeypatch.setattr(locator_check.LocatorChecker, "_pubmed_records", _offline)
    monkeypatch.setattr(locator_check.LocatorChecker, "_crossref_records", _offline)


from refchecker.core.place_check import PlaceChecker  # noqa: E402

#: The real lookup, for the tests of the check itself (test_place_check.py).
PLACE_CHECK = PlaceChecker.check


@pytest.fixture(autouse=True)
def _no_live_place_lookups(request, monkeypatch):
    """Keep the check of the cited page and DOI off the network in unit tests.

    It reports every lookup as failed, which adds no note to a result.
    """
    if "network" in request.keywords:
        return
    from refchecker.core import place_check

    def _offline(self, reference, **_options):
        return dict(place_check.empty_columns(reference), place_result=place_check.LOOKUP_FAILED)

    monkeypatch.setattr(place_check.PlaceChecker, "check", _offline)
