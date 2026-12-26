""" """

import base64
import datetime as dt
import hashlib
import hmac
import logging
import random
import secrets
import string
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Literal, TypedDict

import anyio
import requests
import web
from validate_email import validate_email

from infogami import config
from infogami.infobase.client import ClientException
from infogami.utils.view import public
from openlibrary.config import LOGIN_COOKIE_NAME
from openlibrary.core import app_metrics, helpers
from openlibrary.core.bestbook import Bestbook
from openlibrary.core.booknotes import Booknotes
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.edits import CommunityEditsQueue
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.observations import Observations
from openlibrary.core.ratings import Ratings
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.pd import get_pd_org
from openlibrary.settings import get_settings
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.request_context import site, web_ctx_ip

try:
    from simplejson.errors import JSONDecodeError
except ImportError:
    from json.decoder import JSONDecodeError  # type: ignore[misc, assignment]

if TYPE_CHECKING:
    from openlibrary.plugins.upstream.models import User

logger = logging.getLogger("openlibrary.account.model")


class OLAuthenticationError(Exception):
    pass


def append_random_suffix(text: str, limit: int = 9999) -> str:
    return f"{text}{random.randint(0, limit)}"


def valid_email(email: str) -> bool:
    return validate_email(email)


def sendmail(to: str, msg, cc=None) -> None:
    cc = cc or []
    if config.get("dummy_sendmail"):
        message = f"To: {to}\nFrom:{config.from_address}\nSubject: {msg.subject}\n\n{web.safestr(msg)}"

        print("sending email", message, file=web.debug)
    else:
        web.sendmail(
            config.from_address,
            to,
            subject=msg.subject.strip(),
            message=web.safestr(msg),
            cc=cc,
        )


def verify_hash(secret_key, text, hash) -> bool:
    """Verifies if the hash is generated"""
    salt = hash.split("$", 1)[0]
    return generate_hash(secret_key, text, salt) == hash


def generate_hash(secret_key, text, salt=None) -> str:
    if not isinstance(secret_key, bytes):
        secret_key = secret_key.encode("utf-8")
    salt = salt or hmac.HMAC(secret_key, str(random.random()).encode("utf-8"), hashlib.md5).hexdigest()[:5]
    hash = hmac.HMAC(secret_key, (salt + web.safestr(text)).encode("utf-8"), hashlib.md5).hexdigest()
    return f"{salt}${hash}"


def get_secret_key():
    return config.infobase["secret_key"]


def _get_fernet():
    from cryptography.fernet import Fernet

    key = base64.urlsafe_b64encode(hashlib.sha256(get_secret_key().encode()).digest())
    return Fernet(key)


def encrypt_s3_keys(access: str, secret: str) -> str:
    """Encrypt S3 access:secret into a Fernet token for cookie storage."""
    return _get_fernet().encrypt(f"{access}:{secret}".encode()).decode()


def decrypt_s3_keys(token: str) -> tuple[str, str]:
    """Decrypt a Fernet token back to (access, secret). Raises on invalid/tampered input."""
    plaintext = _get_fernet().decrypt(token.encode()).decode()
    access, secret = plaintext.split(":", 1)
    return access, secret


def encrypt_token(token: str) -> str:
    """Encrypt a single OAuth token for storage.

    Same Fernet key and pattern as :func:`encrypt_s3_keys` above -- one secret,
    one scheme. Deliberately *not* a digest: Open Library presents these tokens
    to a provider, so they have to come back out. Hashing is correct on the
    node, which verifies; wrong here, which sends.
    """
    return _get_fernet().encrypt(token.encode()).decode()


def decrypt_token(ciphertext: str) -> str:
    """Decrypt a token written by :func:`encrypt_token`.

    Raises ``cryptography.fernet.InvalidToken`` on tampered input or input
    encrypted under a rotated secret, like :func:`decrypt_s3_keys`.
    """
    return _get_fernet().decrypt(ciphertext.encode()).decode()


def parse_s3_cookie(s3_cookie: str | None) -> dict | None:
    """Decrypt an "s3" cookie value into {"access": ..., "secret": ...}.

    Returns None if there's no cookie, or it's tampered/stale.
    """
    if not s3_cookie:
        return None
    try:
        from cryptography.fernet import InvalidToken

        access, secret = decrypt_s3_keys(s3_cookie)
        return {"access": access, "secret": secret}
    except InvalidToken:
        return None


def create_verification_cookie_value() -> str:
    """Create a signed verification cookie value.

    Returns:
        str: Cookie value in format "vf/session_id,signature"
    """
    # Generate random session ID (server-side only)
    session_id = secrets.token_urlsafe(32)

    # Create the data portion
    data = f"vf/{session_id}"

    # Sign it (creates: "salt$hash")
    signature = generate_hash(get_secret_key(), data)

    # Combine into single cookie value
    cookie_value = f"{data},{signature}"
    # Result: "vf/kJ8x3mP...,a1b2c$d3e4f5"

    return cookie_value


def verify_verification_cookie(cookie_value: str) -> bool:
    """Verify a verification cookie value.

    Args:
        cookie_value: The cookie value to verify

    Returns:
        bool: True if cookie is valid and properly signed, False otherwise
    """
    if not cookie_value:
        return False

    # Parse the single cookie
    parts = cookie_value.split(",")
    if len(parts) != 2:
        return False  # Malformed cookie

    data, signature = parts
    # data = "vf/kJ8x3mP..."
    # signature = "a1b2c$d3e4f5"

    # Verify the signature (NO database lookup needed!)
    if not verify_hash(get_secret_key(), data, signature):
        return False  # Cookie was tampered with or forged

    # Extract session ID (we can trust it because signature is valid)
    return data.startswith("vf/")


