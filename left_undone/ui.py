"""Small curses view; keyboard actions also usable by integration tests."""
import curses
import json
import os
import signal
import subprocess
import sys
import time
from tempfile import TemporaryFile
from . import actions, dispatch, documents, manual_review, notifications, work_state
from .ui_layout import Layout, wrap_text
from pathlib import Path
from .language import collector_status, load_language, preference_root, toggle_language, tr
from .exchange import export_project, import_choices, import_selected
from .runtime import send, send_selected, queue, queue_selected, QueueOffer
from .projects import project_store
from .ui_layout import (MouseInput, import_layout, panel_layout, picker_layout, terminal_text,
                        confirmation_layout, queue_confirmation_layout, done_confirmation_layout, readable_panel_layout, project_label,
                        conversation_layout, choice_layout, dispatch_choice_layout, close_choice_layout)
from .collection_request import request_collection


def page_items(items,page,size=26):return items[page*size:(page+1)*size]


class DoneOffer(RuntimeError):
    def __init__(self,chosen):
        super().__init__(tr('Confirm completion of selected items'))
        self.items=tuple((item['id'],item['text']) for item in chosen)


def confirm_done(store,offer):
    with store.conn:
        store.conn.execute('BEGIN IMMEDIATE')
        current={item['id']:item for item in store.items()}
        if any(item_id not in current or not current[item_id]['selected'] or
               current[item_id]['text']!=text for item_id,text in offer.items):
            raise RuntimeError(tr('Selection changed. Review the items and confirm again.'))
        return store.done([item_id for item_id,_ in offer.items])


class DispatchOffer:
    """Several tasks selected: ask whether each gets its own tab or all share one."""
    def __init__(self, chosen, plan, generation):
        self.selection = tuple((item['id'],item['text']) for item in chosen)
        self.count = len(self.selection)
        self.plan = plan
        self.generation = generation


class CloseOffer:
    """Closing asks for confirmation and offers to export first."""


def open_monitor(root,binding,binding_file):
    """Open the agents monitor in a split below this panel, or focus it."""
    from .runtime import herdr, PLUGIN
    mapping=root/(binding.key+'.agents.json')
    try:old=json.loads(mapping.read_text())
    except (OSError,ValueError):old=None
    if old:
        try:live=herdr('pane','current','--pane',old['pane'])['pane']
        except RuntimeError:live={}
        if live.get('terminal_id')==old.get('terminal'):
            herdr('plugin','pane','focus',old['pane'])
            return tr('Agents monitor focused.')
    below=os.environ.get('HERDR_PANE_ID') or binding.pane
    result=herdr('plugin','pane','open','--plugin',PLUGIN,'--entrypoint','agents','--placement','split',
                 '--target-pane',below,'--direction','down','--no-focus',
                 '--env','LEFT_UNDONE_BINDING='+str(binding_file),'--env','LEFT_UNDONE_STATE_DIR='+str(root))
    info=result.get('plugin_pane',result).get('pane') or {}
    if info.get('pane_id'):
        tmp=mapping.with_suffix('.tmp.'+str(os.getpid()))
        tmp.write_text(json.dumps({'pane':info['pane_id'],'terminal':info.get('terminal_id')}));tmp.replace(mapping)
    return tr('Agents monitor opened below.')


def handle_key(key,store,visible,submit):
    if len(key)==1 and 'a'<=key<='z':
        index=ord(key)-ord('a')
        if index<len(visible):store.toggle(visible[index]['id'])
    elif key=='1':return tr('Sent: {0}. Items stay open until completed.').format(send_selected(store,submit))
    elif key=='2':
        chosen=[i for i in store.items() if i['selected']]
        if chosen:raise DoneOffer(chosen)
        return tr('No item selected.')
    return ''


def handle_action(action,store,visible,submit):
    if not action:return ''
    kind,value=action
    if kind=='item':
        if any(i['id']==value for i in store.items()):store.toggle(value)
    elif kind=='key':return handle_key(value,store,visible,submit)
    return ''


def configure(win):
    try:curses.curs_set(0)
    except curses.error:pass
    win.keypad(True);win.timeout(300)
    try:
        curses.mouseinterval(150)
        curses.mousemask(curses.BUTTON1_PRESSED|curses.BUTTON1_RELEASED|curses.BUTTON1_CLICKED|
                         curses.BUTTON4_PRESSED|getattr(curses,'BUTTON5_PRESSED',0))
    except curses.error:pass


def put(win,y,text,attr=0,x=0):
    h,w=win.getmaxyx()
    if 0<=y<h and 0<=x<w-1:
        safe=terminal_text(text)
        try:win.addstr(y,x,safe,attr)
        except curses.error:pass


def render(win,layout):
    styles={'normal':0,'title':curses.A_BOLD,'selected':curses.A_REVERSE|curses.A_BOLD,'button':curses.A_REVERSE,'dim':curses.A_DIM}
    win.erase()
    for line in layout.lines:put(win,line.y,line.text,styles[line.style],line.x)
    win.refresh()


def input_action(key,mouse,layout):
    if key==curses.KEY_MOUSE:
        try:
            _,x,y,_,mask=curses.getmouse()
            return mouse.event(x,y,mask,layout)
        except curses.error:return None
    if key=='\x1b':return ('close',None)
    if key==curses.KEY_RIGHT:return ('next',None)
    if key==curses.KEY_LEFT:return ('prev',None)
    if isinstance(key,str):return ('key',key)
    return None


