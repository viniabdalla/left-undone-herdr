"""Versioned dispatch responsibility, evidence and per-objective acceptance."""
import hashlib
import fcntl
import json
import os
import re
import sqlite3
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import TYPE_CHECKING

from .language import tr

if TYPE_CHECKING:
    from .actions import DraftRef


class StaleWork(ValueError):
    """The request no longer describes the current assignment or result."""


class RecoveryMaterialChanged(StaleWork):
    """The current recovery revision still needs verified participant receipts."""


class AssignmentFrozen(RuntimeError):
    """The assignment cannot accept changes."""


class InvalidGraph(ValueError):
    """An assignment refers to inconsistent work."""


@dataclass(frozen=True)
class OwnerRef:
    scope_id: str
    binding_key: str
    generation: int
    event_seq: int


@dataclass(frozen=True)
class WorkRef:
    work_id: str
    item_id: int
    scope_id: str
    owner_generation: int
    contract_revision: int
    attempt: int
    result_revision: int | None


@dataclass(frozen=True)
class ResultRef:
    work: WorkRef
    result_revision: int


@dataclass(frozen=True)
class Checkpoint:
    scope_id: str
    owner: str
    owner_generation: int
    event_seq: int
    transfer_id: str


def encode(ref):
    return json.dumps({'version': 1, 'type': type(ref).__name__, 'value': asdict(ref)}, sort_keys=True)


def decode_work(value):
    data = json.loads(value)
    if data['version'] != 1 or data['type'] != 'WorkRef':
        raise ValueError('Unsupported work reference')
    return WorkRef(**data['value'])


@contextmanager
def transaction(conn):
    """Reserve the writer before comparing revisions; compose with a caller's transaction."""
    if conn.in_transaction:
        conn.execute('SAVEPOINT work_state')
        try:
            yield
        except BaseException:
            conn.execute('ROLLBACK TO work_state')
            raise
        finally:
            conn.execute('RELEASE work_state')
    else:
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            yield


@contextmanager
def cutover_transaction(conn):
    """A native conversation proof expires if the controller must wait for a writer."""
    if conn.in_transaction:
        raise RuntimeError('Native verification requires a fresh cutover transaction')
    timeout=conn.execute('PRAGMA busy_timeout').fetchone()[0]
    conn.execute('PRAGMA busy_timeout=0')
    try:
        with transaction(conn):
            yield
    except sqlite3.OperationalError as exc:
        if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
            raise AssignmentFrozen('Writer busy. Resume to verify the participants again.') from exc
        raise
    finally:
        conn.execute(f'PRAGMA busy_timeout={timeout}')


def schema_statements(conn, script):
    """Run a DDL script inside the caller's transaction (executescript would commit it)."""
    pending = ''
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            conn.execute(pending)
            pending = ''
    if pending.strip():
        raise ValueError('Incomplete schema statement')


def _schema(conn):
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version not in (0, 1):
        raise RuntimeError('Unsupported Left Undone state version')
    if version == 1:
        try:
            row = conn.execute('SELECT version,min_reader,min_writer FROM work_schema').fetchall()
        except sqlite3.OperationalError as error:
            raise RuntimeError('Incompatible Left Undone reader or writer') from error
        if [tuple(r) for r in row] not in ([(1, n, n)] for n in range(2, 12)):
            raise RuntimeError('Incompatible Left Undone reader or writer')
        return row[0][2]
    return 0


def preflight(conn):
    writer = _schema(conn)
    if writer in range(2, 11):
        raise RuntimeError('Checkpoint migration requires an explicit offline rollout')
    return int(bool(writer))


def inventory(conn):
    """Refuse migration while legacy SQLite handles or collector/renewal locks are held."""
    filename = conn.execute('PRAGMA database_list').fetchone()[2]
    if not filename:
        return
    path = Path(filename)
    targets = [path, Path(filename + '-shm'), *path.parent.glob('*.collector.lock'),
               *path.parent.glob('*.renewal.lock')]
    inodes = set()
    for target in targets:
        try:
            stat = target.stat()
        except FileNotFoundError:
            continue
        inodes.add((os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino))
    for line in Path('/proc/locks').read_text().splitlines():
        fields = line.replace(' -> ', ' ').split()
        major, minor, inode = fields[5].split(':')
        if int(fields[4]) != os.getpid() and (int(major, 16), int(minor, 16), int(inode)) in inodes:
            raise RuntimeError('An existing panel, collector or renewal must drain before migration')


def fence(conn, table, *, delivery_review=False, planning=False, tickets=False, orchestration=False):
    # SQLite resolves this connection-local function even for pre-migration handles.
    for action in ('insert', 'update', 'delete'):
        limit = 12 if orchestration else 11 if tickets else 10 if planning else 9 if delivery_review else 8
        versions = ', '.join(f'left_undone_writer_v{n}()' for n in range(2, limit))
        conn.execute(f'''CREATE TRIGGER IF NOT EXISTS writer_v2_{table}_{action}
            BEFORE {action} ON {table} BEGIN SELECT {versions}; END''')


_active_rollouts = set()


@dataclass(frozen=True, eq=False)
class RolloutProof:
    database: Path
    database_fd: int
    routes: tuple[Path, ...]
    process_paths: frozenset[Path]
    plugin_root: Path | None
    supervisor: int


def registered_plugin_root():
    from .runtime import raw_herdr
    plugins = raw_herdr('plugin','list','--plugin','left-undone','--json')['plugins']
    if not isinstance(plugins,list):
        raise ValueError('Invalid Herdr plugin inventory')
    if not plugins:
        return None
    if (len(plugins) != 1 or plugins[0]['plugin_id'] != 'left-undone'
            or plugins[0]['source']['kind'] != 'local'):
        raise RuntimeError('Unexpected Herdr plugin registration')
    root = Path(plugins[0]['plugin_root'])
    if not root.is_absolute():
        raise ValueError('Expected an absolute Herdr plugin root')
    return root


@contextmanager
def observe_rollout(database, entrypoints, *, plugin_root=None):
    """Observe installed routes and their source paths before deployment withdraws them.

    Pass the registered checkout for Herdr installations. Deployment owns the complete
    inventory and excludes concurrent reinstallation through commit.
    """
    database = Path(database).resolve(strict=True)
    with ExitStack() as stack:
        database_fd = os.open(database, os.O_PATH | os.O_NOFOLLOW)
        stack.callback(os.close, database_fd)
        routes = tuple(Path(path).absolute() for path in entrypoints)
        process_paths = set()
        for path in routes:
            target = path.resolve(strict=True)
            if target.is_dir() and path.is_symlink():
                # install.py exposes the CLI through both agent skill directory links.
                script = Path('scripts/left-undone')
                if not (target/script).is_file():
                    raise ValueError('Expected an installed skill entrypoint')
                process_paths.update((path/script,(target/script).resolve()))
            elif target.is_file():
                process_paths.update((path,target))
            else:
                raise ValueError('Expected installed entrypoint')
        if plugin_root is not None:
            plugin_root = Path(plugin_root).resolve(strict=True)
            registered = registered_plugin_root()
            if registered is None or registered.resolve(strict=True) != plugin_root:
                raise RuntimeError('Legacy Herdr plugin registration changed')
            process_paths.update((registered/'left-undone',(plugin_root/'left-undone').resolve(strict=True)))
        if not routes and plugin_root is None:
            raise ValueError('Missing legacy entrypoint inventory')
        proof = RolloutProof(database,database_fd,routes,frozenset(process_paths),plugin_root,os.getpid())
        _active_rollouts.add(proof)
        stack.callback(_active_rollouts.remove, proof)
        yield proof


def check_retired(proof, conn):
    path = Path(conn.execute('PRAGMA database_list').fetchone()[2]).resolve()
    if (proof not in _active_rollouts or os.getpid() != proof.supervisor or path != proof.database or
            not os.path.samestat(path.stat(), os.fstat(proof.database_fd))):
        raise RuntimeError('Rollout proof belongs to another database or process')
    for launcher in proof.routes:
        try:
            launcher.lstat()
        except FileNotFoundError:
            continue
        raise RuntimeError('Legacy entrypoint has not been withdrawn')
    owner_uid = proof.database.stat().st_uid
    names = {p.name for p in proof.process_paths}
    # A Python process may have loaded the retired script before taking any
    # SQLite or renewal lock. Refuse that deployment even while the process is idle.
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if int(proc.name) == os.getpid() or proc.stat().st_uid != owner_uid:
                continue
            for arg in (proc/'cmdline').read_bytes().split(b'\0'):
                executable = Path(os.fsdecode(arg))
                if executable.name not in names:
                    continue
                if not executable.is_absolute():
                    executable = (proc/'cwd').readlink() / executable
                if executable in proof.process_paths or executable.resolve() in proof.process_paths:
                    raise RuntimeError('A legacy entrypoint process must drain before activation')
        except (FileNotFoundError,ProcessLookupError):
            continue


def activate_legacy(conn, proof):
    """Explicit maintenance operation for a quiescent installation or a disposable copy."""
    if conn.in_transaction:
        raise ValueError('Rollout requires its own transaction')
    check_retired(proof,conn)
    # Deployment holds exclusive control of registration through commit. Query
    # Herdr before reserving the SQLite writer, using the same maintenance context.
    if proof.plugin_root is not None and registered_plugin_root() is not None:
        raise RuntimeError('Legacy Herdr plugin registration has not been withdrawn')
    root = proof.database.parent
    with ExitStack() as locks:
        # Old renewals already take these exact locks before reading their journal.
        # Keep them through COMMIT. Retired entrypoints and the drained process
        # inventory cover launches that have not yet created a journal or binding.
        keys = {p.name.removesuffix(suffix) for suffix in ('.renewal.json','.renewal.lock','.binding.json')
                for p in root.glob('*'+suffix)}
        for key in sorted(keys):
            lock = locks.enter_context((root/(key+'.renewal.lock')).open('a'))
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        _initialize(conn, proof=proof)


def setup(conn):
    _initialize(conn, proof=None)


