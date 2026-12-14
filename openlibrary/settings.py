"""Typed Open Library settings, read from env vars, the YAML config file and defaults.

An env var named ``OL_`` + the field name in upper case (``__`` between nested names) beats
the YAML config file, which beats the field's default. A field with a ``validation_alias``
is read only from the env var of that name.
"""

from typing import Self

import web
from pydantic import Field, Json, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from infogami import config


class YamlFileSettings(BaseSettings):
    """Settings read from env vars, then the YAML file named by model_config's yaml_file, then the field defaults."""

    model_config = SettingsConfigDict(env_nested_delimiter="__", env_ignore_empty=True, extra="ignore", hide_input_in_errors=True)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, env_settings, YamlConfigSettingsSource(settings_cls)

    @classmethod
    def from_yaml_file(cls, config_file: str | None) -> Self:
        """Load the settings with config_file, if any, as the YAML source."""

        # yaml_file can only be set on the class, so each call makes a subclass with it.
        class _FromFile(cls):  # type: ignore[valid-type,misc]
            model_config = SettingsConfigDict(yaml_file=config_file, title=cls.__name__)

        return _FromFile()


class Settings(YamlFileSettings):
    model_config = SettingsConfigDict(env_prefix="OL_")

    from_address: str = "Open Library <noreply@archive.org>"
    # Seconds to wait on archive.org's loan and search APIs
    http_request_timeout: int = 30

    bookreader_host: str = "archive.org"
    # Dev and tests point these at the mock services.
    ia_xauth_api_url: str = "https://archive.org/services/xauthn/"
    ia_s3_auth_url: str = "https://s3.us.archive.org?check_auth=1"
    ia_loan_api_url: str = "https://archive.org/services/openlibrary.php"
    ia_availability_api_v2_url: str = "https://archive.org/services/availability/"
    recaptcha_url: str = "https://www.google.com/recaptcha/api/siteverify"

    # The async cache (openlibrary/core/async_cache.py) that FastAPI code uses, as a cashews URL. "mem://"
    # keeps a small cache in each process; production points this at Valkey, e.g. "redis://ol-valkey:6379/".
    async_cache_url: str = "mem://"
    # Keep each cache.memoize(engine="memcache") entry with a string key, every cache.memcache_memoize entry and
    # every cache.shared_cache() entry in async_cache_url's Valkey instead of memcached. Tuple keys follow the next setting,
    # and everything stays on memcached while async_cache_url isn't a redis:// URL.
    memoize_to_valkey: bool = False
    # The same for tuple keys, e.g. ("d" + work.key, "e"). The Infobase edit hook deletes them, and they expire after an hour. So turn
    # it on only where async_cache_url is a shared Valkey (under "mem://" an edit clears only its own process's copy), and
    # only once every Infobase write runs in a process that has it on (in_process_writes), not in the Infobase service.
    memoize_tuple_keys_to_valkey: bool = False
    # Read Infobase's document cache (each document's JSON by key) from async_cache_url's Valkey instead of memcached.
    # Writes still update memcached, so turning it off is safe at any time. See openlibrary/core/infobase_cache.py.
    infobase_cache_to_valkey: bool = False

    # Infobase writes run in-process, in web.py, FastAPI and scripts, instead of through the infobase service. This also
    # stops the infobase service's write log and HTTP listeners; the Solr updater reads the transaction table.
    in_process_writes: bool = True

    # Lets search requests override Solr query parameters, for debugging; off outside local dev.
    expose_solr_internals_params: bool = False

    # Author keys, e.g. "/authors/OL123A", whose pages and books/works return 404. Production sets
    # its list outside the code, so which authors are excluded isn't published here.
    author_exclusions: list[str] = []

    # The same in every environment. A nested YAML value, or infobase.yml's, still beats the nested
    # ones: see copy_settings_to_infogami_config.
    errorlog: str = "/var/log/openlibrary/ol-errors"
    plugin_worksearch__spellcheck_count: int = 3
    admin__nagios_url: str = "http://monitor.us.archive.org/cgi-bin/nagios3/status.cgi?hostgroup=24.openlibrary&style=detail"
    sentry__profiles_sample_rate: float = 0.05
    amazon_creators_api__id: str = "internetarchi-20"
    amazon_creators_api__version: str = "3.1"
    infobase__account_bot: str = "/people/AccountBot"
    infobase__user_root: str = "/people/"
    infobase__verify_user_email: bool = True
    infobase__plugins: list[str] = ["openlibrary.olbase"]
    infobase__cache__type: str = "memcache"
    infobase__use_transaction_details_table: bool = True

    # Different in each environment: where each service is, and whether this is production. No
    # defaults, so a host that sets none of these env vars keeps its YAML values. A list is set as
    # JSON, e.g. OL_MEMCACHE_SERVERS='["ol-mem0:11211", "ol-mem1:11211"]'.
    servername: str | None = None
    infobase_server: str | None = None
    smtp_server: str | None = None
    coverstore_url: str | None = None
    coverstore_public_url: str | None = None
    affiliate_server: str | None = None
    job_metrics_url: str | None = None
    memcache_servers: list[str] | None = None
    no_proxy_addresses: list[str] | None = None
    lenny_redirect_uri: str | None = None
    graphite_base_url: str | None = None
    debug: bool | None = None
    plugin_worksearch__solr_base_url: str | None = None
    plugin_inside__search_endpoint: str | None = None
    admin__statsd_server: str | None = None
    infobase__db_parameters__engine: str | None = Field(None, validation_alias="OL_DB_ENGINE")
    infobase__db_parameters__host: str | None = Field(None, validation_alias="OL_DB_HOST")
    infobase__db_parameters__port: int | None = Field(None, validation_alias="OL_DB_PORT")
    infobase__db_parameters__database: str | None = Field(None, validation_alias="OL_DB_NAME")
    # Not a default: a non-empty db_parameters means a database is configured.
    infobase__db_parameters__maxcached: int | None = Field(None, validation_alias="OL_DB_MAXCACHED")
    # Production's database differs from the schema in Infobase, which these default to.
    infobase__use_bot_column: bool | None = None
    infobase__use_machine_comment: bool | None = None
    infobase__cache__servers: list[str] | None = None
    sentry__enabled: bool | None = None
    sentry__environment: str | None = None
    sentry__traces_sample_rate: float | None = None
    sentry__frontend__dsn: str | None = None
    sentry__frontend__sample_rate: float | None = None
    plugin_recaptcha__public_key: str | None = None
    plugin_invisible_recaptcha__public_key: str | None = None

    # Secrets, which Kubernetes injects from OpenBao. "__" in a field name is a "." in its
    # infogami config path, so sentry__dsn is config.sentry.dsn. Unset, the YAML value stays.
    sentry__dsn: SecretStr | None = Field(None, validation_alias="SENTRY_DSN")
    # Shared with archive.org
    ia_access_secret: SecretStr | None = Field(None, validation_alias="IA_ACCESS_SECRET")
    ia_ol_shared_key: SecretStr | None = Field(None, validation_alias="IA_OL_SHARED_KEY")
    ia_sync_secret: SecretStr | None = Field(None, validation_alias="IA_SYNC_SECRET")
    fts_context: SecretStr | None = Field(None, validation_alias="FTS_CONTEXT")
    # IA S3 key pairs
    ia_ol_xauth_s3__s3_key: SecretStr | None = Field(None, validation_alias="IA_OL_XAUTH_S3_KEY")
    ia_ol_xauth_s3__s3_secret: SecretStr | None = Field(None, validation_alias="IA_OL_XAUTH_S3_SECRET")
    ia_ol_metadata_write_s3__s3_key: SecretStr | None = Field(None, validation_alias="IA_OL_METADATA_WRITE_S3_KEY")
    ia_ol_metadata_write_s3__s3_secret: SecretStr | None = Field(None, validation_alias="IA_OL_METADATA_WRITE_S3_SECRET")
    # Not HTTP_PROXY: HTTP libraries read that name themselves.
    http_proxy: SecretStr | None = Field(None, validation_alias="OL_HTTP_PROXY")
    # Open Library's own
    admin_password: SecretStr | None = Field(None, validation_alias="OL_ADMIN_PASSWORD")
    otp_seed: SecretStr | None = Field(None, validation_alias="OTP_SEED")
    internal_tests_api_key: SecretStr | None = Field(None, validation_alias="INTERNAL_TESTS_API_KEY")
    # The Solr updater runs outside the cluster, where it can't reach Valkey, so it POSTs its
    # progress to /search/status.json with this shared secret. Unset, that endpoint stays closed.
    solr_updater_status_secret: SecretStr | None = Field(None, validation_alias="SOLR_UPDATER_STATUS_SECRET")
    # Infobase, as a library: database reads, password hashing and token encryption. Only the
    # database/username/password form of infobase.yml's db_parameters reads these two.
    infobase__db_parameters__username: SecretStr | None = Field(None, validation_alias="OL_DB_USERNAME")
    infobase__db_parameters__password: SecretStr | None = Field(None, validation_alias="OL_DB_PASSWORD")
    infobase__secret_key: SecretStr | None = Field(None, validation_alias="INFOBASE_SECRET_KEY")
    features__debug__value: SecretStr | None = Field(None, validation_alias="DEBUG_FEATURE_TOKEN")
    # Third parties
    amazon_creators_api__key: SecretStr | None = Field(None, validation_alias="AMAZON_CREATORS_API_KEY")
    amazon_creators_api__secret: SecretStr | None = Field(None, validation_alias="AMAZON_CREATORS_API_SECRET")
    plugin_recaptcha__private_key: SecretStr | None = Field(None, validation_alias="RECAPTCHA_PRIVATE_KEY")
    plugin_invisible_recaptcha__private_key: SecretStr | None = Field(None, validation_alias="INVISIBLE_RECAPTCHA_PRIVATE_KEY")
    github_api_token: SecretStr | None = Field(None, validation_alias="GITHUB_API_TOKEN")
    jenkins_token: SecretStr | None = Field(None, validation_alias="JENKINS_TOKEN")
    standard_ebooks_key: SecretStr | None = Field(None, validation_alias="STANDARD_EBOOKS_KEY")
    lenny_nodes: Json[dict[str, dict[str, SecretStr]]] | None = Field(None, validation_alias="LENNY_NODES_JSON")


