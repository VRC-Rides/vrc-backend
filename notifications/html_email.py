"""HTML version of every user-facing email.

The plain-text body stays the source of truth (and is still sent as the text part).
This module turns it into one shared, table-based, inline-styled layout
(``emails/base.html``, in the site's colors): the VRC Rides badge with the name as text beside it, paragraphs, an
optional details box (car or listing photo, title, rows), an optional list of cars, one clear button for the main
link, and a short footer that says why the email was sent. Every image has alt text and the email reads fully
without images. Light and dark color schemes.
"""

import re
from urllib.parse import urlparse

from django.conf import settings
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
    ("/trip/", "Open your trip"),
    ("/login", "Log in"),
    ("/dashboard/settings", "Open settings"),
    ("/forgot-password", "Reset password"),
    ("/vehicles", "Browse cars"),
    ("/buy", "View similar cars"),
    ("/admin", "Open in admin"),
)

# The long "copy this link" line is only for links people must be able to open by hand: confirming the address,
# resetting the password and a guest's private trip link.
_COPY_LINK = ("/verify-email", "/reset-password", "/trip/")

FOOTER_ACCOUNT = "You are receiving this email because this address was used for a VRC Rides account."
FOOTER_ACTIVITY = ("You are receiving this email because of activity on your VRC Rides account, "
                   "such as a booking, an offer or a message.")


def _label_for(url: str) -> str:
    path = urlparse(url).path
    for prefix, label in _LABELS:
        if path.startswith(prefix):
            return label
    return "Open VRC Rides"


def _is_ours(url: str) -> bool:
    """True only for links to the VRC Rides site itself (scheme and host of FRONTEND_BASE_URL).
    Email bodies can include text other people wrote (a message preview, a listing title), so
    any other URL is shown as plain text, never as a link or the button."""
    ours = urlparse(getattr(settings, "FRONTEND_BASE_URL", "") or "")
    theirs = urlparse(url)
    return bool(ours.netloc) and (theirs.scheme, theirs.netloc.lower()) == (ours.scheme, ours.netloc.lower())


def _link(url: str):
    return format_html('<a class="lnk" href="{}" style="color:#7D1A20;word-break:break-all;">{}</a>', url, url)


def _paragraph_html(text: str):
    """Escape one paragraph, keep line breaks, and turn links to the VRC Rides site into oxblood
    links. Other URLs stay as escaped plain text."""
    out, pos = [], 0
    for m in _URL.finditer(text):
        url = m.group(0).rstrip(".,;:)")
        if not _is_ours(url):
            continue
        out.append(format_html("{}", text[pos:m.start()]))
        out.append(_link(url))
        pos = m.start() + len(url)
    out.append(format_html("{}", text[pos:]))
    return mark_safe("".join(str(x) for x in out).replace("\n", "<br>"))


def logo_url() -> str:
    """The badge (PNG, served by the website), or '' when no site address is set."""
    explicit = getattr(settings, "EMAIL_LOGO_URL", "")
    if explicit:
        return explicit
    base = (getattr(settings, "FRONTEND_BASE_URL", "") or "").rstrip("/")
    return f"{base}/images/brand/email-badge.png" if base.startswith("http") else ""


def build_html(subject: str, body: str, *, footer_reason: str = FOOTER_ACTIVITY,
               button_label: str | None = None, facts: dict | None = None, cars: list | None = None,
               unsubscribe_url: str = "") -> str:
    paragraphs = [p.strip() for p in body.strip().split("\n\n") if p.strip()]
    if paragraphs and paragraphs[-1] in _SIGNOFF:
        paragraphs.pop()
    elif paragraphs and paragraphs[-1].endswith("\nVRC Rides"):
        paragraphs[-1] = paragraphs[-1][: -len("\nVRC Rides")].rstrip()
    elif paragraphs and paragraphs[-1].endswith("VRC Rides"):
        paragraphs[-1] = paragraphs[-1][: -len("VRC Rides")].rstrip()

    # The button is the LAST link to our own site: system links are appended after any text
    # other people wrote. Its label comes from the link path (or the caller), never from text.
    button_url, button_at = None, None
    for i, p in enumerate(paragraphs):
        for u in _URL.findall(p):
            u = u.rstrip(".,;:)")
            if _is_ours(u):
                button_url, button_at = u, i

    rendered = []
    facts_item = {"facts": True} if (facts or cars) else None
    for i, p in enumerate(paragraphs):
        if i == button_at:
            if facts_item:
                rendered.append(facts_item)
                facts_item = None
            rest = p.replace(button_url, "").strip().rstrip(":").strip()
            if rest:
                rendered.append({"html": _paragraph_html(rest)})
            rendered.append({"button": True})
            continue
        rendered.append({"html": _paragraph_html(p)})
    if facts_item:
        rendered.append(facts_item)
    context = {
        "facts": facts,
        "subject": subject,
        "preheader": re.sub(r"\s+", " ", paragraphs[1] if len(paragraphs) > 1 else subject)[:120],
        "paragraphs": rendered,
        "button_url": button_url,
        "button_label": button_label or (_label_for(button_url) if button_url else ""),
        "copy_link": bool(button_url) and any(p in urlparse(button_url).path for p in _COPY_LINK),
        "footer_reason": footer_reason,
        "cars": cars or [],
        "logo_url": logo_url(),
        "unsubscribe_url": unsubscribe_url,
    }
    return render_to_string("emails/base.html", context)
