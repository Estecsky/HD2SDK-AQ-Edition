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
import uuid
from zipfile import BadZipFile, ZipFile
import zlib

from .material_packaging import (ARCHIVE_NAME as MAIN, PACK_SUFFIXES as SUFFIXES, UNIT_TYPE,
                                 MATERIAL_TYPE, RESOURCE_TYPES)
from .ias_pure.archive_metadata import _disk_stamp, zip_member_stamp
from .physics_packaging import all_published_unit_ids
from .resource_isolation import BONES, PACKAGE
from .runtime_group import LIMIT, is_documentation
from . import mod_icon, saved_package_context


PATCH = re.compile(r'([0-9a-f]{16})\.patch_[0-9]+', re.I)
COMPANION = '.hd2irpack.zip'
RENDER_CONFIG = 0x27862FE24795319C
LUA = 0xA14E8DFA2CD117E2
OWNER = re.compile(rb'-- HD2-Addon: mods/ias_port/ias_[0-9a-f]{32}(?:\r?\n|$)')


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
    def __init__(self, path, stem, archive=None, names=None):
        self.owner = None
        self.branches = ()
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
    def candidate_kind(self):
        # Classify candidates by their TOC, without reading any resource payload or sidecar.
        size = self.names[self.stem].file_size if self.archive else self.path.stat().st_size
        with self.open('') as stream:
            header = stream.read(72)
            if len(header) < 72:
                raise ValueError(f'模型 Patch 文件头不完整：{self.path} / {self.name}')
            magic, kinds, count = struct.unpack_from('<III', header)
            if magic != 0xf0000011 or 72 + 32 * kinds + 80 * count > size:
                raise ValueError(f'模型 Patch 索引无效：{self.path} / {self.name}')
            types = {row[1] for row in struct.iter_unpack('<3QII', stream.read(32 * kinds))}
            if UNIT_TYPE in types:
                return UNIT_TYPE
            if types and types <= {BONES, PACKAGE}:
                return PACKAGE if PACKAGE in types else BONES
            if MATERIAL_TYPE in types and types <= RESOURCE_TYPES:
                return MATERIAL_TYPE
            if types == {RENDER_CONFIG} and count == 1:
                if struct.unpack('<QQ', stream.read(16)) == (int(self.arc, 16), RENDER_CONFIG):
                    return RENDER_CONFIG
        return None

    @cached_property
    def entries(self):
        # Index the three payload ranges. Model discovery never needs their contents.
        if not self.archive:
            self.original_state = self.file_state()
        size = self.names[self.stem].file_size if self.archive else self.path.stat().st_size
        with self.open('') as stream:
            header = stream.read(72)
            if len(header) < 72:
                raise ValueError(f'模型 Patch 文件头不完整：{self.path} / {self.name}')
            magic, kinds, count = struct.unpack_from('<III', header)
            start = 72 + 32 * kinds
            end = start + 80 * count
            if magic != 0xf0000011 or end > size:
                raise ValueError(f'模型 Patch 索引无效：{self.path} / {self.name}')
            stream.seek(start)
            rows = stream.read(80 * count)
            if len(rows) != 80 * count:
                raise ValueError(f'模型 Patch 索引截断：{self.path} / {self.name}')
        self._main_size = size
        self._data_start = end
        entries = {}
        for i in range(0, len(rows), 80):
            uid, kind, at, stream_at, gpu_at = struct.unpack_from('<5Q', rows, i)
            size, stream_size, gpu_size = struct.unpack_from('<3I', rows, i + 56)
            if (uid, kind) in entries:
                raise ValueError(f'模型 Patch 索引重复：{self.path} / {self.name}')
            entries[uid, kind] = ((at, size), (gpu_at, gpu_size), (stream_at, stream_size))
        return entries

    def validate_ranges(self):
        entries = self.entries
        if self.archive:
            sizes = {ext: self.names[self.stem + ext].file_size for ext in SUFFIXES
                     if self.stem + ext in self.names}
        else:
            sizes = {ext: size for ext, size, _ in self.original_state}
        for (at, size), (gpu_at, gpu_size), (stream_at, stream_size) in entries.values():
            if ((size and (at < self._data_start or at + size > self._main_size))
                    or (gpu_size and gpu_at + gpu_size > sizes.get('.gpu_resources', 0))
                    or (stream_size and stream_at + stream_size > sizes.get('.stream', 0))):
                raise ValueError(f'模型三件套数据缺失、截断：{self.path} / {self.name}')

    @cached_property
    def units(self):
        if self.candidate_kind != UNIT_TYPE:
            return set()
        return {uid for uid, kind in self.entries if kind == UNIT_TYPE}

    def saved_revision(self, record):
        ids = all_published_unit_ids(record['plan'])
        if not self.units.issuperset(ids):
            return False
        self.validate_ranges()
        # Same wire digest as physics_update_io.units_digest, with bounded reads of
        # only the selected units' GPU/stream ranges even in a multi-GiB archive.
        digest = hashlib.sha256()
        for uid in ids:
            digest.update(struct.pack('<Q', uid))
            for part in self.fingerprint((uid, UNIT_TYPE)):
                digest.update(part)
        return digest.hexdigest() == record['export_patch']['units_sha256']

    def fingerprint(self, key):
        result = []
        for suffix, (offset, size) in zip(SUFFIXES, self.entries[key]):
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

    def material(self, uid):
        """Read a shader source without loading or repackaging the rest of a material pack."""
        self.validate_ranges()
        parts = []
        for suffix, (offset, size) in zip(SUFFIXES, self.entries[uid, MATERIAL_TYPE]):
            if not size:
                parts.append(b'')
                continue
            with self.open(suffix) as stream:
                if stream is None:
                    raise ValueError(f'缺少材质附属文件：{self.name}{suffix}')
                stream.seek(offset)
                data = stream.read(size)
                if len(data) != size:
                    raise ValueError(f'材质数据被截断：{self.name}{suffix}')
                parts.append(data)
        main, gpu, stream = parts
        return main, stream, gpu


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


