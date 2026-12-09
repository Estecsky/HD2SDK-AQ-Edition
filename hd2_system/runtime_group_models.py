"""Locate the model bytes for standalone IAS companions before pure-Patch conversion."""
from collections import defaultdict
from contextlib import contextmanager, ExitStack
from functools import cached_property
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import struct
from zipfile import BadZipFile, ZipFile
import zlib

from . import material_packaging as materials
from .ias_pure.archive_metadata import _disk_stamp, zip_member_stamp
from .physics_packaging import all_published_unit_ids
from .runtime_group import LIMIT


PATCH = re.compile(r'([0-9a-f]{16})\.patch_[0-9]+', re.I)
COMPANION = '.hd2irpack.zip'
SUFFIXES = materials.PACK_SUFFIXES


def _expected(member):
    units = set()
    isolation = {}
    defaults = set()
    for name, data in member['files'].items():
        if not name.endswith(('.isolation.ini', '.difference.ini')):
            continue
        rows = [line.partition('=') for line in data.decode('utf-8-sig').splitlines()]
        fields = {k.strip(): v.strip() for k, _, v in rows}
        grouped = fields.get('manifest_version') == '4' and 'body_base_group' in fields
        for key, _, value in rows:
            key = key.strip()
            if key not in ('unit', 'body_option', 'body_point', 'free_route', 'free_rig_profile'):
                continue
            parts = [part.strip() for part in value.split(',')]
            if not re.fullmatch(r'0x[0-9a-fA-F]{16}', parts[-1], re.I):
                raise ValueError(f'配套路由中的 Unit 身份无效：{name}')
            alias = int(parts[-1], 16)
            if grouped and key == 'body_option' and len(parts) == 4 and parts[-2].lower() == parts[-1].lower():
                # V4 can spell the default using either its stock ID or its isolated author ID.
                defaults.add(alias)
            else:
                units.add(alias)
            if key == 'unit' and name.endswith('.isolation.ini') and len(parts) == 2:
                isolation[int(parts[0], 16)] = alias
    units.update(isolation.get(uid, uid) for uid in defaults)
    if not units:
        raise ValueError(f'配套缺少模型定位所需的 Unit 隔离路由：{member["archive"]}')
    return units


