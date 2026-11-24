"""Recoverable Linux publication. Never replace an occupied directory entry."""
import ctypes
import hashlib
import json
import os
import secrets
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import actions, dispatch, methods, notifications, work_state as ws


@contextmanager
def directory(project, relative, *, missing_parent_ok=False):
    with ExitStack() as stack:
        current = None
        for index,component in enumerate((*project.parts,*relative.parent.parts)):
            try:
                current = os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=current)
            except FileNotFoundError:
                if not missing_parent_ok or index<len(project.parts): raise
                yield None
                return
            stack.callback(os.close,current)
        yield current


def move_new(folder, source, target):
    rename = ctypes.CDLL(None,use_errno=True).renameat2
    if rename(folder,os.fsencode(source),folder,os.fsencode(target),1):
        code = ctypes.get_errno()
        raise OSError(code,os.strerror(code),target)
    os.fsync(folder)


def info(folder, name):
    try: return os.stat(name,dir_fd=folder,follow_symlinks=False)
    except FileNotFoundError: return None


def content(folder,name):
    fd = os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder)
    with os.fdopen(fd,'rb') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ws.StaleWork('Publication path is not a regular file')
        data = stream.read(256*1024+1)
        if len(data)>256*1024: raise ws.StaleWork('Document exceeds publication limit')
        return data


def install_file(folder,name,nonce,before,after):
    backup, stage = '.lu-before-'+nonce, '.lu-proposal-'+nonce
    base = info(folder,name)
    staged = info(folder,stage)
    if staged and not base:
        raise ws.StaleWork('Destination absent after staging; choose recovery, not publication')
    if staged and base and os.path.samestat(staged,base):
        if content(folder,name)!=after: raise ws.StaleWork('Published file was edited')
        os.fsync(folder)
        return
    if not staged:
        temp = '.lu-writing-'+secrets.token_hex(16)
        with os.fdopen(os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=folder),'wb') as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        move_new(folder,temp,stage)
    if content(folder,stage)!=after: raise ws.StaleWork('Prepared file changed; inspect before retrying')
    if before is not None:
        if not info(folder,backup):
            if not base or content(folder,name)!=before:
                raise ws.StaleWork('Original file changed')
            move_new(folder,name,backup)
        try:
            if content(folder,backup)!=before:
                raise ws.StaleWork('Concurrent edit preserved')
        except (ValueError,OSError):
            if not info(folder,name): move_new(folder,backup,name)
            raise
    try:
        os.link(stage,name,src_dir_fd=folder,dst_dir_fd=folder,follow_symlinks=False)
    except FileExistsError as exc:
        raise ws.StaleWork('Concurrent file preserved; inspect the proposal') from exc
    os.fsync(folder)


def confirmed_spec(conn, draft, row, material):
    """Require LU03's receipt and the exact bytes it approved for the next stage."""
    entry = conn.execute('SELECT phase FROM proposal_publications WHERE draft=? AND revision=?',
                         (draft.draft_id,draft.revision)).fetchone()
    spec = next(doc for doc in material['documents'] if doc['path']==material['target'])
    if (draft.action!='to-spec' or row['state']!='ready' or not entry or entry[0]!='confirmed'
            or spec['text']!=row['result']):
        raise ws.StaleWork('Publish the current spec revision before splitting it into tickets')


