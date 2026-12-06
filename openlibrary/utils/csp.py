"""The report-only Content-Security-Policy sent with every response.

Browsers block nothing. On the pages they render, they log each script the policy would block
to the console and fire a `securitypolicyviolation` event, so inline JS shows up in DevTools
and in browser tests. There is no report-uri, so nothing is sent anywhere.
"""

HEADER = "Content-Security-Policy-Report-Only"

# *.archive.org: Matomo's container (apollo), and donate.js when ?dev_host= names an IA host.
# reCAPTCHA on the signup form loads from recaptcha.net, then pulls its code from gstatic.
POLICY = "script-src 'self' https://*.archive.org https://www.recaptcha.net https://www.gstatic.com; object-src 'none'; base-uri 'self'"