class _Patch:
    def __init__(self, path, stem, archive=None, names=None, *, owner=None, branches=()):
        self.owner = owner
        self.branches = branches
        self.path = path
        self.stem = stem
        self.archive = archive
        self.names = names or {}
        self.name = PurePosixPath(stem).name
        self.arc = self.name.split('.')[0].lower()

    def file_state(self):
        state = []
        for suffix in SUFFIXES:
            part = Path(str(self.path) + suffix)
            if part.is_file():
                stat = part.stat()
                state.append((suffix, stat.st_size, stat.st_mtime_ns))
        return state

    @property
    def source_folder(self):
        if self.archive:
            return self.path, PurePosixPath(self.stem).parent
        return self.path.parent, None

    @contextmanager
    def open(self, suffix):
        if self.archive:
            info = self.names.get(self.stem + suffix)
            if info is None:
                yield None
            else:
                with self.archive.open(info) as stream:
                    yield stream
        else:
            part = Path(str(self.path) + suffix)
            if part.is_file():
                with part.open('rb') as stream:
                    yield stream
            else:
                yield None

    @cached_property
    def entries(self):
        # Inspect the main file only. GPU and Stream payloads can be several GiB.
        if not self.archive:
            self.original_state = self.file_state()
        with self.open('') as stream:
            toc = stream.read()
        if len(toc) < 72:
            raise ValueError(f'模型 Patch 文件头不完整：{self.path} / {self.name}')
        magic, kinds, count = struct.unpack_from('<III', toc)
        start = 72 + 32 * kinds
        end = start + 80 * count
        if magic != 0xf0000011 or end > len(toc):
            raise ValueError(f'模型 Patch 索引无效：{self.path} / {self.name}')
        sizes = [len(toc)]
        for suffix in SUFFIXES[1:]:
            if self.archive:
                info = self.names.get(self.stem + suffix)
                sizes.append(info.file_size if info else 0)
            else:
                part = Path(str(self.path) + suffix)
                sizes.append(part.stat().st_size if part.is_file() else 0)
        entries = {}
        self._offsets = {}
        for i in range(start, end, 80):
            uid, kind, at, stream_at, gpu_at = struct.unpack_from('<5Q', toc, i)
            size, stream_size, gpu_size = struct.unpack_from('<3I', toc, i + 56)
            if ((size and (at < end or at + size > sizes[0]))
                    or (gpu_size and gpu_at + gpu_size > sizes[1])
                    or (stream_size and stream_at + stream_size > sizes[2])
                    or (uid, kind) in entries):
                raise ValueError(f'模型 Patch 索引重复或三件套数据缺失、截断：{self.path} / {self.name}')
            entries[uid, kind] = memoryview(toc)[at:at + size]
            self._offsets[uid, kind] = ((gpu_at, gpu_size), (stream_at, stream_size))
        return entries

    @cached_property
    def units(self):
        return {uid for uid, kind in self.entries if kind == materials.UNIT_TYPE}

    def saved_revision(self, record):
        ids = all_published_unit_ids(record['plan'])
        if not self.units.issuperset(ids):
            return False
        # Same wire digest as physics_update_io.units_digest, with bounded reads of
        # only the selected units' GPU/stream ranges even in a multi-GiB archive.
        digest = hashlib.sha256()
        for uid in ids:
            digest.update(struct.pack('<Q', uid))
            for part in self.fingerprint((uid, materials.UNIT_TYPE)):
                digest.update(part)
        return digest.hexdigest() == record['export_patch']['units_sha256']

    def fingerprint(self, key):
        result = [hashlib.sha256(self.entries[key]).digest()]
        for suffix, (offset, size) in zip(SUFFIXES[1:], self._offsets[key]):
            digest = hashlib.sha256()
            if size:
                with self.open(suffix) as source:
                    source.seek(offset)
                    while size:
                        block = source.read(min(1024 * 1024, size))
                        if not block:
                            raise ValueError(f'读取资源时模型文件已改变：{self.path}')
                        digest.update(block)
                        size -= len(block)
            result.append(digest.digest())
        return tuple(result)


def _unicode_path(extra, raw):
    name = None
    at = 0
    while at < len(extra):
        if len(extra) - at < 4:
            raise ValueError('ZIP 扩展字段不完整')
        tag, size = struct.unpack_from('<HH', extra, at)
        field = extra[at + 4:at + 4 + size]
        if len(field) != size:
            raise ValueError('ZIP 扩展字段不完整')
        if tag == 0x7075:
            if (name is not None or size <= 5 or field[0] != 1
                    or zlib.crc32(raw) != int.from_bytes(field[1:5], 'little')):
                raise ValueError('ZIP Unicode 路径字段无效、重复或 CRC 错误')
            name = field[5:].decode('utf-8')
            if name.startswith('\ufeff') or '\x00' in name:
                raise ValueError('ZIP Unicode 路径无效')
        at += 4 + size
    return name


def _zip_path(info, archive=None):
    """Use the raw central-directory spelling on all supported Python versions."""
    legacy = info.orig_filename
    raw = legacy.encode('utf-8' if info.flag_bits & 0x800 else 'cp437')
    name = _unicode_path(info.extra, raw)
    if archive is not None:
        fp = archive.fp
        fp.seek(info.header_offset)
        header = fp.read(30)
        if len(header) != 30 or header[:4] != b'PK\x03\x04':
            raise ValueError(f'ZIP 本地成员头损坏：{legacy}')
        flags, method = struct.unpack_from('<HH', header, 6)
        n, size = struct.unpack_from('<HH', header, 26)
        if flags != info.flag_bits or method != info.compress_type or fp.read(n) != raw:
            raise ValueError(f'ZIP 本地成员与中央目录不一致：{legacy}')
        if _unicode_path(fp.read(size), raw) != name or (flags & 0x800 and name not in (None, legacy)):
            raise ValueError(f'ZIP Unicode 路径与本地成员不一致：{legacy}')
    return (name or legacy).replace('\\', '/')