def _initialize(conn, *, proof):
    conn.create_function('left_undone_writer_v2', 0, lambda: 1)
    conn.create_function('left_undone_writer_v3', 0, lambda: 1)
    conn.create_function('left_undone_writer_v4', 0, lambda: 1)
    conn.create_function('left_undone_writer_v5', 0, lambda: 1)
    conn.create_function('left_undone_writer_v6', 0, lambda: 1)
    conn.create_function('left_undone_writer_v7', 0, lambda: 1)
    conn.create_function('left_undone_writer_v8', 0, lambda: 1)
    conn.create_function('left_undone_writer_v9', 0, lambda: 1)
    conn.create_function('left_undone_writer_v10', 0, lambda: 1)
    conn.create_function('left_undone_writer_v11', 0, lambda: 1)
    if _schema(conn) == 11:
        return
    with transaction(conn):
        writer = _schema(conn)
        if writer == 11:
            return
        inventory(conn)
        filename = conn.execute('PRAGMA database_list').fetchone()[2]
        has_layout = conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        has_journal = filename and any(Path(filename).parent.glob('*.renewal.json'))
        if proof is not None:
            check_retired(proof,conn)
        elif has_layout or has_journal:
            raise RuntimeError('Existing state requires an explicit offline rollout')
        if writer in range(2, 11):
            if writer == 2:
                install_checkpoint_schema(conn)
            if writer < 4:
                install_dispatch_observers(conn)
            if writer < 5:
                install_handoff_schema(conn)
            if writer < 6:
                install_worker_handoff_schema(conn)
            if writer < 7:
                install_worker_recovery_schema(conn)
            if writer < 8:
                install_delivery_review_schema(conn)
            if writer < 9:
                install_planning_schema(conn)
            if writer < 10:
                install_ticket_schema(conn)
            install_orchestration_schema(conn)
            check_retired(proof, conn)
            return
        from .core import setup_items
        from .dispatch import setup_dispatch_tables
        setup_items(conn)
        setup_dispatch_tables(conn)
        for statement in (
            'CREATE TABLE work_schema(version INTEGER, min_reader INTEGER, min_writer INTEGER)',
            'INSERT INTO work_schema VALUES(1,2,2)',
            'CREATE TABLE work_legacy_done(item INTEGER PRIMARY KEY)',
            "INSERT INTO work_legacy_done SELECT id FROM items WHERE status='done'",
            '''CREATE TABLE work_scopes(scope TEXT PRIMARY KEY, origin TEXT UNIQUE NOT NULL,
                owner TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 1)''',
            '''CREATE TABLE work_jobs(work TEXT PRIMARY KEY, item INTEGER NOT NULL, scope TEXT NOT NULL,
                contract INTEGER NOT NULL DEFAULT 1, attempt INTEGER NOT NULL DEFAULT 1, revision INTEGER,
                actor TEXT, identity TEXT, wrapper_pid INTEGER, wrapper_start TEXT, assigned TEXT,
                exited INTEGER NOT NULL DEFAULT 0, launched REAL, provider_pid INTEGER, provider_start TEXT,
                reviewed_revision INTEGER)''',
            '''CREATE TABLE work_contracts(work TEXT, revision INTEGER, brief TEXT, objectives TEXT NOT NULL, method_pin TEXT,
                PRIMARY KEY(work,revision))''',
            '''CREATE TABLE work_members(work TEXT, item INTEGER, objective TEXT NOT NULL,
                current INTEGER NOT NULL, previous_work TEXT, PRIMARY KEY(work,item))''',
            'CREATE UNIQUE INDEX current_objective ON work_members(item) WHERE current=1',
            '''CREATE TABLE native_subjects(session TEXT, source TEXT, version INTEGER, item INTEGER UNIQUE,
                PRIMARY KEY(session,source,version))''',
            '''CREATE TABLE work_results(work TEXT, revision INTEGER, request TEXT NOT NULL,
                actor TEXT NOT NULL, kind TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(work,revision))''',
            '''CREATE TABLE work_acceptances(work TEXT, item INTEGER, revision INTEGER,
                contract INTEGER, attempt INTEGER, generation INTEGER, main TEXT, reason TEXT,
                PRIMARY KEY(work,item,revision))''',
            '''CREATE TABLE work_events(seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
                payload TEXT NOT NULL, event_key TEXT NOT NULL, UNIQUE(scope,event_key))''',
            '''CREATE VIEW guarded_objectives AS SELECT m.item FROM work_members m
                JOIN work_jobs j ON j.work=m.work JOIN work_scopes s ON s.scope=j.scope
                WHERE m.current=1 AND NOT EXISTS (SELECT 1 FROM work_acceptances a WHERE
                a.work=j.work AND a.item=m.item AND a.revision=j.revision AND a.contract=j.contract
                AND a.attempt=j.attempt AND a.generation=s.generation AND a.main=s.owner)''',
            '''CREATE VIEW reviewable_work AS SELECT j.work FROM work_jobs j
                JOIN work_scopes s ON s.scope=j.scope JOIN dispatches d ON d.ticket=j.work
                JOIN work_results r ON r.work=j.work AND r.revision=j.revision
                WHERE d.state IN ('awaiting_review','blocked','retryable') AND s.owner=d.parent
                AND j.contract=json_extract(r.request,'$.value.contract_revision')
                AND j.attempt=json_extract(r.request,'$.value.attempt')
                AND s.generation=json_extract(r.request,'$.value.owner_generation')
                AND NOT EXISTS(SELECT 1 FROM work_members m LEFT JOIN items i ON i.id=m.item
                    WHERE m.work=j.work AND (m.current=0 OR i.text IS NOT m.objective))
                AND EXISTS(SELECT 1 FROM work_members m JOIN items i ON i.id=m.item
                    WHERE m.work=j.work AND i.status='open')''',
            '''CREATE VIEW retained_objectives AS SELECT item FROM guarded_objectives
                UNION SELECT item FROM work_acceptances''',
            '''CREATE TRIGGER retain_accepted_subject BEFORE UPDATE ON items
                WHEN OLD.status='done' AND OLD.id IN (SELECT item FROM work_acceptances) AND
                (OLD.text IS NOT NEW.text OR OLD.status IS NOT NEW.status OR OLD.dismissed IS NOT NEW.dismissed)
                BEGIN SELECT RAISE(ABORT,'Accepted objective is historical'); END''',
            '''CREATE TRIGGER require_current_verdict BEFORE UPDATE OF status,dismissed ON items
                WHEN OLD.status='open' AND (NEW.status IS NOT 'open' OR NEW.dismissed)
                AND OLD.id IN guarded_objectives BEGIN SELECT RAISE(IGNORE); END''',
            '''CREATE TRIGGER retain_objective_on_replace BEFORE INSERT ON items
                WHEN EXISTS(SELECT 1 FROM items i JOIN retained_objectives g ON g.item=i.id
                WHERE i.id=NEW.id OR (i.session=NEW.session AND i.origin=NEW.origin AND i.source=NEW.source))
                BEGIN SELECT RAISE(IGNORE); END''',
            '''CREATE TRIGGER retain_other_objective_on_conflict BEFORE UPDATE ON items
                WHEN EXISTS(SELECT 1 FROM items i JOIN retained_objectives g ON g.item=i.id WHERE i.id!=OLD.id
                AND (i.id=NEW.id OR (i.session=NEW.session AND i.origin=NEW.origin AND i.source=NEW.source)))
                BEGIN SELECT RAISE(IGNORE); END''',
            '''CREATE TRIGGER retain_current_objective BEFORE DELETE ON items
                WHEN OLD.id IN retained_objectives BEGIN SELECT RAISE(ABORT,'Dispatched objective'); END''',
            '''CREATE TRIGGER retain_objective_identity BEFORE UPDATE ON items
                WHEN OLD.id IN retained_objectives AND (NEW.id IS NOT OLD.id OR NEW.session IS NOT OLD.session
                OR NEW.origin IS NOT OLD.origin OR NEW.source IS NOT OLD.source)
                BEGIN SELECT RAISE(ABORT,'Dispatched objective'); END''',
            '''CREATE TRIGGER revise_objective AFTER UPDATE OF text ON items WHEN NEW.text IS NOT OLD.text
                BEGIN UPDATE dispatches SET state='stopped' WHERE work_version=1 AND state IN
                ('review','question','launch','running','blocked','awaiting_review') AND ticket IN
                (SELECT work FROM work_members WHERE item=NEW.id AND current=1);
                UPDATE work_jobs SET contract=contract+1 WHERE work IN
                (SELECT work FROM work_members WHERE item=NEW.id AND current=1); END''',
        ):
            conn.execute(statement)
        install_checkpoint_schema(conn)
        install_dispatch_observers(conn)
        install_handoff_schema(conn)
        install_worker_handoff_schema(conn)
        install_worker_recovery_schema(conn)
        install_delivery_review_schema(conn)
        install_planning_schema(conn)
        install_ticket_schema(conn)
        install_orchestration_schema(conn)
        migrate_dispatches(conn)
        if proof is not None:
            check_retired(proof,conn)
        conn.execute('PRAGMA user_version=1')


def install_checkpoint_schema(conn):
    """Upgrade the known LU05 layout inside its offline rollout transaction."""
    conn.execute("""CREATE TABLE work_transfers(
        transfer TEXT PRIMARY KEY, scope TEXT NOT NULL, owner TEXT NOT NULL,
        generation INTEGER NOT NULL, start_seq INTEGER NOT NULL, end_seq INTEGER)""")
    conn.execute('CREATE UNIQUE INDEX active_transfer ON work_transfers(scope) WHERE end_seq IS NULL')
    conn.execute('CREATE INDEX scope_events ON work_events(scope, seq)')
    conn.execute('ALTER TABLE work_jobs ADD COLUMN request_generation INTEGER')
    # Only generation 1 and the original binding prove the generation of an old request.
    conn.execute("""UPDATE work_jobs SET request_generation=1 WHERE EXISTS (
        SELECT 1 FROM work_scopes s JOIN dispatches d ON d.ticket=work_jobs.work
        WHERE s.scope=work_jobs.scope AND s.generation=1 AND s.origin=s.owner AND s.owner=d.parent)""")
    # Record the row seen by each physical collector. A move emits a removal in
    # the old scope and the new state in the destination, without sharing lists.
    fields = ('session', 'origin', 'source', 'text', 'status', 'selected', 'dismissed')
    changed = ' OR '.join(f'NEW.{f} IS NOT OLD.{f}' for f in ('id', *fields))
    for name, action, row, when, kind in (
        ('added', 'INSERT', 'NEW', '1', 'item'),
        ('updated', 'UPDATE', 'NEW', changed, 'item'),
        ('moved', 'UPDATE', 'OLD', 'NEW.session IS NOT OLD.session OR NEW.id IS NOT OLD.id', 'removed'),
        ('deleted', 'DELETE', 'OLD', '1', 'removed'),
    ):
        payload = ','.join(f"'{f}',{row}.{f}" for f in fields)
        conn.execute(f"""CREATE TRIGGER checkpoint_item_{name} AFTER {action} ON items WHEN {when}
            BEGIN INSERT INTO work_events(scope,kind,payload,event_key)
            SELECT s.scope,'{kind}',json_object('version',1,'payload',
                json_object('item',{row}.id,{payload})),lower(hex(randomblob(16)))
            FROM work_scopes s JOIN work_transfers t ON t.scope=s.scope AND t.end_seq IS NULL
            WHERE s.origin={row}.session OR s.owner={row}.session; END""")
    conn.execute("""CREATE TABLE IF NOT EXISTS item_closures (
        item INTEGER PRIMARY KEY, reason TEXT NOT NULL, evidence TEXT NOT NULL)""")
    for table, kind, columns in (('item_creation', 'date', ('created_at',)),
                                 ('item_closures', 'closure', ('reason', 'evidence'))):
        payload = ','.join(f"'{col}',NEW.{col}" for col in columns)
        differs = ' OR '.join(f'NEW.{col} IS NOT OLD.{col}' for col in columns)
        for action, when in (('INSERT', '1'), ('UPDATE', differs)):
            conn.execute(f"""CREATE TRIGGER checkpoint_{kind}_{action} AFTER {action} ON {table} WHEN {when}
                BEGIN INSERT INTO work_events(scope,kind,payload,event_key)
                SELECT s.scope,'{kind}',json_object('version',1,'payload',json_object('item',NEW.item,{payload})),
                    lower(hex(randomblob(16))) FROM items i JOIN work_scopes s ON i.session IN (s.origin,s.owner)
                    JOIN work_transfers t ON t.scope=s.scope AND t.end_seq IS NULL WHERE i.id=NEW.item;
                END""")
    conn.execute("""CREATE TRIGGER checkpoint_owner AFTER UPDATE OF owner,generation ON work_scopes
        WHEN OLD.owner IS NOT NEW.owner OR OLD.generation IS NOT NEW.generation
        BEGIN INSERT INTO work_events(scope,kind,payload,event_key)
            SELECT NEW.scope,'owner',json_object('version',1,'payload',json_object(
                'owner',NEW.owner,'generation',NEW.generation,'previous_owner',OLD.owner)),
                'owner:'||t.transfer FROM work_transfers t WHERE scope=NEW.scope AND end_seq IS NULL;
            UPDATE work_transfers SET end_seq=(SELECT seq FROM work_events WHERE scope=NEW.scope
                AND event_key='owner:'||transfer) WHERE scope=NEW.scope AND end_seq IS NULL;
        END""")
    conn.execute('UPDATE work_schema SET min_reader=3,min_writer=3')


