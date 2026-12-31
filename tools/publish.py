#!/usr/bin/env python3
"""Publish verified local build outputs into a Chem module repository (no push)."""
from pathlib import Path
import hashlib
import importlib.util
import json
import re
import shutil
import tomllib
import zipfile

from tools.projects import projects

ROOT = projects()['chem']['path']
DEVICE_RELEASES = Path(__file__).resolve().parents[1] / 'releases'

NFC_3133 = 'xiaomi-band-10-nfc-3.1.33'
TARGETS = {
    'xiaomi-band-9-3.1.35': ('xiaomi-band-9', [
        'M2346B1', 'miwear.watch.n66tc', 'n66tc', 'N66TC', 'xiaomi.watch.n66', 'M2345B1']),
    'xiaomi-band-10-nfc-3.1.28': ('xiaomi-band-10-nfc', [
        'o66nfc', 'O66NFC', 'miwear.watch.o66nfc', 'xiaomi.watch.o66nfc', 'M2456B1', 'M2457B1']),
    NFC_3133: ('xiaomi-band-10-nfc', ['o66nfc', 'miwear.watch.o66nfc']),
}


def device_release(target):
    if target != NFC_3133:
        return None
    path = DEVICE_RELEASES / (target + '.json')
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding='utf-8'))
    if (record.get('schema') != 1 or record.get('target') != target or
            record.get('status') != 'maintainer-device-tested' or
            not isinstance(record.get('confirmation'), str) or not record['confirmation'].strip() or
            not re.fullmatch(r'[0-9a-f]{64}', record.get('firmware_sha256', '')) or
            not isinstance(record.get('artifacts'), dict) or
            set(record['artifacts']) != {'chem', 'magic'}):
        raise ValueError('Invalid exact-artifact device release record')
    for item in record['artifacts'].values():
        if not isinstance(item, dict) or not re.fullmatch(r'[0-9a-f]{64}', item.get('sha256', '')):
            raise ValueError('Device release must bind both tested artifact hashes')
    return record


def device_artifact(target, suffix, digest):
    record = device_release(target)
    name = {'.face': 'chem', '.chem': 'magic'}.get(suffix)
    if record and name and record['artifacts'][name]['sha256'] == digest:
        return record['artifacts'][name]
    return None


def verified_output(project, target, suffix):
    report = json.loads((project / 'out' / target / 'build-manifest.json').read_text(encoding='utf-8'))
    if not isinstance(report, dict) or not isinstance(report.get('output'), str):
        raise ValueError('Invalid build manifest')
    source = Path(report['output']).resolve()
    if report.get('target') != target or source.parent != (project / 'dist').resolve() or source.suffix != suffix:
        raise ValueError('Build output does not match project and target')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if digest != report.get('output_sha256', report.get('sha256')):
        raise ValueError('Artifact does not match its successful build manifest')
    if report.get('experimental', target == NFC_3133) is not False:
        if device_artifact(target, suffix, digest) is None:
            raise ValueError(f'Build is experimental or lacks a production classification: {target}')
    return source, report


def build_output(project, target, suffix):
    return verified_output(project, target, suffix)[0]


def target_profile(target_id):
    pack = ROOT / 'targets' / target_id
    profile = tomllib.loads((pack / 'target.toml').read_text(encoding='utf-8'))
    if profile.get('target_id') != target_id:
        raise ValueError(f'Target pack identity mismatch: {target_id}')
    if target_id == NFC_3133:
        config = (pack / 'generated/chem_target_config.h').read_text(encoding='utf-8')
        if (profile.get('loader', 'unproven-blocked') == 'unproven-blocked' or
                not re.search(r'^#define CHEM_SUP_PLATFORM_COMPLETE 1$', config, re.M)):
            record = device_release(target_id)
            if record is None or record['firmware_sha256'] != profile.get('firmware_sha256'):
                raise ValueError(f'{target_id}: no production-approved Chem installer target or matching device release; catalog unchanged')
    return profile


