"""One place that turns an event and its context into the subject, the plain text and the HTML of an email.

Used for real sending (tasks.deliver_notification) and for the QA samples, so both look exactly the same."""

from .emails import facts_from_context, insert_facts_text, render
from .facts import enrich
from .html_email import build_html


def compose(event: str, ctx: dict, *, user=None, link_fix=None, enrich_facts: bool = True) -> tuple[str, str, str]:
    """Returns (subject, text, html). `user` lets the car photo, times and (only when allowed) the address be read
    from the booking; `link_fix` rewrites links in the text (a guest's private trip link)."""
    if enrich_facts and user is not None:
        ctx = enrich(user, event, ctx)
    subject, body = render(event, ctx)
    if link_fix:
        body = link_fix(body)
    # render() prepares the context (money, dates); build the facts block from the same prepared values.
    facts = facts_from_context(ctx)
    return subject, insert_facts_text(body, facts), build_html(subject, body, facts=facts)
