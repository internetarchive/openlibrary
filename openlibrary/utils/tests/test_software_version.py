import re
from unittest.mock import patch

from openlibrary.utils import get_software_version


def test_software_version_is_the_full_commit_sha():
    get_software_version.cache_clear()
    sha = "0123456789abcdef0123456789abcdef01234567"
    with patch("openlibrary.utils.run") as run:
        run.return_value.stdout = sha + "\n"
        assert get_software_version() == sha
    get_software_version.cache_clear()
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", get_software_version())
