"""Stop emails for one saved search, from the link in the email, without logging in.

GET shows a short page with one button (mail scanners open links, so a plain visit never changes anything).
POST turns the alerts off: from that button, or from the mail app's one-click unsubscribe (RFC 8058)."""

from django.http import HttpResponse
from django.utils.html import escape
from django.views.decorators.csrf import csrf_exempt

from .facts import read_unsubscribe

_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<meta name="color-scheme" content="light dark"><title>{title} | VRC Rides</title>
<style>
body{{margin:0;font-family:Archivo,Helvetica,Arial,sans-serif;font-size:1rem;line-height:1.55;background:#fff;color:#1B1715}}
main{{max-width:36rem;margin:0 auto;padding:2rem 1.25rem}}
.brand{{border-top:6px solid #5A1217;padding:1rem 0;border-bottom:1px solid #D9D3CD;font-family:Besley,Georgia,serif;font-size:1.375rem}}
h1{{font-family:Besley,Georgia,serif;font-weight:500;font-size:1.5rem;margin:1.5rem 0 .5rem}}
button{{font:inherit;font-weight:600;background:#7D1A20;color:#fff;border:0;border-radius:3px;padding:.8rem 1.6rem;cursor:pointer}}
a{{color:#7D1A20}}
@media (prefers-color-scheme: dark){{body{{background:#16120F;color:#F1ECE6}}.brand{{border-bottom-color:#3A322D}}a{{color:#E8878C}}button{{background:#A02B32}}}}
</style></head><body><main><div class="brand">VRC Rides</div><h1>{title}</h1>{body}</main></body></html>"""


def _page(title: str, body: str, status: int = 200) -> HttpResponse:
    return HttpResponse(_PAGE.format(title=escape(title), body=body), status=status)


@csrf_exempt
def stop_saved_search(request):
    from marketplace.models import SavedSearch

    token = request.GET.get('t') or request.POST.get('t') or ''
    saved_id = read_unsubscribe(token)
    saved = SavedSearch.objects.filter(pk=saved_id).first() if saved_id else None
    if saved is None:
        return _page('This link does not work',
                     '<p>The saved search may have been deleted already. You can manage saved searches in your '
                     'account settings, or write to vrcrides@gmail.com.</p>', status=404)
    name = escape(saved.name or 'your saved search')
    if request.method == 'POST':
        if saved.alerts_enabled:
            saved.alerts_enabled = False
            saved.save(update_fields=['alerts_enabled'])
        return _page('Emails stopped',
                     f'<p>You will no longer get emails about new cars for &ldquo;{name}&rdquo;. The saved search '
                     'itself is kept; you can turn its emails back on in your account.</p>')
    return _page('Stop these emails?',
                 f'<p>Stop emails about new cars for your saved search &ldquo;{name}&rdquo;?</p>'
                 f'<form method="post"><input type="hidden" name="t" value="{escape(token)}">'
                 '<button type="submit">Stop these emails</button></form>')
