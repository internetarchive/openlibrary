# i18n Contributor's Guide

**To add or fix a translation, edit [internetarchive/openlibrary-i18n](https://github.com/internetarchive/openlibrary-i18n), not this directory.**

That repository holds the translations for Open Library, one `locale/<lang>/messages.po` per language. No `messages.po` files are committed here: the production image pulls them in when it is built. A language whose file fails the build's safety check shows in English until the file is fixed.

A local copy therefore shows English. To see the translations, run `docker compose exec web ./scripts/i18n-messages pull` and restart `web` and `fast_web`.

A new language needs changes in both repositories, so start by opening an issue on [openlibrary-i18n](https://github.com/internetarchive/openlibrary-i18n/issues).

`messages.pot` in this directory is still the source template. It is regenerated here by the `generate-pot` pre-commit hook, and openlibrary-i18n picks up each change automatically.

For how to write translatable strings in templates and code, see https://docs.openlibrary.org/everyone/internationalization.html
