"""Herdr monitor for the source conversation and its dispatched agents."""
import curses
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import dispatch, manual_review, notifications, worker_handoff, work_state
from .language import decimal, load_language, preference_root, tr
from .runtime import Binding, herdr, resolve_history
from .ui import choose_profile, configure, put, start_delivery_review
from .ui_layout import Layout, MouseInput, cell_width, fit, wrap_text


def read_usage(path, cache):
    """Consume complete transcript records once, including across log rotation."""
    stat = path.stat()
    identity = (stat.st_dev, stat.st_ino)
    previous, offset, context, window, total = cache.get(path, (None, 0, None, None, None))
    if identity != previous or stat.st_size < offset:
        offset, context, window, total = 0, None, None, None
    with path.open('rb') as stream:
        stream.seek(offset)
        for line in stream:
            if not line.endswith(b'\n'):
                break
            offset += len(line)
            if b'"token_count"' not in line:
                continue
            payload = json.loads(line).get('payload', {})
            if payload.get('type') != 'token_count':
                continue
            info = payload.get('info') or {}
            context = (info.get('last_token_usage') or {}).get('total_tokens', context)
            window = info.get('model_context_window', window)
            total = (info.get('total_token_usage') or {}).get('total_tokens', total)
    cache[path] = identity, offset, context, window, total
    return context, window, total


DEFAULT_BUDGET = 500_000
CLAUDE_WINDOW = 200_000
CLAUDE_LARGE_WINDOW = 1_000_000


def abbreviate(number):
    """950 -> 950, 12400 -> 12.4k, 254160 -> 254k, 23114025 -> 23.1M."""
    for size, unit in ((1_000_000, 'M'), (1_000, 'k')):
        if number >= size:
            value = number / size
            text = f'{value:.1f}'.rstrip('0').rstrip('.') if value < 100 else str(round(value))
            return decimal(text) + unit
    return str(number)


def context_window(root):
    """User override for the Claude context window, or None for automatic."""
    try:
        value = int((root / 'context-window').read_text())
        return value if 0 < value <= 999_999_999_999 else None
    except (OSError, ValueError):
        return None


def claude_window(context, model, override=None):
    if override:
        return override
    if (context or 0) > CLAUDE_WINDOW or '1m' in (model or '').lower():
        return CLAUDE_LARGE_WINDOW
    return CLAUDE_WINDOW


def token_budget(root):
    try:
        value = int((root / 'token-budget').read_text())
        return value if 0 < value <= 999_999_999_999 else DEFAULT_BUDGET
    except (OSError, ValueError):
        return DEFAULT_BUDGET


def edit_budget(win, root, current, name='token-budget', title='Token reference per agent'):
    digits = str(current or '')
    replace = True
    while True:
        win.erase()
        put(win, 0, tr(title))
        put(win, 1, digits)
        put(win, 2, tr('Enter Save · Esc Cancel'))
        win.refresh()
        try:
            key = win.get_wch()
        except curses.error:
            continue
        if key == '\x1b':
            return current
        if key in ('\r', '\n', curses.KEY_ENTER) and not digits and name == 'context-window':
            (root/name).unlink(missing_ok=True)
            return None
        if key in ('\r', '\n', curses.KEY_ENTER) and digits and int(digits) > 0:
            with NamedTemporaryFile('w', dir=root, delete=False) as temp:
                temp.write(digits+'\n')
            Path(temp.name).replace(root/name)
            return int(digits)
        if key in ('\x7f', '\b', curses.KEY_BACKSPACE):
            digits = digits[:-1]
            replace = False
        elif isinstance(key,str) and key in '0123456789' and (replace or len(digits)<12):
            digits = key if replace else digits+key
            replace = False


def claude_total(path, cache, session):
    return claude_usage(path, cache, session)[1]


