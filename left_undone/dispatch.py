"""Hand off one task through its verified parent and a fresh interactive agent."""
import argparse
import errno
import json
import os
import re
import secrets
import shlex
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing, ExitStack
from dataclasses import asdict, replace
from pathlib import Path

from . import dispatch_plan, manual_review, methods, notifications, work_state
from .language import tr
from .repository import project_root
from .runtime import (Binding, account_variable, caller_lineage, candidates, herdr, process_stamp,
                      send, verify, verify_caller)

CLI = Path(__file__).resolve().parents[1] / 'left-undone'
ASSESSMENT_STDIN_CHARS = 1024 * 1024
STATES = {'review': 'Reviewing task', 'question': 'Waiting for you', 'launch': 'Opening tab',
          'running': 'Running', 'blocked': 'Waiting for you', 'done': 'Completed',
          'awaiting_review': 'Awaiting Main review', 'accepted': 'Accepted by Main', 'legacy_done': 'Legacy completion',
          'legacy': 'Historical dispatch', 'retryable': 'Worker exited · remaining work',
          'planned': 'Plan ready for approval', 'historical_plan': 'Historical plan',
          'stopped': 'Stopped', 'failed': 'Dispatch failed'}


def setup(conn):
    work_state.setup(conn)
    notifications.setup(conn)


def setup_dispatch_tables(conn):
    work_state.schema_statements(conn, '''
        CREATE TABLE IF NOT EXISTS dispatches (
          parent TEXT NOT NULL, item INTEGER NOT NULL, task TEXT NOT NULL,
          ticket TEXT PRIMARY KEY, receipt TEXT NOT NULL UNIQUE, binding TEXT NOT NULL,
          cwd TEXT NOT NULL, state TEXT NOT NULL, model TEXT, effort TEXT, brief TEXT,
          tab TEXT, pane TEXT, terminal TEXT, summary TEXT DEFAULT '', updated REAL DEFAULT (julianday('now')));
        CREATE TRIGGER IF NOT EXISTS dispatch_updated AFTER UPDATE OF state,summary,tab ON dispatches
          BEGIN UPDATE dispatches SET updated=julianday('now') WHERE ticket=NEW.ticket; END;
        CREATE TABLE IF NOT EXISTS dispatch_reviews (
          dispatch TEXT PRIMARY KEY, attempt INTEGER NOT NULL, token TEXT NOT NULL UNIQUE,
          reviewer TEXT NOT NULL, verdict TEXT, reason TEXT);

    ''')
    columns = {c[1] for c in conn.execute('PRAGMA table_info(dispatches)')}
    if 'work_version' not in columns:
        conn.execute('ALTER TABLE dispatches ADD COLUMN work_version INTEGER NOT NULL DEFAULT 0')
        conn.execute('DROP INDEX IF EXISTS active_dispatch')
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_dispatch ON dispatches(parent,item)
        WHERE work_version=1 AND state IN ('review','question','launch','running','blocked','awaiting_review')""")
    if 'plan' not in columns:
        conn.execute('ALTER TABLE dispatches ADD COLUMN plan INTEGER NOT NULL DEFAULT 0')
    if 'members' not in columns:
        # JSON [[item id, text], ...] when one dispatch carries several tasks.
        conn.execute('ALTER TABLE dispatches ADD COLUMN members TEXT')

    columns = {c[1] for c in conn.execute('PRAGMA table_info(dispatch_reviews)')}
    if 'work_ref' not in columns:
        conn.execute('ALTER TABLE dispatch_reviews ADD COLUMN work_ref TEXT')
        conn.execute('ALTER TABLE dispatch_reviews ADD COLUMN accepted TEXT')
        conn.execute('DROP TRIGGER IF EXISTS invalidate_dispatch_review')
    conn.execute("""CREATE TRIGGER IF NOT EXISTS invalidate_dispatch_review
      AFTER UPDATE OF state,summary,brief ON dispatches
      WHEN (OLD.state IS NOT NEW.state AND NEW.state NOT IN ('accepted','retryable')) OR OLD.summary IS NOT NEW.summary OR OLD.brief IS NOT NEW.brief
      BEGIN DELETE FROM dispatch_reviews WHERE dispatch=NEW.ticket; END;""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS revise_dispatch_brief AFTER UPDATE OF brief ON dispatches
        WHEN NEW.brief IS NOT OLD.brief BEGIN UPDATE work_jobs SET contract=contract+1
        WHERE work=NEW.ticket; END""")


def display_items(conn, items, *, history=False):
    if history:
        return [dict(row, text=row['text'] + ' · ' + tr('Legacy completion')) if row.get('legacy_done')
                else row for row in items]
    waiting = {r[0] for r in conn.execute("""SELECT m.item FROM work_members m JOIN dispatches d
        ON d.ticket=m.work WHERE m.current=1 AND d.state='awaiting_review'""")}
    return [dict(row, text=row['text'] + ' · ' + tr('Awaiting Main review')) if row['id'] in waiting
            else row for row in items]


def records(conn, session, *, latest=False):
    notifications.setup(conn)
    limit = ' LIMIT 1' if latest else ''
    rows = conn.execute("""SELECT d.rowid AS dispatch_id,d.item,task,d.ticket AS work_id,s.owner=:session AS current_main,
        (s.owner=:session AND work_version=1 AND plan=0 AND j.actor IS NOT NULL
         AND NOT EXISTS(SELECT 1 FROM work_members m WHERE m.work=j.work AND m.current=0)) AS passable,
        CASE WHEN work_version=0 AND state='done' THEN 'legacy_done'
             WHEN work_version=0 THEN 'legacy' ELSE state END AS state,
        tab,pane,terminal,model,effort,summary,d.binding AS launch_binding,j.identity AS worker_identity,
        (s.owner=:session AND d.ticket IN reviewable_work) AS reviewable,
        COALESCE(r.attempt,0) AS attempt,r.verdict,r.token AS review_token,r.work_ref AS reviewed_ref,
        j.scope AS review_scope,s.generation AS review_generation,j.contract AS review_contract,
        j.attempt AS review_attempt,j.revision AS review_revision,
        CASE WHEN state IN ('awaiting_review','retryable') AND r.verdict='done'
             THEN r.accepted || ' · ' || r.reason ELSE r.reason END AS reason,
        n.event,n.delivery,n.delivery_error,n.receipt,n.curation,n.curation_error,p.request AS plan_ref,
        EXISTS(SELECT 1 FROM dispatch_notifications old WHERE s.owner=:session AND old.work=d.ticket
               AND old.delivery='uncertain' AND old.event IS NOT n.event) AS past_uncertain
        FROM dispatches d
        LEFT JOIN dispatch_reviews r ON r.dispatch=d.ticket
        LEFT JOIN work_jobs j ON j.work=d.ticket
        LEFT JOIN work_scopes s ON s.scope=j.scope
        LEFT JOIN work_results p ON p.work=d.ticket AND p.revision=j.revision AND p.kind='planned'
        LEFT JOIN dispatch_notifications n ON s.owner=:session
            AND n.work=j.work AND n.attempt=j.attempt AND n.revision=j.revision
        WHERE d.parent=:session OR s.scope IN
            (SELECT scope FROM scope_sessions WHERE session=:session) ORDER BY updated DESC,d.rowid DESC""" + limit, {'session': session})
    jobs = []
    for row in rows:
        job = dict(row)
        token, reviewed_ref = job.pop('review_token'), job.pop('reviewed_ref')
        identity = [job.pop(key) for key in ('review_scope', 'review_generation', 'review_contract',
                                            'review_attempt', 'review_revision')]
        if job['current_main'] and (job['reviewable'] or token):
            current = work_state.encode(work_state.WorkRef(job['work_id'], job['item'], *identity))
            job['review_ref'] = current
            if current == reviewed_ref:
                review = read_delivery_review(conn, token)
                if review and review['version'] == manual_review.REVIEW_VERSION:
                    job['delivery_review'] = review
        plan_ref = job.pop('plan_ref')
        if job['state'] == 'planned' and not current_plan(conn, plan_ref):
            job['state'] = 'historical_plan'
            if job['delivery'] == 'pending':
                job['delivery'] = 'obsolete'
        jobs.append(job)
    return jobs


def report_history(conn, dispatch_id, session):
    rows=conn.execute("""SELECT r.revision,r.kind,r.result,json_extract(r.request,'$.value.attempt') AS attempt FROM work_results r JOIN dispatches d ON d.ticket=r.work
        JOIN work_jobs j ON j.work=r.work WHERE d.rowid=? AND j.scope IN
        (SELECT scope FROM scope_sessions WHERE session=?) ORDER BY r.revision""",(dispatch_id,session))
    results = [dict(row) for row in rows]
    late = conn.execute("""SELECT json_extract(l.ref,'$.value.attempt') AS attempt,l.kind,l.result
        FROM worker_late_reports l JOIN dispatches d ON d.ticket=json_extract(l.ref,'$.value.work_id')
        JOIN work_jobs j ON j.work=d.ticket WHERE d.rowid=? AND j.scope IN
        (SELECT scope FROM scope_sessions WHERE session=?) ORDER BY l.rowid""",(dispatch_id,session))
    for row in late:
        results.append(dict(row, revision=tr('Late report · attempt {0}').format(row['attempt'])))
    return results


def current_plan(conn, request):
    if request:
        try:
            notifications.current_result(conn, work_state.decode_work(request))
            return True
        except work_state.StaleWork:
            pass
    return False


def read_delivery_review(conn, token):
    if not token:
        return
    stored = conn.execute('SELECT report FROM delivery_reviews WHERE token=?', (token,)).fetchone()
    if stored:
        report = json.loads(stored[0])
        if (not isinstance(report, dict) or type(report.get('version')) is not int
                or report['version'] not in (1, manual_review.REVIEW_VERSION)):
            raise ValueError(tr('Unsupported delivery review version'))
        return report


def review_target(conn, binding, dispatch_id, expected_attempt, expected_ref):
    job = conn.execute("""SELECT d.ticket,r.token,COALESCE(r.attempt,0) AS attempt FROM dispatches d
                          LEFT JOIN dispatch_reviews r ON r.dispatch=d.ticket
                          JOIN work_jobs j ON j.work=d.ticket JOIN work_scopes s ON j.scope=s.scope
                          WHERE s.owner=? AND d.rowid=?""", (binding.key, dispatch_id)).fetchone()
    if not job or job['attempt'] != expected_attempt:
        raise work_state.StaleWork(tr('The review changed. Check the task again.'))
    work = work_state.current_ref(conn, job['ticket'])
    if not work.result_revision or (expected_ref is not None and expected_ref != work_state.encode(work)):
        raise work_state.StaleWork(tr('No current worker delivery to review'))
    return work_state.ResultRef(work, work.result_revision), job['token']


def request_verdict(conn, binding, root, dispatch_id, expected_attempt, *, base=None, independent=None,
                    expected_ref=None):
    """Pin a delivery review and send its two axes to the current Main."""
    external_checks_allowed(conn)
    verify(binding, ready=True)
    if not isinstance(base, str) or not base.strip():
        raise ValueError(tr('Choose a Git base for this delivery review'))
    with work_state.transaction(conn):
        ref, previous_token = review_target(conn, binding, dispatch_id, expected_attempt, expected_ref)
        previous = read_delivery_review(conn, previous_token)
        if previous and (previous['main'] != binding.key or previous['ref'] != asdict(ref)
                         or previous['base']['requested'] != base):
            previous = None
    report = manual_review.prepare_delivery(conn, root, binding, ref, base=base,
                                           independent=independent, previous=previous)
    report['supersedes'] = previous_token
    report['request_state'] = 'prepared'
    manual_review.recheck_delivery(root, report)
    token = secrets.token_hex(20)
    stored_report = json.dumps(report)
    verify(binding, ready=True)
    with work_state.cutover_transaction(conn):
        if review_target(conn, binding, dispatch_id, expected_attempt, expected_ref) != (ref, previous_token):
            raise work_state.StaleWork(tr('The review changed. Check the task again.'))
        manual_review.check_delivery_material(conn, binding, ref, report)
        work_state.require_assignment(conn, main=binding.key, generation=ref.work.owner_generation)
        conn.execute('INSERT INTO delivery_reviews(token,work,report) VALUES(?,?,?)',
                     (token, ref.work.work_id, stored_report))
        conn.execute('INSERT OR REPLACE INTO dispatch_reviews(dispatch,attempt,token,reviewer,work_ref) VALUES(?,?,?,?,?)',
                     (ref.work.work_id, secrets.randbits(62)+1, token, json.dumps(asdict(binding)),
                      work_state.encode(ref.work)))
    if report['base']['status'] != 'ready':
        return report
    if report['risk']['independent_required']:
        if independent is False:
            return report
        if (previous and previous['version'] == report['version'] and previous['independent']
                and all(previous[key] == report[key] for key in
                ('ref','base','material','evidence','pin','packet'))):
            report['independent'] = previous['independent']
            report['risk']['independent_status'] = 'recorded'
        else:
            manual_review.independent_assessment(binding, report)

    def before_submit():
        with work_state.cutover_transaction(conn):
            manual_review.check_delivery_material(conn, binding, ref, report)
            work_state.require_assignment(conn, main=binding.key, generation=ref.work.owner_generation)
            if not conn.execute('SELECT 1 FROM dispatch_reviews WHERE token=?', (token,)).fetchone():
                raise work_state.StaleWork(tr('The review changed. Check the task again.'))
            set_review_request_state(conn, token, 'submitting')

    prompt = delivery_review_prompt(root, token, report)
    with work_state.assignment_window(conn, binding.key):
        manual_review.recheck_delivery(root, report)
        with work_state.transaction(conn):
            manual_review.check_delivery_material(conn, binding, ref, report)
            work_state.require_assignment(conn, main=binding.key, generation=ref.work.owner_generation)
            if not conn.execute('SELECT 1 FROM dispatch_reviews WHERE token=?', (token,)).fetchone():
                raise work_state.StaleWork(tr('The review changed. Check the task again.'))
            conn.execute('UPDATE delivery_reviews SET report=? WHERE token=?', (json.dumps(report), token))
        submitting = False

        def confirm_submission():
            nonlocal submitting
            before_submit()
            submitting = True

        try:
            send(binding, prompt, before_submit=confirm_submission)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            # The transport may have submitted the prompt before losing its reply.
            if submitting:
                with conn:
                    if isinstance(error, OSError) and error.errno in (errno.E2BIG, errno.ENOENT, errno.EACCES):
                        set_review_request_state(conn, token, 'prepared')
                    else:
                        set_review_request_state(conn, token, 'uncertain')
                        conn.execute("UPDATE dispatch_reviews SET reason='unconfirmed' WHERE token=? AND verdict IS NULL",
                                     (token,))
            raise
        with conn:
            set_review_request_state(conn, token, 'submitted')
        report['request_state'] = 'submitted'
    return report


def set_review_request_state(conn, token, state):
    conn.execute("UPDATE delivery_reviews SET report=json_set(report,'$.request_state',?) WHERE token=?",
                 (state, token))


def checked_delivery_review(conn, token, expected):
    current = read_delivery_review(conn, token)
    if not current or not expected or any(current[key] != value for key,value in expected.items()
                                            if key != 'request_state'):
        raise work_state.StaleWork(tr('The review changed. Check the task again.'))
    return current


def delivery_review_prompt(root, token, report):
    cmd = callback(root, 'dispatch-verdict', token)
    ref = report['ref']
    work = ref['work']
    return f"""Two-axis review for ticket #{work['item_id']}, contract {work['contract_revision']},
