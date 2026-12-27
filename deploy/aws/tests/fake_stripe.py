"""Tiny local stand-in for the Stripe webhook APIs used by stripe_webhooks.py (dry_run.sh only).

Refuses anything but a test key, and v2 creates without the signing-secret include.
Writes its port to $FAKE/stripe.port and a request log to $FAKE/stripe.log.
"""
import json
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

FAKE = os.environ['FAKE']
hooks, dests = {}, {}
count = [0]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self, method):
        with open(os.path.join(FAKE, 'stripe.log'), 'a') as log:
            log.write(f'{method} {self.path.split("?")[0]}\n')
        if not self.headers.get('Authorization', '').startswith('Bearer sk_test_'):
            return self.reply(401, {'error': 'test key needed'})
        if not self.headers.get('Stripe-Version'):
            return self.reply(400, {'error': 'Stripe-Version missing'})
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length).decode() if length else ''
        path = self.path.split('?')[0]
        if path == '/v1/webhook_endpoints' and method == 'GET':
            return self.reply(200, {'data': list(hooks.values())})
        if path == '/v1/webhook_endpoints' and method == 'POST':
            form = urllib.parse.parse_qs(raw)
            count[0] += 1
            hook = {'id': f'we_{count[0]}', 'url': form['url'][0], 'connect': form.get('connect') == ['true'],
                    'enabled_events': form['enabled_events[]'], 'metadata': {'vrc': form['metadata[vrc]'][0]}}
            hooks[hook['id']] = hook
            return self.reply(200, dict(hook, secret=f'whsec_fake_{count[0]}'))
        if path.startswith('/v1/webhook_endpoints/') and method == 'DELETE':
            hooks.pop(path.rsplit('/', 1)[1], None)
            return self.reply(200, {'deleted': True})
        if path == '/v2/core/event_destinations' and method == 'GET':
            return self.reply(200, {'data': list(dests.values())})
        if path == '/v2/core/event_destinations' and method == 'POST':
            body = json.loads(raw)
            if body.get('event_payload') != 'thin' or 'webhook_endpoint.signing_secret' not in body.get('include', []):
                return self.reply(400, {'error': 'thin + include signing secret required'})
            count[0] += 1
            dest = {'id': f'ed_{count[0]}', 'name': body['name'], 'url': body['webhook_endpoint']['url'],
                    'enabled_events': body['enabled_events']}
            dests[dest['id']] = dest
            return self.reply(200, dict(dest, webhook_endpoint={'url': dest['url'],
                                                                'signing_secret': f'whsec_fake_{count[0]}'}))
        if path.startswith('/v2/core/event_destinations/') and method == 'DELETE':
            dests.pop(path.rsplit('/', 1)[1], None)
            return self.reply(200, {})
        if path == '/state':
            return self.reply(200, {'hooks': list(hooks.values()), 'dests': list(dests.values())})
        return self.reply(404, {'error': path})

    def do_GET(self):
        self.handle_any('GET')

    def do_POST(self):
        self.handle_any('POST')

    def do_DELETE(self):
        self.handle_any('DELETE')


server = HTTPServer(('127.0.0.1', 0), Handler)
with open(os.path.join(FAKE, 'stripe.port'), 'w') as f:
    f.write(str(server.server_port))
server.serve_forever()