def install_dispatch_observers(conn):
    """Extend the checkpoint projection during offline activation (including v3 copies)."""
    # Copy the same dispatch fields at freeze and on each change. A result revision
    # is already recorded by the result event, including when only its number changes.
    conn.execute("""CREATE VIEW checkpoint_jobs AS SELECT j.scope, d.rowid AS position,
        d.item,d.task,d.state,d.summary,j.work,j.contract,j.attempt,j.revision
        FROM dispatches d JOIN work_jobs j ON j.work=d.ticket""")
    payload = """json_object('version',1,'payload',json_object('job',json_object(
        'item',j.item,'task',j.task,'state',j.state,'summary',j.summary,
        'work',j.work,'contract',j.contract,'attempt',j.attempt,'revision',j.revision)))"""
    observe = f"""INSERT INTO work_events(scope,kind,payload,event_key)
        SELECT j.scope,'dispatch',{payload},lower(hex(randomblob(16))) FROM checkpoint_jobs j
        JOIN work_transfers t ON t.scope=j.scope AND t.end_seq IS NULL"""
    # Rebaseline still-open previews from the earlier implementation. Preserve its
    # events as recorded; intermediate transitions before the upgrade are unknown.
    conn.execute(observe)
    for table, key, columns in (('dispatches','ticket',('item','task','state','summary')),
                                ('work_jobs','work',('contract','attempt'))):
        changed = ' OR '.join(f'NEW.{column} IS NOT OLD.{column}' for column in columns)
        conn.execute(f"""CREATE TRIGGER checkpoint_{table}_changed AFTER UPDATE OF {','.join(columns)}
            ON {table} WHEN {changed} BEGIN {observe} WHERE j.work=NEW.{key}; END""")
    for table in ('items', 'cursors', 'processed', 'item_creation', 'dispatches', 'dispatch_reviews'):
        for action in ('insert', 'update', 'delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table)

    conn.execute('UPDATE work_schema SET min_reader=4,min_writer=4')


def owner_scope(conn, main):
    if not main or main.startswith('project:'):
        raise StaleWork('A conversation binding is required')
    if conn.execute('SELECT 1 FROM worker_passages WHERE candidate=? AND activated IS NULL',(main,)).fetchone():
        raise AssignmentFrozen('Worker candidate has read-only authority')
    rows = conn.execute('SELECT scope,owner,generation FROM work_scopes WHERE scope IN '
                        '(SELECT scope FROM scope_sessions WHERE session=?)', (main,)).fetchall()
    if not rows:
        if conn.execute('SELECT 1 FROM main_handoffs h JOIN work_transfers t ON t.transfer=h.transfer '
                        'WHERE h.successor=? AND t.end_seq IS NULL', (main,)).fetchone():
            raise AssignmentFrozen('Candidate has not assumed authority')
        scope = uuid.uuid4().hex
        conn.execute('INSERT INTO work_scopes(scope,origin,owner) VALUES(?,?,?)', (scope, main, main))
        return scope, 1
    if len(rows) != 1 or rows[0][1] != main:
        raise StaleWork('Conversation owner changed')
    return rows[0][0], rows[0][2]


def assignment_generation(conn, *, main, expected=None):
    with transaction(conn):
        scope, current = owner_scope(conn, main)
        if expected is not None and current != expected:
            raise StaleWork('Conversation owner generation changed')
        if pending_handoff(conn, scope) or conn.execute('SELECT 1 FROM work_transfers WHERE scope=? AND end_seq IS NULL', (scope,)).fetchone():
            raise AssignmentFrozen(tr('New assignments are suspended during handoff'))
        return current


def require_assignment(conn, *, main: str, generation: int) -> None:
    if type(generation) is not int:
        raise StaleWork('Missing assignment generation')
    assignment_generation(conn, main=main, expected=generation)


@contextmanager
def assignment_window(conn, main, *, freezing=False):
    """Order an external launch/send against H without holding a SQLite writer during I/O."""
    filename = conn.execute('PRAGMA database_list').fetchone()[2]
    if not filename:  # An isolated in-memory database has no external launcher.
        yield
        return
    key = hashlib.sha256(main.encode()).hexdigest()
    path = Path(filename)
    with path.with_name(f'{path.name}.{key}.assignment.lock').open('a') as lock:
        mode = fcntl.LOCK_EX if freezing else fcntl.LOCK_SH
        # A composing writer must never wait on a launcher that needs SQLite.
        if conn.in_transaction:
            mode |= fcntl.LOCK_NB
        try:
            fcntl.flock(lock, mode)
        except BlockingIOError as error:
            raise AssignmentFrozen(tr('Assignment in progress. Retry handoff.')) from error
        yield


def active_checkpoint(conn, main):
    row = conn.execute("""SELECT t.scope,t.owner,t.generation,t.start_seq,t.transfer FROM work_transfers t
        JOIN work_scopes s ON s.scope=t.scope AND s.owner=t.owner AND s.generation=t.generation
        WHERE t.owner=? AND t.end_seq IS NULL""", (main,)).fetchone()
    return Checkpoint(*row) if row else None


def freeze(conn, *, main: str) -> Checkpoint:
    with assignment_window(conn, main, freezing=True), transaction(conn):
        scope, generation = owner_scope(conn, main)
        if pending_handoff(conn, scope):
            raise AssignmentFrozen('Final handoff check pending')
        existing = active_checkpoint(conn, main)
        if existing:
            return existing
        transfer = uuid.uuid4().hex
        def records(sql):
            cursor = conn.execute(sql, (scope,))
            columns = [c[0] for c in cursor.description]
            return [dict(zip(columns, row)) for row in cursor]
        items = records("""SELECT i.*,d.created_at,c.reason,c.evidence FROM items i
            LEFT JOIN item_creation d ON d.item=i.id LEFT JOIN item_closures c ON c.item=i.id
            JOIN scope_sessions s ON i.session=s.session
            WHERE s.scope=? ORDER BY i.id""")
        jobs = records("""SELECT item,task,state,summary,work,contract,attempt,revision
            FROM checkpoint_jobs WHERE scope=? ORDER BY position""")
        seq = emit(conn, scope, 'freeze', dict(owner=main, generation=generation, items=items, jobs=jobs),
                   event_key='freeze:'+transfer)
        conn.execute('INSERT INTO work_transfers VALUES(?,?,?,?,?,NULL)', (transfer, scope, main, generation, seq))
        return Checkpoint(scope, main, generation, seq, transfer)


def checkpoint_end(conn, checkpoint):
    row = conn.execute("""SELECT end_seq FROM work_transfers WHERE
        transfer=? AND scope=? AND owner=? AND generation=? AND start_seq=?""",
        (checkpoint.transfer_id, checkpoint.scope_id, checkpoint.owner,
         checkpoint.owner_generation, checkpoint.event_seq)).fetchone()
    if not row:
        raise StaleWork('Unknown conversation checkpoint')
    return row[0]


def changes_since(conn, checkpoint: Checkpoint) -> tuple[dict, ...]:
    checkpoint_end(conn, checkpoint)
    events = conn.execute("""SELECT e.seq,e.kind,e.payload FROM work_events e JOIN work_transfers t
        ON t.scope=e.scope WHERE t.transfer=? AND e.seq>t.start_seq AND (t.end_seq IS NULL OR e.seq<=t.end_seq)
        ORDER BY e.seq""", (checkpoint.transfer_id,))
    result = []
    for seq, kind, data in events:
        event = json.loads(data)
        if event['version'] != 1:
            raise ValueError('Unsupported work event')
        result.append(dict(event['payload'], seq=seq, kind=kind))
    return tuple(result)


def cancel_transfer(conn, checkpoint: Checkpoint, *, main: str) -> None:
    with assignment_window(conn, main, freezing=True), transaction(conn):
        end = checkpoint_end(conn, checkpoint)
        if main != checkpoint.owner or owner_scope(conn, main) != (checkpoint.scope_id, checkpoint.owner_generation):
            raise StaleWork('Conversation owner changed')
        if end is None:
            seq = emit(conn, checkpoint.scope_id, 'cancel', dict(owner=main),
                       event_key='cancel:'+checkpoint.transfer_id)
            conn.execute('UPDATE work_transfers SET end_seq=? WHERE transfer=?', (seq, checkpoint.transfer_id))


def migrate_dispatches(conn):
    cursor = conn.execute('SELECT * FROM dispatches ORDER BY rowid')
    columns = [c[0] for c in cursor.description]
    for row in cursor:
        job = dict(zip(columns, row))
        pairs = json.loads(job['members']) if job.get('members') else [(job['item'], job['task'])]
        assign(conn, job['parent'], job['ticket'], pairs, legacy=True)


def assign(conn, owner, work, pairs, *, legacy=False, projection=None, planning=False):
    scope, generation = owner_scope(conn, owner)
    if legacy:
        conn.execute('INSERT INTO work_jobs(work,item,scope,request_generation) VALUES(?,?,?,?)',
                     (work, pairs[0][0], scope,generation))
    else:
        require_assignment(conn, main=owner, generation=generation)
        conn.execute('INSERT INTO work_jobs(work,item,scope,request_generation) VALUES(?,?,?,?)',
                     (work, pairs[0][0], scope, generation))
    for item, objective in pairs:
        row = conn.execute('SELECT text,status FROM items WHERE id=? AND session IN '
                           '(SELECT session FROM scope_sessions WHERE scope=?)', (item, scope)).fetchone()
        if not legacy and (not row or tuple(row) != (objective, 'open')):
            raise StaleWork(tr('The selected task changed'))
        previous = conn.execute('SELECT work FROM work_members WHERE item=? AND current=1', (item,)).fetchone()
        if planning:
            continue
        if previous and not legacy:
            if conn.execute('SELECT 1 FROM published_tickets WHERE work=?',(previous[0],)).fetchone():
                if not projection or projection.get(item) != previous[0]:
                    raise StaleWork(tr('Use the approved ticket graph to dispatch this task'))
            require_worker_unfrozen(conn, current_ref(conn, previous[0]))
        conn.execute('UPDATE work_members SET current=0 WHERE item=? AND current=1', (item,))
        conn.execute('INSERT INTO work_members VALUES(?,?,?,?,?)',
                     (work, item, objective, int(bool(row and row[1] == 'open')), previous[0] if previous else None))


def current_ref(conn, work):
    row = conn.execute('''SELECT j.work,j.item,j.scope,s.generation,j.contract,j.attempt,j.revision
        FROM work_jobs j JOIN work_scopes s ON s.scope=j.scope WHERE j.work=?''', (work,)).fetchone()
    if not row:
        raise StaleWork('Unknown assignment')
    return WorkRef(*row)


def adopt_graph_ticket(conn, ref, generation):
    """Use the graph's own work row for the first single-ticket execution."""
    current = conn.execute('SELECT work FROM work_members WHERE item=? AND current=1',(ref.item_id,)).fetchone()
    if current and current[0] != ref.work_id:
        require_worker_unfrozen(conn,current_ref(conn,current[0]))
        conn.execute('UPDATE work_members SET current=0 WHERE item=? AND current=1',(ref.item_id,))
        conn.execute('UPDATE work_members SET current=1 WHERE work=? AND item=?',(ref.work_id,ref.item_id))
    conn.execute('UPDATE work_jobs SET request_generation=? WHERE work=?',(generation,ref.work_id))


def check_ref(conn, ref):
    if current_ref(conn, ref.work_id) != ref:
        raise StaleWork(tr('The review changed. Check the task again.'))
    changed = conn.execute('''SELECT 1 FROM work_members m LEFT JOIN items i ON i.id=m.item
        WHERE m.work=? AND (m.current=0 OR i.text IS NOT m.objective) LIMIT 1''', (ref.work_id,)).fetchone()
    if changed:
        raise StaleWork(tr('The selected task changed'))
    from . import dispatch
    snapshot, _ = dispatch.prepared_request(conn,ref.work_id)
    row = conn.execute('SELECT plan FROM dispatches WHERE ticket=?',(ref.work_id,)).fetchone()
    if snapshot and row and row['plan']:
        require_dispatch_items(conn, snapshot['items'], ref.scope_id)
    if snapshot and row and not row['plan'] and snapshot['graph']:
        check_graph_dispatch(conn,ref,snapshot)


def check_graph_dispatch(conn, ref, snapshot):
    from . import dispatch

    links = {item:(work,raw) for item,work,raw in conn.execute('''SELECT item,work,ref
        FROM graph_dispatch_members WHERE dispatch=?''',(ref.work_id,))}
    if set(links) != {entry['ref']['item_id'] for entry in snapshot['graph']}:
        raise StaleWork(tr('Approved ticket contract changed'))
    for entry in snapshot['graph']:
        graph_ref = WorkRef(**entry['ref'])
        canonical = current_ref(conn,graph_ref.work_id)
        if ((graph_ref.work_id,encode(graph_ref)) != links[graph_ref.item_id]
                or (canonical.work_id != ref.work_id and canonical !=
                    replace(graph_ref,owner_generation=ref.owner_generation))
                or dispatch.graph_material(conn,ref.scope_id,graph_ref.item_id) !=
                    {key:value for key,value in entry.items() if key != 'ref'}):
            raise StaleWork(tr('Approved ticket contract changed'))
    assignment = conn.execute('SELECT assigned FROM work_jobs WHERE work=?',(ref.work_id,)).fetchone()[0]
    if assignment:
        job = dispatch.selected_job(conn,ref.work_id)
        brief, objectives = dispatch.execution_contract(job,snapshot)
        contract = conn.execute('SELECT brief,objectives,method_pin FROM work_contracts WHERE work=? AND revision=?',
                                (ref.work_id,ref.contract_revision)).fetchone()
        if (not contract or contract['brief'] != brief or json.loads(contract['objectives']) !=
                [list(pair) for pair in objectives] or json.loads(contract['method_pin'] or 'null') != snapshot['pin']):
            raise StaleWork(tr('Dispatch contract changed since preparation'))


def require_dispatch_items(conn, items, scope, *, selected=False):
    for expected in items:
        current = conn.execute('''SELECT i.id,i.session,i.origin,i.source,i.text,i.status,i.dismissed,i.selected,
                COALESCE(v.version,0) AS version
            FROM items i JOIN scope_sessions s ON s.session=i.session
            LEFT JOIN dispatch_item_versions v ON v.item=i.id WHERE i.id=? AND s.scope=?''',
            (expected['id'],scope)).fetchone()
        if (not current or current['status'] != 'open' or current['dismissed']
                or (selected and not current['selected'])
                or any(current[key] != value for key,value in expected.items())):
            raise StaleWork(tr('The selected task changed'))


def delivery_material(conn, ref: ResultRef, *, main: str):
    work = ref.work
    check_ref(conn, work)
    require_worker_unfrozen(conn, work)
    owner, = conn.execute('SELECT owner FROM work_scopes WHERE scope=?', (work.scope_id,)).fetchone()
    if main != owner or work.result_revision != ref.result_revision:
        raise StaleWork(tr('The review changed. Check the task again.'))
    result = conn.execute('SELECT request,actor,kind,result FROM work_results WHERE work=? AND revision=?',
                          (work.work_id, ref.result_revision)).fetchone()
    contract = conn.execute('SELECT brief,objectives,method_pin FROM work_contracts WHERE work=? AND revision=?',
                            (work.work_id, work.contract_revision)).fetchone()
    job = conn.execute('SELECT cwd,state FROM dispatches WHERE ticket=?', (work.work_id,)).fetchone()
    if not result or not contract or not job or replace(
            decode_work(result['request']), owner_generation=work.owner_generation) != work:
        raise StaleWork('Evidence changed since review')
    opened = [r[0] for r in conn.execute("""SELECT m.item FROM work_members m JOIN items i ON i.id=m.item
            WHERE m.work=? AND i.status='open' ORDER BY m.item""", (work.work_id,))]
    return dict(contract=dict(contract), result=dict(result), cwd=job['cwd'], opened=opened)


def emit(conn, scope, kind, payload, *, event_key):
    encoded = json.dumps({'version': 1, 'payload': payload}, sort_keys=True, allow_nan=False)
    with transaction(conn):
        conn.execute('INSERT OR IGNORE INTO work_events(scope,kind,payload,event_key) VALUES(?,?,?,?)',
                     (scope, kind, encoded, event_key))
        seq, old_kind, old_payload = conn.execute(
            'SELECT seq,kind,payload FROM work_events WHERE scope=? AND event_key=?', (scope, event_key)).fetchone()
        if (old_kind, old_payload) != (kind, encoded):
            raise ValueError('Event key already used for different evidence')
        return seq


def record_result(conn, ref: WorkRef, result: str, *, actor: str) -> ResultRef:
    return record_outcome(conn, ref, result, actor=actor, kind='done')


def record_outcome(conn, ref, result, *, actor, kind):
    with transaction(conn):
        ref = producer_ref(conn, ref, actor)
        require_worker_unfrozen(conn, ref)
        identity, assigned, state, plan = conn.execute('''SELECT j.actor,j.assigned,d.state,d.plan FROM work_jobs j
            JOIN dispatches d ON d.ticket=j.work WHERE j.work=?''', (ref.work_id,)).fetchone()
        if not identity or actor != identity or not assigned:
            raise ValueError(tr('Unverified dispatch worker'))
        if replace(ref, result_revision=None) != replace(decode_work(assigned), owner_generation=ref.owner_generation, result_revision=None):
            raise StaleWork('Assignment changed since launch')
        if (state not in ('running','blocked','awaiting_review') or kind not in ('done','blocked','planned')
                or bool(plan) != (kind == 'planned') or not result.strip()):
            raise StaleWork(tr('Invalid dispatch outcome'))
        number, = conn.execute('SELECT COALESCE(MAX(revision),0)+1 FROM work_results WHERE work=?',
                               (ref.work_id,)).fetchone()
        ref = replace(ref, result_revision=number)
        conn.execute('UPDATE work_jobs SET revision=? WHERE work=?', (number, ref.work_id))
        conn.execute('INSERT INTO work_results VALUES(?,?,?,?,?,?)',
                     (ref.work_id, number, encode(ref), actor, kind, result))
        conn.execute('DELETE FROM dispatch_reviews WHERE dispatch=?', (ref.work_id,))
        conn.execute('UPDATE dispatches SET state=?,summary=? WHERE ticket=?',
                     ('awaiting_review' if kind == 'done' else kind, result, ref.work_id))
        payload = {'work': asdict(ref), 'actor': actor, 'outcome': kind, 'result': result}
        if kind == 'planned':
            prepared = conn.execute('SELECT snapshot FROM dispatch_requests WHERE work=?',(ref.work_id,)).fetchone()
            if prepared:
                payload['pin'] = json.loads(prepared[0])['pin']
                payload['questions'] = planner_questions(conn,ref.scope_id,ref.work_id)
        seq = emit(conn, ref.scope_id, 'result', payload,
                   event_key=f'result:{ref.work_id}:{ref.attempt}:{number}')
        from . import notifications
        if kind in notifications.OUTCOMES:
            notifications.enqueue(conn, event_seq=seq, ref=ref, kind=kind)
        return ResultRef(ref, number)


def planner_questions(conn, scope, work):
    return [json.loads(raw)['payload']['text'] for raw, in conn.execute(
        """SELECT payload FROM work_events WHERE scope=? AND kind='planner_question'
           AND json_extract(payload,'$.payload.work.work_id')=? ORDER BY seq""", (scope,work))]


def release_reviewed_work(conn, work):
    conn.execute("""UPDATE dispatches SET state='retryable' WHERE ticket=?
        AND state IN ('blocked','awaiting_review') AND EXISTS(SELECT 1 FROM work_jobs j
        WHERE j.work=ticket AND j.exited=1 AND j.reviewed_revision=j.revision)""", (work,))


def verdict(conn, ref: ResultRef, *, main: str, accepted: tuple[int, ...], reason: str) -> None:
    work = ref.work
    with transaction(conn):
        check_ref(conn, work)
        require_worker_unfrozen(conn, work)
        result = conn.execute('''SELECT r.request,r.kind,s.owner FROM work_results r
            JOIN work_jobs j ON j.work=r.work JOIN work_scopes s ON s.scope=j.scope
            WHERE r.work=? AND r.revision=?''', (work.work_id, ref.result_revision)).fetchone()
        if not result or work.result_revision != ref.result_revision or replace(decode_work(result[0]), owner_generation=work.owner_generation) != work:
            raise StaleWork('Evidence changed since review')
        if main != result[2] or not reason.strip() or (accepted and result[1] != 'done'):
            raise ValueError('A current Main verdict on delivered evidence is required')
        if any(type(i) is not int for i in accepted) or len(set(accepted)) != len(accepted):
            raise ValueError('Review named an invalid objective')
        payload = {'work': asdict(work), 'main': main, 'accepted': sorted(accepted), 'reason': reason}
        key = 'verdict:' + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        prior = conn.execute('SELECT kind,payload FROM work_events WHERE scope=? AND event_key=?',
                             (work.scope_id,key)).fetchone()
        if prior and prior[0] == 'verdict' and json.loads(prior[1]) == {'version':1, 'payload':payload}:
            return
        ids = {r[0] for r in conn.execute("""SELECT m.item FROM work_members m JOIN items i ON i.id=m.item
                WHERE m.work=? AND i.status='open'""", (work.work_id,))}
        if not ids:
            raise StaleWork('All objectives were already accepted')
        if not ids.issuperset(accepted):
            raise ValueError('Review named an invalid objective')
        for item in accepted:
            conn.execute('INSERT OR IGNORE INTO work_acceptances VALUES(?,?,?,?,?,?,?,?)',
                         (work.work_id, item, ref.result_revision, work.contract_revision, work.attempt,
                          work.owner_generation, main, reason))
            conn.execute("UPDATE items SET status='done',selected=0,dismissed=1 WHERE id=? AND status='open'", (item,))
        if not conn.execute("""SELECT 1 FROM work_members m JOIN items i ON i.id=m.item
                              WHERE m.work=? AND i.status='open'""", (work.work_id,)).fetchone():
            conn.execute("UPDATE dispatches SET state='accepted' WHERE ticket=?", (work.work_id,))
        conn.execute('UPDATE work_jobs SET reviewed_revision=? WHERE work=?',(ref.result_revision,work.work_id))
        release_reviewed_work(conn, work.work_id)
        emit(conn, work.scope_id, 'verdict', payload, event_key=key)


def install_handoff_schema(conn):
    """Preserve physical origins across any number of verified Main transfers."""
    conn.execute("CREATE TABLE handoff_candidates(transfer TEXT PRIMARY KEY, binding TEXT NOT NULL)")
    conn.execute("""CREATE TABLE handoff_turns(marker TEXT PRIMARY KEY, transfer TEXT NOT NULL,
        actor TEXT NOT NULL, seq INTEGER NOT NULL, verb TEXT NOT NULL, detail TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE handoff_packets(transfer TEXT PRIMARY KEY, pin TEXT NOT NULL,
        target_kind TEXT NOT NULL,target_account TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE handoff_recoveries(transfer TEXT, token TEXT, seq INTEGER, gaps TEXT,
        PRIMARY KEY(transfer,token))""")
    conn.execute("CREATE TABLE handoff_sources(transfer TEXT PRIMARY KEY,binding TEXT NOT NULL)")
    conn.execute("""CREATE TABLE main_handoffs(transfer TEXT PRIMARY KEY, successor TEXT NOT NULL,
        accepted_seq INTEGER, release_seq INTEGER, recovery TEXT, transferred_at TEXT, checked INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE VIEW scope_sessions AS SELECT scope,origin AS session FROM work_scopes
        UNION SELECT scope,owner FROM work_scopes UNION SELECT scope,owner FROM work_transfers""")
    # Keep the LU08 observation format while including intermediate physical owners.
    for (sql,) in conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' "
                               "AND (name LIKE 'checkpoint_item_%' OR name LIKE 'checkpoint_date_%' "
                               "OR name LIKE 'checkpoint_closure_%')").fetchall():
        name = sql.split()[2]
        sql = sql.replace('FROM work_scopes s JOIN work_transfers','FROM scope_sessions s JOIN work_transfers')
        for row in ('NEW','OLD'):
            sql = sql.replace(f's.origin={row}.session OR s.owner={row}.session', f's.session={row}.session')
        sql = sql.replace('JOIN work_scopes s ON i.session IN (s.origin,s.owner)',
                          'JOIN scope_sessions s ON i.session=s.session')
        conn.execute('DROP TRIGGER '+name)
        conn.execute(sql)
    conn.execute("""CREATE VIEW completed_main_transfers AS SELECT t.scope,t.generation FROM work_transfers t
        JOIN main_handoffs h ON h.transfer=t.transfer JOIN work_events e ON e.seq=t.end_seq AND e.kind='owner'
        WHERE h.accepted_seq IS NOT NULL AND h.successor=json_extract(e.payload,'$.payload.owner')""")
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='reviewable_work'").fetchone()[0]
    conn.execute('DROP VIEW reviewable_work')
    generation="json_extract(r.request,'$.value.owner_generation')"
    conn.execute(sql.replace("s.generation="+generation,
        f"(s.generation-{generation}=(SELECT count(*) FROM completed_main_transfers t WHERE t.scope=s.scope "
        f"AND t.generation>={generation} AND t.generation<s.generation))"))
    for table in ('items', 'cursors', 'processed', 'item_creation', 'dispatches', 'dispatch_reviews'):
        for action in ('insert','update','delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table)
    from . import notifications
    notifications.setup(conn)
    conn.execute("""CREATE TRIGGER checkpoint_notice_changed AFTER UPDATE OF delivery,curation ON dispatch_notifications
        WHEN OLD.delivery IS NOT NEW.delivery OR OLD.curation IS NOT NEW.curation
        BEGIN INSERT INTO work_events(scope,kind,payload,event_key)
        SELECT NEW.scope,'notice',json_object('version',1,'payload',json_object('event',NEW.event,
        'delivery',NEW.delivery,'curation',NEW.curation,'owner',NEW.owner,'generation',NEW.generation)),
        lower(hex(randomblob(16))) FROM work_transfers t WHERE t.scope=NEW.scope AND t.end_seq IS NULL; END""")
    conn.execute('UPDATE work_schema SET min_reader=5,min_writer=5')


def install_worker_handoff_schema(conn):
    conn.execute("""CREATE TABLE worker_passages(ref TEXT PRIMARY KEY, work TEXT NOT NULL,
        launch_id TEXT UNIQUE NOT NULL, old_receipt TEXT NOT NULL, source TEXT NOT NULL,
        journal TEXT NOT NULL, candidate TEXT UNIQUE, frozen INTEGER NOT NULL DEFAULT 0, activated TEXT)""")
    conn.execute('CREATE INDEX passages_by_work ON worker_passages(work,old_receipt)')
    conn.execute("""CREATE TABLE worker_late_reports(ref TEXT NOT NULL, actor TEXT NOT NULL,
        previous INTEGER, kind TEXT NOT NULL, result TEXT NOT NULL)""")
    for table in ('items','cursors','processed','item_creation','dispatches','dispatch_reviews'):
        for action in ('insert','update','delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table)
    conn.execute('UPDATE work_schema SET min_reader=6,min_writer=6')


def install_worker_recovery_schema(conn):
    conn.execute("""CREATE TABLE worker_passage_cancellations(launch_id TEXT PRIMARY KEY,
        work TEXT NOT NULL,ref TEXT NOT NULL,source TEXT NOT NULL,journal TEXT NOT NULL,
        candidate TEXT,frozen INTEGER NOT NULL,main TEXT NOT NULL,current_ref TEXT NOT NULL,
        cancelled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    conn.execute("""CREATE INDEX worker_passage_attempt ON worker_passages
        (work,json_extract(ref,'$.value.attempt')) WHERE activated IS NULL""")
    for table in ('items','cursors','processed','item_creation','dispatches','dispatch_reviews'):
        for action in ('insert','update','delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn,table)
    conn.execute('UPDATE work_schema SET min_reader=7,min_writer=7')


def install_delivery_review_schema(conn):
    conn.execute("""CREATE TABLE delivery_reviews(token TEXT PRIMARY KEY, work TEXT NOT NULL,
        report TEXT NOT NULL)""")
    for table in ('items', 'cursors', 'processed', 'item_creation', 'dispatches', 'dispatch_reviews',
                  'work_acceptances', 'delivery_reviews'):
        for action in ('insert', 'update', 'delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table, delivery_review=True)
    conn.execute('UPDATE work_schema SET min_reader=8,min_writer=8')


def install_planning_schema(conn):
    conn.execute('''CREATE TABLE planning_drafts(draft TEXT NOT NULL, revision INTEGER NOT NULL,
        scope TEXT NOT NULL, request TEXT NOT NULL, inputs TEXT NOT NULL, state TEXT NOT NULL,
        actor TEXT, result TEXT, PRIMARY KEY(draft,revision))''')
    conn.execute('''CREATE TABLE proposal_publications(draft TEXT, revision INTEGER, phase TEXT NOT NULL,
        generation INTEGER NOT NULL, nonce TEXT NOT NULL, PRIMARY KEY(draft,revision))''')
    for table in ('items','cursors','processed','item_creation','dispatches','dispatch_reviews',
                  'work_acceptances','delivery_reviews','planning_drafts','proposal_publications',
                  'dispatch_notifications','work_events','work_scopes'):
        for action in ('insert','update','delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table, planning=True)
    conn.execute('UPDATE work_schema SET min_reader=9,min_writer=9')


def install_ticket_schema(conn):
    conn.execute('''CREATE TABLE ticket_publications(draft TEXT PRIMARY KEY, revision INTEGER NOT NULL,
        scope TEXT NOT NULL, main TEXT NOT NULL, generation INTEGER NOT NULL, graph_sha256 TEXT NOT NULL)''')
    conn.execute('CREATE INDEX ticket_publication_scope ON ticket_publications(scope)')
    conn.execute('''CREATE TABLE published_tickets(work TEXT PRIMARY KEY, draft TEXT NOT NULL,
        ticket TEXT NOT NULL, position INTEGER NOT NULL, UNIQUE(draft,ticket), UNIQUE(draft,position))''')
    conn.execute('''CREATE TABLE ticket_blockers(work TEXT NOT NULL, blocker TEXT NOT NULL,
        PRIMARY KEY(work,blocker))''')
    for table in ('items','cursors','processed','item_creation','dispatches','dispatch_reviews',
                  'work_acceptances','delivery_reviews','planning_drafts','proposal_publications',
                  'dispatch_notifications','work_events','work_scopes','work_jobs','work_members',
                  'work_contracts','ticket_publications','published_tickets','ticket_blockers'):
        for action in ('insert','update','delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table, tickets=True)
    conn.execute('UPDATE work_schema SET min_reader=10,min_writer=10')


def install_orchestration_schema(conn):
    conn.execute('''CREATE TABLE dispatch_requests(work TEXT PRIMARY KEY, snapshot TEXT NOT NULL,
        approval TEXT)''')
    conn.execute('''CREATE TABLE graph_dispatch_members(dispatch TEXT, item INTEGER, work TEXT,
        ref TEXT NOT NULL, PRIMARY KEY(dispatch,item))''')
    conn.execute('CREATE INDEX graph_dispatch_objective ON graph_dispatch_members(work)')
    conn.execute('CREATE TABLE dispatch_item_versions(item INTEGER PRIMARY KEY, version INTEGER NOT NULL)')
    for action, fields, condition, row in (
            ('insert','','','NEW'), ('delete','','','OLD'),
            ('update','OF text,status,dismissed','WHEN NEW.text IS NOT OLD.text OR NEW.status IS NOT OLD.status '
             'OR NEW.dismissed IS NOT OLD.dismissed','NEW')):
        conn.execute(f'''CREATE TRIGGER observe_dispatch_item_{action} AFTER {action} {fields} ON items {condition}
            BEGIN INSERT INTO dispatch_item_versions VALUES({row}.id,1)
            ON CONFLICT(item) DO UPDATE SET version=version+1; END''')
    for table in ('items','cursors','processed','item_creation','dispatches','dispatch_reviews',
                  'work_acceptances','delivery_reviews','planning_drafts','proposal_publications',
                  'dispatch_notifications','work_events','work_scopes','work_jobs','work_members',
                  'work_contracts','ticket_publications','published_tickets','ticket_blockers',
                  'dispatch_requests','graph_dispatch_members','dispatch_item_versions','worker_late_reports'):
        for action in ('insert','update','delete'):
            conn.execute(f'DROP TRIGGER IF EXISTS writer_v2_{table}_{action}')
        fence(conn, table, orchestration=True)
    conn.execute('UPDATE work_schema SET min_reader=11,min_writer=11')


def validate_ticket_graph(tickets, material):
    if not isinstance(tickets, tuple) or not tickets:
        raise InvalidGraph('Expected a nonempty ordered graph')
    required = {'id','outcome','criteria','spec','blockers'}
    selected = {item['id'] for item in material['items']}
    dependencies, mapped = {}, set()

    def is_text(value):
        return isinstance(value,str) and value.isprintable() and bool(value) and value == value.strip()

    for ticket in tickets:
        if type(ticket) is not dict or not required <= ticket.keys() <= required | {'item'}:
            raise InvalidGraph('Ticket fields must be id, outcome, criteria, spec, blockers and optional item')
        ident, blockers, criteria = ticket['id'], ticket['blockers'], ticket['criteria']
        if not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',ident) or ident in dependencies:
            raise InvalidGraph('Invalid or duplicate ticket ID')
        if ticket['spec'] != material['target'] or not is_text(ticket['outcome']):
            raise InvalidGraph('Each ticket must cite the approved spec and an observable outcome')
        if not isinstance(criteria,list) or not criteria or not all(map(is_text,criteria)):
            raise InvalidGraph('Each ticket requires nonempty acceptance criteria')
        if (not isinstance(blockers,list) or not all(isinstance(blocker,str) for blocker in blockers)
                or len(set(blockers)) != len(blockers)):
            raise InvalidGraph('Blockers must be distinct ticket IDs')
        dependencies[ident] = set(blockers)
        if 'item' in ticket:
            item = ticket['item']
            if type(item) is not int or item not in selected or item in mapped:
                raise InvalidGraph('Historical items must be explicitly selected in this conversation and mapped once')
            mapped.add(item)
    if any(blockers - dependencies.keys() for blockers in dependencies.values()):
        raise InvalidGraph('Unknown ticket blocker')
    try:
        TopologicalSorter(dependencies).prepare()
    except CycleError as exc:
        raise InvalidGraph('Cyclic ticket dependencies') from exc


def publish_tickets(conn, draft: 'DraftRef', tickets: tuple[dict, ...], *,
                    approval_revision: int, main: str) -> tuple[WorkRef, ...]:
    from . import actions, methods

    if type(approval_revision) is not int or approval_revision != draft.revision or draft.action != 'to-tickets':
        raise StaleWork('Approval does not match this ticket graph revision')
    with transaction(conn):
        scope = conn.execute('SELECT owner,generation FROM work_scopes WHERE scope=?',
                             (draft.scope_id,)).fetchone()
        if not scope or tuple(scope) != (main,draft.owner_generation):
            raise StaleWork('Approval owner changed')
        require_assignment(conn,main=main,generation=draft.owner_generation)
        row = actions.row_for(conn,draft)
        if row['state'] != 'ready':
            raise StaleWork('Ticket graph is not ready for publication')
        material = json.loads(row['inputs'])
        approved = actions.ticket_result(row['result'])
        validate_ticket_graph(approved,material)
        validate_ticket_graph(tickets,material)
        if approved != tickets:
            raise StaleWork('Approval does not match the presented ticket graph')
        root = Path(conn.execute('PRAGMA database_list').fetchone()[2]).parent
        methods.packet_for_pin(root,draft.pin)
        actions.check_inputs(conn,draft.scope_id,material)
        graph_hash = actions.digest(actions.encoded(approved))
        key = (draft.draft_id,draft.revision,draft.scope_id,main,draft.owner_generation,graph_hash)
        publication = conn.execute('SELECT * FROM ticket_publications WHERE draft=?',(draft.draft_id,)).fetchone()
        if publication:
            if tuple(publication) != key:
                raise StaleWork('Ticket graph was published under a different approval')
            return tuple(current_ref(conn,work) for (work,) in conn.execute(
                'SELECT work FROM published_tickets WHERE draft=? ORDER BY position',(draft.draft_id,)))
        mapped_text = {item['id']:item['text'] for item in material['items']}
        for ticket in approved:
            if 'item' in ticket and conn.execute('''SELECT 1 FROM work_members
                    WHERE item=? AND current=1 UNION ALL SELECT 1 FROM work_acceptances WHERE item=?''',
                    (ticket['item'],ticket['item'])).fetchone():
                raise InvalidGraph('A mapped item already has a work contract')
        conn.execute('INSERT INTO ticket_publications VALUES(?,?,?,?,?,?)',key)
        refs = {}
        for position,ticket in enumerate(approved):
            ident, outcome = ticket['id'], ticket['outcome']
            work = uuid.uuid4().hex
            if 'item' in ticket:
                item = ticket['item']
                text = mapped_text[item]
            else:
                text = f'{ident} · {outcome}'
                cursor = conn.execute("INSERT INTO items(session,origin,source,text) VALUES(?,'ticket',?,?)",
                                      (main,work,text))
                if cursor.rowcount != 1:
                    raise StaleWork('Unable to create a unique ticket item')
                item = cursor.lastrowid
            assign(conn,main,work,[(item,text)])
            brief = '\n'.join([f'Spec: {ticket["spec"]}',outcome,*(f'- {c}' for c in ticket['criteria'])])
            conn.execute('INSERT INTO work_contracts(work,revision,brief,objectives) VALUES(?,1,?,?)',
                         (work,brief,actions.encoded([(item,text)])))
            conn.execute('INSERT INTO published_tickets VALUES(?,?,?,?)',(work,draft.draft_id,ident,position))
            refs[ident] = current_ref(conn,work)
        conn.executemany('INSERT INTO ticket_blockers VALUES(?,?)',
                         ((refs[ticket['id']].work_id,refs[blocker].work_id)
                          for ticket in approved for blocker in ticket['blockers']))
        # An external editor does not participate in the SQLite writer lock.
        actions.check_inputs(conn,draft.scope_id,material)
        return tuple(refs.values())


def frontier(conn, scope: str, *, dispatch=None) -> tuple[WorkRef, ...]:
    # Walk back from the current Main through finalized LU09 cutovers. A gap
    # stops the walk so an earlier generation cannot borrow partial authority.
    return tuple(WorkRef(*row) for row in conn.execute('''
        WITH RECURSIVE main_history(scope,generation,main) AS (
          SELECT scope,generation,owner FROM work_scopes WHERE scope=?1
          UNION
          SELECT t.scope,t.generation,t.owner FROM main_history current
          JOIN work_transfers t ON t.scope=current.scope AND t.generation=current.generation-1
          JOIN main_handoffs h ON h.transfer=t.transfer AND h.successor=current.main
          JOIN work_events e ON e.seq=t.end_seq AND e.scope=t.scope AND e.kind='owner'
            AND e.event_key='owner:'||t.transfer
          WHERE h.checked=1 AND h.accepted_seq IS NOT NULL
            AND json_extract(e.payload,'$.payload.previous_owner')=t.owner
            AND json_extract(e.payload,'$.payload.owner')=current.main
            AND json_extract(e.payload,'$.payload.generation')=current.generation
        )
        SELECT j.work,j.item,j.scope,s.generation,j.contract,j.attempt,j.revision
        FROM ticket_publications p JOIN published_tickets t ON t.draft=p.draft
        JOIN work_jobs j ON j.work=t.work AND j.scope=p.scope
        JOIN work_scopes s ON s.scope=j.scope
        JOIN work_members m ON m.work=j.work AND m.item=j.item
        JOIN items i ON i.id=m.item AND i.text=m.objective
        JOIN work_members active ON active.item=i.id AND active.current=1 AND active.objective=m.objective
        LEFT JOIN dispatches d ON d.ticket=active.work
        LEFT JOIN work_jobs execution ON execution.work=d.ticket
        LEFT JOIN graph_dispatch_members link ON link.dispatch=active.work AND link.work=j.work AND link.item=i.id
        WHERE p.scope=?1 AND i.status='open' AND i.dismissed=0
          AND (active.work=j.work OR link.work IS NOT NULL)
          AND ((d.ticket IS NULL AND j.contract=1 AND j.actor IS NULL AND j.revision IS NULL)
               OR (link.work IS NOT NULL AND d.ticket=?2
                   AND d.state IN ('review','question','launch','running') AND execution.actor IS NULL)
               OR (link.work IS NOT NULL AND (d.state='retryable' OR
                   (d.state IN ('failed','stopped') AND (execution.assigned IS NULL OR execution.exited=1)))))
          AND NOT EXISTS (
            SELECT 1 FROM ticket_blockers e WHERE e.work=j.work AND NOT EXISTS (
              SELECT 1 FROM work_jobs b JOIN work_members bm ON bm.work=b.work AND bm.item=b.item
              JOIN items bi ON bi.id=bm.item AND bi.text=bm.objective
              JOIN work_members current ON current.item=b.item AND current.current=1 AND current.objective=bm.objective
              JOIN work_jobs delivery ON delivery.work=current.work AND delivery.scope=b.scope
              LEFT JOIN graph_dispatch_members carried ON carried.dispatch=delivery.work
                AND carried.work=b.work AND carried.item=b.item
              JOIN work_results r ON r.work=delivery.work AND r.kind='done'
              JOIN work_acceptances a ON a.work=delivery.work AND a.item=b.item AND a.revision=r.revision
              JOIN main_history mh ON mh.scope=b.scope AND mh.generation=a.generation AND mh.main=a.main
              WHERE b.work=e.blocker AND b.scope=j.scope AND bi.status='done'
                AND EXISTS(SELECT 1 FROM work_events v, json_each(v.payload,'$.payload.accepted') accepted
                    WHERE v.scope=b.scope AND v.kind='verdict' AND json_extract(v.payload,'$.version')=1
                      AND json_extract(v.payload,'$.payload.work.work_id')=delivery.work
                      AND json_extract(v.payload,'$.payload.work.contract_revision')=a.contract
                      AND json_extract(v.payload,'$.payload.work.attempt')=a.attempt
                      AND json_extract(v.payload,'$.payload.work.result_revision')=a.revision
                      AND json_extract(v.payload,'$.payload.work.owner_generation')=a.generation
                      AND json_extract(v.payload,'$.payload.main')=a.main
                      AND json_extract(v.payload,'$.payload.reason')=a.reason AND accepted.value=a.item)
                AND ((delivery.work=b.work AND a.contract=delivery.contract AND a.attempt=delivery.attempt
                      AND a.revision=delivery.revision) OR (carried.work IS NOT NULL AND delivery.work!=b.work
                     AND json_extract(carried.ref,'$.value.contract_revision')=b.contract
                     AND json_extract(carried.ref,'$.value.attempt')=b.attempt
                     AND json_extract(carried.ref,'$.value.result_revision') IS b.revision
                     AND json_extract(r.request,'$.value.work_id')=delivery.work
                     AND json_extract(r.request,'$.value.contract_revision')=a.contract
                     AND json_extract(r.request,'$.value.attempt')=a.attempt
                     AND json_extract(r.request,'$.value.result_revision')=r.revision
                     AND EXISTS(SELECT 1 FROM dispatch_requests req, json_each(req.snapshot,'$.graph') g
                         JOIN work_contracts c ON c.work=b.work AND c.revision=1
                         WHERE req.work=delivery.work AND json_extract(req.snapshot,'$.version')=1
                            AND json_extract(g.value,'$.work')=b.work AND json_extract(g.value,'$.brief') IS c.brief
                            AND json_extract(g.value,'$.objectives') IS c.objectives
                            AND json_extract(g.value,'$.contract_pin') IS c.method_pin)))))
        ORDER BY p.rowid,t.position''',(scope,dispatch)))


def pending_worker_passages(conn, ref):
    return conn.execute("""SELECT * FROM worker_passages WHERE work=?
        AND json_extract(ref,'$.value.attempt')=? AND activated IS NULL ORDER BY rowid""",
        (ref.work_id,ref.attempt)).fetchall()


def require_worker_unfrozen(conn, ref):
    if conn.execute("""SELECT 1 FROM worker_passages WHERE work=? AND json_extract(ref,'$.value.attempt')=?
                    AND activated IS NULL AND frozen=1""",(ref.work_id,ref.attempt)).fetchone():
        raise AssignmentFrozen('Ticket suspended at its worker checkpoint')


def pending_handoff(conn, scope):
    return conn.execute("""SELECT 1 FROM main_handoffs h JOIN work_transfers t ON t.transfer=h.transfer
        JOIN work_scopes s ON s.scope=t.scope AND s.owner=h.successor AND s.generation=t.generation+1
        WHERE t.scope=? AND t.end_seq IS NOT NULL AND h.checked=0""", (scope,)).fetchone()


def scope_filter(column='items.session'):
    """Read one's own physical rows, plus all predecessor rows for the current owner."""
    return (f'{column} IN (SELECT ? UNION SELECT m.session FROM scope_sessions m '
            'JOIN work_scopes s ON s.scope=m.scope WHERE s.owner=?)')


def worker_passage_material(conn, scope):
    def collect(sql):
        cursor = conn.execute(sql,(scope,))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names,row)) for row in cursor]
    return dict(
        worker_passages=collect("""SELECT p.ref,p.work,p.launch_id,p.source,p.journal,p.candidate,p.frozen,p.activated
            FROM worker_passages p JOIN work_jobs j ON j.work=p.work WHERE j.scope=? ORDER BY p.rowid"""),
        worker_cancellations=collect("""SELECT c.* FROM worker_passage_cancellations c
            JOIN work_jobs j ON j.work=c.work WHERE j.scope=? ORDER BY c.rowid"""),
        worker_late_reports=collect("""SELECT l.* FROM worker_late_reports l JOIN work_jobs j
            ON j.work=json_extract(l.ref,'$.value.work_id') WHERE j.scope=? ORDER BY l.rowid"""))


