"""Local single-owner state, serialized transitions and durable operation records."""
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from .source import canonical, digest


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        if self.directory.is_symlink():
            raise ValueError('State directory cannot be a symlink')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        path = self.directory / 'workflow.db'
        if path.is_symlink():
            raise ValueError('State database cannot be a symlink')
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600) if not path.exists() else None
        if fd is not None:
            os.close(fd)
        path.chmod(0o600)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE IF NOT EXISTS runs(
            id TEXT PRIMARY KEY, state TEXT NOT NULL, payload TEXT NOT NULL, seal TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(
            sequence INTEGER PRIMARY KEY, run TEXT, at REAL, state TEXT, note TEXT);''')

    def create(self, payload):
        rid = uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO runs VALUES(?,?,?,?)', (rid, 'ready', canonical(payload), digest(payload)))
            self.db.execute('INSERT INTO events(run,at,state,note) VALUES(?,?,?,?)', (rid, time.time(), 'ready', 'Snapshot and requirement sealed'))
        return rid

    def get(self, rid):
        row = self.db.execute('SELECT * FROM runs WHERE id=?', (rid,)).fetchone()
        if row is None:
            raise ValueError('Unknown run')
        payload = json.loads(row['payload'])
        if digest(payload) != row['seal']:
            raise ValueError('Stored payload integrity check failed')
        return {'id': rid, 'state': row['state'], **payload}

    def move(self, rid, expected, state, updates=None, note=''):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            run = self.get(rid)
            if run['state'] != expected:
                raise ValueError('Unexpected state: ' + run['state'])
            payload = {k: v for k, v in run.items() if k not in {'id', 'state'}}
            payload.update(updates or {})
            self.db.execute('UPDATE runs SET state=?,payload=?,seal=? WHERE id=?', (state, canonical(payload), digest(payload), rid))
            self.db.execute('INSERT INTO events(run,at,state,note) VALUES(?,?,?,?)', (rid, time.time(), state, note))

    def history(self, rid):
        return [dict(row) for row in self.db.execute('SELECT at,state,note FROM events WHERE run=? ORDER BY sequence', (rid,))]