def _manifest_scopes(archive, names, stems):
    """Map Patch stems to their closest HD2MM manifest and active author branches."""
    from .ias_pure.ordinary_archive import _key, _scope

    owners = {key.removesuffix('manifest.json'): key for key in names if PurePosixPath(key).name == 'manifest.json'}
    by_owner = defaultdict(set)
    for stem in stems:
        prefix = max((p for p in owners if stem.startswith(p)), key=len, default=None)
        by_owner[prefix].add(stem)
    scopes = {}
    for prefix, members in by_owner.items():
        if prefix is None:
            scopes.update(dict.fromkeys(sorted(members), (None, frozenset())))
            continue
        info = names[owners[prefix]]
        if info.file_size > 8 * 1024 * 1024:
            raise ValueError(f'模型 manifest.json 超过 8 MiB：{archive.filename}')
        meta = json.loads(archive.read(info).decode('utf-8-sig'))
        if not isinstance(meta, dict):
            raise ValueError('模型 manifest.json 必须是对象')
        # Include/Exclude apply to each physical member, including its sidecars.
        files = {_key(stem[len(prefix):] + suffix) for stem in members for suffix in SUFFIXES if stem + suffix in names}

        def scope(node, field, default):
            if field not in node:
                return default
            paths = node[field]
            if not isinstance(paths, list):
                raise ValueError(f'模型清单 {field} 必须是路径列表')
            return _scope(files, [path for path in paths if path != ''])

        mounted = scope(meta, 'Include', files) - scope(meta, 'Exclude', set())
        active = defaultdict(set)
        claimed = set()

        def visit(options, parent, inherited, excluded):
            if not isinstance(options, list):
                raise ValueError('模型清单 Options/SubOptions 必须是选项列表')
            for index, node in enumerate(options):
                if isinstance(node, str):
                    node = {'Include': [node]}
                if not isinstance(node, dict):
                    raise ValueError('模型清单选项格式无效')
                branch = parent + (index,)
                included = scope(node, 'Include', inherited)
                removed = excluded | scope(node, 'Exclude', set())
                children = node.get('SubOptions', [])
                if 'Include' in node or 'Exclude' in node or not children:
                    claimed.update(included)
                    for key in included & mounted - removed:
                        active[key].add(branch)
                visit(children, branch, included, removed)

        options = meta.get('Options', [])
        visit(options, (), files, set())
        if options and not any(active.get(_key(stem[len(prefix):])) for stem in members):
            # A manifest naming absent folders must not turn the whole ZIP into a shared scope.
            continue
        for stem in sorted(members):
            def activation(key):
                local = _key(key[len(prefix):])
                if local not in mounted or (local in claimed and local not in active):
                    return None
                branches = active[local]
                # A nested override controls its files even if a broad parent includes them.
                return frozenset(b for b in branches if not any(b != c and c[:len(b)] == b for c in branches))

            branches = activation(stem)
            if any(activation(stem + ext) != branches for ext in SUFFIXES[1:] if stem + ext in names):
                raise ValueError(f'模型主文件与附属成员受不同的作者选项控制：{stem}')
            if branches is not None:
                scopes[stem] = (owners[prefix], branches)
    return scopes


