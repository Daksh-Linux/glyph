"""Documented Sign in with ChatGPT public-client protocol; no Codex credentials."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from glyph_workspace_store import WorkspaceError

ISSUER = 'https://auth.openai.com'
AUTHORIZE = ISSUER + '/api/accounts/authorize'
TOKEN = ISSUER + '/api/accounts/oauth/token'
REVOKE = ISSUER + '/api/accounts/oauth/revoke'
JWKS = ISSUER + '/.well-known/jwks.json'
RESOURCE = 'https://api.openai.com/v1'
SCOPES = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'
PLAN_SCOPE = 'chatgpt.tokens.use.direct'
CLIENT = re.compile(r'^[A-Za-z0-9_.:-]{1,256}$')


def auth_available():
    try:
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        return hasattr(jwt, 'PyJWKClient') and bool(rsa)
    except ImportError:
        return False


class IdentityVerifier:
    def __init__(self):
        import jwt
        self.jwt = jwt
        self.keys = jwt.PyJWKClient(JWKS, timeout=15)

    def __call__(self, token, client_id, nonce, subject=None):
        try:
            key = self.keys.get_signing_key_from_jwt(token).key
            claims = self.jwt.decode(token, key, algorithms=['RS256'], audience=client_id,
                                     issuer=ISSUER, leeway=15,
                                     options={'require': ['iss', 'aud', 'sub', 'exp', 'iat'] + (['nonce'] if nonce is not None else [])})
            if (not isinstance(claims['sub'], str) or not 0 < len(claims['sub']) <= 256
                    or (nonce is not None and (not isinstance(claims.get('nonce'), str)
                                              or not hmac.compare_digest(claims['nonce'], nonce)))
                    or (subject is not None and claims['sub'] != subject)):
                raise ValueError
            return claims
        except Exception:
            raise WorkspaceError('ChatGPT identity verification failed. Start sign-in again.', 400) from None


def provider_error(status, blob=b''):
    # Never expose provider bodies: they may contain credentials or private prompts.
    code = ''
    try:
        error = json.loads(blob).get('error', {})
        code = error.get('code', '') if isinstance(error, dict) else error
    except (ValueError, AttributeError):
        pass
    messages = {
        'subscription_sharing_user_not_eligible': 'This ChatGPT account or workspace is not eligible for plan usage.',
        'subscription_sharing_usage_limit_exceeded': 'Your ChatGPT plan usage limit was reached. Review usage in ChatGPT settings.',
        'subscription_sharing_usage_unavailable': 'ChatGPT plan usage is currently unavailable. Review your app permissions in ChatGPT settings.',
        'invalid_grant': 'This ChatGPT session expired or was revoked. Reconnect your account.',
    }
    message = messages.get(code) or {401: 'Reconnect your ChatGPT account.', 403: 'ChatGPT did not allow this request. Check account and app eligibility.',
                                   429: 'The ChatGPT usage limit was reached. Review usage in ChatGPT settings.'}.get(status, 'The ChatGPT request failed. Try again later.')
    return WorkspaceError(message, status if status in (401, 403, 429) else 502)


class PlanOAuth:
    def __init__(self, verifier=None, opener=None):
        self.verify = verifier or IdentityVerifier()
        self.opener = opener or urlopen

    def json(self, url, data=None, token=None, form=False):
        headers = {'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json'}
        if token: headers['Authorization'] = 'Bearer ' + token
        payload = (urlencode(data).encode() if form else json.dumps(data).encode()) if data is not None else None
        try:
            with self.opener(Request(url, data=payload, headers=headers), timeout=30) as response:
                blob = response.read(2 * 1024 * 1024 + 1)
            if len(blob) > 2 * 1024 * 1024: raise ValueError
            return json.loads(blob) if blob else {}
        except HTTPError as error:
            raise provider_error(error.code, error.read(8192)) from None
        except (OSError, ValueError):
            raise WorkspaceError('ChatGPT could not be reached. No account changes were made.', 502) from None

    def authorization(self, host_id, redirect, nonce, client_id=None):
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        params = {'client_id': client_id or 'dynamic_agent_client', 'ext_agent_host_id': host_id,
                  'response_type': 'code', 'redirect_uri': redirect, 'scope': SCOPES, 'resource': RESOURCE,
                  'state': state, 'nonce': nonce, 'code_challenge_method': 'S256', 'code_challenge': challenge}
        if not client_id: params['agent_name_hint'] = 'Glyph'
        return AUTHORIZE + '?' + urlencode(params), {'state': state, 'verifier': verifier, 'nonce': nonce,
                                                    'redirect_uri': redirect, 'client_id': client_id}

    def exchange(self, transaction, query, subject=None):
        # parse_qs gives lists; duplicate fields must not silently choose a value.
        def field(key):
            values = query.get(key, [])
            if not isinstance(values, list) or len(values) > 1: raise WorkspaceError('Invalid sign-in callback.')
            return values[0] if values else None
        state = field('state')
        if not isinstance(state, str) or not hmac.compare_digest(state, transaction['state']):
            raise WorkspaceError('Sign-in state did not match. Start again.')
        if field('error'): raise WorkspaceError('ChatGPT sign-in was declined or incomplete.')
        issued, code = field('client_id'), field('code')
        selected = transaction.get('client_id')
        if selected and issued and issued != selected: raise WorkspaceError('The selected ChatGPT registration changed.')
        client = selected or issued
        if not isinstance(client, str) or not CLIENT.fullmatch(client) or client == 'dynamic_agent_client' or not code or len(code) > 4096:
            raise WorkspaceError('ChatGPT did not complete client registration.')
        result = self.json(TOKEN, {'grant_type': 'authorization_code', 'client_id': client, 'code': code,
                                  'code_verifier': transaction['verifier'], 'redirect_uri': transaction['redirect_uri'],
                                  'resource': RESOURCE}, form=True)
        return self.validate_credentials(dict(result, client_id=client), transaction['nonce'], subject)

    def validate_credentials(self, record, nonce, subject=None):
        client = record.get('client_id')
        if not isinstance(client, str) or not CLIENT.fullmatch(client) or client == 'dynamic_agent_client':
            raise WorkspaceError('Invalid ChatGPT registration.')
        for key in ('access_token', 'id_token'):
            if not isinstance(record.get(key), str) or not 10 <= len(record[key]) <= 32000:
                raise WorkspaceError('ChatGPT returned incomplete credentials.')
        if not isinstance(record.get('token_type'), str) or record['token_type'].lower() != 'bearer': raise WorkspaceError('Unsupported ChatGPT credential type.')
        claims = self.verify(record['id_token'], client, nonce, subject)
        scopes = record.get('scope', '')
        if not isinstance(scopes, str) or len(scopes) > 2048: raise WorkspaceError('Invalid ChatGPT permissions.')
        expiry = record.get('expires_in')
        if type(expiry) not in (int, float) or not 0 < expiry <= 86400: raise WorkspaceError('Invalid credential expiry.')
        refresh = record.get('refresh_token')
        if refresh is not None and (not isinstance(refresh, str) or not 10 <= len(refresh) <= 32000): raise WorkspaceError('Invalid renewable session.')
        account = {k: claims[k] for k in ('name', 'email') if isinstance(claims.get(k), str) and len(claims[k]) <= 254}
        return {k: record[k] for k in ('client_id', 'access_token', 'refresh_token', 'id_token', 'token_type', 'scope', 'expires_in') if k in record} | {
            'issuer': ISSUER, 'subject': claims['sub'], 'account': account, 'expires_at': time.time() + expiry}

    def models(self, token):
        result = self.json(RESOURCE + '/models', token=token)
        return [{'slug': item['slug'], 'display_name': item.get('display_name', item['slug'])[:120]}
                for item in result.get('models', []) if isinstance(item, dict) and item.get('visibility') == 'list'
                and isinstance(item.get('slug'), str) and CLIENT.fullmatch(item['slug'])
                and isinstance(item.get('display_name', item['slug']), str)]

    def complete(self, token, body):
        payload = {k: body[k] for k in ('model', 'instructions', 'input', 'text', 'tools', 'tool_choice') if k in body}
        if isinstance(payload.get('input'), str): payload['input'] = [{'role': 'user', 'content': payload['input']}]
        payload.update(store=False, stream=True)
        request = Request(RESOURCE + '/responses', data=json.dumps(payload).encode(), headers={
            'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json', 'Accept': 'text/event-stream'})
        try:
            with self.opener(request, timeout=90) as response:
                event, total = [], 0
                output_items, text_parts = {}, {}
                while True:
                    line = response.readline(131073)
                    total += len(line)
                    if len(line) > 131072 or total > 4 * 1024 * 1024: raise WorkspaceError('ChatGPT response was too large.', 502)
                    if not line: break
                    if line.strip():
                        if line.startswith(b'data:'): event.append(line[5:].strip())
                        continue
                    if not event: continue
                    raw = b'\n'.join(event); event = []
                    if raw == b'[DONE]': continue
                    value = json.loads(raw)
                    if not isinstance(value, dict): raise ValueError
                    kind = value.get('type')
                    if kind in ('response.output_item.done', 'response.output_text.delta', 'response.output_text.done'):
                        index = value.get('output_index', 0)
                        if type(index) is not int or index < 0: raise ValueError
                        if kind == 'response.output_item.done':
                            if not isinstance(value.get('item'), dict): raise ValueError
                            output_items[index] = value['item']
                        else:
                            content = value.get('content_index', 0)
                            if type(content) is not int or content < 0: raise ValueError
                            text = value.get('delta' if kind.endswith('.delta') else 'text')
                            if not isinstance(text, str): raise ValueError
                            key = (index, content)
                            text_parts[key] = text_parts.get(key, '') + text if kind.endswith('.delta') else text
                    if kind == 'response.completed':
                        result = value['response']
                        if not isinstance(result, dict): raise ValueError
                        # Some plan streams leave output empty in their terminal metadata.
                        # Publish streamed items only after completion is confirmed.
                        if not result.get('output'):
                            for index in sorted({key[0] for key in text_parts}):
                                if index not in output_items:
                                    output_items[index] = {'type': 'message', 'role': 'assistant', 'content': [
                                    {'type': 'output_text', 'text': text_parts[key]}
                                    for key in sorted(text_parts) if key[0] == index]}
                            result['output'] = [output_items[i] for i in sorted(output_items)]
                        return result
                    if value.get('type') in ('response.failed', 'response.incomplete', 'error'):
                        raise provider_error(502, json.dumps(value.get('response', value)).encode())
            raise WorkspaceError('ChatGPT stopped before confirming completion. Retry your message.', 502)
        except HTTPError as error:
            raise provider_error(error.code, error.read(8192)) from None
        except (OSError, ValueError, KeyError):
            raise WorkspaceError('The ChatGPT connection was interrupted. Retry your message.', 502) from None
