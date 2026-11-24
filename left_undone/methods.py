"""Prepare and resolve locally reviewed method instructions. No provider or tracker I/O."""
import contextlib
import difflib
import fcntl
import hashlib
from html.parser import HTMLParser
import json
import os
import re
import stat
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

DATA = Path(__file__).with_name('methods_data')
EVIDENCE = ('.claude-plugin/plugin.json', 'package.json')
LICENSE_HASH = '0e7ac423bf2c6e223b7c5b156f8cf72da49d748e56a1641402c31f22ad07dbb5'
CREDIT = 'skills/engineering/pr/CREDITS.md'
CREDIT_HASH = 'a7a087127665d7298a72280ef6e19c41ad8404523712a788c8dc3ab414bc2497'
COPYRIGHT = 'Copyright (c) 2026 Matt Pocock'
EDGES = {'required', 'conditional'}
NOTES = {'project', 'example', 'citation', 'controller', 'anchor', 'concept'}
DIRECTORY = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY

# Public API names and locations are part of schema v1. Dependencies and their
# conditions remain in the single manifest graph.
PUBLIC_ENTRIES = {
    name: f'skills/engineering/{name}/SKILL.md'
    for name in ('grill-with-docs', 'to-spec', 'to-tickets', 'implement-spec',
                 'code-review', 'retro', 'improve-codebase-architecture')
}
PUBLIC_ENTRIES['teach'] = 'skills/productivity/teach/SKILL.md'
INTERNAL_ENTRIES = {'handoff': 'skills/productivity/handoff/SKILL.md'}



@dataclass(frozen=True)
class MethodPin:
    pin_schema: int
    app: str
    app_version: str
    action: str
    upstream_version: str
    adaptation_version: str
    snapshot_sha256: str
    bundle_sha256: str
    packet_sha256: str


@dataclass(frozen=True)
class ResourceRef:
    path: str
    sha256: str
    content: str


@dataclass(frozen=True)
class ActionPacket:
    action: str
    source_version: str
    digest: str
    instructions: str
    resources: tuple[ResourceRef, ...]
    pin: MethodPin


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    _require(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value),
             f'Invalid bundle or file digest: {value!r}')
    return value


def _canonical(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), sort_keys=True,
                      allow_nan=False).encode('utf-8')


def _json(raw):
    def pairs(items):
        obj = {}
        for key, value in items:
            _require(key not in obj, f'Duplicate JSON key: {key}')
            obj[key] = value
        return obj

    def invalid(value):
        raise ValueError(f'Invalid JSON number: {value}')

    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_float=invalid,
                      parse_constant=invalid)


def _keys(obj, *keys):
    _require(isinstance(obj, dict) and set(obj) == set(keys), f'Expected fields: {keys}')


def _version(obj):
    _require(type(obj['schema_version']) is int and obj['schema_version'] == 1,
             'Unsupported method schema')


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9][\w.-]*', value, re.ASCII),
             f'Invalid identifier: {value!r}')
    return value


def _path(value):
    _require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9._/-]+', value)
             and not {'', '.', '..'}.intersection(value.split('/')), f'Invalid method path: {value!r}')
    return value


@contextlib.contextmanager
def _directory(path, *, create=False):
    """Hold each parent by fd while opening the next component without following links."""
    path = Path(path).absolute()
    _require('..' not in path.parts, f'Invalid directory: {path}')
    fd = os.open('/', DIRECTORY)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(root, relative):
    path = root / _path(relative)
    try:
        with _directory(path.parent) as directory:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb', buffering=0) as stream:
                _require(stat.S_ISREG(os.fstat(fd).st_mode), f'Not a regular file: {path}')
                return stream.read()
    except OSError as error:
        raise ValueError(f'Cannot read bundle file {path}: {error.strerror}') from error


