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
import xml.etree.ElementTree as ET
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
from jinja2 import Environment

from openlibrary.utils.job_metrics import JobMetrics
from scripts.cdump_duckdb import parquet_files
from scripts.drain_pageviews import connect
from scripts.dump_tables import parse_date, rclone_command, remote
from scripts.dump_tables_duckdb import limit_resources

if TYPE_CHECKING:
    import duckdb

NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
# Autoescaping makes the text safe to put in XML
XML = Environment(autoescape=True).from_string(
    """<?xml version="1.0" encoding="UTF-8"?>
<{{ root }} xmlns="{{ namespace }}">
{% for loc, lastmod in entries %}    <{{ item }}>
        <loc>{{ loc }}</loc>
        <lastmod>{{ lastmod }}</lastmod>
    </{{ item }}>
{% endfor %}</{{ root }}>
"""
)

# The characters sitemap.py's urlsafe() turns into _, plus the ones XML forbids, which make a whole file unreadable; and the ones
# Python's str.strip() removes
UNSAFE = r"""[;/?:@&=+$,<>#%"{}|\\^\[\]` \n\r\x00-\x08\x0b\x0c\x0e-\x1f\x{fffe}\x{ffff}]+"""
SPACE = r"[\t\n\x0b\x0c\r\x1c-\x1f \x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}]"


def slug(title: str) -> str:
    """Returns SQL for what sitemap.py's urlsafe(title.strip()) makes of the SQL expression `title`; the tabs it leaves in are dropped, as its TSV file does."""
    stripped = f"regexp_replace({title}, '^{SPACE}+|{SPACE}+$', '', 'g')"
    safe = f"substr(trim(regexp_replace({stripped}, '{UNSAFE}', '_', 'g'), '_'), 1, 100)"
    return f"replace(CASE WHEN {safe} IN ('.', '..') THEN '_' ELSE {safe} END, chr(9), '')"


def sitemap_rows(files: str, upto: str) -> str:
    """Returns SQL for each URL's (sortkey, path, lastmod), in the order the sitemap files hold them."""
    name = "CASE WHEN latest.type = '/type/author' THEN json_extract_string(data, '$.name') ELSE json_extract_string(data, '$.title') END"
    return f"""
        WITH kept AS (
          SELECT thing_id, revision, key, type, timestamp FROM read_parquet({files})
          WHERE regexp_matches(key, '^/(authors|works)/OL[0-9]+[AMW]$') AND timestamp < '{upto}Z'
        ), latest AS (
          SELECT arg_max(thing_id, revision) AS thing_id, max(revision) AS revision, key, arg_max(type, revision) AS type
          FROM kept GROUP BY key HAVING arg_max(type, revision) IN ('/type/work', '/type/author')
        ), urls AS (
          SELECT latest.key AS key, docs.timestamp AS timestamp, {slug(f"coalesce({name}, '')")} AS slug
          FROM read_parquet({files}) AS docs JOIN latest USING (thing_id, revision)
        ), numbered AS (
          SELECT *, regexp_extract(key, '([0-9]+)[AMW]$', 1)::BIGINT AS number FROM urls
        )
        SELECT split_part(key, '/', 2) || '_' || printf('%04d', number // 10000) AS sortkey, key || '/' || slug AS path, timestamp AS lastmod
        FROM numbered ORDER BY sortkey, number"""


def batches(cursor: duckdb.DuckDBPyConnection) -> Iterator[tuple[str, str, str]]:
    while rows := cursor.fetchmany(100_000):
        yield from rows


def sitemap_xml(root: str, item: str, entries: Iterable[tuple[str, str]]) -> bytes:
    """Returns the XML of a <root> that holds an <item> with a <loc> and a <lastmod> for each (loc, lastmod)."""
    return XML.render(root=root, item=item, namespace=NAMESPACE, entries=entries).encode()


def write_file(path: Path, xml: bytes) -> None:
    path.write_bytes(gzip.compress(xml, compresslevel=6, mtime=0))


