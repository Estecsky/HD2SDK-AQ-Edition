"""Read the IAS 2.1.1 source Unit layout before adding HD2Morph1 vertex data."""
import hashlib
import math
import struct

from ..morph_packaging import _FORMAT_SIZES
from .native_menu_host import material_dict
from .profile_common import hash32


def murmur32(value):
    return hash32(value.encode('utf-8'))


def require(value, message):
    if not value:
        raise ValueError('模型数据检查：' + message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def unpack(data, fmt, offset):
    require(0 <= offset <= len(data) - struct.calcsize('<' + fmt), 'Unit 字段越界')
    return struct.unpack_from('<' + fmt, data, offset)


def validate_bones(raw):
    """The remapped table can contain both named bones and literal numeric bone IDs."""
    count, levels = unpack(raw, '2I', 0)
    require(0 < count <= 8192 and levels <= 64, '外部骨表大小无效')
    thresholds = unpack(raw, f'{levels}f', 8)
    hashes = unpack(raw, f'{count}I', 8 + 4 * levels)
    lods = unpack(raw, f'{levels}I', 8 + 4 * levels + 4 * count)
    require(all(map(math.isfinite, thresholds)) and all(v <= count for v in lods), '骨骼 LOD 表无效')
    names = raw[8 + 8 * levels + 4 * count:].removesuffix(b'\0').split(b'\0')
    require(len(names) == count, '骨表名称数量不匹配')
    resolved = {}
    for raw_name, key in zip(names, hashes):
        name = raw_name.decode('utf8')
        if name in (f'#ID[{key:08x}]', str(key)):
            continue
        require(name and murmur32(name) == key, '外部骨骼名称与编号不匹配')
        require(resolved.setdefault(key, name) == name, '外部骨骼名称哈希冲突')


def validate_nodes(toc):
    start, = unpack(toc, 'I', 52)
    count, = unpack(toc, 'I', start)
    require(1 <= count <= 8192, '场景节点数量无效')
    local = start + 16
    world = local + 64 * count
    parents = world + 64 * count
    hashes = unpack(toc, f'{count}I', parents + 4 * count)
    require(hashes[0] == murmur32('StingrayEntityRoot'), '场景根节点不匹配')
    links = []
    for i in range(count):
        matrix = unpack(toc, '16f', local + 64 * i)
        stored = unpack(toc, '16f', world + 64 * i)
        require(all(map(math.isfinite, matrix[:15])) and
                all(math.isfinite(stored[col * 4 + row]) for col in range(4) for row in range(3)),
                '场景矩阵含无效值')
        parent, = unpack(toc, 'H', parents + 4 * i + 2)
        require(parent < count, '场景父节点越界')
        links.append(parent)
    # Authored nodes may precede their parents. Validate without relying on their order.
    resolved = {0}
    for i in range(1, count):
        chain = set()
        while i not in resolved:
            require(i not in chain, '场景节点存在循环引用')
            chain.add(i)
            i = links[i]
        resolved.update(chain)
    return count


def validate_palettes(toc, node_count):
    start, = unpack(toc, 'I', 88)
    count, = unpack(toc, 'I', start)
    require(count <= 64, '骨骼 LOD 数量无效')
    for relative in unpack(toc, f'{count}I', start + 4):
        base = start + relative
        size, matrix, indices, remap = unpack(toc, '4I', base)
        require(size <= 8192 and base + matrix + 64 * size <= len(toc), '骨骼矩阵越界')
        nodes = unpack(toc, f'{size}I', base + indices)
        require(all(v < node_count for v in nodes), '骨骼表节点越界')
        mapping = base + remap
        groups, = unpack(toc, 'I', mapping)
        require(groups <= 1024, '骨骼映射组数量无效')
        for i in range(groups):
            offset, length = unpack(toc, '2I', mapping + 4 + 8 * i)
            require(length <= 8192, '骨骼映射表过长')
            slots = unpack(toc, f'{length}I', mapping + offset)
            require(all(v < size for v in slots), '骨骼映射索引越界')


def read_streams(toc, version, gpu_size):
    start, = unpack(toc, 'I', 92)
    count, = unpack(toc, 'I', start)
    require(1 <= count <= 1024, '顶点流数量无效')
    streams = []
    for relative in unpack(toc, f'{count}I', start + 4):
        base = start + relative
        fields, = unpack(toc, 'Q', base + 328)
        require(fields <= 16, '顶点字段过多')
        components = []
        cursor = 0
        for i in range(fields):
            kind, fmt, index = unpack(toc, '3I', base + 8 + 20 * i)
            if version in (10800436, 10800437, 1) and fmt > 16:
                fmt += 4
            require(fmt in _FORMAT_SIZES, f'未知顶点格式 {fmt}')
            components.append(dict(kind=kind, format=fmt, index=index, offset=cursor))
            cursor += _FORMAT_SIZES[fmt]
        vertices, stride = unpack(toc, '2I', base + 352)
        index_type, = unpack(toc, 'I', base + 396)
        vb, vb_size, ib, ib_size = unpack(toc, '4I', base + 416)
        require(cursor <= stride and index_type in (0, 1), '顶点步长或索引格式无效')
        require(vb + vb_size <= gpu_size and ib + ib_size <= gpu_size, 'GPU 数据流越界')
        streams.append(dict(components=components, vertices=vertices, stride=stride, vb=vb, vb_size=vb_size,
                            ib=ib, ib_size=ib_size, index_stride=4 if index_type else 2))
    return streams


def read_meshes(toc, gpu, streams, node_count):
    materials = dict(zip(*material_dict(toc)))
    start, = unpack(toc, 'I', 100)
    count, = unpack(toc, 'I', start)
    require(1 <= count <= 2048, '网格数量无效')
    meshes = []
    for mesh_index, relative in enumerate(unpack(toc, f'{count}I', start + 4)):
        base = start + relative
        transform, = unpack(toc, 'I', base + 48)
        lod, stream_index = unpack(toc, 'iI', base + 56)
        slot_count, slot_offset = unpack(toc, '2I', base + 104)
        draw_count, draw_offset = unpack(toc, '2I', base + 120)
        require(slot_count <= 1024 and 1 <= draw_count <= 1024 and stream_index < len(streams)
                and transform < node_count, '网格描述无效')
        slots = unpack(toc, f'{slot_count}I', base + slot_offset)
        stream = streams[stream_index]
        width = stream['index_stride']
        sections = []
        last_vertex = 0
        for i in range(draw_count):
            slot, first, _, offset, size, _ = unpack(toc, '6I', base + draw_offset + 24 * i)
            require(slot < slot_count and size % 3 == 0, '网格绘制区间无效')
            require((offset + size) * width <= stream['ib_size'], '绘制区间超出索引流')
            begin = stream['ib'] + offset * width
            # Keep a view into the original buffer for checking affected faces. Both
            # supported index widths are little-endian on the Windows shader backend.
            indices = memoryview(gpu)[begin:begin + size * width].cast('I' if width == 4 else 'H')
            last_vertex = max(last_vertex, max(indices, default=0))
            sections.append(dict(material=materials.get(slots[slot]), vertex_offset=first,
                                 index_offset=begin, indices=size, vertex_indices=indices))
        vertex_start = stream['vb'] + sections[0]['vertex_offset'] * stream['stride']
        require(vertex_start + (last_vertex + 1) * stream['stride'] <= stream['vb'] + stream['vb_size'],
                '网格顶点越界')
        require(sum(c['kind'] == 0 for c in stream['components']) == 1, '顶点位置字段无效')
        meshes.append(dict(index=mesh_index, lod=lod, stream=stream_index, sections=sections,
                           vertex_count=last_vertex + 1, vertex_start=vertex_start,
                           culling=all(s['material'] is None for s in sections)))
    return meshes


class Unit:
    def __init__(self, uid, resource, *, external_bones=None):
        self.id = uid
        self.resource = resource
        toc, gpu = resource['toc'], resource['gpu']
        self.refs = unpack(toc, '5Q', 0)
        require(not (self.refs[0] or self.refs[2]), f'{uid} 引用了外部 Unit 或 Composite')
        if self.refs[1]:
            require(external_bones and external_bones['id'] == self.refs[1], f'{uid} 外部骨表未解析')
            validate_bones(external_bones['resource']['toc'])
        node_count = validate_nodes(toc)
        self.version, = unpack(toc, 'I', 44)
        require(self.version in (10800436, 10800437, 10800438, 1), f'不支持的 Unit 版本 {self.version}')
        validate_palettes(toc, node_count)
        self.streams = read_streams(toc, self.version, len(gpu))
        self.meshes = read_meshes(toc, gpu, self.streams, node_count)
