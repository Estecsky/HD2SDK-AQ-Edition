"""Pack and verify Stingray resource groups and map selected equipment shapes."""
from collections import Counter
import struct

from .profile_common import LUA, ROW, UNIT, hash64

EXTS=('', '.stream','.gpu_resources')
PACKAGE=hash64(b'package')


MATERIAL_TYPES=frozenset((hash64(b'material'), hash64(b'texture')))


def directory(header, size):
    if len(header) < 72:
        raise ValueError('输出归档目录不完整')
    magic, types, count = struct.unpack_from('<3I', header)
    start = 72 + types * 32
    if magic != 0xf0000011 or start + count * ROW.size > size:
        raise ValueError('输出归档目录不完整')
    return start, count


def table(main):
    start,n=directory(main,len(main))
    rows=list(ROW.iter_unpack(main[start:start+n*ROW.size]))
    if len({r[:2] for r in rows})!=n:
        raise ValueError('duplicate resource key in patch')
    types=list(struct.iter_unpack('<3Q2I',main[72:start]))
    return types,rows


def member_key(name):
    return name.replace('\\','/').casefold()


def member_index(z):
    members = {member_key(info.filename): info.filename for info in z.infolist()}
    if len(members) != len(z.infolist()):
        raise ValueError('duplicate ZIP member name')
    return members


def group_members(members, stem):
    # The suffix (or even directory) casing of a companion can differ from its main.
    return tuple(members.get(member_key(stem+ext)) for ext in EXTS)


def verify_group(z, stem, kinds=None, *, members=None, ordinary_stream_compat=False, scripts=None):
    # testzip streams the CRC of every member separately. Only read the directory
    # here; a missing companion is valid iff no row needs bytes from it.
    names = group_members(member_index(z) if members is None else members, stem)
    if names[0] is None:raise ValueError(f'missing patch main {stem}')
    sizes = [z.getinfo(n).file_size if n is not None else 0 for n in names]
    with z.open(names[0]) as main:
        start, count = directory(main.read(72), sizes[0])
        if not count and kinds == MATERIAL_TYPES:
            raise ValueError(f'empty material patch {stem}')
        main.seek(start)
        data_start = start + count * ROW.size
        expected = scripts or {}
        entries = {}
        rows = (ROW.unpack(main.read(ROW.size)) for _ in range(count))
        if ordinary_stream_compat:
            # Verify stream slices in byte-for-byte copies under the same input rule.
            from .patch_layout import ordinary_stream_rows
            rows, _ = ordinary_stream_rows(list(rows), sizes[1])
        for row in rows:
            if ((row[7] and row[2] < data_start) or
                    any(size and offset+size > limit for offset,size,limit in zip(row[2:5],row[7:10],sizes))):
                raise ValueError(f'truncated resource in {stem}')
            if kinds is not None and row[1] not in kinds:
                raise ValueError(f'unexpected resource type in {stem}')
            key = row[1], row[0]
            if key in expected:
                if key in entries:
                    raise ValueError(f'duplicate entry in {stem}')
                entries[key] = row
        if entries.keys() != expected.keys():
            raise ValueError('输出归档缺少模型入口')
        for key, row in sorted(entries.items(), key=lambda item: item[1][2]):
            script = expected[key]
            if row[7] != len(script)+8:
                raise ValueError('输出归档缺少模型入口')
            main.seek(row[2])
            if main.read(8) != struct.pack('<II', len(script), 2) or main.read(len(script)) != script:
                raise ValueError('模型入口回读不一致')


def pack_group(records):
    """Pack a new main/GPU pair. pack_base adds stream data when required."""
    main = bytearray(72)
    counts = Counter(kind for kind, _ in records)
    struct.pack_into('<3I', main, 0, 0xf0000011, len(counts), len(records))
    for kind, count in sorted(counts.items()):
        main.extend(struct.pack('<3Q2I', 0, kind, count, 16, 16 if kind == LUA else 64))
    start = len(main)
    main.extend(bytes(ROW.size * len(records)))
    gpu = bytearray()
    for i, ((kind, uid), (body, stream, graphics)) in enumerate(sorted(records.items())):
        assert not stream
        main.extend(bytes(-len(main) % 16))
        gpu_offset = 0
        if graphics:
            gpu.extend(bytes(-len(gpu) % 64))
            gpu_offset = len(gpu)
            gpu.extend(graphics)
        ROW.pack_into(main, start + i * ROW.size, uid, kind, len(main), 0, gpu_offset, 0, 0,
                      len(body), 0, len(graphics), 16, 16 if kind == LUA else 64, i + 1)
        main.extend(body)
    main.extend(bytes(-len(main) % 16))
    struct.pack_into('<2Q', main, 32, len(main), len(gpu))
    return bytes(main), b'', bytes(gpu)


def host_group(name, units):
    records = {}
    for uid, (body, gpu) in units.items():
        key, parts = (UNIT, int(uid,16)), (body, b'', gpu)
        if key in records and records[key] != parts:
            raise ValueError(f'conflicting native resource {uid} in {name}')
        records[key] = parts
    return pack_group(records)


def model_shapes(catalog, selections, routes):
    shapes = {domain: {} for domain in selections}
    for contract in catalog['stock_contracts']:
        for recipe in contract['recipes']:
            domain = 'head' if recipe['domain'] == 'helmet' else 'body'
            if domain not in selections or tuple(selections[domain]) != (contract['archive'], recipe['key']):
                continue
            keys = [part['resource'] for part in recipe['parts']]
            if len(keys) != len(set(keys)):
                continue
            shape = str(recipe['shape'])
            selected = [key for key in keys if key in routes and routes[key][1] == domain]
            if not selected:
                raise ValueError(f'no source routes for {domain}/{shape}')
            if shapes[domain].setdefault(shape, selected) != selected:
                raise ValueError(f'ambiguous source routes for {domain}/{shape}')
    if any(not groups for groups in shapes.values()):
        raise ValueError('catalog lacks selected equipment')
    if set(routes) != {key for groups in shapes.values() for keys in groups.values() for key in keys}:
        raise ValueError('catalog shape coverage differs from source routes')
    return shapes
