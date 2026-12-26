"""Object storage, such as Ceph's S3 buckets."""

from datetime import timedelta
from functools import cache
from typing import Any

from obstore.store import ObjectStore, from_url


@cache
def get_store(url: str, access_key_id: str | None = None, secret_access_key: str | None = None) -> ObjectStore:
    """The store at s3://bucket or file:///folder, one per URL so its connections are reused.

    S3 takes its endpoint and keys from the standard AWS_* env vars. Pass keys for a bucket that needs different ones.
    """
    keys: dict[str, Any] = {"access_key_id": access_key_id, "secret_access_key": secret_access_key} if access_key_id else {}
    return from_url(
        url,
        **keys,
        # Inside the cluster Ceph is plain HTTP.
        client_options={"timeout": timedelta(seconds=10), "allow_http": True},
        # The defaults retry for minutes, far longer than a request should wait.
        retry_config={"max_retries": 2, "retry_timeout": timedelta(seconds=15)},
    )
