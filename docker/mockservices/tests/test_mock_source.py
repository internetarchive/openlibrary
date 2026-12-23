"""Checks of the Go code itself, which nothing else in the repo lints."""

import pathlib
import shutil
import subprocess

import pytest

SOURCE = pathlib.Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("go"), reason="needs Go")


def test_code_is_formatted():
    unformatted = subprocess.check_output(["gofmt", "-l", "."], cwd=SOURCE, text=True)
    assert unformatted == "", "run `gofmt -w docker/mockservices`"


def test_vet_finds_no_problems():
    subprocess.run(["go", "vet", "./..."], cwd=SOURCE, check=True)


def test_go_tests_pass():
    subprocess.run(["go", "test", "./..."], cwd=SOURCE, check=True)
