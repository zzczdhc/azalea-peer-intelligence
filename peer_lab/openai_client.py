"""Optional OpenAI transport for the existing structured chat prompts."""
import hashlib
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


BASE_URL = 'https://api.openai.com/v1'
DEFAULT_MODEL = 'gpt-5.4-mini-2026-03-17'


def cloud_schema(schema):
    """Represent the existing text length bounds with a supported pattern."""
    result = dict(schema)
    if 'properties' in result:
        result['properties'] = {key: cloud_schema(value) for key, value in result['properties'].items()}
    if 'items' in result:
        result['items'] = cloud_schema(result['items'])
    if result.get('type') == 'string' and ('minLength' in result or 'maxLength' in result):
        lower = result.pop('minLength', 0)
        upper = result.pop('maxLength', '')
        result['pattern'] = rf'^[\s\S]{{{lower},{upper}}}$'
    return result


class OpenAIClient:
    def __init__(self, model, api_key):
        self.model = model
        self._api_key = api_key
        self.cache_namespace = 'openai-' + hashlib.sha256(model.encode()).hexdigest()[:16]

    @classmethod
    def from_environment(cls, provider=None):
        provider = (provider if provider is not None else os.environ.get('AZALEA_LLM_PROVIDER', 'local')).strip().lower()
        if provider == 'local':
            return None
        if provider != 'openai':
            raise ValueError('AZALEA_LLM_PROVIDER must be local or openai.')
        model = os.environ.get('AZALEA_LLM_MODEL', '').strip() or DEFAULT_MODEL
        return cls(model, os.environ.get('OPENAI_API_KEY', '').strip())

    def request(self, path, timeout, body=None):
        if not self._api_key:
            raise RuntimeError('Set OPENAI_API_KEY in the environment of the Python server.')
        request = Request(BASE_URL + path, headers={'Authorization': 'Bearer ' + self._api_key,
                                                   'Content-Type': 'application/json'},
                          data=json.dumps(body).encode() if body is not None else None)
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as error:
            status = error.code
            error.close()
            hints = {401: 'Check the server API key.', 403: 'Check access to this model.',
                     404: 'Check the configured model ID.', 429: 'Check API rate limits and quota.'}
            hint = hints.get(status, 'Check the request settings or try again.')
            raise RuntimeError(f'OpenAI request failed (HTTP {status}). {hint}') from None
        except (URLError, TimeoutError, json.JSONDecodeError):
            raise RuntimeError('OpenAI did not return a usable response. Check connectivity and retry.') from None

    def health(self):
        status = {'provider': 'openai', 'model': self.model}
        try:
            self.request('/models/' + quote(self.model, safe=''), timeout=8)
        except RuntimeError as error:
            return dict(status, available=False, reason=str(error))
        return dict(status, available=True)

    def complete(self, system, user, max_tokens, schema):
        response_format = {'type': 'json_object'}
        if schema is not None:
            response_format = {'type': 'json_schema', 'json_schema': {
                'name': 'azalea_result', 'strict': True, 'schema': cloud_schema(schema)}}
        body = {'model': self.model, 'max_completion_tokens': max_tokens,
                'store': False, 'response_format': response_format,
                'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
        started = time.monotonic()
        result = self.request('/chat/completions', timeout=90, body=body)
        choice = (result.get('choices') or [{}])[0]
        message = choice.get('message', {})
        if choice.get('finish_reason') != 'stop' or message.get('refusal'):
            raise ValueError('OpenAI did not complete the structured answer.')
        content = message.get('content')
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            raise ValueError('OpenAI did not return valid JSON.') from None
        return parsed, {'seconds': time.monotonic() - started, 'usage': result.get('usage', {}),
                        'model': result.get('model', self.model), 'raw_output': content}

    def complete_text(self, messages, max_tokens):
        body = {'model': self.model, 'max_completion_tokens': max_tokens,
                'store': False, 'messages': messages}
        started = time.monotonic()
        result = self.request('/chat/completions', timeout=90, body=body)
        choice = (result.get('choices') or [{}])[0]
        message = choice.get('message', {})
        content = message.get('content', '')
        if choice.get('finish_reason') != 'stop' or message.get('refusal') or not content.strip():
            raise ValueError('OpenAI did not complete the D4 profile.')
        return content, {'seconds': time.monotonic() - started, 'usage': result.get('usage', {}),
                         'model': result.get('model', self.model), 'raw_output': content}