def _files(root):
    paths = set()

    def walk(directory, prefix):
        for entry in os.listdir(directory):
            name = _path(prefix + entry)
            mode = os.stat(entry, dir_fd=directory, follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                child = os.open(entry, DIRECTORY, dir_fd=directory)
                try:
                    walk(child, name + '/')
                finally:
                    os.close(child)
            else:
                _require(stat.S_ISREG(mode), f'Not a regular bundle file: {name}')
                paths.add(name)

    with _directory(root) as directory:
        walk(directory, '')
    return paths


def _check_inventory(folder, expected):
    actual = _files(folder)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    _require(not (missing or extra), f'Invalid inventory in {folder}: missing={missing}, extra={extra}')


def _upstream(original):
    package, plugin = (_json(original[path]) for path in ('package.json', '.claude-plugin/plugin.json'))
    version = _name(package['version'])
    repo = 'https://github.com/mattpocock/skills'
    _require(package['name'] == plugin['name'] == 'mattpocock-skills' and
             package['repository']['url'] == plugin['repository'] == repo and
             version == plugin['version'] and plugin['license'] == package['license'] == 'MIT' and
             plugin['author']['name'] == 'Matt Pocock', 'Inconsistent upstream metadata')
    return dict(package=package['name'], repository=repo, version=version, ref=None, verified_commit=None,
                evidence_kind='local-package-metadata', evidence_files=list(EVIDENCE))


def _notices(original):
    _require(_sha(original['LICENSE']) == LICENSE_HASH, 'Unreviewed LICENSE or copyright')
    credits = {}
    if 'skills/engineering/pr/SKILL.md' in original:
        _require(_sha(original.get(CREDIT, b'')) == CREDIT_HASH, f'Missing or unreviewed credit: {CREDIT}')
        credits[CREDIT] = 'Dex Horthy / Humanlayer, show-me'
    return {'id':'MIT', 'path':'LICENSE', 'copyright':COPYRIGHT}, credits


def _diff(path, original, effective):
    lines = difflib.unified_diff(original.decode().splitlines(True), effective.decode().splitlines(True),
                                 fromfile='original/' + path, tofile='effective/' + path)
    # Unified diff represents the absence of a final newline explicitly.
    return ''.join(line if line.endswith('\n') else line+'\n\\ No newline at end of file\n'
                   for line in lines).encode()


def _closure(references, entries):
    visited = set()
    pending = list(entries)
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        _require(path in references, f'Unresolved method resource: {path}')
        visited.add(path)
        for edge in references[path].values():
            _keys(edge, 'kind', 'target')
            kind, target = edge['kind'], edge['target']
            _require(kind in EDGES | NOTES and isinstance(target, str) and target.strip(),
                     f'Invalid reference in {path}: {edge}')
            if kind in EDGES:
                pending.append(_path(target))
    return visited


def _selection(actions, internal, references):
    _require(isinstance(actions, dict) and actions and actions.items() <= PUBLIC_ENTRIES.items()
             and internal == INTERNAL_ENTRIES, 'Invalid method entrypoint or source path')
    return _closure(references, (actions | internal).values())


def _skill_paths(plugin):
    paths = {}
    for directory in plugin['skills']:
        rel = _path(directory.removeprefix('./'))
        path = _source_path(rel + '/SKILL.md')
        name = Path(rel).name
        _require(name not in paths, f'Ambiguous upstream skill: {name}')
        paths[name] = path
    return paths


def _check_references(path, raw, refs, skills):
    text = raw.decode()
    for match in re.finditer(r'\[([^]\n]*)\]\(([^)]+)\)', text):
        label, link = match.groups()
        _require(link in refs, f'Unclassified reference in {path}: {link}')
        edge = refs[link]
        if link.startswith(('#', 'https://', 'http://')):
            _require(edge['kind'] not in EDGES and edge['target'] == link, f'Nonlocal resource in {path}: {link}')
            continue
        relative = link.removeprefix('./')
        # Ordinary relative links refer to the instruction file. Examples and
        # project documents can name workspace paths or label the project scope.
        before = text[:match.start()]
        in_example = len(re.findall(r'^\s*```', before, re.M)) % 2 == 1
        scope = before.rsplit('\n', 1)[-1] + ' ' + label
        in_project = re.search(r'\b(project|workspace)\b', scope, re.I)
        external_example = in_example and edge['kind'] == 'example'
        project_input = in_project and edge['kind'] == 'project'
        if (external_example or project_input) and edge['target'] == link:
            continue
        expected = (Path(path).parent / _path(relative)).as_posix()
        _require(edge['kind'] in EDGES and edge['target'] == expected,
                 f'Missing local method reference in {path}: {link}')

    targets = {edge['target'] for edge in refs.values() if edge['kind'] in EDGES}
    if path == PUBLIC_ENTRIES['teach']:
        # The teaching contract includes four formats. Upstream describes the
        # glossary in prose without putting a link to its format in the text.
        for kind in ('MISSION', 'RESOURCES', 'LEARNING-RECORD', 'GLOSSARY'):
            target = str(Path(path).with_name(kind + '-FORMAT.md'))
            _require(target in targets, f'Missing local method reference in {path}: {target}')

    names = set()
    for clause in re.findall(r'Skill tool (?:twice, for|with|for) ([^.;\n]+)', text, re.I):
        names.update(re.findall(r"""["`']([a-z][a-z0-9-]+)["`']""", clause))
    # Effective references can name one or more resources in a single sentence,
    # including a conditional branch whose target is also a separate entrypoint.
    for clause in re.findall(r'\b(?:bundled|pinned) ([^.!?;\n]+)', text, re.I):
        words = re.findall(r'[a-z][a-z0-9-]*', clause)
        names.update(skills.keys() & words)
        named = re.match(r'(?:resource\s+["`]([a-z][a-z0-9-]*)|'
                         r'([a-z][a-z0-9-]*)\s+(?:resource|template|vocabulary)\b)', clause)
        if named:
            names.add(named[1] or named[2])
    for name in names:
        _require(skills.get(name) in targets, f'Unresolved skill reference in {path}: {name}')


_REMOTE = r'(?:(?:https?|ftp):|//)'
# Static module declarations permit adjacent punctuation, including the
# opening quote of a side-effect import and quoted names inside braces.
_JS_GAP = r'(?:\s|//[^\r\n\u2028\u2029]*[\r\n\u2028\u2029])*'
_NAMED_BINDINGS = r"""\{(?:[^}"']|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')*\}"""
_MODULE_BINDINGS = rf'(?:{_NAMED_BINDINGS}|\*(?:{_JS_GAP}as\b{_JS_GAP}[\w$]+)?)'
_MODULE_CLAUSE = rf'(?:[\w$]+{_JS_GAP},{_JS_GAP})?{_MODULE_BINDINGS}|[\w$]+'
_STATIC_MODULE = rf"""\b(?:import|export)\b{_JS_GAP}(?:(?:{_MODULE_CLAUSE}){_JS_GAP}\bfrom{_JS_GAP})?['"]"""
_RENDER_IMPORT = re.compile(
    rf"""(?:{_STATIC_MODULE}|(?:url\(\s*|@import\s*|\bimport\s*\(\s*)['"]?)\s*{_REMOTE}""", re.I)


def _local_imports(text):
    code = re.sub(r'/\*.*?\*/', ' ', text, flags=re.S)
    _require(not _RENDER_IMPORT.search(code), 'Remote stylesheet, font or module import')


class _RenderAssets(HTMLParser):
    def handle_data(self, data):
        if self.lasttag == 'script':
            remote_request = r"\b(?:fetch|importScripts|Worker)\s*\(\s*['\"`]" + _REMOTE
            _require(not re.search(remote_request, data, re.I), 'Remote script resource')

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        render_link = tag == 'link' and bool(set((values.get('rel') or '').lower().split()) &
                                             {'stylesheet', 'preload', 'modulepreload', 'icon', 'prefetch'})
        for name, value in attrs:
            if not value:
                continue
            if name == 'style':
                _local_imports(value)
            asset = (name in {'src', 'srcset', 'poster', 'background'} or
                     (name == 'data' and tag == 'object') or
                     (name in {'href', 'xlink:href'} and (render_link or tag in {'base', 'image', 'use', 'script'})))
            if asset:
                _require(not re.search(r'(?:^|[\s,])' + _REMOTE, value.strip(), re.I),
                         f'Remote rendering asset on <{tag}>: {value}')


def _check_offline(path, raw):
    text = raw.decode()
    try:
        parser = _RenderAssets()
        parser.feed(text)
        parser.close()
        _local_imports(text)
        _require(not re.search(r'!\[[^]]*\]\(\s*<?' + _REMOTE, text, re.I), 'Remote Markdown image')
        _require(not re.search(r'\b(?:via|from) (?:a |the )?CDNs?\b', text, re.I),
                 'Remote rendering instruction')
    except ValueError as error:
        raise ValueError(f'Offline rendering required in {path}: {error}') from error


def _source_path(path):
    _require(re.fullmatch(r'skills/(engineering|productivity)/[a-z0-9-]+/[\w-]+\.md', _path(path),
                          re.ASCII), f'Unexpected method source: {path}')
    return path


def _snapshot(originals):
    return _sha(_canonical(sorted(originals.items())))


def _validate(folder, expected):
    """Verify the complete archive; return only the very bytes that were hashed."""
    raw = _read(folder, 'manifest.json')
    _require(_sha(raw) == _digest(expected), f'Manifest digest mismatch for bundle {expected}')
    manifest = _json(raw)
    _keys(manifest, 'schema_version','upstream','snapshot_sha256','originals','license','credits',
          'actions','internal','references','adaptation')
    _version(manifest)
    _require(raw == _canonical(manifest), 'Noncanonical method manifest')
    refs = manifest['references']
    selected = _selection(manifest['actions'], manifest['internal'], refs)
    originals = manifest['originals']
    _require(selected == set(refs) and set(originals) == selected | set(EVIDENCE) | {'LICENSE'},
             'Incomplete or unreachable method inventory')
    _require(manifest['snapshot_sha256'] == _snapshot(originals), 'Snapshot digest mismatch')
    pr = 'skills/engineering/pr/SKILL.md'
    if pr in selected:
        _require(CREDIT in _closure(refs, [pr]), f'Unreachable PR credit: {CREDIT}')
    adaptation = manifest['adaptation']
    _keys(adaptation,'app','version','changes')
    _name(adaptation['version'])
    changes = adaptation['changes']
    _require(adaptation['app'] == 'left-undone' and set(changes) <= selected - {CREDIT},
             'Invalid adaptation inventory')
    inventory = {'manifest.json'} | {'original/' + _path(p) for p in originals}
    for path in selected:
        _source_path(path)
    for path in changes:
        inventory.update(('effective/' + path, 'changes/' + path + '.diff'))
    _check_inventory(folder, inventory)
    original = {}
    for path, wanted in originals.items():
        content = _read(folder, 'original/' + path)
        _require(_sha(content) == _digest(wanted), f'Original digest mismatch: {path}')
        original[path] = content
    _require(manifest['upstream'] == _upstream(original), 'Upstream evidence mismatch')
    _require((manifest['license'], manifest['credits']) == _notices(original), 'Invalid legal notices')
    effective = original.copy()
    for path, change in changes.items():
        _keys(change,'sha256','diff_sha256','reason')
        _require(isinstance(change['reason'], str) and change['reason'].strip(), f'Missing reason: {path}')
        content = _read(folder, 'effective/' + path)
        diff = _read(folder, 'changes/' + path + '.diff')
        _require(content != original[path] and _sha(content) == change['sha256'] and
                 _sha(diff) == change['diff_sha256'] and diff == _diff(path, original[path], content),
                 f'Invalid adaptation or diff: {path}')
        effective[path] = content
    skills = _skill_paths(_json(original[EVIDENCE[0]]))
    for path in selected:
        _check_references(path, original[path], refs[path], skills)
        _check_references(path, effective[path], refs[path], skills)
        _check_offline(path, effective[path])
        _require(not re.search(r'\b(?:call|invoke|run) (?:the )?Skill tool\b|/setup-matt-pocock-skills\b',
                               effective[path].decode(), re.I), f'Unresolved operational call: {path}')
    return manifest, effective, original


def _write(folder, relative, raw):
    path = folder / _path(relative)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _sync_tree(folder):
    for root, _, _ in os.walk(folder, topdown=False):
        with _directory(root) as fd:
            os.fsync(fd)


def _prepare(source, staging, action_ids, review):
    spec = _json(_read(review, 'review.json'))
    _keys(spec,'schema_version','adaptation_version','actions','internal','files')
    _version(spec)
    _require(action_ids and len(set(action_ids)) == len(action_ids) and set(action_ids) <= spec['actions'].keys(),
             'Unknown or duplicate public method action')
    actions = {name:spec['actions'][name] for name in action_ids}
    refs = {path:entry['references'] for path, entry in spec['files'].items()}
    _require(_selection(spec['actions'], spec['internal'], refs) == set(refs), 'Unreachable review entry')
    selected = _selection(actions, spec['internal'], refs)
    outputs, originals, changes = {}, {}, {}
    for path in sorted(selected | set(EVIDENCE) | {'LICENSE'}):
        if path in selected:
            _source_path(path)
        raw = _read(source, path)
        originals[path] = raw
        outputs['original/' + path] = raw
        if path not in selected:
            continue
        entry = spec['files'][path]
        _require(_sha(raw) == _digest(entry['sha256']), f'New source bytes require reference review: {path}')
        if 'reason' in entry:
            _keys(entry, 'sha256', 'references', 'reason', 'effective_sha256')
            effective = _read(review, 'effective/' + path)
            _require(_sha(effective) == _digest(entry['effective_sha256']),
                     f'Unreviewed effective bytes: {path}')
            outputs['effective/' + path] = effective
            diff = _diff(path, raw, effective)
            outputs['changes/' + path + '.diff'] = diff
            changes[path] = dict(reason=entry['reason'], sha256=_sha(effective), diff_sha256=_sha(diff))
        else:
            _keys(entry, 'sha256', 'references')
    license_record, credits = _notices(originals)
    hashes = {p:_sha(raw) for p,raw in originals.items()}
    snapshot = _snapshot(hashes)
    manifest = dict(schema_version=1, originals=hashes, snapshot_sha256=snapshot, upstream=_upstream(originals),
                    license=license_record, credits=credits, actions=actions, internal=spec['internal'],
                    references={p:refs[p] for p in selected},
                    adaptation=dict(app='left-undone', version=spec['adaptation_version'], changes=changes))
    outputs['manifest.json'] = _canonical(manifest)
    bundle = _sha(outputs['manifest.json'])
    with _directory(staging.parent, create=True) as parent:
        with tempfile.TemporaryDirectory(dir=staging.parent) as tmp:
            archive = Path(tmp) / 'bundle'
            for path, raw in outputs.items():
                _write(archive, path, raw)
            _validate(archive, bundle)
            _sync_tree(archive)
            # Directory rename can replace an empty staging dir, never a populated one.
            fcntl.flock(parent, fcntl.LOCK_EX)
            if staging.exists() and any(staging.iterdir()):
                _validate(staging, bundle)
            else:
                archive.rename(staging)
                os.fsync(parent)
    return dict(bundle_sha256=bundle, snapshot_sha256=snapshot, manifest=manifest)


@contextlib.contextmanager
def _boundary():
    try:
        yield
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f'Invalid method bundle: {error}') from error