attempt {work['attempt']}, result {ref['result_revision']}.
{manual_review.assessment_rules()}
Read the exact inputs by running {cmd} --outcome context. Its JSON contains the pinned
contract, result, Git diff, referenced artifacts, code-review packet and any independent findings.
Use the effective code-review instructions and resources in the packet. Inspect the original
request, the pinned diff and cited evidence. Save the two axes for display before deciding:
run {cmd} --outcome review with a JSON object on stdin in a quoted heredoc.
Its spec and standards fields map the given criterion IDs to objects with status, source,
quote and reason. The review callback records findings only and leaves every objective open.
For the verdict run {cmd} --outcome done (or --outcome not-done) with a short reason on stdin.
For a group append --accept ITEM_ID for each fully evidenced objective. Use {tr('English language')}."""


def save_verdict(conn, token, outcome, reason, *, accepted=None, root=None):
    if outcome in ('context', 'review'):
        if accepted is not None:
            raise ValueError(tr('Invalid delivery review'))
        assessment = reason
    else:
        reason = ' '.join(reason.split())
        if outcome not in ('done','not-done') or not 1 <= len(reason) <= 500:
            raise ValueError(tr('Give one short reason (up to 500 characters).'))
    external_checks_allowed(conn)
    expected = conn.execute('SELECT * FROM dispatch_reviews WHERE token=?', (token,)).fetchone()
    if not expected or not expected['work_ref']:
        raise ValueError(tr('The review changed. Check the task again.'))
    expected_job = selected_job(conn, expected['dispatch'])
    assignment = assignment_snapshot(conn, expected['dispatch'])
    report = read_delivery_review(conn, token)
    binding = Binding(**json.loads(expected['reviewer']))
    verify_caller(binding, caller_lineage())
    if outcome in ('context', 'review', 'done') and not expected['verdict']:
        if report and report['version'] != manual_review.REVIEW_VERSION:
            raise ValueError(tr('Start a new delivery review with current evidence rules'))
        if not report or report['base']['status'] != 'ready':
            raise ValueError(tr('Start a delivery review with a valid, nonempty Git diff'))
        if root is None:
            database, = (row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main')
            root = Path(database).parent
        manual_review.recheck_delivery(root, report)
        if outcome == 'review':
            assessed_axes = manual_review.review_assessment(report, assessment)
            encoded_axes = json.dumps(assessed_axes)
    verify(binding)
    verify_caller(binding, caller_lineage())
    with work_state.cutover_transaction(conn):
        row = conn.execute('SELECT * FROM dispatch_reviews WHERE token=?', (token,)).fetchone()
        current_job = selected_job(conn, expected['dispatch'])
        if (not row or assignment_snapshot(conn, expected['dispatch']) != assignment
                or any(row[k] != expected[k] for k in ('reviewer','dispatch','attempt','work_ref'))):
            raise work_state.StaleWork(tr('The review changed. Check the task again.'))
        # A concurrent copy may have already applied this exact verdict.
        if any(current_job[k] != expected_job[k] for k in expected_job.keys()
               if not (row['verdict'] and k in ('state','updated'))):
            raise work_state.StaleWork(tr('The review changed. Check the task again.'))
        work = work_state.decode_work(row['work_ref'])
        ref = work_state.ResultRef(work, work.result_revision)
        if outcome in ('context', 'review'):
            if row['verdict']:
                raise work_state.StaleWork(tr('The review changed. Check the task again.'))
            report = checked_delivery_review(conn, token, report)
            manual_review.check_delivery_material(conn, binding, ref, report)
            if outcome == 'context':
                return report
            report['axes'] = assessed_axes
            conn.execute("UPDATE delivery_reviews SET report=json_set(report,'$.axes',json(?)) WHERE token=?",
                         (encoded_axes, token))
            return report
        pairs = members(current_job)
        if accepted is None:
            if outcome == 'done' and len(pairs) > 1:
                raise ValueError(tr('Name each accepted objective'))
            accepted = (pairs[0][0],) if outcome == 'done' else ()
        if bool(accepted) != (outcome == 'done') or any(type(item) is not int for item in accepted):
            raise ValueError(tr('Name each accepted objective'))
        chosen = json.dumps(sorted(accepted))
        if row['verdict']:
            work_state.check_ref(conn, work)
            if (row['verdict'], row['reason'], row['accepted']) == (outcome, reason, chosen):
                return
            raise ValueError(tr('The review changed. Check the task again.'))
        if accepted:
            report = checked_delivery_review(conn, token, report)
            manual_review.check_delivery_material(conn, binding, ref, report)
            manual_review.require_review_proof(report, accepted)
        work_state.verdict(conn, ref, main=binding.key, accepted=tuple(accepted), reason=reason)
        conn.execute('UPDATE dispatch_reviews SET verdict=?,reason=?,accepted=? WHERE token=?',
                     (outcome, reason, chosen, token))


def worker_exited(conn, ticket, *, attempt=1):
    with work_state.transaction(conn):
        if not conn.execute('UPDATE work_jobs SET exited=1 WHERE work=? AND attempt=?',
                            (ticket,attempt)).rowcount:
            return
        work_state.release_reviewed_work(conn, ticket)
        conn.execute("""UPDATE dispatches SET state='stopped' WHERE ticket=? AND state IN ('launch','running','blocked')
                    AND EXISTS(SELECT 1 FROM work_jobs WHERE work=ticket AND revision IS NULL)""", (ticket,))


def callback(root, command, token):
    return shlex.join([str(CLI), command, '--state', str(root.resolve()), '--ticket', token])


def source_cwd(binding):
    live = verify(binding)
    cwd = Path(live.get('foreground_cwd') or live.get('cwd') or '')
    if live.get('workspace_id') != binding.workspace or not cwd.is_absolute() or not cwd.is_dir():
        raise ValueError(tr('Cannot verify the source worktree'))
    return str(project_root(cwd))


ACTIVE = ('review','question','launch','running','blocked','awaiting_review')


def members(job):
    """The (item id, text) pairs a dispatch carries; one for a classic dispatch."""
    try:
        value = job['members']
    except (IndexError, KeyError):
        value = None
    return [tuple(pair) for pair in json.loads(value)] if value else [(job['item'], job['task'])]


def combined_task(pairs):
    return pairs[0][1] if len(pairs) == 1 else '\n'.join('- ' + text for _, text in pairs)


def request(store, binding, root, *, plan=False, together=False, generation=None, bundle_sha256=None, selection=None):
    """Dispatch the selected tasks: one tab per task, or all of them in one tab."""
    if store.session != binding.key:
        raise work_state.StaleWork(tr('Reopen the panel in the linked conversation'))
    work_state.preflight(store.conn)
    cwd = source_cwd(binding)
    generation = work_state.assignment_generation(store.conn, main=binding.key, expected=generation)
    with work_state.assignment_window(store.conn, binding.key):
        return request_verified(store, binding, root, cwd, plan, together, generation, bundle_sha256, selection)


def request_verified(store, binding, root, cwd, plan, together, generation, bundle_sha256, selection):
    chosen = [i for i in store.items() if i['selected']]
    if not chosen:
        raise ValueError(tr('Select at least one task to dispatch'))
    groups = [chosen] if together else [[item] for item in chosen]
    # A wrapper killed before its finally block may leave a shell in the same tab.
    # Reclaim only reviewed work whose registered processes have actually exited.
    for row in store.conn.execute("""SELECT j.* FROM work_jobs j JOIN dispatches d ON j.work=d.ticket
            WHERE d.parent=? AND d.state IN ('blocked','awaiting_review')
            AND j.reviewed_revision=j.revision AND j.exited=0""", (binding.key,)).fetchall():
        if not assignment_alive(row):
            worker_exited(store.conn,row['work'],attempt=row['attempt'])
    tickets = []
    requests = {}
    with store.conn:
        store.conn.execute('BEGIN IMMEDIATE')
        work_state.require_assignment(store.conn, main=binding.key, generation=generation)
        if selection is not None and tuple((item['id'],item['text']) for item in store.items() if item['selected']) != selection:
            raise work_state.StaleWork(tr('Selection changed. Review the items and confirm again.'))
        scope, _ = work_state.owner_scope(store.conn, binding.key)
        frontier = {ref.item_id: ref for ref in work_state.frontier(store.conn, scope)}
        busy = set()
        for job in store.conn.execute('SELECT item,task,members FROM dispatches WHERE work_version=1 AND parent=? AND state IN (?,?,?,?,?,?)',
                                      (binding.key, *ACTIVE)):
            busy.update(item for item, _ in members(job))
        if any(item['id'] in busy for item in chosen):
            raise ValueError(tr('This task already has an active dispatch'))
        for group in groups:
            pairs = [(item['id'], item['text']) for item in group]
            items = [{key: item[key] for key in ('id','session','origin','source','text')} for item in group]
            for item in items:
                row = store.conn.execute('SELECT version FROM dispatch_item_versions WHERE item=?',
                                         (item['id'],)).fetchone()
                item['version'] = row[0] if row else 0
            work_state.require_dispatch_items(store.conn, items, scope, selected=True)
            graph = {item: graph_material(store.conn, scope, item) for item, _ in pairs}
            graph = {item: entry for item, entry in graph.items() if entry}
            if any(item not in frontier for item in graph):
                raise work_state.StaleWork(tr('Approved ticket dependencies are not current'))
            ticket, receipt = secrets.token_hex(20), secrets.token_hex(20)
            stable = len(pairs) == 1 and graph.get(pairs[0][0])
            if not plan and stable and not store.conn.execute('SELECT 1 FROM dispatches WHERE ticket=?',
                                                               (stable['work'],)).fetchone():
                ticket = stable['work']
            plans = [] if plan else ready_plans(store.conn, binding.key, pairs)
            bundles = {entry['bundle'] for entry in graph.values()}
            pins = set()
            if not plan:
                for item,text in pairs:
                    previous = store.conn.execute('''SELECT m.work FROM work_members m
                        JOIN dispatches d ON d.ticket=m.work WHERE m.item=? AND m.objective=? AND m.current=1
                        AND d.state IN ('retryable','failed','stopped')''',(item,text)).fetchone()
                    if previous:
                        prior, _ = prepared_request(store.conn,previous[0])
                        if prior:
                            pins.add(methods.MethodPin(**prior['pin']))
            for prior in plans:
                if not prior['pin']:
                    raise work_state.StaleWork(tr('The plan has no recorded method bundle'))
                pins.add(methods.MethodPin(**prior['pin']))
            bundles.update(pin.bundle_sha256 for pin in pins)
            if bundle_sha256 is not None:
                bundles.add(bundle_sha256)
            if len(bundles) > 1 or len(pins) > 1:
                raise work_state.StaleWork(tr('The selected work uses different method pins'))
            if pins:
                packet = methods.packet_for_pin(root,next(iter(pins)))
            else:
                bundle = next(iter(bundles)) if bundles else methods.default_bundle(root)
                packet = methods.packet(root,'implement-spec',bundle_sha256=bundle)
            try:
                store.conn.execute('INSERT INTO dispatches(parent,item,task,ticket,receipt,binding,cwd,plan,members,state,work_version) '
                                   "VALUES(?,?,?,?,?,?,?,?,?,'review',1)",
                                   (binding.key, pairs[0][0], combined_task(pairs), ticket, receipt,
                                    json.dumps(asdict(binding)), cwd, plan, json.dumps(pairs, ensure_ascii=False)))
            except sqlite3.IntegrityError as e:
                raise ValueError(tr('This task already has an active dispatch')) from e
            if not stable or ticket != stable['work']:
                work_state.assign(store.conn, binding.key, ticket, pairs,
                                  projection={item: entry['work'] for item,entry in graph.items()}, planning=plan)
            else:
                work_state.adopt_graph_ticket(store.conn,frontier[pairs[0][0]],generation)
            if not plan:
                store.conn.executemany('INSERT INTO graph_dispatch_members VALUES(?,?,?,?)',
                    ((ticket,item,entry['work'],work_state.encode(frontier[item])) for item,entry in graph.items()))
            snapshot = dict(version=1, ref=asdict(work_state.current_ref(store.conn,ticket)),
                            items=items, graph=[dict(entry,ref=asdict(frontier[item]))
                                                for item,entry in graph.items()],
                            plans=plans, pin=asdict(packet.pin), plan=bool(plan), receipt=receipt,
                            binding=asdict(binding), cwd=cwd)
            store.conn.execute('INSERT INTO dispatch_requests(work,snapshot) VALUES(?,?)',
                               (ticket,json.dumps(snapshot,ensure_ascii=False)))
            requests[ticket] = snapshot
            tickets.append((ticket, pairs))
    prompt = dispatch_prompt(binding, root, cwd, tickets, plan, requests)

    submitting = False

    observations = {}

    def before_submit():
        nonlocal submitting
        with work_state.cutover_transaction(store.conn):
            check_dispatch_files(observations)
            for ticket, _ in tickets:
                job = selected_job(store.conn,ticket)
                check_prepared(store.conn,job,requests[ticket],state='review')
        submitting = True

    try:
        for snapshot in requests.values():
            read_dispatch_packet(root,snapshot,observations=observations)
        if source_cwd(binding) != cwd:
            raise work_state.StaleWork(tr('Source worktree changed'))
        send(binding, prompt, before_submit=before_submit)
    except Exception as e:
        uncertain = submitting and not (isinstance(e,OSError) and e.errno in (errno.E2BIG,errno.ENOENT,errno.EACCES))
        state = 'review' if uncertain else 'failed'
        summary = tr('Delivery unconfirmed') + ' · ' + str(e) if uncertain else str(e)
        with store.conn:
            for ticket, _ in tickets:
                store.conn.execute("UPDATE dispatches SET state=?,summary=? WHERE ticket=? AND state='review'",
                                   (state,summary,ticket))
        raise
    if len(tickets) > 1:
        return tr('Sent {0} dispatches to the session agent for review').format(len(tickets))
    return tr('Sent to the session agent for review')


def configured_model(binding):
    """The Codex account's configured model, to suggest a valid id."""
    try:
        for line in (Path(binding.account)/'config.toml').read_text().splitlines():
            key, _, value = line.partition('=')
            if key.strip() == 'model':
                return value.strip().strip('"')
    except OSError:
        pass
    return None


