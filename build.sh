#!/usr/bin/env bash
set -o errexit

python -m pip install --upgrade pip
pip install -r requirements.txt

python manage.py collectstatic --noinput
# A copy of the data first; if it fails, the build stops and the old version stays up.
python manage.py backup_database --if-pending
python manage.py migrate --noinput
python manage.py createcachetable
