from django.core.management.base import BaseCommand

from guests.services import expire_pending_sessions


class Command(BaseCommand):
    help = 'Expire unfinished guest check-in sessions and release temporary bed locks.'

    def handle(self, *args, **options):
        count = expire_pending_sessions()
        self.stdout.write(self.style.SUCCESS(f'Expired {count} pending check-in session(s).'))