def ready_plans(conn, owner, pairs):
    plans = conn.execute("""SELECT d.*,r.request,r.result,snapshot.snapshot,snapshot.approval FROM dispatches d
        JOIN work_jobs j ON j.work=d.ticket JOIN work_scopes s ON s.scope=j.scope
        JOIN work_results r ON r.work=j.work AND r.revision=j.revision AND r.kind='planned'
        LEFT JOIN dispatch_requests snapshot ON snapshot.work=d.ticket
        WHERE s.owner=? AND d.state='planned' AND d.work_version=1
        ORDER BY d.updated DESC,d.rowid DESC""", (owner,))
    needed = set(pairs)
    current = []
    for row in plans:
        overlap = needed.intersection(members(row))
        if overlap and current_plan(conn, row['request']):
            snapshot = json.loads(row['snapshot']) if row['snapshot'] else {}
            approval = json.loads(row['approval']) if row['approval'] else {}
            current.append(dict(ref=row['request'],result=row['result'],pin=snapshot.get('pin'),
                                documents=approval.get('documents',[])))
            needed.difference_update(overlap)
            if not needed:
                break
    return current


def graph_material(conn, scope, item):
    from . import actions

    row = conn.execute('''SELECT t.work,t.ticket,t.position,p.graph_sha256,p.generation,p.main,
            d.request,d.inputs,d.result,c.brief,c.objectives,c.method_pin,t.draft,m.objective
        FROM published_tickets t JOIN ticket_publications p ON p.draft=t.draft
        JOIN work_jobs j ON j.work=t.work
        JOIN work_members m ON m.work=t.work AND m.item=j.item
        LEFT JOIN planning_drafts d ON d.draft=p.draft AND d.revision=p.revision
        LEFT JOIN work_contracts c ON c.work=t.work AND c.revision=1
        WHERE p.scope=? AND j.scope=p.scope AND j.item=?''', (scope,item)).fetchone()
    if not row:
        return None
    if not row['request'] or not row['brief']:
        raise work_state.StaleWork(tr('Approved ticket contract changed'))
    draft = actions.decode(row['request'])
    material = json.loads(row['inputs'])
    approved = actions.ticket_result(row['result'])
    ticket = approved[row['position']]
    spec = next(doc for doc in material['documents'] if doc['path'] == ticket['spec'])
    approved_brief = '\n'.join([f"Spec: {ticket['spec']}",ticket['outcome'],
                               *('- '+criterion for criterion in ticket['criteria'])])
    mapped = next((entry['text'] for entry in material['items'] if entry['id'] == item),None)
    expected_text = mapped if 'item' in ticket else f"{ticket['id']} · {ticket['outcome']}"
    blockers = [dict(entry) for entry in conn.execute('''SELECT edge.blocker,t.ticket,t.draft
        FROM ticket_blockers edge LEFT JOIN published_tickets t ON t.work=edge.blocker
        WHERE edge.work=? ORDER BY edge.blocker''',(row['work'],))]
    if (draft.scope_id != scope or draft.owner_generation != row['generation']
            or draft.input_sha256 != actions.digest(row['inputs'])
            or row['graph_sha256'] != actions.digest(actions.encoded(approved))
            or ticket['id'] != row['ticket']
            or row['brief'] != approved_brief or row['objective'] != expected_text
            or ('item' in ticket and ticket['item'] != item)
            or json.loads(row['objectives']) != [[item,expected_text]] or row['method_pin'] is not None
            or any(entry['draft'] != row['draft'] for entry in blockers)
            or {entry['ticket'] for entry in blockers} != set(ticket['blockers'])):
        raise work_state.StaleWork(tr('Approved ticket contract changed'))
    return dict(work=row['work'], ticket=row['ticket'], brief=row['brief'], objectives=row['objectives'],
                publication=row['request'], approver=row['main'], contract_pin=row['method_pin'],
                bundle=draft.pin.bundle_sha256, spec=spec['path'], document=spec['sha256'],
                project=material['project'], criteria=ticket['criteria'], blockers=blockers)


