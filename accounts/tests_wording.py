"""People always "log in" on VRC Rides: no "sign in" wording in app code, messages or emails."""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

APPS = ['accounts', 'adminops', 'assets', 'core', 'insurance', 'marketplace', 'messaging', 'notifications',
        'organizations', 'payments', 'trips', 'users', 'vrcrides']
SIGN_IN = re.compile(r'sign[ -]?in\b|signed in', re.IGNORECASE)


class LogInWordingTests(SimpleTestCase):
    def test_no_sign_in_wording(self):
        base = Path(settings.BASE_DIR)
        found = []
        for app in APPS:
            for path in (base / app).rglob('*'):
                if path.suffix not in {'.py', '.html', '.txt'} or path.name.startswith('tests') \
                        or 'migrations' in path.parts:
                    continue
                for n, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                    if SIGN_IN.search(line):
                        found.append(f'{path.relative_to(base)}:{n}: {line.strip()}')
        self.assertEqual(found, [], 'Use "log in" wording:\n' + '\n'.join(found))
