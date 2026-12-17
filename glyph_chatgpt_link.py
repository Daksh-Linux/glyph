#!/usr/bin/env python3
"""Link this open-source Glyph installation through a fresh local SIWC OAuth flow.

python glyph_chatgpt_link.py --server https://glyph.example --code CONNECTION_CODE
For an SSH-protected staging site add --ssh user@host --remote-port 8865.
Tokens stay in memory until their encrypted transport to Glyph; no Codex files read.
"""
import argparse
import hmac
import json
from pathlib import Path
import re
import shlex
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from glyph_plan_oauth import PlanOAuth
from glyph_plan_accounts import atomic_json
from glyph_workspace_store import WorkspaceError, safe_directory


class LinkTransport:
    def __init__(self, server, ssh=None, port=8865):
        parsed = urlparse(server)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
            raise ValueError('Use your Glyph HTTPS origin without a path or credentials.')
        if ssh and not re.fullmatch(r'[A-Za-z0-9_.@:-]+', ssh): raise ValueError('Invalid SSH destination.')
        if not 1 <= port <= 65535: raise ValueError('Invalid remote port.')
        self.server, self.ssh, self.port = server.rstrip('/'), ssh, port

    def call(self, path, data):
        if path not in ('/api/chatgpt/pair/metadata', '/api/chatgpt/pair/complete'):
            raise ValueError('Unsupported pairing request.')
        if self.ssh:
            # Payload and credentials travel on stdin, never a shell command line.
            script = ("import sys,json,http.client;v=json.load(sys.stdin);"
                      "c=http.client.HTTPConnection('127.0.0.1'," + str(self.port) + ",timeout=60);"
                      "c.request('POST',v['path'],json.dumps(v['data']),{'Content-Type':'application/json'});"
                      "r=c.getresponse();b=r.read();sys.stdout.buffer.write(b);sys.exit(0 if r.status==200 else 1)")
            result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10',
                                     self.ssh, 'python3 -c ' + shlex.quote(script)],
                                    input=json.dumps({'path': path, 'data': data}).encode(), capture_output=True, timeout=90)
            if result.returncode:
                raise WorkspaceError('The secure Glyph pairing request failed. Start a new connection code.')
            return json.loads(result.stdout)
        try:
            request = Request(self.server + path, data=json.dumps(data).encode(), headers={'Content-Type': 'application/json'})
            with urlopen(request, timeout=60) as response: return json.load(response)
        except Exception:
            raise WorkspaceError('Glyph could not accept this connection. Verify its address and start a new code.') from None


def run(args):
    transport = LinkTransport(args.server, args.ssh, args.remote_port)
    metadata = transport.call('/api/chatgpt/pair/metadata', {'code': args.code})
    folder = safe_directory(Path(args.state_dir))
    host = folder / 'host.json'
    if not host.exists(): atomic_json(host, {'ext_agent_host_id': 'urn:uuid:' + str(uuid.uuid4())})
    if host.is_symlink(): raise ValueError('Invalid host identifier file.')
    host_id = json.loads(host.read_text())['ext_agent_host_id']
    oauth = PlanOAuth()
    finished = threading.Event()
    result = {'ok': False}
    transaction = None
    callback_lock = threading.Lock()

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *values): pass  # Callback URLs contain single-use codes.
        def do_GET(self):
            nonlocal transaction
            uri = urlparse(self.path)
            if self.headers.get('Host') != '127.0.0.1:' + str(self.server.server_port) or uri.path != '/auth/callback':
                self.send_error(404); return
            query = parse_qs(uri.query, keep_blank_values=True)
            states = query.get('state', [])
            if not transaction or len(states) != 1 or not hmac.compare_digest(states[0], transaction['state']):
                self.send_error(403); return
            if not callback_lock.acquire(blocking=False): self.send_error(410); return
            try:
                credentials = oauth.exchange(transaction, query, metadata.get('subject'))
                linked = transport.call('/api/chatgpt/pair/complete', {'code': args.code, 'credentials': credentials})
                result.update(ok=True, plan_enabled=linked['plan_enabled'])
                message = 'Glyph is connected. Return to Glyph and refresh ChatGPT settings.' if linked['plan_enabled'] else 'Identity verified. ChatGPT plan permission was not granted; reconnect and enable plan usage.'
                status = 200
            except WorkspaceError as error:
                result['error'] = str(error);message = str(error);status = 400
            except Exception:
                result['error'] = 'Sign-in could not be completed.';message = result['error'];status = 400
            from html import escape
            body = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Glyph connection</title>'
                    '<style>body{font:18px system-ui;max-width:620px;margin:15vh auto;padding:24px;background:#14151b;color:#eceaf2}h1{color:#b6abf5}</style>'
                    '<h1>Glyph + ChatGPT</h1><p>' + escape(message) + '</p>').encode()
            finished.set()  # Completion must not depend on the browser keeping its socket open.
            self.send_response(status);self.send_header('Content-Type', 'text/html; charset=utf-8');self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Callback)
    redirect = 'http://127.0.0.1:' + str(server.server_port) + '/auth/callback'
    url, transaction = oauth.authorization(host_id, redirect, metadata['nonce'], metadata.get('client_id'))
    server_thread = threading.Thread(target=server.serve_forever, daemon=True);server_thread.start()
    # The start record contains only OAuth public parameters, never bearer/ID tokens.
    if args.start_file: atomic_json(Path(args.start_file), {'url': url, 'glyph_user': metadata['glyph_user']})
    print('Local sign-in listener ready for Glyph user ' + metadata['glyph_user'] + '.', flush=True)
    if not args.no_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        if not finished.wait(600): raise WorkspaceError('Sign-in timed out. Start a new connection code.')
        if args.result_file: atomic_json(Path(args.result_file), result)
        if not result['ok']: raise WorkspaceError(result.get('error', 'Connection failed.'))
        print('Glyph connection completed. Plan permission: ' + str(result['plan_enabled']) + '.', flush=True)
    finally:
        server.shutdown();server.server_close();server_thread.join(timeout=5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Connect your own ChatGPT plan to your self-hosted open-source Glyph installation.')
    parser.add_argument('--server', required=True);parser.add_argument('--code', required=True)
    parser.add_argument('--ssh');parser.add_argument('--remote-port',type=int,default=8865)
    parser.add_argument('--state-dir',default=str(Path(__file__).parent / '.glyph-client'))
    parser.add_argument('--start-file');parser.add_argument('--result-file');parser.add_argument('--no-browser',action='store_true')
    options = parser.parse_args()
    try: run(options)
    except WorkspaceError as error:
        print(str(error), flush=True);raise SystemExit(1)
