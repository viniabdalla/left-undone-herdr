"""Hand off a Codex or Claude conversation to a verified successor in a new tab."""
import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from . import methods, runtime, work_state
from .app import atomic_json
from .exchange import capture_export_rows, export_snapshot
from .language import tr
from .projects import project_store
from .repository import project_root, session_project
from .runtime import Binding
from .work_state import operation_data


class ConfirmationRequired(RuntimeError):
    pass


def final_texts(history, offset):
    """Final assistant replies after offset, for Codex and Claude transcripts."""
    with Path(history).open('rb') as stream:
        yield from replies_after(stream, offset)


def replies_after(stream, offset):
    stream.seek(offset)
    for line in stream:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        payload = row.get('payload', {})
        if row.get('type') == 'event_msg' and payload.get('type') == 'task_complete':
            yield payload.get('last_agent_message') or ''
        elif row.get('type') == 'assistant' and not row.get('isSidechain'):
            message = row.get('message') or {}
            if message.get('stop_reason') == 'end_turn':
                yield ''.join(part.get('text','') for part in message.get('content') or []
                              if isinstance(part, dict) and part.get('type') == 'text')


def match_receipt(replies, marker):
    for reply in replies:
        for text in reply.splitlines():
            text = text.strip().strip('`*')
            if text.startswith(marker+' ') and text[len(marker):].strip():
                return text[len(marker):].strip()
    return ''


def receipt(history, offset, marker):
    return match_receipt(final_texts(history, offset), marker)


def transcript_anchor(stream, offset):
    stat = os.fstat(stream.fileno())
    if type(offset) is not int or not 0 <= offset <= stat.st_size:
        raise RuntimeError(tr('Invalid handoff transcript offset. Inspect the journal and cancel.'))
    stream.seek(0)
    digest = hashlib.sha256()
    remaining = offset
    while remaining:
        chunk = stream.read(min(remaining, 1024*1024))
        if not chunk:
            raise RuntimeError(tr('Invalid handoff transcript offset. Inspect the journal and cancel.'))
        digest.update(chunk)
        remaining -= len(chunk)
    return {'device':stat.st_dev, 'inode':stat.st_ino, 'prefix_sha256':digest.hexdigest()}


def find_skill(binding, project, word='handoff'):
    """Name of an installed skill about `word` for this agent, if any."""
    home = Path.home()
    if binding.kind == 'claude':
        roots = [Path(project)/'.claude/skills', Path(binding.account)/'skills', home/'.claude/skills']
    else:
        roots = [Path(project)/'.agents/skills', Path(project)/'.codex/skills', Path(binding.account)/'skills',
                 home/'.agents/skills', home/'.codex/skills']
    for root in roots:
        try:
            names = sorted(entry.name for entry in root.iterdir() if (entry/'SKILL.md').is_file())
        except OSError:
            continue
        for name in names:
            if word in name.lower():
                return name
    return None


def skill_hint(binding, project, word='handoff'):
    name = find_skill(binding, project, word)
    return f' Use the `{name}` skill.' if name else ''


def account_env(kind, account):
    """Herdr --env options and `env -u` names that keep the successor on the source account."""
    name, value = runtime.account_variable(kind, account)
    return ([], ['-u', name]) if value is None else (['--env', f'{name}={value}'], [])


def completed_init(history):
    """Require a completed native /init turn before delivering the handoff."""
    initializing = False
    with Path(history).open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                break
            row = json.loads(line)
            p = row.get('payload', {})
            if row.get('type') == 'event_msg':
                if p.get('type') == 'task_started':
                    initializing = False
                if p.get('type') == 'task_complete' and initializing and p.get('last_agent_message'):
                    return True
            if row.get('type') == 'response_item' and p.get('role') == 'user':
                if any(part.get('text', '').startswith('Generate a file named AGENTS.md')
                       for part in p.get('content', []) if isinstance(part, dict)):
                    initializing = True
    return False


def claude_init_done(history):
    """A /init command followed by a finished assistant reply in a Claude transcript."""
    started = False
    with Path(history).open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get('type') == 'user' and '<command-name>/init</command-name>' in json.dumps(row.get('message')):
                started = True
            elif (started and row.get('type') == 'assistant' and not row.get('isSidechain')
                  and (row.get('message') or {}).get('stop_reason') == 'end_turn'):
                return True
    return False


def status_session(screen):
    """The single session UUID shown by Codex /status, even when a narrow pane wraps it."""
    matches = []
    lines = screen.splitlines()
    for index, line in enumerate(lines):
        label = re.match(r'^[ \t]*Session:[ \t]*([a-f0-9-]*)[ \t]*$', line)
        if not label:
            continue
        value = label[1]
        # Narrow panes wrap the value onto indented lines holding only UUID characters.
        for more in lines[index+1:index+6]:
            if len(value) >= 36 or not re.fullmatch(r'[ \t]+[a-f0-9-]+[ \t]*', more):
                break
            value += more.strip()
        if re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', value):
            matches.append(value)
    return matches[-1] if len(set(matches)) == 1 else None


def read_screen(binding):
    return subprocess.run([os.environ.get('HERDR_BIN_PATH','herdr'), 'pane','read',
                           binding.pane,'--source','visible'], check=True, capture_output=True,
                          text=True, timeout=5).stdout


def same_terminal(binding, project):
    live = runtime.herdr('agent','get',binding.pane)['agent']
    info = runtime.herdr('pane','process-info','--pane',binding.pane)['process_info']
    proc = runtime.process_info(binding.pid)
    if (not proc or any(proc[k] != getattr(binding,k) for k in ('account','started','pane','kind'))
            or binding.pid not in [p['pid'] for p in info['foreground_processes']]
            or any(live.get(k) != v for k,v in [('pane_id',binding.pane),('terminal_id',binding.terminal),
                                                  ('workspace_id',binding.workspace),('agent',binding.kind)])
            or project_root(live.get('foreground_cwd') or '/') != Path(project)):
        raise RuntimeError('Agent terminal or worktree changed')
    return live


