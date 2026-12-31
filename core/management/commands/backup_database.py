from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.db_backup import create_backup, list_backups


class Command(BaseCommand):
    help = 'Copy the whole database before an update (see core/db_backup.py).'

    def add_arguments(self, parser):
        parser.add_argument('--if-pending', action='store_true',
                            help='Only when migrations are waiting; used by build.sh.')
        parser.add_argument('--list', action='store_true', help='Show the copies there are.')

    def handle(self, *args, **options):
        if options['list']:
            if connection.vendor == 'postgresql':
                self.stdout.write('\n'.join(list_backups()) or 'No copies yet.')
            else:
                self.stdout.write('On SQLite the copies are the .sqlite3.bak files next to the database.')
            return
        if options['if_pending']:
            executor = MigrationExecutor(connection)
            if not executor.loader.applied_migrations:
                self.stdout.write('New database: nothing to copy.')
                return
            if not executor.migration_plan(executor.loader.graph.leaf_nodes()):
                self.stdout.write('The tables do not change: no copy needed.')
                return
        name, tables, rows = create_backup()
        self.stdout.write(self.style.SUCCESS(f'Copied {tables} tables, {rows} rows: {name}'))
