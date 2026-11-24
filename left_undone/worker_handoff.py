"""Verified, resumable succession of one interactive worker attempt."""
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import dispatch, methods, notifications, renewal, runtime, work_state as ws
from .runtime import Binding


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def prepare(conn, ref: ws.WorkRef, *, main: str) -> dict:
    """Current ticket material, scoped to the verified Main supplied by the controller."""
    with ws.transaction(conn):
        ws.check_ref(conn, ref)
        job = dispatch.selected_job(conn, ref.work_id)
        if job['parent'] != main or notifications.authority(conn, ref.scope_id) != (main,ref.owner_generation):
            raise ws.StaleWork('This ticket belongs to another Main')
        ws.require_assignment(conn,main=main,generation=ref.owner_generation)
        if job['plan'] or job['state'] not in ('running','blocked','awaiting_review','retryable','stopped'):
            raise ws.StaleWork('Only an assigned interactive ticket can pass to a successor')
        assignment = dispatch.assignment_snapshot(conn,ref.work_id)
        source = Binding(**json.loads(assignment['identity'])) if assignment['identity'] else None
        if not source or source.key != assignment['actor'] or not assignment['assigned']:
            raise ws.StaleWork('Missing verified worker assignment')
        assigned = ws.decode_work(assignment['assigned'])
        if replace(assigned,owner_generation=ref.owner_generation,result_revision=ref.result_revision) != ref:
            raise ws.StaleWork('Worker contract changed since assignment')
        contract = conn.execute('SELECT brief,objectives,method_pin FROM work_contracts WHERE work=? AND revision=?',
                                (ref.work_id,ref.contract_revision)).fetchone()
        if not contract:
            raise ws.StaleWork('Missing original worker contract')
        objectives = [dict(r) for r in conn.execute("""SELECT m.item,m.objective,i.status FROM work_members m
            JOIN items i ON i.id=m.item WHERE m.work=? ORDER BY m.item""",(ref.work_id,))]
        if not any(r['status']=='open' for r in objectives):
            raise ws.StaleWork('All objectives were already accepted')
        previous = []
        for old, journal in conn.execute("""SELECT ref,journal FROM worker_passages
                WHERE work=? AND activated IS NOT NULL ORDER BY json_extract(ref,'$.value.attempt')""",(ref.work_id,)):
            history = json.loads(journal)
            if history['version']!=1:
                raise ValueError('Unsupported worker handoff journal')
            previous.append(dict(attempt=ws.decode_work(old).attempt,handoff_pin=history['pin'],
                                 dialogue=history['dialogue'],recovery=history['recovery'],
                                 proofs=history.get('proofs'),prior_proofs=history.get('prior_proofs',[])))
        cancelled = []
        for launch,old,who,journal in conn.execute("""SELECT launch_id,ref,main,journal FROM worker_passage_cancellations
                WHERE work=? ORDER BY rowid""",(ref.work_id,)):
            history = json.loads(journal)
            if history['version']!=1:
                raise ValueError('Unsupported cancelled worker handoff journal')
            cancelled.append(dict(launch_id=launch,ref=json.loads(old),cancelled_by=who,handoff_pin=history['pin'],
                                  dialogue=history['dialogue'],pending=history.get('pending'),proofs=history.get('proofs')))
        material = dict(ref=json.loads(ws.encode(ref)),previous_attempts=previous,cancelled_passages=cancelled,
                    cwd=job['cwd'],source=asdict(source),task=job['task'],
                    contract=dict(contract),objectives=objectives,reports=dispatch.report_history(
                        conn,conn.execute('SELECT rowid FROM dispatches WHERE ticket=?',(ref.work_id,)).fetchone()[0],main))
        lineage = ws.dispatch_lineage(conn,ref.work_id,for_worker=True)
        if lineage is not None:
            material['dispatch_lineage'] = lineage
        return material


def tree_stamp(cwd):
    """Detect edits between synthesis and cutover, including already-dirty files."""
    env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', LC_ALL='C')
    def git(*args, check=True):
        return subprocess.run(['git','-C',str(cwd),*args],capture_output=True,env=env,check=check,timeout=30)
    probe = git('rev-parse','--show-toplevel',check=False)
    if probe.returncode and b'not a git repository' in probe.stderr:
        return None
    probe.check_returncode()
    digest = hashlib.sha256()
    def include(data):
        digest.update(len(data).to_bytes(8,'big'))
        digest.update(data)
    head = git('rev-parse','--verify','--quiet','HEAD',check=False)
    if head.returncode not in (0,1):
        head.check_returncode()
    include(head.stdout)
    include(git('status','--porcelain=v1','-z','--untracked-files=all').stdout)
    for options in ([],['--cached']):
        include(git('diff','--no-ext-diff','--no-textconv','--binary',*options,'--').stdout)
    for name in git('ls-files','--others','--exclude-standard','-z').stdout.split(b'\0'):
        if name:
            path = Path(cwd)/os.fsdecode(name)
            include(name)
            info = path.lstat()
            include(encode([info.st_mode,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns]).encode())
    return digest.hexdigest()


