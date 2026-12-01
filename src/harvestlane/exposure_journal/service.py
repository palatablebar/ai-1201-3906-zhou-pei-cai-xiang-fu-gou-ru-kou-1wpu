from collections import Counter
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

from ..model import Conflict, ContractError, Missing, encoded
from .contracts import Exposure


INSTALL = '''
CREATE TABLE IF NOT EXISTS decisions (
    release INTEGER NOT NULL, ticket TEXT NOT NULL, at INTEGER NOT NULL,
    destination TEXT NOT NULL, token TEXT NOT NULL, contents TEXT NOT NULL,
    PRIMARY KEY(release,ticket)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS correspondence (
    ticket TEXT NOT NULL, release INTEGER NOT NULL, verified_at INTEGER NOT NULL,
    handle TEXT NOT NULL UNIQUE, outcome INTEGER NOT NULL,
    PRIMARY KEY(release,ticket), FOREIGN KEY(release,ticket) REFERENCES decisions(release,ticket)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS feedback_watermark ON correspondence(release,verified_at);
'''


class Files:
    def __init__(self, location):
        self.location = Path(location)
        self.location.parent.mkdir(exist_ok=True,parents=True)
        with self.access() as sql:
            sql.execute('PRAGMA journal_mode=WAL')
            sql.executescript(INSTALL)

    @contextmanager
    def access(self, *, write=False):
        with closing(sqlite3.connect(self.location,timeout=7,isolation_level=None)) as sql:
            sql.execute('PRAGMA foreign_keys=ON')
            if write:
                sql.execute('BEGIN IMMEDIATE')
            with sql:
                yield sql


def document(sql, epoch, nonce):
    query = 'SELECT at,destination,token,contents FROM decisions WHERE release=? AND ticket=?'
    return sql.execute(query,(epoch,nonce)).fetchone()


def previous(sql, trial):
    phase = document(sql,trial.epoch,trial.request_id)
    if not phase:
        return None
    *_, check, response = phase
    if check!=trial.request_hash:
        raise Conflict('REUSED_REQUEST_ID')
    return json.loads(response)


class Receipts:
    def __init__(self, area):
        self.data = Files(area)

    def save(self, request, channel, reply):
        payload = {'run':request.request_id,'version':request.version,'epoch':request.epoch,**reply}
        with self.data.access(write=True) as sql:
            inserted = sql.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING',
                                   (request.epoch,request.request_id,request.at,channel,request.request_hash,encoded(payload)))
            if not inserted.rowcount:
                return previous(sql,request)
        return payload

    def replay(self, request):
        with self.data.access() as sql:
            return previous(sql,request)

    def record_outcome(self, payload):
        result = Exposure.parse(payload)
        with self.data.access(write=True) as store:
            related = document(store,result.epoch,result.run)
            if not related:
                raise Missing('EXPOSURE_NOT_FOUND')
            arrival, destination, _, _ = related
            if result.at<arrival:
                raise ContractError('OUTCOME_PRECEDES_REQUEST')
            state = (result.run,result.epoch,result.at,result.event,int(result.failed))
            written = store.execute('INSERT INTO correspondence VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING',state).rowcount
            if not written:
                former = store.execute('SELECT * FROM correspondence WHERE handle=?',(result.event,)).fetchone()
                if former != state:
                    raise Conflict('OUTCOME_ALREADY_RECORDED')
        return {'event':result.event,'duplicate':not written,'route':destination}

    def observations(self, version, start, cutoff):
        command = '''SELECT destination,count(*),sum(outcome) FROM correspondence c JOIN decisions d
                     ON c.release=d.release AND c.ticket=d.ticket WHERE c.release=? AND c.verified_at>=?
                     AND c.verified_at<? GROUP BY destination'''
        with self.data.access() as store:
            reported = store.execute(command,(version,start,cutoff)).fetchall()
        return {label:{'total':records,'failed':issues} for label,records,issues in reported}

    def summary(self, sequence):
        aggregate = Counter()
        routes = Counter()
        with self.data.access() as state:
            for label,contents in state.execute('SELECT destination,contents FROM decisions WHERE release=?',(sequence,)):
                routes[label] += 1
                aggregate.update(json.loads(contents).get('filtered',{}))
        return {'requests':routes.total(),'routes':dict(routes),'filtered':dict(aggregate)}

    def recall_decision(self, epoch, ticket):
        with self.data.access() as db:
            old = document(db,epoch,ticket)
            if old is None:
                raise Missing('RUN_NOT_FOUND')
        moment, lane, digest, data = old
        return {'at':moment,'route':lane,'run':ticket,'epoch':epoch,'response':json.loads(data)}

    def timeline(self, version, after, limit):
        with self.data.access() as db:
            stored = db.execute('SELECT ticket,at,destination FROM decisions WHERE release=? AND at>=? ORDER BY at,ticket LIMIT ?',
                                (version,after,limit)).fetchall()
        return [{'run':ticket,'route':name,'at':timestamp} for ticket,timestamp,name in stored]