def operation_data(conn, cp):
    def rows(sql):
        cursor = conn.execute(sql,(cp.scope_id,))
        return [dict(zip((c[0] for c in cursor.description),row)) for row in cursor]
    proposals = rows('SELECT * FROM planning_drafts WHERE scope=? ORDER BY draft,revision')
    planning = dict(proposals=proposals,publications=rows('''SELECT p.* FROM proposal_publications p
        JOIN planning_drafts d USING(draft,revision) WHERE d.scope=? ORDER BY draft,revision''')) if proposals else {}
    if proposals:
        recoveries = []
        retentions = []
        for kind, raw in conn.execute("""SELECT kind,payload FROM work_events WHERE scope=?
                AND kind IN ('publication_retained','publication_recovered') ORDER BY seq""", (cp.scope_id,)):
            event = json.loads(raw)
            if event['version'] != 1:
                raise ValueError('Unsupported work event')
            receipt = event['payload']
            receipt.setdefault('actor', None)
            if kind == 'publication_retained':
                receipt.setdefault('generation', None)
                retentions.append(receipt)
            else:
                recoveries.append(receipt)
        if recoveries:
            planning['publication_recoveries'] = recoveries
        if retentions:
            decided = {(r['draft'], r['revision']) for r in recoveries}
            for capture in retentions:
                capture['pending_decision'] = (capture['draft'], capture['revision']) not in decided
            planning['publication_retentions'] = retentions
        ticket_publications = rows('SELECT * FROM ticket_publications WHERE scope=? ORDER BY rowid')
        if ticket_publications:
            planning.update(ticket_publications=ticket_publications,
                published_tickets=rows('''SELECT t.* FROM published_tickets t
                    JOIN ticket_publications p USING(draft) WHERE p.scope=? ORDER BY p.rowid,t.position'''),
                ticket_blockers=rows('''SELECT b.* FROM ticket_blockers b JOIN published_tickets t ON t.work=b.work
                    JOIN ticket_publications p USING(draft) WHERE p.scope=? ORDER BY p.rowid,t.position,b.blocker'''))
    executions = rows('''SELECT s.work FROM dispatch_requests s JOIN work_jobs j ON j.work=s.work
        WHERE j.scope=? ORDER BY s.rowid''')
    if executions:
        planning['dispatch_requests'] = [dispatch_lineage(conn,entry['work']) for entry in executions]
    return dict(
        **worker_passage_material(conn,cp.scope_id),**planning,
        changes=changes_since(conn,cp),
        items=rows("""SELECT i.*,d.created_at,c.reason,c.evidence FROM items i JOIN scope_sessions m
            ON m.session=i.session LEFT JOIN item_creation d ON d.item=i.id LEFT JOIN item_closures c
            ON c.item=i.id WHERE m.scope=? ORDER BY i.id"""),
        jobs=rows("""SELECT c.*,d.brief,d.model,d.effort,d.plan,d.pane,d.tab,d.binding AS launch_profile,
            j.actor,j.identity AS producer FROM checkpoint_jobs c JOIN dispatches d ON d.ticket=c.work
            JOIN work_jobs j ON j.work=c.work WHERE c.scope=? ORDER BY position"""),
        contracts=rows("""SELECT c.* FROM work_contracts c JOIN work_jobs j ON j.work=c.work
            WHERE j.scope=? ORDER BY c.work,c.revision"""),
        results=rows("""SELECT r.* FROM work_results r JOIN work_jobs j ON j.work=r.work
            WHERE j.scope=? ORDER BY r.work,r.revision"""),
        verdicts=rows("""SELECT e.payload FROM work_events e WHERE e.scope=? AND e.kind='verdict' ORDER BY e.seq"""),
        notices=rows("""SELECT event,work,owner,generation,delivery,receipt,curation FROM dispatch_notifications
            WHERE scope=? ORDER BY event"""))


