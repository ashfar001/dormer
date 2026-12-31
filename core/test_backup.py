import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock, skipUnless

from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase

from core import db_backup
from properties.models import Bed, BedLock, Property, Room


class BackupCommandTests(TestCase):
    def test_nothing_is_copied_when_the_tables_stay_the_same(self):
        out = StringIO()
        with mock.patch('core.management.commands.backup_database.create_backup') as create:
            call_command('backup_database', if_pending=True, stdout=out)
        create.assert_not_called()

    def test_waiting_migrations_are_preceded_by_a_copy(self):
        with mock.patch('core.management.commands.backup_database.create_backup', return_value=('x', 1, 1)) as create, \
                mock.patch('core.management.commands.backup_database.MigrationExecutor.migration_plan', return_value=['m']):
            call_command('backup_database', if_pending=True, stdout=StringIO())
        create.assert_called_once()

    def test_restoring_asks_first(self):
        with mock.patch('core.management.commands.restore_database.restore_backup') as restore:
            with self.assertRaises(CommandError):
                call_command('restore_database', 'backup_20260101_000000')
        restore.assert_not_called()

    def test_an_older_version_can_still_add_rows(self):
        """The database fills in columns the older version doesn't know."""
        prop = Property.objects.create(name='P', code='p')
        room = Room.objects.create(property=prop, name='R')
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO properties_bed (room_id, label, status) VALUES (%s, 'R-1', 'available')", [room.pk])
        bed = Bed.objects.get(label='R-1')
        self.assertEqual((bed.tier, bed.rotation), ('single', 0))


@skipUnless(connection.vendor == 'sqlite', 'SQLite only')
class SqliteBackupTests(TransactionTestCase):
    def test_the_file_is_copied_with_its_rows(self):
        Property.objects.create(name='P', code='p')
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'db.sqlite3'
            source.touch()
            with mock.patch.dict(connection.settings_dict, {'NAME': str(source)}):
                target, tables, rows = db_backup.create_backup()
            self.assertTrue(target.endswith('.sqlite3.bak'))
            self.assertGreater(Path(target).stat().st_size, 0)
            self.assertGreater(rows, 0)


@skipUnless(connection.vendor == 'postgresql', 'PostgreSQL only')
class PostgresBackupTests(TransactionTestCase):
    def test_the_data_goes_back_to_the_copy(self):
        prop = Property.objects.create(name='Before', code='p')
        name = db_backup.create_backup(keep=None)[0]
        Property.objects.filter(pk=prop.pk).update(name='After')
        BedLock.objects.create(property=prop, start_date='2027-01-01', end_date='2027-01-02')
        db_backup.restore_backup(name)
        self.assertEqual(Property.objects.get().name, 'Before')
        self.assertFalse(BedLock.objects.exists())
        self.assertGreater(Property.objects.create(name='Next', code='n').pk, prop.pk)