def pick_imports(win, choices, project, title=None, hint=None):
    selected = set()
    mouse = MouseInput()
    page = 0
    while True:
        height, width = win.getmaxyx()
        layout = import_layout(choices, selected, width, height, page, project, title, hint)
        page = layout.page
        mouse.sync(layout)
        render(win, layout)
        try:
            key = win.get_wch()
        except curses.error:
            continue
        action = input_action(key, mouse, layout)
        if not action:
            continue
        kind, value = action
        if kind == 'close':
            return None
        if kind in ('prev', 'next'):
            page = max(0, min(layout.pages - 1, page + (1 if kind == 'next' else -1)))
        if action == ('key', '1') and any(target.action == action for target in layout.targets):
            return [choice['id'] for choice in choices if choice['id'] in selected]
        if kind == 'key' and len(value) == 1 and 'a' <= value <= 'z':
            index = ord(value) - ord('a')
            if index < len(layout.visible) and not layout.visible[index]['imported']:
                kind, value = 'item', layout.visible[index]['id']
        if kind == 'item':
            if value in selected:
                selected.remove(value)
            else:
                selected.add(value)


def dispatch_reports(win, db):
    def content():
        for job in dispatch.records(db.conn,db.session):
            header = ' · '.join(filter(None, [tr(dispatch.STATES[job['state']]), job['tab'], job['model'], job['effort']]))
            yield from (job['task'], header, job['summary'])
            scope = db.conn.execute('SELECT scope FROM work_jobs WHERE work=?',(job['work_id'],)).fetchone()
            if scope:
                for question in work_state.planner_questions(db.conn,scope[0],job['work_id']):
                    yield tr('Planning question') + ' · ' + question
            for prior in dispatch.report_history(db.conn,job['dispatch_id'],db.session):
                if prior['result']!=job['summary']:
                    yield f"{tr('Report revision')} {prior['revision']} · {prior['result']}"
            for notice in notifications.history(db.conn, job['dispatch_id'], db.session):
                yield ' · '.join([tr('Dispatch event {0}').format(notice['event']), *notifications.labels(notice)])
                if notice['delivery'] in ('uncertain','submitted'):
                    recipient=notice['recipient']
                    identity=notice['recipient_profile']
                    detail=(f"{identity['kind']} · {identity['account']} · {identity['session']}" if identity
                            else tr('Profile details unavailable'))
                    yield f"{tr('Original recipient')} · {recipient} · {detail} · {tr('Generation')} {notice['recipient_generation']}"
                if notice['receipt']:
                    yield tr('Transport receipt {0}').format(notice['receipt'])
                if notice['delivery_error']:
                    yield tr(notice['delivery_error'])
                if notice['curation'] != 'unavailable' and notice['curation_error']:
                    yield notice['curation_error']
            yield ''
    report_view(win,tr('Dispatch reports'),content,'R')


def report_view(win,title,content,shortcut,*,review_options=None,start_review=None):
    offset = 0
    notice = ''
    mouse = MouseInput()
    while True:
        height,width = win.getmaxyx()
        layout = Layout(width,height)
        lines = []
        for value in content():
            lines.extend(wrap_text(value,max(1,width-2)) if value else [''])
        options = review_options() if review_options else []
        size = max(1,height-3-int(bool(options))-int(bool(notice)))
        offset = max(0,min(offset,max(0,len(lines)-size)))
        layout.add(0,0,title,'title')
        for y,line in enumerate(lines[offset:offset+size],1):
            layout.add(y,0,line)
        if notice:
            layout.add(height-2-int(bool(options)),0,notice,'dim')
        if options:
            layout.add(height-2,0,tr('[Review delivery]'), 'button', action=('delivery',None))
        layout.add(height-1,0,'[<]',action=('prev',None))
        layout.add(height-1,4,'[>]',action=('next',None))
        layout.add(height-1,8,tr('[Close]'),action=('close',None))
        mouse.sync(layout);render(win,layout)
        try:key=win.get_wch()
        except curses.error:continue
        action=input_action(key,mouse,layout)
        if action==('close',None) or key==shortcut:return
        if options and (action==('delivery',None) or key in ('\r','\n',curses.KEY_ENTER)):
            try:
                start_review(options)
                notice = ''
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
                notice = str(exc)
        if action==('next',None) or key==curses.KEY_DOWN:offset+=size
        if action==('prev',None) or key==curses.KEY_UP:offset-=size


