from concurrent.futures import ThreadPoolExecutor
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
DATA = PROJECT / 'left_undone/methods_data'
ACTIONS = ('grill-with-docs', 'to-spec', 'to-tickets', 'implement-spec', 'code-review',
           'retro', 'improve-codebase-architecture', 'teach')
TEACH = 'skills/productivity/teach/SKILL.md'
FORMAT = 'skills/productivity/teach/MISSION-FORMAT.md'
CREDITS = 'skills/engineering/pr/CREDITS.md'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class MethodsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.state = self.base / 'state'

    def install(self):
        from left_undone import methods
        self.methods = methods
        self.bundle = methods.install_initial(self.state, DATA)
        self.archive = self.state / 'methods/bundles' / self.bundle

    def packet(self, action):
        return self.methods.packet(self.state, action, bundle_sha256=self.bundle)

    def show(self, action):
        return subprocess.run([sys.executable, str(PROJECT / 'left-undone'), 'methods',
                               'show', action, '--state', str(self.state)], cwd=self.base,
                              env={'HOME': str(self.base), 'PATH': os.defpath},
                              capture_output=True, text=True)

    def test_show_missing_state_never_activates(self):
        result = self.show('teach')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('bundle', result.stderr.lower())
        self.assertFalse(self.state.exists())

    def test_eight_actions_resolve_without_external_skills(self):
        self.install()
        self.assertEqual(set(self.methods.catalog(self.state)['actions']), set(ACTIONS))
        for action in (*ACTIONS, 'handoff'):
            with self.subTest(action=action):
                result = self.show(action)
                self.assertEqual(result.returncode, 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['pin']['action'], action)
                self.assertEqual(report['upstream']['version'], '1.3.1')
                self.assertTrue(any(change['diff'].startswith('--- original/') for change in report['changes'].values()))
                self.assertTrue(report['references'])
                self.assertIn('LICENSE', report['originals'])
        for action, names in {
                'teach': ['MISSION-FORMAT.md','LEARNING-RECORD-FORMAT.md','GLOSSARY-FORMAT.md','RESOURCES-FORMAT.md'],
                'grill-with-docs': ['grilling/SKILL.md','domain-modeling/ADR-FORMAT.md'],
                'retro': ['writing-for-agents/SKILL-MECHANICS.md'],
                'implement-spec': ['tdd/mocking.md','codebase-design/DEEPENING.md','pr/CREDITS.md'],
                'improve-codebase-architecture': ['HTML-REPORT.md','DESIGN-IT-TWICE.md','grilling/SKILL.md'],
                }.items():
            paths = [ref.path for ref in self.packet(action).resources]
            self.assertEqual(len(paths), len(set(paths)))
            for name in names:
                self.assertTrue(any(p.endswith('/' + name) for p in paths), (action,name))
        arch = self.packet('improve-codebase-architecture')
        content = arch.instructions + ''.join(r.content for r in arch.resources)
        self.assertNotIn('via CDN', content)
        self.assertNotIn('https://cdn.', content)

    def test_import_is_deterministic_and_preserves_credits(self):
        self.install()
        prepare = self.methods.prepare_candidate
        first = prepare(DATA/'original', self.base/'one', action_ids=ACTIONS)
        again = prepare(DATA/'original', self.base/'two', action_ids=ACTIONS[::-1])
        self.assertEqual(first, again)
        self.assertEqual(first['bundle_sha256'], self.bundle)
        manifest = first['manifest']
        self.assertIsNone(manifest['upstream']['verified_commit'])
        self.assertIsNone(manifest['upstream']['ref'])
        self.assertEqual(manifest['originals']['LICENSE'], '0e7ac423bf2c6e223b7c5b156f8cf72da49d748e56a1641402c31f22ad07dbb5')
        self.assertIn('Dex Horthy', (self.base/'one/original'/CREDITS).read_text())
        self.assertEqual(self.methods.default_bundle(self.state), self.bundle)

    def test_bad_path_symlink_schema_hash_and_dependency_rejected(self):
        self.install()
        prepare = self.methods.prepare_candidate
        for kind in ('escape','absolute','symlink','parent','fifo','missing','unknown dependency','schema','duplicate','float'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=self.base) as tmp:
                root = Path(tmp)
                source = shutil.copytree(DATA/'original', root/'src')
                review = shutil.copytree(DATA, root/'review')
                recipe = review/'review.json'
                spec = json.loads(recipe.read_bytes())
                target = source / FORMAT
                if kind in ('escape','absolute'):
                    spec['files']['../escape' if kind == 'escape' else '/absolute'] = spec['files'].pop(FORMAT)
                elif kind in ('symlink','parent'):
                    path = target if kind == 'symlink' else target.parent
                    path.rename(root/'outside')
                    path.symlink_to(root/'outside')
                elif kind == 'fifo':
                    target.unlink()
                    os.mkfifo(target)
                elif kind == 'missing':
                    target.unlink()
                elif kind == 'unknown dependency':
                    spec['files'][TEACH]['references']['new skill'] = {'kind':'required','target':'skills/missing/SKILL.md'}
                elif kind == 'schema':
                    spec['schema_version'] = 200
                recipe.write_text(json.dumps(spec))
                if kind == 'duplicate':
                    recipe.write_text('{"schema_version":1,' + recipe.read_text()[1:])
                elif kind == 'float':
                    spec['schema_version'] = 1.0
                    recipe.write_text(json.dumps(spec))
                with self.assertRaises((ValueError,RuntimeError)):
                    prepare(source, root/'out', action_ids=ACTIONS, review=review)
                self.assertFalse((root/'out/manifest.json').exists())
        (self.archive/'undeclared').write_text('extra')
        with self.assertRaises((ValueError, RuntimeError)):
            self.packet('teach')

    def test_packet_pins_exact_effective_bytes(self):
        self.install()
        packet = self.packet('teach')
        self.assertEqual(packet.pin.bundle_sha256, self.bundle)
        version = re.search(r'^version = "([^"]+)"', (PROJECT/'herdr-plugin.toml').read_text(), re.M)[1]
        self.assertEqual(packet.pin.app_version, version)
        self.assertEqual(packet.pin.pin_schema, 1)
        self.assertEqual(packet.digest, packet.pin.packet_sha256)
        for ref in packet.resources:
            self.assertEqual(ref.sha256, digest(ref.content.encode()))
        vector = json.loads((PROJECT/'tests/fixtures/methods/v1.json').read_bytes())
        self.assertEqual(packet.digest, vector['initial']['teach_packet_sha256'])
        for relative in ['effective/'+TEACH,'changes/'+TEACH+'.diff','original/'+FORMAT,'manifest.json']:
            with self.subTest(relative=relative):
                target = self.archive / relative
                old = target.read_bytes()
                target.write_bytes(old + b' ')
                with self.assertRaises((ValueError, RuntimeError)):
                    self.packet('teach')
                target.write_bytes(old)
        with self.assertRaises((ValueError, RuntimeError)):
            self.methods.packet(self.state, 'teach', bundle_sha256='0'*64)

    def test_missing_or_modified_license_copyright_and_credits_block_send(self):
        self.install()
        for rel in ('LICENSE', CREDITS, '.claude-plugin/plugin.json'):
            path = self.archive/'original'/rel
            raw = path.read_bytes()
            path.unlink()
            with self.assertRaises((ValueError, RuntimeError)):
                self.packet('handoff')
            path.write_bytes(raw.replace(b'Copyright', b'copyright') + b'x')
            with self.assertRaises((ValueError, RuntimeError)):
                self.packet('teach')
            path.write_bytes(raw)

    def test_same_snapshot_distinct_adaptations_have_distinct_bundles(self):
        self.install()
        review = shutil.copytree(DATA, self.base/'review')
        path = review/'effective'/TEACH
        path.write_bytes(path.read_bytes() + b'\nUse examples in pairs.\n')
        recipe = review/'review.json'
        spec = json.loads(recipe.read_bytes())
        spec['adaptation_version'] = '2'
        spec['files'][TEACH]['effective_sha256'] = digest(path.read_bytes())
        recipe.write_text(json.dumps(spec))
        other = self.methods.prepare_candidate(DATA/'original', self.base/'alternate', action_ids=ACTIONS, review=review)
        self.assertEqual(other['snapshot_sha256'], self.packet('teach').pin.snapshot_sha256)
        self.assertNotEqual(other['bundle_sha256'], self.bundle)
        self.assertEqual(self.methods.default_bundle(self.state), self.bundle)
        descriptor = json.loads((review/'distribution.json').read_bytes())
        descriptor['default_bundle_sha256'] = other['bundle_sha256']
        (review/'distribution.json').write_text(json.dumps(descriptor))
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(self.methods.install_initial, self.state, review) for _ in range(2)]
            self.assertEqual([f.result() for f in futures], [other['bundle_sha256']] * 2)
        self.assertEqual(self.methods.default_bundle(self.state), self.bundle)
        newer = self.methods.packet(self.state, 'teach', bundle_sha256=other['bundle_sha256'])
        self.assertNotEqual(newer.digest, self.packet('teach').digest)
        self.assertIn('Use examples in pairs.', newer.instructions)
        # Older installations kept only the per-content distribution records.
        shutil.rmtree(self.state/'methods/releases')
        self.assertEqual(self.methods.packet_for_pin(self.state, newer.pin), newer)
        self.assertEqual(self.methods.packet(self.state, 'teach', bundle_sha256=other['bundle_sha256']), newer)

    def test_candidate_rejects_unreviewed_effective_and_unresolved_operational_reference(self):
        self.install()
        review = shutil.copytree(DATA, self.base/'review')
        recipe = review/'review.json'
        source = review/'effective'/TEACH
        source.write_text(source.read_text() + '\nCall the Skill tool with "absent".\n')
        for reviewed in (False, True):
            if reviewed:
                spec = json.loads(recipe.read_bytes())
                spec['files'][TEACH]['effective_sha256'] = digest(source.read_bytes())
                recipe.write_text(json.dumps(spec))
            with self.subTest(reviewed=reviewed), self.assertRaises((ValueError, RuntimeError)):
                self.methods.prepare_candidate(DATA/'original', self.base/'out', action_ids=ACTIONS, review=review)

    def test_missing_prose_edge_blocks_even_when_another_action_reaches_resource(self):
        self.install()
        review = shutil.copytree(DATA, self.base/'review')
        recipe = review/'review.json'
        spec = json.loads(recipe.read_bytes())
        grill = spec['actions']['grill-with-docs']
        del spec['files'][grill]['references']['grilling']
        recipe.write_text(json.dumps(spec))
        with self.assertRaisesRegex(ValueError, 'grilling'):
            self.methods.prepare_candidate(DATA/'original', self.base/'out', action_ids=ACTIONS, review=review)

    def test_distribution_contains_only_declared_resources(self):
        self.install()
        distribution = shutil.copytree(DATA, self.base/'dist')
        (distribution/'effective/extra.md').write_text('unreviewed')
        with self.assertRaises((ValueError, RuntimeError)):
            self.methods.install_initial(self.base/'new', distribution)
        self.assertFalse((self.base/'new/methods/active.json').exists())

    def test_reinstall_reports_a_missing_active_bundle_without_repointing_it(self):
        self.install()
        active = self.state/'methods/active.json'
        marker = json.dumps({'schema_version': 1, 'bundle_sha256': '0'*64})
        active.write_text(marker)
        with self.assertRaisesRegex(ValueError, '0'*64):
            self.methods.install_initial(self.state, DATA)
        self.assertEqual(active.read_text(), marker)

    def test_reviewed_source_update_prepares_separately_from_installed_bytes(self):
        self.install()
        review = shutil.copytree(DATA, self.base/'new-release')
        source = review/'original'/FORMAT
        source.write_bytes(source.read_bytes() + b'\nKeep the success criterion observable.\n')
        with self.assertRaisesRegex(ValueError, 'reference review'):
            self.methods.prepare_candidate(review/'original', self.base/'new', action_ids=ACTIONS)
        recipe = review/'review.json'
        spec = json.loads(recipe.read_bytes())
        spec['adaptation_version'] = 'lu.2'
        spec['files'][FORMAT]['sha256'] = digest(source.read_bytes())
        recipe.write_text(json.dumps(spec))
        updated = self.methods.prepare_candidate(review/'original', self.base/'new', action_ids=ACTIONS, review=review)
        self.assertNotEqual(updated['snapshot_sha256'], self.packet('teach').pin.snapshot_sha256)
        self.assertEqual(self.methods.default_bundle(self.state), self.bundle)

    def test_initial_install_and_uninstall_preserve_bundle(self):
        self.install()
        initial = self.packet('handoff')
        self.assertEqual(self.methods.install_initial(self.state, DATA), self.bundle)
        self.assertEqual(self.packet('handoff'), initial)

    def amended_archive(self, folder, manifest):
        """Publish test bytes by the documented wire contract, independent of the validator."""
        canon = lambda obj: json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        manifest['snapshot_sha256'] = digest(canon(sorted(manifest['originals'].items())))
        raw = canon(manifest)
        bundle = digest(raw)
        (folder/'manifest.json').write_bytes(raw)
        folder.rename(self.archive.parent/bundle)
        descriptor = json.loads((DATA/'distribution.json').read_bytes())
        descriptor['default_bundle_sha256'] = bundle
        receipts = self.state/'methods/distributions'
        (receipts/(bundle+'.json')).write_text(json.dumps(descriptor))
        return bundle

    def test_rehashed_omissions_fail_preparation_and_packet(self):
        self.install()
        for problem in ('format', 'glossary', 'handoff', 'scaffold'):
            with self.subTest(problem=problem):
                dist = shutil.copytree(DATA, self.base/('dist-'+problem))
                archive = shutil.copytree(self.archive, self.base/('archive-'+problem))
                spec = json.loads((dist/'review.json').read_bytes())
                manifest = json.loads((archive/'manifest.json').read_bytes())
                if problem == 'format':
                    source = TEACH
                    link = './MISSION-FORMAT.md'
                    for edges in (spec['files'][source]['references'], manifest['references'][source]):
                        edges[link] = {'kind':'project', 'target':link}
                    del spec['files'][FORMAT], manifest['originals'][FORMAT], manifest['references'][FORMAT]
                    for folder in (dist, archive):
                        (folder/'original'/FORMAT).unlink()
                    action = 'teach'
                elif problem == 'glossary':
                    action = 'teach'
                    rel = 'skills/productivity/teach/GLOSSARY-FORMAT.md'
                    for edges in (spec['files'][TEACH]['references'], manifest['references'][TEACH]):
                        del edges['When drafting a glossary']
                    del spec['files'][rel], manifest['references'][rel], manifest['originals'][rel]
                    for folder in (dist, archive):
                        (folder/'original'/rel).unlink()
                elif problem == 'handoff':
                    action = 'implement-spec'
                    source = spec['actions'][action]
                    for edges in (spec['files'][source]['references'], manifest['references'][source]):
                        del edges['When Dispatch transfers an attempt']
                else:
                    action = 'improve-codebase-architecture'
                    source = 'skills/engineering/'+action+'/HTML-REPORT.md'
                    for key in ('effective_sha256', 'reason'):
                        del spec['files'][source][key]
                    del manifest['adaptation']['changes'][source]
                    for folder in (dist, archive):
                        (folder/'effective'/source).unlink()
                    (archive/'changes'/(source+'.diff')).unlink()
                (dist/'review.json').write_text(json.dumps(spec))
                bundle = self.amended_archive(archive, manifest)
                error = {'format':'MISSION-FORMAT', 'glossary':'GLOSSARY-FORMAT', 'handoff':'skill reference.*handoff',
                         'scaffold':'Offline rendering required'}[problem]
                with self.subTest(boundary='prepare'), self.assertRaisesRegex(ValueError, error):
                    self.methods.prepare_candidate(dist/'original', self.base/('out-'+problem), action_ids=ACTIONS, review=dist)
                with self.subTest(boundary='packet'), self.assertRaisesRegex(ValueError, error):
                    self.methods.packet(self.state, action, bundle_sha256=bundle)

    def test_effective_render_assets_are_local_and_citations_can_be_remote(self):
        self.install()
        dist = shutil.copytree(DATA, self.base/'source')
        review = dist/'review.json'
        spec = json.loads(review.read_bytes())
        resource = 'skills/engineering/improve-codebase-architecture/HTML-REPORT.md'
        path = dist/'effective'/resource
        baseline = path.read_text()
        def prepare(snippet, name):
            path.write_text(baseline + '\n' + snippet)
            spec['files'][resource]['effective_sha256'] = digest(path.read_bytes())
            review.write_text(json.dumps(spec))
            return self.methods.prepare_candidate(dist/'original', self.base/name, action_ids=ACTIONS, review=dist)
        for snippet in ('<script src="//assets.invalid/x.js"></script>',
                        '<link rel="stylesheet" href="https://assets.invalid/a.css">',
                        '<style>@import "https://assets.invalid/x";</style>',
                        '<style>@font-face{src:url(https://assets.invalid/font)}</style>',
                        '<script type=module>import x from "https://assets.invalid/m.js"</script>',
                        '<img src="https://assets.invalid/x">',
                        '<div style="background:url(&quot;https://assets.invalid/x&quot;)"></div>',
                        '<style>@import"https://assets.invalid/x.css";</style>',
                        '<script type=module>import {x}\nfrom "https://assets.invalid/x"</script>',
                        '<script>fetch("https://assets.invalid/diagram.svg")</script>',
                        '<style>@import /*theme*/ "https://assets.invalid/x.css"</style>'):
            with self.subTest(snippet=snippet), self.assertRaisesRegex(ValueError, 'Offline rendering'):
                prepare(snippet, 'bad-render-'+digest(snippet.encode())[:8])
        self.assertIn('manifest', prepare('<a href="https://docs.invalid/ref">Source</a>', 'good-citation'))
        source = 'docs/current-decision.md'
        spec['files'][resource]['references'][source] = {'kind':'project', 'target':source}
        self.assertIn('manifest', prepare('Read the project [decision]('+source+').', 'good-project'))

    def test_compact_remote_modules_block_candidate_and_rehashed_packet(self):
        self.install()
        action = 'improve-codebase-architecture'
        resource = 'skills/engineering/' + action + '/HTML-REPORT.md'
        for index, statement in enumerate((
            'import{draw}from"https://assets.invalid/diagram.js";draw();',
            'import"https://assets.invalid/style.js";',
            "export*from'//assets.invalid/icons.js';",
            'export{draw as paint}from"https://assets.invalid/paint.js";',
            'import{"draw-shape" as draw}from"https://assets.invalid/shapes.js";',
            'import draw // chart renderer\nfrom"https://assets.invalid/draw.js";',
        )):
            with self.subTest(statement=statement):
                dist = shutil.copytree(DATA, self.base/f'dist-{index}')
                archive = shutil.copytree(self.archive, self.base/f'archive-{index}')
                relative = 'effective/' + resource
                text = (dist/relative).read_text() + f'\n<script type="module">{statement}</script>\n'
                for folder in (dist, archive):
                    (folder/relative).write_text(text)
                effective_hash = digest(text.encode())
                recipe = dist/'review.json'
                spec = json.loads(recipe.read_bytes())
                spec['files'][resource]['effective_sha256'] = effective_hash
                recipe.write_text(json.dumps(spec))

                original = 'original/' + resource
                delta = ''.join(difflib.unified_diff(
                    (archive/original).read_text().splitlines(True), text.splitlines(True),
                    fromfile=original, tofile=relative)).encode()
                (archive/'changes'/(resource + '.diff')).write_bytes(delta)
                manifest = json.loads((archive/'manifest.json').read_bytes())
                change = manifest['adaptation']['changes'][resource]
                change.update(sha256=effective_hash, diff_sha256=digest(delta))
                bundle = self.amended_archive(archive, manifest)

                with self.subTest(boundary='prepare'), self.assertRaisesRegex(ValueError, 'Offline rendering'):
                    self.methods.prepare_candidate(dist/'original', self.base/f'out-{index}', action_ids=ACTIONS, review=dist)
                with self.subTest(boundary='packet'), self.assertRaisesRegex(ValueError, 'Offline rendering'):
                    self.methods.packet(self.state, action, bundle_sha256=bundle)

    def test_historical_pin_rejects_json_array_as_action_id(self):
        from dataclasses import asdict

        self.install()
        expected = self.packet('handoff')
        record = json.loads(json.dumps(asdict(expected.pin)))
        self.assertEqual(self.methods.packet_for_pin(self.state, self.methods.MethodPin(**record)), expected)
        record['action'] = []
        with self.assertRaises((ValueError, RuntimeError)):
            self.methods.packet_for_pin(self.state, self.methods.MethodPin(**record))

    def test_distribution_rejects_eight_with_helper_and_accepts_public_subset_for_staging(self):
        self.install()
        dist = shutil.copytree(DATA, self.base/'dist')
        archive = shutil.copytree(self.archive, self.base/'archive')
        spec = json.loads((dist/'review.json').read_bytes())
        manifest = json.loads((archive/'manifest.json').read_bytes())
        removed = spec['actions']['to-spec']
        for obj in (spec, manifest):
            del obj['actions']['to-spec']
            obj['actions']['tdd'] = 'skills/engineering/tdd/SKILL.md'
        del spec['files'][removed], manifest['references'][removed], manifest['originals'][removed]
        del manifest['adaptation']['changes'][removed]
        for tree in (archive, dist):
            for kind in ('original', 'effective'):
                (tree/kind/removed).unlink()
        (archive/'changes'/(removed+'.diff')).unlink()
        bundle = self.amended_archive(archive, manifest)
        descriptor = json.loads((dist/'distribution.json').read_bytes())
        descriptor['default_bundle_sha256'] = bundle
        (dist/'distribution.json').write_text(json.dumps(descriptor))
        (dist/'review.json').write_text(json.dumps(spec))
        with self.assertRaisesRegex(ValueError, 'entrypoint'):
            self.methods.install_initial(self.base/'fresh', dist)
        self.assertFalse((self.base/'fresh/methods/active.json').exists())
        with self.assertRaises(ValueError):
            self.methods.prepare_candidate(dist/'original', self.base/'bad', action_ids=('tdd',), review=dist)
        subset = self.methods.prepare_candidate(DATA/'original', self.base/'subset', action_ids=('teach',))
        self.assertEqual(set(subset['manifest']['actions']), {'teach'})
        self.assertEqual(set(subset['manifest']['internal']), {'handoff'})

    def test_noncanonical_public_and_internal_source_paths_are_rejected(self):
        self.install()
        for action, field in [('teach','actions'), ('handoff','internal')]:
            with self.subTest(action=action):
                dist = shutil.copytree(DATA, self.base/action)
                recipe = dist/'review.json'
                spec = json.loads(recipe.read_bytes())
                old = spec[field][action]
                new = old.replace('productivity', 'engineering')
                spec[field][action] = new
                src_dir = old.rsplit('/', 1)[0]
                dst_dir = new.rsplit('/', 1)[0]
                for path in list(spec['files']):
                    if path.startswith(src_dir+'/'):
                        spec['files'][path.replace(src_dir,dst_dir)] = spec['files'].pop(path)
                for entry in spec['files'].values():
                    for edge in entry['references'].values():
                        if edge['target'].startswith(src_dir+'/'):
                            edge['target'] = edge['target'].replace(src_dir, dst_dir)
                for kind in ('original', 'effective'):
                    (dist/kind/src_dir).rename(dist/kind/dst_dir)
                recipe.write_text(json.dumps(spec))
                with self.assertRaisesRegex(ValueError, 'entrypoint'):
                    self.methods.prepare_candidate(dist/'original', self.base/('bad-'+action), action_ids=ACTIONS, review=dist)

    def test_two_executable_releases_share_material_and_preserve_pin_issuer(self):
        self.install()
        from dataclasses import asdict, replace
        from importlib.util import module_from_spec, spec_from_file_location
        old = self.packet('teach')
        receipt = self.state/'methods/distributions'/(self.bundle+'.json')
        historical = receipt.read_bytes()
        # Load a second independent copy of the module, as in two checkout processes.
        release = self.base/'release'
        distribution = shutil.copytree(DATA, release/'methods_data')
        code = shutil.copyfile(PROJECT/'left_undone/methods.py', release/'methods.py')
        desc = distribution/'distribution.json'
        descriptor = json.loads(desc.read_bytes())
        descriptor['app_version'] = '0.2.1'
        desc.write_text(json.dumps(descriptor))
        module_spec = spec_from_file_location('lu02_fixture_release', code)
        upgraded = module_from_spec(module_spec)
        module_spec.loader.exec_module(upgraded)
        for state in (self.state, self.base/'fresh'):
            upgraded.install_initial(state, distribution)
            new = upgraded.packet(state, 'teach', bundle_sha256=self.bundle)
            self.assertEqual(asdict(new.pin), {**asdict(old.pin), 'app_version':'0.2.1'})
        self.assertEqual(asdict(self.methods.packet_for_pin(self.state, self.methods.MethodPin(**asdict(new.pin)))),
                         asdict(new))
        self.assertEqual(self.packet('teach'), old)
        self.assertEqual(receipt.read_bytes(), historical)
        restored = upgraded.packet_for_pin(self.state, upgraded.MethodPin(**asdict(old.pin)))
        self.assertEqual(asdict(restored), asdict(old))
        with self.assertRaises(ValueError):
            upgraded.packet_for_pin(self.state, replace(restored.pin, packet_sha256='0'*64))