def _generated_model(archive, meta):
    # SDK output has a v5 identity and a registered owner Lua inside the core patch.
    try:
        if uuid.UUID(str(meta.get('Guid', ''))).version != 5:
            return False
    except ValueError:
        return False
    prefix = 'addon/' + MAIN + '.patch_'
    entries = {i.filename.replace('\\', '/').lower(): i for i in archive.infolist()
               if i.filename.replace('\\', '/').lower().startswith(prefix)}
    for stem in entries:
        if not PATCH.fullmatch(PurePosixPath(stem).name):
            continue
        core = _Patch(Path(archive.filename), stem, archive, entries)
        try:
            if core.candidate_kind != UNIT_TYPE:
                continue
            for (_, kind), ((offset, size), _, _) in core.entries.items():
                if kind != LUA or size < 8:
                    continue
                with core.open('') as stream:
                    stream.seek(offset)
                    length, version = struct.unpack('<II', stream.read(8))
                    if version == 2 and length == size - 8 and OWNER.match(stream.read(min(length, 96))):
                        return True
        except (ValueError, OSError, BadZipFile, struct.error):
            continue
    return False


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
        if not prefix and any(stem.startswith('addon/') for stem in members) and _generated_model(archive, meta):
            return {}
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


def _discover(paths, required, stack, *, explicit_zip=None, include_materials=False):
    patches = []
    companions = []
    arcs = required.keys()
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
        duplicates = set()
        for info in archive.infolist():
            leaf = PurePosixPath(info.orig_filename.replace('\\', '/')).name.lower()
            if leaf.startswith(MAIN + '.patch_') and MAIN not in arcs and not include_materials:
                continue
            if leaf != 'manifest.json':
                match = PATCH.match(leaf)
                if not match or leaf[match.end():] not in (*SUFFIXES, COMPANION):
                    continue
            key = _zip_path(info).lower()
            if key in names:
                duplicates.add(key)
            names[key] = info
        stems = [stem for stem in names if PATCH.fullmatch(PurePosixPath(stem).name)]
        relevant = [stem for stem in stems if PurePosixPath(stem).name.split('.')[0] in arcs]
        if not relevant:
            archive.close()
            continue
        candidates = {}
        for stem in stems:
            patch = _Patch(path, stem, archive, names)
            try:
                kind = patch.candidate_kind
                if kind == UNIT_TYPE and not patch.units.intersection(required.get(patch.arc, ())):
                    continue
            except (ValueError, BadZipFile, OSError):
                if patch.arc not in arcs:
                    continue
                kind = UNIT_TYPE  # Report a malformed model if the companion identifies it.
            if ((patch.arc in arcs and kind in (UNIT_TYPE, BONES, PACKAGE)) or kind == RENDER_CONFIG
                    or (include_materials and kind == MATERIAL_TYPE)):
                candidates[stem] = (patch, kind)
        if not any(kind == UNIT_TYPE for patch, kind in candidates.values()):
            continue
        checked = {stem + ext for stem in candidates for ext in (*SUFFIXES, COMPANION) if stem + ext in names}
        checked.update(key for key in names if PurePosixPath(key).name == 'manifest.json'
                       and any(stem.startswith(key.removesuffix('manifest.json')) for stem in candidates))
        aliases = {}
        for key in checked:
            if key in duplicates:
                raise ValueError(f'模型 ZIP 含重名路径：{path} / {key}')
            info = names[key]
            name = _zip_path(info, archive)
            old = new = ''
            for a, b in zip(info.orig_filename.replace('\\', '/').split('/'), name.split('/'), strict=True):
                old += '/' + a.casefold()
                new += '/' + b.casefold()
                for spelling in (old, new):
                    if aliases.setdefault(spelling, (old, new)) != (old, new):
                        raise ValueError(f'模型 ZIP 中存在路径别名冲突：{path} / {name}')
        scopes = _manifest_scopes(archive, names, candidates)
        for stem, (owner, branches) in scopes.items():
            patch, kind = candidates[stem]
            patch.owner, patch.branches = owner, branches
            if kind == UNIT_TYPE:
                patches.append(patch)
            else:
                companions.append(patch)
    return patches, companions


