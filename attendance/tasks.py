from celery import shared_task

from .notifications import send_reminder_pushes


@shared_task
def send_attendance_reminders_task():
    reminded, flagged = send_reminder_pushes()
    return {'reminded': reminded, 'flagged': flagged}
