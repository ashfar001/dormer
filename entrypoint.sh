#!/usr/bin/env bash
set -o errexit

# Runs at container start (not image build) so it has network access to
# the database. Safe to run on every start: migrate/createcachetable are
# idempotent against an already-up-to-date schema.
# When the tables are about to change, the data is copied first; without a copy
# the new version doesn't start.
python manage.py backup_database --if-pending
python manage.py migrate --noinput
python manage.py createcachetable 2>/dev/null || true

exec gunicorn dormer.wsgi:application --bind 0.0.0.0:${PORT:-3000}
