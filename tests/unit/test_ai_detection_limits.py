"""Where detection must refuse to give a number: other languages, too little
memory, and failed downloads that need a real explanation."""
import pytest

from refchecker.ai_detection import base, local_backend, model_manager
from refchecker.ai_detection import multi_run
from refchecker.ai_detection.multi_run import run_detectors

EN = ("The effect of the treatment was measured by two readers who were blinded to the outcome, "
      "and the results of the study are reported with the limits that have been described. ")
SAMPLES = {
    "German": "Die Wirkung der Behandlung wurde von zwei Lesern gemessen, und die Ergebnisse der Studie "
              "werden mit den Grenzen berichtet, die in der Methode beschrieben sind. ",
    "Spanish": "El efecto del tratamiento fue medido por dos lectores y los resultados del estudio se "
               "presentan con los límites que se han descrito en la sección de métodos. ",
    "Dutch": "Het effect van de behandeling is door twee lezers gemeten en de resultaten van de studie "
             "zijn met de grenzen beschreven die we in de methode hebben genoemd. ",
    "Russian": "Эффект лечения был измерен двумя читателями, и результаты исследования представлены "
               "вместе с ограничениями, которые описаны в разделе методов. ",
    "Chinese": "两位读者测量了治疗效果并且在方法部分描述了研究结果的局限性以及数据来源",
}


class Engine:
    def score(self, text):
        return 0.99


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(model_manager, "is_detector_installed", lambda key: True)
    monkeypatch.setattr(model_manager, "is_model_installed", lambda: True)
    monkeypatch.setattr(model_manager, "deps_available", lambda: True)
    monkeypatch.setattr(local_backend, "load", lambda key: Engine())
    monkeypatch.setattr(local_backend, "_get_engine", lambda: Engine())


@pytest.mark.parametrize("language", SAMPLES)
def test_a_built_in_detector_gives_no_score_on_another_language(ready, language):
    text = SAMPLES[language] * 40
    assert base.count_words(text) >= base.MIN_WORDS and not base.is_english(text)
    result = local_backend.LocalDetectorBackend(detector="tmr").detect(text)
    assert (result.band, result.abstain_reason, result.overall_score) == (
        "inconclusive", "unsupported_language", None)
    assert "English only" in result.abstain_detail
    both = run_detectors(text, ["tmr", "desklib"])
    assert {d["abstain_reason"] for d in both["detectors"]} == {"unsupported_language"}
    assert both["comparison"]["band_agreement"] is None


def test_english_still_runs_and_a_user_added_detector_is_not_blocked(ready):
    assert base.is_english(EN * 40)
    assert local_backend.LocalDetectorBackend(detector="tmr").detect(EN * 40).overall_score == 0.99
    assert local_backend.wrong_language({"custom": True}, SAMPLES["German"] * 40) is False


@pytest.mark.parametrize("text,words", [
    ("", 0), ("a study of 12 cases", 4), ("l'étude des données", 3), ("x\u2019s well-known p-value", 3),
    ("α = 0.05, β", 0), ("исследование показало", 2), ("研究结果", 2)])
def test_words_are_counted_in_any_script(text, words):
    assert base.count_words(text) == words


def test_a_model_that_does_not_fit_is_refused_with_numbers(ready, monkeypatch, tmp_path):
    monkeypatch.undo()
    weights = tmp_path / "model.safetensors"
    with open(weights, "wb") as fh:
        fh.truncate(600 * 1024 * 1024)               # sparse: takes no disk space
    monkeypatch.setattr(model_manager, "is_detector_installed", lambda key: True)
    monkeypatch.setattr(model_manager, "deps_available", lambda: True)
    monkeypatch.setattr(model_manager, "detector_dir", lambda key: tmp_path)
    monkeypatch.setattr(local_backend, "available_memory_mb", lambda: 900)
    monkeypatch.setattr(local_backend, "_build_engine_at",
                        lambda *a, **k: pytest.fail("must not try to load"))
    local_backend._engines.clear()
    local_backend._engines["mage"] = Engine()
    result = local_backend.LocalDetectorBackend(detector="tmr").detect(EN * 40)
    assert (result.band, result.abstain_reason) == ("unavailable", "not_enough_memory")
    assert "1.6 GB" in result.abstain_detail and "0.9 GB is free" in result.abstain_detail
    assert local_backend._engines == {}              # the idle detector was dropped first
    multi = run_detectors(EN * 40, ["tmr"])["detectors"][0]
    assert multi["abstain_reason"] == "not_enough_memory" and multi["overall_score"] is None


def test_running_out_of_memory_later_has_the_same_reason():
    for exc in (MemoryError(), RuntimeError("DefaultCPUAllocator: not enough memory: you tried")):
        assert local_backend.failure_reason(exc, "inference_failed") == "not_enough_memory"
    assert local_backend.failure_reason(ValueError("x"), "inference_failed") == "inference_failed"


def test_available_memory_is_a_plausible_number_or_unknown():
    free = local_backend.available_memory_mb()
    assert free is None or 0 < free < 10_000_000


def test_removing_the_default_detector_frees_its_memory(monkeypatch, tmp_path):
    monkeypatch.setattr(model_manager, "model_path", lambda: tmp_path / "none")
    monkeypatch.setattr(local_backend, "_engine", Engine())
    model_manager.delete_model()
    assert local_backend._engine is None


@pytest.mark.parametrize("log,words", [
    ("HfHubHTTPError: 429 Too Many Requests: you have reached your 'api' rate limit.", "limiting downloads"),
    ("GatedRepoError: 401 Client Error", "refused access"),
    ("OSError: [Errno 28] No space left on device", "disk is full"),
    ("ConnectError: [Errno -3] Temporary failure in name resolution", "could not be reached"),
    ("ValueError: other", "details are in the log")])
def test_a_failed_download_says_why(log, words):
    assert words in model_manager._explain_download_error(log)


def test_a_slow_detector_does_not_cost_the_results_of_the_finished_ones(ready, monkeypatch):
    clock = [0.0]

    class Engine:
        def __init__(self, seconds):
            self.seconds = seconds

        def score(self, text):
            clock[0] += self.seconds
            return 0.2

    monkeypatch.setattr(multi_run.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(local_backend, "load", lambda key: Engine(0.001 if key == "tmr" else 1000))
    fast, slow = run_detectors(EN * 200, ["tmr", "desklib"])["detectors"]
    assert fast["band"] == "low"
    assert (slow["band"], slow["abstain_reason"], slow["overall_score"]) == ("unavailable", "timeout", None)