def prepared_request(conn, ticket):
    row = conn.execute('SELECT snapshot,approval FROM dispatch_requests WHERE work=?',(ticket,)).fetchone()
    if row is None:
        return None, None
    snapshot = json.loads(row['snapshot'])
    if snapshot.get('version') != 1:
        raise work_state.StaleWork(tr('Unsupported dispatch request format'))
    return snapshot, json.loads(row['approval']) if row['approval'] else None


def dispatch_file_stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if path.resolve() != path or not stat.S_ISREG(info.st_mode):
        raise work_state.StaleWork(tr('Approved dispatch material changed'))
    return (info.st_dev,info.st_ino,info.st_mode,info.st_nlink,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def check_dispatch_files(observations):
    if any(dispatch_file_stamp(path) != stamp for path,stamp in observations.items()):
        raise work_state.StaleWork(tr('Approved dispatch material changed'))


def observe_dispatch_spec(project, name, observations, *, expected=None):
    from . import actions

    relative = Path(name)
    if not relative.parts or relative.is_absolute() or '..' in relative.parts:
        raise work_state.StaleWork(tr('Approved ticket spec changed'))
    path = project/relative
    stamp = dispatch_file_stamp(path)
    text = manual_review.review_file(project,name,budget=manual_review.CaptureBudget())
    digest = actions.digest(text) if text is not None else None
    if digest is None or (expected is not None and digest != expected):
        raise work_state.StaleWork(tr('Approved ticket spec changed'))
    if path in observations and observations[path] != stamp:
        raise work_state.StaleWork(tr('Approved dispatch material changed'))
    observations[path] = stamp
    return dict(path=name,sha256=digest)


def read_dispatch_packet(root, snapshot, *, approval=None, observations=None):
    if snapshot is None:
        raise work_state.StaleWork(tr('Prepare a new dispatch to approve its contract'))
    pin = methods.MethodPin(**snapshot['pin'])
    if pin.action != 'implement-spec' or not re.fullmatch('[0-9a-f]{64}',pin.bundle_sha256):
        raise work_state.StaleWork(tr('Unsupported dispatch request format'))
    bundle = root.resolve()/'methods'/'bundles'/pin.bundle_sha256
    manifest = bundle/'manifest.json'
    stamp = dispatch_file_stamp(manifest)
    packet = methods.packet_for_pin(root,pin)
    checked = {manifest:stamp}
    for name in (methods.PUBLIC_ENTRIES[pin.action], *(resource.path for resource in packet.resources)):
        for directory in ('original','effective'):
            path = bundle/directory/name
            checked[path] = dispatch_file_stamp(path)
    for entry in snapshot['graph']:
        if entry['project'] != snapshot['cwd']:
            raise work_state.StaleWork(tr('Source worktree changed'))
        observe_dispatch_spec(Path(entry['project']),entry['spec'],checked,expected=entry['document'])
    for context in [*snapshot['plans'],approval or {}]:
        for doc in context.get('documents',[]):
            observe_dispatch_spec(Path(snapshot['cwd']),doc['path'],checked,expected=doc['sha256'])
    check_dispatch_files(checked)
    if observations is not None:
        observations.update(checked)
    return packet


def check_prepared(conn, job, snapshot, *, approval=None, state=None):
    require_prepared(conn, job)
    if prepared_request(conn,job['ticket']) != (snapshot,approval):
        raise work_state.StaleWork(tr('Dispatch contract changed since preparation'))
    ref = work_state.WorkRef(**(approval or snapshot)['ref'])
    if ((state is not None and job['state'] != state)
            or (bool(job['plan']), job['receipt'], json.loads(job['binding']), job['cwd']) !=
                (snapshot['plan'], snapshot['receipt'], snapshot['binding'], snapshot['cwd'])
            or members(job) != [(item['id'],item['text']) for item in snapshot['items']]
            or job['task'] != combined_task(members(job)) or job['item'] != ref.item_id
            or (approval and any(job[key] != approval[key] for key in ('model','effort','brief')))):
        raise work_state.StaleWork(tr('Dispatch contract changed since preparation'))
    work_state.check_ref(conn,ref)
    work_state.require_dispatch_items(conn,snapshot['items'],ref.scope_id,selected=True)
    if snapshot['graph']:
        eligible = {entry.work_id: entry for entry in work_state.frontier(conn,ref.scope_id,dispatch=job['ticket'])}
        for entry in snapshot['graph']:
            recorded = work_state.WorkRef(**entry['ref'])
            current = ref if recorded.work_id == ref.work_id else recorded
            if (eligible.get(recorded.work_id) != current or (snapshot['plan']
                    and graph_material(conn,ref.scope_id,recorded.item_id) !=
                        {key:value for key,value in entry.items() if key != 'ref'})):
                raise work_state.StaleWork(tr('Approved ticket dependencies or contract changed'))
    for prior in snapshot['plans']:
        plan = work_state.decode_work(prior['ref'])
        row = conn.execute('''SELECT r.request,r.result,s.snapshot,s.approval FROM work_results r
            JOIN dispatch_requests s ON s.work=r.work WHERE r.work=? AND r.revision=? AND r.kind='planned' ''',
            (plan.work_id,plan.result_revision)).fetchone()
        proposal = json.loads(row['approval']) if row and row['approval'] else {}
        if (not row or tuple(row)[:2] != (prior['ref'],prior['result'])
                or proposal.get('documents',[]) != prior['documents']
                or json.loads(row['snapshot'])['pin'] != prior['pin'] or not current_plan(conn,prior['ref'])):
            raise work_state.StaleWork(tr('The proposed plan changed'))
    return ref


def execution_contract(job, snapshot):
    brief = job['brief'] or ''
    if snapshot['plans']:
        brief += '\n\nProposed plan approved at dispatch\n' + '\n\n'.join(
            plan['result'] for plan in snapshot['plans'])
    graph = {entry['ref']['item_id']:entry for entry in snapshot['graph']}
    objectives = []
    for item,text in members(job):
        if item in graph:
            entry = graph[item]
            text += f"\nGraph ticket: {entry['ticket']} · WorkID {entry['work']}\nSpec: {entry['spec']}"
            text += '\n\nAcceptance criteria:\n' + '\n'.join('- [ ] '+criterion for criterion in entry['criteria'])
        objectives.append((item,text))
    return brief, objectives


def packet_text(packet):
    return '\n\n'.join([f'Pinned {packet.action} · {packet.pin.bundle_sha256}', packet.instructions,
                          *(resource.path+'\n'+resource.content for resource in packet.resources)])


def dispatch_prompt(binding, root, cwd, tickets, plan, requests):
    """The request to the parent agent, with ready-to-run commands and Herdr references."""
    many = len(tickets) > 1
    lines = [f"Left Undone {'planning ' if plan else ''}dispatch request · worktree {cwd} · "
             f"{len(tickets)} ticket{'s' if many else ''}", '']
    for number, (ticket, pairs) in enumerate(tickets, 1):
        lines.append(f'[{number}] ' + ('These tasks go TOGETHER to one worker (one brief covering all):'
                                         if len(pairs) > 1 else 'Task:'))
        lines.extend(('    - ' + text) for _, text in pairs)
        command = callback(root, 'dispatch', ticket)
        lines.append('    Ticket command: ' + command)
        lines.append('    Read the exact method packet before preparing the brief: ' + command + ' --context')
        snapshot = requests[ticket]
        lines.append('    Pinned implement-spec bundle: ' + snapshot['pin']['bundle_sha256'])
        for entry in snapshot['graph']:
            lines.append(f"    Approved graph ticket {entry['ticket']} (WorkID {entry['work']}):")
            lines.extend('      ' + row for row in entry['brief'].splitlines())
        for prior in snapshot['plans']:
            lines.append('    Proposed plan selected for execution; include its decisions in the brief:')
            lines.extend('      ' + row for row in prior['result'].splitlines())
        lines.append('')
    if binding.kind == 'claude':
        models = 'haiku (simple, mechanical) · sonnet (normal coding) · opus (hard, risky or multi-step)'
        efforts = 'low · medium · high · xhigh · max'
        example = '--model opus --effort high' if plan else '--model haiku --effort low'
    else:
        model = configured_model(binding) or 'MODEL'
        models = f'a model id valid for this Codex account (configured: {model})'
        efforts = 'low · medium · high · xhigh'
        example = f'--model {model} --effort ' + ('high' if plan else 'low')
    policy = ('Planning: prefer the STRONGEST model and a high effort; a good plan saves the cheaper execution.'
              if plan else
              'Execution: prefer the WEAKEST model and lowest effort that can still do the task reliably;'
              ' go up only for hard, risky or multi-step work.')
    lines += [
        'Steps',
        '1. Review THIS conversation for what each worker needs (decisions, files, constraints, what was tried).',
        '   If a decision or acceptance criterion is missing, register the question and resolve it before launch:',
        "     <ticket command> --question <<'EOF'",
        '     <the question>',
        '     EOF',
        '   After the answer, continue with the same ticket.',
        '2. Choose model and effort per ticket. ' + policy,
        f'     --model  {models}',
        f'     --effort {efforts}',
        f"3. Launch each worker (one call per ticket{', ' + str(len(tickets)) + ' calls' if many else ''}):",
        f"     <ticket command> {example} <<'EOF'",
        '     <standalone brief>',
        '     EOF',
        '   It prints JSON {"tab","pane","worktree","model","effort"}. Tell the user the tab and pane.',
        '   Workers start in a new Herdr tab, in this worktree, account and CLI, with permissions bypassed,',
        '   and report back to the Left Undone panel by themselves.',
        '',
        'The brief must stand alone (the worker sees nothing of this conversation):',
        '  goal and why · exact files, paths and commands · scope and what NOT to touch',
        '  (other panes, the user\'s sessions, commits/pushes unless asked) · acceptance checks and how',
        '  to verify · report language (the user\'s language, plain words)' + (' · produce a plan only, no changes' if plan else ''),
        '  The controller attaches the pinned implement-spec instructions and resources.',
        '  Main reviews each objective against Spec and Standards, including shared checks for Together.',
        '  Request independent review when the approved risk calls for it.',
        '',
        'Herdr reference to copy into the brief when the worker must drive panes or agents:',
        '  herdr tab create --workspace W --cwd DIR --label NAME --no-focus   new tab (JSON: root_pane)',
        "  herdr pane run PANE 'command'                                        run a command in a pane",
        '  herdr pane read PANE --source visible                                read what the pane shows',
        "  herdr pane send-text PANE 'text' · herdr pane send-keys PANE Enter   type / press keys",
        '  herdr agent list · herdr agent get PANE                              agents, status, session IDs',
        '  herdr pane list --workspace W · herdr plugin pane close PANE         list panes / close a plugin pane',
        '  Rules: touch only panes you created; never run herdr server stop; Herdr has no atomic send,',
        '  so never resend a prompt that may have been delivered.',
        'Left Undone CLI (' + str(CLI) + '):',
        '  list · open --pane P --session UUID [--project DIR] · items --binding FILE · changes --binding FILE',
    ]
    if plan:
        lines.append('This is a PLANNING dispatch: each brief asks for a plan only; implementation waits for approval.')
    return '\n'.join(lines)


def selected_job(conn, token, worker=False):
    column = 'receipt' if worker else 'ticket'
    row = conn.execute(f'SELECT * FROM dispatches WHERE {column}=?', (token,)).fetchone()
    if not row or row['work_version'] != 1:
        raise ValueError(tr('Unknown dispatch'))
    return row


def review(conn, root, args, body):
    work_state.preflight(conn)
    job = selected_job(conn, args.ticket)
    binding = Binding(**json.loads(job['binding']))
    snapshot, _ = prepared_request(conn,job['ticket'])
    observations = {}
    if not body.strip():
        raise ValueError(tr('A standalone dispatch brief or question is required'))
    read_dispatch_packet(root,snapshot,observations=observations)
    documents = []
    if not args.question:
        for name in manual_review.review_file_references(body,'Spec'):
            documents.append(observe_dispatch_spec(Path(job['cwd']),name,observations))
    verify_caller(binding, caller_lineage())
    if source_cwd(binding) != job['cwd']:
        raise ValueError(tr('Source worktree changed'))
    if not args.question and not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,119}', v or '')
                                     for v in (args.model, args.effort)):
        raise ValueError(tr('The session agent must choose a model and effort'))
    with work_state.assignment_window(conn, binding.key):
        return review_verified(conn,root,args,body,job,binding,snapshot,observations,documents)