def dispatch_lineage(conn, work, *, for_worker=False):
    from . import dispatch

    snapshot, approval = dispatch.prepared_request(conn,work)
    if not snapshot or (for_worker and not snapshot['graph'] and len(snapshot['items']) == 1):
        return None
    links = [dict(row) for row in conn.execute('''SELECT item,work,ref FROM graph_dispatch_members
        WHERE dispatch=? ORDER BY item''',(work,))]
    proofs = [dict(row) for row in conn.execute('''SELECT a.*,r.request FROM work_acceptances a
        JOIN work_results r ON r.work=a.work AND r.revision=a.revision
        WHERE a.work=? ORDER BY a.item,a.revision''',(work,))]
    context = {key:value for key,value in snapshot.items() if key != 'receipt'}
    return dict(snapshot=context,approval=approval,links=links,acceptances=proofs)


def retain_late_report(conn, ref, actor, previous, kind, result):
    args = (ref,actor,previous,kind,result)
    conn.execute('''INSERT INTO worker_late_reports SELECT ?,?,?,?,? WHERE NOT EXISTS (
        SELECT 1 FROM worker_late_reports WHERE ref=? AND actor=? AND previous IS ? AND kind=? AND result=?)''',
        args+args)


def material_digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def presented_seq(conn, cp):
    checkpoint_end(conn, cp)
    return conn.execute('SELECT max(seq) FROM work_events WHERE scope=?', (cp.scope_id,)).fetchone()[0]