MAX_EVIDENCE_FILES = 16
MAX_EVIDENCE_BYTES = 8 * 1024 * 1024


def proof_stamp(info):
    identity = (info.st_dev,info.st_ino,info.st_mode)
    # Unrelated directory entries can change while a ticket is being handed off.
    if stat.S_ISDIR(info.st_mode):
        return identity
    return (*identity,info.st_nlink,info.st_size,info.st_ctime_ns,info.st_mtime_ns)


@dataclass(frozen=True)
class ProofAnchor:
    record: dict
    topology: tuple
    fd: int | None

    def digest(self):
        if 'size' not in self.record:
            return self.record
        remaining = self.record['size']
        sha = hashlib.sha256()
        try:
            while remaining:
                block = os.read(self.fd,min(262144,remaining))
                if not block:
                    return dict(path=self.record['path'],gap='File changed while hashing evidence')
                remaining -= len(block)
                sha.update(block)
        except OSError as error:
            return dict(path=self.record['path'],gap='Unreadable project evidence',errno=error.errno)
        return dict(self.record,sha256=sha.hexdigest())


def locate_proof(project, name, private, held):
    """Retain the readable file, or the last reachable object witnessing a gap."""
    parts = name.split('/')
    blocked = {'accounts','account','config','configs','credentials','credential','secret','secrets','history',
               'sessions','transcripts','private','auth','settings','token','tokens','keyring','ssh'}
    path = project/name
    sensitive_names = {'auth.json','token.json','tokens.json','settings.json','passwd','shadow'}
    if (not name or len(name)>512
            or path.name.casefold() in sensitive_names
            or any(not part or part.startswith('.') or blocked.intersection(re.split('[^a-z0-9]+',part.casefold()))
            or not part.isprintable() or '\\' in part for part in parts)
            or path.suffix.casefold() in {'.pem','.key','.p12','.pfx','.kdbx','.env','.toml','.ini','.cfg','.db'}
            or path in private or any(parent in private for parent in path.parents)):
        return ProofAnchor(dict(path=name,gap='Path outside approved project evidence'),(),None)
    if not project.is_absolute() or '..' in project.parts or project in (Path('/'),Path.home()):
        return ProofAnchor(dict(path=name,gap='Unverified project root'),(),None)

    topology = []
    current = None
    def retain(**fields):
        fd = None
        if current is not None:
            fd = os.dup(current)
            held.callback(os.close,fd)
        return ProofAnchor(dict(path=name,**fields),tuple(topology),fd)

    with ExitStack() as walk:
        def open_at(component, flags, parent=None):
            fd = os.open(component,flags|os.O_NOFOLLOW,dir_fd=parent)
            walk.callback(os.close,fd)
            return fd
        try:
            current = open_at('/',os.O_PATH|os.O_DIRECTORY)
            topology.append(proof_stamp(os.fstat(current)))
            for component in (*project.parts[1:],*parts[:-1]):
                current = open_at(component,os.O_PATH,current)
                info = os.fstat(current)
                topology.append(proof_stamp(info))
                if not stat.S_ISDIR(info.st_mode):
                    return retain(gap='Unreadable project evidence',errno=errno.ENOTDIR)
            parent = current
            current = open_at(parts[-1],os.O_PATH,parent)
            info = os.fstat(current)
            topology.append(proof_stamp(info))
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>MAX_EVIDENCE_BYTES:
                return retain(gap='Expected a single-link regular file within the evidence size limit')
            current = open_at(parts[-1],os.O_RDONLY|os.O_NONBLOCK,parent)
            if proof_stamp(os.fstat(current))!=topology[-1]:
                return retain(gap='File changed while opening evidence')
            return retain(size=info.st_size)
        except OSError as error:
            return retain(gap='Unreadable project evidence',errno=error.errno)


@contextmanager
def observe_proofs(cwd, names, bindings):
    if (not isinstance(names,list) or len(names)>MAX_EVIDENCE_FILES
            or any(not isinstance(name,str) for name in names) or len(names)!=len(set(names))):
        raise ValueError('Provide a list of up to 16 distinct project-relative evidence files')
    private = {Path(b[key]) for b in bindings if b for key in ('account','history')}
    for binding in filter(None,bindings):
        folder = Path(binding['history']).parent
        if Path(cwd) in folder.parents:
            private.add(folder)
    project = Path(cwd)
    with ExitStack() as held:
        anchors = [locate_proof(project,name,private,held) for name in names]
        def changed_paths():
            changed = set()
            for index,anchor in enumerate(anchors):
                with ExitStack() as check:
                    live = locate_proof(project,names[index],private,check)
                    if live.topology!=anchor.topology or live.record!=anchor.record:
                        changed.add(index)
            # Check the retained objects together after the last path traversal.
            for index,anchor in enumerate(anchors):
                if anchor.fd is not None and proof_stamp(os.fstat(anchor.fd))!=anchor.topology[-1]:
                    changed.add(index)
            return changed
        yield [anchor.digest() for anchor in anchors],changed_paths


