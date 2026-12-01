from contextlib import closing, contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

from ..model import Conflict, ContractError, Missing, encoded, fingerprint, identifier, integer, mapping, text
from .contracts import Snapshot, parse_changes


SCHEMA = '''
CREATE TABLE IF NOT EXISTS commit_log (
    generation INTEGER PRIMARY KEY, base INTEGER NOT NULL,
    configuration TEXT NOT NULL, search TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    link INTEGER NOT NULL, item TEXT NOT NULL, serial INTEGER NOT NULL, data TEXT,
    PRIMARY KEY (link, item)
);
CREATE TABLE IF NOT EXISTS movement (
    serial INTEGER PRIMARY KEY, pointer INTEGER NOT NULL, label TEXT NOT NULL, issuer TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS restriction (
    name TEXT PRIMARY KEY, turn INTEGER NOT NULL, frozen INTEGER NOT NULL, summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS previous_ranges ON commit_log(base);
'''


class Database:
    def __init__(self, filename):
        self.path = Path(filename)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path)) as builder:
            builder.execute('PRAGMA journal_mode=WAL')
            builder.executescript(SCHEMA)

    @contextmanager
    def enter(self, *, consolidate=False):
        db = sqlite3.connect(self.path,timeout=6)
        with closing(db), db:
            db.execute('BEGIN IMMEDIATE' if consolidate else 'BEGIN')
            yield db


def head(db):
    serial,data = db.execute('SELECT serial,pointer FROM movement ORDER BY serial DESC LIMIT 1').fetchone() or (0,0)
    return serial,data


def guard_sequence(db, command):
    active, version = head(db)
    expected = integer(command.get('expected_epoch'),'expected_epoch')
    if expected != active:
        raise Conflict('STALE_EPOCH')
    return active,version


def shift(db, target, status, who):
    return db.execute('INSERT INTO movement(pointer,label,issuer) VALUES (?,?,?)',(target,status,who)).lastrowid


def meta(db, version):
    if not version:
        return (0,'{}','{}','')
    result = db.execute('SELECT base,configuration,search,hash FROM commit_log WHERE generation=?',(version,)).fetchone()
    if result is None:
        raise Missing('UNKNOWN_GENERATION')
    return result


def reconstruct(database, origin):
    states = {}
    sql = '''WITH RECURSIVE ancestry(generation) AS (
      SELECT ? UNION ALL SELECT base FROM commit_log c JOIN ancestry a ON c.generation=a.generation WHERE c.base>0)
      SELECT e.item,e.serial,e.data FROM entries e JOIN ancestry a ON e.link=a.generation ORDER BY e.link DESC'''
    for key, serial, payload in database.execute(sql,(origin,)):
        if key not in states:
            states[key] = serial,payload
    current = {key:json.loads(stamp[1]) for key,stamp in states.items() if stamp[1] is not None}
    revisions = {entry:data[0] for entry,data in states.items()}
    return current,revisions


def apply(changes, documents, revisions):
    persisted = []
    for key, raw in changes.records.items():
        serial = raw['revision']
        if revisions.get(key,0)>=serial:
            if raw==documents.get(key):
                continue
            raise Conflict(f'{key}: STALE_RECORD')
        documents[key] = raw
        revisions[key] = serial
        persisted.append((key,serial,encoded(raw)))
    for key, serial in changes.removed.items():
        if serial<=revisions.get(key,0):
            raise Conflict(f'{key}: STALE_TOMBSTONE')
        documents.pop(key,None)
        revisions[key] = serial
        persisted.append((key,serial,None))
    return persisted


class Catalog:
    def __init__(self, file, compiler):
        self.database = Database(file)
        self.assemble = compiler

    def read(self):
        with self.database.enter() as db:
            epoch, version = head(db)
            parent, options, index, digest = meta(db,version)
            entries,_ = reconstruct(db,version)
            freezes = {key:dict(revision=turn,blocked=bool(deny),reason=info)
                       for key,turn,deny,info in db.execute('SELECT * FROM restriction')}
        return Snapshot(epoch,version,parent,digest,json.loads(index),json.loads(options),freezes,entries)

    def promote(self, record):
        commands = parse_changes(mapping(record,'change transaction'))
        with self.database.enter(consolidate=True) as db:
            epoch, parent = guard_sequence(db,record)
            _, config, current_image, seal = meta(db,parent)
            entries, certs = reconstruct(db,parent)
            mutations = apply(commands,entries,certs)
            policy = mapping(record.get('policy',json.loads(config)),'release options')
            if len(entries)>3000:
                raise ContractError('CATALOG_CAPACITY')
            compiled = self.assemble(entries,policy,json.loads(current_image),{key for key,_,_ in mutations})
            token = fingerprint({'entries':entries,'certificates':certs,'options':policy,'search':compiled})
            stats = {'digest':token,'rejected':commands.rejected,'accepted':len(commands.records),'removed':len(commands.removed)}
            if token==seal:
                return stats | dict(epoch=epoch,version=parent,unchanged=True)
            generation = db.execute('INSERT INTO commit_log(base,configuration,search,hash) VALUES (?,?,?,?)',
                                    (parent,encoded(policy),encoded(compiled),token)).lastrowid
            db.executemany('INSERT INTO entries VALUES (?,?,?,?)', ((generation,*row) for row in mutations))
            who = identifier(record.get('operator','desk'),'issuer')
            return stats | dict(epoch=shift(db,generation,'publish',who),version=generation)

    def restore(self, record):
        target = integer(record.get('version'),'version',1)
        with self.database.enter(consolidate=True) as db:
            old_sequence, old_generation = guard_sequence(db,record)
            meta(db,target)
            who = identifier(record.get('operator','desk'),'issuer')
            turn = old_sequence if target==old_generation else shift(db,target,'rollback',who)
            return {'previous':old_generation,'epoch':turn,'version':target}

    def hold(self, rule):
        item = identifier(rule.get('key'),'item')
        stamp = integer(rule.get('revision'),'hold serial',1)
        blocked = rule.get('blocked')
        if type(blocked) is not bool:
            raise ContractError('blocked: BOOLEAN_REQUIRED')
        reason = text(rule.get('reason'),'hold explanation',120)
        who = identifier(rule.get('operator','desk'),'issuer')
        with self.database.enter(consolidate=True) as db:
            _, pointer = guard_sequence(db,rule)
            former = db.execute('SELECT turn FROM restriction WHERE name=?',(item,)).fetchone()
            if stamp <= (former[0] if former else 0):
                raise Conflict('STALE_HOLD')
            db.execute('REPLACE INTO restriction VALUES (?,?,?,?)',(item,stamp,int(blocked),reason))
            epoch = shift(db,pointer,'hold',who)
        return dict(key=item,revision=stamp,blocked=blocked,reason=reason,version=pointer,epoch=epoch)

    def history(self, after=0):
        with self.database.enter() as db:
            rows = db.execute('SELECT serial,pointer,label,issuer FROM movement WHERE serial>? ORDER BY serial LIMIT 100',(after,))
            return [{'epoch':serial,'version':pointer,'operation':label,'operator':issuer}
                    for serial,pointer,label,issuer in rows]

    def release_info(self, version):
        with self.database.enter() as db:
            parent, _, _, digest = meta(db,version)
            records,revisions = reconstruct(db,version)
            return dict(parent=parent,version=version,digest=digest,records=len(records),
                        tombstones=len(revisions)-len(records))
