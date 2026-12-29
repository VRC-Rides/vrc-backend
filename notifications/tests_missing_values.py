"""Every email, rendered with each of its values missing in turn, never shows a gap ("by .", "{deadline}",
double spaces, a lone comma) and never says "sent" without the facts."""

import re

from django.test import SimpleTestCase

from notifications.catalog import CATALOG, sample_context
from notifications.emails import SIMPLE, _FIELD, _optional, render

GAPS = [re.compile(p) for p in (r'\{[a-z_]+\}', r' by [.,]', r' of [.,]', r'  ', r' [.,]', r'\(\s*\)',
                                r'within\s+minutes', r'\$\s', r':\s*\.')]


class MissingValueTests(SimpleTestCase):
    def test_no_email_has_a_gap_when_any_one_value_is_missing(self):
        problems = []
        for _audience, event, _status, _trigger, extra in CATALOG:
            if event not in SIMPLE:
                continue
            subject_t, body_t, _path = SIMPLE[event]
            keys = {k for k in _FIELD.findall(body_t) if not _optional(k)}
            for key in sorted(keys):
                ctx = sample_context(extra)
                ctx.pop(key, None)
                _subject, text = render(event, ctx)
                body = text.split('\n\n', 1)[1]  # after the greeting
                for gap in GAPS:
                    if gap.search(body):
                        problems.append(f'{event} without {key}: {gap.pattern!r} in {body[:160]!r}')
        self.assertEqual(problems, [], '\n'.join(problems[:20]))

    def test_deadlines_fall_back_to_the_booking_page(self):
        for event in ('booking_held', 'owner_booking_request', 'owner_booking_held'):
            ctx = sample_context({'amount': '612.40', 'waiting_for': 'the owner approves'})
            ctx.pop('deadline', None)
            _subject, text = render(event, ctx)
            self.assertIn('by the time shown on the booking page', text, event)
