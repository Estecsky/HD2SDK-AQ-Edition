"""Lay out one generated Addon without renaming or merging authored material patches."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import PurePosixPath
import struct

from .archive_metadata import GROUP, conversion_stamp, member_zipinfo
from ..material_packaging import MATERIAL_TYPE as MATERIAL, TEXTURE_TYPE as TEXTURE
from .profile_common import ROW, STEM, UNIT, hash64

BONES = hash64(b'bones')
PACKAGE = hash64(b'package')
RENDER_CONFIG = hash64(b'render_config')
ART = frozenset((MATERIAL, TEXTURE))
MAIN = STEM.split('.')[0]


class _Group(dict):
    """Row slices plus their original backing members (including padding/trailers)."""


def ordinary_stream_rows(rows, stream_size):
    """Recover only out-of-bounds stream slices, without rewriting the author's table."""
    invalid = [i for i, row in enumerate(rows) if row[8] and row[3] + row[8] > stream_size]
    if not invalid:
        return rows, 0

    # A bad length in the middle of a nonempty stream must not consume the next asset.
    starts = sorted({row[3] for row in rows if row[8] and row[3] < stream_size})
    ends = dict(zip(starts, starts[1:] + [stream_size]))
    effective = rows.copy()
    for i in invalid:
        row = rows[i]
        start = row[3]
        available = ends.get(start, start) - start
        effective[i] = (*row[:8], available, *row[9:])
    return effective, len(invalid)


def read_group(model, stem, *, ordinary_stream_compat=False):
    from .export_appearance import EXTS, table

    records = _Group()
    records.blocks = tuple(memoryview(model.read(stem + ext)) if not ext or stem + ext in model.names else memoryview(b'')
                           for ext in EXTS)
    try:
        # The locked author kit uses asserts for part of its TOC validation; in
        # particular, a truncated table of *types* may otherwise look like empty art.
        main = records.blocks[0]
        magic, nt, nr = struct.unpack_from('<3I', main)
        data_start = 72 + 32 * nt + ROW.size * nr
        if magic != 0xf0000011 or data_start > len(main):
            raise ValueError('invalid directory bounds')
        types, rows = table(main)
    except (AssertionError, ValueError, struct.error) as exc:
        raise ValueError(f'不能安全读取 Patch 资源目录：{model.source_path(stem)}') from exc
    counts = {kind: count for _, kind, count, _, _ in types}
    if (len(counts) != nt or len({row[:2] for row in rows}) != nr
            or Counter(counts) != Counter(row[1] for row in rows)):
        raise ValueError(f'Patch 资源目录不完整或类型计数不符：{model.source_path(stem)}')
    if ordinary_stream_compat:
        excluded = getattr(model, 'excluded_members', ())
        for ext, size_index in (('.stream', 8), ('.gpu_resources', 9)):
            if stem + ext in excluded and any(row[size_index] for row in rows):
                raise ValueError(f'清单未选中模型需要的附属文件：{model.source_path(stem)}{ext}')
        stream_size = len(records.blocks[1])
        rows, clipped = ordinary_stream_rows(rows, stream_size)
        if clipped:
            print(f'普通 MOD 兼容读取：{model.source_path(stem)} 有 {clipped} 条 .stream 记录长度越界，'
                  f'已按实际可读范围读取（文件 {stream_size} 字节）。', flush=True)
    for row in rows:
        pieces = tuple(blob[start:start + size] for blob, start, size in zip(records.blocks, row[2:5], row[7:10]))
        if (row[7] and row[2] < data_start) or tuple(map(len, pieces)) != row[7:10]:
            raise ValueError(f'三件套数据缺失、越界或截断：{model.source_path(stem)} / {row[0]:016x}')
        records[row[1], row[0]] = pieces
    return records


def pack_base(records):
    from .export_appearance import pack_group, table

    if not any(stream for _, stream, _ in records.values()):
        return pack_group(records)
    plain = {key: (body, b'', gpu) for key, (body, stream, gpu) in records.items()}
    main, _, gpu = pack_group(plain)
    main = bytearray(main)
    types, rows = table(main)
    stream = bytearray()
    for idx, row in enumerate(rows):
        data = records[row[1], row[0]][1]
        if data:
            stream.extend(bytes(-len(stream) % 64))
            row = list(row)
            row[3], row[8] = len(stream), len(data)
            stream.extend(data)
            ROW.pack_into(main, 72 + 32 * len(types) + idx * ROW.size, *row)
    return main, stream, gpu