def claude_usage(path, cache, session):
    """(current context, cumulative total, model) of a Claude session."""
    stat = path.stat()
    identity = (stat.st_dev, stat.st_ino)
    previous, offset, messages, total, context, model = cache.get(path, (None, 0, {}, 0, None, None))
    if previous != identity or stat.st_size < offset:
        offset, messages, total, context, model = 0, {}, 0, None, None
    with path.open('rb') as stream:
        stream.seek(offset)
        for line in stream:
            if not line.endswith(b'\n'):
                break
            offset += len(line)
            if b'"usage"' not in line:
                continue
            row = json.loads(line)
            if row.get('type') != 'assistant' or row.get('sessionId') != session or row.get('isSidechain'):
                continue
            message = row.get('message', {})
            mid, usage = message.get('id'), message.get('usage') or {}
            if not mid or 'input_tokens' not in usage or 'output_tokens' not in usage:
                continue
            count = sum(usage.get(k,0) or 0 for k in ('input_tokens','output_tokens',
                        'cache_creation_input_tokens','cache_read_input_tokens'))
            total += count - messages.get(mid,0)
            messages[mid] = count
            context = count - (usage.get('output_tokens',0) or 0)
            model = message.get('model') or model
    cache[path] = identity, offset, messages, total, context, model
    return (context, total, model) if messages else (None, None, None)


def agent_info(pane, terminal):
    if not pane or pane.get('terminal_id') != terminal:
        return tr('Closed')
    if not pane.get('agent'):
        return tr('Terminal')
    status = pane.get('agent_status')
    return tr({'working':'Working','idle':'Idle','done':'Idle','blocked':'Blocked'}.get(status,'Unknown'))


def describe(row, pane, binding, paths, cache, window=None):
    """State and usage {'context','window','total'} of one monitored agent."""
    if not row['main'] and row.get('launch_binding'):
        binding = Binding(**json.loads(row['launch_binding']))
        identity = json.loads(row['worker_identity']) if row.get('worker_identity') else {}
        if 'session' in identity:
            binding = Binding(**identity)
            if pane and (pane.get('agent_session') or {}).get('value') != binding.session:
                return tr('Session changed'),None
    state = agent_info(pane, row['terminal'])
    if row['main'] and pane and pane.get('agent') and pane['agent'] != binding.kind:
        state = tr('Session changed')
    total = None
    if pane and pane.get('terminal_id') == row['terminal'] and pane.get('agent') == binding.kind:
        sid = (pane.get('agent_session') or {}).get('value')
        if sid and (not row['main'] or sid == binding.session):
            try:
                key=(binding.kind,binding.account,sid)
                if key not in paths:
                    paths[key] = resolve_history(binding.kind,binding.account,sid)
                if binding.kind == 'codex':
                    context, size, spent = read_usage(paths[key],cache)
                else:
                    context, spent, model = claude_usage(paths[key],cache,sid)
                    size = claude_window(context, model, window) if context is not None else None
                if spent is not None or context is not None:
                    total = {'context':context,'window':size,'total':spent}
            except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired):
                pass
        elif row['main'] and sid != binding.session:
            state = tr('Session changed')
    return state, total


def usage_meter(usage):
    """'254k / 1M context used · ▰▰▰▱▱▱▱▱▱▱ 25% · 23.1M total'."""
    if not usage:
        return tr('Context')+' · '+tr('No data')
    parts = []
    context, window = usage.get('context'), usage.get('window')
    if context is not None and window:
        share = min(1, context/window)
        percent = 100*share
        label = '<1' if 0 < percent < 1 else str(round(percent))
        filled = min(10, round(10*share))
        parts.append(tr('{0} / {1} context used').format(abbreviate(context), abbreviate(window)))
        parts.append('▰'*filled+'▱'*(10-filled)+' '+label+'%')
    if usage.get('total') is not None:
        parts.append(tr('{0} total').format(abbreviate(usage['total'])))
    return ' · '.join(parts) or tr('Context')+' · '+tr('No data')


def state_cell(state):
    symbol = '○' if state == tr('Idle') else '●'
    return symbol+' '+state


def state_style(state):
    if state == tr('Blocked'):
        return 'alert'
    if state == tr('Working'):
        return 'active'
    return 'normal'


