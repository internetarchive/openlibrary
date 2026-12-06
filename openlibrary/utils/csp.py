"""The Content-Security-Policy that HTML pages are sent with, in report-only mode.

Browsers block nothing. They log each script the policy would block to the console and
fire a `securitypolicyviolation` event, so inline JS shows up as a problem in DevTools
and in browser tests. There is no report-uri, so nothing is sent anywhere.
"""

HEADER = "Content-Security-Policy-Report-Only"

SCRIPT_SOURCES = (
    "'self'",
    # Matomo's Tag Manager container (apollo), and donate.js when ?dev_host= points at an IA host.
    "https://*.archive.org",
    # reCAPTCHA on the signup form loads from recaptcha.net, then pulls its code from gstatic.
    "https://www.recaptcha.net",
    "https://www.gstatic.com",
)

POLICY = "; ".join(
    [
        f"script-src {' '.join(SCRIPT_SOURCES)}",
        "object-src 'none'",
        "base-uri 'self'",
    ]
)


def applies_to(content_type: str | None) -> bool:
    """Whether a response with this Content-Type gets the policy; None means none was set."""
    if content_type is None:
        return True
    return content_type.split(";")[0].strip().lower() == "text/html"