def handoff_preview(job, db):
    if not job:
        return
    cp = job['checkpoint']['value']
    event = db.conn.execute("SELECT payload FROM work_events WHERE scope=? AND seq=? AND kind='freeze'",
                            (cp['scope_id'], cp['event_seq'])).fetchone()
    initial = json.loads(event[0])['payload']
    yield tr('At checkpoint')+' · '+str(cp['event_seq'])
    if job.get('target_kind'):
        yield f"{job['target_kind']} · {job['target_account']}"
    if job.get('binding'):
        target=job['binding']
        yield f"{tr('Verified candidate')} · {target['session']} · PID {target['pid']} · {target['started']}"
    if 'presented' not in job and 'through' in job:
        yield tr('Presented revision')+' · '+str(job['through'])
    for label,key in (('Presented revision','presented'),('Accepted revision','accepted')):
        if key in job:
            yield tr(label)+' · '+str(job[key])
    yield from job.get('gaps',[])
    if job.get('recovered'):
        yield tr('Recovered operation')
        for item in job['recovered']['items']:
            yield f"#{item['id']} · {tr(item['status'].capitalize())} · {item['text']}"
        for result in job['recovered']['results']:
            yield f"{result['kind']} · {result['result']}"
    for item in initial['items']:
        yield f"#{item['id']} · {tr(item['status'].capitalize())} · {item['text']}"
    jobs = {work['work']:work for work in initial['jobs']}
    for change in job['changes']:
        if change['kind'] == 'dispatch':
            work = change['job']
            jobs[work['work']] = work
    if jobs:
        yield tr('Dispatches')
    for work in jobs.values():
        yield f"#{work['item']} · {work['task']} · {tr(dispatch.STATES.get(work['state'], work['state']))}"
        if work['summary']:
            yield work['summary']
    yield tr('Changes since checkpoint')
    for change in job['changes']:
        kind = change['kind']
        if kind == 'dispatch':
            work = change['job']
            yield f"#{work['item']} · {tr(dispatch.STATES.get(work['state'],work['state']))} · {work['summary']}"
        elif kind == 'closure':
            yield f"#{change['item']} · {change['reason']} · {change['evidence']}"
        elif kind == 'date':
            yield f"#{change['item']} · {tr('Creation date')} · {change['created_at']}"
        elif 'item' in change:
            label = tr('Removed') if kind == 'removed' else tr(change['status'].capitalize())
            yield f"#{change['item']} · {label} · {change['text']}"
        elif kind == 'result':
            yield f"#{change['work']['item_id']} · {change['result']}"
        elif kind == 'verdict':
            yield f"#{change['work']['item_id']} · {change['reason']}"
        else:
            yield f"{kind} · {change.get('owner', '')}"


def review_base(win, ref, previous=''):
    return text_prompt(win,tr('Git review base · Enter to confirm · Esc to cancel'),
                       tr('Ticket {0} · contract {1} · attempt {2} · result {3}').format(
                           ref.item_id,ref.contract_revision,ref.attempt,ref.result_revision),previous)


def text_prompt(win,title,hint,previous='',*,optional=False):
    value = previous
    while True:
        win.erase()
        _, width = win.getmaxyx()
        put(win, 0, title)
        put(win, 1, hint)
        put(win, 2, wrap_text('> ' + value, max(1, width - 1))[-1])
        win.refresh()
        try:
            key = win.get_wch()
        except curses.error:
            continue
        if key == '\x1b':
            return
        if key in ('\n', '\r', curses.KEY_ENTER) and (optional or value.strip()):
            return value.strip()
        if key in (curses.KEY_BACKSPACE, '\x7f', '\b'):
            value = value[:-1]
        elif key == '\x15':
            value = ''
        elif isinstance(key, str) and key.isprintable() and len(value) < 512:
            value += key


def delivery_review_options(db):
    managed = manual_review.managed_items(db)
    work = {managed[item['id']] for item in manual_review.targets(db) if item['id'] in managed}
    return [job for job in dispatch.records(db.conn, db.session)
            if job['reviewable'] and job['work_id'] in work]


def choose_delivery_review(win, jobs):
    if len(jobs) == 1:
        return jobs[0]
    rows = [dict(id=index, heading=f"#{job['item']}", text=job['task']) for index,job in enumerate(jobs)]
    index = choose_row(win,rows,tr('Choose a delivery to review'))
    return jobs[index] if index is not None else None


def choose_row(win,rows,title):
    mouse = MouseInput()
    cursor = 0
    while True:
        height,width = win.getmaxyx()
        layout = picker_layout(rows,width,height,0,cursor,follow_cursor=True,title=title)
        mouse.sync(layout)
        render(win,layout)
        try:
            key = win.get_wch()
        except curses.error:
            continue
        if key in (curses.KEY_UP,curses.KEY_DOWN,curses.KEY_LEFT,curses.KEY_RIGHT):
            step = 1 if key in (curses.KEY_DOWN,curses.KEY_RIGHT) else -1
            cursor = max(0,min(cursor+step,len(rows)-1))
            continue
        action = input_action(key,mouse,layout)
        if action == ('close',None):
            return
        if key in ('\r','\n',curses.KEY_ENTER) or action == ('open',None):
            return cursor
        if action and action[0] in ('item','choose'):
            cursor = action[1]


