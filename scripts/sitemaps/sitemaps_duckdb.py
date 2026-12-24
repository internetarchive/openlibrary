#!/usr/bin/env python
"""Writes the sitemaps of the works and authors from the Parquet files with DuckDB, as sitemap.py writes them from the dump.

    sitemaps_duckdb.py <yyyy-mm-dd or empty for yesterday> <Parquet directory/> <directory or s3:// prefix to write to> [<reference directory>] [--files N]

The Parquet files are the ones data_parquet.py --columns wrote. Each work and author at its latest revision before the date gets
a URL in sitemap_<works|authors>_<id // 10000>.xml.gz, and siteindex.xml.gz lists the files, which are written before it. A reference
directory holds the files sitemap.py wrote from the same data; the run fails if the URLs in any file differ from theirs.
--files N reads only the first N Parquet files, to test. DuckDB's resources come from the OL_DUCKDB_* variables
dump_tables_duckdb.py describes.
"""

import argparse
import gzip
import itertools
import os
import subprocess
import sys
import tempfile
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.utils.job_metrics import JobMetrics
from scripts.cdump_duckdb import parquet_files
from scripts.drain_pageviews import connect
from scripts.dump_tables import parse_date, rclone_command, remote
from scripts.dump_tables_duckdb import limit_resources

if TYPE_CHECKING:
    import duckdb

HEADER = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
"""
FOOTER = "</urlset>\n"
ENTRY_START = "    <url>\n"
INDEX_HEADER = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
"""

# The characters sitemap.py's urlsafe() turns into _, and the ones Python's str.strip() removes
UNSAFE = r"""[;/?:@&=+$,<>#%"{}|\\^\[\]` \n\r]+"""
SPACE = r"[\t\n\x0b\x0c\r\x1c-\x1f \x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}]"


def slug(title: str) -> str:
    """Returns SQL for what sitemap.py's urlsafe(title.strip()) makes of the SQL expression `title`; the tabs it leaves in are dropped, as its TSV file does."""
    stripped = f"regexp_replace({title}, '^{SPACE}+|{SPACE}+$', '', 'g')"
    safe = f"substr(trim(regexp_replace({stripped}, '{UNSAFE}', '_', 'g'), '_'), 1, 100)"
    return f"replace(CASE WHEN {safe} IN ('.', '..') THEN '_' ELSE {safe} END, chr(9), '')"


def sitemap_rows(files: str, upto: str) -> str:
    """Returns SQL for each URL's (sortkey, number, entry), in the order the sitemap files hold them."""
    name = "CASE WHEN latest.type = '/type/author' THEN json_extract_string(data, '$.name') ELSE json_extract_string(data, '$.title') END"
    return f"""
        WITH kept AS (
          SELECT thing_id, revision, key, type, timestamp FROM read_parquet({files})
          WHERE regexp_matches(key, '^/(authors|works)/OL[0-9]+[AMW]$') AND timestamp < '{upto}Z'
        ), latest AS (
          SELECT arg_max(thing_id, revision) AS thing_id, max(revision) AS revision, key, arg_max(type, revision) AS type,
            arg_max(timestamp, revision) AS timestamp
          FROM kept GROUP BY key HAVING arg_max(type, revision) IN ('/type/work', '/type/author')
        ), urls AS (
          SELECT latest.key AS key, latest.timestamp AS timestamp, {slug(f"coalesce({name}, '')")} AS slug
          FROM read_parquet({files}) AS docs JOIN latest USING (thing_id, revision)
        ), numbered AS (
          SELECT *, regexp_extract(key, '([0-9]+)[AMW]$', 1)::BIGINT AS number FROM urls
        )
        SELECT split_part(key, '/', 2) || '_' || printf('%04d', number // 10000) AS sortkey,
          '{ENTRY_START}        <loc>https://openlibrary.org' || key || '/' || slug || '</loc>
        <lastmod>' || timestamp || 'Z</lastmod>
    </url>
' AS entry
        FROM numbered ORDER BY sortkey, number"""


def batches(cursor: duckdb.DuckDBPyConnection) -> Iterator[tuple[str, str]]:
    while rows := cursor.fetchmany(100_000):
        yield from rows


def write_file(path: Path, text: str) -> None:
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as f:
        f.write(text)


