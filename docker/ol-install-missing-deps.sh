#!/bin/bash
#
# Installs whatever uv.lock has that a dev image doesn't, so that a branch with new
# or updated dependencies needs a container restart rather than a rebuild. Production
# images don't set OL_INSTALL_DEPS_ON_START.
#
# Usage: add `source docker/ol-install-missing-deps.sh` to a startup script
# after `python --version` but before the main process is launched.

# Don't rely on the host shell having sourced build_env.sh before `docker
# compose up` — /olsystem is already bind-mounted into the container, so
# pick up PIP_INDEX_URL directly from there if it wasn't already set.
if [ -z "${PIP_INDEX_URL:-}" ] && [ -f /olsystem/bin/build_env.sh ]; then
  source /olsystem/bin/build_env.sh
fi

if [ -n "${OL_INSTALL_DEPS_ON_START:-}" ]; then
  # `uv pip`, not `uv sync`: IA's hosts install through a package mirror, which `uv sync` can't use
  uv export --frozen --no-emit-project -q -o /tmp/requirements.txt \
    && uv pip install ${PIP_INDEX_URL:+--default-index "$PIP_INDEX_URL"} -r /tmp/requirements.txt \
    || echo "WARNING: couldn't install the dependencies in uv.lock; starting with what the image has" >&2
elif [ -z "${VIRTUAL_ENV:-}" ]; then
  # An image without a venv, where the openlibrary user can only install for itself.
  # TODO: Remove once developers have had time to rebuild their images.
  install_dep() {
    python -m pip install -q --user --index-url "${PIP_INDEX_URL:-https://pypi.org/simple/}" "$1"
  }
  python -c "import pydantic_settings" 2>/dev/null || install_dep 'pydantic-settings==2.9.1'
  python -c "import icu" 2>/dev/null || install_dep 'icukit-pyicu==78.3.1'
  python -c "import psycopg, psycopg_pool" 2>/dev/null || install_dep 'psycopg[binary,pool]==3.3.5'
  python -c "import cashews" 2>/dev/null || install_dep 'cashews[redis] @ git+https://github.com/Krukov/cashews.git@5790733d7a260d16d34bf45b6e659c9441e5effb'
  python -c "import diskcache" 2>/dev/null || install_dep 'diskcache==5.6.3'
  python -c "import httpx2" 2>/dev/null || install_dep 'httpx2==2.18.1'
fi
