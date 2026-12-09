"""Utility for loading config file."""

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
    """Loads the config file.

    The loaded config will be available via infogami.config.
    """
    if "pytest" in sys.modules:
        # During pytest ensure we're not using like olsystem or something
        assert config_file == "conf/openlibrary.yml"
    infogami.load_config(config_file)
    config.login_cookie_name = LOGIN_COOKIE_NAME
    config.site = SITE_NAME
    config.plugin_modules = PLUGIN_MODULES
    setup_infobase_config(config_file)
    copy_settings_to_infogami_config(load_settings(config_file))

    # infogami.load_config() forwards smtp_server to web.config but not
    # smtp_port, so web.sendmail() can't be routed to a non-default SMTP
    # port (e.g. mailpit in local dev).
    if config.get("smtp_port"):
        web.config.smtp_port = config.smtp_port

    # This sets web.config.db_parameters
    server.update_config(config.infobase)


def setup_infobase_config(config_file):
    """Reads the infobase config file, named relative to config_file, into config.infobase.
    Without one, config.infobase is the `infobase` section of config_file, if any.
    """
    if config.get("infobase_config_file"):
        dir = os.path.dirname(config_file)
        path = os.path.join(dir, config.infobase_config_file)
        with open(path) as in_file:
            config.infobase = yaml.safe_load(in_file)
    else:
        config.infobase = config.get("infobase") or {}