def member_path(plan, stem, ext):
    return plan['source_members'].get(stem, {}).get(ext, stem + ext)


def write_paired_metadata(out, plan, ident, name, thumbnail, *, stamp, author, credits):
    # Never carry source Options, Include/Exclude paths or ancillary files into the new mod.
    manifest = dict(Version=1, Guid=str(ident), Name=name,
                    Options=[dict(Name='启用', Include=plan['default_includes'])],
                    Author=author, Description='配合 IAS Patch 前置与物理解算 RC3.7.23 以上使用。')
    files = {plan['manifest_path']: json.dumps(manifest, ensure_ascii=False).encode()}
    if credits:
        files['credits.json'] = json.dumps(credits, ensure_ascii=False, indent=2).encode()
    if thumbnail is not None:
        files['preview.png'] = thumbnail
    occupied = {n.casefold() for n in out.namelist()}
    for path in files:
        if path.casefold() in occupied or any(n.startswith(path.casefold() + '/') for n in occupied):
            raise ValueError('输出元数据路径已被占用：' + path)
    for path, data in files.items():
        out.writestr(member_zipinfo(path, stamp, out), data)


@dataclass
class _Source:
    key: str                   # normalized archive lookup key
    path: str                  # original spelling, for diagnostics
    archive: str
    slot: int
    model_keys: set            # model resources present in this authored Patch
    materials: dict
    members: dict              # extension -> literal flattened output path
    blocks: tuple | None       # keep full bytes only for immutable copies

    def original(self, model, ext, index):
        return self.blocks[index] if self.blocks is not None else model.read(self.key + ext)


def _free_stem(arc, occupied, boot=False):
    # Both boot.lua and legacy_source.lua stop at 4095 or after 64 consecutive misses.
    # A padded spelling reserves its number, but is not a hit on the scanner's literal path.
    holes = 0
    for slot in range(4096):
        name = f'Addon/{arc}.patch_{slot}'
        protected = occupied.get((arc, slot))
        if protected is None:
            return name
        if boot:
            holes = 0 if protected.members[''].casefold() == name.casefold() else holes + 1
            if holes == 64:
                break
    raise ValueError(f'归档 {arc} 在扫描范围内没有空闲 Patch 槽位。')