def planning_panel(win,root,db,binding):
    drafts = actions.proposals(db.conn,binding)
    rows = [dict(id=0,heading=tr('Prepare spec'),text='to-spec'),
            dict(id=1,heading=tr('Clarify decisions'),text='grill-with-docs')]
    for index,draft in enumerate(drafts,2):
        row = actions.row_for(db.conn,draft)
        rows.append(dict(id=index,heading=f'{draft.action} · r{draft.revision} · {row["state"]}',
                         text=json.loads(row['inputs'])['target']))
    native_index = len(rows)
    rows.append(dict(id=native_index,heading=tr('Prepare a native plan'),text=tr('Selected tasks')))
    split_index = len(rows)
    rows.append(dict(id=split_index,heading=tr('Split an existing spec into tickets'),text='to-tickets'))
    index = choose_row(win,rows,tr('Planning'))
    if index is None: return ''
    if index == native_index:
        chosen = [item for item in db.items() if item['selected']]
        if len(chosen) > 1:
            generation = work_state.assignment_generation(db.conn,main=binding.key)
            return DispatchOffer(chosen,True,generation)
        return dispatch.request(db,binding,root,plan=True)
    if index<2 or index==split_index:
        inputs = [dict(kind='item',id=item['id']) for item in db.items() if item['selected']]
        hint = tr('Project-relative path · Enter to continue · Esc to cancel')
        if index==split_index:
            path = text_prompt(win,tr('Existing Markdown spec'),hint)
            if path is None: return ''
            inputs.append(dict(kind='document',path=path))
        else:
            for kind,label in [('document','Existing Markdown (optional)'),('target','Spec destination (optional)')]:
                path = text_prompt(win,tr(label),hint,optional=True)
                if path is None: return ''
                if path: inputs.append(dict(kind=kind,path=path))
        draft = actions.prepare(root,binding,rows[index]['text'],tuple(inputs))
        actions.submit(root,binding,draft)
    else:
        draft = drafts[index-2]
    while True:
        text = actions.preview(db.conn,binding,draft)
        row = actions.row_for(db.conn,draft)
        material = json.loads(row['inputs'])
        title = f'{draft.action} · r{draft.revision} · '+material['target']
        lines = text.splitlines()
        tickets = None
        options = [(tr('[s Prepare spec]'),('key','s')),(tr('[g Clarify]'),('key','g'))]
        if draft.action=='to-tickets':
            options = [(tr('[t Revise ticket split]'),('key','t'))]
            if row['state']=='ready':
                try:
                    tickets = actions.ticket_result(text)
                    work_state.validate_ticket_graph(tickets,material)
                except work_state.InvalidGraph as exc:
                    tickets = None
                    lines = [tr('Invalid ticket graph'),str(exc),'',*lines]
                else:
                    lines = list(ticket_preview(tickets,material))
                    options.append((tr('[a Approve and publish tickets]'),('key','a')))
            if db.conn.execute('SELECT 1 FROM ticket_publications WHERE draft=?',(draft.draft_id,)).fetchone():
                options = []
        report_view(win,title,lambda: lines,'P')
        pending = actions.pending_publication(db.conn,draft)
        if pending:
            options = [(tr('[r Restore original if absent]'),('key','r')),
                       (tr('[k Keep destination as found]'),('key','k'))]
        if row['state']=='ready' and draft.action=='to-spec' and pending!='conflict':
            options.append((tr('[a Approve this revision]'),('key','a')))
            if db.conn.execute("SELECT 1 FROM proposal_publications WHERE draft=? AND revision=? AND phase='confirmed'",
                               (draft.draft_id,draft.revision)).fetchone():
                options.append((tr('[t Split into tickets]'),('key','t')))
        if not options: return ''
        mouse = MouseInput()
        while True:
            height,width = win.getmaxyx()
            layout = choice_layout(width,height,tr('Planning'),title,options)
            mouse.sync(layout);render(win,layout)
            try: key = win.get_wch()
            except curses.error: continue
            action = input_action(key,mouse,layout)
            if action==('close',None): return ''
            if action in [target.action for target in layout.targets] and action in [opt[1] for opt in options]: break
        if action in (('key','r'),('key','k')):
            documents.recover(root,binding,draft,decision='restore' if action[1]=='r' else 'keep')
            return tr('Publication resolved without approval')
        if action==('key','a'):
            if draft.action=='to-tickets':
                if dispatch.source_cwd(binding)!=material['project']:
                    raise work_state.StaleWork('Publication worktree changed')
                refs = work_state.publish_tickets(db.conn,draft,tickets,approval_revision=draft.revision,main=binding.key)
                return tr('Published {0} tickets').format(len(refs))
            return tr('Published: ')+str(documents.publish(root,draft,approval_revision=draft.revision))
        answer = text_prompt(win,tr('Answer or revision notes (optional)'),tr('Enter to continue · Esc to cancel'),optional=True)
        if answer is None: return ''
        inputs = [dict(kind='parent',draft=draft)]
        if answer: inputs.append(dict(kind='answer',text=answer))
        stage = {'s':'to-spec','g':'grill-with-docs','t':'to-tickets'}[action[1]]
        draft = actions.prepare(root,binding,stage,tuple(inputs))
        actions.submit(root,binding,draft)


def ticket_preview(tickets,material):
    mapped = {item['id']:item['text'] for item in material['items']}
    for position,ticket in enumerate(tickets,1):
        yield f'{position}. {ticket["id"]} · {ticket["outcome"]}'
        yield tr('Source spec')+' · '+ticket['spec']
        yield tr('Blocked by')+' · '+(', '.join(ticket['blockers']) or tr('No blockers'))
        if 'item' in ticket:
            item = ticket['item']
            yield tr('Reuse item')+f' #{item} · {mapped[item]}'
        for criterion in ticket['criteria']:
            yield '• '+criterion
        yield ''


def start_delivery_review(win, root, db, binding, job, *, selected_only=False):
    previous = job.get('delivery_review')
    expected = job['review_ref']
    base = review_base(win, work_state.decode_work(expected), previous['base']['requested'] if previous else '')
    if not base:
        return
    if selected_only and not any(option['review_ref'] == expected and option['attempt'] == job['attempt']
                                 for option in delivery_review_options(db)):
        raise work_state.StaleWork(tr('The review changed. Check the task again.'))
    return dispatch.request_verdict(db.conn, binding, root, job['dispatch_id'], job['attempt'],
                                    base=base, expected_ref=expected)


