"""The signed-out login dialog's server-side half: the archive.org third-party
sign-in frame (``shell/login_dialog.html.jinja``)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openlibrary.core.shell.request import ShellRequest


@dataclass(frozen=True)
class LoginDialogContext:
    """What ``<ol-login-dialog>`` needs from the server, for a signed-out visitor."""

    third_party_src: str = ""


def _third_party_src(req: ShellRequest) -> str:
    """archive.org's frame of third-party sign-in buttons (Google and the
    like), which posts S3 keys back to this origin: the frame the login page
    embeds (account/ia_thirdparty_logins.html), for the dialog."""
    from urllib.parse import urlencode

    from openlibrary.plugins.upstream.utils import get_ia_host

    origin = f"https://{req.host}{req.homepath}"
    return f"https://{get_ia_host(allow_dev=True)}/account/login.thirdparty.php?{urlencode({'origin': origin})}"


def build_login_dialog_context(req: ShellRequest) -> LoginDialogContext:
    from openlibrary.core.shell._util import _safe

    return LoginDialogContext(third_party_src=_safe(lambda: _third_party_src(req), ""))
