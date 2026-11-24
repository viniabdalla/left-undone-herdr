"""Collect a native provider plan without giving the worker a completion callback."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


class Clarification(ValueError):
    pass


def codex_plan(job, env, prompt, question_status, on_child=None):
    # The interactive binary has no plan-mode startup flag. Its app-server
    # accepts the same collaboration preset as /plan and emits a typed plan.
    argv = ['codex','app-server']
    if job.get('proposal'):
        for setting in ('mcp_servers={}','features.apps=false','features.hooks=false','features.multi_agent=false',
                        'features.shell_tool=false','features.unified_exec=false','features.skip_host_skill_discovery=true',
                        'web_search="disabled"'):
            argv.extend(('-c',setting))
    proc = subprocess.Popen(argv, cwd=job['cwd'], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def write(message):
        proc.stdin.write(json.dumps(message) + '\n')
        proc.stdin.flush()

    def receive():
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError('Codex closed before returning a plan')
        return json.loads(line)

    def request(number, method, params):
        write({'id': number, 'method': method, 'params': params})
        while True:
            response = receive()
            if response.get('id') == number and 'method' not in response:
                if 'error' in response:
                    raise ValueError(response['error']['message'])
                return response['result']

    try:
        if on_child:
            on_child(proc)
        request(1, 'initialize', {'clientInfo': {'name': 'left_undone', 'version': '1'},
                                  'capabilities': {'experimentalApi': True}})
        write({'method': 'initialized'})
        params = dict(model=job['model'],cwd=job['cwd'],sandbox='read-only',approvalPolicy='never')
        if job.get('proposal'):
            params.update(ephemeral=True,environments=[],selectedCapabilityRoots=[],dynamicTools=[])
        started = request(2,'thread/start',params)
        thread = started['thread']['id']
        if job.get('proposal'):
            servers = request(4,'mcpServerStatus/list',{'threadId':thread,'limit':1})
            if servers.get('data')!=[] or servers.get('nextCursor'):
                raise ValueError('Planning requires an isolated thread without MCP services')
        model = started['model'] if job.get('proposal') and not job['model'] else job['model']
        mode = {'mode': 'plan', 'settings': {'model': model,
                'reasoning_effort': job['effort'], 'developer_instructions': None}}
        turn = request(3, 'turn/start', {'threadId': thread, 'collaborationMode': mode,
                       'input': [{'type': 'text', 'text': prompt}]})['turn']['id']
        plan = ''
        last_message = ''
        while True:
            event = receive()
            method = event.get('method')
            data = event.get('params', {})
            if 'id' in event and method:
                if method == 'item/tool/requestUserInput' and data.get('turnId') == turn:
                    if job.get('proposal'):
                        raise Clarification('\n'.join(q['question'] for q in data['questions']))
                    answers = {}
                    question_status('\n'.join(q['question'] for q in data['questions']))
                    for question in data['questions']:
                        print(question['question'], flush=True)
                        for option in question.get('options') or []:
                            print(option['label'], '—', option['description'], flush=True)
                        answers[question['id']] = {'answers': [input('> ')]}
                    write({'id': event['id'], 'result': {'answers': answers}})
                    question_status('')
                else:
                    write({'id': event['id'], 'error': {'code': -32601, 'message': 'Unsupported request'}})
            elif method == 'item/completed' and data.get('turnId') == turn:
                item = data['item']
                if item['type'] == 'plan':
                    plan = item['text']
                elif item['type'] == 'agentMessage':
                    last_message = item['text']
                    if not job.get('proposal'): print(last_message, flush=True)
            elif method == 'turn/completed' and data['turn']['id'] == turn:
                if data['turn']['status'] != 'completed':
                    raise RuntimeError((data['turn'].get('error') or {}).get('message') or data['turn']['status'])
                if not plan.strip():
                    raise RuntimeError('Codex finished without returning a proposed plan'
                                       + (' · ' + last_message if last_message else ''))
                return plan.strip()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def run(kind, job, env, question_status, *, on_child=None):
    job = dict(job)
    prompt = (f"Prepare an implementation plan for this task in {job['cwd']}:\n{job['task']}\n\n"
              f"Parent agent's brief:\n{job['brief']}\n\n"
              "Return the complete proposed plan in the requested language. "
              "Leave all implementation for a separate execution dispatch.")
    if job.get('proposal'):
        prompt = job['brief']
    elif job.get('pinned'):
        prompt += ("\nUse the pinned method as context for the plan. Keep implementation, assignment, "
                   "and integration for a later dispatch. Preserve unresolved questions.")
    if kind == 'codex':
        return codex_plan(job, env, prompt, question_status, on_child)
    if job.get('proposal'):
        schema = {'type':'object','properties':{'kind':{'type':'string','enum':['proposal','question']},
                  'text':{'type':'string'}},'required':['kind','text'],'additionalProperties':False}
        with subprocess.Popen(['claude','--print','--permission-mode','plan','--model',job['model'],
                               '--effort',job['effort'],'--tools','','--strict-mcp-config','--mcp-config','{"mcpServers":{}}',
                               '--no-session-persistence','--setting-sources','','--settings','{"disableAllHooks":true}',
                               '--output-format','json','--json-schema',json.dumps(schema)],
                              cwd=job['cwd'],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as proc:
            try:
                on_child(proc)
                output,_ = proc.communicate(prompt)
            finally:
                if proc.poll() is None: proc.kill()
        result = json.loads(output)
        if proc.returncode or result.get('is_error'):
            raise RuntimeError('Claude proposal failed')
        output = result.get('structured_output')
        if not isinstance(output,dict) or not isinstance(output.get('text'),str):
            raise ValueError('Missing structured planning response')
        if output.get('kind')=='question': raise Clarification(output['text'])
        if output.get('kind')!='proposal': raise ValueError('Unknown planning response kind')
        return output['text']
    # Claude writes its native plan to a named Markdown file. A private
    # directory gives this dispatch exclusive ownership of the result.
    with TemporaryDirectory(dir=job['cwd'], prefix='.left-undone-plan-') as directory:
        argv = ['claude', '--print', '--permission-mode', 'plan', '--model', job['model'],
                '--effort', job['effort'], '--tools', 'Read,Glob,Grep,Write,Edit',
                '--settings', json.dumps({'plansDirectory': Path(directory).name}),
                '--output-format', 'json']
        if job.get('pinned'):
            shape = {'type':'object','properties':{'kind':{'type':'string','enum':['proposal','question']},
                     'text':{'type':'string'}},'required':['kind','text'],'additionalProperties':False}
            argv.extend(('--json-schema', json.dumps(shape)))
            prompt += (' If a decision blocks a complete native plan, return kind question with the exact '
                       'question in text. When the native plan is complete, return kind proposal.')
        argv.extend(('--', prompt))
        with subprocess.Popen(argv, cwd=job['cwd'], env=env, stdout=subprocess.PIPE, text=True) as proc:
            try:
                if on_child:
                    on_child(proc)
                output, _ = proc.communicate()
            finally:
                if proc.poll() is None:
                    proc.kill()
        result = json.loads(output) if output.strip() else {}
        if proc.returncode or result.get('is_error'):
            raise RuntimeError(result.get('result') or f'Claude exited with status {proc.returncode}')
        structured = result.get('structured_output')
        if (job.get('pinned') and isinstance(structured,dict) and structured.get('kind')=='question'
                and isinstance(structured.get('text'),str) and structured['text'].strip()):
            raise Clarification(structured['text'].strip())
        files = [p for p in Path(directory).glob('*.md') if not p.is_symlink() and p.is_file()]
        if len(files) == 1:
            plan = files[0].read_text().strip()
            if plan:
                return plan
        message = result.get('result', '').strip()
        raise RuntimeError('Claude finished without writing a proposed plan' + (' · ' + message if message else ''))