def review_panel(win, root, db, binding, process, errors):
    def start(jobs):
        chosen = choose_delivery_review(win, jobs)
        if chosen:
            start_delivery_review(win, root, db, binding, chosen, selected_only=True)

    report_view(win,tr('Review'),lambda:review_lines(process,errors,db),'V',
                review_options=lambda:delivery_review_options(db),start_review=start)


def review_lines(process,errors,db):
    code = process.poll()
    lines = []
    report = []
    suspended = set()
    managed = manual_review.managed_items(db)
    if code is None:
        lines.append(tr('Checking task completion…'))
    elif code:
        errors.seek(0)
        lines.append(errors.read().strip() or tr('Review failed'))
    elif db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_reviews'").fetchone():
        row = db.conn.execute('SELECT report FROM manual_reviews WHERE session=?',(db.session,)).fetchone()
        if row:
            stored = json.loads(row[0])
            suspended = {item['id'] for item in stored if item.get('delivery') == 'suspended'}
            report = [item for item in stored
                      if item['id'] not in managed and item.get('delivery') != 'awaiting_review']
    report.extend(dict(id=item['id'], task=item['text'], state='open', reason=tr('Awaiting Main review'),
                       delivery='awaiting_review')
                  for item in manual_review.targets(db) if item['id'] in managed)
    reviews = {item: job['delivery_review'] for job in dispatch.records(db.conn, db.session)
               if job.get('delivery_review') for item in job['delivery_review']['material']['opened']}
    labels = {'done':tr('Completed'),'open':tr('Open')}
    counts = {state:sum(i['state']==state for i in report) for state in labels}
    if report or not lines:
        lines.append(' · '.join(f'{label} {counts[state]}' for state,label in labels.items()))
    for item in report:
        lines.extend(['',labels[item['state']]+' · '+item['task'],item['reason']])
        if item.get('delivery') == 'suspended':
            lines.append(tr('New assignments are suspended during handoff'))
        elif item.get('delivery') == 'sent':
            lines.append(tr('Sent to the main session'))
        elif item.get('delivery') == 'queued':
            lines.append(tr('Queued for the main session'))
        elif item.get('delivery') == 'unconfirmed':
            lines.append(tr('Delivery unconfirmed') + ' · ' + item['error'])
        elif item.get('delivery') == 'awaiting_review':
            if item['id'] in suspended:
                lines.append(tr('New assignments are suspended during handoff'))
            review = reviews.get(item['id'])
            if review:
                lines.extend(manual_review.delivery_review_lines(review, item=item['id']))
            else:
                lines.append(tr('Choose a Git base to review this delivery'))
        if item.get('quote'):
            lines.append(item['source']+' · '+item['quote'])
    return lines