def prepare_candidate(source: Path, staging: Path, *, action_ids: tuple[str, ...], review: Path = DATA) -> dict:
    """Import the selected resources using a maintainer's content-bound reference review."""
    with _boundary():
        staging = Path(staging).absolute()
        _require(not staging.is_symlink() and '..' not in staging.parts, 'Invalid staging directory')
        for inputs in (Path(source).absolute(), Path(review).absolute()):
            _require(not (staging.is_relative_to(inputs) or inputs.is_relative_to(staging)),
                     'Staging must be separate from the method source and review')
        return _prepare(Path(source), staging, action_ids, Path(review))


def _distribution(descriptor):
    _keys(descriptor,'app','app_version','manifest_schema','default_bundle_sha256')
    _require(descriptor['app'] == 'left-undone' and type(descriptor['manifest_schema']) is int and
             descriptor['manifest_schema'] == 1, 'Unsupported method distribution')
    _name(descriptor['app_version'])
    return _digest(descriptor['default_bundle_sha256'])


# Capture the emitter's identity when its code is loaded. A later installation
# (even in the same state root) cannot relabel this running instance.
def _executable_distribution():
    descriptor = _json(_read(DATA, 'distribution.json'))
    _distribution(descriptor)
    return descriptor


_EXECUTABLE = _executable_distribution()