def checkpoint_proofs(cwd, names, bindings):
    with observe_proofs(cwd,names,bindings) as (proofs,changed_paths):
        for index in changed_paths():
            proofs[index] = dict(path=names[index],gap='File changed while hashing evidence')
        return proofs


def recorded_observations(data, source):
    return observe_proofs(data['cwd'],[p['path'] for p in data['proofs']],
                          [asdict(source),data['main'],data.get('candidate')])


def lookup(conn, ref):
    rows = ws.pending_worker_passages(conn,ref)
    if len(rows)>1:
        raise ws.StaleWork('Multiple historical passages for this attempt. Cancel a recorded passage first.')
    if rows:
        return rows[0]
    return conn.execute("""SELECT * FROM worker_passages WHERE activated IS NOT NULL
        AND (ref=? OR json_extract(journal,'$.authority_ref')=?)""",(ws.encode(ref),ws.encode(ref))).fetchone()


def passage(conn, ref):
    row = lookup(conn,ref)
    if not row:
        raise ws.StaleWork('No worker handoff for this attempt')
    data = json.loads(row['journal'])
    if data.get('version') != 1:
        raise ValueError('Unsupported worker handoff journal')
    return row, data


def packet_text(packet):
    return packet.instructions+'\n'+'\n'.join(r.path+'\n'+r.content for r in packet.resources)


def current_authority(conn, ref, main, *, cancelling=False):
    if cancelling:
        # A contract edit can invalidate the old objectives. Only cancellation may release that hold.
        if ws.current_ref(conn,ref.work_id)!=ref:
            raise ws.StaleWork('Displayed worker attempt changed')
    else:
        ws.check_ref(conn,ref)
    if notifications.authority(conn,ref.scope_id) != (main,ref.owner_generation):
        raise ws.StaleWork('Main or attempt changed')
    ws.require_assignment(conn,main=main,generation=ref.owner_generation)


def archive_retired_report(conn, token, outcome, text, previous):
    row = conn.execute("""SELECT ref,source FROM worker_passages
        WHERE old_receipt=? AND activated IS NOT NULL""",(token,)).fetchone()
    if not row:
        return
    source = Binding(**json.loads(row['source']))
    dispatch.verify_caller(source,dispatch.caller_lineage())
    dispatch.verify(source)
    with ws.transaction(conn):
        ws.retain_late_report(conn,row['ref'],source.key,previous,outcome,text)
    raise ws.StaleWork('Report retained in the retired attempt history')


def accept(conn, ref: ws.WorkRef, *, successor: str, synthesis_revision: int, main: str) -> ws.WorkRef:
    row, data = passage(conn,ref)
    if (type(synthesis_revision) is not int or not data.get('candidate')
            or Binding(**data['candidate']).key!=successor or Binding(**data['main']).key!=main
            or data.get('validated')!=synthesis_revision or data.get('accepted')!=synthesis_revision):
        raise ws.StaleWork('Missing validated synthesis and verified acceptance')
    if ws.decode_work(data.get('authority_ref',row['ref']))!=ref:
        raise ws.StaleWork('This revision was not validated for acceptance')
    if row['activated']:
        return ws.decode_work(row['activated'])
    if data['stage']!='cutover' or not row['frozen']:
        raise ws.StaleWork('Worker is not at the accepted checkpoint')
    dispatch.external_checks_allowed(conn)
    material = prepare(conn,ref,main=main)
    if data['evidence']!=ws.material_digest(material):
        raise ws.RecoveryMaterialChanged('Worker evidence changed; resume for a fresh synthesis')
    source = Binding(**material['source'])
    target = Binding(**data['candidate'])
    renewal.verified_participant(Binding(**data['main']),material['cwd'])
    if data['recovery']:
        renewal.require_absent(source)
    else:
        renewal.verified_participant(source,material['cwd'])
    pane = runtime.herdr('pane','get',target.pane)['pane']
    if (pane['pane_id'],pane['workspace_id'],pane['terminal_id'])!=(target.pane,target.workspace,target.terminal):
        raise ws.StaleWork('Successor terminal changed before activation')
    if tree_stamp(material['cwd'])!=data['tree']:
        raise ws.RecoveryMaterialChanged('Worktree changed; resume for a fresh synthesis')
    def invalidate():
        current_authority(conn,ref,main)
        updated = dict(data,stage='recover' if data['recovery'] else 'synthesis',validated=None,accepted=None)
        if not conn.execute("""UPDATE worker_passages SET journal=? WHERE launch_id=? AND journal=?
                AND activated IS NULL""",(encode(updated),row['launch_id'],row['journal'])).rowcount:
            raise ws.StaleWork('Worker checkpoint changed during verification')

    if 'proofs' not in data:
        raise ws.RecoveryMaterialChanged('Missing current evidence declaration')
    with recorded_observations(data,source) as (proofs,changed_paths):
        if proofs!=data['proofs'] or changed_paths():
            with ws.transaction(conn):
                invalidate()
        else:
            renewal.verified_participant(target,material['cwd'])
            with ws.cutover_transaction(conn):
                now, _ = passage(conn,ref)
                if now['activated']==ws.encode(replace(ref,attempt=ref.attempt+1,result_revision=None)):
                    return ws.decode_work(now['activated'])
                if now!=row or prepare(conn,ref,main=main)!=material:
                    raise ws.StaleWork('Worker checkpoint changed during verification')
                if not changed_paths():
                    return _activate_attempt(conn,ref,row,source,target,pane['tab_id'],main,synthesis_revision)
                invalidate()
    # Commit the invalidation before the caller receives the refusal.
    raise ws.RecoveryMaterialChanged('Checkpoint proof changed; resume for fresh validation')


