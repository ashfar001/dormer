"""Celery app for periodic background jobs (currently just the attendance
"are you still there?" push reminders). Runs as a separate process/deploy
from the web app — see attendance/tasks.py and CELERY_BEAT_SCHEDULE in
settings.py for what's actually scheduled."""

import os

from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'dormer.settings')

app = Celery('dormer')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
