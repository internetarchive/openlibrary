#!/usr/bin/env python
"""Uploads a monthly dump run's files to archive.org items, as scripts/oldump.sh does, or says what it would upload.

    upload_dumps.py <yyyy-mm-dd> <s3:// prefix of the run> <test|real> [--upload]

The run's files are in <run>/ (the small tables) and <run>/duckdb/ (ol_cdump.txt.gz, ol_dump_<date>.txt.gz and its per-type files).
They go to two items, like oldump.sh's: ol_dump_<date> holds the dump and every table's file, ol_cdump_<date> holds the cdump as
ol_cdump_<date>.txt.gz, each with the metadata collection, year and format:Data. `test` puts the items in archive.org's
test_collection (which empties itself) under identifiers that start with test_; `real` puts them in ol_exports. Without --upload it
only prints the items and files. A file already in an item with the same checksum is skipped, so a run can be repeated.
The keys are IA_ACCESS_KEY_ID and IA_SECRET_ACCESS_KEY; the files are copied to OL_DUCKDB_TEMP_DIRECTORY (or /tmp) one at a time.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from scripts.dump_tables import parse_date, rclone_command, remote

DUMP_TABLE_FILES = (
    "ol_dump_reading-log_{date}.txt.gz",
    "ol_dump_ratings_{date}.txt.gz",
    "ol_dump_covers_metadata_{date}.txt.gz",
    "ol_dump_wikidata_{date}.txt.gz",
)


def listing(prefix: str) -> dict[str, int]:
    """Returns the size of each file directly under an s3:// prefix, by name."""
    command, env = rclone_command("lsjson", "--files-only", remote(prefix))
    result = subprocess.run(command, env=env, check=True, capture_output=True)
    return {entry["Name"]: int(entry["Size"]) for entry in json.loads(result.stdout)}


def plan(date: str, run_files: dict[str, int], duckdb_files: dict[str, int], target: str) -> dict[str, dict]:
    """Returns each item to make: its metadata and its files as (name in the item, source key, size)."""
    if target not in ("test", "real"):
        raise ValueError(f"target is test or real, not {target!r}")
    prefix = "test_" if target == "test" else ""
    metadata = {"collection": "test_collection" if target == "test" else "ol_exports", "year": date[:4], "format": "Data"}
    dump_files = []
    for name, size in sorted(duckdb_files.items()):
        if name.startswith("ol_dump") and name.endswith(f"_{date}.txt.gz"):
            dump_files.append((name, f"duckdb/{name}", size))
    for template in DUMP_TABLE_FILES:
        name = template.format(date=date)
        if name in run_files:
            dump_files.append((name, name, run_files[name]))
    items = {}
    if dump_files:
        items[f"{prefix}ol_dump_{date}"] = {"metadata": metadata, "files": dump_files}
    if "ol_cdump.txt.gz" in duckdb_files:
        items[f"{prefix}ol_cdump_{date}"] = {
            "metadata": metadata,
            "files": [(f"ol_cdump_{date}.txt.gz", "duckdb/ol_cdump.txt.gz", duckdb_files["ol_cdump.txt.gz"])],
        }
    return items


def upload_item(identifier: str, item: dict, run: str) -> None:
    import internetarchive  # noqa: PLC0415 only an upload needs it

    scratch = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
    if scratch:
        Path(scratch).mkdir(parents=True, exist_ok=True)
    for name, key, size in item["files"]:
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            local = Path(directory, name)
            command, env = rclone_command("copyto", remote(f"{run}/{key}"), str(local))
            subprocess.run(command, env=env, check=True)
            if local.stat().st_size != size:
                raise RuntimeError(f"{name} is {local.stat().st_size} bytes after the copy, not {size}")
            responses = internetarchive.upload(
                identifier,
                files={name: str(local)},
                metadata=item["metadata"],
                access_key=os.environ["IA_ACCESS_KEY_ID"],
                secret_key=os.environ["IA_SECRET_ACCESS_KEY"],
                checksum=True,
                retries=300,
                retries_sleep=30,
                verbose=True,
            )
            # A file already in the item with the same checksum gives an empty response with no status code
            if any(getattr(response, "status_code", None) not in (None, 200) for response in responses):
                raise RuntimeError(f"archive.org did not take {identifier}/{name}")
        print(f"uploaded {identifier}/{name} ({size} bytes)", flush=True)


def main(date: str, run: str, target: str, upload: bool) -> int:
    items = plan(date, listing(run), listing(f"{run}/duckdb"), target)
    if not items:
        print(f"no dump files for {date} under {run}", file=sys.stderr)
        return 1
    for identifier, item in items.items():
        print(f"{identifier}  {item['metadata']}")
        for name, _, size in item["files"]:
            print(f"  {name}  {size:,} bytes")
    if not upload:
        print("dry run: nothing uploaded; pass --upload to send these")
        return 0
    for identifier, item in items.items():
        upload_item(identifier, item, run)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date)
    parser.add_argument("run", help="the s3:// prefix of the run, e.g. s3://bucket/runs/monthly-data-dumps-abcde")
    parser.add_argument("target", choices=["test", "real"])
    parser.add_argument("--upload", action="store_true", help="send the files; without it the plan is only printed")
    args = parser.parse_args()
    sys.exit(main(args.date.isoformat(), args.run.rstrip("/"), args.target, args.upload))