def _discover(paths, arcs, stack, *, explicit_zip=None):
    patches = []
    for path in sorted(paths):
        if PATCH.fullmatch(path.name):
            if path.name.split('.')[0].lower() in arcs:
                patches.append(_Patch(path, path.name.lower()))
            continue
        if path != explicit_zip and (path.suffix.lower() != '.zip' or path.name.lower().endswith(COMPANION)):
            continue
        try:
            archive = ZipFile(path)
        except BadZipFile:
            if path == explicit_zip:
                raise
            continue
        if not any(PATCH.fullmatch(leaf) and leaf.split('.')[0] in arcs for info in archive.infolist()
                   for leaf in [PurePosixPath(info.filename.replace('\\', '/')).name.lower()]):
            archive.close()
            continue
        stack.enter_context(archive)
        names = {}
        aliases = {}
        duplicates = set()
        for info in archive.infolist():
            name = _zip_path(info, archive)
            legacy = info.orig_filename.replace('\\', '/')
            old = new = ''
            for a, b in zip(legacy.split('/'), name.split('/'), strict=True):
                old += '/' + a.casefold()
                new += '/' + b.casefold()
                for spelling in (old, new):
                    if aliases.setdefault(spelling, (old, new)) != (old, new):
                        raise ValueError(f'模型 ZIP 中存在路径别名冲突：{path} / {name}')
            key = name.lower()
            if key in names:
                duplicates.add(key)
            names[key] = info
        stems = [stem for stem in names if PATCH.fullmatch(PurePosixPath(stem).name)]
        relevant = [stem for stem in stems if PurePosixPath(stem).name.split('.')[0] in arcs]
        if not relevant or ('manifest.json' in names and any(stem.startswith('addon/' + materials.ARCHIVE_NAME + '.patch_')
                                                            for stem in relevant)):
            archive.close()
            continue
        if any(PurePosixPath(key).name == 'manifest.json' for key in duplicates):
            raise ValueError(f'模型 ZIP 中的 manifest.json 重名：{path}')
        scopes = _manifest_scopes(archive, names, stems)
        for stem, (owner, branches) in scopes.items():
            if any(stem + ext in duplicates for ext in (*SUFFIXES, COMPANION)):
                raise ValueError(f'模型 ZIP 含重名路径：{path} / {stem}')
            patches.append(_Patch(path, stem, archive, names, owner=owner, branches=branches))
    return patches


def _same_companion(data, selected):
    if data == selected:
        return True
    # Re-zipping identical standalone data changes its outer bytes and timestamps.
    try:
        with ZipFile(io.BytesIO(selected)) as expected, ZipFile(io.BytesIO(data)) as actual:
            entries = actual.infolist()
            if (len(entries) != len(expected.infolist()) or sum(i.file_size for i in entries) > LIMIT
                    or set(actual.namelist()) != set(expected.namelist())):
                return False
            return all(actual.read(name) == expected.read(name) for name in expected.namelist())
    except BadZipFile:
        return False


