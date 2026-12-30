# Migration Scripts

Scripts found in this directory are meant to support a one-time task (such as a data migration), and likely __do not__ require long-term maintenance.

## `anonymous_store_remediation.py`

Created as a follow-up to [issue #11024](https://github.com/internetarchive/openlibrary/pull/11024), this script identifies and removes any remaining `account-email` store entries that are associated with anonymized accounts.

## `delete_merge_debug.py`

This script was created in support of [issue #10887](https://github.com/internetarchive/openlibrary/issues/10887).  When executed, it will delete all entries having `type` `merge-authors-debug` from the `store` and `store_index` tables.

## `write_prefs_to_store.py`

Created as a follow-up to [issue #10920](https://github.com/internetarchive/openlibrary/pull/10920), this script writes preferences from the `thing` table to the `store`.  If executed with the `--legacy` flag, _all_ preferences in the `thing` table will be written to `store`.

## `update_legacy_preferences.py`

Created in support of [issue #11009](https://github.com/internetarchive/openlibrary/issues/11009).  When executed, this will update all legacy preference objects, removing `pda` and `rpd` key-value pairs.


## `cleanup_empty_work_authors.py`

Created as step 2 of issue #15178. It removes work-author entries without
`author.key` from the latest stored work revisions. Valid entries and their
order are preserved. The script defaults to dry-run; `--apply` is required
to save changes through Infobase as `ImportBot`. Completed records are not
modified again on subsequent runs.

Run it from the repository root as `python -m scripts.migrations.cleanup_empty_work_authors`.
