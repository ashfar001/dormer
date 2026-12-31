from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from core.db_backup import create_backup, restore_backup


class Command(BaseCommand):
    help = 'Put the data back as it was in a copy. Everything entered since then is lost.'

    def add_arguments(self, parser):
        parser.add_argument('name', help='From: manage.py backup_database --list')
        parser.add_argument('--yes', action='store_true', help='Really do it.')

    def handle(self, *args, **options):
        if not options['yes']:
            raise CommandError(
                f'This replaces all data with {options["name"]}. Everything entered since is lost. '
                'Add --yes to go on.')
        current = create_backup(keep=None)[0]
        self.stdout.write(f'The data as it is now was copied first: {current}')
        tables = restore_backup(options['name'])
        # Puts back the permission records of models newer than the copy.
        call_command('migrate', interactive=False, verbosity=0)
        self.stdout.write(self.style.SUCCESS(f'Restored {tables} tables from {options["name"]}.'))
