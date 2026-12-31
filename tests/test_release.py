"""Release versioning and failure ordering without builds or remote writes."""
from pathlib import Path
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('release_cloud', ROOT / 'release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
spec = importlib.util.spec_from_file_location('publish_cloud', ROOT / 'tools/publish.py')
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patcher = patch.object(publisher, 'DEVICE_RELEASES', Path(directory.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_device_release_only_accepts_exact_confirmed_bytes(self):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = publisher.NFC_3133
            (root / 'out' / target).mkdir(parents=True)
            (root / 'dist').mkdir()
            face = root / 'dist/tested.face'
            raw = bytearray(0x190)
            raw[:4] = b'\x5a\xa5\x34\x12'
            raw[40:50] = b'913210261\0'
            face.write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            report = dict(target=target, product='chem', experimental=True,
                          output=str(face), output_sha256=digest,
                          firmware_sha256='a' * 64, build_id=0x26113301,
                          watchface_id='913210261')
            manifest = root / 'out' / target / 'build-manifest.json'
            manifest.write_text(json.dumps(report))
            profile = {'firmware_sha256': 'a' * 64}
            record = dict(schema=1, target=target, status='maintainer-device-tested',
                          confirmation='Maintainer confirmed both artifacts on the exact firmware.',
                          firmware_sha256='a' * 64,
                          artifacts={'chem': dict(sha256=digest, build_id=0x26113301,
                                                  watchface_id='913210261'),
                                     'magic': dict(sha256='b' * 64, id='com.chem.magic',
                                                   version=63, version_name='0.2.55')})
            with patch.object(publisher, 'ROOT', root):
                with self.assertRaisesRegex(ValueError, 'experimental'):
                    publisher.release_face(target, profile)
                (publisher.DEVICE_RELEASES / (target + '.json')).write_text(json.dumps(record))
                self.assertEqual(publisher.release_face(target, profile),
                                 (face, 0x26113301, '913210261'))
                manifest.write_text(json.dumps(dict(report, build_id=0x26113302)))
                with self.assertRaisesRegex(ValueError, 'identity'):
                    publisher.release_face(target, profile)
                face.write_bytes(bytes(raw) + b'new build')
                manifest.write_text(json.dumps(dict(report, output_sha256=hashlib.sha256(face.read_bytes()).hexdigest())))
                with self.assertRaisesRegex(ValueError, 'experimental'):
                    publisher.release_face(target, profile)

    def test_device_release_does_not_approve_a_different_firmware(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = publisher.NFC_3133
            pack = root / 'targets' / target
            (pack / 'generated').mkdir(parents=True)
            (pack / 'target.toml').write_text(
                f'target_id="{target}"\nloader="unproven-blocked"\nfirmware_sha256="' + 'a' * 64 + '"\n')
            config = pack / 'generated/chem_target_config.h'
            config.write_text('#define CHEM_SUP_PLATFORM_COMPLETE 0\n')
            record = dict(schema=1, target=target, status='maintainer-device-tested',
                          confirmation='Confirmed on device', firmware_sha256='b' * 64,
                          artifacts={'chem': {'sha256': 'c' * 64}, 'magic': {'sha256': 'd' * 64}})
            approval = publisher.DEVICE_RELEASES / (target + '.json')
            approval.write_text(json.dumps(record))
            with patch.object(publisher, 'ROOT', root):
                with self.assertRaisesRegex(ValueError, 'no production-approved'):
                    publisher.target_profile(target)
                record['firmware_sha256'] = 'a' * 64
                approval.write_text(json.dumps(record))
                self.assertEqual(publisher.target_profile(target)['loader'], 'unproven-blocked')
            self.assertEqual(config.read_text(), '#define CHEM_SUP_PLATFORM_COMPLETE 0\n')

    def test_device_release_requires_both_artifact_hashes(self):
        target = publisher.NFC_3133
        record = dict(schema=1, target=target, status='maintainer-device-tested',
                      confirmation='Confirmed', firmware_sha256='a' * 64, artifacts={'chem': {'sha256': 'b' * 64}})
        (publisher.DEVICE_RELEASES / (target + '.json')).write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, 'Invalid exact-artifact'):
            publisher.device_release(target)

    def test_shared_firmware_hardware_ids_survive_publication(self):
        target_id = 'xiaomi-band-10-nfc-3.1.28'
        catalog = json.loads((ROOT / 'index.json').read_text(encoding='utf-8'))
        target = next(t for t in catalog['targets'] if t['target'] == target_id)
        generated_ids = publisher.TARGETS[target_id][1]
        for model in ('M2456B1', 'M2457B1'):
            self.assertIn(model, target['device_ids'])
            self.assertIn(model, generated_ids)
        self.assertEqual(target['firmware'], '3.1.28')

    def test_magic_release_never_builds_or_syncs_other_projects(self):
        with patch.object(sys, 'argv', ['release.py', 'magic']), \
             patch.object(release, 'git', side_effect=['main', '', '0', 'index.json', 'commit-id']), \
             patch.object(release, 'network_git'), patch.object(release, 'run'), \
             patch.object(release, 'bump_versions') as bump, \
             patch.object(release, 'command') as build, \
             patch.object(release, 'sync_files', return_value=(0x26111309, ['index.json'])) as sync:
            release.main()
        bump.assert_not_called()
        self.assertTrue(build.call_args_list)
        self.assertTrue(all(call.args[0] == 'magic' for call in build.call_args_list))
        self.assertEqual(sync.call_args.args[2], ['magic'])

    def test_catalog_keeps_other_modules_and_targets(self):
        loader = dict(version=10, face_id='913211305', sha256='a')
        music = dict(id='bluetooth_audio', version=90, sha256='music')
        magic = dict(id='com.chem.magic', version=7, sha256='magic')
        other = dict(target='another-device', modules=[])
        original = dict(schema=1, targets=[dict(target='band9', loader=loader, modules=[music, magic]), other])
        target = dict(target='band9', loader=loader, modules=[dict(music, version=91, sha256='new')])
        result = publisher.merge_target(original, target)
        self.assertEqual(result['targets'][1], other)
        self.assertEqual(result['targets'][0]['modules'], [target['modules'][0], magic])
        self.assertEqual(original['targets'][0]['modules'], [music, magic])

    def test_catalog_rejects_reused_versions_and_face_ids(self):
        loader = dict(version=10, face_id='913211305', sha256='a')
        module = dict(id='com.chem.magic', version=7, sha256='magic')
        original = dict(schema=1, targets=[dict(target='band9', loader=loader, modules=[module])])
        for updated_loader, updated_module in [
            (dict(loader, version=11, sha256='b'), module),
            (loader, dict(module, sha256='changed')),
            (loader, dict(module, version=6)),
        ]:
            with self.assertRaises(ValueError):
                publisher.merge_target(original, dict(target='band9', loader=updated_loader, modules=[updated_module]))

    def test_build_output_binds_target_directory_and_hash(self):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'out/nfc').mkdir(parents=True)
            (root / 'dist').mkdir()
            artifact = root / 'dist/Magic-NFC.chem'
            artifact.write_bytes(b'nfc module')
            report = dict(target='nfc', output=str(artifact), sha256=hashlib.sha256(artifact.read_bytes()).hexdigest())
            manifest = root / 'out/nfc/build-manifest.json'
            manifest.write_text(json.dumps(report))
            self.assertEqual(publisher.build_output(root, 'nfc', '.chem'), artifact)
            for invalid in [dict(report, target='band9'), dict(report, sha256='0' * 64),
                            dict(report, output=str(root / 'private.chem')),
                            dict(report, experimental=True)]:
                manifest.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError):
                    publisher.build_output(root, 'nfc', '.chem')

    def test_nfc3133_blocked_before_build_or_publication(self):
        from tools import publish as actual_publisher
        with patch.object(sys, 'argv', ['release.py', 'chem', 'magic', '--skip-build',
                                        '--target', publisher.NFC_3133]), \
             patch.object(actual_publisher, 'target_profile', side_effect=ValueError('not approved')), \
             patch.object(release, 'network_git') as network, \
             patch.object(release, 'sync_files') as sync:
            with self.assertRaisesRegex(ValueError, 'not approved'):
                release.main()
        network.assert_not_called()
        sync.assert_not_called()

    def test_nfc3133_rejects_incomplete_platform(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pack = root / 'targets' / publisher.NFC_3133
            (pack / 'generated').mkdir(parents=True)
            (pack / 'target.toml').write_text(f'target_id="{publisher.NFC_3133}"\nloader="unproven-blocked"\n')
            (pack / 'generated/chem_target_config.h').write_text('#define CHEM_SUP_PLATFORM_COMPLETE 0\n')
            with patch.object(publisher, 'ROOT', root):
                with self.assertRaisesRegex(ValueError, 'no production-approved'):
                    publisher.target_profile(publisher.NFC_3133)

    def test_nfc3133_face_uses_verified_artifact_metadata(self):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target_id = publisher.NFC_3133
            (root / 'out' / target_id).mkdir(parents=True)
            (root / 'dist').mkdir()
            face = root / 'dist/installer.face'
            face.write_bytes(b'fixture only')
            manifest = root / 'out' / target_id / 'build-manifest.json'
            profile = {'firmware_sha256': 'a' * 64}
            report = dict(target=target_id, product='chem', experimental=False,
                          output=str(face), output_sha256=hashlib.sha256(face.read_bytes()).hexdigest(),
                          firmware_sha256=profile['firmware_sha256'], build_id=0x26113301,
                          watchface_id='913211318')
            with patch.object(publisher, 'ROOT', root):
                manifest.write_text(json.dumps(report))
                self.assertEqual(publisher.release_face(target_id, profile),
                                 (face, report['build_id'], report['watchface_id']))
                for changed in ({'firmware_sha256': 'b' * 64}, {'experimental': True},
                                {'build_id': 0}, {'watchface_id': 'missing'}, {'target': 'other'}):
                    manifest.write_text(json.dumps(dict(report, **changed)))
                    with self.assertRaises(ValueError):
                        publisher.release_face(target_id, profile)
                del report['experimental']
                manifest.write_text(json.dumps(report))
                with self.assertRaisesRegex(ValueError, 'lacks a production classification'):
                    publisher.release_face(target_id, profile)

    def test_multi_target_failure_does_not_copy_partial_release(self):
        from tools import publish as actual_publisher
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = '{"schema": 1, "targets": []}\n'
            (root / 'index.json').write_text(original)
            (root / 'README.md').write_text('当前发布：previous\n', encoding='utf-8')

            def stage(repository, music, selected, target_id):
                (repository / 'index.json').write_text('partial')
                (repository / 'new.face').write_bytes(b'partial')
                if target_id == 'nfc':
                    raise ValueError('invalid NFC package')

            with patch.object(actual_publisher, 'publish', side_effect=stage) as publish:
                with self.assertRaises(ValueError):
                    release.sync_files(root, root, ['chem', 'magic'], targets=['band9', 'nfc'])
            self.assertEqual([c.kwargs['target_id'] for c in publish.call_args_list], ['band9', 'nfc'])
            self.assertEqual((root / 'index.json').read_text(), original)
            self.assertFalse((root / 'new.face').exists())

    def test_network_retry_uses_system_proxy_and_timeout(self):
        errors = [subprocess.CalledProcessError(128, 'git'),
                  subprocess.TimeoutExpired('git', 60), None]
        with patch.object(release.urllib.request, 'getproxies', return_value={'https': 'http://127.0.0.1:7897'}), \
             patch.object(release.shutil, 'which', return_value=None), \
             patch.object(release, 'run', side_effect=errors) as run:
            release.network_git(ROOT, 'fetch', 'origin')
        self.assertEqual(run.call_count, 3)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs['env']['https_proxy'], 'http://127.0.0.1:7897')
            self.assertEqual(call.kwargs['env']['GIT_TERMINAL_PROMPT'], '0')
            self.assertEqual(call.kwargs['timeout'], 60)

    def test_network_failure_stops_after_three_attempts(self):
        with patch.object(release.urllib.request, 'getproxies', return_value={}), \
             patch.object(release.shutil, 'which', return_value=None), \
             patch.object(release, 'run', side_effect=subprocess.CalledProcessError(128, 'git')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                release.network_git(ROOT, 'push', 'origin', 'main')
        self.assertEqual(run.call_count, 3)

    def test_changed_artifact_requires_newer_version(self):
        old = dict(version=10, sha256='a')
        release.check_version(dict(version=10, sha256='a'), old)
        release.check_version(dict(version=11, sha256='b'), old)
        for new in (dict(version=9, sha256='a'), dict(version=10, sha256='b')):
            with self.assertRaises(ValueError):
                release.check_version(new, old)

    def test_versions_advance_past_source_and_published_values(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manager = root / 'manager.c'
            manager.write_text('#define CHEM_BAND9_MANAGER_BUILD_ID UINT32_C(0x26111301)\n')
            (root / 'build.toml').write_text('target="band9"\nwatchface_id = "913211301"\n')
            (root / 'index.json').write_text(json.dumps({'targets': [{'target': 'band9',
                'loader': {'version': 0x29111305, 'face_id': '913211305'}}]}))
            with patch.object(release, 'CHEM', root), patch.object(release, 'MANAGER', manager):
                release.bump_versions(root)
            self.assertIn('0x29111306', manager.read_text())
            self.assertIn('913211306', (root / 'build.toml').read_text())

    def test_build_failure_prevents_sync_commit_and_push(self):
        commands = []

        def run(*command, **kwargs):
            commands.append(command)
            if 'face' in command:
                raise subprocess.CalledProcessError(1, command)

        with patch.object(sys, 'argv', ['release.py', 'chem']), \
             patch.object(release, 'git', side_effect=['main', '', '0']), \
             patch.object(release, 'run', side_effect=run), \
             patch.object(release, 'bump_versions'), \
             patch.object(release, 'command', side_effect=subprocess.CalledProcessError(1, 'build')), \
             patch.object(release, 'sync_files') as sync:
            with self.assertRaises(subprocess.CalledProcessError):
                release.main()
        sync.assert_not_called()
        self.assertFalse(any('push' in command or 'commit' in command for command in commands))


if __name__ == '__main__':
    unittest.main()
