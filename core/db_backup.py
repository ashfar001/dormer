"""Copies of the whole database, made before an update changes its tables.

PostgreSQL: every table is copied into a schema of its own inside the same
database (``backup_20261231_153000``), so no extra tools or disk are needed
where the site is built. SQLite: a copy of the file next to it.

This protects against a bad update, not against losing the database itself:
for that, download an export from the host. Never put either in Git.
"""

import re
import sqlite3
from pathlib import Path

from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

NAME = re.compile(r'^backup_\d{8}_\d{6}$')
KEEP = 2
# Sign-ins and cached answers are worthless later; migrations describe the
# tables as they are now, not the data in them.
NOT_COPIED = {'django_session', 'dormer_cache'}
NOT_RESTORED = NOT_COPIED | {'django_migrations'}

quote = connection.ops.quote_name


def _tables(cursor, schema):
    cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY tablename", [schema])
    return [row[0] for row in cursor.fetchall()]


def _columns(cursor, schema, table):
    cursor.execute(
        'SELECT column_name FROM information_schema.columns '
        'WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position', [schema, table])
    return [row[0] for row in cursor.fetchall()]


def _current_schema(cursor):
    cursor.execute('SELECT current_schema()')
    return cursor.fetchone()[0]


def list_backups():
    """Names of the copies inside PostgreSQL, newest first."""
    with connection.cursor() as cursor:
        cursor.execute('SELECT nspname FROM pg_namespace')
        return sorted((name for (name,) in cursor.fetchall() if NAME.match(name)), reverse=True)


def create_backup(keep=KEEP):
    """Copy everything; returns ``(name, tables, rows)``. Older copies beyond
    ``keep`` are removed (they hold guests' details); ``None`` keeps them all."""
    name = timezone.localtime().strftime('backup_%Y%m%d_%H%M%S')
    if connection.vendor == 'sqlite':
        return _copy_sqlite(name)
    if connection.vendor != 'postgresql':
        raise CommandError(f'No backup is available for {connection.vendor}.')
    rows = 0
    with transaction.atomic(), connection.cursor() as cursor:
        # One moment in time for all tables, though the site is still in use.
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        source = _current_schema(cursor)
        tables = [table for table in _tables(cursor, source) if table not in NOT_COPIED]
        cursor.execute(f'CREATE SCHEMA {quote(name)}')
        for table in tables:
            cursor.execute(
                f'CREATE TABLE {quote(name)}.{quote(table)} AS TABLE {quote(source)}.{quote(table)}')
            cursor.execute(f'SELECT count(*) FROM {quote(name)}.{quote(table)}')
            rows += cursor.fetchone()[0]
    if keep is not None:
        for old in list_backups()[keep:]:
            with connection.cursor() as cursor:
                cursor.execute(f'DROP SCHEMA {quote(old)} CASCADE')
    return name, len(tables), rows


def _copy_sqlite(name):
    path = Path(str(connection.settings_dict['NAME']))
    if not path.is_file():
        raise CommandError('There is no database file to copy.')
    target = path.with_name(f'{path.stem}.{name}.sqlite3.bak')
    copy = sqlite3.connect(target)
    try:
        connection.ensure_connection()
        connection.connection.backup(copy)
        tables = [row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        rows = sum(copy.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in tables)
    finally:
        copy.close()
    return str(target), len(tables), rows


def restore_backup(name):
    """Put the data back as it was in the copy. All or nothing.

    Columns added since then get their default, and tables added since then
    become empty: everything goes back to one moment.
    """
    if connection.vendor != 'postgresql':
        raise CommandError('On SQLite, stop the site and put the .bak file back as db.sqlite3.')
    if name not in list_backups():
        raise CommandError(f'There is no copy called {name}.')
    with transaction.atomic(), connection.cursor() as cursor:
        target = _current_schema(cursor)
        now = [table for table in _tables(cursor, target) if table not in NOT_RESTORED]
        saved = [table for table in _tables(cursor, name) if table not in NOT_RESTORED]
        gone = sorted(set(saved) - set(now))
        if gone:
            raise CommandError(f'These tables no longer exist: {", ".join(gone)}.')
        cursor.execute('TRUNCATE ' + ', '.join(f'{quote(target)}.{quote(table)}' for table in now))
        for table in saved:
            present = _columns(cursor, target, table)
            columns = ', '.join(quote(c) for c in _columns(cursor, name, table) if c in present)
            cursor.execute(
                f'INSERT INTO {quote(target)}.{quote(table)} ({columns}) '
                f'SELECT {columns} FROM {quote(name)}.{quote(table)}')
            if 'id' in present:
                cursor.execute('SELECT pg_get_serial_sequence(%s, %s)', [f'{quote(target)}.{quote(table)}', 'id'])
                sequence = cursor.fetchone()[0]
                if sequence:
                    cursor.execute(
                        f'SELECT setval(%s, coalesce(max(id), 1), max(id) IS NOT NULL) '
                        f'FROM {quote(target)}.{quote(table)}', [sequence])
    return len(saved)
