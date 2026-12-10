"""Read just the stock equipment and shared preview Unit variants from installed game data."""
from bisect import bisect_right
from collections import defaultdict
from contextlib import contextmanager, ExitStack
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import struct

from ...stingray.hash import murmur32_hash, murmur64_hash
from ..material_packaging import ARCHIVE_NAME, UNIT_TYPE
from .lifecycle import physical_contracts


BONES = murmur64_hash(b'bones')
PACKAGE = murmur64_hash(b'package')
CHUNK = struct.Struct('<QQIIBB6x')


def load_catalog():
    """Load the v2.2.18 equipment metadata without opening the game archives."""
    return json.loads(Path(__file__).with_name('stock_catalog.json').read_bytes())


class _GameData:
    def __init__(self, root, wanted, stack):
        self.root = root
        self.stack = stack
        self.handles = {}
        self.chunks = {}
        self.packages = {}
        self.pending_segments = {}
        self.cached_packages = {}
        self.slim = None
        index = root / 'bundles.nxa'
        if index.is_file():
            from ...utils import slim
            self.slim = slim
            if slim.package_contents and Path(slim.game_data_folder).resolve() == root:
                self.cached_packages = {name: slim.package_contents[name] for name in wanted
                                        if name in slim.package_contents}
            else:
                # Retain packed segment descriptors only. Peer maps are expanded on first use.
                data = slim.decompress_dsar(str(index))
                count, = struct.unpack_from('<I', data, 16)
                for i in range(24, 24 + 24 * count, 24):
                    size, at, segments, offset = struct.unpack_from('<QIII', data, i)
                    name = data[at:data.index(b'\0', at)].decode()
                    if name in wanted:
                        self.pending_segments[name] = size, segments, data[offset:offset + segments * 16]

    def _open_segments(self, name):
        cached = self.cached_packages.pop(name, None)
        if cached is not None:
            self._register(name, cached.size,
                           [(e.original_archive_offset, e.start_offset, e.bundle_index) for e in cached.entries])
        elif name in self.pending_segments:
            size, count, packed = self.pending_segments.pop(name)
            if len(packed) != 16 * count:
                raise ValueError(f'游戏原始分段索引截断：{name}')
            self._register(name, size, list(struct.iter_unpack('<QI3xB', packed)))
        else:
            raise FileNotFoundError(f'游戏目录缺少原始归档：{name}')

    def _register(self, name, size, rows):
        rows.sort()
        self.packages[name] = ([r[0] for r in rows] + [size], rows)

    def _physical(self, path, offset, size):
        if not size:
            return b''
        if path not in self.handles:
            stream = self.stack.enter_context(path.open('rb'))
            self.handles[path] = stream
            if stream.read(4) == b'DSAR':
                stream.seek(8)
                count, = struct.unpack('<I', stream.read(4))
                if 32 + count * CHUNK.size > path.stat().st_size:
                    raise ValueError(f'游戏 DSAR 块索引损坏：{path.name}')
                stream.seek(32)
                rows = list(CHUNK.iter_unpack(stream.read(CHUNK.size * count)))
                self.chunks[path] = ([r[0] for r in rows], rows)
        stream = self.handles[path]
        if path not in self.chunks:
            stream.seek(offset)
            data = stream.read(size)
        else:
            starts, rows = self.chunks[path]
            pos = offset
            index = bisect_right(starts, pos) - 1
            parts = []
            while pos < offset + size and 0 <= index < len(rows):
                start, disk, uncompressed, compressed, method, _ = rows[index]
                if not start <= pos < start + uncompressed:
                    break
                count = min(start + uncompressed, offset + size) - pos
                if method == 0:
                    stream.seek(disk + pos - start)
                    block = stream.read(count)
                elif method == 3:
                    if self.slim is None:
                        from ...utils import slim
                        self.slim = slim
                    stream.seek(disk)
                    raw = self.slim.block.decompress(stream.read(compressed), uncompressed_size=uncompressed)
                    block = raw[pos - start:pos - start + count]
                else:
                    raise ValueError(f'游戏 DSAR 压缩类型 {method} 不受支持：{path.name}')
                parts.append(block)
                pos += count
                index += 1
            data = b''.join(parts)
        if len(data) != size:
            raise ValueError(f'游戏原始数据缺失或截断：{path.name} @ {offset} + {size}')
        return data

    def read(self, name, offset, size):
        if not size:
            return b''
        path = self.root / name
        if path.is_file():
            return self._physical(path, offset, size)
        if name not in self.packages:
            self._open_segments(name)
        starts, rows = self.packages[name]
        if not rows or offset < starts[0] or offset + size > starts[-1]:
            raise ValueError(f'游戏原始归档资源范围无效：{name} @ {offset} + {size}')
        index = bisect_right(starts, offset) - 1
        parts = []
        while size:
            original, bundle_offset, bundle = rows[index]
            take = min(size, starts[index + 1] - offset)
            parts.append(self._physical(self.root / f'bundles.{bundle:02d}.nxa',
                                        bundle_offset + offset - original, take))
            size -= take
            offset += take
            index += 1
        return b''.join(parts)

    def entries(self, arc):
        magic, kinds, count = struct.unpack('<III', self.read(arc, 0, 12))
        if magic != 0xf0000011 or kinds > 4096 or count > 1000000:
            raise ValueError(f'游戏原始归档索引无效：{arc}')
        rows = self.read(arc, 72 + 32 * kinds, 80 * count)
        return struct.iter_unpack('<7Q6I', rows)