def verify_session_cookie(cookie_value: str) -> bool:
    """Verify a session cookie's HMAC signature without a database lookup.

    Session cookies have the format "/people/{username},{timestamp},{salt}${hash}".
    The signature is produced by infogami's AccountManager._generate_salted_hash()
    (see infogami/infobase/account.py), which is the same HMAC-MD5 scheme as
    generate_hash() / verify_hash() here.

    Infogami's AccountManager.get_user() is the canonical path: it verifies the
    same signature and then does a DB lookup to return the user object (and to
    detect revoked sessions). This function intentionally stops after the HMAC
    check — no DB roundtrip — to serve as a cheap request-time guard in
    CookieValidationProcessor.

    TODO: infogami.AccountManager should expose a standalone verify_session_token()
    that performs only the HMAC check, so get_user() can call it and OL can reuse
    it here without duplicating the logic.

    Returns True for cookies we did not issue (unknown format) so we only
    reject cookies that are clearly forged OL session tokens.
    """
    if not cookie_value:
        return False
    if not cookie_value.startswith("/people/"):
        return True  # Unknown format — don't invalidate
    try:
        data, signature = cookie_value.rsplit(",", 1)
    except ValueError:
        return False
    return verify_hash(get_secret_key(), data, signature)


# The challenge page itself: checking cookies there would bounce a flagged visitor
# back to it in a loop, and turn away one whose ``vf`` went stale (a rotated key)
# instead of letting them earn a new one. Read by web.py and FastAPI alike.
HUMAN_CHECK_EXEMPT_PATHS: frozenset[str] = frozenset({"/verify_human"})


@dataclass(frozen=True)
class HumanCookieCheck:
    """What a request's cookies say about the human-verification challenge."""

    verified: bool = False  # a valid ``vf`` or session cookie: let the request through
    spoofed: str | None = None  # the name of a forged one: clear it and redirect to /verify_human


def check_human_cookies(cookies: Mapping[str, str]) -> HumanCookieCheck:
    """A valid ``vf`` or session cookie clears the human-verification challenge.

    nginx challenges suspicious requests only when they carry no cookies, and
    leaves checking that cookies are genuine to the app: ``CookieValidationProcessor``
    on web.py, ``SitePageRoute`` on FastAPI. A signature check, no database lookup.

    ``vf`` is considered first, but an unverifiable ``vf`` does not by itself reject
    the request: a valid session cookie is sufficient proof of humanity (a bot has
    none, and it is signature-verified), so an authenticated patron whose ``vf`` went
    stale -- e.g. after a key rotation -- is let through rather than bounced to the
    challenge. Only an unverifiable cookie with no valid session is treated as spoofed.
    """
    session_cookie_name = LOGIN_COOKIE_NAME
    session = cookies.get(session_cookie_name)
    session_ok = bool(session and verify_session_cookie(session))
    # Only a genuine signed OL session overrides a failing ``vf``. An unknown-format
    # cookie passes ``verify_session_cookie`` (we don't invalidate cookies we didn't
    # issue), so it must not be allowed to launder a forged ``vf`` into a pass.
    authenticated_session = bool(session and session.startswith("/people/") and session_ok)
    if vf := cookies.get("vf"):
        if verify_verification_cookie(vf) or authenticated_session:
            return HumanCookieCheck(verified=True)
        return HumanCookieCheck(spoofed="vf")
    if session:
        # Mirror the ``vf`` branch: only a genuine signed ``/people/...`` session clears
        # the challenge. ``session_ok`` alone is too lenient -- ``verify_session_cookie``
        # returns True for any unknown-format value, so gating on it would let a junk
        # ``session=<anything>`` cookie launder itself past the human-check bot gate.
        return HumanCookieCheck(verified=True) if authenticated_session else HumanCookieCheck(spoofed=session_cookie_name)
    return HumanCookieCheck()


def generate_login_code_for_user(username: str) -> str:
    """
    Args:
        username: The username to generate a login code for

    Returns:
        A string in the format: "/people/{username},{timestamp},{salt}${hash}"
        that can be used as a session cookie value
    """
    user_key = "/people/" + username
    t = dt.datetime(*time.gmtime()[:6]).isoformat()
    text = f"{user_key},{t}"
    return text + "," + generate_hash(get_secret_key(), text)


def generate_uuid() -> str:
    return str(uuid.uuid4()).replace("-", "")


def create_link_doc(key: str, username: str, email: str) -> dict:
    """Creates doc required for generating verification link email.

    The doc contains username, email and a generated code.
    """
    code = generate_uuid()

    now = dt.datetime.now()
    expires = now + dt.timedelta(days=14)

    return {
        "_key": key,
        "_rev": None,
        "type": "account-link",
        "username": username,
        "email": email,
        "code": code,
        "created_on": now.isoformat(),
        "expires_on": expires.isoformat(),
    }


def clear_cookies() -> None:
    web.setcookie("pd", "", expires=-1)
    web.setcookie("sfw", "", expires=-1)
    web.setcookie("s3", "", expires=-1, secure=True, httponly=True, samesite="Lax")
    # Clear ``vf`` host-only, the only scope the app sets cookies at.
    web.setcookie("vf", "", expires=-1, secure=True, httponly=True, samesite="Lax")


class Link(web.storage):
    def get_expiration_time(self) -> dt.datetime:
        d = self["expires_on"].split(".")[0]
        return dt.datetime.strptime(d, "%Y-%m-%dT%H:%M:%S")

    def get_creation_time(self) -> dt.datetime:
        d = self["created_on"].split(".")[0]
        return dt.datetime.strptime(d, "%Y-%m-%dT%H:%M:%S")

    def delete(self) -> None:
        del site.get().store[self["_key"]]


