"""Keep absolute material parameter references in sync with private SDK buffers."""
import struct

from .native_morph_companion import parse_cpu_layout
from .native_menu_host import material_dict, positions, u
from .profile_common import hash32


def relocate_parameters(source, compiled):
    # The SDK extends one c_per_object buffer. Its field offsets are relative
    # to the buffer, but the per-program copy lists use absolute byte offsets.
    out = bytearray(compiled)
    before = parse_cpu_layout(source)['blocks']
    after = parse_cpu_layout(compiled)['blocks']
    for old, new in zip(before, after, strict=True):
        moves = {}
        for i, fields in enumerate(old['cb_fields']):
            base = struct.unpack_from('<I', source, old['cb_at'] + i*24 + 20)[0]
            dest = struct.unpack_from('<I', out, new['cb_at'] + i*24 + 20)[0]
            if not base or (base == dest and fields['count'] == new['cb_fields'][i]['count']):
                continue
            for j in range(fields['count']):
                key, off, size = struct.unpack_from('<3I', source, fields['at'] + j*20 + 8)
                alias, offset, width = struct.unpack_from('<3I', out, new['cb_fields'][i]['at'] + j*20 + 8)
                if (off, size) != (offset, width):
                    raise ValueError(f'形态材质区块 {i} 的原始参数 {key:08x} 布局改变')
                if key != alias or base != dest:
                    moves[key, base + off, size] = alias, dest + off
        for row in new['vertex']:
            for at in range(row['at'], row['at'] + 20*row['count'], 20):
                key, kind, src, target, width = struct.unpack_from('<5I', out, at)
                moved = moves.get((key, src, width))
                if moved:
                    struct.pack_into('<3I', out, at, moved[0], kind, moved[1])
    return bytes(out)


def verify_streams(unit, materials, variables):
    # Regular effects also expose glitch_amount etc. Only enable these controls
    # for the native v3 layout on the actual material draws, not a spare slot.
    slots = dict(zip(*material_dict(unit)))
    streams = positions(unit, u(unit, 92))
    found = set()
    extended = any(s.startswith('hd2cl_morph_weight') for s in variables)
    for mesh in positions(unit, u(unit, 100)):
        start = mesh + u(unit, mesh + 124)
        for draw in range(u(unit, mesh + 120)):
            slot, _, _, _, count, _ = struct.unpack_from('<6I', unit, start + 24 * draw)
            if not count:
                continue
            label = u(unit, mesh + u(unit, mesh+108) + slot*4)
            if label not in slots:  # e.g. a culling mesh with no material resource
                continue
            uid = f'{slots[label]:016x}'
            if uid not in materials:
                continue
            stream = streams[u(unit, mesh+60)]
            stride = u(unit, stream+356)
            fields = u(unit, stream+328)
            if (stride, fields) not in ((160, 13), (208, 16)) or (extended and stride != 208):
                raise ValueError(f'材质 {uid} 的顶点布局 {stride}/{fields} 与形态槽不匹配')
            for i in (*range(3, 6), *range(8, fields)):
                if struct.unpack_from('<3I', unit, stream+8+20*i) != (4, 3, i-3 if i<6 else i-5):
                    raise ValueError(f'材质 {uid} 缺少形态顶点字段 {i}')
            found.add(uid)
    if set(materials)-found:
        raise ValueError('没有绘制所声明的材质 ' + ', '.join(sorted(set(materials)-found)))


def verify_material(uid, parts, variables):
    if not parts:
        raise ValueError(f'缺少私有材质 {uid}')
    data, _, gpu = parts
    if len(data) < 136 or len(gpu) < 4 or struct.unpack_from('<I', gpu)[0] != 179:
        raise ValueError(f'材质 {uid} 缺少配套的 179 着色器数据')
    start = 136 + 12 * struct.unpack_from('<I', data, 64)[0]
    end = start + 20 * struct.unpack_from('<I', data, 104)[0]
    if end > len(data):
        raise ValueError(f'材质 {uid} 参数表截断')
    fields = {key for kind, count, key, offset, stride in struct.iter_unpack('<5I', data[start:end])
              if not (kind or count or stride) and end + offset + 4 <= len(data)}
    for var in variables:
        if hash32(var.encode()) not in fields:
            raise ValueError(f'材质 {uid} 缺少标量 {var}')
