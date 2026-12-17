"""Compile the selected on-disk companions and their matching model members."""
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile

from . import mod_icon
from .runtime_group import LEAF, LIMIT, collect_group, is_documentation


class CompanionReader:
    def __init__(self, files, *, verified_manifest=None):
        self._files = dict(files)
        self.verified_hashes = {row['path']: row['sha256'].lower()
                                for member in (verified_manifest or {}).get('members', ())
                                for row in member['files']}

    def read(self, name):
        return self._files[name]

    def namelist(self):
        return list(self._files)


def existing_group(source, name_override=None, icon_path=None):
    """Read a distribution group with its stable identity and verified file ownership."""
    if not source.is_file() or source.stat().st_size > LIMIT:
        raise ValueError('配套 ZIP 缺失或超过 256 MiB')
    with ZipFile(source) as archive:
        if 'mod_group.json' not in archive.namelist():
            return None
        infos = archive.infolist()
        if (len(infos) > 4098 or sum(i.file_size for i in infos) > LIMIT
                or len({i.filename.casefold() for i in infos}) != len(infos)
                or any((i.external_attr >> 16) & 0xf000 == 0xa000 or i.external_attr & 0x400 for i in infos)):
            raise ValueError('配套组超过读取上限或含重复路径、符号链接')
        manifest = json.loads(archive.read('mod_group.json'))
        if (not isinstance(manifest, dict) or not re.fullmatch('[0-9a-fA-F]{32}', str(manifest.get('id', '')))
                or not isinstance(manifest.get('members'), list) or not 1 <= len(manifest['members']) <= 64):
            raise ValueError('配套组的身份或成员清单无效')
        if name_override:
            name = name_override.strip()
            if not name or len(name) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ValueError('Mod 组名称无效')
            manifest['name'] = name
        files, members, arcs = {}, [], set()
        for row in manifest['members']:
            if not isinstance(row, dict) or not isinstance(row.get('files'), list):
                raise ValueError('配套组的成员清单无效')
            project, arc = row.get('project'), row.get('archive')
            if (not isinstance(project, str) or not re.fullmatch('[0-9a-f]{32}', project)
                    or not isinstance(arc, str) or not re.fullmatch('[0-9a-f]{16}', arc) or arc in arcs):
                raise ValueError('配套组有重复或无效的装备归档')
            arcs.add(arc)
            payload = {}
            for record in row['files']:
                key = record.get('path') if isinstance(record, dict) else None
                if (not isinstance(key, str) or key in files or not key.startswith('HD2IndependentRig/')
                        or not LEAF.fullmatch(key.removeprefix('HD2IndependentRig/')) or key not in archive.NameToInfo):
                    raise ValueError(f'配套成员路径缺失、无效或重复：{key}')
                data = archive.read(key)
                if hashlib.sha256(data).hexdigest() != str(record.get('sha256')).lower():
                    raise ValueError(f'配套成员摘要不匹配：{key}')
                payload[key] = files[key] = data
            members.append((source, dict(project=project, archive=arc, files=payload)))
        extras = set(archive.namelist()) - files.keys() - {'mod_group.json'}
        icons = extras.intersection(mod_icon.MEMBER_NAMES)
        if len(icons) > 1 or any(not is_documentation(n) for n in extras - icons - {'mod_info.json'}):
            raise ValueError('配套组含归属不明的文件或多个图标')
        icon = mod_icon.read(icon_path)
        if icons and icon is None:
            original = icons.pop()
            icon = mod_icon.validate_member(original, archive.read(original))
        if icon is not None:
            files[mod_icon.member_name(icon)] = icon
        if 'mod_info.json' in extras:
            files['mod_info.json'] = archive.read('mod_info.json')
        files['mod_group.json'] = json.dumps(manifest, ensure_ascii=False).encode()
    return manifest, files, members


def write_pure_group(inputs, target, *, identity, name, overwrite=False, icon_path=None, locators=(), game_data=None,
                     existing_name=None, export_armory_preview=False, morph_report=None):
    from .pure_patch_converter import paired_output
    from .runtime_group_models import open_selected_models

    target = Path(target).absolute()
    paths = [Path(item).resolve() for item in inputs]
    if target.resolve() in paths or (icon_path and target.resolve() == Path(icon_path).resolve()):
        raise ValueError('输出路径不能覆盖输入文件')
    with paired_output(target, overwrite) as result:
        existing = existing_group(paths[0], existing_name, icon_path) if len(paths) == 1 else None
        manifest, files, members = existing or collect_group(paths, identity=identity, name=name, icon_path=icon_path)
        with open_selected_models(members, locators=locators, grouped=bool(existing), destination=target) as model:
            from .ias_pure.solver_export import export_paired
            options = dict(game_data=game_data, export_armory_preview=export_armory_preview)
            if morph_report:
                options['morph_report'] = morph_report
            export_paired(model, CompanionReader(files, verified_manifest=manifest), paths[0], result, **options)
    return manifest