def register_candidate(conn, cp, binding):
    successor=binding.key
    with transaction(conn):
        if active_checkpoint(conn, cp.owner) != cp or successor == cp.owner:
            raise StaleWork('Inactive checkpoint or invalid successor')
        if conn.execute('SELECT 1 FROM scope_sessions WHERE session=? UNION ALL SELECT 1 FROM items WHERE session=?',
                        (successor,successor)).fetchone():
            raise StaleWork('Candidate already owns an operation')
        conn.execute('INSERT OR IGNORE INTO main_handoffs(transfer,successor) VALUES(?,?)',
                     (cp.transfer_id, successor))
        row = conn.execute('SELECT successor FROM main_handoffs WHERE transfer=?',(cp.transfer_id,)).fetchone()
        if row[0] != successor:
            raise StaleWork('Candidate changed')
        conn.execute('INSERT OR IGNORE INTO handoff_candidates VALUES(?,?)',
                     (cp.transfer_id,json.dumps(asdict(binding),sort_keys=True)))
        check_candidate(conn,cp,binding)


def check_candidate(conn, cp, binding):
    saved=conn.execute('SELECT binding FROM handoff_candidates WHERE transfer=?',(cp.transfer_id,)).fetchone()
    if not saved or json.loads(saved[0])!=asdict(binding):
        raise StaleWork('Recorded candidate account, process or conversation changed')


