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


# American spelling and one word per thing in text people read (emails, messages, labels, errors).
# Field names and stored values such as licence_required or 'cancelled' are not text and stay.
BRITISH = re.compile(r"(?<![\w.])([Ll]icences?|[Gg]earbox(?:es)?|[Oo]dometer|[Cc]ancell(?:ed|ing)"
                     r"|[Cc]olours?|[Ff]avourites?)(?![\w:])")
# Payment internals (log lines only) are out of scope for wording changes.
TEXT_APPS = [a for a in APPS if a != 'payments']


def _visible_strings(path):
    """Sentences in string literals (not docstrings) of a .py file, or every line of a template."""
    import io
    import tokenize
    src = path.read_text(encoding='utf-8')
    if path.suffix != '.py':
        yield from enumerate(src.splitlines(), 1)
        return
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.STRING and ' ' in tok.string and not tok.string.lstrip('rbfuRBFU').startswith(('"""', "'''")):
            yield tok.start[0], tok.string
        elif tok.type == getattr(tokenize, 'FSTRING_MIDDLE', None) and ' ' in tok.string:
            yield tok.start[0], tok.string


class AmericanWordingTests(SimpleTestCase):
    def test_american_spelling_in_visible_text(self):
        base = Path(settings.BASE_DIR)
        found = []
        for app in TEXT_APPS:
            for path in (base / app).rglob('*'):
                if path.suffix not in {'.py', '.html', '.txt'} or path.name.startswith('tests') \
                        or 'migrations' in path.parts:
                    continue
                for n, text in _visible_strings(path):
                    for m in BRITISH.finditer(text):
                        found.append(f'{path.relative_to(base)}:{n}: {m.group(0)}')
        self.assertEqual(found, [], 'Use license, Transmission, Mileage, canceled:\n' + '\n'.join(found))
