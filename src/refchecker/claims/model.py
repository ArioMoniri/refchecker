"""Calls to the configured provider for the citation check.

Uses the shared provider layer, so every provider and model the app supports
works here. Two provider instances are made per run, one per system prompt.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

from refchecker.llm import model_compat, usage_tracker

from .budget import FLOW, Budget, BudgetReached
from .prompts import JUDGE_SYSTEM, SPLIT_SYSTEM

logger = logging.getLogger(__name__)

TEMPERATURE = 0.0
MAX_OUTPUT_TOKENS = 4000
MAX_OUTPUT_TOKENS_GOOGLE = 8192      # thinking tokens count against the limit
MAX_CONSECUTIVE_FAILURES = 5
#: Providers whose client does not retry by itself.
_NO_OWN_RETRY = ('chatgpt', 'litellm')
#: Answer length assumed when a call is counted before it is made.
_EXPECTED_OUTPUT = 600


class Stopped(Exception):
    """The run was cancelled."""


class CallFailed(Exception):
    """One call failed; the claim is reported as not checked."""


class RunFailed(Exception):
    """The provider cannot serve this run; no further call is made."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _status(error: BaseException) -> Optional[int]:
    return model_compat._status_code(error)


def fatal_reason(error: BaseException) -> Optional[RunFailed]:
    """Errors that would repeat for every claim."""
    status, text = _status(error), str(error).lower()
    if status in (401, 403) or 'invalid api key' in text or 'invalid_api_key' in text or 'authentication' in text:
        return RunFailed('auth', 'The provider did not accept the API key.')
    if status == 404 or 'model_not_found' in text or ('model' in text and 'does not exist' in text):
        return RunFailed('model_not_found', 'The provider does not offer this model to your account.')
    if 'insufficient_quota' in text or 'credit balance is too low' in text or 'billing' in text:
        return RunFailed('quota', 'The provider reports that the quota or credit is used up.')
    return None


def _is_transient(error: BaseException) -> bool:
    status, name = _status(error), type(error).__name__.lower()
    return status == 429 or (status is not None and status >= 500) or 'timeout' in name or 'connection' in name


class ClaimModel:
    """The two model steps of one run, with limits, cancellation and accounting."""

    def __init__(self, provider: str, model: Optional[str], *, api_key: Optional[str] = None,
                 endpoint: Optional[str] = None, factory: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
                 retry_wait: float = 2.0):
        from refchecker.config.settings import DEFAULT_EXTRACTION_MODELS

        self.provider = (provider or '').strip().lower()
        self.model = model or DEFAULT_EXTRACTION_MODELS.get(self.provider)
        self.endpoint = endpoint
        self.max_tokens = MAX_OUTPUT_TOKENS_GOOGLE if self.provider == 'google' else MAX_OUTPUT_TOKENS
        self._retry_wait = retry_wait
        if factory is None:
            from refchecker.llm.base import create_llm_provider
            factory = create_llm_provider
        base: Dict[str, Any] = {'model': self.model, 'temperature': TEMPERATURE, 'max_tokens': self.max_tokens,
                                'usage_kind': FLOW}
        if api_key:
            base['api_key'] = api_key
        if endpoint:
            base['endpoint'] = endpoint
        self._steps: Dict[str, Any] = {}
        for step, system in (('split', SPLIT_SYSTEM), ('judge', JUDGE_SYSTEM)):
            config = {**base, 'system_prompt': system}
            if self.provider == 'vllm' and step == 'judge':
                config['auto_start_server'] = False    # the first instance started it
            self._steps[step] = factory(self.provider, config)
        self._lock = threading.Lock()
        self._failures = 0
        self._fatal: Optional[RunFailed] = None

    @property
    def available(self) -> bool:
        return all(step is not None and (not hasattr(step, 'is_available') or step.is_available())
                   for step in self._steps.values())

    def temperature_record(self) -> Dict[str, Any]:
        """What was asked for, and whether this model takes it (None: not known)."""
        dropped = 'temperature' in model_compat.learned_params(self.provider, self.model or '')
        sent: Optional[bool]
        if dropped or self.provider == 'chatgpt':
            sent = False
        elif self.provider == 'anthropic':
            sent = model_compat.anthropic_accepts_temperature(self.model)
        elif self.provider in ('openai', 'azure', 'vllm'):
            sent = not model_compat.is_openai_reasoning_model(self.model)
        elif self.provider == 'google':
            sent = True
        else:
            sent = None
        return {'requested': TEMPERATURE, 'sent': sent}

    @property
    def fatal(self) -> Optional[RunFailed]:
        return self._fatal

    @contextlib.contextmanager
    def _attributed(self, tracker_id: str):
        """Attribute usage on this worker thread, then restore what was there."""
        previous = usage_tracker.get_current_check()
        usage_tracker.set_current_check(tracker_id)
        try:
            with usage_tracker.FlowScope(FLOW):
                yield
        finally:
            usage_tracker.set_current_check(previous)

    def call(self, step: str, prompt: str, budget: Budget, should_stop: Callable[[], bool]) -> str:
        """One answer. Raises Stopped, BudgetReached, CallFailed or RunFailed."""
        attempts = 2 if self.provider in _NO_OWN_RETRY else 1
        for attempt in range(attempts):
            if self._fatal:
                raise self._fatal
            if should_stop():
                raise Stopped()
            estimate = budget.reserve(len(prompt) + 2000, _EXPECTED_OUTPUT)
            recorded = usage_tracker.recorded_on_this_thread()
            try:
                with self._attributed(budget.tracker_id):
                    answer = self._steps[step]._call_llm(prompt)
            except Exception as error:  # noqa: BLE001 - classified below
                # A request the provider refused costs nothing; one that got no reply may have been billed.
                budget.settle(estimate, _EXPECTED_OUTPUT, _status(error) is not None or usage_tracker.recorded_on_this_thread() > recorded)
                fatal = fatal_reason(error)
                logger.info('citation check: %s call failed (%s)', step, type(error).__name__)
                if fatal is None and _is_transient(error) and attempt + 1 < attempts:
                    time.sleep(self._retry_wait)
                    continue
                with self._lock:
                    self._failures += 1
                    if fatal is None and self._failures >= MAX_CONSECUTIVE_FAILURES:
                        fatal = RunFailed('repeated_errors',
                                          f'The provider returned {MAX_CONSECUTIVE_FAILURES} errors in a row.')
                    if fatal:
                        self._fatal = fatal
                if fatal:
                    raise fatal from error
                raise CallFailed(type(error).__name__) from error
            budget.settle(estimate, _EXPECTED_OUTPUT, usage_tracker.recorded_on_this_thread() > recorded)
            with self._lock:
                self._failures = 0
            return answer or ''
        raise CallFailed('no attempt succeeded')

    def close(self) -> None:
        for step in self._steps.values():
            cleanup = getattr(step, 'cleanup', None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception as exc:  # noqa: BLE001
                    logger.debug('provider cleanup failed: %s', type(exc).__name__)


__all__ = ['BudgetReached', 'CallFailed', 'ClaimModel', 'RunFailed', 'Stopped', 'TEMPERATURE', 'fatal_reason']
