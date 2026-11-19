"""Maintenance-only append-once retention journal. Not outcome settlement.

Separate journal avoids modifying historical46 schema. Runtime enforcement must
be wired and independently qualified before this module may be enabled.
"""
import hashlib,json,sqlite3
from contextlib import closing
from pathlib import Path
PIN = {'tenant_id': 'demo-enterprise', 'workspace_id': 'demo-workspace', 'run_id': 'run_2b3f72a6466f43f8aba84935cd643bbc', 'execution_id': '94b3ed12eb47092fbb7192027705d7f7e8a42818ed99b0a9f9c563a8791452fe', 'node_key': 'semantic:knowledge_job_a7f3cca82cd2492baef94fc519018900:model:window_0', 'input_ref': '5d824397649cc098705159eb201192bef4f22f066d45fd7b25be619c9ed62797', 'generation': 1, 'engine_key': 'langgraph:1:1:1.2.15:0e847da54774b5865e16ac1df4be58b6f199272952687009c3db36736204e799', 'dsl_hash': 'dcbe36b53e36b5bee61f08e2dafe7f44b841afd36c64151c58b74d3d4dc114a3', 'plan_sha256': '58eaad6bb5213a77637f32af959c54f38a91e590ec6ba46c8f4161eb4038ad2b'}

EXTRA_UNKNOWN = {'run_id': 'run_237a2ae5cbf946b49d751a77822393f5', 'seal': 'fe60a97b4e31fdf3c7e0db966970bffedd3e8404d167ec2fd3ca57ea0ab19baa'}

def extra_record_verified():
    # Opaque equality only. Never parse/publish model inputs, secrets or bodies.
    from app.settings import settings
    path=settings.data_dir/'demo.sqlite3'
    if not path.is_file():return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            row=c.execute("SELECT json_extract(payload,'$.status'),json_extract(payload,'$.error.details.cause') FROM resources WHERE kind='run' AND resource_id=?",(EXTRA_UNKNOWN['run_id'],)).fetchone()
            if row!=('outcome_unknown','CHUNK_AGENT_RESPONSE_INCOMPLETE'):return False
            seal=hashlib.sha256()
            for table,column in (('resources','resource_id'),('execution_runs','run_id'),('execution_steps','run_id'),('execution_blobs','run_id'),('run_authorizations','run_id')):
                rows=c.execute('SELECT * FROM '+table+' WHERE '+column+'=? ORDER BY 1',(EXTRA_UNKNOWN['run_id'],)).fetchall()
                seal.update(table.encode());seal.update(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode())
            return seal.hexdigest()==EXTRA_UNKNOWN['seal']
    except Exception:return False



LATEST_UNKNOWN = {'run_id': 'run_ad6c09e0cf424cdfb99469c2319e5358', 'execution_id': '7bb6ec7772efe7272a5303c10b54a99e0fc034e457630c5f6c807e244ded627e', 'seal': '342b5a0d6fae6ea58276026f437d3ed17a31fe2abe95a3b89ba09a7edfdd26d1'}

def latest_record_verified():
    from app.settings import settings
    path=settings.data_dir/'demo.sqlite3'
    if not path.is_file():return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            if c.execute("SELECT json_extract(payload,'$.status') FROM resources WHERE kind='run' AND resource_id=?",(LATEST_UNKNOWN['run_id'],)).fetchone()!=('outcome_unknown',):return False
            seal=hashlib.sha256()
            for table,column in [('resources','resource_id'),('execution_runs','run_id'),('execution_steps','run_id'),('execution_blobs','run_id'),('run_authorizations','run_id'),('run_events','run_id')]:
                rows=c.execute('SELECT * FROM '+table+' WHERE '+column+'=? ORDER BY 1',(LATEST_UNKNOWN['run_id'],)).fetchall()
                seal.update(table.encode());seal.update(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode())
            return seal.hexdigest()==LATEST_UNKNOWN['seal']
    except Exception:return False

FOURTH_UNKNOWN = {'run_id': 'run_f30e9e2025b9464f9200914c3761e088', 'execution_id': 'dd7b01481ba5c89f5c7df79aafbadc33ad50edf4a1bb964ae51bf3f4194fa603', 'seal': '38a35ed8a54955d147840de1554976845b93d7195663dfdb75c91a4b8f8d5cfc'}

def fourth_record_verified():
    from app.settings import settings
    path=settings.data_dir/'demo.sqlite3'
    if not path.is_file():return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            if c.execute("SELECT json_extract(payload,'$.status') FROM resources WHERE kind='run' AND resource_id=?",(FOURTH_UNKNOWN['run_id'],)).fetchone()!=('outcome_unknown',):return False
            seal=hashlib.sha256()
            for table,column in [('resources','resource_id'),('execution_runs','run_id'),('execution_steps','run_id'),('execution_blobs','run_id'),('run_authorizations','run_id'),('run_events','run_id')]:
                rows=c.execute('SELECT * FROM '+table+' WHERE '+column+'=? ORDER BY 1',(FOURTH_UNKNOWN['run_id'],)).fetchall()
                seal.update(table.encode());seal.update(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode())
            return seal.hexdigest()==FOURTH_UNKNOWN['seal']
    except Exception:return False

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(value):return hashlib.sha256(canonical(value).encode()).hexdigest()
def validate_binding(value):
    if not isinstance(value,dict) or value!=PIN:raise ValueError('RETENTION_BINDING_MISMATCH')