class _Stock:
    def __init__(self, root, equipment, stack):
        self.catalog = load_catalog()
        selected = {tuple(row) for row in equipment.values()}
        # A known registry pins the actual Package and Unit bytes, not just their IDs.
        # Older loose and slim installations retain the SDK's live archive discovery.
        registry = root / 'game' / 'generated_customization_armor_sets.dl_bin'
        version_index = None
        if registry.is_file():
            digest = hashlib.sha256(registry.read_bytes()).hexdigest()
            path = Path(__file__).with_name('stock-indexes') / (digest + '.json')
            if path.is_file():
                version_index = json.loads(path.read_bytes())
                for arc, _ in selected:
                    if not version_index.get(arc, {}).get('package'):
                        raise ValueError(f'当前游戏装备索引中没有可用的原版装备归档：{arc}')
        self.expected = {}
        requested = defaultdict(set)
        for contract in self.catalog['stock_contracts']:
            arc = contract['archive']
            for recipe in contract['recipes']:
                identity = arc, recipe['key']
                if identity in selected:
                    requested[identity].update(p['resource'] for p in recipe['parts'])
        if requested.keys() != selected or not requested:
            raise ValueError(f'纯 Patch 装备表缺少所选装备或归档：{sorted(selected - requested.keys())}')
        needed = set.union(*requested.values())
        arcs = {arc for arc, _ in requested}
        self.required_units = defaultdict(set)
        owners = defaultdict(set)
        for contract in physical_contracts(self.catalog):
            arc = contract['archive']
            for recipe in contract['recipes']:
                keys = {p['resource'] for p in recipe['parts']}
                if (arc, recipe['key']) in selected:
                    self.required_units[arc].update(keys)
                shared = keys & needed
                if shared:
                    owners[arc].update(shared)
        # Legacy IAS jobs may name the representative archive with a variant
        # key. Accept their original Package without adding a fictitious owner.
        for arc in arcs:
            owners.setdefault(arc, set())
        files = {name for arc in owners for name in (arc, arc + '.gpu_resources')}
        self.game = _GameData(root, files | {ARCHIVE_NAME}, stack)
        self.index = {}
        self.locations = {}
        self.bone_refs = defaultdict(list)
        self.bone_tables = {}
        self.bone_strings = {}
        self.owners = owners
        self.version_index = version_index
        for arc in sorted(arcs):
            self._index_units(arc, required=True)
        for row in self.game.entries(ARCHIVE_NAME):
            arc = f'{row[0]:016x}'
            if row[1] == PACKAGE and arc in arcs:
                ref = arc + '/package'
                if version_index is not None:
                    self.expected[ref] = version_index[arc]['package']
                self.locations[ref] = (ARCHIVE_NAME, row[2], row[7])
                self.index[arc]['package'] = ref
        if any('package' not in self.index[arc] for arc in arcs):
            raise ValueError('游戏基础归档缺少所选装备的 Package 资源')
        self.read = lru_cache(maxsize=16)(self._read)
        stack.callback(self.read.cache_clear)

    def _index_units(self, arc, *, required=False):
        """Index selected equipment immediately; fetch peer TOCs only to verify shared hosts."""
        if arc in self.index or arc not in self.owners:
            return
        keys = self.owners[arc]
        indexed = self.version_index.get(arc, {}).get('units', {}) if self.version_index is not None else None
        if indexed is not None:
            keys = keys.intersection(indexed)
            self.required_units[arc].intersection_update(indexed)
        units = {}
        for row in self.game.entries(arc):
            uid, kind = row[:2]
            key = f'{uid:016x}'
            ref = f'{arc}/{key}'
            if kind == UNIT_TYPE and key in keys:
                if row[8]:
                    if required:
                        raise ValueError(f'不支持流式原版网格：{ref}')
                    continue
                if indexed is not None:
                    self.expected[ref], self.expected[ref + '.gpu'] = indexed[key]
                units[key] = [ref, ref + '.gpu']
                self.locations[ref] = (arc, row[2], row[7])
                self.locations[ref + '.gpu'] = (arc + '.gpu_resources', row[4], row[9])
            elif kind == BONES and required:
                self.bone_refs[arc].append((arc, row[2], row[7]))
        missing = self.required_units.get(arc, set()) - units.keys()
        if missing:
            raise ValueError(f'游戏原始装备归档 {arc} 缺少登记部件：{", ".join(sorted(missing))}')
        self.index[arc] = {'units': units}

    def preview_units(self, arc):
        self._index_units(arc)
        return self.index.get(arc, {}).get('units', {})

    def complete_bone_names(self, known, hashes, archives):
        """Resolve only missing Unit hashes in bone tables belonging to its selected archives."""
        missing = set(hashes).difference(known)
        for arc in sorted(archives):
            for location in self.bone_refs[arc]:
                if not missing:
                    return
                if location not in self.bone_tables:
                    try:
                        self.bone_tables[location] = self._bone_table(location)
                    except (OSError, ValueError, struct.error):
                        # Optional stock labels never replace the Unit's actual hashes and slots.
                        self.bone_tables[location] = ({}, 0)
                table, names_at = self.bone_tables[location]
                matched = missing.intersection(table)
                if not matched:
                    continue
                if location not in self.bone_strings:
                    arc, offset, size = location
                    try:
                        blob = self.game.read(arc, offset + names_at, size - names_at)
                        self.bone_strings[location] = blob.split(b'\0')
                    except (OSError, ValueError, struct.error):
                        self.bone_strings[location] = ()
                names = self.bone_strings[location]
                for value in matched:
                    slot = table[value]
                    if slot >= len(names):
                        continue
                    raw = names[slot]
                    if murmur32_hash(raw) == value:
                        try:
                            known[value] = raw.decode('utf8')
                        except UnicodeDecodeError:
                            continue
                        missing.remove(value)

    def _bone_table(self, location):
        arc, offset, size = location
        if size < 8:
            return {}, size
        count, lod = struct.unpack('<II', self.game.read(arc, offset, 8))
        names_at = 8 + 8 * lod + 4 * count
        if names_at > size:
            return {}, size
        raw = self.game.read(arc, offset + 8 + 4 * lod, 4 * count)
        hashes = struct.unpack(f'<{count}I', raw)
        return {value: slot for slot, value in enumerate(hashes)}, names_at

    def _read(self, name):
        if name == 'bones.json':
            path = Path(__file__).resolve().parents[2] / 'hashlists' / 'bonehash.txt'
            names = dict(line.split()[:2] for line in path.read_text(encoding='utf8').splitlines() if line.strip())
            return json.dumps(names).encode()
        data = self.game.read(*self.locations[name])
        if name in self.expected and hashlib.sha256(data).hexdigest() != self.expected[name]:
            raise ValueError(f'游戏原始装备与当前装备索引的资源摘要不一致：{name}')
        if name.endswith('/package'):
            arc = name.split('/')[0]
            if len(data) < 16 or len(data) != 16 + 16 * struct.unpack_from('<I', data, 8)[0]:
                raise ValueError(f'游戏原始装备 Package 依赖表损坏：{arc}')
            units = {f'{uid:016x}' for kind, uid in struct.iter_unpack('<QQ', data[16:]) if kind == UNIT_TYPE}
            if self.required_units.get(arc, set()) - units:
                raise ValueError(f'游戏原始装备 Package 缺少已登记的 Unit 依赖：{arc}')
        return data


@contextmanager
def open_stock(game_data, equipment):
    if not game_data:
        raise ValueError('请在 SDK 设置中选择游戏 data 目录')
    root = Path(game_data).resolve()
    if not root.is_dir() or not any((root / name).is_file() for name in (ARCHIVE_NAME, 'bundles.nxa')):
        raise ValueError(f'请选择 SDK 设置中的游戏 data 目录：{root}')
    with ExitStack() as stack:
        yield _Stock(root, equipment, stack)
