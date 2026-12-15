import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from peer_lab.openai_client import DEFAULT_MODEL, OpenAIClient


class OpenAIClientTests(unittest.TestCase):
    def test_default_provider_keeps_local_client(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'test-key'}, clear=True):
            self.assertIsNone(OpenAIClient.from_environment())

    def test_explicit_local_transport_overrides_cloud_shell_settings(self):
        with patch.dict(os.environ, {'AZALEA_LLM_PROVIDER': 'openai', 'OPENAI_API_KEY': 'test-key'}, clear=True):
            self.assertIsNone(OpenAIClient.from_environment('local'))

    def test_cloud_without_key_reports_missing_configuration(self):
        with patch.dict(os.environ, {'AZALEA_LLM_PROVIDER': 'openai'}, clear=True):
            client = OpenAIClient.from_environment()
        with patch('peer_lab.openai_client.urlopen') as transport:
            status = client.health()
        transport.assert_not_called()
        self.assertEqual(status['model'], DEFAULT_MODEL)
        self.assertFalse(status['available'])
        self.assertIn('OPENAI_API_KEY', status['reason'])

    def test_cloud_sends_a_structured_request_with_server_authentication(self):
        client = OpenAIClient(DEFAULT_MODEL, 'test-key')
        field = {'type': 'string', 'minLength': 1, 'maxLength': 12}
        schema = {'type': 'object', 'properties': {'status': field}, 'required': ['status'],
                  'additionalProperties': False}
        response = {'model': DEFAULT_MODEL, 'choices': [
            {'finish_reason': 'stop', 'message': {'content': '{"status":"met"}'}}
        ], 'usage': {'total_tokens': 20}}
        with patch('peer_lab.openai_client.urlopen', return_value=io.StringIO(json.dumps(response))) as transport:
            result, receipt = client.complete('Return JSON.', 'Review this excerpt.', 80, schema)
        request = transport.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, 'https://api.openai.com/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-key')
        self.assertEqual(body['max_completion_tokens'], 80)
        self.assertNotIn('max_tokens', body)
        response_schema = body['response_format']['json_schema']
        self.assertTrue(response_schema['strict'])
        self.assertEqual(response_schema['schema']['properties']['status']['pattern'], r'^[\s\S]{1,12}$')
        self.assertEqual(schema['properties']['status']['maxLength'], 12)
        self.assertEqual(result, {'status': 'met'})
        self.assertEqual(receipt['usage']['total_tokens'], 20)

    def test_health_does_not_expose_the_api_error_body(self):
        client = OpenAIClient(DEFAULT_MODEL, 'test-key')
        denied = HTTPError('https://api.openai.com/v1/models/' + DEFAULT_MODEL,
                           401, 'Unauthorized', {}, io.BytesIO(b'Invalid API key: test-key'))
        with patch('peer_lab.openai_client.urlopen', side_effect=denied) as transport:
            status = client.health()
        self.assertEqual(transport.call_args.args[0].full_url, denied.url)
        self.assertFalse(status['available'])
        self.assertIn('401', status['reason'])
        self.assertNotIn('test-key', str(status))
