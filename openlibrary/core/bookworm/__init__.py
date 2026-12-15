"""BookWorm / v2 typed-patch store (proof of concept).

v2 tables live in a second logical database reached through the
``bookworm_db`` facade in ``openlibrary.core.async_db``, distinct from the main
Open Library pool. Catalog references are key-strings only — no cross-database
foreign key or join — so the database can later move to its own Postgres
instance by config alone.
"""