def publish(root: Path, draft: actions.DraftRef, *, approval_revision: int) -> Path:
    if type(approval_revision)!=int or approval_revision!=draft.revision or draft.action!='to-spec':
        raise ws.StaleWork('Approval does not match this spec revision')
    with actions.database(root) as conn:
        owner,generation = notifications.authority(conn,draft.scope_id)
        binding = notifications.target(root,owner)
        if binding.key!=owner or generation!=draft.owner_generation:
            raise ws.StaleWork('Approval owner changed')
        keys = (draft.draft_id,draft.revision)
        conflict = None
        with ws.assignment_window(conn,owner), ws.transaction(conn):
            row = actions.authorize(conn,binding,draft)
            material = json.loads(row['inputs'])
            project = Path(dispatch.source_cwd(binding))
            if str(project)!=material['project'] or row['state']!='ready':
                raise ws.StaleWork('Spec or worktree is not ready for publication')
            methods.packet_for_pin(root,draft.pin)
            relative = Path(actions.doc_name(material['target']))
            before = next(doc['text'] for doc in material['documents'] if doc['path']==str(relative))
            after = row['result'].encode()
            entry = conn.execute('SELECT phase FROM proposal_publications WHERE draft=? AND revision=?',keys).fetchone()
            if not entry:
                try: actions.check_inputs(conn,draft.scope_id,material)
                except ValueError as exc: conflict = str(exc)
                conn.execute('INSERT INTO proposal_publications VALUES(?,?,?,?,?)',
                             (*keys,'conflict' if conflict else 'prepared',generation,secrets.token_hex(16)))
        if conflict: raise ws.StaleWork(conflict)
        with ws.assignment_window(conn,owner), directory(project,relative) as folder:
            conflict = None
            with ws.transaction(conn):
                actions.authorize(conn,binding,draft)
                if Path(dispatch.source_cwd(binding))!=project:
                    raise ws.StaleWork('Publication worktree changed')
                phase,nonce = conn.execute('SELECT phase,nonce FROM proposal_publications WHERE draft=? AND revision=?',keys).fetchone()
                if phase=='conflict': raise ws.StaleWork('Publication conflict; resolve before preparing another revision')
                try:
                    actions.check_inputs(conn,draft.scope_id,material,target=False)
                    if phase=='prepared':
                        if entry and not info(folder,relative.name):
                            raise ws.StaleWork('Destination absent during replay; choose recovery')
                        install_file(folder,relative.name,nonce,before.encode() if before is not None else None,after)
                        conn.execute("UPDATE proposal_publications SET phase='published',generation=? WHERE draft=? AND revision=?",(generation,*keys))
                    if content(folder,relative.name)!=after:
                        raise ws.StaleWork('Published document changed')
                except (ValueError,FileNotFoundError,FileExistsError) as exc:
                    conflict = str(exc)
                    conn.execute("UPDATE proposal_publications SET phase='conflict' WHERE draft=? AND revision=? AND phase!='confirmed'",keys)
            if conflict: raise ws.StaleWork(conflict)
            with ws.transaction(conn):
                actions.authorize(conn,binding,draft)
                phase, = conn.execute('SELECT phase FROM proposal_publications WHERE draft=? AND revision=?',keys).fetchone()
                if phase not in ('published','confirmed'):
                    raise ws.StaleWork('Publication is no longer awaiting confirmation')
                stage = '.lu-proposal-'+nonce
                try:
                    if Path(dispatch.source_cwd(binding))!=project:
                        raise ws.StaleWork('Publication worktree changed')
                    methods.packet_for_pin(root,draft.pin)
                    actions.check_inputs(conn,draft.scope_id,material,target=False)
                    staged,base = info(folder,stage),info(folder,relative.name)
                    if phase=='published' and not (staged and base and os.path.samestat(staged,base)):
                        raise ws.StaleWork('Installed file identity changed')
                    if content(folder,relative.name)!=after or (project/relative).resolve()!=project/relative:
                        raise ws.StaleWork('Published document changed before confirmation')
                    if not os.path.samestat(os.fstat(folder), (project/relative).parent.stat()):
                        raise ws.StaleWork('Published directory changed before confirmation')
                except (ValueError,OSError) as exc:
                    conflict = str(exc)
                    conn.execute("UPDATE proposal_publications SET phase='conflict' WHERE draft=? AND revision=? AND phase!='confirmed'",keys)
                else:
                    conn.execute("UPDATE proposal_publications SET phase='confirmed' WHERE draft=? AND revision=? AND phase='published'",keys)
                    ws.emit(conn,draft.scope_id,'spec_published',dict(draft=draft.draft_id,revision=draft.revision,path=str(relative)),
                            event_key=f'publication:{draft.draft_id}:{draft.revision}')
            if conflict is not None: raise ws.StaleWork(conflict)
            if staged and base and os.path.samestat(staged,base):
                try: os.unlink(stage,dir_fd=folder)
                except FileNotFoundError: pass
                os.fsync(folder)
        return project/relative


def recovery_bytes(folder,name,observed,*,private=False):
    if not observed or not stat.S_ISREG(observed.st_mode):
        raise ws.StaleWork('Recovery file absent or unsafe')
    with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder),'rb') as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(before,observed) or (private and (
                before.st_nlink!=1 or before.st_uid!=os.getuid() or stat.S_IMODE(before.st_mode)!=0o600)):
            raise ws.StaleWork('Unsafe recovery file identity')
        data = stream.read(256*1024+1)
        after = os.fstat(stream.fileno())
        current = info(folder,name)
        if (len(data)!=before.st_size or len(data)>256*1024 or not current or
                not os.path.samestat(after,current) or before.st_ctime_ns!=after.st_ctime_ns or
                before.st_mtime_ns!=after.st_mtime_ns):
            raise ws.StaleWork('Recovery capture changed or exceeds limit')
        if private: os.fsync(stream.fileno())
        return data


def retention_name(nonce,digest):
    if len(digest)!=64 or any(char not in '0123456789abcdef' for char in digest):
        raise ws.StaleWork('Invalid recovery digest')
    return f'.lu-retained-{nonce}-{digest}'


def verify_copy(folder,nonce,proof):
    name = retention_name(nonce,proof['sha256'])
    if name!=proof['path'] or hashlib.sha256(recovery_bytes(folder,name,info(folder,name),private=True)).hexdigest()!=proof['sha256']:
        raise ws.StaleWork('Retained version does not match recovery evidence')