def _publish_json(root, name, value):
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(_canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
            tmp.replace(root / name)
            with _directory(root) as directory:
                os.fsync(directory)
        finally:
            tmp.unlink(missing_ok=True)


def install_initial(root: Path, distribution: Path) -> str:
    with _boundary():
        descriptor = _json(_read(distribution, 'distribution.json'))
        bundle = _distribution(descriptor)
        review = _json(_read(distribution, 'review.json'))
        actions = tuple(review['actions'])
        _require(review['actions'] == PUBLIC_ENTRIES and review['internal'] == INTERNAL_ENTRIES,
                 'Distribution requires the exact public and internal method entrypoints')
        files = review['files']
        expected = {'distribution.json', 'review.json', 'original/LICENSE'}
        expected.update('original/' + p for p in (*EVIDENCE, *files))
        expected.update('effective/' + p for p, entry in files.items() if 'reason' in entry)
        _check_inventory(distribution, expected)
        store = root / 'methods'
        with _directory(store/'bundles', create=True), _directory(store) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with tempfile.TemporaryDirectory(dir=store) as tmp:
                staged = Path(tmp)/'bundle'
                imported = prepare_candidate(distribution/'original', staged, action_ids=actions, review=distribution)
                _require(imported['bundle_sha256'] == bundle, 'Distribution bundle digest mismatch')
                target = store/'bundles'/bundle
                if os.path.lexists(target):
                    _validate(target, bundle)
                else:
                    staged.rename(target)
                    with _directory(target.parent) as directory:
                        os.fsync(directory)
            receipts = store/'distributions'
            with _directory(receipts, create=True):
                if not os.path.lexists(receipts/(bundle+'.json')):
                    _publish_json(receipts, bundle+'.json', descriptor)
                _receipt(store, bundle)
            releases = store / 'releases' / descriptor['app_version']
            with _directory(releases, create=True):
                filename = bundle + '.json'
                if not os.path.lexists(releases / filename):
                    _publish_json(releases, filename, descriptor)
                recorded = _json(_read(releases, filename))
                _distribution(recorded)
                _require(recorded == descriptor, 'Distribution receipt conflict')
            if not os.path.lexists(store/'active.json'):
                _publish_json(store, 'active.json', dict(schema_version=1, bundle_sha256=bundle))
            active = default_bundle(root)
            if active != bundle:
                _load(root, active)
            return bundle


def _receipt(store, bundle):
    descriptor = _json(_read(store, 'distributions/' + bundle + '.json'))
    _require(_distribution(descriptor) == bundle, 'Distribution receipt disagrees with bundle')
    return descriptor


def default_bundle(root: Path) -> str:
    with _boundary():
        pointer = _json(_read(root/'methods', 'active.json'))
        _keys(pointer, 'schema_version', 'bundle_sha256')
        _version(pointer)
        return _digest(pointer['bundle_sha256'])


def _load(root, bundle):
    folder = root/'methods/bundles'/_digest(bundle)
    try:
        manifest, effective, original = _validate(folder, bundle)
        return manifest, effective, original, _receipt(root/'methods', bundle)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f'Cannot resolve method bundle {bundle}: {error}') from error