_settings: Settings | None = None


def load_settings(config_file: str | None) -> Settings:
    """Load the settings, reading the same YAML file passed to infogami.load_config(), if any."""

    global _settings
    _settings = Settings.from_yaml_file(config_file)
    return _settings


def get_settings() -> Settings:
    if _settings is None:
        raise RuntimeError("Settings are not loaded yet: call openlibrary.settings.load_settings() first")
    return _settings


def copy_settings_to_infogami_config(settings: Settings) -> None:
    """Set each setting that isn't None on infogami's config, where Open Library and infogami code still read it.

    See copy_settings; a nested value already in the config can come from infobase.yml too.
    """
    copy_settings(settings, vars(config))
    # infogami.load_config() already copied the YAML's smtp_server here; web.sendmail() reads this one.
    if settings.smtp_server:
        web.config.smtp_server = settings.smtp_server
    # web.py turns debug on in any process that isn't a web server, and a database opened while it's on
    # prints every query. infogami.load_config() copies only a config file's debug here, so a script run
    # without one needs OL_DEBUG copied too.
    if settings.debug is not None:
        web.config.debug = settings.debug
    # The debug feature is on for requests with ?debug=<DEBUG_FEATURE_TOKEN>. Without a token it stays
    # undefined: infogami's queryparam filter with no value would match every request without ?debug.
    if settings.features__debug__value:
        debug_feature = vars(config)["features"]["debug"]
        debug_feature.setdefault("filter", "queryparam")
        debug_feature.setdefault("name", "debug")


def copy_settings(settings: BaseSettings, root: dict) -> None:
    """Set each setting that isn't None in root, a config loaded from the same YAML file.

    Each replaces the config's value, except a nested field's default, which only fills a gap: the
    settings read only top-level YAML keys, so a nested YAML value such as plugin_worksearch.spellcheck_count
    is already in the config and must win over the default. (A top-level default does replace the
    config's, which may be the config's own default, e.g. infogami's from_address.)
    """
    for name in type(settings).model_fields:
        if (value := getattr(settings, name)) is None:
            continue
        value = _reveal_secrets(value)
        *parents, leaf = name.split("__")
        only_fills_gap = bool(parents) and name not in settings.model_fields_set
        node = root
        for key in parents:
            if not isinstance(node.get(key), dict):
                if only_fills_gap and node.get(key) is not None:
                    break
                node[key] = web.storage()
            node = node[key]
        else:
            if not (only_fills_gap and leaf in node):
                node[leaf] = value


def _reveal_secrets(value):
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, dict):
        return {k: _reveal_secrets(v) for k, v in value.items()}
    return value