def panel(win,binding,root,binding_file):
    load_language(root)
    configure(win)
    db=project_store(root,binding)
    exchange_project=getattr(db,'project',None)
    dispatch.setup(db.conn)
    last_dispatch = None
    review_worker = None
    review_errors = None
    renewal_worker = None
    from .renewal import pending_confirmation, panel_successor
    confirmation = None
    renewal_errors = None
    checked_tabs = 0
    history=False;projects=None;project_cursor=0
    worker=subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/'left-undone'),'collect','--binding',str(binding_file)],start_new_session=True)
    page=0;notice='';mouse=MouseInput();pending=None;newest_first=True
    old_pane = os.environ.pop('LEFT_UNDONE_CLOSE_SOURCE',None)
    if old_pane:
        notice = tr('Handoff finished')
    offer = os.environ.pop('LEFT_UNDONE_OFFER_IMPORT', None)
    if exchange_project and not old_pane:
        try:
            waiting = [c for c in import_choices(db, exchange_project) if not c['imported']]
        except Exception:  # Best effort: the list must open even if the repo is unreadable.
            waiting = []
        if waiting and offer:
            ids = pick_imports(win, import_choices(db, exchange_project), exchange_project,
                               title=tr('Saved tasks in this repo'),
                               hint=tr('Choose what to bring into this conversation. Esc skips.'))
            notice = (tr('Nothing imported. Press 4 to import later.') if not ids else
                      tr('Imported: {0}').format(import_selected(db, ids, exchange_project)))
        elif waiting:
            notice = tr('{0} saved tasks in this repo, none imported. Press 4 to import.').format(len(waiting))
    try:
        while True:
            try:
                next_main = panel_successor(root,binding,db.conn)
                if next_main is not None:
                    return next_main
            except (OSError,RuntimeError,ValueError) as error:
                notice=str(error)
            h,w=win.getmaxyx();items=db.history_items() if history else db.items()
            try:status=json.loads((root/(binding.key+'.status.json')).read_text()).get('message','')
            except (OSError,ValueError):status=tr('Starting collection…')
            status=collector_status(status)
            if worker.poll() is not None:status=tr('Collector stopped. Close and reopen the panel. ')+status
            subtitle=f'{binding.kind} · {binding.pane}'
            if getattr(db,'project',None):subtitle+=' · '+Path(db.project).name
            jobs = dispatch.records(db.conn,db.session,latest=True)
            if jobs and time.monotonic()-checked_tabs > 10:
                dispatch.check_tabs(db.conn, db.session, binding.workspace)
                checked_tabs = time.monotonic()
            if jobs:
                latest = jobs[0]
                snapshot = tuple(latest.values())
                if snapshot != last_dispatch:
                    notice = ''
                    last_dispatch = snapshot
                status = ' · '.join([tr(dispatch.STATES[latest['state']]), *notifications.labels(latest),
                                     latest['summary'] or latest['tab'] or latest['task']])
            if renewal_worker is not None:
                result = renewal_worker.poll()
                if result is None:
                    notice = tr('Preparing handoff…')
                else:
                    renewal_errors.seek(0)
                    notice = renewal_errors.read().strip() or tr('Handoff finished')
                    renewal_errors.close()
                    renewal_errors = renewal_worker = None
                    if result == 3:
                        from .runtime import herdr
                        pane = os.environ.get('HERDR_PANE_ID')
                        if pane:
                            try:
                                if herdr('pane','layout','--pane',pane)['layout']['focused_pane_id'] == binding.pane:
                                    herdr('plugin','pane','focus',pane)
                            except RuntimeError:
                                pass
            try:
                confirmation = pending_confirmation(root,binding,db)
            except (ValueError,RuntimeError,OSError) as error:
                confirmation = None
                notice = str(error)
            if confirmation:
                stage = confirmation['stage']
                question = tr('Prepare the handoff and open the agent in a new tab?')
                label = tr('[H Confirm handoff]')
                if confirmation.get('gaps') and stage=='confirm':
                    question=tr('Authorize recovery without the previous Main?')+' '+' '.join(confirmation['gaps'])
                if stage != 'confirm':
                    question = tr('Preparing handoff…')+' · '+stage
                    label = tr('[H Resume]')
                cancel_only = stage in ('prepared','interrupted') or renewal_worker is not None
                if stage == 'interrupted':
                    question = tr('Preparation journal missing. Inspect the preview and cancel this handoff.')
                controls=[]
                if confirmation.get('target_kind'):
                    question+='\n'+confirmation['target_kind']+' · '+confirmation['target_account']
                    if not renewal_worker and stage=='confirm' and not confirmation.get('binding'):
                        controls.append((tr('[T Choose provider and account]'),('key','T')))
                    if not renewal_worker and not confirmation.get('gaps') and stage not in ('complete','closing'):
                        controls.append((tr('[G Recover without previous Main]'),('key','G')))
                layout=confirmation_layout(w,h,len(confirmation['selection']),tr('CONFIRM HANDOFF'),question,label,
                                           extra_controls=controls)
                if cancel_only:
                    layout.lines[:] = [line for line in layout.lines if line.action != ('key','1')]
                    layout.targets[:] = [target for target in layout.targets if target.action != ('key','1')]
                if h >= 12:
                    layout.add(1,max(10,w-12),tr('[V Review]'),'button',('key','V'))
                    layout.add(2,0,tr('[R Preview] · {0} changes').format(len(confirmation['changes'])),
                               'button',('key','R'))
            elif renewal_worker is not None:
                layout=Layout(w,h)
                layout.add(0,0,tr('HANDOFF'),'title')
                layout.add(1,0,tr('[V Review]'),'button',('key','V'))
                for y,line in enumerate(wrap_text(notice,max(1,w-1)),2):
                    layout.add(y,0,line)
            elif isinstance(pending,DispatchOffer):
                layout=dispatch_choice_layout(w,h,pending.count,pending.plan)
            elif isinstance(pending,CloseOffer):
                layout=close_choice_layout(w,h,len(db.items()) if exchange_project else 0)
            elif pending:
                build=done_confirmation_layout if isinstance(pending,DoneOffer) else queue_confirmation_layout
                layout=build(w,h,len(pending.items))
            elif projects is not None:
                rows=[{'id':i,'heading':project_label(p)+(tr(' · current') if p==exchange_project else ''),'text':p} for i,p in enumerate(projects)]
                layout=picker_layout(rows,w,h,page,project_cursor,notice=tr('Conversation: {0} · {1}').format(binding.kind, binding.pane),
                                     follow_cursor=True,title=tr('Choose exchange project'))
            elif getattr(db,'project',None):
                items=dispatch.display_items(db.conn,items,history=history)
                layout=readable_panel_layout(items,w,h,page,exchange_project,status,notice,newest_first=newest_first,history=history,recipient=f'{binding.kind} · {binding.session[:8]} · '+tr('account {0}').format(Path(binding.account).name)+f' · {binding.pane}',dispatch_reports=bool(jobs))
            else:layout=panel_layout(dispatch.display_items(db.conn,items),w,h,page,subtitle,status,notice,newest_first=newest_first,dispatch_reports=bool(jobs))
            if not pending:page=layout.page
            mouse.sync(layout);render(win,layout)
            try:key=win.get_wch()
            except curses.error:continue
            if projects is not None and key in (curses.KEY_UP,curses.KEY_DOWN):
                project_cursor=max(0,min(len(projects)-1,project_cursor+(1 if key==curses.KEY_DOWN else -1)))
                continue
            if projects is not None and key in ('\n','\r'):action=('open',None)
            else:action=input_action(key,mouse,layout)
            if not action:continue
            if action==('key','V') and (confirmation or renewal_worker is not None or (not pending and projects is None)):
                if review_worker is None:
                    review_errors = TemporaryFile(mode='w+',encoding='utf-8')
                    review_worker = subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/'left-undone'),
                                                      'review','--binding',str(binding_file)], stdout=subprocess.DEVNULL,
                                                     stderr=review_errors,start_new_session=True)
                review_panel(win,root,db,binding,review_worker,review_errors)
                if review_worker.poll() is not None:
                    review_worker=None
                    review_errors.close()
                    review_errors=None
                continue
            approval = None
            renew_args = []
            if confirmation:
                if action==('key','R'):
                    report_view(win,tr('Handoff preview'),
                                lambda:handoff_preview(pending_confirmation(root,binding,db),db),'R')
                    continue
                if action in (('close',None),('key','2')):
                    confirmation = pending_confirmation(root,binding,db,cancel=confirmation['approval'])
                    notice=''
                    continue
                if renewal_worker is not None:
                    continue
                if action==('key','T') and stage=='confirm' and not confirmation.get('binding'):
                    try:
                        choice=choose_profile(win,binding)
                        if not choice:
                            continue
                        renew_args=['--target-kind',choice[0],'--target-account',choice[1]]
                    except (OSError,ValueError,RuntimeError) as error:
                        notice=str(error)
                        continue
                elif action==('key','G'):
                    renew_args=['--recover-main']
                else:
                    if (action[0]!='key' or action[1] not in ('1','h','H','\r','\n') or
                            not any(target.action==('key','1') for target in layout.targets)):
                        continue
                    approval=confirmation['approval']
                    if confirmation.get('gaps'):
                        renew_args=['--recover-main']
                confirmation=None
                action=('key','H')
            if renewal_worker is not None and action[0]!='close':continue
            if action == ('key', '9') and not pending:
                try:
                    toggle_language(root)
                    page=0;notice=''
                except OSError as error:
                    notice=str(error)
                continue
            if projects is not None:
                if action[0]=='close':projects=None;page=0
                elif action[0]=='choose':project_cursor=action[1]
                elif action[0] in ('prev','next'):
                    project_cursor=max(0,min(len(projects)-1,project_cursor+(1 if action[0]=='next' else -1)))
                elif action[0]=='open' and projects:
                    exchange_project=projects[project_cursor]
                    projects=None;page=0;notice=''
                continue
            if isinstance(pending,DispatchOffer):
                offer=pending
                if action==('close',None):
                    pending=None;notice=tr('Dispatch canceled.')+tr(' Selection kept.')
                elif action in (('key','1'),('key','2')):
                    pending=None
                    try:notice=dispatch.request(db,binding,root,plan=offer.plan,together=action==('key','2'),
                                                generation=offer.generation,selection=offer.selection)
                    except Exception as e:notice=str(e)
                continue
            if isinstance(pending,CloseOffer):
                if action==('close',None):
                    pending=None;notice=''
                elif action==('key','1') and any(target.action==action for target in layout.targets):
                    try:
                        export_project(db, exchange_project);break
                    except Exception as e:pending=None;notice=str(e)
                elif action==('key','2'):break
                continue
            if pending:
                if action in (('close',None),('key','2')):
                    notice=(tr('Completion canceled.') if isinstance(pending,DoneOffer) else tr('Send canceled.'))+tr(' Selection kept.')
                    pending=None
                elif action==('key','1') and any(target.action==action for target in layout.targets):
                    try:
                        if isinstance(pending,DoneOffer):notice=tr('Completed: {0}').format(confirm_done(db,pending))
                        else:
                            count=queue_selected(db,pending,lambda text:queue(binding,text))
                            notice=tr('Queued: {0}. Items stay open until completed.').format(count)
                    except Exception as e:notice=str(e)
                    pending=None
                continue
            if action[0]=='close':
                if (exchange_project or db.items()) and renewal_worker is None:pending=CloseOffer();continue
                break
            if action==('key','8') and getattr(db,'project',None):
                projects=db.available_projects();project_cursor=projects.index(exchange_project);page=0
                continue
            if action==('key','7') and getattr(db,'project',None):
                history=not history;page=0;notice=''
                continue
            if action==('key','6'):
                newest_first=not newest_first;page=0
                continue
            if action[0]=='next':page=min(page+1,layout.pages-1);continue
            if action[0]=='prev':page=max(0,page-1);continue
            if action==('key','5'):
                try:notice=request_collection(worker,root/(binding.key+'.collect-request'))
                except (OSError,RuntimeError) as e:notice=str(e)
                continue
            if action==('key','R') and jobs:
                dispatch_reports(win,db);notice=''
                continue
            if action==('key','M'):
                try:notice=open_monitor(root,binding,binding_file)
                except Exception as e:notice=str(e)
                continue
            if history:continue
            try:
                if action==('key','H') and getattr(db,'project',None):
                    renewal_errors = TemporaryFile(mode='w+',encoding='utf-8')
                    renewal_worker = subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/'left-undone'),
                                                       'renew','--binding',str(binding_file),*renew_args,
                                                       *(['--confirm-source',approval] if approval else [])],
                                                      stderr=renewal_errors,stdout=subprocess.DEVNULL)
                elif action==('key','P'):
                    result = planning_panel(win,root,db,binding)
                    if isinstance(result,DispatchOffer):
                        pending = result
                    else:
                        notice = result
                elif action==('key','0'):
                    chosen=[item for item in db.items() if item['selected']]
                    if len(chosen)>1:
                        generation = work_state.assignment_generation(db.conn, main=binding.key)
                        pending=DispatchOffer(chosen,False,generation)
                    else:notice=dispatch.request(db,binding,root,plan=False)

                elif action==('key','3'):
                    path=export_project(db, exchange_project)
                    notice=tr('Exported: ')+str(path)
                elif action==('key','4'):
                    choices=import_choices(db, exchange_project)
                    ids=pick_imports(win, choices, exchange_project)
                    notice=(tr('Import canceled.') if ids is None else
                            tr('Imported: {0}').format(import_selected(db, ids, exchange_project)))
                else:
                    notice=handle_action(action,db,layout.visible,lambda text:send(binding,text)) or notice
            except DoneOffer as offer:pending=offer
            except QueueOffer as offer:
                if binding.kind=='codex':pending=offer
                else:notice=tr('Claude queuing is unavailable in this version. Wait for the agent to finish.')
            except Exception as e:notice=str(e)
    finally:
        if renewal_worker is not None and renewal_worker.poll() is None:
            renewal_worker.terminate();renewal_worker.wait()
        if renewal_errors is not None:renewal_errors.close()
        if review_errors is not None:review_errors.close()
        worker.terminate()
        try:worker.wait(timeout=7)
        except subprocess.TimeoutExpired:os.killpg(worker.pid,signal.SIGKILL);worker.wait()
        db.close()