def write_sitemaps(cursor: duckdb.DuckDBPyConnection, directory: Path) -> int:
    """Writes a file for each sortkey of the cursor's rows, and returns how many; the gzip work is spread over threads."""
    pending: deque = deque()
    count = 0
    with ThreadPoolExecutor(4) as pool:
        for sortkey, group in itertools.groupby(batches(cursor), key=lambda row: row[0]):
            text = HEADER + "".join(entry for _, entry in group) + FOOTER
            pending.append(pool.submit(write_file, directory / f"sitemap_{sortkey}.xml.gz", text))
            count += 1
            if len(pending) > 32:
                pending.popleft().result()
        for future in pending:
            future.result()
    return count


def write_siteindex(directory: Path) -> None:
    timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = "".join(
        f"    <sitemap>\n        <loc>https://openlibrary.org/static/sitemaps/{path.name}</loc>\n        <lastmod>{timestamp}</lastmod>\n    </sitemap>\n"
        for path in sorted(directory.glob("sitemap_*.xml.gz"))
    )
    write_file(directory / "siteindex.xml.gz", f"{INDEX_HEADER}{entries}</sitemapindex>\n")


def urls(path: Path) -> list[str]:
    """Returns the file's <url> entries in order, after its header, so files that list the same URLs in another order match."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        text = f.read().removesuffix(FOOTER)
    return sorted(text.removeprefix(HEADER).split(ENTRY_START))


def compare(new: Path, reference: Path) -> list[str]:
    """Returns what differs between the sitemap files of two directories; siteindex.xml.gz only by the files it lists."""
    names = {path.name for path in new.glob("sitemap_*.xml.gz")}
    problems = [f"{name}: not in both" for name in sorted(names ^ {path.name for path in reference.glob("sitemap_*.xml.gz")})]
    problems += [f"{name}: the URLs differ" for name in sorted(names) if (reference / name).exists() and urls(new / name) != urls(reference / name)]
    return problems


def main(upto: str, data: str, target: str, reference: str | None, max_files: int) -> int:
    con = connect(next((path for path in (data, target, reference or "") if path.startswith("s3://")), data))
    limit_resources(con)
    spill = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
    if spill:
        Path(spill).mkdir(parents=True, exist_ok=True)
    files = parquet_files(con, data)[: max_files or None]
    failed = 0
    with JobMetrics("monthly-data-dumps-duckdb") as metrics, tempfile.TemporaryDirectory(dir=spill) as work:
        metrics.summary(date=upto)
        started = time.monotonic()
        directory = Path(work, "sitemaps") if target.startswith("s3://") else Path(target)
        directory.mkdir(parents=True, exist_ok=True)
        count = write_sitemaps(con.execute(sitemap_rows(repr(files), upto)), directory)
        write_siteindex(directory)
        metrics.set("write_seconds", round(time.monotonic() - started, 1), table="sitemaps")
        metrics.set("rows", count, table="sitemaps")
        print(f"{count} sitemap files in {time.monotonic() - started:.0f} s", flush=True)
        if reference:
            if reference.startswith("s3://"):
                command, env = rclone_command("copy", remote(reference), str(Path(work, "reference")))
                subprocess.run(command, env=env, check=True)
            problems = compare(directory, Path(work, "reference") if reference.startswith("s3://") else Path(reference))
            print("\n".join(problems) or f"all {count} files hold the reference's URLs")
            failed = len(problems)
            metrics.set("failed_tables", failed)
        if target.startswith("s3://"):
            command, env = rclone_command("copy", str(directory), remote(target), "--transfers", "16", "--exclude", "siteindex.xml.gz")
            subprocess.run(command, env=env, check=True)
            command, env = rclone_command("copyto", str(directory / "siteindex.xml.gz"), remote(f"{target}/siteindex.xml.gz"))
            subprocess.run(command, env=env, check=True)
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="the cutoff; empty means yesterday")
    parser.add_argument("data", help="the Parquet directory, ending in /")
    parser.add_argument("target")
    parser.add_argument("reference", nargs="?", help="the files sitemap.py wrote from the same data, to compare with")
    parser.add_argument("--files", type=int, default=0, help="read only the first N Parquet files")
    args = parser.parse_args()
    sys.exit(main(args.date.isoformat(), args.data, args.target.rstrip("/"), args.reference and args.reference.rstrip("/"), args.files))
