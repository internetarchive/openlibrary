#!/usr/bin/env python3
import os
import sys
from datetime import UTC, datetime

from openlibrary.setup import setup_for_script
from openlibrary.utils.request_context import site


def delete_old_links():
    deleted = retained = 0
    for doc in site.get().store.values(type="account-link"):
        expiry_date = datetime.strptime(doc["expires_on"], "%Y-%m-%dT%H:%M:%S.%f")
        # Make expiry_date timezone-aware:
        expiry_date = expiry_date.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        key = doc["_key"]
        if expiry_date > now:
            print("Deleting link %s" % (key))
            del site.get().store[key]
            deleted += 1
        else:
            print("Retaining link %s" % (key))
            retained += 1
    print(f"job_summary job=expire-unverified-accounts deleted={deleted} retained={retained}", flush=True)


def main():
    setup_for_script(os.environ["OL_CONFIG"])
    delete_old_links()
    return 0


if __name__ == "__main__":
    sys.exit(main())