class AccountAnonymizationResult(TypedDict):
    new_username: str
    booknotes_count: int
    ratings_count: int
    observations_count: int
    bookshelves_count: int
    merge_request_count: int
    bestbooks_count: int


class Account(web.storage):
    @property
    def username(self) -> str:
        return self._key.split("/")[-1]

    def get_edit_count(self) -> int:
        user = self.get_user()
        return (user and user.get_edit_count()) or 0

    @property
    def registered_on(self) -> dt.datetime | None:
        """Returns the registration time."""
        t = self.get("created_on")
        return t and helpers.parse_datetime(t)

    @property
    def activated_on(self):
        user = self.get_user()
        return user and user.created

    @property
    def displayname(self) -> str:
        if doc := self.get_user():
            return doc.displayname or self.username
        elif "data" in self:
            return self.data.get("displayname") or self.username
        else:
            return self.username

    def creation_time(self) -> dt.datetime:
        d = self["created_on"].split(".")[0]
        return dt.datetime.strptime(d, "%Y-%m-%dT%H:%M:%S")

    def get_recentchanges(self, limit: int = 100, offset: int = 0):
        q = {"author": self.get_user().key, "limit": limit, "offset": offset}
        return site.get().recentchanges(q)

    def verify_password(self, password) -> bool:
        return verify_hash(get_secret_key(), password, self.enc_password)

    def update_password(self, new_password) -> None:
        site.get().update_account(self.username, password=new_password)

    def update_email(self, email) -> None:
        site.get().update_account(self.username, email=email)

    def activate(self) -> None:
        site.get().activate_account(username=self.username)

    def block(self) -> None:
        """Blocks this account."""
        site.get().update_account(self.username, status="blocked")

    def unblock(self) -> None:
        """Unblocks this account."""
        site.get().update_account(self.username, status="active")

    def is_blocked(self) -> bool:
        """Tests if this account is blocked."""
        return getattr(self, "status", "") == "blocked"

    def login(self, password):
        """Tries to login with the given password and returns the status.

        The return value can be one of the following:

            * ok
            * account_not_verified
            * account_not_found
            * account_incorrect_password
            * account_blocked

        If the login is successful, the `last_login` time is updated.
        """
        if self.is_blocked():
            return "account_blocked"
        try:
            site.get().login(self.username, password)
        except ClientException as e:
            code = e.get_data().get("code")
            return code
        else:
            self._update_last_login_best_effort()
            return "ok"

    @classmethod
    def generate_random_password(cls, n: int = 12) -> str:
        return "".join(random.SystemRandom().choice(string.ascii_uppercase + string.digits) for _ in range(n))

    def generate_login_code(self) -> str:
        """Returns a string that can be set as login cookie to log in as this user."""
        return generate_login_code_for_user(self.username)

    def _save(self) -> None:
        """Saves this account in store."""
        site.get().store[self._key] = self

    def _get_last_login_time(self) -> dt.datetime | None:
        value = self.get("last_login")
        if not value:
            return None
        if isinstance(value, dt.datetime):
            last_login = value
        elif isinstance(value, str):
            try:
                last_login = helpers.parse_datetime(value)
            except TypeError, ValueError:
                logger.warning("Invalid last_login timestamp for %s", self._key)
                return None
        else:
            return None

        if last_login.tzinfo is not None:
            last_login = last_login.astimezone(dt.UTC).replace(tzinfo=None)
        return last_login

    @staticmethod
    def _is_last_login_lock_conflict(exc: BaseException) -> bool:
        sqlstate = getattr(exc, "sqlstate", None) or getattr(getattr(exc, "orig", None), "sqlstate", None)
        if sqlstate == "55P03":
            return True
        return type(exc).__name__ == "LockNotAvailable"

    def _update_last_login_best_effort(self) -> None:
        now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        if (last_login := self._get_last_login_time()) is not None:
            age = now - last_login
            if dt.timedelta(0) <= age <= dt.timedelta(hours=1):
                return

        timestamp = now.isoformat()
        try:
            account_doc = site.get().store.get(self._key)
            if not account_doc:
                logger.warning("Skipping last_login update for missing account %s", self._key)
                return
            account_doc["last_login"] = timestamp
            site.get().store[self._key] = account_doc
        except Exception as exc:
            # Best-effort only: a timestamp write must never prevent successful login.
            if self._is_last_login_lock_conflict(exc):
                logger.warning("Skipping last_login update for %s due to lock conflict", self._key)
            else:
                logger.exception("Failed to update last_login for %s; continuing login", self._key)
            return

        self["last_login"] = timestamp

    @property
    def last_login(self) -> dt.datetime:
        """Returns the last_login time of the user, if available.

        The `last_login` will not be available for accounts, who haven't
        been logged in after this feature is added.
        """
        t = self.get("last_login")
        return t and helpers.parse_datetime(t)

    def get_user(self) -> User:
        """A user is where preferences are attached to an account. An
        "Account" is outside of infogami in a separate table and is
        used to store private user information.

        :rtype: User
        :returns: Not an Account obj, but a /people/xxx User
        """
        key = "/people/" + self.username
        return site.get().get(key)

    def get_creation_info(self) -> dict:
        key = "/people/" + self.username
        doc = site.get().get(key)
        return doc.get_creation_info()

    def get_activation_link(self) -> Link | bool:
        key = f"account/{self.username}/verify"
        if doc := site.get().store.get(key):
            return Link(doc)
        else:
            return False

    def get_password_reset_link(self) -> Link | bool:
        key = f"account/{self.username}/password"
        if doc := site.get().store.get(key):
            return Link(doc)
        else:
            return False

    def get_links(self) -> list[Link]:
        """Returns all the verification links present in the database."""
        return site.get().store.values(type="account-link", name="username", value=self.username)

    def get_tags(self) -> list[str]:
        """Returns list of tags that this user has."""
        return self.get("tags", [])

    def has_tag(self, tag: str) -> bool:
        return tag in self.get_tags()

    def add_tag(self, tag) -> None:
        tags = self.get_tags()
        if tag not in tags:
            tags.append(tag)
        self["tags"] = tags
        self._save()

    def remove_tag(self, tag) -> None:
        tags = self.get_tags()
        if tag in tags:
            tags.remove(tag)
        self["tags"] = tags
        self._save()

    def set_bot_flag(self, flag) -> None:
        """Enables/disables the bot flag."""
        self.bot = flag
        self._save()

    async def anonymize(self, ip: str, test: bool = False) -> AccountAnonymizationResult:
        """Anonymize the account from a FastAPI route.

        ``ip`` is the client IP. Infobase stamps it on the transaction that
        clears the profile page, read from the thread-local ``web.ctx.ip``,
        which FastAPI never sets. That synchronous step runs on a worker
        thread with ``web.ctx.ip`` set only there, so it doesn't block the
        event loop or leak into other requests.
        """
        # The tables go first and the Infobase account record last: that record holds the IA
        # link, and IA treats "no linked account" as safe to delete. If any step fails, the
        # link is still there, so a retry finds the account and finishes the job.
        result = await self._anonymize_tables(test)
        if not test:
            await anyio.to_thread.run_sync(self._delete_infobase_data_with_ip, ip)
        return result

    def _delete_infobase_data_with_ip(self, ip: str) -> None:
        """Run the Infobase cleanup with ``web.ctx.ip`` set to the client IP."""
        with web_ctx_ip(ip):
            self._delete_infobase_data()

    def anonymize_sync(self, test: bool = False) -> AccountAnonymizationResult:
        """Synchronous bridge for the legacy web.py account and admin routes.

        The Infobase cleanup runs on the calling thread, outside the bridge:
        Infobase saves read the request's ``web.ctx.ip``, which is thread-local.
        """
        # Tables first, link last; see anonymize()
        result = async_bridge.run(self._anonymize_tables(test))
        if not test:
            self._delete_infobase_data()
        return result

    def _delete_infobase_data(self) -> None:
        patron = self.get_user()
        email = self.email
        username = self.username

        # Remove patron from all usergroups:
        for grp in patron.usergroups:
            grp.remove_user(patron.key)

        # Clear patron's profile page:
        data = {"key": patron.key, "type": "/type/delete"}
        patron.set_data(data, "delete-profile")

        # Remove account information from store:
        del site.get().store[f"account/{username}/password"]
        del site.get().store[f"account-email/{email}"]
        del site.get().store[f"account-email/{email.lower()}"]
        # Delete preferences:
        del site.get().store[f"/people/{username}/preferences"]
        # The activation link is where _anonymize_tables() gets the anonymous username, so a retry
        # reuses the same name while it's still here.
        del site.get().store[f"account/{username}/verify"]
        # Last, the account record, which holds the IA link (see anonymize()). Deleting a key
        # that is already gone is a no-op, so the steps above are safe to repeat.
        del site.get().store[f"account/{username}"]

    async def _anonymize_tables(self, test: bool) -> AccountAnonymizationResult:
        # Generate new unique username for patron:
        # Note: Cannot test get_activation_link() locally
        activation_link = self.get_activation_link()
        uuid = activation_link["code"] if isinstance(activation_link, Link) else generate_uuid()
        new_username = f"anonymous-{uuid}"

        # Delete all of the patron's book notes:
        booknotes_count = await Booknotes.delete_all_by_username(self.username, _test=test)

        # Anonymize patron's username in OL DB tables:
        ratings_count = await Ratings.update_username(self.username, new_username, _test=test)
        observations_count = await Observations.update_username(self.username, new_username, _test=test)
        bookshelves_count = await Bookshelves.update_username(self.username, new_username, _test=test)
        merge_request_count = await CommunityEditsQueue.update_submitter_name(self.username, new_username, _test=test)
        bestbooks_count = await Bestbook.update_username(self.username, new_username, _test=test)

        return {
            "new_username": new_username,
            "booknotes_count": booknotes_count,
            "ratings_count": ratings_count,
            "observations_count": observations_count,
            "bookshelves_count": bookshelves_count,
            "merge_request_count": merge_request_count,
            "bestbooks_count": bestbooks_count,
        }

    @property
    def itemname(self) -> str | None:
        """Retrieves the Archive.org itemname which links Open Library and
        Internet Archive accounts
        """
        return getattr(self, "internetarchive_itemname", None)

    def get_linked_ia_account(self):
        if self.itemname:
            act = InternetArchiveAccount.xauth("info", itemname=self.itemname)
            if "values" in act and "email" in act["values"]:
                return InternetArchiveAccount.get(email=act["values"]["email"])

    def render_link(self) -> str:
        return f'<a href="/people/{self.username}">{web.net.htmlquote(self.displayname)}</a>'