def _activate_attempt(conn,ref,row,source,target,tab,main,synthesis_revision):
    new = replace(ref,attempt=ref.attempt+1,result_revision=None)
    assigned = ws.encode(new)
    conn.execute("""UPDATE work_jobs SET attempt=?,assigned=?,revision=NULL,reviewed_revision=NULL,
        actor=?,identity=?,wrapper_pid=NULL,wrapper_start=NULL,provider_pid=?,provider_start=?,
        exited=0,launched=strftime('%s','now'),request_generation=? WHERE work=?""",
        (new.attempt,assigned,target.key,encode(asdict(target)),target.pid,target.started,
         new.owner_generation,new.work_id))
    conn.execute("""UPDATE dispatches SET receipt=?,state='running',summary='',tab=?,pane=?,terminal=?,
        model=NULL,effort=NULL WHERE ticket=?""",
        (secrets.token_hex(20),tab,target.pane,target.terminal,new.work_id))
    conn.execute('DELETE FROM dispatch_reviews WHERE dispatch=?',(new.work_id,))
    conn.execute('UPDATE worker_passages SET activated=? WHERE ref=?',(assigned,row['ref']))
    ws.emit(conn,ref.scope_id,'worker_handoff',dict(previous=asdict(ref),current=asdict(new),
            source=source.key,successor=target.key,main=main,launch_id=row['launch_id'],
            synthesis_revision=synthesis_revision),event_key='worker:'+row['launch_id'])
    return new


STEPS = {
    'note': ('NOTE','Finish the smallest safe step and stop. Record pending files, test results or '
             'reasons for omissions, risks and next step. No implicit commit.'),
    'recover': ('RECOVER','The worker is absent. Inspect ticket evidence, git status and diff yourself. '
                'Record files inspected, tests or omissions, risks, next step and the missing evidence (gaps).'),
    'synthesis': ('SYNTHESIS QUESTION','Read only. Inspect this ticket, its contract, checkpoint, git status '
                  'and diff. Restate your understanding and next step, or ask the Main a question.'),
    'answer': ('ANSWER','Answer the candidate question. The candidate must synthesize again.'),
    'validate': ('VALIDATE CORRECT','Compare the synthesis with the contract, current file hashes and all evidence gaps. '
                 'Validate it explicitly or supply a correction requiring a new synthesis.'),
    'accept': ('ACCEPT QUESTION','Explicitly accept the validated synthesis for this ticket or ask a question. '
               'Wait for the controller to activate the attempt before executing.'),
}


