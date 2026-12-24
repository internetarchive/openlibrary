#!/usr/bin/env python
"""Generates the monthly dump and its per-type files from the cdump with DuckDB, and compares them with oldump.py's.

    dump_duckdb.py <yyyy-mm-dd or empty for yesterday> <cdump or Parquet directory/> <store> [<reference store>] [--compare-only]

The dump keeps the latest revision of each document in the cdump. <store>/ol_dump_<date>.txt.gz holds all of them
and ol_dump_<editions|authors|works|redirects|deletes|lists|other>_<date>.txt.gz one type each, as oldump.py sort, dump
and split write them: `type, key, revision, timestamp, json` separated by tabs, in no particular order. The cdump and the
stores are local paths or s3:// URLs; the reference store holds the files oldump.py wrote from the same cdump; without one nothing is compared,
and --compare-only compares files already in <store> without writing them. A file
whose lines differ from its reference by more than OL_DUCKDB_MAX_DIFF_RATIO (default 0) of them fails the run.
Instead of the cdump it can read the Parquet files data_parquet.py --columns wrote, if the path ends in `/`: each key's latest revision
is found from their `key` and `timestamp` columns, then each file's documents are read once and cut by type, so a failed run is picked up
again from its last file, and the cdump need not exist yet. OL_DUCKDB_FILES_AT_ONCE (default 3) files are read at a time.
DuckDB's resources come from the OL_DUCKDB_* variables dump_tables_duckdb.py describes.
OL_DUCKDB_SHARDS is how many pieces the cdump is cut into by the hash of the key to find each key's latest revision; a piece's memory
and disk grow with the cdump divided by this. Unset, it is the size of the cdump over 800 MB, at least 8 and at most 512.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import duckdb

from openlibrary.utils.job_metrics import JobMetrics
from scripts.cdump_duckdb import cdump_query, is_parquet, parquet_files, wanted
from scripts.drain_pageviews import connect
from scripts.dump_tables import parse_date, rclone_command, remote
from scripts.dump_tables_duckdb import compare, finished_chunks, judge, limit_resources, publish, publish_saved, save_chunk, show, write_empty_gzip

# The dump's per-type files; documents of every other type go in "other"
TYPES = ("edition", "author", "work", "redirect", "delete", "list")
BUCKETS = [f"{t}s" for t in TYPES] + ["other"]
BUCKET_SQL = "CASE type " + " ".join(f"WHEN '/type/{t}' THEN '{t}s'" for t in TYPES) + " ELSE 'other' END"


# Chosen to give the 64 shards that worked for the 53 GB cdump of 2026-12-21 (about 830 MB each), not measured: more shards also mean more
# open writers in the first pass, so how far this scales is not known
SHARD_BYTES = 800_000_000
MIN_SHARDS, MAX_SHARDS = 8, 512


def input_bytes(path: str) -> int:
    """Returns the size of a local path or an s3:// URL; raises if it can't be read, since a guess would pick the wrong number of shards."""
    if not path.startswith("s3://"):
        return Path(path).stat().st_size
    command, env = rclone_command("size", "--json", remote(path))
    listing = subprocess.run(command, env=env, check=True, capture_output=True)
    try:
        return int(json.loads(listing.stdout)["bytes"])
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"could not read the size of {path} from rclone: {listing.stdout[:200]!r}") from e