def conversation_title(title,suffix=None):
    """Herdr titles often end in ' | <folder>'; the picker heading already names it."""
    title=(title or '').strip()
    if suffix and title.endswith(' | '+suffix):title=title[:-len(suffix)-3].strip()
    return title or tr('Untitled in Herdr')


def picker(win,bindings,errors,choose,counts=None,titles=None,heading=None,suffix=None):
    """Choose one verified conversation. Returns whatever choose returns."""
    root=preference_root()
    load_language(root)
    configure(win);cursor=0;page=0;mouse=MouseInput();notice='; '.join(errors);size=None
    counts=counts or {}
    titles=titles or {}
    while True:
        items=[]
        for i,b in enumerate(bindings):
            detail=tr('{0} · account {1}').format(b.kind.capitalize(), Path(b.account).name)
            if b.key in counts:
                detail+=tr(' · {0} open tasks').format(counts[b.key] if counts[b.key] is not None else '?')
            items.append({'id':i,'title':conversation_title(titles.get(b.pane),suffix),'detail':detail,'pane':b.pane})
        h,w=win.getmaxyx()
        layout=conversation_layout(items,w,h,None if size!=(w,h) else page,cursor,heading or tr('Herdr conversations'),notice)
        size=(w,h)
        page=layout.page;mouse.sync(layout);render(win,layout)
        try:key=win.get_wch()
        except curses.error:continue
        if key in (curses.KEY_UP,curses.KEY_DOWN):
            cursor=max(0,min(len(items)-1,cursor+(1 if key==curses.KEY_DOWN else -1)))
            page=conversation_layout(items,w,h,None,cursor,'',notice).page
            continue
        action=('open',None) if key in ('\n','\r') else input_action(key,mouse,layout)
        if not action:continue
        kind,value=action
        if action == ('key', '9'):
            try:
                toggle_language(root)
                notice=''
            except OSError as error:
                notice=str(error)
            continue
        if kind=='close':return None
        if kind=='choose':cursor=value
        if kind in ('next','prev'):
            page=max(0,min(layout.pages-1,page+(1 if kind=='next' else -1)))
            visible=conversation_layout(items,w,h,page,cursor,'',notice).visible
            if visible:cursor=visible[0]['id']
        if kind=='open' and bindings and any(i['id']==cursor for i in layout.visible):
            try:return choose(bindings[cursor])
            except (RuntimeError,OSError,ValueError) as e:notice=str(e)