def monitor_lines(rows, width, targets=None):
    """Build physical lines at the current width before applying vertical scrolling."""
    width = max(1,width)
    lines = []

    def text(value,style='normal'):
        lines.extend([[(0,part,style)] for part in wrap_text(value,width)])

    def columns(cells,widths):
        wrapped = [wrap_text(value,space) for (value,_),space in zip(cells,widths)]
        for i in range(max(map(len,wrapped))):
            line = []
            x = 0
            for parts,(_,style),space in zip(wrapped,cells,widths):
                if i<len(parts):
                    line.append((x,parts[i],style))
                x += space+2
            lines.append(line)

    jobs = [entry for entry in rows if not entry[0]['main']]
    main_idle = any(row['main'] and state == tr('Idle') for row,state,_ in rows)
    jobs.sort(key=lambda entry:entry[1]!=tr('Blocked'))
    for row,state,total in rows:
        if not row['main']:
            continue
        title = tr('Main session').upper()+'   '+row['label']
        for part in wrap_text(title,width):
            lines.append([(0,part+' '*(width-cell_width(part)),'band')])
        address = ' / '.join(filter(None,(row['tab'],row['pane'])))
        text(state_cell(state)+'   '+address,state_style(state))
        text(usage_meter(total),'context')
        lines.append([])

    text(tr('Sub-agents').upper()+'  '+str(len(jobs)),'heading')
    wide = width>=64
    widths = [width-30,13,13]
    if wide and jobs:
        columns([(tr(label),'dim') for label in ('Tab','Agent','Delivery')],widths)
    for row,state,total in jobs:
        task = row['task'].removeprefix('Left Undone / ')
        title = row['label']
        delivery = tr('Delivered') if row['state']=='done' else tr(dispatch.STATES.get(row['state'],'Unknown'))
        address = ' / '.join(filter(None,(row['tab'],row['pane'])))
        if wide:
            columns([(title,'heading'),(state_cell(state),state_style(state)),
                     (delivery,'normal')],widths)
            text(address,'dim')
        else:
            text(title,'heading')
            text(address,'dim')
            text(tr('Agent')+'  '+state_cell(state),state_style(state))
            text(tr('Delivery')+'  '+delivery)
        text(usage_meter(total),'context')
        text(task,'dim')
        for label in notifications.labels(row):
            text(label, 'dim')
        if row.get('event') is not None:
            text(row['summary'], 'normal')
        if row.get('delivery_review'):
            for line in manual_review.delivery_review_lines(row['delivery_review']):
                text(line, 'dim')
        verdict = row.get('verdict')
        pending = row.get('attempt') and not verdict
        if verdict:
            label = tr('Done') if verdict == 'done' else tr('Not done')
            text(tr('Main verdict')+' · '+label+' — '+row['reason'], 'heading')
        elif pending and (not row.get('delivery_review') or row['delivery_review'].get('request_state') == 'submitted'):
            message = ('Review request unconfirmed. Check the Main before retrying.'
                       if row['reason'] else 'Waiting for the Main’s verdict.')
            text(tr(message), 'dim')
        if main_idle and row.get('reviewable'):
            label = tr('[Retry review]') if pending else tr('[Review]')
            for part in wrap_text(label,width):
                if targets is not None:
                    target = (row['dispatch_id'], row['attempt'])
                    targets[len(lines)] = (*target, row['review_ref']) if row.get('review_ref') else target
                lines.append([(0,part,'button')])
        if main_idle and row.get('handoff_ref'):
            actions = [('pass-ticket','[Resume ticket handoff]' if row.get('handoff_started') else '[Pass ticket]')]
            if state in (tr('Closed'),tr('Terminal'),tr('Session changed')) and not row.get('activated'):
                actions.append(('recover-worker','[Recover absent worker]'))
            if row.get('cancel_only'):
                actions = []
            if row.get('handoff_started') and not row.get('activated'):
                actions.append(('cancel-worker','[Cancel worker handoff]'))
            for action,label in actions:
                for part in wrap_text(tr(label),width):
                    if targets is not None:
                        target = (action,row['handoff_ref'])
                        targets[len(lines)] = (*target,row['passage_id']) if row.get('passage_id') else target
                    lines.append([(0,part,'button')])
        lines.append([])
    if not jobs:
        text(tr('No dispatched agents yet.'),'dim')
    return lines


def palette():
    styles = {'normal':0,'heading':curses.A_BOLD,'dim':curses.A_DIM,
              'band':curses.A_REVERSE|curses.A_BOLD,'alert':curses.A_BOLD,
              'context':0,'active':curses.A_BOLD,'button':curses.A_UNDERLINE}
    if curses.has_colors():
        try:
            curses.use_default_colors()
            # Base ANSI slots follow the terminal theme, which can be monochrome.
            blue, red = (75, 203) if curses.COLORS >= 256 else (curses.COLOR_BLUE, curses.COLOR_RED)
            for i,(style,fg,bg) in enumerate([('band',curses.COLOR_BLACK,curses.COLOR_CYAN),
                    ('alert',red,-1),('active',blue,-1),
                    ('context',curses.COLOR_CYAN,-1)],1):
                curses.init_pair(i,fg,bg)
                styles[style]=curses.color_pair(i) | (0 if style=='context' else curses.A_BOLD)
        except curses.error:
            pass
    return styles


