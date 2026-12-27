"""Recapcha Input to use in web.py forms."""

import logging

import httpx2
import web

from infogami import config
from openlibrary.utils import server_timing

logger = logging.getLogger("openlibrary")

INVALIDATING_ERRORS = [
    "invalid-input-secret",
    "missing-input-secret",
    "missing-input-response",
    "invalid-input-response",
    "bad-request",
    "timeout-or-duplicate",
]


class Recaptcha(web.form.Input):
    def __init__(self, public_key, private_key):
        self.public_key = public_key
        self._private_key = private_key
        validator = web.form.Validator("Recaptcha failed", self.validate)

        web.form.Input.__init__(self, "recaptcha", validator)
        self.description = "Validator for recaptcha v2"
        self.help = ""

        self.error = None

    @property
    def script_url(self) -> str:
        return config.get("recaptcha_script_url")

    def validate(self, value=None):
        """web.py form Validator shim. Signup forms call this with the field value."""
        i = web.input()
        return self.validate_response(i.get("g-recaptcha-response"), web.ctx.ip)

    def validate_response(self, response=None, remoteip=None, fail_open=True):
        """`fail_open` decides the answer when Google can't be reached or replies with garbage."""

        def accept_error(error_codes: list[str]) -> bool:
            return not any(error in INVALIDATING_ERRORS for error in error_codes)

        url = config.get("recaptcha_url")
        params = {
            "secret": self._private_key,
            "response": response,
            "remoteip": remoteip,
        }
        params = {k: v for k, v in params.items() if v is not None}

        try:
            with server_timing.timed("recaptcha") as call:
                r = httpx2.get(url, params=params, timeout=3, follow_redirects=True)
                call.failed = r.status_code >= 500
            r.raise_for_status()
            data = r.json()
        except httpx2.HTTPError, ValueError:
            logger.exception("Recaptcha call failed: %s", "letting user through" if fail_open else "refusing")
            return fail_open

        if not data.get("success", False) and "error-codes" in data:
            logger.error(f"Recaptcha Error: {data['error-codes']}")
            return fail_open and accept_error(data["error-codes"])

        return data.get("success", "")