def acknowledge(conn, cp, successor, seq, *, actor, step, authorization=None):
    """Controller records a transcript-verified act for the presented revision."""
    if step not in ('release','accept') or actor != (cp.owner if step=='release' else successor):
        raise StaleWork('Wrong handoff participant')
    with transaction(conn):
        if active_checkpoint(conn,cp.owner) != cp or presented_seq(conn,cp) != seq:
            raise StaleWork('Material changes require a new synthesis')
        require_turn(conn,cp,successor,seq,'SYNTHESIS')
        require_turn(conn,cp,actor,seq,step.upper())
        if authorization and not conn.execute('SELECT 1 FROM handoff_recoveries WHERE transfer=? AND token=?',
                                              (cp.transfer_id,authorization)).fetchone():
            raise StaleWork('Missing explicit recovery authorization')
        column = 'release_seq' if step=='release' else 'accepted_seq'
        if not conn.execute(f'UPDATE main_handoffs SET {column}=?,recovery=? WHERE transfer=? AND successor=?',
                            (seq,authorization,cp.transfer_id,successor)).rowcount:
            raise StaleWork('Unknown candidate')


def transfer(conn, checkpoint: Checkpoint, *, successor: str, accepted_seq: int,
             recovery_authorization: str | None) -> OwnerRef:
    from .notifications import retarget_pending
    cp = checkpoint
    with transaction(conn):
        row = conn.execute('SELECT accepted_seq,release_seq,recovery FROM main_handoffs '
                           'WHERE transfer=? AND successor=?', (cp.transfer_id,successor)).fetchone()
        if (not row or row[0] != accepted_seq or presented_seq(conn,cp) != accepted_seq
                or active_checkpoint(conn,cp.owner) != cp or row[2] != recovery_authorization
                or (row[1] != accepted_seq and not recovery_authorization)):
            raise StaleWork('Handoff requires current acceptance and release or recovery authorization')
        if recovery_authorization:
            if not conn.execute('SELECT 1 FROM handoff_recoveries WHERE transfer=? AND token=? AND seq BETWEEN ? AND ?',
                                (cp.transfer_id,recovery_authorization,cp.event_seq,accepted_seq)).fetchone():
                raise StaleWork('Missing explicit recovery authorization')
        elif not conn.execute("""SELECT 1 FROM handoff_turns WHERE transfer=? AND actor=? AND verb='NOTE'
                               AND seq BETWEEN ? AND ?""",(cp.transfer_id,cp.owner,cp.event_seq,accepted_seq)).fetchone():
            raise StaleWork('Missing verified handoff receipt: NOTE')
        generation = cp.owner_generation + 1
        conn.execute('UPDATE main_handoffs SET transferred_at=CURRENT_TIMESTAMP WHERE transfer=?',(cp.transfer_id,))
        conn.execute('UPDATE work_scopes SET owner=?,generation=? WHERE scope=? AND owner=? AND generation=?',
                     (successor,generation,cp.scope_id,cp.owner,cp.owner_generation))
        # Keep the launch binding and immutable request. Prepared work needs a fresh approval.
        conn.execute('UPDATE dispatches SET parent=? WHERE ticket IN (SELECT work FROM work_jobs WHERE scope=?)',
                     (successor,cp.scope_id))
        conn.execute("""UPDATE dispatches SET state='stopped' WHERE ticket IN (SELECT work FROM work_jobs WHERE scope=?)
            AND (state IN ('review','question','launch') OR (state='running' AND EXISTS(
            SELECT 1 FROM work_jobs j WHERE j.work=ticket AND j.actor IS NULL)))""",(cp.scope_id,))
        retarget_pending(conn,cp.scope_id,owner_generation=generation)
        return OwnerRef(cp.scope_id,successor,generation,checkpoint_end(conn,cp))