def catalog(root: Path) -> dict:
    """Read the active manifest, including its public and internal entrypoint maps."""
    bundle = default_bundle(root)
    manifest, _, _, _ = _load(root, bundle)
    return manifest


def _registered_issuer(store, version, origin, *, executable):
    """Validate the emitting release independently of the requested content B."""
    _name(version)
    if executable:
        default = _EXECUTABLE['default_bundle_sha256']
        filename = default + '.json'
        if not os.path.lexists(store / 'releases' / version / filename):
            # A legacy installation recorded the issuer against its shipped B,
            # which can differ from the B requested for this particular action.
            _require(_receipt(store, default) == _EXECUTABLE, f'Unknown method distribution {version}')
            return
        candidates = (filename,)
    else:
        if version == origin['app_version']:
            return
        # Pin schema 1 names app/version, not the issuer's shipped default B.
        with _directory(store / 'releases' / version) as directory:
            candidates = os.listdir(directory)
    for filename in candidates:
        descriptor = _json(_read(store / 'releases' / version, filename))
        bundle = _distribution(descriptor)
        _require(filename == bundle + '.json' and descriptor['app_version'] == version,
                 'Invalid historical distribution receipt')
        if not executable or descriptor == _EXECUTABLE:
            return
    raise ValueError(f'No installed distribution receipt for {version}')


