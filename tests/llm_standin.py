"""A local HTTP server that answers like the LLM providers, for tests.

It speaks Chat Completions (OpenAI, vLLM, and Azure's deployment and v1
routes), the Responses API, Anthropic Messages and Gemini generateContent, and
records every request. No model is involved: the answers are fixed text about
made-up references. ``mode`` makes it fail the way the providers do.
"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

ERRORS = {
    '401': (401, 'invalid_api_key', 'Incorrect API key provided: {key}'),
    '404': (404, 'model_not_found', 'The model `{model}` does not exist or you do not have access to it.'),
    '429': (429, 'rate_limit_exceeded', 'Rate limit reached for requests'),
    'quota': (429, 'insufficient_quota', 'You exceeded your current quota, please check your plan and billing details.'),
    '500': (500, 'server_error', 'The server had an error'),
}

REFERENCES = ('Jane Roe*John Doe#Example study of nothing#Example Journal#2020#https://doi.org/10.5555/example.1\n'
              'Example Collaboration*et al.#The second example study#Journal of Examples#2021#https://doi.org/10.5555/example.2')
VERDICT = ('EXPLANATION: No page for this title was found.\nLINK: NONE\nFOUND_TITLE: NONE\nFOUND_AUTHORS: NONE\n'
           'FOUND_VENUE: NONE\nFOUND_YEAR: NONE\nVERDICT: UNCERTAIN')


def default_reply(system: str, user: str) -> str:
    if 'bibliographic reference extractor' in system:
        return REFERENCES
    if 'reference-integrity' in system:
        return VERDICT
    return 'OK'


class StandIn:
    def __init__(self, port: int = 0):
        self.requests: List[Dict[str, Any]] = []
        self.mode = 'ok'                    # ok, truncated, empty, slow or a key of ERRORS
        self.fail_times: Optional[int] = None   # fail only this many requests
        self.models = ['gpt-6-luna', 'example-model']
        self.reply: Callable[[str, str], str] = default_reply
        self.delay = 0.0
        #: Paths (regular expression) this server does not have.
        self.missing: Optional[str] = None
        self.rejected_params: tuple = ()
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(('127.0.0.1', port), self._handler())
        self.server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def calls(self) -> List[Dict[str, Any]]:
        return [request for request in self.requests if request['method'] == 'POST']

    def _handler(standin):  # noqa: N805
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_args):
                pass

            def _send(self, status: int, payload: Any, kind: str = 'application/json') -> None:
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _key(self) -> str:
                headers = self.headers
                return (headers.get('x-api-key') or headers.get('api-key') or headers.get('x-goog-api-key')
                        or (headers.get('Authorization') or '').replace('Bearer ', ''))

            def do_GET(self):
                standin.requests.append({'method': 'GET', 'path': self.path, 'key': self._key(), 'body': {}})
                if self.path.startswith('/health'):
                    return self._send(200, {})
                if '/models' in self.path:
                    return self._send(200, {'object': 'list', 'has_more': False, 'data': [
                        {'id': name, 'object': 'model', 'type': 'model', 'display_name': name,
                         'created': 1790000000, 'created_at': '2026-09-22T00:00:00Z'} for name in standin.models]})
                return self._send(404, {'error': {'message': 'no such route'}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                path = self.path.split('?')[0]
                named = re.search(r'/(?:models|deployments)/([^/:]+)', path)
                model = body.get('model') or (named.group(1) if named else '')
                with standin._lock:
                    standin.requests.append({'method': 'POST', 'path': self.path, 'key': self._key(), 'body': body, 'model': model})
                    mode = standin.mode
                    if standin.fail_times is not None and mode != 'ok':
                        if standin.fail_times <= 0:
                            mode = 'ok'
                        standin.fail_times -= 1
                if standin.delay:
                    time.sleep(standin.delay)
                if standin.missing and re.search(standin.missing, path):
                    return self._send(404, {'error': {'code': '404', 'message': 'Resource not found'}})
                for name in standin.rejected_params:
                    if name in body:
                        return self._send(400, {'error': {'type': 'invalid_request_error', 'param': name,
                                                          'message': f"Unsupported parameter: '{name}'"}})
                if mode in ERRORS:
                    status, code, message = ERRORS[mode]
                    message = message.format(key=self._key(), model=model)
                    return self._send(status, {'type': 'error', 'error': {
                        'type': code, 'code': status if 'generateContent' in path else code, 'message': message, 'status': code.upper()}})
                system, user, answer = standin._answer(path, body, model, mode)
                standin.requests[-1].setdefault('system', system)
                if body.get('stream') and path.endswith('/responses'):
                    events = [('response.output_text.delta', {'type': 'response.output_text.delta', 'delta': answer['output'][0]['content'][0]['text'],
                                                              'item_id': 'm', 'output_index': 0, 'content_index': 0, 'sequence_number': 0, 'logprobs': []}),
                              ('response.completed', {'type': 'response.completed', 'response': answer, 'sequence_number': 1})]
                    data = ''.join(f'event: {name}\ndata: {json.dumps(value)}\n\n' for name, value in events).encode()
                    return self._send(200, data, 'text/event-stream')
                return self._send(200, answer)

        return Handler

    def _answer(self, path: str, body: Dict[str, Any], model: str, mode: str):
        cut = mode == 'truncated'

        def flat(content: Any) -> str:
            if isinstance(content, str):
                return content
            if isinstance(content, dict):
                return flat(content.get('parts') or content.get('text') or '')
            return ''.join(part.get('text', '') if isinstance(part, dict) else str(part) for part in content or [])

        def text(system: str, user: str) -> str:
            value = '' if mode == 'empty' else self.reply(system, user)
            return value[: len(value) // 2] if cut else value

        if 'generateContent' in path:
            system = flat(body.get('systemInstruction') or body.get('system_instruction'))
            user = ''.join(flat(item) for item in body.get('contents') or [])
            return system, user, {
                'candidates': [{'content': {'role': 'model', 'parts': [{'text': text(system, user)}]},
                                'finishReason': 'MAX_TOKENS' if cut else 'STOP'}],
                'usageMetadata': {'promptTokenCount': 100, 'candidatesTokenCount': 20, 'totalTokenCount': 120}, 'modelVersion': model}
        if path.endswith('/messages'):
            system, user = flat(body.get('system')), ''.join(flat(m['content']) for m in body['messages'])
            return system, user, {
                'id': 'msg', 'type': 'message', 'role': 'assistant', 'model': model,
                'content': [{'type': 'text', 'text': text(system, user)}], 'stop_reason': 'max_tokens' if cut else 'end_turn',
                'stop_sequence': None, 'usage': {'input_tokens': 100, 'output_tokens': 20}}
        if path.endswith('/responses'):
            system, user = body.get('instructions') or '', body.get('input')
            user = user if isinstance(user, str) else ''.join(flat(m.get('content')) for m in user or [])
            return system, user, {
                'id': 'resp', 'object': 'response', 'created_at': 1, 'model': model, 'status': 'incomplete' if cut else 'completed',
                'incomplete_details': {'reason': 'max_output_tokens'} if cut else None, 'tools': [], 'tool_choice': 'auto', 'parallel_tool_calls': True,
                'output': [{'id': 'm', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                            'content': [{'type': 'output_text', 'text': text(system, user), 'annotations': []}]}],
                'usage': {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120,
                          'input_tokens_details': {'cached_tokens': 0}, 'output_tokens_details': {'reasoning_tokens': 0}}}
        system = ''.join(flat(m['content']) for m in body['messages'] if m['role'] == 'system')
        user = ''.join(flat(m['content']) for m in body['messages'] if m['role'] != 'system')
        return system, user, {
            'id': 'chat', 'object': 'chat.completion', 'created': 1, 'model': model,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': text(system, user)}, 'finish_reason': 'length' if cut else 'stop'}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}}


if __name__ == '__main__':
    import sys

    server = StandIn(int(sys.argv[1]))
    log = open(sys.argv[2], 'a', buffering=1)
    control = sys.argv[3] if len(sys.argv) > 3 else None
    seen = 0
    while True:
        time.sleep(0.05)
        if control:
            try:
                server.mode = open(control).read().strip() or 'ok'
            except OSError:
                pass
        while seen < len(server.requests):
            request = server.requests[seen]
            seen += 1
            log.write(json.dumps({key: request.get(key) for key in ('method', 'path', 'key', 'model')}
                                 | {'params': {k: v for k, v in request['body'].items() if k not in ('messages', 'system', 'contents', 'input', 'instructions')},
                                    'system': (request.get('system') or '')[:60]}) + '\n')
