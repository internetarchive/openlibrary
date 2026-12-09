"""Typed coverstore settings, read from env vars, coverstore.yml and defaults.

An env var named ``COVERSTORE_`` + the field name in upper case (``__`` between nested names)
beats coverstore.yml, which beats the field's default. A field with a ``validation_alias`` is
read only from the env var of that name.
"""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from openlibrary.settings import YamlFileSettings

EMPTY_GIF = str(Path(__file__).parents[2] / "static" / "images" / "empty.gif")


class CoverstoreSettings(YamlFileSettings):
    model_config = SettingsConfigDict(env_prefix="COVERSTORE_")

    # The same in every environment. A nested value from coverstore.yml beats the nested ones.
    default_image: str = EMPTY_GIF
    db_parameters__dbn: str = Field("postgres", validation_alias="COVERSTORE_DB_ENGINE")
    db_parameters__db: str = Field("coverstore", validation_alias="COVERSTORE_DB_NAME")

    # Different in each environment. No defaults, so a host that sets none of these env vars keeps
    # its YAML values. A list is set as JSON, e.g. COVERSTORE_BLOCKED_COVERS='[123, 456]'.
    data_root: str | None = None
    # Cover ids below this times IMAGES_PER_ITEM redirect to their zip on archive.org.
    max_coveritem_index: int | None = None
    blocked_covers: list[int] | None = None
    no_proxy_addresses: list[str] | None = None
    db_parameters__host: str | None = Field(None, validation_alias="COVERSTORE_DB_HOST")
    db_parameters__port: int | None = Field(None, validation_alias="COVERSTORE_DB_PORT")
    sentry__enabled: bool | None = None
    sentry__environment: str | None = None
    sentry__traces_sample_rate: float | None = None
    # Open Library's database and memcache, with the main app's env var names. Without a default:
    # oldb.py treats a missing ol_db_parameters or ol_memcache_servers as "not configured".
    ol_db_parameters__dbn: str | None = Field(None, validation_alias="OL_DB_ENGINE")
    ol_db_parameters__db: str | None = Field(None, validation_alias="OL_DB_NAME")
    ol_db_parameters__host: str | None = Field(None, validation_alias="OL_DB_HOST")
    ol_db_parameters__port: int | None = Field(None, validation_alias="OL_DB_PORT")
    ol_memcache_servers: list[str] | None = Field(None, validation_alias="OL_MEMCACHE_SERVERS")

    # Secrets, which Kubernetes injects from OpenBao. Unset, the YAML value stays.
    db_parameters__user: SecretStr | None = Field(None, validation_alias="COVERSTORE_DB_USERNAME")
    db_parameters__password: SecretStr | None = Field(None, validation_alias="COVERSTORE_DB_PASSWORD")
    ol_db_parameters__user: SecretStr | None = Field(None, validation_alias="OL_DB_USERNAME")
    ol_db_parameters__password: SecretStr | None = Field(None, validation_alias="OL_DB_PASSWORD")
    # Not SENTRY_DSN: coverstore reports to its own Sentry project.
    sentry__dsn: SecretStr | None = Field(None, validation_alias="COVERSTORE_SENTRY_DSN")
    # The same IA proxy as the main app's. Not HTTP_PROXY: HTTP libraries read that name themselves.
    http_proxy: SecretStr | None = Field(None, validation_alias="OL_HTTP_PROXY")


def load_settings(config_file: str) -> CoverstoreSettings:
    class _CoverstoreSettingsFromFile(CoverstoreSettings):
        model_config = SettingsConfigDict(yaml_file=config_file, title="CoverstoreSettings")

    return _CoverstoreSettingsFromFile()
