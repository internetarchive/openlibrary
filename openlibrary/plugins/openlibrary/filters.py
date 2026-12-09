"""
Filters used to check if a certain statistic should be recorded
"""

import logging
import re

logger = logging.getLogger("openlibrary.stats_filters")

import web

from openlibrary.utils.cookies import LOGIN_COOKIE_NAME


def all(**params):
    "Returns true for all requests"
    return True


def url(**params):
    logger.debug("Evaluate url '%s'" % web.ctx.path)
    return bool(re.search(params["pattern"], web.ctx.path))


def loggedin(**kw):
    """Returns True if any user is logged in."""
    # Assuming that presence of cookie is an indication of logged-in user.
    # Avoiding validation or calling site.get().get_user() as they are expensive.
    return LOGIN_COOKIE_NAME in web.cookies()


def not_loggedin(**kw):
    """Returns True if no user is logged in."""
    return not loggedin()
