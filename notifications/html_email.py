"""HTML version of every user-facing email.

The plain-text body stays the source of truth (and is still sent as the text part).
This module turns it into one shared, table-based, inline-styled layout
(``emails/base.html``): wordmark as text, paragraphs, one clear button for the main
link, and a short footer that says why the email was sent. No remote images.
"""

import re
from urllib.parse import urlparse

from django.template.loader import render_to_string
from django.utils.html import format_html
from django.utils.safestring import mark_safe

_URL = re.compile(r"https?://[^\s<>\"']+")
_SIGNOFF = {"— VRC Rides", "VRC Rides", "- VRC Rides"}

# link path prefix -> button label
_LABELS = (
    ("/reset-password", "Choose a new password"),
    ("/verify-email", "Confirm email address"),
    ("/booking/payment", "Complete payment"),
    ("/dashboard/bookings", "View booking"),
    ("/dashboard/messages", "Read message"),
    ("/dashboard/selling", "View offer"),
    ("/dashboard/buying", "View offers"),
    ("/dashboard/payouts", "View payouts"),
    ("/dashboard/my-cars", "Add a car"),
    ("/dashboard/identity", "Open verification"),
    ("/vehicles", "Browse cars"),
    ("/admin", "Open admin"),
)

FOOTER_ACCOUNT = "You are receiving this email because this address was used for a VRC Rides account."
FOOTER_ACTIVITY = ("You are receiving this email because of activity on your VRC Rides account, "
                   "such as a booking, an offer or a message.")


def _label_for(url: str) -> str:
    path = urlparse(url).path
    for prefix, label in _LABELS:
        if path.startswith(prefix):
            return label
    return "Open VRC Rides"


def _link(url: str):
    return format_html('<a href="{}" style="color:#801E23;word-break:break-all;">{}</a>', url, url)


def _paragraph_html(text: str):
    """Escape one paragraph, keep line breaks, and turn any further URLs into oxblood links."""
    out, pos = [], 0
    for m in _URL.finditer(text):
        out.append(format_html("{}", text[pos:m.start()]))
        url = m.group(0).rstrip(".,;:)")
        out.append(_link(url))
        pos = m.start() + len(url)
    out.append(format_html("{}", text[pos:]))
    return mark_safe("".join(str(x) for x in out).replace("\n", "<br>"))


def build_html(subject: str, body: str, *, footer_reason: str = FOOTER_ACTIVITY,
               button_label: str | None = None) -> str:
    paragraphs = [p.strip() for p in body.strip().split("\n\n") if p.strip()]
    if paragraphs and paragraphs[-1] in _SIGNOFF:
        paragraphs.pop()
    elif paragraphs and paragraphs[-1].endswith("\nVRC Rides"):
        paragraphs[-1] = paragraphs[-1][: -len("\nVRC Rides")].rstrip()
    elif paragraphs and paragraphs[-1].endswith("VRC Rides"):
        paragraphs[-1] = paragraphs[-1][: -len("VRC Rides")].rstrip()

    button_url, rendered = None, []
    for p in paragraphs:
        urls = [u.rstrip(".,;:)") for u in _URL.findall(p)]
        if urls and button_url is None:
            button_url = urls[0]
            rest = p.replace(urls[0], "").strip()
            lead = rest.rstrip(":").strip() if rest else ""
            if lead and "\n" not in lead and len(lead) <= 40 and not button_label:
                button_label = lead[:1].upper() + lead[1:]  # "Complete payment: <url>"
            elif rest:
                rendered.append({"html": _paragraph_html(rest)})
            rendered.append({"button": True})
            continue
        rendered.append({"html": _paragraph_html(p)})
    context = {
        "subject": subject,
        "preheader": re.sub(r"\s+", " ", paragraphs[1] if len(paragraphs) > 1 else subject)[:120],
        "paragraphs": rendered,
        "button_url": button_url,
        "button_label": button_label or (_label_for(button_url) if button_url else ""),
        "footer_reason": footer_reason,
    }
    return render_to_string("emails/base.html", context)
