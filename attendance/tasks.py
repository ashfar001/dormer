from celery import shared_task

from .notifications import send_reminder_pushes
from .services import close_unconfirmed_shifts


@shared_task
def send_attendance_reminders_task():
    closed = close_unconfirmed_shifts()
    reminded, flagged = send_reminder_pushes()
    return {'reminded': reminded, 'flagged': flagged, 'closed': closed}