def dispatch_context(conn, root, ticket):
    work_state.preflight(conn)
    job = selected_job(conn,ticket)
    snapshot, _ = prepared_request(conn,ticket)
    binding = Binding(**json.loads(job['binding']))
    observations = {}
    packet = read_dispatch_packet(root,snapshot,observations=observations)
    verify_caller(binding,caller_lineage())
    if source_cwd(binding) != job['cwd']:
        raise work_state.StaleWork(tr('Source worktree changed'))
    with work_state.cutover_transaction(conn):
        check_dispatch_files(observations)
        check_prepared(conn,selected_job(conn,ticket),snapshot)
    return packet_text(packet)


def require_prepared(conn, job):
    generation, = conn.execute('SELECT request_generation FROM work_jobs WHERE work=?', (job['ticket'],)).fetchone()
    work_state.require_assignment(conn, main=job['parent'], generation=generation)


def review_verified(conn, root, args, body, job, binding, snapshot, observations, documents):
    with work_state.cutover_transaction(conn):
        check_dispatch_files(observations)
        current = selected_job(conn,args.ticket)
        check_prepared(conn,current,snapshot)
        if current['state'] not in ('review','question'):
            raise ValueError(tr('Dispatch already started or closed'))
        if args.question:
            conn.execute("UPDATE dispatches SET state='question',summary=? WHERE ticket=?", (body,args.ticket))
            if current['plan']:
                ref = work_state.current_ref(conn,args.ticket)
                work_state.emit(conn,ref.scope_id,'planner_question',
                    {'work':asdict(ref),'actor':binding.key,'text':body},
                    event_key='planner-question:'+secrets.token_hex(20))
            return tr('Waiting for you')
        conn.execute("UPDATE dispatches SET state='launch',summary='',model=?,effort=?,brief=? WHERE ticket=?",
                     (args.model,args.effort,body,args.ticket))
        approval = dict(ref=asdict(work_state.current_ref(conn,job['ticket'])),
                        model=args.model,effort=args.effort,brief=body,documents=documents)
        conn.execute('UPDATE dispatch_requests SET approval=? WHERE work=?',
                     (json.dumps(approval,ensure_ascii=False),job['ticket']))
    submitting = False
    try:
        result = herdr('tab','create','--workspace',binding.workspace,'--cwd',job['cwd'],
                       '--label','Dispatch · '+'+'.join(str(item) for item, _ in members(job)),'--no-focus')
        pane = result['root_pane']
        if (pane['workspace_id'] != binding.workspace or Path(pane['cwd']).resolve() != Path(job['cwd'])
                or pane['tab_id'] != result['tab']['tab_id']):
            raise ValueError(tr('Unexpected dispatch tab'))
        check_dispatch_files(observations)
        verify_caller(binding, caller_lineage())
        if source_cwd(binding) != job['cwd']:
            raise work_state.StaleWork(tr('Source worktree changed'))
        with work_state.cutover_transaction(conn):
            check_dispatch_files(observations)
            check_prepared(conn,selected_job(conn,args.ticket),snapshot,approval=approval,state='launch')
            conn.execute('UPDATE dispatches SET tab=?,pane=?,terminal=? WHERE ticket=?',
                         (pane['tab_id'], pane['pane_id'], pane['terminal_id'], args.ticket))
        # pane run accepts shell text and returns empty stdout. Quote every argument.
        command = callback(root, 'dispatch-worker', job['receipt'])
        submitting = True
        subprocess.run([os.environ.get('HERDR_BIN_PATH','herdr'),'pane','run',pane['pane_id'],command],
                       check=True, capture_output=True, text=True, timeout=20)
        return {'tab':pane['tab_id'], 'pane':pane['pane_id'], 'worktree':job['cwd'],
                'model':args.model, 'effort':args.effort}
    except Exception as e:
        uncertain = submitting and not (isinstance(e,OSError) and e.errno in (errno.E2BIG,errno.ENOENT,errno.EACCES))
        with conn:
            state = 'launch' if uncertain else 'failed'
            message = tr('Delivery unconfirmed') + ' · ' + str(e) if uncertain else str(e)
            conn.execute("UPDATE dispatches SET state=?,summary=? WHERE ticket=? AND state='launch'",
                         (state,message,args.ticket))
        raise