def _choose(path, member, patches, records, protected, *, grouped=False, model_zip=None):
    arc = member['archive']
    expected = _expected(member)
    canonical = path.name.lower().removesuffix(COMPANION)
    if grouped or not PATCH.fullmatch(canonical):
        canonical = ''
    record_paths = {}
    for record in records:
        plan, locator = record['plan'], record.get('export_patch')
        if locator and (plan['project_id'].lower(), plan['archive_name'].lower()) == (member['project'], arc):
            key = Path(locator['path']).resolve(), locator.get('member', '').replace('\\', '/').lower()
            record_paths.setdefault(key, []).append(record)
    exact_bytes = None
    def matches(data):
        nonlocal exact_bytes
        if exact_bytes is None:
            exact_bytes = path.read_bytes()
        if _same_companion(data, exact_bytes):
            return True
        if not grouped:
            return False
        # A model ZIP can embed the original standalone member of the selected group.
        try:
            with ZipFile(io.BytesIO(data)) as nested:
                infos = nested.infolist()
                if (len(infos) > 4096 or sum(i.file_size for i in infos) > LIMIT
                        or len(infos) != len(set(nested.namelist()))):
                    return False
                names = set(nested.namelist()) - {'icon.jpg', 'icon.jpeg', 'icon.png'}
                return names == member['files'].keys() and all(nested.read(n) == member['files'][n] for n in names)
        except BadZipFile:
            return False
    candidates = []
    problems = []
    partial = {}
    material_layers = []
    for patch in patches:
        if patch.arc != arc:
            continue
        binding = record_paths.get((patch.path, patch.stem if patch.archive else ''), ())
        nearby = patch.path.parent == path.parent
        if not (binding or nearby or patch.path == model_zip):
            continue
        nested = patch.names.get(patch.stem + COMPANION)
        if nested is not None:
            if nested.file_size > LIMIT or not matches(patch.archive.read(nested)):
                # A separately exported physics update may differ from the original
                # bundled companion. Only an independently verified scene revision can bind it.
                if not binding:
                    continue
                nested = None
        if not patch.archive and not binding:
            sidecar = Path(str(patch.path) + COMPANION)
            if sidecar != path and sidecar.is_file():
                if sidecar.stat().st_size > LIMIT or not matches(sidecar.read_bytes()):
                    continue
        is_side_by_side = nearby and not patch.archive and patch.name == canonical
        eligible = not canonical or canonical == patch.name or nested
        try:
            units = patch.units
            if eligible and binding and not any(patch.saved_revision(r) for r in binding):
                problems.append((4, f'保存记录中的 Unit 校验与模型不符：{patch.path} / {patch.name}'))
                continue
        except (ValueError, OSError, BadZipFile) as error:
            if eligible and (is_side_by_side or binding or nested):
                problems.append((4 if binding else 3 if nested else 2, str(error)))
            continue
        if units and units.intersection(expected):
            material_layers.append(patch)
        if not eligible:
            continue
        if expected <= units:
            protected.add(patch.path)
            rank = 4 if binding else 3 if nested else 2 if is_side_by_side else 1
            candidates.append((rank, (patch,)))
        elif patch.archive and expected.intersection(units):
            partial.setdefault((patch.path, patch.owner, patch.branches), []).append(patch)
    families = _material_families(material_layers)
    # A packaged model can split distinct Unit sets across several Patch numbers,
    # and a subset of those Units can have its own material overlay.
    for parts in partial.values():
        covered = set()
        joined = []
        for family in dict.fromkeys(families.get(p, (p,)) for p in parts):
            matches = expected.intersection(set().union(*(p.units for p in family)))
            if covered.intersection(matches):
                break
            covered.update(matches)
            joined.extend(family)
        else:
            if covered == expected:
                candidates.append((1, tuple(joined)))
                protected.update(p.path for p in joined)
    best = max((rank for rank, _ in candidates), default=0)
    if problems and max(problems)[0] > best:
        raise ValueError(max(problems)[1])
    if not candidates:
        raise ValueError(f'{path.name} 找不到对应的模型 Patch（{arc}）；请把该版本的模型三件套或模型 ZIP 放到配套旁边')
    matching = {frozenset(p for part in parts for p in families.get(part, (part,)))
                for rank, parts in candidates if rank == best}
    if len(matching) != 1:
        names = '、'.join(f'{p.path.name}/{p.name}' if p.archive else p.name for parts in matching for p in parts)
        raise ValueError(f'{path.name} 匹配多个模型版本：{names}；请将对应版本单独放在配套目录')
    selected = matching.pop()
    return tuple(p for p in material_layers if p in selected)


