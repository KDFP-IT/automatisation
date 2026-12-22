"""Consistent SQLite snapshots to a directory outside the database volume."""
import argparse
import fcntl
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


DAY = 86400
BACKUP_NAME = re.compile(r'trench-\d{8}-\d{6}-\d{6}\.sqlite3')


def snapshots(folder):
    return [path for path in folder.iterdir()
            if BACKUP_NAME.fullmatch(path.name) and path.is_file() and not path.is_symlink()]


def backup(source, folder, force=False):
    with (folder / '.backup.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = time.time()
        existing = snapshots(folder)
        if not force and existing and now - max(p.stat().st_mtime for p in existing) < DAY:
            return
        if not source.is_file():
            raise FileNotFoundError(source)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
        target = folder / f'trench-{stamp}.sqlite3'
        temporary = folder / f'.{target.name}.partial'
        try:
            with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=30)) as origin:
                with closing(sqlite3.connect(temporary)) as destination:
                    origin.backup(destination)
                    if destination.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                        raise RuntimeError('SQLite integrity check failed')
                    for table in ('projects', 'schemes', 'scheme_versions'):
                        destination.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchall()
            with temporary.open('rb') as file:
                os.fsync(file.fileno())
            temporary.replace(target)
            directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)
        print(f'Backup verified: {target}', flush=True)
        for path in existing:
            if now - path.stat().st_mtime > 30 * DAY:
                path.unlink()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    source = Path(os.environ.get('DATABASE_PATH', '/data/trench.sqlite3')).resolve()
    folder = Path(os.environ.get('BACKUP_DIR', '/backups'))
    os.umask(0o077)
    if os.getuid() == 0:
        folder.mkdir(parents=True, exist_ok=True)
        os.chown(folder, 2000, 2000)
        folder.chmod(0o700)
        os.setgroups([])
        os.setgid(2000)
        os.setuid(2000)
    if args.once:
        backup(source, folder, force=True)
        return
    while True:
        try:
            backup(source, folder)
        except Exception as error:
            print(f'Trench backup failed: {error}', flush=True)
        time.sleep(60)


if __name__ == '__main__':
    main()