def begin_attempt(conn, job, token, *, prepared=None, observations=None):
    pid = os.getpid()
    started = process_stamp(pid)[1]
    transaction = work_state.cutover_transaction if prepared is not None else work_state.transaction
    with transaction(conn):
        require_prepared(conn, job)
        current = selected_job(conn, token, True)
        if any(current[k] != job[k] for k in ('ticket','brief','cwd','model','effort','binding','members','plan')):
            raise work_state.StaleWork(tr('The selected task changed'))
        ref = work_state.current_ref(conn, job['ticket'])
        work_state.check_ref(conn, ref)
        snapshot, approval = prepared if prepared is not None else prepared_request(conn,job['ticket'])
        if prepared is not None:
            check_dispatch_files(observations or {})
            if approval is None:
                raise work_state.StaleWork(tr('Prepare a new dispatch to approve its contract'))
            check_prepared(conn,current,snapshot,approval=approval,state='launch')
        if not conn.execute("UPDATE dispatches SET state='running' WHERE receipt=? AND state='launch'", (token,)).rowcount:
            raise ValueError(tr('Dispatch already started or closed'))
        brief, objectives = execution_contract(job,snapshot) if snapshot else (job['brief'],members(job))
        pin = json.dumps(snapshot['pin']) if snapshot else None
        conn.execute('INSERT INTO work_contracts(work,revision,brief,objectives,method_pin) VALUES(?,?,?,?,?)',
                     (ref.work_id, ref.contract_revision, brief, json.dumps(objectives),pin))
        conn.execute('UPDATE work_jobs SET assigned=?,wrapper_pid=?,wrapper_start=?,launched=? WHERE work=?',
                     (work_state.encode(ref), pid, started, time.time(), ref.work_id))
    return ref


def verify_launch_wrapper(job, binding):
    pane = herdr('pane','get',job['pane'])['pane']
    if (os.environ.get('HERDR_PANE_ID') != job['pane'] or pane['terminal_id'] != job['terminal']
            or pane['tab_id'] != job['tab'] or Path.cwd().resolve() != Path(job['cwd'])):
        raise ValueError(tr('Unexpected dispatch tab'))
    foreground = herdr('pane','process-info','--pane',job['pane'])['process_info']['foreground_processes']
    if pane['workspace_id'] != binding.workspace or os.getpid() not in {p['pid'] for p in foreground}:
        raise ValueError(tr('Unexpected dispatch tab'))
    if source_cwd(binding) != job['cwd']:
        raise work_state.StaleWork(tr('Source worktree changed'))


def stop_unstarted_wrapper(conn, token, error):
    with work_state.transaction(conn):
        conn.execute("UPDATE dispatches SET state='stopped',summary=? WHERE receipt=? AND state='launch'",
                     (str(error),token))


def worker(conn, root, token):
    work_state.preflight(conn)
    job = selected_job(conn, token, True)
    binding = Binding(**json.loads(job['binding']))
    prepared = prepared_request(conn,job['ticket'])
    observations = {}
    try:
        packet = read_dispatch_packet(root,prepared[0],approval=prepared[1],observations=observations)
    except (OSError,ValueError) as error:
        verify_launch_wrapper(job,binding)
        stop_unstarted_wrapper(conn,token,error)
        raise
    verify_launch_wrapper(job,binding)
    with ExitStack() as launching:
        launching.enter_context(work_state.assignment_window(conn, binding.key))
        try:
            ref = begin_attempt(conn, job, token, prepared=prepared,observations=observations)
        except (work_state.AssignmentFrozen,work_state.StaleWork) as error:
            # The verified wrapper is exiting before a provider claimed the launch.
            stop_unstarted_wrapper(conn,token,error)
            raise
        return run_provider(conn, root, job, token, binding, ref, launching, packet,
                            prepared=prepared,observations=observations)