def _material_families(nearby):
    # A recolor writes some of the same Units as its base. Only join numbered
    # siblings when every changed Unit is accounted for by its new materials.
    from .ias_pure.material_layers import same_mesh_material_edit, slot

    by_folder = defaultdict(list)
    for patch in nearby:
        by_folder[patch.source_folder, patch.owner, patch.branches].append(patch)
    families = {}
    for siblings in by_folder.values():
        owners = {}
        for p in sorted(siblings, key=lambda patch: slot(patch.name)):
            supplied = {uid for uid, kind in p.entries if kind == materials.MATERIAL_TYPE}
            parents = set()
            material_edit = False
            if supplied:
                for uid in p.units:
                    key = uid, materials.UNIT_TYPE
                    if uid not in owners:
                        continue
                    prev = owners[uid]
                    if slot(prev.name) == slot(p.name):
                        parents.clear()
                        break
                    if prev.entries[key] == p.entries[key]:
                        if prev.fingerprint(key) != p.fingerprint(key):
                            parents.clear()
                            break
                        parents.add(prev)
                        continue
                    if (tuple(size for _, size in prev._offsets[key]) != tuple(size for _, size in p._offsets[key])
                            or not same_mesh_material_edit(prev.entries[key], p.entries[key], supplied)):
                        parents.clear()
                        break
                    material_edit = True
                    parents.add(prev)
            family = {p}
            if material_edit:
                for parent in parents:
                    family.update(families[parent])
            group = tuple(sorted(family, key=lambda patch: slot(patch.name)))
            for member in group:
                families[member] = group
            owners.update(dict.fromkeys(p.units, p))
    return families


def _material_options(models, patches):
    """Prove an independently activatable option supplies only the models' materials."""
    selected = set()
    owners = {(p.path, p.owner) for p in models if p.owner}
    for path, owner in owners:
        siblings = [p for p in patches if (p.path, p.owner) == (path, owner)]
        matching = [p for p in models if (p.path, p.owner) == (path, owner)]
        branches = {b for p in matching for b in p.branches}
        present = {key for p in siblings if not p.branches or p in matching for key in p.entries}
        referenced = {mid for p in matching for (uid, kind), data in p.entries.items()
                      if kind == materials.UNIT_TYPE for mid in materials.unit_material_ids(data)}
        options = defaultdict(list)
        for patch in siblings:
            if patch.branches and not any(b == chosen[:len(b)] for b in patch.branches for chosen in branches):
                options[patch.branches].append(patch)
        complementary = []
        for parts in options.values():
            keys = {key for p in parts for key in p.entries}
            supplied = {uid for uid, kind in keys if kind == materials.MATERIAL_TYPE}
            if (supplied and supplied <= referenced and keys.isdisjoint(present)
                    and all(kind in materials.RESOURCE_TYPES for _, kind in keys)):
                complementary.append(parts)
        if len(complementary) > 1:
            raise ValueError(f'多个独立材质选项与所选模型匹配，请分别选择对应版本：{path}')
        if complementary:
            selected.update(complementary[0])
    return selected