class Passage:
    def __init__(self,conn,root,ref,main):
        self.conn,self.root,self.ref,self.main = conn,root,ref,main
        self.row,self.data = passage(conn,ref)
        self.source = Binding(**json.loads(self.row['source']))
        self.cwd = Path(self.data['cwd'])

    def check(self):
        current_authority(self.conn,self.ref,self.main.key)
        if passage(self.conn,self.ref)[0]!=self.row:
            raise ws.StaleWork('A different worker handoff revision is current')

    def save(self, *, frozen=False, **updates):
        with ws.transaction(self.conn):
            self.check()
            self.data.update(updates)
            candidate = self.data.get('candidate')
            self.conn.execute('UPDATE worker_passages SET journal=?,candidate=?,frozen=MAX(frozen,?) WHERE ref=?',
                              (encode(self.data),Binding(**candidate).key if candidate else None,int(frozen),self.row['ref']))
            self.row,self.data = passage(self.conn,self.ref)

    def adopt(self):
        data = self.data
        saved = ws.decode_work(data.get('authority_ref',self.row['ref']))
        prior = Binding(**data['main'])
        check_lineage(self.conn,saved,self.ref,prior,self.main)
        legacy = bool(self.row['frozen'] and 'proofs' not in data and not data.get('refreshing_legacy_proofs'))
        if saved==self.ref and not legacy:
            return
        # NOTE still addresses the original worker. Its outstanding receipt can finish the safe stop.
        keep_note = data['stage']=='note' and not legacy
        pending = data.get('pending')
        audit = dict(previous=json.loads(ws.encode(saved)),main=data['main'],stage=data['stage'],
                     pending=pending,presentation=data.get('presentation'),validated=data.get('validated'),
                     accepted=data.get('accepted'),legacy_proofs_unknown=legacy)
        if pending and not keep_note:
            actors = [prior,self.source]
            if data.get('candidate'):
                actors.append(Binding(**data['candidate']))
            actor = next((binding for binding in actors if binding.key==pending['actor']),None)
            if actor is None:
                raise ws.StaleWork('Unknown recipient of the outstanding prompt')
            # The retired Main may have exited. Only read its original bounded transcript receipt.
            reply = renewal.participant_reply(actor,pending)
            if not reply:
                raise ws.StaleWork('Outstanding worker receipt. Inspect its original recipient or cancel the passage.')
            audit['observed_receipt'] = list(reply)
        updates = dict(main=asdict(self.main),authority_ref=ws.encode(self.ref),accepted=None,validated=None,
                       transitions=[*data.get('transitions',[]),audit])
        if legacy:
            updates['refreshing_legacy_proofs'] = True
        if not keep_note:
            if data['recovery']:
                stage = 'recover'
            elif legacy or not self.row['frozen']:
                stage = 'note'
            else:
                stage = 'synthesis' if data.get('candidate') else 'launch'
            updates.update(stage=stage,pending=None,presentation=None,parts=[],part=0)
        self.save(**updates)

    @contextmanager
    def effect(self):
        with ws.assignment_window(self.conn,self.main.key):
            self.check()
            yield

    def turn(self, actor, verbs, instruction, body):
        """Persist intent first. An interrupted submission resumes only by reading its native receipt."""
        digest = hashlib.sha256(body.encode()).hexdigest()
        parts = (len(body)+12287)//12288 if len(body.encode())>48*1024 else 0
        index = self.data.get('part',0)
        while index<=parts:
            partial = index<parts
            expected = f'{digest}:{index+1}/{parts}' if partial else None
            allowed = ['PART'] if partial else verbs.split()
            pending = self.data.get('pending')
            if not pending:
                marker = 'W-'+secrets.token_hex(12)
                if partial:
                    prompt = ('Read this part only. Acknowledge with the exact final line '+marker+' PART '
                              +expected+'\n'+body[index*12288:(index+1)*12288])
                else:
                    prompt = (instruction if parts else body)+'\nEnd the final reply with ' + ' or '.join(
                        marker+' '+v+' <detail>' for v in allowed)
                with self.effect():
                    renewal.verified_participant(actor,self.cwd)
                    with Path(actor.history).open('rb') as stream:
                        offset = os.fstat(stream.fileno()).st_size
                        anchor = renewal.transcript_anchor(stream,offset)
                    pending = dict(marker=marker,actor=actor.key,offset=offset,anchor=anchor,verbs=allowed,
                                   expected=expected,digest=digest)
                    self.save(pending=pending)
                    submitting = False
                    def before_submit():
                        nonlocal submitting
                        self.check()
                        submitting = True
                    try:
                        renewal.verified_participant(actor,self.cwd)
                        runtime.send(actor,prompt,before_submit=before_submit)
                    except Exception:
                        if not submitting:
                            self.save(pending=None)
                        raise
            if (pending['actor'],pending['verbs'],pending['expected'],pending['digest'])!=(actor.key,allowed,expected,digest):
                raise ws.StaleWork('Restore the recorded worker presentation before resuming')
            def read():
                self.check()
                runtime.verify(actor)
                return renewal.participant_reply(actor,pending)
            reply = renewal.wait(read,300,'Inspect the pending worker handoff. Resume waits for its receipt.')
            renewal.verified_participant(actor,self.cwd)
            if not partial:
                return reply
            index += 1
            self.save(part=index,pending=None,parts=[*self.data.get('parts',[]),expected])

    def drive(self):
        data = self.data
        packet = methods.packet_for_pin(self.root,methods.MethodPin(**data['pin']))
        if packet.action!='handoff':
            raise ValueError('Expected the pinned handoff packet')
        while True:
            data = self.data
            material = prepare(self.conn,self.ref,main=self.main.key)
            stage = data['stage']
            if stage=='launch':
                with self.effect():
                    if not data['recovery']:
                        renewal.verified_participant(self.source,self.cwd)
                    new = runtime.start_successor(self.source,target_kind=data['kind'],target_account=data['account'],
                        cwd=self.cwd,root=self.root,launch_id=self.row['launch_id'],origin_absent=data['recovery'],
                        effect_window=self.effect)
                    if ((new.kind,new.account,new.workspace)!=(data['kind'],data['account'],self.source.workspace)
                            or new.key in (self.main.key,self.source.key) or new.pane in (self.main.pane,self.source.pane)):
                        raise ws.StaleWork('Unexpected worker candidate')
                    renewal.verified_participant(new,self.cwd)
                    with ws.transaction(self.conn):
                        used = self.conn.execute('''SELECT 1 FROM scope_sessions WHERE session=?
                            UNION ALL SELECT 1 FROM items WHERE session=?
                            UNION ALL SELECT 1 FROM work_jobs WHERE actor=?
                            UNION ALL SELECT 1 FROM main_handoffs WHERE successor=?
                            UNION ALL SELECT 1 FROM worker_passage_cancellations WHERE candidate=?''',(new.key,)*5).fetchone()
                        if used:
                            raise ws.StaleWork('Candidate already participates in another operation')
                        self.save(candidate=asdict(new),stage='synthesis')
                continue
            tree = tree_stamp(self.cwd)
            evidence = ws.material_digest(material)
            presentation = data.get('presentation')
            if 'proofs' in data and not presentation and stage not in ('note','recover'):
                proofs = checkpoint_proofs(self.cwd,[p['path'] for p in data['proofs']],
                                          [asdict(self.source),data['main'],data.get('candidate')])
                if proofs!=data['proofs']:
                    self.save(proofs=proofs,prior_proofs=[*data.get('prior_proofs',[]),data['proofs']],
                              stage='recover' if data['recovery'] else 'synthesis',
                              validated=None,accepted=None,parts=[],part=0,pending=None)
                    continue
            if (stage not in ('note','recover') and not presentation
                    and (tree,evidence)!=(data.get('tree'),data.get('evidence'))):
                self.save(stage='recover' if data['recovery'] else 'synthesis',tree=tree,evidence=evidence,
                          validated=None,accepted=None,pending=None,part=0,parts=[])
                continue
            if stage=='cutover':
                return accept(self.conn,self.ref,successor=Binding(**data['candidate']).key,
                              synthesis_revision=data['revision'],main=self.main.key)
            verbs,instruction = STEPS[stage]
            actor = self.main if stage in ('recover','answer','validate') else (
                self.source if stage=='note' else Binding(**data['candidate']))
            if stage in ('note','recover'):
                if stage=='recover':
                    renewal.require_absent(self.source)
                instruction += ' Return compact JSON as the marker detail with nonempty string fields files, tests, risks, next_step'
                instruction += ', gaps.' if stage=='recover' else '.'
                instruction += (' Include evidence_files, a JSON list of every project-relative file used as proof '
                                '(up to 16 regular files, 8 MiB each). Use [] only if no file was used. '
                                'Describe unavailable evidence as gaps. Do not list secrets or account data.')
            if presentation:
                # Read any outstanding receipt against exactly the material originally shown.
                body,tree,evidence = (presentation[key] for key in ('body','tree','evidence'))
            else:
                context = dict(ticket=material,dialogue=data['dialogue'],revision=data['revision'],worktree=tree,
                               handoff_pin=data['pin'],file_proofs=data.get('proofs'),
                               prior_file_proofs=data.get('prior_proofs',[]))
                contract_pin = material['contract']['method_pin']
                if contract_pin:
                    pinned = methods.packet_for_pin(self.root,methods.MethodPin(**json.loads(contract_pin)))
                    context['contract_packet'] = packet_text(pinned)
                body = ('Worker ticket handoff. Until activation, only read, ask and reply to this step.\n'
                        +packet_text(packet)+'\n'+encode(context)+'\n'+instruction)
                self.save(presentation=dict(body=body,tree=tree,evidence=evidence,file_proofs=data.get('proofs')))
            verb,detail = self.turn(actor,verbs,instruction,body)
            revision = data['revision']+1 if verb=='SYNTHESIS' else data['revision']
            updates = dict(presentation=None,pending=None,part=0,parts=[],dialogue=[*data['dialogue'],
                           dict(actor=actor.key,verb=verb,detail=detail,revision=revision,
                                presentation=self.data['pending']['digest'],
                                file_proofs=self.data['presentation'].get('file_proofs'))])
            if stage in ('note','recover'):
                keys = ['files','tests','risks','next_step']+(['gaps'] if stage=='recover' else [])
                try:
                    note = json.loads(detail)
                    if not isinstance(note,dict) or not all(isinstance(note.get(k),str) and note[k].strip() for k in keys):
                        raise ValueError('Incomplete checkpoint')
                    proofs = checkpoint_proofs(self.cwd,note.get('evidence_files'),
                                               [asdict(self.source),data['main'],data.get('candidate')])
                except ValueError:
                    self.save(**updates)
                    raise ValueError('Checkpoint needs '+', '.join([*keys,'evidence_files']))
                if stage=='recover':
                    renewal.require_absent(self.source)
                updates['dialogue'][-1]['checkpoint_proofs'] = proofs
                if 'proofs' in data:
                    updates['prior_proofs']=[*data.get('prior_proofs',[]),data['proofs']]
                self.save(**updates,frozen=True,tree=tree,evidence=evidence,proofs=proofs,
                          stage='synthesis' if data.get('candidate') else 'launch')
            elif verb=='SYNTHESIS':
                self.save(**updates,stage='validate',revision=revision,validated=None)
            elif verb=='VALIDATE':
                self.save(**updates,stage='accept',validated=data['revision'])
            elif verb=='ACCEPT':
                self.save(**updates,stage='cutover',accepted=data['revision'])
            else:
                self.save(**updates,stage='answer' if verb=='QUESTION' else 'synthesis',validated=None)


