"""One place that turns an event and its context into the subject, the plain text and the HTML of an email.

Used for real sending (tasks.deliver_notification) and for the QA samples, so both look exactly the same."""

from .emails import button_label, facts_from_context, insert_facts_text, prepare, render
from .facts import enrich
from .html_email import build_html


def compose_parts(event: str, ctx: dict, *, user=None, link_fix=None, enrich_facts: bool = True) -> dict:
    """{subject, text, html, headers}. `user` lets the car photo, times and (only when allowed) the address be read
    from the booking (or the listing, or the saved search); `link_fix` rewrites links in the text (a guest's private
    trip link)."""
    if enrich_facts and user is not None:
        ctx = enrich(user, event, ctx)
    subject, body = render(event, ctx)
    if link_fix:
        body = link_fix(body)
    shown = prepare(ctx)
    facts = facts_from_context(shown, event)
    cars = shown.get('cars') or []
    unsubscribe = shown.get('unsubscribe_url') or ''
    html = build_html(subject, body, facts=facts, cars=cars, button_label=button_label(event, shown),
                      unsubscribe_url=unsubscribe)
    headers = {}
    if unsubscribe:
        # One-click unsubscribe (RFC 8058) for saved-search emails only; booking and security emails never get it.
        headers = {'List-Unsubscribe': f'<{unsubscribe}>', 'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click'}
    text = insert_facts_text(body, facts, cars)
    if unsubscribe:
        text += f'\n\nStop emails for this saved search: {unsubscribe}'
    return {'subject': subject, 'text': text, 'html': html, 'headers': headers}


def compose(event: str, ctx: dict, *, user=None, link_fix=None, enrich_facts: bool = True) -> tuple[str, str, str]:
    """Returns (subject, text, html)."""
    parts = compose_parts(event, ctx, user=user, link_fix=link_fix, enrich_facts=enrich_facts)
    return parts['subject'], parts['text'], parts['html']