class PDRequestStatus(Enum):
    REQUESTED = 0
    EMAILED = 1
    FULFILLED = 2


class OpenLibraryAccount(Account):
    @classmethod
    def create(
        cls,
        username,
        email,
        password,
        displayname=None,
        verified=False,
        retries=0,
        test=False,
    ):
        """
        Args:
            username (unicode) - the username (slug) of the account.
                                 Usernames must be unique
            email (unicode) - the login and email of the account
            password (unicode)
            displayname (unicode) - human readable, changeable screenname
            retries (int) - If the username is unavailable, how many
                            subsequent attempts should be made to find
                            an available username.
        """
        if cls.get_by_email(email):
            raise ValueError("email_registered")

        username = username[1:] if username[0] == "@" else username
        displayname = displayname or username

        # tests whether a user w/ this username exists
        _user = cls.get_by_username(username)
        new_username = username
        attempt = 0
        while _user:
            if attempt >= retries:
                ve = ValueError("username_registered")
                ve.value = username
                raise ve

            new_username = append_random_suffix(username)
            attempt += 1
            _user = cls.get_by_username(new_username)
        username = new_username
        if test:
            return cls(
                itemname=f"@{username}",
                email=email,
                username=username,
                displayname=displayname,
                test=True,
            )
        try:
            site.get().register(
                username=username,
                email=email,
                password=password,
                displayname=displayname,
            )
        except ClientException:
            raise ValueError("something_went_wrong")

        if verified:
            key = f"account/{username}/verify"
            doc = create_link_doc(key, username, email)
            site.get().store[key] = doc
            site.get().activate_account(username=username)

        ol_account = cls.get_by_email(email)

        # Update user preferences; reading log public by default
        from openlibrary.accounts import RunAs

        with RunAs(username):
            ol_account.get_user().save_preferences({"public_readlog": "yes"})

        return ol_account

    @classmethod
    def get_or_raise(
        cls,
        value: str,
        field: Literal["link", "email", "username", "key"],
    ) -> OpenLibraryAccount:
        """Utility method retrieve an openlibrary account by its email,
        username or archive.org itemname (i.e. link)
        """
        account = None
        if field == "username":
            account = cls.get_by_username(value)
        elif field == "email":
            account = cls.get_by_email(value)
        elif field == "link":
            account = cls.get_by_link(value)
        elif field == "key":
            account = cls.get_by_key(value)
        if not account:
            raise ValueError("Unable to get Open Library account")
        return account

    @classmethod
    def get_by_key(cls, key: str) -> OpenLibraryAccount | None:
        username = key.rsplit("/", maxsplit=1)[-1]
        return cls.get_by_username(username)

    @classmethod
    def get_by_username(cls, username: str) -> OpenLibraryAccount | None:
        """Retrieves and OpenLibraryAccount by username if it exists or"""
        match = site.get().store.values(type="account", name="username", value=username, limit=1)

        if len(match):
            return cls(match[0])

        lower_match = site.get().store.values(type="account", name="lusername", value=username, limit=1)

        if len(lower_match):
            return cls(lower_match[0])

        return None

    @classmethod
    def get_by_link(cls, link: str) -> OpenLibraryAccount | None:
        """
        :rtype: OpenLibraryAccount or None
        """
        ol_accounts = site.get().store.values(type="account", name="internetarchive_itemname", value=link)
        return cls(ol_accounts[0]) if ol_accounts else None

    @classmethod
    def get_by_email(cls, email: str) -> OpenLibraryAccount | None:
        """the email stored in account doc is case-sensitive.
        The lowercase of email is used in the account-email document.
        querying that first and taking the username from there to make
        the email search case-insensitive.

        There are accounts with case-variation of emails. To handle
        those, searching with the original case and using lower case
        if that fails.
        """
        email = email.strip()
        email_doc = site.get().store.get("account-email/" + email) or site.get().store.get("account-email/" + email.lower())
        if email_doc and "username" in email_doc:
            doc = site.get().store.get("account/" + email_doc["username"])
            return cls(doc) if doc else None
        return None

    @property
    def verified(self) -> bool:
        return getattr(self, "status", "") != "pending"

    @property
    def blocked(self) -> bool:
        return getattr(self, "status", "") == "blocked"

    def unlink(self) -> None:
        """Careful, this will save any other changes to the ol user object as
        well
        """
        _ol_account = site.get().store.get(self._key)
        _ol_account["internetarchive_itemname"] = None
        site.get().store[self._key] = _ol_account
        self.internetarchive_itemname = None

    def link(self, itemname) -> None:
        """Careful, this will save any other changes to the ol user object as
        well
        """
        itemname = itemname if itemname.startswith("@") else f"@{itemname}"

        _ol_account = site.get().store.get(self._key)
        _ol_account["internetarchive_itemname"] = itemname
        site.get().store[self._key] = _ol_account
        self.internetarchive_itemname = itemname

    def save_s3_keys(self, s3_keys: dict) -> None:
        _ol_account = site.get().store.get(self._key)
        _ol_account["s3_keys"] = s3_keys
        site.get().store[self._key] = _ol_account
        self.s3_keys = s3_keys

    def update_last_login(self):
        self._update_last_login_best_effort()

    @property
    def pd_authority(self):
        """Return patron's requested Print Disability Authority"""
        return self.get_user().preferences().get("pda")

    @property
    def pd_status(self):
        rpd = self.get_user().preferences().get("rpd")
        return PDRequestStatus(int(rpd)) if rpd is not None else None

    def update_pd(self, pda=None, rpd=None):
        prefs = {}
        u = self.get_user()
        if pda and self.pd_authority != pda:
            prefs["pda"] = pda
        if rpd is not None and self.pd_status != PDRequestStatus(int(rpd)):
            prefs["rpd"] = rpd
        if prefs:
            u.save_preferences(prefs)

    def send_pd_email(self):
        if org_id := self.pd_authority:
            if org_id == "unqualified":
                org_id = "vtmas_disabilityresources"
            message = render_jinja_template("email/account/pd_request.html.jinja", displayname=self.displayname, org=get_pd_org(org_id))
            web.sendmail(
                config.from_address,
                self.email,
                subject=_("Qualifying for Print Disability Special Access"),
                message=message,
            )
            self.update_pd(rpd=PDRequestStatus.EMAILED.value)

    @classmethod
    def authenticate(cls, email: str, password: str, test: bool = False) -> str:
        ol_account = cls.get_by_email(email)
        if not ol_account:
            return "account_not_found"
        if ol_account.is_blocked():
            return "account_blocked"
        try:
            site.get().login(ol_account.username, password)
        except ClientException as e:
            code = e.get_data().get("code")
            return code
        return "ok"