def check_lineage(conn, saved, current, prior, main):
    if replace(saved,owner_generation=current.owner_generation,result_revision=current.result_revision)!=current:
        raise ws.StaleWork('Worker contract or attempt changed')
    check_main_lineage(conn,saved,current,prior,main)


def check_main_lineage(conn, saved, current, prior, main):
    if saved.owner_generation==current.owner_generation:
        if prior!=main:
            raise ws.StaleWork('Recorded Main binding changed')
        return
    rows = conn.execute("""SELECT t.generation,t.owner,h.successor FROM completed_main_transfers v
        JOIN work_transfers t ON t.scope=v.scope AND t.generation=v.generation
        JOIN main_handoffs h ON h.transfer=t.transfer AND h.checked=1
        WHERE v.scope=? AND t.generation>=? AND t.generation<? ORDER BY t.generation""",
        (current.scope_id,saved.owner_generation,current.owner_generation)).fetchall()
    owner,generation=prior.key,saved.owner_generation
    for number,source,target in rows:
        if (number,source)!=(generation,owner):
            raise ws.StaleWork('Broken Main succession for worker passage')
        owner,generation=target,generation+1
    if (generation,owner)!=(current.owner_generation,main.key):
        raise ws.StaleWork('Unproven Main succession for worker passage')