def choose_profile(win,source):
    from . import runtime
    profiles={(source.kind,source.account)}
    for kind,name in [('codex','.codex'),('claude','.claude')]:
        directory=(Path.home()/name).resolve()
        if directory.is_dir():
            profiles.add((kind,str(directory)))
    for candidate in runtime.candidates()[0]:
        runtime.verify(candidate)
        profiles.add((candidate.kind,candidate.account))
    choices=sorted(profiles)
    rows=[dict(id=i,heading=kind.capitalize(),text=account) for i,(kind,account) in enumerate(choices)]
    cursor=choices.index((source.kind,source.account))
    mouse=MouseInput()
    while True:
        h,w=win.getmaxyx()
        layout=picker_layout(rows,w,h,0,cursor,follow_cursor=True,title=tr('Choose successor provider and account'))
        mouse.sync(layout)
        render(win,layout)
        try:
            key=win.get_wch()
        except curses.error:
            continue
        if key in (curses.KEY_UP,curses.KEY_DOWN):
            cursor=max(0,min(cursor+(1 if key==curses.KEY_DOWN else -1),len(rows)-1))
            continue
        action=input_action(key,mouse,layout)
        if action==('close',None):
            return None
        if key in ('\r','\n') or action==('open',None):
            return choices[cursor]
        if action and action[0] in ('item','choose'):
            cursor=action[1]
