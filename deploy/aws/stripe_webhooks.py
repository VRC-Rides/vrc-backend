"""Creates the three Stripe TEST-mode webhooks for the private test site (called by up.sh).

Reads STRIPE_KEY (sk_test_ or rk_test_ only), API_DOMAIN and WANT (comma list of
platform,connect,accounts). Old copies of the same webhooks (marked vrcrides-staging) are
removed first, because Stripe shows a signing secret only when a webhook is created.
Prints `name=whsec_...` lines for up.sh to store in SSM; prints nothing else to stdout.
"""
import json
import os
import sys
import urllib.parse
import urllib.request

API = os.environ.get('STRIPE_API', 'https://api.stripe.com')
VERSION = '2026-12-16.endive'  # the version pinned by the stripe library in requirements.txt
MARK = 'vrcrides-staging'

PLATFORM_EVENTS = [
    'payment_intent.succeeded', 'payment_intent.amount_capturable_updated', 'payment_intent.payment_failed', 'payment_intent.canceled',
    'charge.failed', 'charge.updated', 'charge.dispute.created', 'charge.dispute.updated',
    'charge.dispute.closed', 'refund.created', 'refund.updated', 'refund.failed', 'charge.refund.updated',
]
CONNECT_EVENTS = ['account.updated', 'payout.failed']
ACCOUNT_EVENTS = [
    'v2.core.account.updated',
    'v2.core.account[configuration.recipient].capability_status_updated',
    'v2.core.account[configuration.recipient].updated',
    'v2.core.account[requirements].updated',
    'v2.core.account_link.returned',
]


def call(method, path, key, form=None, body=None):
    headers = {'Authorization': f'Bearer {key}', 'Stripe-Version': VERSION}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form, doseq=True).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    elif body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:300]
        sys.exit(f'Stripe refused {method} {path}: {exc.code} {detail}')


def classic(key, name, url, events, connect):
    for hook in call('GET', '/v1/webhook_endpoints?limit=100', key).get('data', []):
        if hook.get('metadata', {}).get('vrc') == f'{MARK}-{name}':
            call('DELETE', f"/v1/webhook_endpoints/{hook['id']}", key)
    form = [('url', url), ('description', f'VRC Rides test site ({name})'),
            ('metadata[vrc]', f'{MARK}-{name}')] + [('enabled_events[]', e) for e in events]
    if connect:
        form.append(('connect', 'true'))
    return call('POST', '/v1/webhook_endpoints', key, form=form)['secret']


def accounts(key, url):
    found = call('GET', '/v2/core/event_destinations?limit=100', key).get('data', [])
    for dest in found:
        if dest.get('name') == f'{MARK}-accounts':
            call('DELETE', f"/v2/core/event_destinations/{dest['id']}", key)
    made = call('POST', '/v2/core/event_destinations', key, body={
        'name': f'{MARK}-accounts', 'description': 'VRC Rides test site (accounts, thin events)',
        'type': 'webhook_endpoint', 'event_payload': 'thin', 'enabled_events': ACCOUNT_EVENTS,
        'webhook_endpoint': {'url': url}, 'include': ['webhook_endpoint.signing_secret'],
    })
    secret = (made.get('webhook_endpoint') or {}).get('signing_secret')
    if not secret:
        sys.exit('Stripe made the accounts destination but returned no signing secret.')
    return secret


def main():
    sys.stdout.reconfigure(newline='\n')  # no CR on Windows: the values go straight into SSM
    key = os.environ['STRIPE_KEY']
    if not key.startswith(('sk_test_', 'rk_test_')):
        sys.exit('Only a Stripe test-mode secret key is accepted.')
    base = f"https://{os.environ['API_DOMAIN']}/api/webhooks/stripe/"
    want = [w for w in os.environ.get('WANT', 'platform,connect,accounts').split(',') if w]
    for name in want:
        if name == 'platform':
            print(f'stripe-webhook-secret={classic(key, name, base, PLATFORM_EVENTS, False)}')
        elif name == 'connect':
            print(f'stripe-connect-webhook-secret={classic(key, name, base, CONNECT_EVENTS, True)}')
        elif name == 'accounts':
            print(f'stripe-accounts-webhook-secret={accounts(key, base + "accounts/")}')


if __name__ == '__main__':
    main()