def wait(check, seconds, message):
    deadline = time.monotonic()+seconds
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise RuntimeError(message)
        time.sleep(.4)


def identified(binding, project, expected=None, previous=None):
    # /status comes from the interactive client itself. Herdr can retain the old
    # session UUID after /new. Never route the handoff using that stale value.
    live = same_terminal(binding, project)
    if live.get('agent_status') not in ('idle','done'):
        raise RuntimeError('Wait for the agent to finish in the linked pane')
    if binding.kind == 'claude':
        # Claude has no /status probe; Herdr's native hook reports the session.
        sid = (live.get('agent_session') or {}).get('value')
        if not sid or (live.get('agent_session') or {}).get('kind') != 'id':
            raise RuntimeError('Herdr has not identified the Claude session yet')
        if expected and sid != expected:
            raise RuntimeError(tr('Panel linked to a different conversation.'))
        if previous and sid == previous:
            return None
        return sid
    probe_at = 0

    def check():
        nonlocal probe_at
        now = time.monotonic()
        if now >= probe_at:
            live = same_terminal(binding, project)
            if live.get('agent_status') not in ('idle','done'):
                return None
            runtime.herdr('agent','prompt',binding.pane,'/status')
            probe_at = now + 4
            time.sleep(.3)
        sid = status_session(read_screen(binding))
        if expected and sid and sid != expected:
            raise RuntimeError(tr('Panel linked to a different conversation.'))
        if sid and sid != previous:
            same_terminal(binding, project)
            return sid
    return wait(check, 24, 'Could not verify the active Codex UUID via /status')


def journal(root, binding):
    return root/(binding.key+'.renewal.json')


STAGES = ('interrupted', 'confirm', 'preparing', 'allocating', 'launch', 'starting', 'initializing', 'prepared')


def journal_checkpoint(job, binding, *, stages=STAGES):
    if isinstance(job,dict) and job.get('version')==2:
        if job.get('stage') not in HANDOFF_STAGES or job.get('source') != asdict(binding):
            raise ValueError('Unsupported handoff journal or changed source binding')
        raw = job['checkpoint']
        if (raw.get('version'),raw.get('type')) != (1,'Checkpoint'):
            raise ValueError('Unsupported checkpoint')
        cp = work_state.Checkpoint(**raw['value'])
        if cp.owner != binding.key or job.get('active') != binding.session:
            raise work_state.StaleWork('Handoff owner changed')
        if 'binding' in job:
            new = Binding(**job['binding'])
            if ((new.kind,new.account,new.workspace)!=(job['target_kind'],job['target_account'],binding.workspace)
                    or new.pane==binding.pane or new.key==binding.key):
                raise ValueError('Unexpected successor pane')
        return cp
    if not isinstance(job, dict) or job.get('version') != 1 or job.get('stage') not in stages:
        raise RuntimeError(tr('Unsupported handoff journal. Original journal preserved.'))
    try:
        ref = job['checkpoint']
        if ref['version'] != 1 or ref['type'] != 'Checkpoint':
            raise ValueError
        cp = work_state.Checkpoint(**ref['value'])
    except (TypeError, KeyError, ValueError) as error:
        raise RuntimeError(tr('Unsupported handoff journal. Original journal preserved.')) from error
    if cp.owner != binding.key or job.get('active') != binding.session:
        raise work_state.StaleWork(tr('Reopen the panel in the linked conversation'))
    if job['stage'] not in ('interrupted','confirm','complete'):
        try:
            source = Binding(**job['source'])
        except (KeyError, TypeError) as error:
            raise ValueError(tr('Unsupported handoff journal. Original journal preserved.')) from error
        # History paths may be resolved anew. Process, account, pane and session must match.
        if replace(source, history=binding.history) != binding:
            raise work_state.StaleWork(tr('Reopen the panel in the linked conversation'))
    if job['stage'] in ('initializing','prepared'):
        try:
            candidate = Binding(**job['binding'])
        except (KeyError, TypeError) as error:
            raise ValueError(tr('Unsupported handoff journal. Original journal preserved.')) from error
        if (candidate.key == binding.key or candidate.pane == binding.pane or
                (candidate.kind,candidate.account,candidate.workspace) != (binding.kind,binding.account,binding.workspace) or
                (candidate.session,candidate.pane,candidate.terminal) !=
                (job.get('successor'),job.get('pane'),job.get('terminal'))):
            raise ValueError(tr('Unexpected successor pane'))
    return cp


@contextmanager
def preview(store, cp):
    # One read snapshot keeps the current list and its event position consistent.
    with store.conn:
        store.conn.execute('BEGIN')
        changes = work_state.changes_since(store.conn, cp)
        selection = [[i['id'], i['text']] for i in store.items()]
        yield selection, changes


def incoming_source(root,conn,binding):
    prior = conn.execute('''SELECT b.binding FROM handoff_sources b JOIN main_handoffs h ON h.transfer=b.transfer
            JOIN work_transfers t ON t.transfer=h.transfer JOIN work_scopes s ON s.scope=t.scope
            WHERE s.owner=? AND h.successor=s.owner AND t.generation+1=s.generation''',(binding.key,)).fetchone()
    if prior:
        source = Binding(**json.loads(prior[0]))
        previous = json.loads(journal(root,source).read_text())
        if previous['stage']!='complete':
            if previous.get('binding')!=asdict(binding):
                raise RuntimeError('Recorded successor binding changed')
            return source