def initialize_empty(path):
    path=Path(path)
    if path.exists():raise ValueError('RETENTION_JOURNAL_ALREADY_EXISTS')
    with closing(sqlite3.connect(path)) as c:
        c.executescript("""CREATE TABLE retained_intent (singleton INTEGER PRIMARY KEY CHECK(singleton=1), binding TEXT NOT NULL, seal TEXT NOT NULL, audit TEXT NOT NULL);
CREATE TRIGGER no_update BEFORE UPDATE ON retained_intent BEGIN SELECT RAISE(ABORT,'IMMUTABLE_RETENTION'); END;
CREATE TRIGGER no_delete BEFORE DELETE ON retained_intent BEGIN SELECT RAISE(ABORT,'IMMUTABLE_RETENTION'); END;""")

def append_once(path,*,binding,seal,audit):
    validate_binding(binding)
    if not isinstance(seal,str) or len(seal)!=64 or any(c not in '0123456789abcdef' for c in seal):raise ValueError('RETENTION_SEAL_INVALID')
    if not isinstance(audit,dict) or set(audit)!={'actor','at','source_manifest_sha256','target_manifest_sha256','purpose'} or audit['purpose']!='retain_unknown_no_replay' or any(not isinstance(v,str) or not v for v in audit.values()):raise ValueError('RETENTION_AUDIT_INVALID')
    with closing(sqlite3.connect(path)) as c:
        c.execute('BEGIN IMMEDIATE')
        prior=c.execute('SELECT binding,seal,audit FROM retained_intent WHERE singleton=1').fetchone();expected=(canonical(binding),seal,canonical(audit))
        if prior is not None:
            if prior!=expected:raise ValueError('RETENTION_APPEND_CONFLICT')
            return False
        c.execute('INSERT INTO retained_intent VALUES(1,?,?,?)',expected)
        c.commit()
    return True

def read_exact(path):
    path=Path(path)
    if not path.is_file():raise ValueError('RETENTION_JOURNAL_REQUIRED')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as c:
        c.execute('PRAGMA query_only=ON');rows=c.execute('SELECT binding,seal,audit FROM retained_intent').fetchall()
    if len(rows)!=1:raise ValueError('RETENTION_RECORD_REQUIRED')
    binding=json.loads(rows[0][0]);validate_binding(binding)
    return {'binding':binding,'seal':rows[0][1],'audit':json.loads(rows[0][2])}


def journal_path():
    from app.settings import settings
    return settings.data_dir/'retained-intent-v1.sqlite3'

def startup_check():
    path=journal_path()
    if path.exists():read_exact(path)

def is_retained(run_id):
    # This immutable target fence is independent of journal availability.
    # The journal permits maintenance review; it never permits execution.
    return run_id in (PIN['run_id'],EXTRA_UNKNOWN['run_id'],LATEST_UNKNOWN['run_id'],FOURTH_UNKNOWN['run_id'])

def deny_execution(run_id):
    if not is_retained(run_id):return
    from app.errors import AppError
    try:
        read_exact(journal_path())
        if run_id==EXTRA_UNKNOWN['run_id'] and not extra_record_verified():raise ValueError('EXTRA_UNKNOWN_UNVERIFIABLE')
        if run_id==LATEST_UNKNOWN['run_id'] and not latest_record_verified():raise ValueError('LATEST_UNKNOWN_UNVERIFIABLE')
        if run_id==FOURTH_UNKNOWN['run_id'] and not fourth_record_verified():raise ValueError('FOURTH_UNKNOWN_UNVERIFIABLE')
    except Exception:raise AppError('RETAINED_INTENT_UNVERIFIABLE','历史隔离记录无法核对，禁止执行',409) from None
    raise AppError('RETAINED_UNKNOWN_NO_REPLAY','历史结果仍未知，已保留并永久禁止原意图再执行',409)


def historical_notice(run_id):
    if not is_retained(run_id):return None
    verified=False
    try:
        read_exact(journal_path());verified=(run_id!=EXTRA_UNKNOWN['run_id'] or extra_record_verified()) and (run_id!=LATEST_UNKNOWN['run_id'] or latest_record_verified()) and (run_id!=FOURTH_UNKNOWN['run_id'] or fourth_record_verified())
    except Exception:pass
    return {'status':'outcome_unknown','execution_prohibited':True,'outcome_settled':False,'record_verified':verified,'message':'历史结果仍未知，原意图永久禁止再执行；隔离凭据'+('已核对' if verified else '未能核对')}
