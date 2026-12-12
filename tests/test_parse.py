from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
import unittest
from unittest.mock import Mock, patch
import io
import urllib.error
import config
from parse import parse_with_ollama

class ParseTests(unittest.TestCase):
    def test_success_empty_and_progress(self):
        model = Mock()
        model.invoke.side_effect = ['value', '']
        progress = Mock()
        result = parse_with_ollama(['one', 'two'], 'price', model_factory=lambda _: model, progress=progress)
        self.assertEqual((result.status, result.text, result.completed_chunks), ('success', 'value', 2))
        progress.assert_called_with(2, 2)
        model.invoke.return_value = ''
        model.invoke.side_effect = None
        self.assertEqual(parse_with_ollama(['one'], 'price', model_factory=lambda _: model).status, 'empty')

    def test_invocation_failure_uses_fallback(self):
        primary, fallback = Mock(), Mock()
        primary.invoke.side_effect = ConnectionError()
        fallback.invoke.return_value = 'recovered'
        result = parse_with_ollama(['one'], 'price', model_factory=lambda name: primary if name == config.OLLAMA_MODEL else fallback, sleep=lambda _: None)
        self.assertEqual(result.models_used, [config.OLLAMA_FALLBACK_MODEL])
        self.assertEqual(result.status, 'success')

    def test_total_failure_has_no_download_text(self):
        model = Mock()
        model.invoke.side_effect = TimeoutError()
        result = parse_with_ollama(['one'], 'price', model_factory=lambda _: model, sleep=lambda _: None)
        self.assertEqual((result.status, result.text, result.failed_chunks), ('failed', '', [1]))
        self.assertEqual(model.invoke.call_count, config.OLLAMA_ATTEMPTS * 2)

    def test_partial_results_are_explicit(self):
        model = Mock()
        model.invoke.side_effect = ['ok'] + [RuntimeError()] * 4
        result = parse_with_ollama(['one', 'two'], 'price', model_factory=lambda _: model, sleep=lambda _: None)
        self.assertEqual((result.status, result.text, result.failed_chunks, result.completed_chunks), ('partial', 'ok', [2], 1))

    def test_default_client_retries_truncated_response_and_uses_fallback(self):
        requests = []

        class OllamaFixture(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, payload))
                truncated = payload['model'] == 'primary'
                body = json.dumps({
                    'model': payload['model'], 'created_at': '2026-01-01T00:00:00Z',
                    'response': 'incomplete' if truncated else 'complete',
                    'done': True, 'done_reason': 'length' if truncated else 'stop',
                }).encode() + b'\n'
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson' if payload.get('stream') else 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), OllamaFixture) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
            thread.start()
            try:
                with patch.multiple(config, OLLAMA_BASE_URL=f'http://127.0.0.1:{server.server_port}',
                                    OLLAMA_MODEL='primary', OLLAMA_FALLBACK_MODEL='fallback'):
                    result = parse_with_ollama(['entry'], 'value', sleep=lambda _: None)
                    with patch.object(config, 'OLLAMA_FALLBACK_MODEL', 'primary'):
                        failed = parse_with_ollama(['entry'], 'value', sleep=lambda _: None)
            finally:
                server.shutdown()
                thread.join()

        self.assertEqual((result.status, result.text, result.models_used), ('success', 'complete', ['fallback']))
        self.assertEqual((failed.status, failed.text, failed.failed_chunks), ('failed', '', [1]))
        self.assertEqual([payload['model'] for _, payload in requests],
                         ['primary'] * config.OLLAMA_ATTEMPTS + ['fallback'] + ['primary'] * config.OLLAMA_ATTEMPTS)
        for path, payload in requests:
            self.assertEqual(path, '/api/generate')
            self.assertIs(payload['stream'], False)
            self.assertNotIn('format', payload)
            self.assertEqual(payload['options'], {
                'temperature': config.OLLAMA_TEMPERATURE,
                'num_ctx': config.OLLAMA_NUM_CTX,
                'num_predict': config.OLLAMA_NUM_PREDICT,
            })

    def test_invalid_input(self):
        for chunks, description in [([], 'price'), ([''], 'price'), (['one'], ''), (['x' * (config.MAX_CHUNK_SIZE + 1)], 'price')]:
            with self.assertRaises(ValueError):
                parse_with_ollama(chunks, description)

    def test_missing_primary_model_is_not_retried_on_every_chunk(self):
        # Ollama answers a model that was never pulled with HTTP 404. That used to be
        # retried with a sleep on every chunk before falling back each time.
        primary, fallback, sleep = Mock(), Mock(), Mock()
        primary.invoke.side_effect = urllib.error.HTTPError(
            'http://localhost:11434/api/generate', 404, 'Not Found', {}, io.BytesIO(b'{"error":"model not found"}'))
        fallback.invoke.return_value = 'value'
        result = parse_with_ollama(['one', 'two', 'three'], 'price', sleep=sleep,
                                   model_factory=lambda name: primary if name == config.OLLAMA_MODEL else fallback)
        self.assertEqual((result.status, result.completed_chunks, result.models_used),
                         ('success', 3, [config.OLLAMA_FALLBACK_MODEL]))
        self.assertEqual(primary.invoke.call_count, 1)
        self.assertEqual(fallback.invoke.call_count, 3)
        sleep.assert_not_called()

    def test_other_http_errors_are_still_retried(self):
        model, sleep = Mock(), Mock()
        model.invoke.side_effect = urllib.error.HTTPError(
            'http://localhost:11434/api/generate', 500, 'Server Error', {}, io.BytesIO(b''))
        result = parse_with_ollama(['one'], 'price', model_factory=lambda _: model, sleep=sleep)
        self.assertEqual(result.status, 'failed')
        self.assertEqual(model.invoke.call_count, config.OLLAMA_ATTEMPTS * 2)

if __name__ == '__main__':
    unittest.main()