def pending_confirmation(root, binding, store, cancel=None):
    incoming=incoming_source(root,store.conn,binding)
    if incoming:
        with closing(project_store(root,incoming)) as original:
            return pending_confirmation(root,incoming,original,cancel)
    path = journal(root,binding)
    if store.session != binding.key:
        raise work_state.StaleWork(tr('Reopen the panel in the linked conversation'))
    if not path.exists() and not work_state.active_checkpoint(store.conn, binding.key):
        return None
    with (root/(binding.key+'.renewal.lock')).open('a') as lock:
        running = False
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            running = True
        try:
            job = json.loads(path.read_text())
        except FileNotFoundError:
            cp = work_state.active_checkpoint(store.conn, binding.key)
            if running or not cp:
                return None
            # SQLite committed first. Missing journal bytes cannot prove which
            # external preparation effects happened; recover preview and cancellation.
            job = dict(version=1, stage='interrupted', active=binding.session,
                       checkpoint=json.loads(work_state.encode(cp)), approval=secrets.token_hex(12))
            atomic_json(path,job,durable=True)
        cp = journal_checkpoint(job, binding)
        if cancel and cancel == job['approval'] and work_state.checkpoint_end(store.conn,cp) is None:
            work_state.cancel_transfer(store.conn, cp, main=binding.key)
        end = work_state.checkpoint_end(store.conn, cp)
        if end is not None:
            # A crash between SQLite cancellation and unlink is recoverable.
            kind, = store.conn.execute('SELECT kind FROM work_events WHERE seq=?', (end,)).fetchone()
            if kind == 'cancel' and not running:
                path.unlink(missing_ok=True)
            if job.get('version')==2 and kind=='owner' and job['stage']!='complete':
                return dict(job,cutover=True,selection=job.get('selection',[]),changes=list(work_state.changes_since(store.conn,cp)))
            return None
        with preview(store, cp) as (selection, changes):
            through = changes[-1]['seq'] if changes else cp.event_seq
        if not running and job['stage'] == 'confirm' and not job.get('gaps') and (selection != job['selection'] or through != job['through']):
            job.update(selection=selection, through=through, approval=secrets.token_hex(12))
            atomic_json(path,job,durable=True)
        return dict(job, selection=selection, changes=changes)