def run_provider(conn, root, job, token, binding, ref, launching, packet=None, *, prepared=None, observations=None):
    env = os.environ.copy()
    env.pop('CODEX_THREAD_ID', None)
    env.pop('CLAUDECODE', None)
    name, value = account_variable(binding.kind, binding.account)
    if value is None:
        env.pop(name, None)
    else:
        env[name] = value
    if job['plan']:
        launch_marker = secrets.token_hex(16)
        env['LEFT_UNDONE_PLAN_INSTANCE'] = launch_marker
        def question_status(question):
            with work_state.transaction(conn):
                current = work_state.producer_ref(conn, ref, actor)
                if question:
                    work_state.emit(conn,current.scope_id,'planner_question',
                        {'work':asdict(current),'actor':actor,'text':question},
                        event_key='planner-question:'+secrets.token_hex(20))
                conn.execute("UPDATE dispatches SET state=?,summary=? WHERE receipt=? AND state IN ('running','blocked')",
                             ('blocked' if question else 'running', question, token))

        try:
            actor = None
            def on_child(proc):
                nonlocal actor
                if prepared is None:
                    actor = register_planner(conn,ref,proc,binding,launch_marker)
                else:
                    actor = register_planner(conn,ref,proc,binding,launch_marker,
                                             prepared=prepared,observations=observations)
                launching.close()

            snapshot, _ = prepared_request(conn,job['ticket'])
            if packet is None and snapshot:
                packet = read_dispatch_packet(root,snapshot)
            brief, objectives = execution_contract(job,snapshot) if snapshot else (job['brief'],members(job))
            plan_job = dict(job, brief=(brief or '')+('\n\n'+packet_text(packet) if packet else ''),
                            task='\n\n'.join(text for _,text in objectives), pinned=bool(packet))
            plan = dispatch_plan.run(binding.kind, plan_job, env, question_status, on_child=on_child)
            check_dispatch_files(observations or {})
            work_state.record_outcome(conn, ref, plan, actor=actor, kind='planned')
            notifications.wake_owner(root, conn, ref.work_id)
            print(plan, flush=True)
        except dispatch_plan.Clarification as error:
            question_status(str(error))
            with conn:
                conn.execute("UPDATE dispatches SET state='stopped' WHERE receipt=? AND state='blocked'",(token,))
            print(str(error), flush=True)
        except Exception as error:
            with conn:
                conn.execute("UPDATE dispatches SET state='failed',summary=? WHERE receipt=? AND state IN ('running','blocked')",
                             (str(error), token))
            raise
        finally:
            with conn:
                conn.execute("UPDATE dispatches SET state='stopped' WHERE receipt=? AND state IN ('running','blocked')", (token,))
        return
    argv = [binding.kind,'--model',job['model']]
    if binding.kind == 'codex':
        argv.extend(['--no-daemon','-c', 'model_reasoning_effort='+json.dumps(job['effort']),
                     '--dangerously-bypass-approvals-and-sandbox'])
    else:
        argv.extend(['--effort', job['effort'], '--permission-mode', 'bypassPermissions'])
    proc = None
    try:
        with ExitStack() as provider:
            with work_state.cutover_transaction(conn):
                check_dispatch_files(observations or {})
                if prepared:
                    check_prepared(conn,selected_job(conn,token,True),prepared[0],
                                   approval=prepared[1],state='running')
                work_state.check_ref(conn, ref)
                proc = provider.enter_context(subprocess.Popen([*argv,'--',startup_prompt(root,token)],
                                                              cwd=job['cwd'],env=env))
                start = process_stamp(proc.pid)[1]
                conn.execute('UPDATE work_jobs SET provider_pid=?,provider_start=? WHERE work=?',
                             (proc.pid,start,ref.work_id))
            launching.close()
            if proc.wait():
                raise RuntimeError(tr('Dispatch failed'))
    finally:
        if proc is None or proc.poll() is not None:
            worker_exited(conn, ref.work_id, attempt=ref.attempt)


def register_planner(conn, ref, proc, binding, launch_marker, *, prepared=None, observations=None):
    identity = planner_identity(proc, binding, launch_marker)
    actor = 'child:' + json.dumps(identity, sort_keys=True)
    with work_state.cutover_transaction(conn):
        work_state.check_ref(conn, ref)
        work_state.require_assignment(conn, main=binding.key, generation=ref.owner_generation)
        if prepared:
            check_dispatch_files(observations or {})
            check_prepared(conn,selected_job(conn,ref.work_id),prepared[0],
                           approval=prepared[1],state='running')
        conn.execute('UPDATE work_jobs SET actor=?,identity=? WHERE work=?', (actor, json.dumps(identity), ref.work_id))
    return actor


def planner_identity(proc, binding, launch_marker):
    """The provider owns the write end of this wrapper's private stdout pipe."""
    procdir = Path('/proc') / str(proc.pid)
    parent, start = process_stamp(proc.pid)
    channel = os.fstat(proc.stdout.fileno())
    if parent != os.getpid():
        raise ValueError(tr('Unverified dispatch worker'))
    # Immediately after Popen, procfs can still show the inherited environment.
    # Read the account only from the environment passed to this particular exec.
    marker = b'LEFT_UNDONE_PLAN_INSTANCE=' + launch_marker.encode()
    deadline = time.monotonic() + 1
    while True:
        entries = (procdir / 'environ').read_bytes().split(b'\0')
        if marker in entries:
            break
        if proc.poll() is not None or time.monotonic() >= deadline:
            raise ValueError(tr('Unverified dispatch worker'))
        time.sleep(0.005)
    output = (procdir / 'fd/1').stat()
    name, value = account_variable(binding.kind, binding.account)
    prefix = name.encode() + b'='
    accounts = [entry[len(prefix):] for entry in entries if entry.startswith(prefix)]
    if (process_stamp(proc.pid) != (parent,start) or not os.path.samestat(channel,output)
            or accounts != ([os.fsencode(value)] if value is not None else [])):
        raise ValueError(tr('Unverified dispatch worker'))
    return dict(pid=proc.pid, started=start, account=binding.account, kind=binding.kind,
                    channel=[channel.st_dev, channel.st_ino])


def startup_prompt(root, token):
    return ('Register this new worker before starting work. Run this command and follow the brief it returns:\n'
            + callback(root,'dispatch-register',token))


def worker_brief(root, job, token, contract=None, packet=None):
    cmd = callback(root,'dispatch-report',token)
    brief = job['brief'] if contract is None else contract[0]
    objectives = job['task'] if contract is None else '\n\n'.join(text for _,text in contract[1])
    method = '\n\n'+packet_text(packet) if packet else ''
    return f"""You are the fresh sub-agent for this Left Undone task:
{objectives}

Parent agent's brief:
{brief}{method}

Confirm your understanding, scope and verification plan in a short backbrief. If a decision is
missing, use the blocked report below. Implement this assignment in this worktree yourself.
Keep dispatch, review, worktrees, commits, merges and PRs under the Main's control.

Work in {job['cwd']}. Before finishing, report back to the origin panel using
{cmd} --outcome done with a concise summary on standard input (quoted heredoc).
Describe changes, verification and remaining limitations. If work remains or you need input,
use --outcome blocked with the exact blocker/question. Continue in this tab after a reply.
For a project-relative proof file, add one Evidence: path line to the report.
Only report done once the requested work is complete. Each report returns a result revision.
For the next report pass --previous-result N using the revision printed by your previous callback."""


def original_greeting(path, kind, greeting):
    """Match a provider's first native user turn, excluding inherited or sidechain messages."""
    with path.open() as stream:
        for line in stream:
            if not line.endswith('\n'):
                break
            row = json.loads(line)
            if kind == 'codex':
                payload = row.get('payload', {})
                if row.get('type') == 'session_meta' and payload.get('forked_from_id'):
                    return False
                if row.get('type') == 'event_msg' and payload.get('type') == 'user_message':
                    return payload.get('message') == greeting
            elif row.get('type') == 'user' and not row.get('isMeta') and not row.get('isSidechain'):
                content = row.get('message', {}).get('content')
                if isinstance(content, list):
                    content = '\n'.join(part['text'] for part in content if part.get('type') == 'text')
                return content == greeting
    return False


def check_startup_history(binding, greeting, launched):
    history = Path(binding.history)
    if not original_greeting(history, binding.kind, greeting):
        raise ValueError(tr('Unverified dispatch worker'))
    # A fork or a replay of the registration command must not inherit the original launch.
    account = Path(binding.account)
    logs = ((account/'sessions').rglob('rollout-*.jsonl') if binding.kind == 'codex'
            else (account/'projects').glob('*/*.jsonl'))
    for other in logs:
        if other != history and other.stat().st_mtime >= launched-1 and original_greeting(other, binding.kind, greeting):
            raise ValueError(tr('Unverified dispatch worker'))


def assignment_snapshot(conn, ticket):
    return conn.execute('SELECT assigned,wrapper_pid,wrapper_start,identity,actor,launched,exited,provider_pid,provider_start '
                        'FROM work_jobs WHERE work=?', (ticket,)).fetchone()


def registration_candidate(job, assignment):
    parent = Binding(**json.loads(job['binding']))
    lineage = caller_lineage()
    if not assignment['assigned'] or lineage.get(assignment['wrapper_pid']) != assignment['wrapper_start']:
        raise ValueError(tr('Unverified dispatch worker'))
    provider = assignment['provider_pid']
    if not provider or lineage.get(provider) != assignment['provider_start']:
        raise ValueError(tr('Unverified dispatch worker'))
    # caller_lineage is ordered from the callback toward init. A shim may exec the
    # native provider or spawn it, but a sibling of the launched process cannot register.
    process_chain = list(lineage)
    if process_chain.index(provider) >= process_chain.index(assignment['wrapper_pid']):
        raise ValueError(tr('Unverified dispatch worker'))
    options, _ = candidates()
    matches = [b for b in options if (b.kind,b.account,b.workspace,b.pane,b.terminal) ==
               (parent.kind,parent.account,parent.workspace,job['pane'],job['terminal'])
               and b.key != parent.key and lineage.get(b.pid) == b.started
               and process_chain.index(b.pid) <= process_chain.index(provider)]
    if len(matches) != 1:
        raise ValueError(tr('Unverified dispatch worker'))
    binding, = matches
    verify_caller(binding, lineage)
    verify(binding)
    return binding


def external_checks_allowed(conn):
    if conn.in_transaction:
        raise RuntimeError('External identity checks require a connection outside a transaction')


