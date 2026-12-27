"""Utility for loading config file."""

import os
import sys
from typing import Any

import web
import yaml

import infogami
from infogami import config
from infogami.infobase import cache, lru, server
from infogami.infobase import config as infobase_config
from openlibrary.settings import copy_settings_to_infogami_config, load_settings

runtime_config: dict[str, Any] = {}

# nginx (docker/nginx.conf, docker/web_nginx.conf) reads the auth cookie by this name; renaming it logs every user out.
LOGIN_COOKIE_NAME = "session"
# Also the name of the site's row in the Infobase database.
SITE_NAME = "openlibrary.org"
PLUGIN_MODULES = ["openlibrary", "infogami.plugins.links", "infogami.plugins.api"]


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
    """Loads the config into infogami.config and sets up Infobase, for scripts.

    Without config_file, the config comes from env vars and code defaults alone.
    """
    if "pytest" in sys.modules:
        # During pytest ensure we're not using like olsystem or something
        assert config_file in ("conf/openlibrary.yml", None)
    load_infogami_config(config_file)

    # This sets web.config.db_parameters
    server.update_config(config.infobase)


def load_infogami_config(config_file: str | None) -> None:
    """Loads the config file, then env vars and code defaults (see openlibrary.settings), into infogami.config.

    :param config_file: the YAML config file, or None to load as if it were an empty mapping
    """
    if config_file:
        infogami.load_config(config_file)
    else:
        _load_empty_infogami_config()
    config.login_cookie_name = LOGIN_COOKIE_NAME
    config.site = SITE_NAME
    config.plugin_modules = PLUGIN_MODULES
    setup_infobase_config(config_file)
    copy_settings_to_infogami_config(load_settings(config_file))

    # infogami.load_config() forwards smtp_server to web.config but not
    # smtp_port, so web.sendmail() can't be routed to a non-default SMTP
    # port (e.g. mailpit in local dev).
    if smtp_port := config.get("smtp_port"):
        web.config.smtp_port = smtp_port


def _load_empty_infogami_config() -> None:
    """Has the side effects infogami.load_config() has on a file holding just `{}`."""
    sys.path += config.get("python_path", [])
    config.db_parameters = server.parse_db_parameters(config.db_parameters)
    web.config.db_parameters = config.db_parameters
    if cache_size := config.get("cache_size"):
        cache.global_cache = lru.LRU(cache_size)
    if secret_key := config.get("secret_key"):
        infobase_config.secret_key = secret_key
    if smtp_server := config.get("smtp_server"):
        web.config.smtp_server = smtp_server


def setup_infobase_config(config_file):
    """Reads the infobase config file, named relative to config_file, into config.infobase.
    Without one, config.infobase is the `infobase` section of config_file, if any.
    """
    if config_file and config.get("infobase_config_file"):
        dir = os.path.dirname(config_file)
        path = os.path.join(dir, config.infobase_config_file)
        with open(path) as in_file:
            config.infobase = yaml.safe_load(in_file)
    else:
        config.infobase = config.get("infobase") or {}