def _linked_materials(models, patches, projects, companions):
    material_ids = set()
    texture_ids = set()
    for patch in models:
        for (uid, kind), data in patch.entries.items():
            if kind == materials.UNIT_TYPE:
                material_ids.update(materials.unit_material_ids(data))
            elif kind == materials.MATERIAL_TYPE:
                texture_ids.update(materials.material_texture_ids(data))
    packaged = {p.path for p in models if p.archive}
    folders = {p.path.parent for p in models}
    arcs = {p.arc for p in models}
    candidates = []
    owned = set()
    options = _material_options(models, patches)
    selected = {p: None for p in models}
    for patch in patches:
        if patch in models:
            continue
        owners = [m for m in models if m.path == patch.path and m.owner == patch.owner] if patch.archive else []
        if patch.archive and not owners or not patch.archive and patch.path.parent not in folders:
            continue
        active = (not patch.branches or any(b == chosen[:len(b)] for m in owners
                  for chosen in m.branches for b in patch.branches))
        if patch.arc not in arcs | {materials.ARCHIVE_NAME}:
            # A native config carries its own archive ID. Require the same author option
            # or a sibling model directory in an unmanifested, matched model package.
            if (owners and active and (patch.owner or any(patch.source_folder == m.source_folder for m in owners))
                    and patch.entries.keys() == {(int(patch.arc, 16), 0x27862fe24795319c)}):
                selected[patch] = None
            continue
        if not active and patch not in options:
            continue
        if not patch.archive:
            manifest = Path(str(patch.path) + materials.MANIFEST_SUFFIX)
            if manifest.is_file():
                if json.loads(manifest.read_text(encoding='utf8')).get('project_id') not in projects:
                    continue
                owned.add(patch)
        try:
            entries = patch.entries
        except ValueError:
            if patch.path in packaged:
                raise
            continue
        if patch in options or (owners and active and entries.keys() == {(int(patch.arc, 16), 0x27862fe24795319c)}):
            selected[patch] = None
        elif (active and patch.path in packaged and patch.arc in arcs and not patch.units and
                any(m.path == patch.path and m.arc == patch.arc and PurePosixPath(m.stem).parent ==
                    PurePosixPath(patch.stem).parent for m in models)):
            selected[patch] = None
            for (uid, kind), data in entries.items():
                if kind == materials.MATERIAL_TYPE:
                    texture_ids.update(materials.material_texture_ids(data))
        elif entries and all(kind in materials.RESOURCE_TYPES for _, kind in entries):
            candidates.append(patch)
    providers = defaultdict(list)
    whole = set(selected)
    for patch in [*selected, *candidates]:
        priority = 3 if patch in whole else 2 if patch.archive else 1
        for key in patch.entries:
            if key[1] in materials.RESOURCE_TYPES:
                providers[key].append((priority, patch))
    # Resolve material providers before their textures so a discarded version
    # cannot pull its texture dependencies into the result.
    for kind, ids in ((materials.MATERIAL_TYPE, material_ids), (materials.TEXTURE_TYPE, texture_ids)):
        for uid in sorted(ids):
            key = uid, kind
            choices = providers.get(key)
            if not choices:
                continue
            priority = max(rank for rank, _ in choices)
            choices = [p for rank, p in choices if rank == priority]
            # Numbered layers authored together in a model ZIP have an explicit loading order.
            # Loose files beside a companion can instead belong to several independent projects.
            packaged_layers = (all(p.path in packaged for p in choices)
                               and len({(p.source_folder, p.arc, p.branches) for p in choices}) == 1
                               and len({int(p.name.rsplit('_', 1)[1]) for p in choices}) == len(choices))
            if not packaged_layers and len(choices) > 1 and len({p.fingerprint(key) for p in choices}) != 1:
                names = '、'.join(f'{p.path.name}/{p.name}' if p.archive else p.name for p in choices)
                raise ValueError(f'材质或贴图 {uid:016x} 匹配多个内容不同的版本：{names}')
            for patch in choices if packaged_layers else choices[:1]:
                if patch.path in packaged:
                    # Preserve the complete author-owned material file, including unreferenced rows.
                    selected[patch] = None
                elif patch not in whole:
                    selected.setdefault(patch, set()).add(key)
                if kind == materials.MATERIAL_TYPE:
                    texture_ids.update(materials.material_texture_ids(patch.entries[key]))
    for patch, keys in selected.items():
        if not keys or len(keys) == len(patch.entries):
            continue
        if patch not in owned and not _sole_loose_family(patch, models, companions):
            raise ValueError(f'独立材质只有部分资源与模型匹配，无法确定整件文件归属：{patch.path}；'
                             '请使用原作者模型包或将该版本配套、模型和独立材质放在专用目录')
    return tuple(selected)


def _sole_loose_family(material, models, companions):
    folder = material.path.parent
    local = {p.path for p in models if not p.archive and p.path.parent == folder}
    slots = {int(p.name.rsplit('_', 1)[1]) for p in local}
    if slots != {int(material.name.rsplit('_', 1)[1])} or not any(p.parent == folder for p in companions):
        return False
    # A separately unpacked author's kit contains only this model family. A shared
    # working directory, another companion or an alternative revision is ambiguous.
    for path in folder.iterdir():
        if not path.is_file():
            continue
        if PATCH.fullmatch(path.name) and path not in local | {material.path}:
            return False
        if path.suffix.casefold() in {'.zip', '.7z', '.rar'} and path not in companions:
            return False
    return True