def retain_stage(conn,root,draft,nonce,data,*,actor):
    digest = hashlib.sha256(data).hexdigest()
    name = retention_name(nonce,digest)
    proof = dict(path=name,sha256=digest)
    with directory(root.absolute(),Path('.')) as vault:
        if not info(vault,name):
            temp = '.lu-writing-'+secrets.token_hex(16)
            with os.fdopen(os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=vault),'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            move_new(vault,temp,name)
        verify_copy(vault,nonce,proof)
        os.fsync(vault)
    key = f'retention:{nonce}:{digest}'
    previous = conn.execute('SELECT payload FROM work_events WHERE scope=? AND event_key=?',
                            (draft.scope_id, key)).fetchone()
    # Replay with the original authority fields, including their absence on older captures.
    receipt = json.loads(previous[0])['payload'] if previous else dict(actor=actor, generation=draft.owner_generation)
    receipt.update(draft=draft.draft_id, revision=draft.revision, proof=proof)
    ws.emit(conn, draft.scope_id, 'publication_retained', receipt, event_key=key)


def recover(root, binding, draft, *, decision):
    if decision not in ('restore','keep'):
        raise ValueError('Choose whether to restore the original or keep the destination as found')
    with actions.database(root) as conn, ws.assignment_window(conn,binding.key):
        keys = (draft.draft_id,draft.revision)
        with ws.transaction(conn):
            actions.authorize(conn,binding,draft)
            dispatch.verify(binding)
            if not actions.pending_publication(conn,draft):
                raise ws.StaleWork('No pending publication to resolve')
            conn.execute("UPDATE proposal_publications SET phase='conflict' WHERE draft=? AND revision=?",keys)
        with ws.transaction(conn):
            row = actions.authorize(conn,binding,draft)
            if not actions.pending_publication(conn,draft):
                raise ws.StaleWork('Publication already resolved')
            material = json.loads(row['inputs'])
            project = Path(dispatch.source_cwd(binding))
            if str(project)!=material['project']:
                raise ws.StaleWork('Recovery worktree changed')
            relative = Path(actions.doc_name(material['target']))
            nonce, = conn.execute('SELECT nonce FROM proposal_publications WHERE draft=? AND revision=?',keys).fetchone()
            stage = '.lu-proposal-'+nonce
            with directory(project,relative,missing_parent_ok=decision=='keep') as folder:
                if folder is not None and decision=='keep':
                    staged,base = info(folder,stage),info(folder,relative.name)
                    if staged and base and os.path.samestat(staged,base):
                        retain_stage(conn,root,draft,nonce,recovery_bytes(folder,stage,staged),actor=binding.key)
        with ws.transaction(conn):
            actions.authorize(conn,binding,draft)
            if not actions.pending_publication(conn,draft) or Path(dispatch.source_cwd(binding))!=project:
                raise ws.StaleWork('Publication or recovery worktree changed')
            retained = [json.loads(payload)['payload']['proof'] for payload, in conn.execute(
                """SELECT payload FROM work_events WHERE scope=? AND kind='publication_retained'
                AND json_extract(payload,'$.payload.draft')=? AND json_extract(payload,'$.payload.revision')=? ORDER BY seq""",
                (draft.scope_id,*keys))]
            details = {}
            if retained:
                with directory(root.absolute(),Path('.')) as vault:
                    for proof in retained: verify_copy(vault,nonce,proof)
                details['retained'] = retained
            with directory(project,relative,missing_parent_ok=decision=='keep') as folder:
                if decision=='restore':
                    backup = '.lu-before-'+nonce
                    original = next(doc['text'] for doc in material['documents'] if doc['path']==str(relative))
                    if original is None or not info(folder,backup) or content(folder,backup)!=original.encode():
                        raise ws.StaleWork('No verified original to restore')
                    try: move_new(folder,backup,relative.name)
                    except FileExistsError as exc:
                        raise ws.StaleWork('Destination occupied; original preserved in backup') from exc
                if folder is None:
                    details['directory'] = 'absent'
                else:
                    staged,base = info(folder,stage),info(folder,relative.name)
                    if staged and base and os.path.samestat(staged,base):
                        digest = hashlib.sha256(recovery_bytes(folder,stage,staged)).hexdigest()
                        if not any(proof['sha256']==digest for proof in retained):
                            raise ws.StaleWork('Stage changed before cleanup; retry to retain the new version')
                        os.unlink(stage,dir_fd=folder)
                    os.fsync(folder)
            ws.emit(conn,draft.scope_id,'publication_recovered',dict(draft=draft.draft_id,revision=draft.revision,
                    generation=draft.owner_generation,actor=binding.key,decision=decision,**details),event_key=f'recovery:{draft.draft_id}:{draft.revision}')