def release_face(target_id, profile):
    face, report = verified_output(ROOT, target_id, '.face')
    version, face_id = report.get('build_id'), report.get('watchface_id')
    if (report.get('product') != 'chem' or
            report.get('firmware_sha256') != profile['firmware_sha256'] or
            type(version) is not int or not 0 < version <= 0xffffffff or
            not isinstance(face_id, str) or not re.fullmatch(r'[0-9]{9}', face_id)):
        raise ValueError(f'{target_id}: the production FACE manifest does not match the target')
    tested = device_artifact(target_id, '.face', hashlib.sha256(face.read_bytes()).hexdigest())
    if tested is not None:
        raw = face.read_bytes()
        if (tested.get('build_id') != version or tested.get('watchface_id') != face_id or
                len(raw) < 0x190 or raw[:4] != b'\x5a\xa5\x34\x12' or
                raw[40:50] != face_id.encode('ascii') + b'\0'):
            raise ValueError('Tested Chem installer identity does not match the release record')
    return face, version, face_id

def merge_target(catalog, target):
    if catalog.get('schema') != 1:
        raise ValueError('Unsupported repository schema')
    previous = next((t for t in catalog['targets'] if t['target'] == target['target']), None)
    if previous:
        def check(new, old):
            if new['version'] < old['version'] or (new['version'] == old['version'] and new['sha256'] != old['sha256']):
                raise ValueError('Changed artifacts require a newer version')
        check(target['loader'], previous['loader'])
        if target['loader']['sha256'] != previous['loader']['sha256'] and target['loader']['face_id'] == previous['loader']['face_id']:
            raise ValueError('Changed installer requires a new watchface ID')
        modules = {m['id']: m for m in previous['modules']}
        for item in target['modules']:
            if item['id'] in modules:
                check(item, modules[item['id']])
            modules[item['id']] = item
        target['modules'] = list(modules.values())
    return {**catalog, 'targets': [target if t['target'] == target['target'] else t
                                 for t in catalog['targets']] if previous else [*catalog['targets'], target]}