def _source_paths(paths, records, arcs):
    sources = {p.resolve() for d in {p.parent for p in paths} for p in d.iterdir() if p.is_file()}
    for record in records:
        plan, locator = record['plan'], record.get('export_patch')
        if locator and plan['archive_name'].lower() in arcs:
            source = Path(locator['path']).resolve()
            if source.is_file():
                sources.add(source)
                sources.update(p.resolve() for p in source.parent.glob(materials.ARCHIVE_NAME + '.patch_*')
                               if PATCH.fullmatch(p.name) and p.is_file())
    return sources.difference(paths)


def _select(members, patches, records, grouped, model_zip, companions):
    protected = set()
    models = list(dict.fromkeys(patch for path, member in members
                                for patch in _choose(path, member, patches, records, protected,
                                                     grouped=grouped, model_zip=model_zip)))
    projects = {member['project'] for _, member in members}
    return _linked_materials(models, patches, projects, companions=companions), protected


class SelectedModels:
    """Read matched model resources directly from loose files or open ZIP members."""
    def __init__(self, selected, protected):
        self.names = {}
        self.sources = protected.copy()
        self._groups = defaultdict(list)
        self._selected = tuple(selected)
        folders = {}
        for patch in selected:
            folder = folders.setdefault(patch.source_folder, str(len(folders)))
            stem = folder + '/' + patch.name
            self._groups[patch.arc].append(stem)
            self.sources.add(patch.path)
            for suffix in SUFFIXES:
                if patch.archive:
                    if patch.stem + suffix not in patch.names:
                        continue
                else:
                    part = Path(str(patch.path) + suffix)
                    if not part.is_file():
                        continue
                    self.sources.add(part.resolve())
                self.names[stem + suffix] = (patch, suffix)

    def groups(self):
        return self._groups

    def resource_groups(self, stems, armor, reader=None):
        from .ias_pure.material_layers import armor_groups
        if reader is None:
            from .ias_pure.patch_layout import read_group as reader
        folders = defaultdict(list)
        for stem in sorted(stems):
            folders[PurePosixPath(stem).parent].append(stem)
        for siblings in folders.values():
            yield from armor_groups(self, siblings, armor, reader)

    def source_path(self, key):
        patch, suffix = self.names[key]
        if patch.archive:
            return _zip_path(patch.names[patch.stem + suffix])
        return patch.path.as_posix() + suffix

    def source_stamp(self, key):
        patch, suffix = self.names[key]
        if patch.archive:
            return zip_member_stamp(patch.archive, patch.names[patch.stem + suffix])
        return _disk_stamp(Path(str(patch.path) + suffix).stat().st_mtime_ns)

    def read(self, key):
        patch, suffix = self.names[key]
        with patch.open(suffix) as source:
            if source is None:
                raise ValueError(f'已选模型成员已消失：{self.source_path(key)}')
            return source.read()

    def verify_sources(self):
        for patch in self._selected:
            if not patch.archive and patch.file_state() != patch.original_state:
                raise ValueError(f'读取期间模型三件套已改变：{patch.path}')


@contextmanager
def open_selected_models(members, *, locators=(), grouped=False, model_zip=None, destination=None):
    """Locate exactly the models belonging to the selected companions and keep readers alive."""
    paths = {path for path, _ in members}
    records = tuple(locators)
    arcs = {member['archive'] for _, member in members}
    sources = {model_zip} if model_zip else _source_paths(paths, records, arcs)
    with ExitStack() as stack:
        patches = _discover(sources, arcs | {materials.ARCHIVE_NAME}, stack, explicit_zip=model_zip)
        # The previous output can live beside the loose family. Keep it in model
        # discovery for overwrite protection, but exclude it from ownership evidence.
        known_files = paths.copy()
        if destination is not None and destination.resolve().parent in {p.parent for p in paths}:
            known_files.add(destination.resolve())
        selected, protected = _select(members, patches, records, grouped, model_zip, companions=known_files)
        model = SelectedModels(selected, protected)
        yield model
        model.verify_sources()