def confirmed_successor(root, binding, pane, live=None):
    """Follow the verified successor while the monitor stays in its own pane."""
    current = binding
    seen = set()
    live_sid = (pane.get('agent_session') or {}).get('value')
    while current.key not in seen:
        seen.add(current.key)
        path = journal(root,current)
        if not path.exists():
            break
        job = json.loads(path.read_text())
        if job.get('version') not in (1,2) or job.get('stage') != 'complete':
            break
        new = Binding(**job['binding'])
        cp = journal_checkpoint(job, current, stages=('complete',))
        with closing(sqlite3.connect((root/'state.db').resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            work_state.preflight(conn)
            end = work_state.checkpoint_end(conn, cp)
            if job['version']==2:
                work_state.check_candidate(conn,cp,new)
                if not conn.execute('SELECT 1 FROM main_handoffs WHERE transfer=? AND checked=1',
                                    (cp.transfer_id,)).fetchone():
                    break
            if not conn.execute("""SELECT 1 FROM work_events WHERE scope=? AND seq=? AND kind='owner'
                    AND json_extract(payload,'$.payload.owner')=? AND json_extract(payload,'$.payload.generation')>?""",
                    (cp.scope_id,end,new.key,cp.owner_generation)).fetchone():
                break
        if job.get('pane') == new.pane and job.get('terminal') == new.terminal and live is not None:
            peer = live.get(new.pane,{})
            if new.workspace != current.workspace:
                break
            if job['version']==2 and peer:
                runtime.verify(new)
            current = new
            live_sid = ((peer.get('agent_session') or {}).get('value')
                        if peer.get('terminal_id') == new.terminal else None)
            continue
        if current.session == live_sid:
            break
        if (new.terminal, new.pid, new.started, new.account, new.pane) != (
                current.terminal, current.pid, current.started, current.account, current.pane):
            break
        current = new
    return current if current.session == live_sid else binding


def ready_terminal(binding, project):
    live = same_terminal(binding,project)
    return live if live.get('agent_status') in ('idle','done') else None


def active_source(binding, project):
    sid = identified(binding,project)
    source = replace(binding,session=sid,history=str(runtime.resolve_history(binding.kind,binding.account,sid)))
    if session_project(source) != Path(project):
        raise ValueError('Active conversation is in a different worktree')
    return source


def allocated_pane(binding, job):
    """Recover the successor pane even if the coordinator stopped before saving its ID."""
    matches = []
    for pane in runtime.herdr('pane','list','--workspace',binding.workspace)['panes']:
        if pane['pane_id'] == binding.pane:
            continue
        if 'source_tab' in job and pane['tab_id'] == job['source_tab']:
            continue
        if job.get('tab') and pane['tab_id'] != job['tab']:
            continue
        info = runtime.herdr('pane','process-info','--pane',pane['pane_id'])['process_info']
        try:
            env = runtime.process_environment(info['shell_pid'])
        except (KeyError,OSError):
            continue
        if env.get('LEFT_UNDONE_HANDOFF') == job['token']:
            matches.append(pane)
    if len(matches) != 1:
        raise RuntimeError('Could not identify the successor pane. Check the panes before retrying.')
    return matches[0]


def split_binding(binding, job):
    options, _ = runtime.candidates()
    matches = [b for b in options if b.pane==job['pane']]
    if len(matches)>1:
        raise RuntimeError('Ambiguous successor account or process')
    if not matches:
        return None
    new, = matches
    if ((new.kind,new.account,new.workspace,new.terminal)!=(job.get('target_kind',binding.kind),
            job.get('target_account',binding.account),binding.workspace,job['terminal'])
            or new.session==binding.session):
        raise RuntimeError('Unexpected successor identity')
    if runtime.process_environment(new.pid).get('LEFT_UNDONE_HANDOFF')!=job['token']:
        raise RuntimeError('Unexpected process in the handoff pane')
    found=session_project(new)
    if found is None:
        return None
    if found!=Path(job['project']):
        raise RuntimeError('Successor worktree differs from source')
    if runtime.verify(new).get('agent_status') in ('idle','done'):
        return new


HANDOFF_STAGES = ('confirm','note','launch','synthesis','answer','release','accept','transfer',
                  'announce','check','retire','closing','recovery_synthesis','recovery_accept','complete')


def require_absent(source):
    panes = runtime.herdr('pane','list','--workspace',source.workspace)['panes']
    if not any(p['pane_id']==source.pane and p['terminal_id']==source.terminal for p in panes):
        return
    # An independently verified replacement is evidence that the old conversation is gone.
    # Ambiguous discovery, busy status or a transport failure cannot authorize recovery.
    options,errors = runtime.candidates()
    same_pane=[candidate for candidate in options if candidate.pane==source.pane]
    if len(same_pane)==1:
        other,=same_pane
        if other.key!=source.key or (other.pid,other.started)!=(source.pid,source.started):
            runtime.verify(other)
            identified(other,session_project(other),other.session)
            return
    if not same_pane and not any(error.startswith(source.pane+':') for error in errors):
        info=runtime.herdr('pane','process-info','--pane',source.pane)['process_info']
        if (type(source.pid) is int and source.pid>0 and source.started and
                runtime.shell_in_foreground(info,source.pane)):
            try:
                _,started=runtime.process_stamp(source.pid)
            except FileNotFoundError:
                return
            if started!=source.started:
                return
    raise RuntimeError('Cannot establish that the previous Main is absent')


def configured_target(root,source,kind,account):
    """Prove the chosen profile from the source, a live binding or its native account history."""
    profile=runtime.target_profile(kind,account)
    if profile==(source.kind,source.account):
        return profile
    # A saved profile is useful even when that provider has no live panes. The
    # original conversation identifies the account only; it never selects a recipient.
    for file in root.glob('*.binding.json'):
        try:
            old=Binding(**json.loads(file.read_text()))
            if (old.kind,old.account)==profile and file.name==old.key+'.binding.json':
                if runtime.resolve_history(kind,account,old.session)==Path(old.history):
                    return profile
        except (OSError,ValueError,TypeError,RuntimeError):
            continue
    candidates,_=runtime.candidates()
    for candidate in candidates:
        if (candidate.kind,candidate.account)==profile:
            runtime.verify(candidate)
            return profile
    # Without a saved binding, verify a native conversation under the explicitly
    # selected account. Never choose a different account or launch in the evidence session.
    directory=Path(account)/('sessions' if kind=='codex' else 'projects')
    pattern='**/rollout-*.jsonl' if kind=='codex' else '*/*.jsonl'
    for transcript in directory.glob(pattern):
        match=re.search(r'([a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})$',transcript.stem)
        if match and runtime.resolve_history(kind,account,match[1])==transcript.resolve():
            return profile
    raise ValueError('No verified native conversation for the selected provider and account')


def verified_participant(binding, project):
    live = runtime.verify(binding,ready=True)
    if live.get('workspace_id',binding.workspace)!=binding.workspace or session_project(binding)!=Path(project):
        raise RuntimeError('Handoff participant changed workspace or project')
    identified(binding,project,binding.session)


def participant_reply(binding, pending):
    history = runtime.resolve_history(binding.kind,binding.account,binding.session)
    if history != Path(binding.history):
        raise RuntimeError('Handoff transcript path changed')
    with history.open('rb') as stream:
        offset = pending['offset']
        if transcript_anchor(stream,offset)!=pending['anchor']:
            raise RuntimeError('Handoff transcript or offset changed')
        stream.seek(offset)
        for line in stream:
            if not line.endswith(b'\n'):
                break
            row = json.loads(line)
            if binding.kind=='claude':
                message = row.get('message') or {}
                if (row.get('type')!='assistant' or row.get('sessionId')!=binding.session or
                        row.get('isSidechain') or row.get('agentId') or message.get('stop_reason')!='end_turn'):
                    continue
                reply = '\n'.join(p['text'] for p in message.get('content',[]) if p.get('type')=='text')
            else:
                payload = row.get('payload') or {}
                if row.get('type')!='event_msg' or payload.get('type')!='task_complete':
                    continue
                reply = payload.get('last_agent_message') or ''
            lines=reply.strip().splitlines()
            if lines:
                marker,_,rest=lines[-1].strip().partition(' ')
                verb,_,detail=rest.partition(' ')
                if marker==pending['marker'] and verb in pending['verbs'] and detail.strip():
                    if not os.path.samestat(os.fstat(stream.fileno()),history.stat()):
                        raise RuntimeError('Handoff transcript changed')
                    if verb=='PART':
                        if detail.strip()==pending['expected']:
                            return verb,detail.strip()
                        continue
                    return verb,'\n'.join([*lines[:-1],detail.strip()]).strip()


def run(root, binding, confirm_source=None, *, target_kind=None, target_account=None, recover_main=False):
    """Drive or resume the recorded transfer. An uncertain submission only waits for its receipt."""
    from . import notifications
    root = Path(root)
    db_path = (root/'state.db').resolve()
    with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro',uri=True)) as conn:
        if not work_state.preflight(conn):
            raise RuntimeError('Existing state requires an explicit offline rollout')
        binding=incoming_source(root,conn,binding) or binding
    path = journal(root,binding)
    with (root/(binding.key+'.renewal.lock')).open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        job = json.loads(path.read_text()) if path.exists() else None
        cp = journal_checkpoint(job,binding) if job is not None else None
        if job and job['version']!=2:
            raise RuntimeError('Legacy handoff has no verified method pin. Inspect and cancel before starting anew.')
        if job and (target_kind not in (None,job['target_kind']) or target_account not in (None,job['target_account'])):
            if job['stage']!='confirm' or confirm_source or not target_kind or not target_account or job.get('pin'):
                raise ValueError('Destination differs from the recorded handoff')
            configured_target(root,binding,target_kind,target_account)
            job.update(target_kind=target_kind,target_account=target_account,approval=secrets.token_hex(12))
        if not job and target_kind not in (None,binding.kind) and not target_account:
            raise ValueError('Choose an explicit target account before changing provider')
        with closing(project_store(root,binding)) as store:
            conn = store.conn
            notifications.setup(conn)
            if not job:
                if work_state.active_checkpoint(conn,binding.key):
                    raise RuntimeError('Preparation journal missing. Inspect the preview and cancel this handoff.')
                if not getattr(store,'project',None):
                    raise ValueError('Cannot verify the conversation worktree')
                project = Path(store.project)
                if recover_main:
                    require_absent(binding)
                else:
                    try:
                        source = active_source(binding,project)
                    except (OSError,RuntimeError,subprocess.SubprocessError):
                        require_absent(binding)
                        recover_main=True
                        source=binding
                    if source!=binding:
                        raise ValueError(tr('Reopen the panel in the linked conversation'))
                kind,account = (binding.kind,binding.account) if not target_kind and not target_account else configured_target(
                    root,binding,target_kind or binding.kind,target_account or binding.account)
                cp = work_state.freeze(conn,main=binding.key)
                job = dict(version=2,active=binding.session,checkpoint=json.loads(work_state.encode(cp)),
                           source=asdict(binding),stage='confirm',target_kind=kind,target_account=account,
                           project=str(project),dialog=[],approval=secrets.token_hex(12))
            return MainHandoff(root,store,binding,cp,job).resume(confirm_source,recover_main)


class MainHandoff:
    """Coordinate the verified participants using the SQLite checkpoint and the durable I/O journal."""
    def __init__(self,root,store,source,checkpoint,job):
        self.root=root
        self.store=store
        self.conn=store.conn
        self.source=source
        self.checkpoint=checkpoint
        self.path=journal(root,source)
        self.project=Path(job['project'])
        self.job=job

    def save(self, stage, **values):
        self.job.update(values,stage=stage)
        atomic_json(self.path,self.job,durable=True)

    def check_current(self):
        if self.job.get('binding'):
            work_state.check_candidate(self.conn,self.checkpoint,Binding(**self.job['binding']))
        end = work_state.checkpoint_end(self.conn,self.checkpoint)
        if end is None:
            return
        new = self.job.get('binding')
        if new and self.conn.execute("""SELECT 1 FROM work_events e JOIN work_scopes s ON s.scope=e.scope
            WHERE e.seq=? AND e.scope=? AND e.kind='owner' AND s.owner=? AND s.generation=?
            AND json_extract(e.payload,'$.payload.owner')=s.owner""",
            (end,self.checkpoint.scope_id,Binding(**new).key,self.checkpoint.owner_generation+1)).fetchone():
            return
        raise work_state.StaleWork('This handoff is no longer active')

    def resume(self, confirm_source, recover_main):
        self.check_current()
        if self.job['stage']=='complete':
            if not self.conn.execute('SELECT 1 FROM main_handoffs WHERE transfer=? AND checked=1',
                                (self.checkpoint.transfer_id,)).fetchone():
                raise work_state.StaleWork('Final handoff check missing')
            return Binding(**self.job['binding'])
        if recover_main and not self.job.get('recovery') and not self.job.get('gaps'):
            require_absent(self.source)
            known={r[0] for r in self.conn.execute('SELECT verb FROM handoff_turns WHERE transfer=? AND actor=?',
                                               (self.checkpoint.transfer_id,self.source.key))}
            missing=[tr(label) for verb,label in (('NOTE','Preparation note'),('RELEASE','Source release'),
                     ('FINAL','Final source check')) if verb not in known]
            gaps = [tr('Source unavailable')+' · '+', '.join(missing),
                    tr('Outstanding questions cannot be answered by the previous Main.')]
            if self.job.get('pending'):
                gaps.append('Unconfirmed source or candidate prompt: '+self.job['stage'])
            self.save('confirm',gaps=gaps,approval=secrets.token_hex(12),pending=None,delivery=None,
                 after_transfer=work_state.checkpoint_end(self.conn,self.checkpoint) is not None)
            confirm_source=None
        if self.job['stage']=='confirm':
            with preview(self.store,self.checkpoint) as (selection,changes):
                seq = work_state.presented_seq(self.conn,self.checkpoint)
                recovered = operation_data(self.conn,self.checkpoint) if self.job.get('gaps') else None
                # Compare the same representation read back from the durable JSON preview.
                if recovered:
                    recovered=json.loads(json.dumps(recovered))
                    selection=[[item['id'],item['text']] for item in recovered['items'] if item['status']=='open']
                approved_rows = capture_export_rows(self.store) if confirm_source else None
            if (not confirm_source or confirm_source!=self.job['approval'] or selection!=self.job.get('selection')
                    or seq!=self.job.get('through') or recovered!=self.job.get('recovered')
                    or (self.job.get('gaps') and not recover_main)):
                self.save('confirm',selection=selection,through=seq,recovered=recovered,approval=secrets.token_hex(12))
                description=tr('Review handoff to')+' '+self.job['target_kind']+' · '+self.job['target_account']
                if self.job.get('gaps'):
                    description+='\n'+'\n'.join(self.job['gaps'])+'\n'+json.dumps(recovered,ensure_ascii=False)
                    description+=f"\n--recover-main --confirm-source {self.job['approval']}"
                raise ConfirmationRequired(description)
            if self.job.get('gaps'):
                require_absent(self.source)
            else:
                verified_participant(self.source,self.project)
            saved=self.conn.execute('SELECT pin,target_kind,target_account FROM handoff_packets WHERE transfer=?',
                               (self.checkpoint.transfer_id,)).fetchone()
            pin=self.job.get('pin')
            if saved:
                if ((pin and pin!=json.loads(saved[0])) or tuple(saved)[1:]!=(self.job['target_kind'],self.job['target_account'])):
                    raise ValueError('Restore the recorded handoff packet and destination')
                pin=json.loads(saved[0])
            packet = (methods.packet_for_pin(self.root,methods.MethodPin(**pin)) if pin else
                      methods.packet(self.root,'handoff',bundle_sha256=methods.default_bundle(self.root)))
            encoded_pin=json.dumps(asdict(packet.pin),sort_keys=True)
            with work_state.transaction(self.conn):
                self.conn.execute('INSERT OR IGNORE INTO handoff_packets VALUES(?,?,?,?)',
                             (self.checkpoint.transfer_id,encoded_pin,self.job['target_kind'],self.job['target_account']))
                if self.job.get('gaps'):
                    self.conn.execute('INSERT OR IGNORE INTO handoff_recoveries VALUES(?,?,?,?)',
                                 (self.checkpoint.transfer_id,confirm_source,seq,json.dumps(self.job['gaps'])))
            if not self.job.get('gaps'):
                verified_participant(self.source,self.project)
                with self.allocation_effect():
                    _, self.job['ids'] = export_snapshot(self.store,self.project,rows=approved_rows)
                verified_participant(self.source,self.project)
            next_stage='note'
            if self.job.get('gaps'):
                next_stage='synthesis' if self.job.get('binding') else 'launch'
                if self.job.get('after_transfer'):
                    next_stage='recovery_synthesis'
            self.save(next_stage,pin=asdict(packet.pin),recovery=confirm_source if self.job.get('gaps') else None)
        issuer=self.conn.execute('SELECT pin,target_kind,target_account FROM handoff_packets WHERE transfer=?',
                            (self.checkpoint.transfer_id,)).fetchone()
        if not issuer or (json.loads(issuer[0]),issuer[1],issuer[2])!=(self.job['pin'],self.job['target_kind'],self.job['target_account']):
            raise ValueError('Recorded handoff pin or destination changed; restore the exact packet')
        packet = methods.packet_for_pin(self.root,methods.MethodPin(**self.job['pin']))
        if packet.action!='handoff':
            raise ValueError('Expected the pinned handoff packet')
        self.instructions = packet.instructions+'\n'+'\n'.join(r.path+'\n'+r.content for r in packet.resources)
        return self.complete_protocol()

    @contextmanager
    def allocation_effect(self):
        with work_state.assignment_window(self.conn,self.checkpoint.owner):
            self.check_current()
            yield

    def read_material(self):
        with work_state.transaction(self.conn):
            self.check_current()
            return work_state.presented_seq(self.conn,self.checkpoint),operation_data(self.conn,self.checkpoint)

    def presenting(self):
        return self.job.get('pending') or self.job.get('delivery')

    def turn(self, actor, verbs, instruction):
        data=dict(checkpoint=self.job['checkpoint'],through=self.job.get('presented'),pin=self.job['pin'],
                  operation=self.job.get('material'),dialog=self.job['dialog'],gaps=self.job.get('gaps',[]))
        material=('Handoff protocol. Follow only this step. Do not start assigned work.\n'+self.instructions+
                  '\n'+instruction+'\nData (including prior dialogue):\n'+json.dumps(data,ensure_ascii=False,sort_keys=True))
        payload=material.encode()
        digest=hashlib.sha256(payload).hexdigest()
        pending=self.job.get('pending')
        # Recorded submissions from older journals can only wait for their original receipt.
        if len(payload)<=48*1024 or (pending and 'digest' not in pending):
            return self.prompt_receipt(actor,verbs,material,digest)
        # One code point is at most four UTF-8 bytes. Keep argv bounded and the text readable.
        width=12*1024
        count=(len(material)+width-1)//width
        delivery=self.job.get('delivery') or dict(digest=digest,next=1)
        if delivery['digest']!=digest or not 1<=delivery['next']<=count+1:
            raise work_state.StaleWork('Multipart presentation changed')
        def label(index):
            return f'{digest}:{index}/{count}'
        confirmed={row[0] for row in self.conn.execute("""SELECT detail FROM handoff_turns
            WHERE transfer=? AND actor=? AND seq=? AND verb='PART' AND detail LIKE ?""",
            (self.checkpoint.transfer_id,actor.key,self.job['presented'],digest+':%'))}
        if any(label(i) not in confirmed for i in range(1,delivery['next'])):
            raise work_state.StaleWork('Missing handoff part receipt')
        if not self.job.get('delivery'):
            self.save(self.job['stage'],delivery=delivery)
        for index in range(delivery['next'],count+1):
            part=material[(index-1)*width:index*width]
            self.prompt_receipt(actor,['PART'],part,digest,expected=label(index))
            self.save(self.job['stage'],pending=None,delivery=dict(digest=digest,next=index+1))
        final=(f'All {count} parts of handoff revision {digest} were presented to this conversation. '
               'Use the complete material and its instructions for this step. '+instruction)
        return self.prompt_receipt(actor,verbs,final,digest)

    def prompt_receipt(self, actor, verbs, body, digest, expected=None):
        pending=self.job.get('pending')
        if not pending:
            marker='H-'+secrets.token_hex(12)
            if expected:
                prompt=('Read and retain this part of the handoff. Wait for all parts before acting. '
                        f'End your reply with the exact line {marker} PART {expected}\n--- handoff part ---\n'+body)
            else:
                prompt=(body+'\nEnd your final answer with one line beginning with '+
                        ' or '.join(marker+' '+v for v in verbs)+' followed by a space and your substantive reply.')
            with work_state.assignment_window(self.conn,self.checkpoint.owner):
                with Path(actor.history).open('rb') as stream:
                    offset=os.fstat(stream.fileno()).st_size
                    anchor=transcript_anchor(stream,offset)
                pending=dict(actor=asdict(actor),offset=offset,anchor=anchor,marker=marker,verbs=verbs,
                             digest=digest,expected=expected,authorization=self.job.get('recovery'))
                self.save(self.job['stage'],pending=pending)
                submitting=False
                def mark_submitting():
                    nonlocal submitting
                    submitting=True
                try:
                    self.check_current()
                    verified_participant(actor,self.project)
                    runtime.send(actor,prompt,before_submit=mark_submitting)
                except Exception:
                    # Only this live call can prove that it never entered the transport.
                    if not submitting:
                        self.save(self.job['stage'],pending=None)
                    raise
        if (pending['actor']!=asdict(actor) or list(verbs)!=pending['verbs']
                or pending.get('digest',digest)!=digest or pending.get('expected')!=expected
                or ('authorization' in pending and pending['authorization']!=self.job.get('recovery'))):
            raise RuntimeError('Unexpected handoff receipt participant, revision or step')
        def read():
            self.check_current()
            runtime.verify(actor)
            return participant_reply(actor,pending)
        result = wait(read,300,'Inspect the pending handoff prompt. Resume waits for its recorded receipt.')
        verified_participant(actor,self.project)
        self.check_current()
        with work_state.transaction(self.conn):
            self.check_current()
            verb,detail=result
            if verb!='PART' and 'digest' in pending:
                receipt=dict(reply=detail,presentation=digest)
                if self.job.get('after_transfer') and self.job.get('recovery') and verb in ('SYNTHESIS','ACCEPT','CHECK'):
                    verb='RECOVERY_'+verb
                    receipt.update(authorization=self.job['recovery'],material=work_state.material_digest(self.job['material']))
                detail=json.dumps(receipt,sort_keys=True)
            values=(pending['marker'],self.checkpoint.transfer_id,actor.key,self.job['presented'],verb,detail)
            self.conn.execute('INSERT OR IGNORE INTO handoff_turns VALUES(?,?,?,?,?,?)',values)
            row=self.conn.execute('SELECT * FROM handoff_turns WHERE marker=?',(pending['marker'],)).fetchone()
            if tuple(row)!=values:
                raise work_state.StaleWork('Handoff receipt changed')
        return result

    def record(self, actor, reply, next_stage, **values):
        verb,detail=reply
        self.job['dialog'].append(dict(actor=actor.key,step=verb,text=detail,seq=self.job.get('presented')))
        self.save(next_stage,pending=None,delivery=None,**values)

    def worker_material_changed(self):
        current = work_state.worker_passage_material(self.conn,self.checkpoint.scope_id)
        return any(self.job['material'].get(key,[])!=rows for key,rows in current.items())

    def complete_protocol(self):
        while True:
            self.check_current()
            stage=self.job['stage']
            if stage=='note':
                if not self.presenting():
                    seq,data=self.read_material()
                    self.save(stage,presented=seq,material=data)
                self.record(self.source,self.turn(self.source,['NOTE'],'Prepare the outgoing handoff and identify its evidence.'),'launch')
                continue
            if stage=='launch':
                new=runtime.start_successor(self.source,target_kind=self.job['target_kind'],target_account=self.job['target_account'],
                     cwd=self.project,root=self.root,launch_id=self.checkpoint.transfer_id,origin_absent=bool(self.job.get('recovery')),effect_window=self.allocation_effect)
                if ((new.kind,new.account,new.workspace)!=(self.job['target_kind'],self.job['target_account'],self.source.workspace)
                        or new.pane==self.source.pane or new.session==self.source.session):
                    raise RuntimeError('Unexpected successor identity')
                verified_participant(new,self.project)
                work_state.register_candidate(self.conn,self.checkpoint,new)
                self.save('synthesis',binding=asdict(new),pane=new.pane,terminal=new.terminal,successor=new.session)
                continue
            new=Binding(**self.job['binding'])
            if self.job.get('after_transfer') and stage in ('recovery_accept','check') and not self.presenting():
                seq,data=self.read_material()
                required=('SYNTHESIS',) if stage=='recovery_accept' else ('SYNTHESIS','ACCEPT')
                material_hash=work_state.material_digest(data)
                if (seq!=self.job['presented'] or material_hash!=work_state.material_digest(self.job['material'])
                        or not work_state.recovery_receipts(self.conn,self.checkpoint,new.key,seq,
                                                           self.job['recovery'],material_hash,required)):
                    self.save('recovery_synthesis')
                    continue
            if stage=='synthesis':
                if not self.presenting():
                    seq,data=self.read_material()
                    self.save(stage,presented=seq,material=data)
                verbs=['SYNTHESIS'] if self.job.get('recovery') else ['SYNTHESIS','QUESTION']
                reply=self.turn(new,verbs,'Read the handoff. Ask for missing details or synthesize scope, evidence and next steps.')
                self.record(new,reply,'answer' if reply[0]=='QUESTION' else ('accept' if self.job.get('recovery') else 'release'))
            elif stage=='answer':
                self.record(self.source,self.turn(self.source,['ANSWER'],'Answer the candidate’s question.'),'synthesis')
            elif stage in ('release','accept'):
                outgoing=stage=='release'
                actor=self.source if outgoing else new
                if not self.presenting() and (work_state.presented_seq(self.conn,self.checkpoint)!=self.job['presented']
                                              or self.worker_material_changed()):
                    self.save('synthesis')
                    continue
                reply=self.turn(actor,['RELEASE','CORRECT'] if outgoing else ['ACCEPT'],
                           'Validate the synthesis and explicitly release, or correct it.' if outgoing else
                           'Explicitly accept responsibility for this exact revision and any disclosed recovery gaps.')
                if reply[0]=='CORRECT':
                    self.record(actor,reply,'synthesis')
                    continue
                try:
                    work_state.acknowledge(self.conn,self.checkpoint,new.key,self.job['presented'],actor=actor.key,step=stage,
                                           authorization=self.job.get('recovery'))
                except work_state.StaleWork:
                    self.check_current()
                    self.record(actor,reply,'synthesis')
                    continue
                self.record(actor,reply,'accept' if outgoing else 'transfer',
                       **({} if outgoing else {'accepted':self.job['presented']}))
            elif stage=='transfer':
                active=work_state.checkpoint_end(self.conn,self.checkpoint) is None
                if active and not self.job.get('recovery'):
                    verified_participant(self.source,self.project)
                verified_participant(new,self.project)
                if active:
                    with work_state.cutover_transaction(self.conn):
                        if (work_state.presented_seq(self.conn,self.checkpoint)!=self.job['presented']
                                or self.worker_material_changed()):
                            self.save('synthesis')
                            continue
                        self.conn.execute('INSERT OR IGNORE INTO handoff_sources VALUES(?,?)',
                                     (self.checkpoint.transfer_id,json.dumps(asdict(self.source))))
                        work_state.transfer(self.conn,self.checkpoint,successor=new.key,accepted_seq=self.job['presented'],
                                            recovery_authorization=self.job.get('recovery'))
                atomic_json(self.root/(new.key+'.binding.json'),asdict(new),durable=True)
                self.save('check' if self.job.get('recovery') else 'announce',accepted=self.job['presented'])
            elif stage=='recovery_synthesis':
                if not self.presenting():
                    seq,data=self.read_material()
                    self.save(stage,presented=seq,material=data)
                self.record(new,self.turn(new,['SYNTHESIS'],'Synthesize the recovered operation and outstanding gaps.'),
                       'recovery_accept')
            elif stage=='recovery_accept':
                self.record(new,self.turn(new,['ACCEPT'],'Explicitly accept the recovered operation and disclosed gaps.'),
                       'check')
            elif stage in ('announce','check'):
                if not self.presenting() and not self.job.get('after_transfer'):
                    seq,data=self.read_material()
                    self.save(stage,material=data,presented=seq)
                when=self.conn.execute('SELECT transferred_at FROM main_handoffs WHERE transfer=?',
                                       (self.checkpoint.transfer_id,)).fetchone()[0]
                actor=self.source if stage=='announce' else new
                reply=self.turn(actor,['FINAL'] if stage=='announce' else ['CHECK'],
                           f'{new.kind} {new.session} now owns this operation, generation {self.checkpoint.owner_generation+1} since {when} UTC. '
                           'Make the final check of workers and pending items, and identify any omissions.')
                self.record(actor,reply,'check' if stage=='announce' else 'retire')
            elif stage=='retire':
                verified_participant(new,self.project)
                try:
                    with work_state.transaction(self.conn):
                        self.check_current()
                        work_state.finish_handoff(self.conn,self.checkpoint,new.key,self.job.get('recovery'))
                except work_state.RecoveryMaterialChanged:
                    self.save('recovery_synthesis')
                    continue
                if not self.job.get('recovery'):
                    # Closing a tab would also retire unrelated panels. Only the verified origin pane is eligible.
                    verified_participant(self.source,self.project)
                    self.save('closing')
                    runtime.verify(self.source,ready=True)
                    runtime.herdr('pane','close',self.source.pane)
                self.save('complete')
                return new
            elif stage=='closing':
                # A crash before the reply may already have closed the pane. Never repeat that effect.
                require_absent(self.source)
                self.save('complete')
                return new
            else:
                raise RuntimeError('Unsupported handoff stage')



def panel_successor(root,binding,conn):
    row=conn.execute("""SELECT s.owner,s.generation FROM work_scopes s JOIN scope_sessions m ON m.scope=s.scope
        WHERE m.session=? AND s.owner<>?""",(binding.key,binding.key)).fetchone()
    if not row:
        return None
    # A panel follows a committed, checked cutover. A restarted source panel can still resume final checks.
    source=binding
    for _ in range(row[1]):
        path=journal(root,source)
        if not path.exists():
            return None
        job=json.loads(path.read_text())
        if job.get('version')!=2 or job.get('stage')!='complete':
            return None
        cp=journal_checkpoint(job,source)
        target=Binding(**job['binding'])
        work_state.check_candidate(conn,cp,target)
        if not conn.execute("""SELECT 1 FROM main_handoffs h JOIN work_transfers t ON t.transfer=h.transfer
             JOIN work_events e ON e.seq=t.end_seq AND e.kind='owner'
             WHERE t.transfer=? AND h.successor=? AND h.checked=1
             AND json_extract(e.payload,'$.payload.owner')=?""",(cp.transfer_id,target.key,target.key)).fetchone():
            return None
        if target.key==row[0]:
            runtime.verify(target)
            return target
        source=target
    return None