def shard_count(cdump_bytes: int) -> int:
    """Returns how many shards keep one under SHARD_BYTES of the gzip cdump, within MIN_SHARDS and MAX_SHARDS."""
    return min(MAX_SHARDS, max(MIN_SHARDS, -(-cdump_bytes // SHARD_BYTES)))


def name(bucket: str | None, upto: str) -> str:
    """Returns the name of the file of a type's documents, or of all of them."""
    return f"ol_dump_{upto}.txt.gz" if bucket is None else f"ol_dump_{bucket}_{upto}.txt.gz"


def latest_revisions(con: duckdb.DuckDBPyConnection, data: str, upto: str) -> None:
    """Makes the table `latest` of the (thing_id, revision) of each key's latest revision among the cdump's rows."""
    con.execute(
        f"""CREATE TABLE latest AS
        WITH kept AS (SELECT thing_id, revision, key FROM read_parquet('{data}part-*.parquet') WHERE {wanted(upto)})
        SELECT thing_id, revision FROM kept SEMI JOIN (SELECT key, max(revision) AS revision FROM kept GROUP BY key) USING (key, revision)"""
    )


def join_files(sources: list[str], target: str) -> None:
    """Writes the files, joined end to end, to the target; local paths or s3:// URLs."""
    if not target.startswith("s3://"):
        with open(target, "wb") as out:
            for source in sources:
                with open(source, "rb") as part:
                    shutil.copyfileobj(part, out)
        return
    command, env = rclone_command("rcat", remote(target))
    with subprocess.Popen(command, stdin=subprocess.PIPE, env=env) as rcat:
        assert rcat.stdin
        for source in sources:
            cat, cat_env = rclone_command("cat", remote(source))
            subprocess.run(cat, env=cat_env, stdout=rcat.stdin, check=True)
        rcat.stdin.close()
    if rcat.returncode:
        raise duckdb.Error(f"rclone rcat {target} exited {rcat.returncode}")


def publish_bucket(chunks: int, prefix: str, target: str) -> None:
    """Joins what the chunks stored under an s3:// prefix into the target, which is an empty gzip file if there is nothing."""
    command, env = rclone_command("lsf", "--recursive", "--files-only", remote(prefix))
    listing = subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout.split()
    if any(not name.endswith(".done") for name in listing):
        publish_saved(chunks, prefix, target)
    else:
        write_empty_gzip(target)
        command, env = rclone_command("purge", remote(prefix))
        subprocess.run(command, env=env, check=False)


def write_from_parquet(con: duckdb.DuckDBPyConnection, upto: str, data: str, store: str, metrics: JobMetrics) -> None:
    """Writes the dump's files from the Parquet files in `data`, one file at a time."""
    started = time.monotonic()
    spill = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
    if spill:
        Path(spill).mkdir(parents=True, exist_ok=True)
    files = parquet_files(con, data)
    latest_revisions(con, data, upto)
    metrics.set("write_seconds", round(time.monotonic() - started, 1), table="latest")
    started = time.monotonic()
    # An s3:// store keeps each file's output under <store>/ol_dump.parts/<type>/ as it goes, so a run that fails is picked up again
    # from its last file
    saved = f"{store}/ol_dump.parts" if store.startswith("s3://") else None
    done = set.intersection(*(finished_chunks(f"{saved}/{kind}") for kind in BUCKETS)) if saved else set()
    with tempfile.TemporaryDirectory(dir=spill) as work:
        parts = Path(work, "parts")
        parts.mkdir()

        def write_file(cursor: duckdb.DuckDBPyConnection, number: int, file: str) -> None:
            target = parts / f"{number:06d}"
            # Each thread writes a gzip file of its own; gzip files joined end to end read as one
            cursor.execute(
                f"""COPY (SELECT type, key, revision, timestamp, doc, {BUCKET_SQL} AS bucket FROM ({cdump_query(file, upto, only="latest")}))
                TO '{target}' (FORMAT csv, DELIMITER '\t', QUOTE '', ESCAPE '', HEADER false, COMPRESSION gzip, PARTITION_BY (bucket))"""
            )
            if saved:
                for kind in BUCKETS:
                    save_chunk(sorted(target.glob(f"bucket={kind}/*")), number, f"{saved}/{kind}")
                shutil.rmtree(target)

        todo = [(number, file) for number, file in enumerate(files) if number not in done]
        # One file keeps only a few of DuckDB's threads busy, so several are made at once
        with ThreadPoolExecutor(int(os.environ.get("OL_DUCKDB_FILES_AT_ONCE", "3"))) as pool:
            for future in [pool.submit(write_file, con.cursor(), number, file) for number, file in todo]:
                future.result()
        for kind in BUCKETS:
            file_name = f"{store}/{name(kind, upto)}"
            if saved:
                publish_bucket(len(files), f"{saved}/{kind}", file_name)
            elif pieces := sorted(parts.glob(f"*/bucket={kind}/*")):
                publish(pieces, file_name)
            else:
                write_empty_gzip(file_name)
        join_files([f"{store}/{name(kind, upto)}" for kind in BUCKETS], f"{store}/{name(None, upto)}")
    metrics.set("write_seconds", round(time.monotonic() - started, 1), table="ol_dump")


def main(upto: str, cdump: str, store: str, reference: str | None, compare_only: bool) -> int:
    if not store.startswith("s3://"):
        Path(store).mkdir(parents=True, exist_ok=True)
    con = connect(next((path for path in (cdump, store, reference or "") if path.startswith("s3://")), cdump))
    limit_resources(con)
    columns = "{'type': 'VARCHAR', 'key': 'VARCHAR', 'revision': 'BIGINT', 'timestamp': 'VARCHAR', 'doc': 'VARCHAR'}"
    source = f"read_csv('{cdump}', delim='\\t', quote='', escape='', header=false, auto_detect=false, max_line_size=33554432, columns={columns})"
    bucket = BUCKET_SQL
    failed = []
    with JobMetrics("monthly-data-dumps-duckdb") as metrics:
        metrics.summary(date=upto)
        if not compare_only and is_parquet(cdump):
            write_from_parquet(con, upto, cdump, store, metrics)
        elif not compare_only:
            started = time.monotonic()
            spill = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
            if spill:
                Path(spill).mkdir(parents=True, exist_ok=True)
            shards = int(os.environ.get("OL_DUCKDB_SHARDS") or shard_count(input_bytes(cdump)))
            with tempfile.TemporaryDirectory(dir=spill) as work:
                shuffled, parts = Path(work, "shuffled"), Path(work, "parts")
                # The cdump holds every revision of every document and does not fit in memory or on the pod's disk as one table, so
                # it is read once and cut by the hash of the key into shards, and each shard, which holds all of its keys' revisions,
                # is cut down to the latest ones on its own. A bigger cdump takes more shards, not more memory or disk for a shard.
                con.execute(
                    f"""COPY (SELECT type, key, revision, timestamp, doc, hash(key) % {shards} AS shard FROM {source})
                    TO '{shuffled}' (FORMAT parquet, COMPRESSION zstd, PARTITION_BY (shard))"""
                )
                metrics.set("write_seconds", round(time.monotonic() - started, 1), table="shuffled")
                started = time.monotonic()
                for shard in range(shards):
                    if not list(shuffled.glob(f"shard={shard}/*.parquet")):
                        continue
                    con.execute(
                        f"""COPY (
                          SELECT type, key, revision, timestamp, doc, {bucket} AS bucket FROM read_parquet('{shuffled}/shard={shard}/*.parquet')
                          QUALIFY rank() OVER (PARTITION BY key ORDER BY revision DESC) = 1
                        ) TO '{parts}' (FORMAT csv, DELIMITER '\t', QUOTE '', ESCAPE '', HEADER false, COMPRESSION gzip, PARTITION_BY (bucket),
                          APPEND, FILENAME_PATTERN 'shard{shard}_{{uuid}}')"""
                    )
                    shutil.rmtree(shuffled / f"shard={shard}")
                metrics.set("write_seconds", round(time.monotonic() - started, 1), table="partitioned")
                for i, kind in enumerate([None, *BUCKETS]):
                    started = time.monotonic()
                    pattern = "bucket=*" if kind is None else f"bucket={kind}"
                    files = sorted(file for file in Path(parts).glob(f"{pattern}/*") if file.is_file())
                    try:
                        if files:
                            publish(files, f"{store}/{name(kind, upto)}")
                        else:
                            # A type with no documents still has its file, as oldump.py's split makes it
                            write_empty_gzip(f"{store}/{name(kind, upto)}")
                    except duckdb.Error as e:
                        print(f"{name(kind, upto)}: FAILED: {e}")
                        failed.append(name(kind, upto))
                        continue
                    metrics.set("write_seconds", round(time.monotonic() - started, 1), table=f"ol_dump_{kind or 'all'}")
                    metrics.progress(i + 1, len(BUCKETS) + 1)
        if reference:
            for i, file in enumerate([None, *BUCKETS]):
                file_name = name(file, upto)
                if file_name in failed:
                    continue
                started = time.monotonic()
                try:
                    old_rows, new_rows, only_old, only_new, sample_old, sample_new = compare(con, "cdump", f"{reference}/{file_name}", f"{store}/{file_name}")
                except duckdb.Error as e:
                    print(f"{file_name}: FAILED: {e}")
                    failed.append(file_name)
                    continue
                table = file_name.removesuffix(f"_{upto}.txt.gz")
                metrics.set("compare_seconds", round(time.monotonic() - started, 1), table=table)
                metrics.set("rows", new_rows, table=table)
                verdict, fails = judge(old_rows, new_rows, only_old, only_new, float(os.environ.get("OL_DUCKDB_MAX_DIFF_RATIO", "0")))
                print(f"{file_name}: {new_rows} lines, oldump.py's {old_rows} lines: {verdict}")
                if only_old or only_new:
                    metrics.set("differing_rows", max(only_old, only_new), table=table)
                    print(f"  only in oldump.py's: {only_old}, first 5: {show(sample_old)}\n  only in duckdb's: {only_new}, first 5: {show(sample_new)}")
                if fails:
                    failed.append(file_name)
                metrics.progress(i + 1, len(BUCKETS) + 1)
        metrics.set("failed_tables", len(failed))
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="the date in the file names; empty means yesterday")
    parser.add_argument("cdump")
    parser.add_argument("store")
    parser.add_argument("reference", nargs="?", help="the files oldump.py wrote from the same cdump, to compare with; without them nothing is compared")
    parser.add_argument("--compare-only", action="store_true", help="compare files already in <store> without writing them")
    args = parser.parse_args()
    sys.exit(main(args.date.isoformat(), args.cdump, args.store.rstrip("/"), args.reference and args.reference.rstrip("/"), args.compare_only))