def _same_companion(data, member):
    """Bind by the archive's runtime members. Packaging and artwork may change."""
    expected = member['files']
    try:
        with ZipFile(io.BytesIO(data)) as nested:
            infos = nested.infolist()
            names = set(nested.namelist())
            if (len(infos) > 4098 or len(infos) != len(names)
                    or sum(i.file_size for i in infos) > LIMIT):
                return False
            if 'mod_group.json' in names:
                meta = json.loads(nested.read('mod_group.json'))
                matches = [r for r in meta['members'] if r['project'] == member['project']
                           and r['archive'] == member['archive']]
                if len(matches) != 1:
                    return False
                owned = {row['path'] for row in matches[0]['files']}
            else:
                owned = names - set(mod_icon.MEMBER_NAMES) - {n for n in names if is_documentation(n)}
            return owned == expected.keys() and all(n in names and nested.read(n) == content
                                                     for n, content in expected.items())
    except (BadZipFile, ValueError, KeyError, TypeError):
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
    candidates = []
    problems = []
    partial = {}
    for patch in patches:
        if patch.arc != arc:
            continue
        binding = record_paths.get((patch.path, patch.stem if patch.archive else ''), ())
        nearby = patch.path.parent == path.parent
        if (records and not binding) or not (binding or nearby or patch.path == model_zip):
            continue
        nested = patch.names.get(patch.stem + COMPANION)
        if nested is not None:
            if nested.file_size > LIMIT or not _same_companion(patch.archive.read(nested), member):
                # A separately exported physics update may differ from the original
                # bundled companion. Only an independently verified scene revision can bind it.
                if not binding:
                    continue
                nested = None
        if not patch.archive and not binding:
            sidecar = Path(str(patch.path) + COMPANION)
            if sidecar != path and sidecar.is_file():
                if sidecar.stat().st_size > LIMIT or not _same_companion(sidecar.read_bytes(), member):
                    continue
        is_side_by_side = nearby and not patch.archive and patch.name == canonical
        eligible = not canonical or canonical == patch.name or nested
        if not eligible:
            continue
        try:
            units = patch.units
            if binding and not any(patch.saved_revision(r) for r in binding):
                problems.append((4, f'保存记录中的 Unit 校验与模型不符：{patch.path} / {patch.name}'))
                continue
        except (ValueError, OSError, BadZipFile) as error:
            if is_side_by_side or binding or nested:
                problems.append((4 if binding else 3 if nested else 2, str(error)))
            continue
        if expected <= units:
            protected.add(patch.path)
            rank = 4 if binding else 3 if nested else 2 if is_side_by_side else 1
            candidates.append((rank, (patch,)))
        elif patch.archive and expected.intersection(units):
            partial.setdefault((patch.path, patch.owner, patch.branches), []).append(patch)
    # A single packaged model may store distinct parts in separate numbered patches.
    for parts in partial.values():
        covered = set()
        for part in parts:
            matched = expected.intersection(part.units)
            if covered.intersection(matched):
                break
            covered.update(matched)
        else:
            if covered == expected:
                candidates.append((1, tuple(parts)))
                protected.update(p.path for p in parts)
    best = max((rank for rank, _ in candidates), default=0)
    if problems and max(problems)[0] > best:
        raise ValueError(max(problems)[1])
    if not candidates:
        return ()
    matching = {parts for rank, parts in candidates if rank == best}
    if len(matching) != 1:
        names = '、'.join(f'{p.path.name}/{p.name}' if p.archive else p.name for parts in matching for p in parts)
        raise ValueError(f'{path.name} 匹配多个模型版本：{names}；请将对应版本单独放在配套目录')
    return matching.pop()