def publish(repository, music, magic=None, selected=('chem', 'music', 'magic'), target_id=None):
    config = tomllib.loads((ROOT / 'build.toml').read_text(encoding='utf-8'))
    default_target = config['target']
    config['target'] = target_id or default_target
    if config['target'] not in TARGETS:
        raise ValueError('Unsupported publication target: ' + config['target'])
    model, device_ids = TARGETS[config['target']]
    profile = target_profile(config['target'])
    previous_path = repository / 'index.json'
    previous = json.loads(previous_path.read_text(encoding='utf-8')) if previous_path.exists() else {'schema': 1, 'targets': []}
    old_target = next((t for t in previous['targets'] if t['target'] == config['target']), None)
    if old_target is not None and old_target['firmware_sha256'] != profile['firmware_sha256']:
        raise ValueError(f'Firmware digest changed for {config["target"]}; use a different exact target')
    if old_target is None and 'chem' not in selected:
        raise ValueError('Publish Chem before publishing modules for a new target')
    if 'chem' in selected and config['target'] == NFC_3133:
        face, build_id, face_id = release_face(config['target'], profile)
    elif 'chem' in selected:
        face = build_output(ROOT, config['target'], '.face')
        # The backend contains mutually exclusive 3.1.33 and production
        # build IDs. Cloud publication must use the production branch for
        # the exact target being published, not the first textual match.
        source_text = (ROOT / 'manager/target/lvgl_v8/chem_manager_target_lvgl_v8.c').read_text(encoding='utf-8')
        version = re.search(
            r'#else\s+#define CHEM_BAND9_MANAGER_BUILD_ID\s+UINT32_C\((0x[0-9a-fA-F]+)\)',
            source_text)
        if version is None:
            # Minimal test fixtures may contain only one definition.
            version = re.search(r'#define CHEM_BAND9_MANAGER_BUILD_ID\s+UINT32_C\((0x[0-9a-fA-F]+)\)', source_text)
        if not version:
            raise ValueError('Missing framework release revision')
        build_id, face_id = int(version[1], 16), config['watchface_id']
    spec = importlib.util.spec_from_file_location('chem_native_package', ROOT / 'scripts/package-module.py')
    packer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packer)
    base = Path(model) / profile['firmware_version']
    copies = []

    def artifact(source, directory):
        relative = base / directory / source.name
        data = source.read_bytes()
        copies.append((source, relative))
        return {'path': relative.as_posix(), 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

    def module(project, directory):
        settings = tomllib.loads((project / 'build.toml').read_text(encoding='utf-8'))
        source = build_output(project, config['target'], '.chem')
        with zipfile.ZipFile(source) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            signed, elf = archive.read('receipt.bin'), archive.read('module.elf')
            packer.verify_receipt(signed)
            if (manifest['id'] != signed[32:64].split(b'\0', 1)[0].decode('ascii') or
                manifest['target'] != signed[64:112].split(b'\0', 1)[0].decode('ascii') or
                manifest['version'] != int.from_bytes(signed[20:24], 'little') or
                manifest['artifact_size'] != len(elf) or len(elf) != int.from_bytes(signed[24:28], 'little') or
                manifest['artifact_sha256'] != hashlib.sha256(elf).hexdigest() or
                hashlib.sha256(elf).digest() != signed[144:176] or
                manifest['firmware_sha256'] != signed[112:144].hex()):
                raise ValueError(directory + ' manifest does not match signed receipt')
            for resource in manifest['resources']:
                data = archive.read('resources/' + resource['name'])
                if len(data) != resource['size'] or hashlib.sha256(data).hexdigest() != resource['sha256']:
                    raise ValueError(directory + ' resource does not match manifest')
        if manifest['target'] != config['target'] or manifest['firmware_sha256'] != profile['firmware_sha256']:
            raise ValueError(directory + ' does not match target firmware')
        tested = device_artifact(config['target'], '.chem', hashlib.sha256(source.read_bytes()).hexdigest())
        if tested is not None and any(tested.get(key) != manifest[key]
                                      for key in ('id', 'version', 'version_name')):
            raise ValueError('Tested module identity does not match the release record')
        result = {key: manifest[key] for key in ('id', 'name', 'version', 'version_name')}
        if settings.get('cloud', {}).get('description'):
            result['description'] = settings['cloud']['description']
        return {**result, **artifact(source, directory)}

    modules = [module(music, 'NoirMusic')] if 'music' in selected else []
    magic = magic if magic is not None else projects()['magic']['path']
    resources = None
    if 'magic' in selected:
        modules.append(module(magic, 'Magic'))
        settings = tomllib.loads((magic / 'build.toml').read_text(encoding='utf-8'))
        spec = importlib.util.spec_from_file_location('magic_resources', magic / 'scripts/package.py')
        compiler = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(compiler)
        resources = {'schema': 1, 'target': config['target'], 'packages': []}
        # Resource assets are firmware-specific; the default sample is not an NFC conversion.
        samples = settings.get('cloud', {}).get('resource_packages', {}) if config['target'] == default_target else {}
        for filename, source_dir in samples.items():
            if Path(filename).name != filename or not filename.endswith('.magic'):
                raise ValueError('Invalid resource package filename')
            source_root = (magic / source_dir).resolve()
            if not source_root.is_relative_to(magic.resolve()):
                raise ValueError('Resource source leaves project')
            source = magic / 'dist' / filename
            if compiler.build(source_root) != source.read_bytes():
                raise ValueError(filename + ' does not match resource sources; rebuild first')
            metadata = json.loads((source_root / 'magic.json').read_text(encoding='utf-8'))
            resources['packages'].append({'id': metadata['id'], 'name': metadata['name'], **artifact(source, 'Magic')})
        for source, filename in [(magic / 'docs/cloud.md', 'README.md'), (magic / 'CHANGELOG.md', 'CHANGELOG.md'),
                                 (magic / 'NOTICE.md', 'NOTICE.md'), (magic / 'LICENSE', 'LICENSE')]:
            copies.append((source, base / 'Magic' / filename))

    if 'chem' in selected:
        loader = {'version': build_id, 'face_id': face_id, **artifact(face, 'chem-loader')}
    else:
        loader = old_target['loader']
    target = {'model': model, 'firmware': profile['firmware_version'],
              'target': config['target'], 'firmware_sha256': profile['firmware_sha256'],
              'device_ids': device_ids,
              'loader': loader,
              'modules': modules}
    record = device_release(config['target'])
    if record is not None:
        if (loader['sha256'] != record['artifacts']['chem']['sha256'] or
                any(item['sha256'] != record['artifacts']['magic']['sha256'] for item in modules)):
            raise ValueError('Device release only permits the exact tested installer and module')
        target['validation'] = {'status': record['status'],
                                'record': 'releases/' + config['target'] + '.json'}
    catalog_path = repository / 'index.json'
    catalog = merge_target(previous, target)
    for source, relative in copies:
        destination = repository / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    if resources is not None:
        (repository / base / 'Magic/resources.json').write_text(json.dumps(resources, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('Published local repository: ' + str(repository))
    print('Remote URL unchanged; no commit or push performed.')