def cancel(conn, ref, *, main, launch_id):
    """Retire this preview and release its freeze, preserving even an unconfirmed submission."""
    dispatch.external_checks_allowed(conn)
    row = conn.execute('SELECT * FROM worker_passages WHERE launch_id=? AND activated IS NULL',(launch_id,)).fetchone()
    if row is None:
        raise ws.StaleWork('Worker passage is no longer pending')
    original = ws.decode_work(row['ref'])
    if (original.work_id,original.attempt,original.scope_id)!=(ref.work_id,ref.attempt,ref.scope_id):
        raise ws.StaleWork('Wrong worker passage')
    journal = json.loads(row['journal'])
    if journal.get('version')!=1:
        raise ValueError('Unsupported worker handoff journal')
    with ws.assignment_window(conn,main.key,freezing=True):
        current_authority(conn,ref,main.key,cancelling=True)
        saved = ws.decode_work(journal.get('authority_ref',row['ref']))
        check_main_lineage(conn,saved,ref,Binding(**journal['main']),main)
        renewal.verified_participant(main,journal['cwd'])
        with ws.cutover_transaction(conn):
            current_authority(conn,ref,main.key,cancelling=True)
            if conn.execute('SELECT * FROM worker_passages WHERE launch_id=?',(launch_id,)).fetchone()!=row:
                raise ws.StaleWork('Worker passage changed during cancellation')
            conn.execute("""INSERT INTO worker_passage_cancellations
                (launch_id,work,ref,source,journal,candidate,frozen,main,current_ref)
                SELECT launch_id,work,ref,source,journal,candidate,frozen,?,? FROM worker_passages WHERE launch_id=?""",
                (main.key,ws.encode(ref),launch_id))
            conn.execute('DELETE FROM worker_passages WHERE launch_id=?',(launch_id,))
            ws.emit(conn,ref.scope_id,'worker_cancel',dict(main=main.key,ref=asdict(ref),launch_id=launch_id),
                    event_key='worker-cancel:'+launch_id)


