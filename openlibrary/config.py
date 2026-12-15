"""Utility for loading config file."""

import os
import sys
from typing import Any

import web
import yaml

import infogami
from infogami import config
from infogami.infobase import server

runtime_config: dict[str, Any] = {}

# Env var -> dotted path in openlibrary.yml. A set, non-empty env var replaces the
# YAML value, so Kubernetes can inject secrets from OpenBao while deploys without
# the env var keep reading the YAML.
ENV_OVERRIDES: dict[str, str] = {
    "SENTRY_DSN": "sentry.dsn",
}


def apply_env_overrides() -> None:
    """Copy each set env var in ENV_OVERRIDES into infogami's config.

    Must run after infogami.load_config(), which would otherwise overwrite these values.
    """
    for env_var, path in ENV_OVERRIDES.items():
        if not (value := os.environ.get(env_var)):
            continue
        top, *rest = path.split(".")
        if not rest:
            setattr(config, top, value)
            continue
        if not isinstance(config.get(top), dict):
            setattr(config, top, web.storage())
        node = config.get(top)
        *parents, leaf = rest
        for key in parents:
            if not isinstance(node.get(key), dict):
                node[key] = web.storage()
            node = node[key]
        node[leaf] = value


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
    apply_env_overrides()
    setup_infobase_config(config_file)

    # infogami.load_config() forwards smtp_server to web.config but not
    # smtp_port, so web.sendmail() can't be routed to a non-default SMTP
    # port (e.g. mailpit in local dev).
    if config.get("smtp_port"):
        web.config.smtp_port = config.smtp_port

    # This sets web.config.db_parameters
    server.update_config(config.infobase)

    # Optional DSN for the BookWorm/v2 second logical database. Absent, async_db
    # defaults it to the main cluster with the database name overridden, so a
    # same-cluster second DB needs no config; set this to move it to a separate
    # Postgres instance.
    if config.get("bookworm_db_parameters"):
        web.config.bookworm_db_parameters = config.bookworm_db_parameters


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