def _model_companions(models, companions):
    """Match supplemental patches only inside the chosen archive and author branch."""
    for patch in companions:
        for model in models:
            if model.path != patch.path or model.owner != patch.owner:
                continue
            if patch.candidate_kind not in (RENDER_CONFIG, MATERIAL_TYPE):
                if patch.arc != model.arc or patch.source_folder != model.source_folder:
                    continue
            elif not patch.owner and patch.source_folder != model.source_folder:
                continue
            if patch.branches and not any(branch == active[:len(branch)]
                                          for branch in patch.branches for active in model.branches):
                continue
            yield patch
            break


def _source_paths(paths, arcs):
    sources = set()
    for directory in {p.parent for p in paths}:
        for path in directory.iterdir():
            name = path.name.lower()
            patch = PATCH.fullmatch(name)
            if (patch and patch[1] in arcs) or (name.endswith('.zip') and not name.endswith(COMPANION)):
                if path.is_file():
                    sources.add(path.resolve())
    return sources.difference(paths)


class SelectedModels:
    """Read matched model resources directly from loose files or open ZIP members."""
    def __init__(self, selected, protected):
        self.names = {}
        self.sources = protected.copy()
        self._groups = defaultdict(list)
        self._selected = tuple(selected)
        self._material_patches = {}
        self._material_cache = {}
        self._used_materials = set()
        folders = {}
        for patch in selected:
            patch.validate_ranges()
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

    def index_morph_materials(self, selected, companions, arcs):
        """Separate authoring packs supply only referenced materials to the morph compiler."""
        for arc in arcs:
            models = [p for p in selected if p.arc == arc]
            candidates = list(_model_companions(models, companions))
            for folder in {p.path.parent for p in models if not p.archive}:
                for path in folder.glob(MAIN + '.patch_*'):
                    if not PATCH.fullmatch(path.name) or not path.is_file():
                        continue
                    patch = _Patch(path, path.name.lower())
                    try:
                        if patch.candidate_kind == MATERIAL_TYPE:
                            candidates.append(patch)
                    except (ValueError, OSError, struct.error):
                        continue
            self._material_patches[arc] = candidates

    def morph_material(self, arc, uid):
        key = arc, uid
        if key in self._material_cache:
            return self._material_cache[key]
        result = None
        for patch in self._material_patches.get(arc, ()):
            if (uid, MATERIAL_TYPE) not in patch.entries:
                continue
            parts = patch.material(uid)
            self._used_materials.add(patch)
            if result is not None and parts != result:
                raise ValueError(f'多份配套材质 {uid:016x} 的内容不一致')
            result = parts
        self._material_cache[key] = result
        return result

    def resource_groups(self, stems, armor, reader):
        # The companion has already selected the model patches by their Unit IDs.
        for stem in stems:
            yield reader(self, stem)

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
        for patch in (*self._selected, *self._used_materials):
            if not patch.archive and patch.file_state() != patch.original_state:
                raise ValueError(f'读取期间模型三件套已改变：{patch.path}')


