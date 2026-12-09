"""Utility for loading config file."""

import json
import os
import sys
from typing import Any

import web
import yaml

import infogami
from infogami import config
from infogami.infobase import server
from openlibrary.settings import copy_settings_to_infogami_config, load_settings

runtime_config: dict[str, Any] = {}

# nginx (docker/nginx.conf, docker/web_nginx.conf) reads the auth cookie by this name; renaming it logs every user out.
LOGIN_COOKIE_NAME = "session"

# Env var -> dotted path in openlibrary.yml. A set, non-empty env var replaces the
# YAML value, so Kubernetes can inject secrets from OpenBao while deploys without
# the env var keep reading the YAML.
ENV_OVERRIDES: dict[str, str] = {
    "SENTRY_DSN": "sentry.dsn",
    # Shared with archive.org
    "IA_ACCESS_SECRET": "ia_access_secret",
    "IA_OL_SHARED_KEY": "ia_ol_shared_key",
    "IA_LOAN_API_DEVELOPER_KEY": "ia_loan_api_developer_key",
    "IA_SYNC_SECRET": "ia_sync_secret",
    "FTS_CONTEXT": "fts_context",
    # IA S3 key pairs
    "IA_OL_XAUTH_S3_KEY": "ia_ol_xauth_s3.s3_key",
    "IA_OL_XAUTH_S3_SECRET": "ia_ol_xauth_s3.s3_secret",
    "IA_OL_METADATA_WRITE_S3_KEY": "ia_ol_metadata_write_s3.s3_key",
    "IA_OL_METADATA_WRITE_S3_SECRET": "ia_ol_metadata_write_s3.s3_secret",
    # Not HTTP_PROXY: HTTP libraries read that name themselves.
    "OL_HTTP_PROXY": "http_proxy",
    # Open Library's own
    "OL_ADMIN_PASSWORD": "admin_password",
    "OTP_SEED": "otp_seed",
    "INTERNAL_TESTS_API_KEY": "internal_tests_api_key",
    "DEBUG_FEATURE_TOKEN": "features.debug.value",
    # Third parties
    "AMAZON_CREATORS_API_KEY": "amazon_creators_api.key",
    "AMAZON_CREATORS_API_SECRET": "amazon_creators_api.secret",
    "RECAPTCHA_PRIVATE_KEY": "plugin_recaptcha.private_key",
    "INVISIBLE_RECAPTCHA_PRIVATE_KEY": "plugin_invisible_recaptcha.private_key",
    "GITHUB_API_TOKEN": "github_api_token",
    "JENKINS_TOKEN": "jenkins_token",
    "STANDARD_EBOOKS_KEY": "standard_ebooks_key",
}

# Like ENV_OVERRIDES, for a value that is a whole YAML mapping: the env var holds it as JSON.
JSON_ENV_OVERRIDES: dict[str, str] = {
    "LENNY_NODES_JSON": "lenny_nodes",
}


def _storify(value: Any) -> Any:
    """Mappings as web.storage, as infogami.load_config() leaves them."""
    if isinstance(value, dict):
        return web.storage((k, _storify(v)) for k, v in value.items())
    if isinstance(value, list):
        return [_storify(v) for v in value]
    return value


def _set_config_path(path: str, value: Any) -> None:
    top, *rest = path.split(".")
    if not rest:
        setattr(config, top, value)
        return
    if not isinstance(config.get(top), dict):
        setattr(config, top, web.storage())
    node = config.get(top)
    *parents, leaf = rest
    for key in parents:
        if not isinstance(node.get(key), dict):
            node[key] = web.storage()
        node = node[key]
    node[leaf] = value


def apply_env_overrides() -> None:
    """Copy each set env var in ENV_OVERRIDES and JSON_ENV_OVERRIDES into infogami's config.

    Must run after infogami.load_config(), which would otherwise overwrite these values.
    """
    for env_var, path in ENV_OVERRIDES.items():
        if value := os.environ.get(env_var):
            _set_config_path(path, value)
    for env_var, path in JSON_ENV_OVERRIDES.items():
        if value := os.environ.get(env_var):
            try:
                parsed = json.loads(value)
            except ValueError:
                # The message names the variable only: the value is a secret.
                raise ValueError(f"{env_var} is not valid JSON") from None
            _set_config_path(path, _storify(parsed))


def load(config_file):
    """legacy function to load openlibary config.

    The loaded config will be available via runtime_config var in this module.
    This doesn't affect the global config.

    WARNING: This function is deprecated, please use load_config instead.
    """
    if "pytest" in sys.modules:
        # During pytest ensure we're not using like olsystem or something
        assert config_file == "conf/openlibrary.yml"
    # for historic reasons
    global runtime_config
    with open(config_file) as in_file:
        runtime_config = yaml.safe_load(in_file)


def load_config(config_file):
    """Loads the config file.

    The loaded config will be available via infogami.config.
    """
    if "pytest" in sys.modules:
        # During pytest ensure we're not using like olsystem or something
        assert config_file == "conf/openlibrary.yml"
    infogami.load_config(config_file)
    copy_settings_to_infogami_config(load_settings(config_file))
    config.login_cookie_name = LOGIN_COOKIE_NAME
    apply_env_overrides()
    setup_infobase_config(config_file)

    # infogami.load_config() forwards smtp_server to web.config but not
    # smtp_port, so web.sendmail() can't be routed to a non-default SMTP
    # port (e.g. mailpit in local dev).
    if config.get("smtp_port"):
        web.config.smtp_port = config.smtp_port

    # This sets web.config.db_parameters
    server.update_config(config.infobase)


def setup_infobase_config(config_file):
    """Reads the infobase config file and assign it to config.infobase.
    The config_file is used as base to resolve relative path, if specified in the config.
    """
    if config.get("infobase_config_file"):
        dir = os.path.dirname(config_file)
        path = os.path.join(dir, config.infobase_config_file)
        with open(path) as in_file:
            config.infobase = yaml.safe_load(in_file)
    else:
        config.infobase = {}