def producer_ref(conn, ref, actor):
    current = current_ref(conn,ref.work_id)
    if current.attempt != ref.attempt:
        raise StaleWork('Worker attempt changed')
    assigned = conn.execute('SELECT assigned,actor FROM work_jobs WHERE work=?', (ref.work_id,)).fetchone()
    if not assigned or not assigned[0] or not actor or assigned[1] != actor:
        raise ValueError(tr('Unverified dispatch worker'))
    original = decode_work(assigned[0])
    if (ref.owner_generation not in (original.owner_generation,current.owner_generation)
            or replace(original,result_revision=ref.result_revision,owner_generation=ref.owner_generation) != ref):
        raise StaleWork('Producer assignment changed')
    if current.owner_generation != original.owner_generation:
        count = conn.execute("""SELECT count(*) FROM completed_main_transfers
            WHERE scope=? AND generation>=? AND generation<?""",
            (ref.scope_id,original.owner_generation,current.owner_generation)).fetchone()[0]
        if count != current.owner_generation-original.owner_generation:
            raise StaleWork('Missing handoff provenance for producer')
    ref = replace(ref,owner_generation=current.owner_generation)
    check_ref(conn,ref)
    return ref


def evidence_bindings(conn, binding):
    from .runtime import Binding, resolve_history
    for (data,) in conn.execute("""SELECT b.binding FROM handoff_sources b
            JOIN work_transfers t ON t.transfer=b.transfer JOIN work_scopes s ON s.scope=t.scope
            JOIN work_events e ON e.seq=t.end_seq AND e.kind='owner'
            WHERE s.owner=? ORDER BY t.generation""", (binding.key,)):
        previous = Binding(**json.loads(data))
        if Path(previous.history).is_file():
            if resolve_history(previous.kind,previous.account,previous.session)!=Path(previous.history):
                raise StaleWork('Historical conversation transcript changed')
            yield previous
    yield binding


def require_turn(conn, cp, actor, seq, verb):
    if not conn.execute("""SELECT 1 FROM handoff_turns WHERE transfer=? AND actor=? AND seq=? AND verb=?""",
                        (cp.transfer_id,actor,seq,verb)).fetchone():
        raise StaleWork('Missing verified handoff receipt: '+verb)


def recovery_receipts(conn, cp, successor, seq, recovery, material_hash, verbs):
    rows=conn.execute("""SELECT verb FROM handoff_turns WHERE transfer=? AND actor=? AND seq=?
        AND verb IN ('RECOVERY_SYNTHESIS','RECOVERY_ACCEPT','RECOVERY_CHECK')
        AND json_extract(detail,'$.authorization')=? AND json_extract(detail,'$.material')=?""",
        (cp.transfer_id,successor,seq,recovery,material_hash))
    found={row[0] for row in rows}
    return all('RECOVERY_'+verb in found for verb in verbs)


def finish_handoff(conn, cp, successor, recovery):
    with transaction(conn):
        cutover=checkpoint_end(conn,cp)
        if not cutover or not pending_handoff(conn,cp.scope_id):
            row=conn.execute('SELECT checked FROM main_handoffs WHERE transfer=? AND successor=?',
                             (cp.transfer_id,successor)).fetchone()
            if row and row[0]:
                return
            raise StaleWork('Handoff has not transferred')
        post_auth=conn.execute('SELECT token FROM handoff_recoveries WHERE transfer=? AND seq>=? ORDER BY rowid DESC LIMIT 1',
                               (cp.transfer_id,cutover)).fetchone()
        if post_auth:
            if recovery!=post_auth[0]:
                raise StaleWork('Missing post-transfer recovery authorization')
            if not recovery_receipts(conn,cp,successor,presented_seq(conn,cp),recovery,
                                     material_digest(operation_data(conn,cp)),('SYNTHESIS','ACCEPT','CHECK')):
                raise RecoveryMaterialChanged('Recovery requires synthesis, acceptance and check of current material')
        else:
            if not conn.execute("""SELECT 1 FROM handoff_turns WHERE transfer=? AND actor=? AND verb='CHECK'
                                   AND seq>=?""",(cp.transfer_id,successor,cutover)).fetchone():
                raise StaleWork('Missing verified successor final check')
            if recovery:
                if not conn.execute('SELECT 1 FROM handoff_recoveries WHERE transfer=? AND token=?',
                                    (cp.transfer_id,recovery)).fetchone():
                    raise StaleWork('Missing explicit recovery authorization')
            elif not conn.execute("""SELECT 1 FROM handoff_turns WHERE transfer=? AND actor=? AND verb='FINAL'
                                     AND seq>=?""",(cp.transfer_id,cp.owner,cutover)).fetchone():
                raise StaleWork('Missing verified outgoing final check')
        conn.execute('UPDATE main_handoffs SET checked=1 WHERE transfer=? AND successor=?',(cp.transfer_id,successor))