def _resolve(root, action, bundle, expected_pin=None):
    _name(action)
    manifest, effective, original, origin = _load(root, bundle)
    issuer = expected_pin.app_version if expected_pin is not None else _EXECUTABLE['app_version']
    with _boundary():
        _registered_issuer(root/'methods', issuer, origin, executable=expected_pin is None)
    entries = manifest['actions'] | manifest['internal']
    _require(action in entries, f'Unknown method action: {action}')
    entry = entries[action]
    selected = _closure(manifest['references'], [entry]) | {'LICENSE'}
    instructions = effective[entry].decode()
    resources = tuple(ResourceRef(p, _sha(effective[p]), effective[p].decode()) for p in sorted(selected - {entry}))
    digest = _sha(_canonical(dict(action=action, bundle_sha256=bundle, instructions=instructions,
                                  resources=[asdict(ref) for ref in resources])))
    version = manifest['upstream']['version']
    pin = MethodPin(1, _EXECUTABLE['app'], issuer, action, version, manifest['adaptation']['version'],
                    manifest['snapshot_sha256'], bundle, digest)
    if expected_pin is not None:
        _require(pin == expected_pin, f'Historical method pin mismatch for {action} in {bundle}')
    return ActionPacket(action, version, digest, instructions, resources, pin), manifest, selected, original