def worker_controls(conn, job):
    if not job['current_main']:
        return
    ref = work_state.current_ref(conn,job['work_id'])
    active = work_state.pending_worker_passages(conn,ref)
    eligible = job['passable'] and job['state'] in ('running','blocked','awaiting_review','stopped','retryable')
    if not eligible and not active:
        return
    # Pre-v7 copies can contain competing previews. Show one for explicit cancellation.
    pending = active[0] if active else None
    if pending is None and ref.result_revision is None:
        pending = conn.execute("""SELECT * FROM worker_passages WHERE work=?
        AND json_extract(activated,'$.value.attempt')=? AND json_extract(journal,'$.activation') IS NOT 'submitted'
        ORDER BY rowid DESC LIMIT 1""",(ref.work_id,ref.attempt)).fetchone()
    if pending and pending['activated']:
        ref = work_state.decode_work(json.loads(pending['journal']).get('authority_ref',pending['ref']))
    job.update(handoff_ref=ref,cancel_only=not eligible or len(active)>1,passage_id=pending['launch_id'] if pending else None,
               handoff_started=bool(pending),activated=bool(pending and pending['activated']))


def pass_ticket(win, conn, root, binding, action):
    verb,ref = action[:2]
    launch_id = action[2] if len(action)>2 else None
    if verb=='cancel-worker':
        worker_handoff.cancel(conn,ref,main=binding,launch_id=launch_id)
        return tr('Worker handoff cancelled. The original attempt is available.')
    existing = worker_handoff.lookup(conn,ref)
    if existing:
        if launch_id!=existing['launch_id']:
            raise work_state.StaleWork('Worker passage changed. Refresh the monitor.')
        data = json.loads(existing['journal'])
        profile = (data['kind'],data['account'])
    else:
        material = worker_handoff.prepare(conn,ref,main=binding.key)
        profile = choose_profile(win,Binding(**material['source']))
        if not profile:
            return ''
    new = worker_handoff.run(conn,root,ref,main=binding,target_kind=profile[0],target_account=profile[1],
                             recover_worker=verb=='recover-worker',launch_id=launch_id)
    return tr('Ticket {0} · attempt {1} active').format(new.item_id,new.attempt)