def register_worker(conn, root, token):
    external_checks_allowed(conn)
    work_state.preflight(conn)
    job = selected_job(conn, token, True)
    assignment = assignment_snapshot(conn, job['ticket'])
    if (job['plan'] or job['state'] != 'running' or not assignment['assigned']
            or assignment['identity'] or assignment['exited']):
        raise ValueError(tr('Unverified dispatch worker'))
    ref = work_state.decode_work(assignment['assigned'])
    snapshot, approval = prepared_request(conn,job['ticket'])
    observations = {}
    packet = read_dispatch_packet(root,snapshot,approval=approval,observations=observations) if snapshot else None
    binding = registration_candidate(job, assignment)
    check_startup_history(binding, startup_prompt(root,token), assignment['launched'])
    verify(binding)
    with work_state.transaction(conn):
        require_prepared(conn, job)
        if selected_job(conn, token, True) != job or assignment_snapshot(conn, job['ticket']) != assignment:
            raise work_state.StaleWork('Worker registration changed')
        work_state.check_ref(conn, ref)
        check_dispatch_files(observations)
        if snapshot and prepared_request(conn,job['ticket']) != (snapshot,approval):
            raise work_state.StaleWork(tr('Dispatch contract changed since preparation'))
        if approval and any(job[key] != approval[key] for key in ('model','effort','brief')):
            raise work_state.StaleWork(tr('Dispatch contract changed since preparation'))
        conn.execute('UPDATE work_jobs SET actor=?,identity=? WHERE work=?',
                     (binding.key,json.dumps(asdict(binding)),ref.work_id))
    return worker_brief(root,job,token,execution_contract(job,snapshot) if snapshot else None,packet)


def report(conn, token, outcome, text, *, previous_result=None):
    external_checks_allowed(conn)
    if outcome not in ('blocked','done'):
        raise ValueError(tr('Invalid dispatch outcome'))
    try:
        return current_report(conn,token,outcome,text,previous_result)
    except ValueError:
        # A callback can cross the cutover while it is checking the old process.
        from .worker_handoff import archive_retired_report
        archive_retired_report(conn,token,outcome,text,previous_result)
        archive_replaced_execution(conn,token,outcome,text,previous_result)
        raise


def replaced_execution(conn, token):
    return conn.execute('''SELECT d.ticket FROM dispatches d JOIN work_jobs j ON j.work=d.ticket
        WHERE d.receipt=? AND d.plan=0 AND j.identity IS NOT NULL AND j.assigned IS NOT NULL
            AND EXISTS(SELECT 1 FROM graph_dispatch_members old
                JOIN work_members previous ON previous.item=old.item AND previous.work=d.ticket AND previous.current=0
                JOIN work_members active ON active.item=old.item AND active.current=1
                JOIN graph_dispatch_members next ON next.dispatch=active.work AND next.work=old.work AND next.item=old.item
                JOIN work_jobs successor ON successor.work=next.dispatch AND successor.scope=j.scope
                WHERE old.dispatch=d.ticket)''',(token,)).fetchone()


def archive_replaced_execution(conn, token, outcome, text, previous):
    retired = replaced_execution(conn,token)
    if not retired:
        return
    assignment = assignment_snapshot(conn,retired[0])
    binding, assigned = verify_report_caller(assignment)
    with work_state.transaction(conn):
        if replaced_execution(conn,token) != retired or assignment_snapshot(conn,retired[0]) != assignment:
            raise work_state.StaleWork('Worker assignment changed during verification')
        work_state.retain_late_report(conn,work_state.encode(assigned),binding.key,previous,outcome,text)
    raise work_state.StaleWork('Report retained in the retired attempt history')


def verify_report_caller(assignment):
    binding = Binding(**json.loads(assignment['identity']))
    assigned = work_state.decode_work(assignment['assigned'])
    lineage = caller_lineage()
    wrapper = assignment['wrapper_pid']
    if (binding.key != assignment['actor'] or not assignment['provider_pid']
            or (assigned.attempt == 1 and (not wrapper or lineage.get(wrapper) != assignment['wrapper_start']))
            or lineage.get(assignment['provider_pid']) != assignment['provider_start']):
        raise ValueError(tr('Unverified dispatch worker'))
    verify_caller(binding, lineage)
    verify(binding)
    return binding, assigned


def current_report(conn, token, outcome, text, previous_result):
    job = selected_job(conn, token, True)
    assignment = assignment_snapshot(conn, job['ticket'])
    if job['plan'] or not assignment['identity'] or assignment['exited']:
        raise ValueError(tr('Unverified dispatch worker'))
    assigned = work_state.decode_work(assignment['assigned'])
    expected_ref = work_state.current_ref(conn,assigned.work_id)
    binding, _ = verify_report_caller(assignment)
    actor = binding.key
    with work_state.transaction(conn):
        current = work_state.current_ref(conn, assigned.work_id)
        current_job = selected_job(conn,token,True)
        if (assignment_snapshot(conn,job['ticket']) != assignment or
                any(current_job[k] != job[k] for k in job.keys() if k not in ('state','summary','updated','parent'))):
            raise work_state.StaleWork('Worker assignment changed during verification')
        ref = replace(assigned, result_revision=previous_result, owner_generation=current.owner_generation)
        previous_revision, = conn.execute("""SELECT MAX(revision) FROM work_results WHERE work=?
            AND json_extract(request,'$.value.attempt')=? AND revision<?""",
            (current.work_id,current.attempt,current.result_revision)).fetchone()
        if (current.result_revision and previous_result == previous_revision
                and current == replace(ref,result_revision=current.result_revision)
                and expected_ref in (ref,current) and current_job['summary'] == text
                and current_job['state'] in (('awaiting_review','accepted') if outcome == 'done' else ('blocked',))):
            work_state.check_ref(conn, current)
            delivered = conn.execute('SELECT request,actor,kind,result FROM work_results WHERE work=? AND revision=?',
                                     (current.work_id,current.result_revision)).fetchone()
            if (delivered and replace(work_state.decode_work(delivered[0]), owner_generation=current.owner_generation)==current
                    and tuple(delivered)[1:] == (actor,outcome,text)):
                return current.result_revision
        if (current != replace(expected_ref,owner_generation=current.owner_generation)
                or any(current_job[k]!=job[k] for k in ('state','summary','updated'))):
            raise work_state.StaleWork('Worker assignment changed during verification')
        return work_state.record_outcome(conn, ref, text, actor=actor, kind=outcome).result_revision


def main(command, argv):
    parser = argparse.ArgumentParser(prog='left-undone '+command)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--ticket', required=True)
    if command == 'dispatch':
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--question', action='store_true')
        mode.add_argument('--context', action='store_true')
        parser.add_argument('--model')
        parser.add_argument('--effort')
    elif command == 'dispatch-report':
        parser.add_argument('--previous-result', type=int)
        parser.add_argument('--outcome', required=True, choices=['blocked','done'])
    elif command == 'dispatch-verdict':
        parser.add_argument('--accept', type=int, action='append')
        parser.add_argument('--outcome', required=True, choices=['done','not-done','review','context'])
    args = parser.parse_args(argv)
    with closing(sqlite3.connect((args.state/'state.db').resolve().as_uri()+'?mode=rw', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        setup(conn)
        if command == 'dispatch-worker':
            return worker(conn,args.state,args.ticket)
        if command == 'dispatch-register':
            print(register_worker(conn,args.state,args.ticket))
            return
        if command == 'dispatch' and args.context:
            print(dispatch_context(conn,args.state,args.ticket))
            return
        if command == 'dispatch-verdict' and args.outcome == 'context':
            print(json.dumps(save_verdict(conn, args.ticket, 'context', None, accepted=args.accept,
                                          root=args.state), ensure_ascii=True))
            return
        if command == 'dispatch-verdict' and args.outcome == 'review':
            body = sys.stdin.read(ASSESSMENT_STDIN_CHARS + 1)
            if len(body) > ASSESSMENT_STDIN_CHARS:
                raise ValueError(tr('Review assessment exceeds the 1048576-character stdin limit'))
            save_verdict(conn, args.ticket, 'review', json.loads(body), accepted=args.accept, root=args.state)
            return
        body = sys.stdin.read(16001).strip()
        if not body or len(body)>16000:
            raise ValueError(tr('Provide 1 to 16000 characters on stdin'))
        if command == 'dispatch':
            print(json.dumps(review(conn,args.state,args,body),ensure_ascii=False))
        elif command == 'dispatch-verdict':
            save_verdict(conn, args.ticket, args.outcome, body, accepted=args.accept, root=args.state)
        else:
            revision = report(conn,args.ticket,args.outcome,body,previous_result=args.previous_result)
            if args.outcome == 'done':
                ticket, = conn.execute('SELECT ticket FROM dispatches WHERE receipt=?', (args.ticket,)).fetchone()
                notifications.wake_owner(args.state, conn, ticket)
            print(revision)


def check_tabs(conn, session, workspace):
    active = conn.execute("SELECT terminal,ticket,attempt,wrapper_pid,wrapper_start,provider_pid,provider_start,identity FROM dispatches "
                          "JOIN work_jobs ON work=ticket WHERE work_version=1 AND parent=? AND tab IS NOT NULL "
                          "AND exited=0 AND state IN ('launch','running','blocked','awaiting_review')", (session,)).fetchall()
    if not active:
        return
    try:
        panes = herdr('pane','list','--workspace',workspace)['panes']
        present = {p['terminal_id'] for p in panes}
    except (KeyError,OSError,ValueError,RuntimeError,subprocess.SubprocessError):
        return
    for job in active:
        if job['terminal'] in present:
            continue
        if not assignment_alive(job):
            worker_exited(conn, job['ticket'], attempt=job['attempt'])


def assignment_alive(job):
    identity = json.loads(job['identity'] or '{}')
    processes = [(job['wrapper_pid'],job['wrapper_start']), (job['provider_pid'],job['provider_start']),
                 (identity.get('pid'),identity.get('started'))]
    return any(same_process(pid,start) for pid,start in processes if pid)


def same_process(pid, start):
    try:
        return process_stamp(pid)[1] == start
    except (FileNotFoundError, ProcessLookupError):
        return False
    except PermissionError:
        return True