@contextmanager
def open_selected_models(members, *, locators=(), grouped=False, model_zip=None, destination=None):
    """Locate exactly the models belonging to the selected companions and keep readers alive."""
    selected, pending = [], []
    protected = set()
    required = defaultdict(set)
    morph_arcs = set()
    for path, member in members:
        if any(name.endswith('.hd2morph') for name in member['files']):
            morph_arcs.add(member['archive'])
        expected = _expected(member)
        stem = path.name.lower().removesuffix(COMPANION)
        exact = path.with_name(stem)
        if not model_zip and not grouped and PATCH.fullmatch(stem) and exact.is_file():
            # An explicitly paired sibling wins even if an old scene points at another revision.
            patch = _Patch(exact, stem)
            if patch.arc != member['archive'] or not expected <= patch.units:
                raise ValueError(f'配套旁的同名模型与所选 Unit 不匹配：{exact}')
            selected.append(patch)
        else:
            pending.append((path, member))
            required[member['archive']].update(expected)

    companions = []
    with ExitStack() as stack:
        if pending:
            paths = {path for path, _ in pending}
            sources = {model_zip} if model_zip else _source_paths(paths, required.keys())
            candidate_errors = {}
            patches = []
            for source in sorted(sources):
                try:
                    candidates, attached = _discover((source,), required, stack, explicit_zip=model_zip,
                                                     include_materials=bool(morph_arcs))
                except (ValueError, BadZipFile, OSError) as exc:
                    if source == model_zip:
                        raise
                    candidate_errors[source] = exc
                    continue
                patches.extend(candidates)
                companions.extend(attached)
            missing = []
            for path, member in pending:
                matched = _choose(path, member, patches, (), protected, grouped=grouped, model_zip=model_zip)
                if matched:
                    selected.extend(matched)
                else:
                    missing.append((path, member))
            if missing:
                ids = {(member['project'], member['archive']) for _, member in missing}
                records = (saved_package_context.model_locators(locators, ids)
                           if isinstance(locators, str) else tuple(locators))
                locations = {Path(r['export_patch']['path']).resolve() for r in records if r.get('export_patch')
                             and (r['plan']['project_id'], r['plan']['archive_name']) in ids}
                if model_zip:
                    locations.intersection_update({model_zip})
                extra, old_companions = _discover({p for p in locations - sources if p.is_file()}, required, stack,
                                                  include_materials=bool(morph_arcs))
                companions.extend(old_companions)
                for path, member in missing:
                    matched = _choose(path, member, [p for p in (*patches, *extra) if p.path in locations],
                                      records, protected, grouped=grouped, model_zip=model_zip)
                    if not matched:
                        for candidate, error in candidate_errors.items():
                            if candidate.parent == path.parent or candidate in locations:
                                raise ValueError(f'{candidate.name}：{error}') from error
                        raise ValueError(f'{path.name} 找不到对应的模型 Patch（{member["archive"]}）；'
                                         '请把该版本的模型三件套或模型 ZIP 放到配套旁边')
                    selected.extend(matched)
        selected = list(dict.fromkeys(selected))
        if morph_arcs:
            materials = [p for p in companions if p.candidate_kind == MATERIAL_TYPE]
            companions = [p for p in companions if p.candidate_kind != MATERIAL_TYPE]
        model = SelectedModels([*selected, *_model_companions(selected, companions)], protected)
        if morph_arcs:
            model.index_morph_materials(selected, materials, morph_arcs)
        if destination is not None and destination.resolve() in model.sources:
            raise ValueError('输出路径不能覆盖配套对应的模型源文件')
        yield model
        model.verify_sources()