def monitor(win, binding, db):
    configure(win)
    styles = palette()
    dispatch.setup(db.conn)
    paths, cache = {(binding.kind,binding.account,binding.session):Path(binding.history)}, {}
    first = 0
    refresh = 0
    rows = []
    error = ''
    notice = ''
    mouse = MouseInput()
    window = context_window(preference_root())
    selected = retry = None
    while True:
        if time.monotonic() >= refresh:
            try:
                load_language(preference_root())
                live = {p['pane_id']:p for p in herdr('pane','list','--workspace',binding.workspace)['panes']}
                tabs = herdr('tab','list','--workspace',binding.workspace)['tabs']
                labels = {t['tab_id']:t.get('label') or str(t['number']) for t in tabs}
                parent = live.get(binding.pane,{})
                from .renewal import confirmed_successor
                binding = confirmed_successor(preference_root(), binding, parent, live)
                parent = live.get(binding.pane,{})
                main = dict(main=True, task=tr('Main session'),pane=binding.pane,terminal=binding.terminal,
                            tab=parent.get('tab_id','—'),state='')
                jobs = [dict(j,main=False) for j in dispatch.records(db.conn,binding.key)]
                main['label'] = labels.get(main['tab'],main['tab'])
                for job in jobs:
                    worker_controls(db.conn,job)
                    job['label'] = labels.get(job['tab']) or f"Dispatch · {job['item']}"
                rows = [(row,*describe(row,live.get(row['pane']),binding,paths,cache,window)) for row in [main,*jobs]]
                error = ''
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
                error = str(exc)
            refresh = time.monotonic()+3
        h,w = win.getmaxyx()
        win.erase()
        width=max(1,w-1)
        targets = {}
        lines=monitor_lines(rows,width,targets)
        totals=[(value or {}).get('total') for row,_,value in rows if not row['main']]
        if any(value is not None for value in totals):
            label=tr('Cumulative dispatch tokens') if None not in totals else tr('Known cumulative dispatch tokens')
            total=sum(value for value in totals if value is not None)
            footer=wrap_text(f'{label}  {abbreviate(total)}',width)
        else:
            footer=[]
        if binding.kind == 'claude':
            footer.append(tr('[B] Claude context window')+' '+(abbreviate(window) if window else tr('automatic')))
        if notice:
            footer = wrap_text(notice,width) + footer
        if error:
            lines.extend([[(0,line,'alert')] for line in wrap_text(error,width)])
        # At very small heights let the footer scroll as part of the content.
        if h<len(footer)+4:
            lines.extend([[(0,line,'dim')] for line in footer])
            footer=[]
        hint=h>=3
        room=max(1,h-len(footer)-int(hint))
        first=max(0,min(first,len(lines)-room))
        layout = Layout(w, room)
        for y,line in enumerate(lines[first:first+room]):
            for x,value,style in line:
                action = targets.get(first+y)
                attr = styles[style]
                if action:
                    layout.add(y,x,value,action=action)
                    if action == selected:
                        attr |= curses.A_REVERSE
                put(win,y,fit(value,width-x),attr,x)
        mouse.sync(layout)
        for y,value in enumerate(footer,h-int(hint)-len(footer)):
            put(win,y,value,styles['dim'])
        if hint:
            help_text=tr('↑ ↓ Scroll · Esc Close') if len(lines)>room else tr('Esc Close')
            if targets:
                help_text = tr('Tab Select · Enter Open · ↑ ↓ Scroll · Esc Close')
            put(win,h-1,fit(help_text,width),styles['dim'])
        win.refresh()
        try:key=win.get_wch()
        except curses.error:continue
        if key in ('B','b') and binding.kind == 'claude':
            try:
                window = edit_budget(win,preference_root(),window,'context-window',
                                     'Claude context window (empty = automatic)')
            except OSError as exc:
                notice = str(exc)
            continue
        if key=='\x1b':
            if retry:
                retry=None;notice=''
                continue
            return
        if key==curses.KEY_DOWN:first+=1
        if key==curses.KEY_UP:first-=1
        if key==curses.KEY_NPAGE:first+=room
        if key==curses.KEY_PPAGE:first-=room
        action = None
        if key=='\t' and targets:
            actions=list(dict.fromkeys(targets.values()))
            selected=actions[(actions.index(selected)+1)%len(actions)] if selected in actions else actions[0]
            y=next(y for y,target in targets.items() if target==selected)
            first=min(y,max(first,y-room+1))
            retry=None;notice=''
        elif key in ('\r','\n',curses.KEY_ENTER):
            if any(t.action==selected for t in layout.targets):
                action=selected
        elif key==curses.KEY_MOUSE:
            try:
                _,x,y,_,mask=curses.getmouse()
                if mask & curses.BUTTON4_PRESSED:first-=3
                elif mask & getattr(curses,'BUTTON5_PRESSED',0):first+=3
                else:action=mouse.event(x,y,mask,layout)
            except curses.error:pass
        if action:
            selected=action
            pending=next((row for row,_,_ in rows if not row['main']
                          and (row['dispatch_id'],row['attempt'])==action[:2]
                          and row['attempt'] and not row['verdict']), None)
            if pending and (retry!=action or key==curses.KEY_MOUSE):
                retry=action
                notice=tr('Replace the previous request? Enter to retry · Esc to cancel')
                continue
            retry=None
            try:
                if action[0] in ('pass-ticket','recover-worker','cancel-worker'):
                    notice=pass_ticket(win,db.conn,preference_root(),binding,action)
                else:
                    job = next((row for row,_,_ in rows if not row['main']
                                and (row['dispatch_id'],row['attempt'],row.get('review_ref')) == action), None)
                    if not job:
                        raise work_state.StaleWork(tr('The review changed. Check the task again.'))
                    start_delivery_review(win,preference_root(),db,binding,job)
                    notice=''
            except (OSError,ValueError,RuntimeError,sqlite3.Error,subprocess.SubprocessError) as exc:
                notice=str(exc)
            refresh=0
