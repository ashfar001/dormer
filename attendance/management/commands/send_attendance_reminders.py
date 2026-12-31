from django.core.management.base import BaseCommand

from attendance.notifications import send_reminder_pushes
from attendance.services import close_unconfirmed_shifts


class Command(BaseCommand):
    help = (
        'Push "are you still there?" reminders for attendance sessions left open past '
        'AttendanceRecord.REMINDER_INTERVAL_HOURS (repeating), and flag sessions open past '
        'AttendanceRecord.FLAG_AFTER_HOURS for manager review. Also ends shifts with no location '
        'check for ATTENDANCE_AUTO_CLOSE_HOURS. Intended to run on a schedule '
        '(e.g. every 15 minutes).'
    )

    def handle(self, *args, **options):
        closed = close_unconfirmed_shifts()
        reminded, flagged = send_reminder_pushes()
        self.stdout.write(self.style.SUCCESS(
            f'Sent {reminded} reminder(s), flagged {flagged} session(s), ended {closed} forgotten shift(s).'))
