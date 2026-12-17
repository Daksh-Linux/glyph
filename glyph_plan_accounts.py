"""Private, per-Glyph-user ChatGPT registrations for a self-hosted OSS installation."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
import uuid

from glyph_workspace_store import WorkspaceError, safe_directory
from glyph_plan_oauth import PlanOAuth, PLAN_SCOPE, TOKEN, REVOKE, RESOURCE, auth_available

USER = re.compile(r'^[a-z0-9_-]{3,20}$')
ID = re.compile(r'^[a-f0-9]{32}$')


def atomic_json(path, value):
    if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise WorkspaceError('ChatGPT credential storage is unavailable.', 500)
    temporary = path.with_name('.' + secrets.token_hex(16) + '.tmp')
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(value, stream); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        temporary.unlink(missing_ok=True)


class PlanAccounts:
    def __init__(self, users_root, oauth=None, enabled=None):
        self.enabled = (os.environ.get('GLYPH_CHATGPT_MODE') == 'self_hosted_oss') if enabled is None else enabled
        self.root = safe_directory(Path(users_root) / '.glyph-plan')
        self.lock = threading.RLock()
        self.pairs, self.locks = {}, {}
        self.epochs = {}
        self.oauth = oauth or (PlanOAuth() if auth_available() else None)
        host = self.root / 'host.json'
        if not host.exists(): atomic_json(host, {'ext_agent_host_id': 'urn:uuid:' + str(uuid.uuid4())})
        self.host_id = self.read(host)['ext_agent_host_id']

    @staticmethod
    def read(path):
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise WorkspaceError('ChatGPT credential storage is unavailable.', 500)
        return json.loads(path.read_text(encoding='utf-8'))

    def folder(self, user):
        if not isinstance(user, str) or not USER.fullmatch(user): raise WorkspaceError('Sign in to Glyph first.', 401)
        return safe_directory(self.root / user)

    def index(self, user):
        path = self.folder(user) / 'index.json'
        return self.read(path) if path.exists() else {'active': None, 'profiles': []}

    def profile(self, user, profile_id):
        if not isinstance(profile_id, str) or not ID.fullmatch(profile_id) or profile_id not in self.index(user)['profiles']:
            raise WorkspaceError('ChatGPT registration not found.', 404)
        return self.read(self.folder(user) / (profile_id + '.json'))

    def ready(self):
        if not self.enabled or not self.oauth:
            raise WorkspaceError('Enable the self-hosted open-source ChatGPT integration and install requirements-chatgpt.txt.', 503)

    def status(self, user):
        with self.lock:
            index = self.index(user)
            profiles = []
            for profile_id in index['profiles']:
                record = self.profile(user, profile_id)
                profiles.append({'id': profile_id, 'label': record['label'], 'plan_enabled': PLAN_SCOPE in record['scope'].split(),
                                 'active': profile_id == index['active'], 'connected': bool(record.get('access_token'))})
            active = self.profile(user, index['active']) if index['active'] else None
            return {'enabled': bool(self.enabled and self.oauth), 'profiles': profiles, 'active': index['active'],
                    'connected': bool(active and active.get('access_token')),
                    'plan_enabled': bool(active and PLAN_SCOPE in active['scope'].split()),
                    'models': active.get('models', []) if active else [],
                    'generation': active.get('generation') if active else None,
                    'storage': 'private server credential files; never browser storage',
                    'usage_url': 'https://chatgpt.com/settings/usage'}

    def begin_pair(self, user, selected=None):
        self.ready()
        with self.lock:
            previous = self.profile(user, selected) if selected else None
            self.pairs = {k: v for k, v in self.pairs.items() if v['expires'] > time.monotonic()}
            if sum(v['user'] == user for v in self.pairs.values()) >= 4:
                raise WorkspaceError('Finish an existing connection attempt or wait ten minutes.', 429)
            code = secrets.token_urlsafe(32)
            self.pairs[hashlib.sha256(code.encode()).hexdigest()] = {
                'user': user, 'nonce': secrets.token_urlsafe(32), 'expires': time.monotonic() + 600,
                'selected': selected, 'client_id': previous['client_id'] if previous else None,
                'subject': previous['subject'] if previous else None,
                'generation': previous['generation'] if previous else None, 'epoch': self.epochs.get(user, 0)}
            return {'code': code, 'expires_in': 600}

    def pairing(self, code):
        if not isinstance(code, str) or not 32 <= len(code) <= 100: raise WorkspaceError('Connection code is invalid or expired.', 404)
        key = hashlib.sha256(code.encode()).hexdigest()
        pair = self.pairs.get(key)
        if not pair or pair['expires'] <= time.monotonic(): raise WorkspaceError('Connection code is invalid or expired.', 404)
        return key, pair

    def pair_metadata(self, code):
        self.ready()
        with self.lock:
            _, pair = self.pairing(code)
            return {k: pair[k] for k in ('nonce', 'client_id', 'subject')} | {'vm_host_id': self.host_id, 'glyph_user': pair['user']}

    def finish_pair(self, code, credentials):
        self.ready()
        with self.lock:
            key, pair = self.pairing(code)
            # Consume before validation; a failed callback needs a new link code.
            del self.pairs[key]
        if not isinstance(credentials, dict): raise WorkspaceError('Invalid ChatGPT credential transfer.')
        if pair['client_id'] and credentials.get('client_id') != pair['client_id']:
            raise WorkspaceError('The selected ChatGPT registration changed.')
        record = self.oauth.validate_credentials(credentials, pair['nonce'], pair['subject'])
        models = self.oauth.models(record['access_token']) if PLAN_SCOPE in record['scope'].split() else []
        profile_id = pair['selected'] or uuid.uuid4().hex
        with self.profile_lock(pair['user'], profile_id), self.lock:
            if self.epochs.get(pair['user'], 0) != pair['epoch']:
                raise WorkspaceError('This Glyph account changed. Start a new connection.', 409)
            index = self.index(pair['user'])
            # Reauthorization updates only the selected registration, never another one.
            if pair['selected'] and self.profile(pair['user'], profile_id)['generation'] != pair['generation']:
                raise WorkspaceError('This ChatGPT registration changed. Start a new connection.', 409)
            label = record['account'].get('email') or record['account'].get('name') or 'ChatGPT account'
            record.update(id=profile_id, label=label + ' · ' + record['client_id'][-6:],
                          generation=secrets.token_hex(16), models=models, ext_agent_host_id=self.host_id)
            atomic_json(self.folder(pair['user']) / (profile_id + '.json'), record)
            if profile_id not in index['profiles']: index['profiles'].append(profile_id)
            index['active'] = profile_id
            atomic_json(self.folder(pair['user']) / 'index.json', index)
        return {'ok': True, 'profile_id': profile_id, 'plan_enabled': PLAN_SCOPE in record['scope'].split()}

    def select(self, user, profile_id):
        self.ready()
        with self.lock:
            self.profile(user, profile_id)
            index = self.index(user); index['active'] = profile_id
            atomic_json(self.folder(user) / 'index.json', index)
        return self.status(user)

    def snapshot(self, user):
        self.ready()
        with self.lock:
            profile_id = self.index(user)['active']
            if not profile_id: raise WorkspaceError('Connect your ChatGPT account first.', 409)
            return profile_id, self.profile(user, profile_id)

    def profile_lock(self, user, profile_id):
        with self.lock:
            return self.locks.setdefault((user, profile_id), threading.RLock())

    def renewable(self, user, profile_id):
        record = self.profile(user, profile_id)
        if not record.get('access_token') or PLAN_SCOPE not in record['scope'].split():
            raise WorkspaceError('Enable ChatGPT plan usage for this registration, or reconnect it.', 409)
        if record['expires_at'] > time.time() + 90: return record
        if not record.get('refresh_token'): raise WorkspaceError('Reconnect your ChatGPT account.', 401)
        fresh = self.oauth.json(TOKEN, {'grant_type': 'refresh_token', 'client_id': record['client_id'],
                                       'refresh_token': record['refresh_token'], 'resource': RESOURCE}, form=True)
        if not isinstance(fresh.get('access_token'), str) or not isinstance(fresh.get('refresh_token'), str):
            raise WorkspaceError('ChatGPT did not renew this session. Reconnect it.', 401)
        if type(fresh.get('expires_in')) not in (int, float) or not 0 < fresh['expires_in'] <= 86400:
            raise WorkspaceError('Invalid renewed credential expiry.', 502)
        if fresh.get('id_token'): self.oauth.verify(fresh['id_token'], record['client_id'], None, record['subject'])
        for key in ('access_token', 'refresh_token', 'id_token', 'scope'):
            if key in fresh: record[key] = fresh[key]
        record['expires_at'] = time.time() + fresh['expires_in']
        atomic_json(self.folder(user) / (profile_id + '.json'), record)
        return record

    def bound_profile(self, user, profile_id, generation):
        active_id, active = self.snapshot(user)
        if active_id != profile_id or not generation or active['generation'] != generation:
            raise WorkspaceError('Your ChatGPT connection changed. Retry with the selected account.', 409)
        return active

    def complete(self, user, model, body, profile_id, generation):
        # The caller pins the account shown when its context was assembled.
        with self.profile_lock(user, profile_id):
            with self.lock:
                self.bound_profile(user, profile_id, generation)
            record = self.renewable(user, profile_id)
            if PLAN_SCOPE not in record['scope'].split():
                raise WorkspaceError('ChatGPT plan permission changed. Reconnect and enable plan usage.', 409)
            if model not in [m['slug'] for m in record['models']]: raise WorkspaceError('Choose an available ChatGPT model.')
            with self.lock:
                self.bound_profile(user, profile_id, generation)
            result = self.oauth.complete(record['access_token'], dict(body, model=model))
            with self.lock:
                self.bound_profile(user, profile_id, generation)
            return result

    def disconnect(self, user, profile_id):
        with self.profile_lock(user, profile_id):
            with self.lock: record = self.profile(user, profile_id)
            confirmed = True
            if record.get('refresh_token'):
                try:
                    self.oauth.json(REVOKE, {'token': record['refresh_token'], 'token_type_hint': 'refresh_token',
                                            'client_id': record['client_id']}, form=True)
                except WorkspaceError: confirmed = False
            with self.lock:
                # Keep the issued registration for returning sign-in, but erase credentials.
                for key in ('access_token', 'refresh_token', 'id_token', 'expires_at'):
                    record.pop(key, None)
                record.update(scope='', models=[], generation=secrets.token_hex(16))
                atomic_json(self.folder(user) / (profile_id + '.json'), record)
                self.pairs = {k: v for k, v in self.pairs.items()
                              if not (v['user'] == user and v['selected'] == profile_id)}
            return {'ok': True, 'remote_revocation_confirmed': confirmed}

    def forget_user(self, user):
        with self.lock:
            self.epochs[user] = self.epochs.get(user, 0) + 1
            self.pairs = {k: v for k, v in self.pairs.items() if v['user'] != user}
            profiles = list(self.index(user)['profiles'])
        for profile_id in profiles: self.disconnect(user, profile_id)
        with self.lock:
            for profile_id in profiles:
                (self.folder(user) / (profile_id + '.json')).unlink(missing_ok=True)
            (self.folder(user) / 'index.json').unlink(missing_ok=True)