class InternetArchiveAccount(web.storage):
    def __init__(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)

    @classmethod
    def create(
        cls,
        screenname,
        email,
        password,
        notifications=None,
        retries=0,
        verified=False,
        test=None,
    ):
        """
        :param unicode screenname: changeable human readable archive.org username.
            The slug / itemname is generated automatically from this value.
        :param unicode email:
        :param unicode password:
        :param List[Union[
                Literal['ml_best_of'], Literal['ml_donors'],
                Literal['ml_events'], Literal['ml_updates']
            ]] notifications:
            newsletters to subscribe user to (NOTE: these must be kept in sync
            with the values in the `MAILING_LIST_KEYS` array in
            https://git.archive.org/ia/petabox/blob/master/www/common/MailSync/Settings.inc)
        :param int retries: If the username is unavailable, how many
            subsequent attempts should be made to find an available
            username.
        """
        email = email.strip().lower()
        screenname = screenname[1:] if screenname[0] == "@" else screenname
        notifications = notifications or []

        if cls.get(email=email):
            raise OLAuthenticationError("email_registered")

        if not screenname:
            raise OLAuthenticationError("missing_fields")

        _screenname = screenname
        attempt = 0
        while True:
            try:
                response = cls.xauth(
                    "create",
                    email=email,
                    password=password,
                    screenname=_screenname,
                    notifications=notifications,
                    test=test,
                    verified=verified,
                    service="openlibrary",
                )
            except requests.Timeout:
                raise OLAuthenticationError("request_timeout")
            except requests.HTTPError as err:
                status_code = err.response.status_code
                if status_code == 504:
                    raise OLAuthenticationError("request_timeout")
                raise OLAuthenticationError("undefined_error")
            except requests.RequestException:
                raise OLAuthenticationError("undefined_error")

            if response.get("success"):
                ia_account = cls.get(email=email)
                if test:
                    ia_account.test = True
                return ia_account

            # Response has returned "failure" with reasons in "values"
            failures = response.get("values", {})
            if "screenname" not in failures:
                for field in failures:
                    # raise the first error if multiple
                    # e.g. bad_email, bad_password
                    error = OLAuthenticationError(f"bad_{field}")
                    error.response = response
                    raise error
            elif attempt < retries:
                _screenname = append_random_suffix(screenname)
                attempt += 1
            else:
                e = OLAuthenticationError("username_registered")
                e.value = _screenname
                raise e

    @classmethod
    def xauth(
        cls,
        op,
        test=None,
        s3_key=None,
        s3_secret=None,
        xauth_url=None,
        headers=None,
        **data,
    ):
        """
        See https://git.archive.org/ia/petabox/tree/master/www/sf/services/xauthn
        """
        from openlibrary.core import lending

        url = xauth_url or lending.config_ia_xauth_api_url
        params = {"op": op}
        data.update(
            {
                "access": s3_key or lending.config_ia_ol_xauth_s3.get("s3_key"),
                "secret": s3_secret or lending.config_ia_ol_xauth_s3.get("s3_secret"),
            }
        )

        # Currently, optional parameters, like `service` are passed as
        # **kwargs (i.e. **data). The xauthn service uses the named
        # parameter `activation-type` which contains a dash and thus
        # is unsuitable as a kwarg name. Therefore, if we're
        # performing an account `create` xauthn operation and the
        # `service` parameter is present, we need to rename `service`
        # as `activation-type` so it is forwarded correctly to xauth:
        if op == "create" and "service" in data:
            data["activation-type"] = data.pop("service")

        if test:
            params["developer"] = test

        timeout = lending.config_http_request_timeout or get_settings().http_request_timeout
        try:
            with server_timing.timed("ia-xauthn") as call:
                response = requests.post(url, params=params, json=data, headers=headers or {}, timeout=timeout)
                call.failed = response.status_code >= 500
        except requests.Timeout:
            if op == "create":
                raise
            return {"error": "request_timeout", "code": 504}
        except requests.RequestException as e:
            if op == "create":
                raise
            return {"error": str(e), "code": 502}
        if response.status_code == 403:
            raise OLAuthenticationError("security_error")
        if response.status_code == 504 and op == "create":
            response.raise_for_status()

        try:
            # This API should always return json, even on error (Unless
            # the server is down or something :P)
            return response.json()
        except ValueError:
            return {"error": response.text, "code": response.status_code}

    @classmethod
    def s3auth(cls, access_key: str, secret_key: str):
        """Authenticates an Archive.org user based on s3 keys"""
        from openlibrary.core import lending

        url = lending.config_ia_s3_auth_url

        if not isinstance(url, str):
            raise TypeError(f"Expected 'url' to be a string, got {type(url).__name__} instead")

        timeout = lending.config_http_request_timeout or get_settings().http_request_timeout
        try:
            with server_timing.timed("ia-s3auth") as call:
                response = requests.get(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "authorization": f"LOW {access_key}:{secret_key}",
                    },
                    timeout=timeout,
                )
                call.failed = response.status_code >= 500
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as e:
            return {"error": e.response.text, "code": e.response.status_code}
        except JSONDecodeError as e:
            return {"error": str(e), "code": response.status_code}

    @classmethod
    def get(cls, email, test=False, _json=False, s3_key=None, s3_secret=None, xauth_url=None):
        email = email.strip().lower()
        response = cls.xauth(
            email=email,
            test=test,
            op="info",
            s3_key=s3_key,
            s3_secret=s3_secret,
            xauth_url=xauth_url,
        )
        if "success" in response:
            values = response.get("values", {})
            return values if _json else cls(**values)

    @classmethod
    def authenticate(cls, email, password, test=False):
        email = email.strip().lower()
        response = cls.xauth("authenticate", test=test, email=email, password=password)
        if not response.get("success"):
            values = response.get("values") or {}
            if values.get("reason") == "account_not_verified":
                values["reason"] = "ia_account_not_verified"
        return response

    @classmethod
    def issue_otp(cls, email, service="ol", originating_ip=None):
        headers = {"X-Originating-IP": originating_ip} if originating_ip else None
        return cls.xauth(
            "issue_otp",
            email=email.strip().lower(),
            service=service,
            headers=headers,
        )

    @classmethod
    def redeem_otp(cls, email, otp, originating_ip=None):
        headers = {"X-Originating-IP": originating_ip} if originating_ip else None
        return cls.xauth(
            "redeem_otp",
            email=email.strip().lower(),
            password=otp,
            headers=headers,
        )

    @classmethod
    def issue_s3_key(
        cls,
        email: str | None = None,
        itemname: str | None = None,
        token: str | None = None,
    ) -> dict | None:
        """Fetch a new S3 keypair via the xauthn issue_key op.

        xauthn's info/authenticate/activate/redeem_otp ops no longer return S3
        keys; callers must request them separately after a successful auth step.

        token: the token returned by the preceding auth op (redeem_otp,
        authenticate, or activate). Required by xauthn once the breaking change
        from issue #12942 is fully deployed; pass None only in legacy contexts.

        Returns {"access": ..., "secret": ...} on success, None on failure.
        """
        kwargs: dict = {"op": "issue_key", "key_type": "s3"}
        if email:
            kwargs["email"] = email.strip().lower()
        if itemname:
            kwargs["itemname"] = itemname
        if token:
            kwargs["issuer_token"] = token
        response = cls.xauth(**kwargs)
        return response.get("s3") or None

    @classmethod
    def verify(cls, token, welcome_email=True, test=False):
        """
        Verifies (activates) an Internet Archive account using a one-time token sent to the user's email.

        See https://git.archive.org/ia/petabox/tree/master/www/sf/services/xauthn#activate
        """
        payload = {"token": token, "welcome-email": welcome_email}

        response = cls.xauth(op="activate", test=test, **payload)

        if not response.get("success"):
            reason = response.get("values", {}).get("reason") or response.get("error")
            return {
                "error": reason or "activation_failed",
                "code": response.get("code", 409),
            }

        values = response.get("values", {})
        # Graceful migration: use S3 keys if activate returned them directly (current
        # xauthn behavior); fall through to issue_key once #12942 is deployed to prod.
        if not (s3_keys := values.get("s3")):
            token = values.get("token")
            s3_keys = cls.issue_s3_key(email=values.get("email"), token=token)
        if not s3_keys:
            return {"error": "s3_key_issue_failed", "code": 500}
        values["s3"] = s3_keys
        return values


