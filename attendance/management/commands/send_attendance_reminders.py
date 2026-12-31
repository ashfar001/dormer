from django.core.management.base import BaseCommand

from attendance.notifications import send_reminder_pushes
from attendance.services import close_unconfirmed_shifts


class Command(BaseCommand):
    help = (
        'Ask staff who are working "Are you at work?" as often as their property wants '
        '(Property.presence_check_minutes), and flag sessions open past '
        'AttendanceRecord.FLAG_AFTER_HOURS for manager review. Also ends shifts with no location '
        'check for ATTENDANCE_AUTO_CLOSE_HOURS. Runs every 5 minutes '
        'from entrypoint.sh.'
    )

    def handle(self, *args, **options):
        closed = close_unconfirmed_shifts()
        reminded, flagged = send_reminder_pushes()
        self.stdout.write(self.style.SUCCESS(
            f'Sent {reminded} reminder(s), flagged {flagged} session(s), ended {closed} forgotten shift(s).'))
