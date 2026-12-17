"""Opt-in Web Push. Payloadless wake-ups keep note and message text off push services.

Uses RFC 8030 and RFC 8292 with the existing optional cryptography dependency.
Subscriptions and the VAPID signing key live only in Glyph's excluded users tree.
"""
from contextlib import contextmanager, closing
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, HTTPRedirectHandler, ProxyHandler, build_opener

from glyph_workspace_store import WorkspaceError, safe_database, safe_directory

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
except ImportError:
    ec = None
    hashes = serialization = utils = None


def encoded(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')


def endpoint(value):
    if not isinstance(value, str) or len(value) > 4096 or not value.isascii() or any(ord(c) < 33 for c in value):
        raise WorkspaceError('Invalid browser push subscription.')
    try:
        parsed = urlparse(value)
        host = parsed.hostname
        allowed = host in ('fcm.googleapis.com', 'updates.push.services.mozilla.com', 'web.push.apple.com')
        allowed = allowed or bool(host and host.endswith('.notify.windows.com'))
        if not allowed or parsed.scheme != 'https' or parsed.port not in (None, 443) or parsed.username or parsed.password or parsed.fragment or not parsed.path.startswith('/'):
            raise ValueError
    except ValueError:
        raise WorkspaceError('This browser push service is not supported.')
    return value


def device_session(user, cookies):
    # Store only a digest; cookies themselves never enter the push database.
    from http.cookies import SimpleCookie
    parsed = SimpleCookie()
    parsed.load(cookies)
    names = ('glyph_session',)
    tokens = '\0'.join(parsed[name].value for name in names if name in parsed)
    return hashlib.sha256((user + '\0' + tokens).encode()).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class PushService:
    def __init__(self, service, start_worker=True, sender=None):
        self.service = service
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.sender = sender or self.send
        self.key = None
        if ec is None:
            return
        self.root = safe_directory(Path(service.api.USERS_ROOT) / '.glyph-push')
        self.path = self.root / 'subscriptions.sqlite3'
        safe_database(self.path)
        key_path = self.root / 'vapid.pem'
        if key_path.is_symlink() or key_path.exists() and (not key_path.is_file() or key_path.stat().st_nlink != 1):
            raise WorkspaceError('Invalid push signing key storage.', 500)
        if not key_path.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
                stream.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        key_path.chmod(0o600)
        self.key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(self.key, ec.EllipticCurvePrivateKey) or not isinstance(self.key.curve, ec.SECP256R1):
            raise WorkspaceError('Invalid push signing key.', 500)
        with self.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS subscriptions (
                endpoint TEXT PRIMARY KEY, username TEXT NOT NULL, session TEXT NOT NULL,
                after INTEGER NOT NULL, keys TEXT NOT NULL DEFAULT '[]', expires INTEGER NOT NULL,
                retry INTEGER NOT NULL DEFAULT 0)''')
        if start_worker and os.environ.get('GLYPH_PUSH_WORKER') != '0':
            threading.Thread(target=self.worker, name='glyph-push', daemon=True).start()

    @contextmanager
    def db(self):
        with self.lock, closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    @property
    def public_key(self):
        return encoded(self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)) if self.key else ''

    def status(self):
        return {'available': bool(self.key), 'public_key': self.public_key}

    def state(self, user, cookies, data):
        if not self.key:
            return {'enabled': False}
        address = endpoint(data.get('endpoint'))
        with self.db() as db:
            row = db.execute('SELECT 1 FROM subscriptions WHERE endpoint=? AND username=? AND expires>?',
                             (address, user, int(time.time()*1000))).fetchone()
            if row:
                db.execute('UPDATE subscriptions SET session=?,expires=? WHERE endpoint=? AND username=?',
                           (device_session(user, cookies), int(time.time()*1000)+30*86400000, address, user))
        return {'enabled': bool(row)}

    def subscribe(self, user, cookies, data):
        if not self.key:
            raise WorkspaceError('Phone alerts are unavailable on this server.', 503)
        address = endpoint(data.get('endpoint'))
        now = int(time.time() * 1000)
        with self.db() as db:
            count = db.execute('SELECT COUNT(*) FROM subscriptions WHERE username=? AND endpoint!=?', (user, address)).fetchone()[0]
            if count >= 10:
                raise WorkspaceError('Phone alerts support up to ten browsers per account.')
            # An explicit enable action transfers this browser endpoint to its signed-in account.
            db.execute('''INSERT INTO subscriptions(endpoint,username,session,after,expires) VALUES (?,?,?,?,?)
                ON CONFLICT(endpoint) DO UPDATE SET username=excluded.username,session=excluded.session,
                after=excluded.after,expires=excluded.expires,keys='[]',retry=0''',
                (address, user, device_session(user, cookies), now, now + 30*86400000))
        return {'ok': True}

    def remove(self, user, data):
        if self.key:
            address = endpoint(data.get('endpoint'))
            with self.db() as db:
                db.execute('DELETE FROM subscriptions WHERE endpoint=? AND username=?', (address, user))
        return {'ok': True}

    def logout(self, user, cookies):
        if self.key:
            try:
                with self.db() as db:
                    db.execute('DELETE FROM subscriptions WHERE username=? AND session=?', (user, device_session(user, cookies)))
            except (sqlite3.Error, OSError):
                logging.warning('Glyph phone alerts could not be disabled during sign out.')

    def forget_user(self, user):
        if self.key:
            with self.db() as db:
                db.execute('DELETE FROM subscriptions WHERE username=?', (user,))

    def send(self, address):
        parsed = urlparse(endpoint(address))
        head = encoded(b'{"typ":"JWT","alg":"ES256"}')
        claims = encoded(json.dumps({'aud': parsed.scheme+'://'+parsed.netloc, 'exp': int(time.time())+3600,
                                     'sub': self.service.origin}, separators=(',', ':')).encode())
        unsigned = head+'.'+claims
        r, s = utils.decode_dss_signature(self.key.sign(unsigned.encode(), ec.ECDSA(hashes.SHA256())))
        token = unsigned+'.'+encoded(r.to_bytes(32, 'big')+s.to_bytes(32, 'big'))
        request = Request(address, data=b'', method='POST', headers={
            'Authorization': 'vapid t='+token+', k='+self.public_key,
            'TTL': '300', 'Urgency': 'normal', 'Topic': 'glyph-updates', 'Content-Length': '0'})
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=8) as response:
                return response.status
        except HTTPError as error:
            error.close()
            return error.code
        except OSError:
            return 503

    def test(self, user, data):
        address = endpoint(data.get('endpoint'))
        if not self.key:
            raise WorkspaceError('Phone alerts are unavailable.', 503)
        with self.db() as db:
            row = db.execute('SELECT 1 FROM subscriptions WHERE endpoint=? AND username=?', (address, user)).fetchone()
        if not row:
            raise WorkspaceError('Enable phone alerts on this browser first.', 404)
        if self.sender(address) not in (201, 202):
            raise WorkspaceError('The push service did not accept this alert. Try enabling alerts again.', 503)
        return {'ok': True, 'accepted': True}

    def deliver(self):
        now = int(time.time()*1000)
        with self.db() as db:
            db.execute('DELETE FROM subscriptions WHERE expires<?', (now,))
            rows = db.execute('SELECT * FROM subscriptions WHERE retry<=? ORDER BY retry,endpoint LIMIT 100', (now,)).fetchall()
        accounts = self.service.api.load_users()
        feeds = {}
        for row in rows:
            user, address = row['username'], row['endpoint']
            if user not in accounts:
                with self.db() as db:db.execute('DELETE FROM subscriptions WHERE username=?', (user,))
                continue
            if user not in feeds:
                feeds[user] = self.service.work.notification_feed(user)['notifications']
            keys = json.loads(row['keys'])
            fresh = [item for item in feeds[user] if not item['seen'] and item['created'] >= row['after']
                     and [item['workspace'], item['id']] not in keys]
            if not fresh:
                with self.db() as db:
                    db.execute('UPDATE subscriptions SET retry=? WHERE endpoint=? AND username=?', (now+20000, address, user))
                continue
            status = self.sender(address)
            with self.db() as db:
                if status in (404, 410):
                    db.execute('DELETE FROM subscriptions WHERE endpoint=? AND username=?', (address, user))
                elif status in (201, 202):
                    after = max(item['created'] for item in fresh)
                    latest = [[item['workspace'], item['id']] for item in fresh if item['created'] == after]
                    if after == row['after']:latest += keys
                    db.execute('UPDATE subscriptions SET after=?,keys=?,retry=? WHERE endpoint=? AND username=? AND session=?',
                               (after, json.dumps(latest), now+20000, address, user, row['session']))
                else:
                    db.execute('UPDATE subscriptions SET retry=? WHERE endpoint=? AND username=?', (now+300000, address, user))

    def worker(self):
        while not self.stop.wait(20):
            try:
                self.deliver()
            except Exception:
                # Never log endpoints, cookies, signing keys, or notification text.
                logging.warning('Glyph phone alerts could not refresh; will retry.')