def audit_accounts(  # noqa: PLR0912
    email,
    password,
    require_link=False,
    s3_access_key=None,
    s3_secret_key=None,
    test=False,
):
    """Performs an audit of the IA or OL account having this email.

    The audit:
    - verifies the password is correct for this account
    - aborts if any sort of error (e.g. account blocked, unverified)
    - reports whether the account is linked (to a secondary account)
    - if unlinked, reports whether a secondary account exists w/
      matching email

    Args:
        email (unicode)
        password (unicode)
        require_link (bool) - if True, returns `accounts_not_connected`
                              if accounts are not linked
        test (bool) - not currently used; is there to allow testing in
                      the absence of archive.org dependency
    """

    ia_token: str | None = None
    if s3_access_key and s3_secret_key:
        try:
            r = InternetArchiveAccount.s3auth(s3_access_key, s3_secret_key)
        except requests.Timeout:
            return {"error": "request_timeout"}
        except requests.RequestException:
            return {"error": "undefined_error"}
        if not r.get("authorized", False):
            return {"error": "invalid_s3keys"}
        ia_login = {
            "success": True,
            "values": {"access": s3_access_key, "secret": s3_secret_key},
        }
        email = r["username"]
    else:
        if not valid_email(email):
            return {"error": "invalid_email"}
        ia_login = InternetArchiveAccount.authenticate(email, password)
        ia_token = (ia_login.get("values") or {}).get("token")

    if "values" in ia_login and any(ia_login["values"].get("reason") == err for err in ["account_blocked", "account_locked"]):
        return {"error": "account_locked"}

    if not ia_login.get("success"):
        if "error" in ia_login:
            return {"error": "request_timeout" if ia_login.get("code") == 504 else "undefined_error"}
        # Prioritize returning other errors over `account_not_found`
        if ia_login["values"].get("reason") != "account_not_found":
            return {"error": ia_login["values"].get("reason")}
        return {"error": "account_not_found"}

    else:
        ia_account = InternetArchiveAccount.get(email=email, test=test)
        if not ia_account:
            return {"error": "undefined_error"}

        # Get the OL account which links to this IA account
        ol_account = OpenLibraryAccount.get_by_link(ia_account.itemname)
        link = ol_account.itemname if ol_account else None

        # The fact that there is no link implies either:
        # 1. There was no Open Library account ever linked to this IA account
        # 2. There is an OL account, and it was linked to this IA account at some point,
        #    but the linkage was broken at some point.

        # Today, it is possible for #2 to occur if a patron creates an IA account, deletes said
        # account, then creates a new IA account using the same email that was used to create the
        # original account.
        if not link:
            # If no account linkage is found, then check if there's an Open Library account
            # which shares the same email as this IA account.
            ol_account = OpenLibraryAccount.get_by_email(email=email)

            # If an Open Library account with a matching email account exists...
            # Check if it is linked already, i.e. has an itemname set. We already
            # determined that no OL account is linked to our IA account. Therefore this
            # Open Library account having the same email as our IA account must have
            # been linked to a different Internet Archive account.
            if ol_account and ol_account.itemname:
                logger.error(
                    "IA <-> OL itemname mismatch",
                    extra={
                        "ol_itemname": ol_account.itemname,
                        "ia_itemname": ia_account.itemname,
                    },
                )
                ol_account.unlink()
                app_metrics.ia_account_link_change("unlink", "relink")
                ol_account.link(ia_account.itemname)
                app_metrics.ia_account_link_change("link", "relink")

        # At this point, it must either be the case that
        # (a) `ol_account` already links to our IA account (in which case `link` has a
        #     correct value),
        # (b) that an unlinked `ol_account` shares the same email as our IA account and
        #     thus can and should be safely linked to our IA account, or
        # (c) no `ol_account` which is linked or can be linked has been found and
        #     therefore, assuming lending.config_ia_auth_only is enabled, we need to
        #     create and link it.
        if not ol_account:
            try:
                ol_account = OpenLibraryAccount.create(
                    ia_account.itemname,
                    email,
                    # since switching to IA creds, OL password not used; make
                    # challenging random
                    secrets.token_urlsafe(32),
                    displayname=ia_account.screenname,
                    verified=True,
                    retries=5,
                    test=test,
                )
            except ValueError:
                return {"error": "max_retries_exceeded"}

            ol_account.link(ia_account.itemname)
            app_metrics.ACCOUNTS_CREATED_ON_IA_LOGIN.inc()
            app_metrics.ia_account_link_change("link", "auto_create")

        # So long as there's either a linked OL account, or an unlinked OL account with
        # the same email, set them as linked (and let the finalize logic link them, if
        # needed)
        else:
            if not ol_account.itemname:
                ol_account.link(ia_account.itemname)
                app_metrics.ia_account_link_change("link", "auto_link")
            if not ol_account.verified:
                # The IA account is activated (verifying the integrity of their email),
                # so we make a judgement call to safely activate them.
                ol_account.activate()
            if ol_account.blocked:
                return {"error": "account_blocked"}

    if require_link:
        ol_account = OpenLibraryAccount.get_by_link(ia_account.itemname)
        if ol_account and not ol_account.itemname:
            return {"error": "accounts_not_connected"}

    if s3_access_key and s3_secret_key:
        # S3-path login: keys were already validated by s3auth above.
        s3_keys: dict | None = {"access": s3_access_key, "secret": s3_secret_key}
    else:
        # Graceful migration: use S3 keys if authenticate returned them directly (current
        # xauthn behavior); fall through to issue_key once #12942 is deployed to prod.
        ia_values = ia_login.get("values", {})
        if (access := ia_values.get("access")) and (secret := ia_values.get("secret")):
            s3_keys = {"access": access, "secret": secret}
        else:
            s3_keys = InternetArchiveAccount.issue_s3_key(email=email, token=ia_token)

    # Handle Print Disability Processing
    has_special_access = getattr(ia_account, "has_disability_access", False)
    if pda := web.cookies().get("pda"):
        if has_special_access:
            ol_account.update_pd(pda, PDRequestStatus.FULFILLED.value)
        else:
            ol_account.update_pd(pda, PDRequestStatus.REQUESTED.value)
        if ol_account.pd_status == PDRequestStatus.REQUESTED:
            ol_account.send_pd_email()
    elif ol_account.pd_authority and has_special_access and ol_account.pd_status != PDRequestStatus.FULFILLED:
        ol_account.update_pd(rpd=PDRequestStatus.FULFILLED.value)

    # When a user logs in with OL credentials, the site.get().login() is called with
    # their OL user credentials, which internally sets an auth_token enabling the
    # user's session.  The site.get().login method requires OL credentials which are
    # not present in the case where a user logs in with their IA credentials. As a
    # result, when users login with their valid IA credentials, the following kludge
    # allows us to fetch the OL account linked to their IA account, bypass this
    # site.get().login method (which requires OL credentials), and directly set an
    # auth_token to enable the user's session.
    site.get()._conn.set_auth_token(ol_account.generate_login_code())
    ol_account.update_last_login()
    return {
        "authenticated": True,
        "special_access": has_special_access,
        "ia_email": ia_account.email,
        "ol_email": ol_account.email,
        "ia_username": ia_account.screenname,
        "ol_username": ol_account.username,
        "link": ol_account.itemname,
        "s3_keys": s3_keys,
    }


@public
def get_internet_archive_id(key: str) -> str | None:
    username = key.rsplit("/", maxsplit=1)[-1]
    ol_account = OpenLibraryAccount.get_by_username(username)
    return ol_account.itemname if ol_account else None