def packet(root: Path, action: str, *, bundle_sha256: str) -> ActionPacket:
    return _resolve(root, action, bundle_sha256)[0]


def packet_for_pin(root: Path, pin: MethodPin) -> ActionPacket:
    """Reconstruct the exact historical packet identified by a consumer's persisted pin."""
    _require(isinstance(pin, MethodPin) and type(pin.pin_schema) is int and pin.pin_schema == 1,
             'Unsupported historical method pin')
    return _resolve(root, pin.action, pin.bundle_sha256, expected_pin=pin)[0]


def show(root: Path, action: str) -> dict:
    resolved, manifest, paths, original = _resolve(root, action, default_bundle(root))
    entry = (manifest['actions'] | manifest['internal'])[action]
    effective = {r.path: r.content for r in resolved.resources}
    effective[entry] = resolved.instructions

    def selected(mapping):
        return {k: v for k, v in mapping.items() if k in paths}

    changes = {}
    for path, change in selected(manifest['adaptation']['changes']).items():
        diff = _diff(path, original[path], effective[path].encode())
        changes[path] = {**change, 'diff': diff.decode()}
    return dict(pin=asdict(resolved.pin), upstream=manifest['upstream'], license=manifest['license'],
                credits=selected(manifest['credits']), originals=selected(manifest['originals']),
                entry=entry, references=selected(manifest['references']), changes=changes)