def expected_files(con: duckdb.DuckDBPyConnection, files: str) -> int:
    """Estimates how many sitemap files there will be, one for each 10,000 ids up to the highest works and authors id, for the progress shown."""
    tops = con.execute(
        f"""SELECT max(CAST(regexp_extract(key, '[0-9]+', 0) AS BIGINT)) FROM read_parquet({files})
        WHERE regexp_matches(key, '^/(authors|works)/OL[0-9]+[AMW]$') GROUP BY split_part(key, '/', 2)"""
    ).fetchall()
    return sum(top // 10_000 + 1 for (top,) in tops)


def write_sitemaps(cursor: duckdb.DuckDBPyConnection, directory: Path, metrics: JobMetrics, expected: int) -> dict[str, str]:
    """Writes a file for each sortkey of the cursor's rows, and returns the newest lastmod in each; the gzip work is spread over threads."""
    pending: deque = deque()
    newest = {}
    with ThreadPoolExecutor(4) as pool:
        for sortkey, group in itertools.groupby(batches(cursor), key=lambda row: row[0]):
            rows = list(group)
            xml = sitemap_xml("urlset", "url", ((f"https://openlibrary.org{path}", f"{lastmod}Z") for _, path, lastmod in rows))
            newest[sortkey] = max(lastmod for _, _, lastmod in rows)
            metrics.progress(min(len(newest), expected), expected)
            pending.append(pool.submit(write_file, directory / f"sitemap_{sortkey}.xml.gz", xml))
            if len(pending) > 32:
                pending.popleft().result()
        for future in pending:
            future.result()
    return newest


def write_siteindex(directory: Path, newest: dict[str, str]) -> None:
    """Lists the files, each with the newest lastmod of its URLs, so that crawlers can tell which ones changed."""
    entries = ((f"https://openlibrary.org/static/sitemaps/sitemap_{sortkey}.xml.gz", f"{lastmod}Z") for sortkey, lastmod in sorted(newest.items()))
    write_file(directory / "siteindex.xml.gz", sitemap_xml("sitemapindex", "sitemap", entries))


def urls(path: Path) -> list[tuple[str | None, str | None]]:
    """Returns the file's (loc, lastmod) pairs in order, so files that list the same URLs in another order match."""
    with gzip.open(path) as f:
        return sorted((url.findtext(f"{{{NAMESPACE}}}loc"), url.findtext(f"{{{NAMESPACE}}}lastmod")) for url in ET.parse(f).getroot())


def compare(new: Path, reference: Path) -> list[str]:
    """Returns what differs between the sitemap files of two directories."""
    names = {path.name for path in new.glob("sitemap_*.xml.gz")}
    problems = [f"{name}: not in both" for name in sorted(names ^ {path.name for path in reference.glob("sitemap_*.xml.gz")})]
    for name in sorted(names & {path.name for path in reference.glob("sitemap_*.xml.gz")}):
        try:
            if urls(new / name) != urls(reference / name):
                problems.append(f"{name}: the URLs differ")
        except ET.ParseError:
            problems.append(f"{name}: not well-formed XML in one of them")
    return problems


def main(upto: str, data: str, target: str, reference: str | None, max_files: int) -> int:
    con = connect(next((path for path in (data, target, reference or "") if path.startswith("s3://")), data))
    limit_resources(con)
    spill = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
    if spill:
        Path(spill).mkdir(parents=True, exist_ok=True)
    files = parquet_files(con, data)[: max_files or None]
    problems: list[str] = []
    with JobMetrics("monthly-data-dumps-duckdb") as metrics, tempfile.TemporaryDirectory(dir=spill) as work:
        metrics.summary(date=upto)
        started = time.monotonic()
        directory = Path(work, "sitemaps") if target.startswith("s3://") else Path(target)
        directory.mkdir(parents=True, exist_ok=True)
        expected = expected_files(con, repr(files))
        newest = write_sitemaps(con.execute(sitemap_rows(repr(files), upto)), directory, metrics, expected)
        count = len(newest)
        write_siteindex(directory, newest)
        metrics.set("write_seconds", round(time.monotonic() - started, 1), table="sitemaps")
        metrics.set("rows", count, table="sitemaps")
        print(f"{count} sitemap files", flush=True)
        if reference:
            reference_directory = Path(work, "reference") if reference.startswith("s3://") else Path(reference)
            if reference.startswith("s3://"):
                command, env = rclone_command("copy", remote(reference), str(reference_directory))
                subprocess.run(command, env=env, check=True)
            problems = compare(directory, reference_directory)
            print("\n".join(problems) or f"all {count} files hold the reference's URLs")
        metrics.set("failed_tables", len(problems))
        if target.startswith("s3://"):
            command, env = rclone_command("copy", str(directory), remote(target), "--transfers", "16", "--exclude", "siteindex.xml.gz")
            subprocess.run(command, env=env, check=True)
            command, env = rclone_command("copyto", str(directory / "siteindex.xml.gz"), remote(f"{target}/siteindex.xml.gz"))
            subprocess.run(command, env=env, check=True)
    return int(bool(problems))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="the cutoff; empty means yesterday")
    parser.add_argument("data", help="the Parquet directory, ending in /")
    parser.add_argument("target")
    parser.add_argument("reference", nargs="?", help="the files sitemap.py wrote from the same data, to compare with")
    parser.add_argument("--files", type=int, default=0, help="read only the first N Parquet files")
    args = parser.parse_args()
    sys.exit(main(args.date.isoformat(), args.data, args.target.rstrip("/"), args.reference and args.reference.rstrip("/"), args.files))