class MaterialPatches:
    def __init__(self, read_group):
        self._read_group = read_group
        self._sources = {}
        self._origins = defaultdict(list)

    def read_group(self, model, stem):
        from .export_appearance import EXTS

        path = model.source_path(stem)
        match = GROUP.fullmatch(PurePosixPath(path).name)
        if not match or match[3] or stem in self._sources:
            raise ValueError('无效或重复读取的 Patch 主文件：' + path)
        group = self._read_group(model, stem)
        materials = {key: parts for key, parts in group.items() if key[0] in ART}
        other = group.keys() - materials.keys()
        members = {ext: 'Addon/' + PurePosixPath(model.source_path(stem + ext)).name
                   for ext in EXTS if stem + ext in model.names}
        # A standalone native render configuration stays in its own archive and slot.
        if set(group) == {(RENDER_CONFIG, int(match[1], 16))}:
            self._sources[stem] = _Source(stem, path, match[1].lower(), int(match[2]), set(), {}, members, group.blocks)
            return {}
        source = _Source(stem, path, match[1].lower(), int(match[2]), other, materials, members,
                         None if other else getattr(group, 'blocks', None))
        for key, parts in materials.items():
            for prior in self._origins[key]:
                # Across archives no loading order is proven. Within an archive the numeric
                # slot orders legitimate overlays; equal slots must pass the full-member test.
                if prior.archive != source.archive and prior.materials[key] != parts:
                    raise ValueError(f'材质或贴图资源 {key[0]:016x}/{key[1]:016x} 冲突：{prior.path} / {path}')
            self._origins[key].append(source)
        self._sources[stem] = source
        return group

    def put(self, records, key, parts, put):
        """A logical view for package dependencies and the ordinary content-based UID only."""
        origins = self._origins.get(key)
        if origins:
            records[key] = max(origins, key=lambda source: source.slot).materials[key]
        else:
            put(records, key, parts)

    def plan(self, model, equipment_arcs, *, reserve_hosts=True):
        from .export_appearance import EXTS

        if set(self._sources) != {s for stems in model.groups().values() for s in stems}:
            raise ValueError('布局规划前必须读取所有已选择的 Patch。')
        sources = sorted(self._sources.values(), key=lambda s: s.key)
        if not any(kind == UNIT for s in sources for kind, _ in s.model_keys):
            raise ValueError('找不到含模型部件的 Patch。')
        packages = {(PACKAGE, int(arc, 16)) for arc in equipment_arcs}
        protected = {}
        for src in sources:
            unknown = {key for key in src.model_keys if key[0] not in (UNIT, BONES) and key not in packages}
            if unknown:
                kinds = ', '.join(f'{k:016x}' for k in sorted({k for k, _ in unknown}))
                raise ValueError(f'不能安全拆分非模型或未知资源：{src.path} / {kinds}')
            if not src.materials and src.model_keys:
                continue  # Consumed as model data; it doesn't need an authored output file.
            prior = protected.setdefault((src.archive, src.slot), src)
            if prior is not src:
                # Do not deduplicate on row hashes: case, leading zeros, absent vs empty,
                # padding and trailers are all observable. No merging of disjoint rows.
                if prior.members != src.members or any(
                        prior.original(model, ext, i) != src.original(model, ext, i)
                        or (not src.model_keys and model.source_stamp(prior.key + ext) != model.source_stamp(src.key + ext))
                        for i, ext in enumerate(EXTS) if ext in src.members):
                    raise ValueError(f'展平后 Patch 槽位冲突（{src.archive} / {src.slot}）：{prior.path} / {src.path}')

        core = _free_stem(MAIN, protected, boot=True)
        hosts = {}
        if reserve_hosts:
            if MAIN in equipment_arcs:
                raise ValueError(f'装备预览必须使用独立装备归档，不能写入启动归档 {MAIN}。')
            hosts = {arc: _free_stem(arc, protected) for arc in sorted(equipment_arcs)}
        self._protected = tuple(protected[pos] for pos in sorted(protected))
        return dict(core_stem=core, host_stems=hosts, manifest_path='manifest.json',
                    default_includes=['Addon'],
                    source_members={s.members['']: s.members for s in self._protected})

    def write(self, output_zip, model, records, pack_base, plan, stamp=None):
        """Copy independent patch members verbatim; re-encode only mixed model/art groups."""
        from .export_appearance import EXTS

        stamp = stamp or conversion_stamp()

        # Preflight existing entries, including orphan sidecars and alternate numeric spellings,
        # before emitting any members. The caller writes generated groups after this method.
        reserved = {(source.archive, source.slot): source.path for source in self._protected}
        for stem in [plan['core_stem'], *plan['host_stems'].values()]:
            match = GROUP.fullmatch(PurePosixPath(stem).name)
            reserved[match[1].lower(), int(match[2])] = stem
        for name in output_zip.namelist():
            parts = name.replace('\\', '/').casefold().split('/')
            if parts == ['addon']:
                raise ValueError('输出 Addon 路径已被占用：' + name)
            if len(parts) >= 2 and parts[0] == 'addon' and (match := GROUP.fullmatch(parts[1])):
                conflict = reserved.get((match[1], int(match[2])))
                if conflict is not None:
                    raise ValueError(f'输出 Patch 槽位已被占用：{conflict} / {name}')

        written = []
        for source in self._protected:
            if source.model_keys:
                # Keep the source companion names/presence; a missing required stream is an error.
                for ext, blob in zip(EXTS, pack_base(source.materials), strict=True):
                    if ext in source.members:
                        output_zip.writestr(member_zipinfo(source.members[ext], stamp, output_zip), blob)
                    elif blob:
                        raise ValueError('原 Patch 缺少非空资源流：' + source.path + ext)
                del blob
            else:
                for i, ext in enumerate(EXTS):
                    if ext in source.members:
                        original_time = model.source_stamp(source.key + ext)
                        info = member_zipinfo(source.members[ext], original_time or stamp, output_zip)
                        output_zip.writestr(info, source.original(model, ext, i))
            if source.materials:
                written.append(source.members[''])
        return {key: parts for key, parts in records.items() if key not in self._origins}, written
