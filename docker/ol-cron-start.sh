#!/bin/bash

# Expose `OL_CONFIG` to cron
if [ -n "${OL_CONFIG:-}" ]; then
  touch /etc/environment
  grep -q '^OL_CONFIG=' /etc/environment || echo "OL_CONFIG=$OL_CONFIG" >> /etc/environment
fi
# Default keeps ol-home0's cron-jobs service unchanged; other cron containers
# (e.g. covers-cron) set CRONTAB_FILE to install their own crontab instead.
crontab "${CRONTAB_FILE:-/etc/cron.d/openlibrary.ol_home0}"
cron -f -L2