def run(conn,root,ref,*,main,target_kind,target_account,recover_worker=False,launch_id=None):
    """Drive or resume the monitor action; the persisted launch ID belongs only to this passage."""
    dispatch.external_checks_allowed(conn)
    root = Path(root)
    lockname = hashlib.sha256(ref.work_id.encode()).hexdigest()+'.worker.lock'
    with (root/lockname).open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        existing = lookup(conn,ref)
        if launch_id is not None and (not existing or existing['launch_id']!=launch_id):
            raise ws.StaleWork('The displayed worker passage changed')
        if not existing or not existing['activated']:
            material = prepare(conn,ref,main=main.key)
            renewal.verified_participant(main,material['cwd'])
            source = Binding(**material['source'])
            if not existing:
                kind,account = renewal.configured_target(root,source,target_kind,target_account)
                if recover_worker:
                    renewal.require_absent(source)
                cancelled = conn.execute("""SELECT journal FROM worker_passage_cancellations WHERE work=?
                    AND json_extract(ref,'$.value.attempt')=? ORDER BY rowid DESC LIMIT 1""",(ref.work_id,ref.attempt)).fetchone()
                if cancelled:
                    old_pin = methods.MethodPin(**json.loads(cancelled[0])['pin'])
                    pin = methods.packet_for_pin(root,old_pin).pin
                else:
                    pin = methods.packet(root,'handoff',bundle_sha256=methods.default_bundle(root)).pin
                data = dict(version=1,authority_ref=ws.encode(ref),main=asdict(main),cwd=material['cwd'],pin=asdict(pin),kind=kind,account=account,
                            stage='recover' if recover_worker else 'note',recovery=recover_worker,revision=0,dialogue=[])
                with ws.transaction(conn):
                    if prepare(conn,ref,main=main.key)!=material:
                        raise ws.StaleWork('Worker changed before preparation')
                    job = dispatch.selected_job(conn,ref.work_id)
                    conn.execute("""INSERT INTO worker_passages(ref,work,launch_id,old_receipt,source,journal)
                        VALUES(?,?,?,?,?,?)""",(ws.encode(ref),ref.work_id,secrets.token_hex(20),job['receipt'],
                                                encode(asdict(source)),encode(data)))
        protocol = Passage(conn,root,ref,main)
        data = protocol.data
        if (data['kind'],data['account'])!=(target_kind,target_account):
            raise ws.StaleWork('Resume with the chosen destination')
        if not protocol.row['activated']:
            if asdict(protocol.source)!=material['source']:
                raise ws.StaleWork('Worker source identity changed')
            protocol.adopt()
            data = protocol.data
            if recover_worker and not data['recovery']:
                renewal.require_absent(protocol.source)
                history = data['dialogue'][:]
                if data.get('pending'):
                    history.append(dict(verb='UNCONFIRMED',pending=data['pending']))
                protocol.save(stage='recover',recovery=True,presentation=None,pending=None,part=0,parts=[],
                              dialogue=history,accepted=None,validated=None)
            new = protocol.drive()
        else:
            new = ws.decode_work(protocol.row['activated'])
        announce(conn,root,ref,new,main)
        return new


def announce(conn,root,old,new,main):
    row,data = passage(conn,old)
    with ws.assignment_window(conn,main.key):
        current = ws.current_ref(conn,new.work_id)
        check_lineage(conn,new,current,Binding(**data['main']),main)
        if current.result_revision!=new.result_revision:
            raise ws.StaleWork('Successor already reported; inspect the recorded notice')
        current_authority(conn,current,main.key)
        renewal.verified_participant(main,data['cwd'])
        if data.get('activation')=='submitted':
            return
        if data.get('activation')=='uncertain':
            raise RuntimeError('Worker activation notice uncertain. Inspect the successor; do not resend.')
        target = Binding(**data['candidate'])
        job = dispatch.selected_job(conn,new.work_id)
        prompt = ('Attempt '+str(new.attempt)+' is now active under the validated contract. Proceed. '
                  'Report using '+dispatch.callback(root,'dispatch-report',job['receipt'])+
                  ' --outcome done or --outcome blocked with evidence on stdin. For later reports pass --previous-result N.')
        renewal.verified_participant(target,data['cwd'])
        def persist(status):
            with ws.transaction(conn):
                data['activation']=status
                conn.execute('UPDATE worker_passages SET journal=? WHERE ref=?',(encode(data),row['ref']))
        def before_submit():
            with ws.transaction(conn):
                current_authority(conn,current,main.key)
                persist('uncertain')
        runtime.send(target,prompt,before_submit=before_submit)
        persist('submitted')
