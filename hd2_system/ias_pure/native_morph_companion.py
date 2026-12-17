"""Authenticated HD2Morph1 resources to the existing native-v3 consumer.

Only this module owns the reviewed native material/DXBC implementation. The
caller owns source pairing, GUI, library state and final atomic packaging.
"""
from collections import Counter
from copy import deepcopy
import ctypes
import hashlib
import math
import re
import struct

from .morph_geometry import murmur32, require, sha
from .patch_layout import MATERIAL

CONTROL_NAMES = ('glitch_amount', 'glitch_speed', 'glitch_gridsize',
                 'glitch_color_power', 'glitch_center_offset', 'self_light')
EXTENDED_CONTROL_NAMES = CONTROL_NAMES + ('hd2cl_morph_weight7', 'hd2cl_morph_weight8', 'hd2cl_morph_weight9')


class ShaderError(RuntimeError):
    pass


def _blob_bytes(pointer):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    address = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[3])(pointer)
    size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(table[4])(pointer)
    data = ctypes.string_at(address, size)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(pointer)
    return data


def compile_hlsl(source, entry='main', target='ps_5_0'):
    dll = ctypes.WinDLL('d3dcompiler_47.dll')
    fn = dll.D3DCompile
    fn.restype = ctypes.c_long
    fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]
    data = source.encode('utf-8')
    buffer = ctypes.create_string_buffer(data)
    result = ctypes.c_void_p()
    error = ctypes.c_void_p()
    code = fn(buffer, len(data), b'liltoon_hd2_native.hlsl', None, None, entry.encode(), target.encode(), 34816, 0, ctypes.byref(result), ctypes.byref(error))
    message = _blob_bytes(error).decode('utf-8', 'replace') if error else ''
    if code < 0:
        raise ShaderError(message or f'D3DCompile HRESULT {code & 4294967295:08x}')
    return _blob_bytes(result)


def disassemble(data):
    dll = ctypes.WinDLL('d3dcompiler_47.dll')
    fn = dll.D3DDisassemble
    fn.restype = ctypes.c_long
    fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
    buffer = ctypes.create_string_buffer(data)
    result = ctypes.c_void_p()
    code = fn(buffer, len(data), 0, None, ctypes.byref(result))
    if code < 0:
        raise ShaderError(f'无法反汇编 DXBC：{code & 4294967295:08x}')
    return _blob_bytes(result).decode('utf-8', 'replace').rstrip('\x00')


def _md5_block(state, block):
    """使用标准 MD5 压缩轮，DXBC 仅改变末尾填充结构。"""
    words = struct.unpack('<16I', block)
    a, b, c, d = state
    shifts = (7, 12, 17, 22) * 4 + (5, 9, 14, 20) * 4 + (4, 11, 16, 23) * 4 + (6, 10, 15, 21) * 4
    for i in range(64):
        if i < 16:
            f = b & c | ~b & d
            g = i
        elif i < 32:
            f = d & b | ~d & c
            g = (5 * i + 1) % 16
        elif i < 48:
            f = b ^ c ^ d
            g = (3 * i + 5) % 16
        else:
            f = c ^ (b | ~d)
            g = 7 * i % 16
        value = a + f + int(abs(math.sin(i + 1)) * 2 ** 32) + words[g] & 4294967295
        value = (value << shifts[i] | value >> 32 - shifts[i]) & 4294967295
        a, d, c, b = (d, c, b, b + value & 4294967295)
    return [x + y & 4294967295 for x, y in zip(state, (a, b, c, d))]


def checksum(data):
    """DXBC 的长度前置与终止位规则参照 AMD 公开格式实现，自行计算压缩轮。"""
    payload = data[20:]
    bits = len(payload) * 8
    full = len(payload) // 64 * 64
    blocks = [payload[i:i + 64] for i in range(0, full, 64)]
    tail = payload[full:]
    if len(tail) >= 56:
        blocks.append(tail + b'\x80' + bytes(63 - len(tail)))
        blocks.append(struct.pack('<I', bits) + bytes(56) + struct.pack('<I', bits >> 2 | 1))
    else:
        block = bytearray(struct.pack('<I', bits) + tail + b'\x80' + bytes(59 - len(tail)))
        struct.pack_into('<I', block, 60, bits >> 2 | 1)
        blocks.append(bytes(block))
    state = [1732584193, 4023233417, 2562383102, 271733878]
    for block in blocks:
        state = _md5_block(state, block)
    return struct.pack('<4I', *state)


def chunks(data):
    if data[:4] != b'DXBC' or len(data) < 32:
        raise ShaderError('不是 DXBC 容器。')
    size, count = struct.unpack_from('<II', data, 24)
    if size > len(data) or count > 64:
        raise ShaderError('DXBC 容器越界。')
    result = []
    for i in range(count):
        off = struct.unpack_from('<I', data, 32 + 4 * i)[0]
        length = struct.unpack_from('<I', data, off + 4)[0]
        if off + 8 + length > size:
            raise ShaderError('DXBC Chunk 越界。')
        result.append((data[off:off + 4], data[off + 8:off + 8 + length]))
    return result


def build_container(parts, target_size=None):
    parts = list(parts)
    size = 32 + 4 * len(parts) + sum((8 + len(p) for _, p in parts))
    if target_size is not None:
        gap = target_size - size
        if gap < 0:
            raise ShaderError(f'着色器空间不足：需要 {size}，槽容量 {target_size}。')
        if gap >= 12:
            marker = b'LHD2_NATIVE_SHADER_02'
            payload = marker + bytes(gap - 12 - len(marker)) if gap - 12 >= len(marker) else bytes(gap - 12)
            parts.append((b'PRIV', payload))
            size = target_size
        elif gap:
            raise ShaderError(f'无法生成合法填充：剩余 {gap} 字节。')
    data = bytearray(b'DXBC' + bytes(16) + struct.pack('<III', 1, size, len(parts)) + bytes(4 * len(parts)))
    for i, (tag, payload) in enumerate(parts):
        struct.pack_into('<I', data, 32 + 4 * i, len(data))
        data += tag + struct.pack('<I', len(payload)) + payload
    if len(data) != size:
        raise ShaderError('内部 DXBC 长度错误。')
    data[4:20] = checksum(data)
    return bytes(data)


def remap_instruction(words, temp_base=0, input_map=None, output_map=None, resource_map=None):
    """只接受普通算术/采样操作数；遇到未知声明、相对寻址结构即停止。"""
    words = list(words)
    input_map = input_map or {}
    output_map = output_map or {}
    resource_map = resource_map or {}
    index = 1
    token = words[0]
    while token & 2147483648:
        token = words[index]
        index += 1

    def operand(pos):
        start = pos
        token = words[pos]
        pos += 1
        kind = token >> 12 & 255
        dimensions = token >> 20 & 3
        extended = token
        while extended & 2147483648:
            extended = words[pos]
            pos += 1
        if kind in (4, 5):
            count = {0: 0, 1: 1, 2: 4}.get(token & 3)
            if count is None:
                raise ShaderError('未知立即数分量数量。')
            return pos + count * (2 if kind == 5 else 1)
        first_index = None
        for dim in range(dimensions):
            representation = token >> 22 + 3 * dim & 7
            if representation in (0, 1, 3, 4):
                if dim == 0:
                    first_index = pos
                pos += 2 if representation in (1, 4) else 1
            if representation in (2, 3, 4):
                pos = operand(pos)
            elif representation not in (0, 1):
                raise ShaderError('未知寄存器索引。')
        if kind in (0, 1, 2, 7) and first_index is not None:
            number = words[first_index]
            replacement = None
            if kind == 0:
                replacement = (0, number + temp_base)
            elif kind == 1:
                if number not in input_map:
                    raise ShaderError(f'输入 v{number} 未映射。')
                replacement = input_map[number]
            elif kind == 2:
                if number not in output_map:
                    raise ShaderError(f'输出 o{number} 未映射。')
                replacement = output_map[number]
            elif number in resource_map:
                replacement = (7, resource_map[number])
            if replacement:
                new_kind, new_number = replacement[:2]
                token = token & ~1044480 | new_kind << 12
                if len(replacement) > 2:
                    mapping = ['xyzw'.index(c) for c in replacement[2]]
                    mode = token >> 2 & 3
                    if mode == 1:
                        swizzle = [mapping[token >> 4 + 2 * i & 3] for i in range(4)]
                        token = token & ~4080 | sum((c << 4 + 2 * i for i, c in enumerate(swizzle)))
                    elif mode == 2:
                        token = token & ~48 | mapping[token >> 4 & 3] << 4
                    else:
                        raise ShaderError('不支持对写掩码做分量映射。')
                words[start] = token
                words[first_index] = new_number
        return pos
    while index < len(words):
        index = operand(index)
    if index != len(words):
        raise ShaderError('操作数解析未恰好结束。')
    return words


class DeviceValidator:

    def __init__(self):
        if not hasattr(ctypes, 'WinDLL'):
            raise ShaderError('形态材质编译需要 Windows D3D11')
        dll = ctypes.WinDLL('d3d11.dll')
        fn = dll.D3D11CreateDevice
        fn.restype = ctypes.c_long
        fn.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_void_p)]
        self.device = ctypes.c_void_p()
        self.context = ctypes.c_void_p()
        level = ctypes.c_uint()
        levels = (ctypes.c_uint * 1)(45056)
        hr = fn(None, 5, None, 0, levels, 1, 7, ctypes.byref(self.device), ctypes.byref(level), ctypes.byref(self.context))
        if hr < 0:
            raise ShaderError(f'D3D11 WARP 设备创建失败：{hr & 4294967295:08x}')

    def validate(self, data, stage='ps'):
        table = ctypes.cast(self.device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        index = {'ps': 15, 'vs': 12}[stage]
        fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(table[index])
        buffer = ctypes.create_string_buffer(data)
        shader = ctypes.c_void_p()
        hr = fn(self.device, buffer, len(data), None, ctypes.byref(shader))
        if hr < 0:
            raise ShaderError(f'Direct3D 拒绝 {stage} 字节码：{hr & 4294967295:08x}')
        vt = ctypes.cast(shader, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])(shader)

    def close(self):
        for pointer in (self.context, self.device):
            if pointer:
                table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(pointer)
        self.context = self.device = None


def read_layout(data):

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    def u32(at):
        require(0 <= at <= len(data) - 4, f'GPU 字段越界：{at:#x}')
        return struct.unpack_from('<I', data, at)[0]

    def align(at, size=8):
        return (at + size - 1) // size * size

    def bounded(at):
        require(0 <= at <= len(data), f'GPU 数据游标越界：{at:#x}')
        return at
    require(len(data) >= 48 and u32(0) == 179, '未适配的 GPU 布局版本')
    start = u32(20)
    count = u32(start + 8)
    require(0 < count <= 256, 'GPU 程序组数量异常')
    table = align(start + 104)
    counts = [u32(table + i * 16) for i in range(count)]
    require(all((n <= 256 for n in counts)), 'GPU 程序数量异常')
    position = table + count * 16 - 8
    programs, rows = ([], [])
    for block, number in enumerate(counts):
        position = align(position)
        first_header = position
        position = bounded(position + number * 544)
        for program in range(number):
            header = first_header + program * 544
            position = align(position)
            states_at = position
            state_count = u32(header + 8)
            require(state_count <= 4096, 'GPU 状态表数量异常')
            position = bounded(position + state_count * 16)
            states = {}
            for i in range(state_count):
                at = states_at + 16 * i
                key, value = struct.unpack_from('<QQ', data, at)
                require(key not in states, 'GPU 状态编号重复')
                states[key] = (at + 8, value)
            position = align(position)
            textures_at = position
            texture_count = u32(header + 24)
            require(texture_count <= 1024, 'GPU 纹理状态数量异常')
            position = bounded(position + texture_count * 24)
            for i in range(texture_count):
                position = align(position)
                sampler_count = u32(textures_at + i * 24 + 8)
                require(sampler_count <= 1024, 'GPU 采样器状态数量异常')
                position = bounded(position + sampler_count * 16)
            position = align(position)
            for stage in range(6):
                descriptor = header + 32 + stage * 80
                size, name = (u32(descriptor + 8), u32(descriptor + 12))
                offset = position
                position = bounded(align(position + size, 4))
                require(u32(position) == name, 'GPU 阶段尾部标识与头部不同')
                position = align(position + 4)
                metadata_start = position
                counts4 = [u32(descriptor + field) for field in (24, 40, 56, 72)]
                require(max(counts4) <= 1024, 'GPU 绑定表数量异常')
                for n, stride in zip(counts4, (16, 16, 16, 12)):
                    position = bounded(align(position + n * stride))
                if size:
                    require(data[offset:offset + 4] == b'DXBC', 'GPU 程序未指向 DXBC')
                    require(u32(offset + 24) == size, 'GPU 程序长度与 DXBC 不同')
                    require(counts4[2] == 0, '当前后端尚未支持 UAV 元数据')
                    rows.append(dict(block=block, program=program, stage=stage, header=descriptor + 8, offset=offset, size=size, name=name, metadata_counts=tuple((counts4[i] for i in (0, 1, 3))), metadata_start=metadata_start, metadata_end=metadata_start + counts4[0] * 16 + counts4[1] * 16 + counts4[3] * 12))
                else:
                    require(not any(counts4), '空阶段带有非空绑定表')
            vertex_count = u32(header + 536)
            require(vertex_count <= 1024, 'GPU 顶点布局数量异常')
            position = bounded(position + vertex_count * 20)
            programs.append(dict(block=block, program=program, header=header, state_count_at=header + 8, state_count=state_count, states_at=states_at, states_end=states_at + state_count * 16, states=states, end=position))
    require(len(data) - position <= 16 and (not any(data[position:])), 'GPU 末尾未被完整解析')
    return (rows, programs)


class CPULayoutError(ValueError):
    pass


def u(data, at):
    if not 0 <= at <= len(data) - 4:
        raise CPULayoutError(f'CPU 前缀读取越界：{at:#x}。')
    return struct.unpack_from('<I', data, at)[0]


def parse_cpu_layout(data):
    """按全部计数前进，不靠名称重新寻找下一个有效输入表。"""
    limit = u(data, 28)
    count = u(data, 44)
    if u(data, 0) != 179 or not 0 < count <= 256:
        raise CPULayoutError('未核对的 CPU 技术格式。')
    cursor = align(48 + count * 88)
    records = []
    context = {}

    def bounded(at, size, label):
        if size < 0 or not 0 <= at <= at + size <= limit:
            raise CPULayoutError(dict(context, section=label, offset=at, bytes=size, limit=limit))
    for block in range(count):
        context = dict(block=block)
        header = 48 + block * 88
        ninputs, parameter_size, ncb, ntex, nprograms = [u(data, header + at) for at in (16, 24, 40, 56, 80)]
        if max(ninputs, ncb, ntex, nprograms) > 1024:
            raise CPULayoutError(dict(context, invalid_counts=True))
        cursor = align(cursor)
        start = cursor
        cb_at = cursor
        bounded(cursor, ncb * 24, '常量缓冲描述')
        cursor = align(cursor + ncb * 24)
        programs_at = cursor
        bounded(cursor, nprograms * 1040, 'CPU 程序描述')
        cursor = align(cursor + nprograms * 1040)
        texture_defaults_at = cursor
        bounded(cursor, ntex * 24, '原默认描述')
        cursor = align(cursor + ntex * 24)
        inputs_at = cursor
        bounded(cursor, ninputs * 12, '输入定义')
        entries = list(struct.iter_unpack('<3I', data[cursor:cursor + ninputs * 12]))
        if any((kind not in (0, 1, 2, 4) or offset >= parameter_size for name, kind, offset in entries)):
            raise CPULayoutError(dict(context, input_definition_invalid=True, input_table=inputs_at))
        cursor += ninputs * 12
        cb_fields = []
        for index in range(ncb):
            cursor = align(cursor)
            n = u(data, cb_at + index * 24 + 8)
            bounded(cursor, n * 20, '常量成员定义')
            buffer_size = u(data, cb_at + index * 24 + 16)
            for member in range(n):
                # 原生格式为类型、数组数量、名称哈希、偏移、大小；不能把名称放首位。
                kind, array_count, name, byte_offset, byte_size = struct.unpack_from('<5I', data, cursor + member * 20)
                # 已捕获的引擎加载循环用类型直接索引16类表；错误哈希会导致越界写入。
                if kind > 15:
                    raise CPULayoutError(dict(context, constant_buffer=index, member=member,
                        constant_field_type_out_of_range=kind, name_hash=name,
                        reason='常量字段类型越界：疑似字段顺序错误。'))
                if byte_offset > buffer_size or byte_size > buffer_size - byte_offset:
                    raise CPULayoutError(dict(context, constant_buffer=index, member=member,
                        field_offset=byte_offset, field_size=byte_size, buffer_size=buffer_size,
                        reason='常量字段超出所属缓冲范围。'))
            cb_fields.append(dict(at=cursor, count=n))
            cursor += n * 20
        vertex = []
        for index in range(nprograms):
            cursor = align(cursor)
            n = u(data, programs_at + index * 1040 + 32)
            bounded(cursor, n * 20, '顶点输入定义')
            vertex.append(dict(at=cursor, count=n))
            cursor += n * 20
        records.append(dict(block=block, header=header, start=start, end=cursor, inputs_at=inputs_at, input_count=ninputs, entries=entries, parameter_size=parameter_size, cb_at=cb_at, cb_count=ncb, programs_at=programs_at, program_count=nprograms, texture_defaults_at=texture_defaults_at, texture_default_count=ntex, cb_fields=cb_fields, vertex=vertex))
    section_tail = u(data, 12)
    if section_tail not in (cursor, align(cursor)) or section_tail + 8 != limit or any(data[cursor:section_tail]):
        raise CPULayoutError(dict(final_cursor=cursor, aligned=align(cursor), expected_end=limit, header12=u(data, 12), unexpected_tail=True))
    return dict(blocks=records, end=cursor, condition_table=limit, tail=data[cursor:limit].hex(), all_blocks_checked=True)


def align(at, n=8):
    return (at + n - 1) // n * n


def bindings(code):
    """直接解析 RDEF，保留资源类型、维度与数组数量。"""
    data = dict(chunks(code))[b'RDEF']
    count, offset = struct.unpack_from('<II', data, 8)
    result = []
    for i in range(count):
        entry = list(struct.unpack_from('<8I', data, offset + i * 32))
        end = data.index(b'\x00', entry[0])
        result.append(dict(name=data[entry[0]:end].decode(), kind=entry[1], slot=entry[5], count=entry[6], raw=entry))
    return result


def models(gpu):
    """按声明计数解析所有程序与全部六个阶段，包括空阶段。"""
    _, programs = read_layout(gpu)
    grouped = [[] for _ in range(u(gpu, u(gpu, 20) + 8))]
    for p in programs:
        header = gpu[p['header']:p['header'] + 544]
        at = align(p['states_end'])
        count = u(header, 24)
        attrs = [gpu[at + 24 * i:at + 24 * (i + 1)] for i in range(count)]
        at += count * 24
        samplers = []
        for attr in attrs:
            at = align(at)
            n = u(attr, 8)
            samplers.append(gpu[at:at + n * 16])
            at += n * 16
        at = align(at)
        stages = []
        for stage in range(6):
            descriptor = 32 + stage * 80
            size, name = (u(header, descriptor + 8), u(header, descriptor + 12))
            blob = gpu[at:at + size]
            at = align(at + size, 4)
            require(u(gpu, at) == name, 'Unsupported native material or shader layout')
            at = align(at + 4)
            metadata = []
            for field, stride in zip((24, 40, 56, 72), (16, 16, 16, 12)):
                n = u(header, descriptor + field)
                metadata.append(gpu[at:at + n * stride])
                at = align(at + n * stride)
            stages.append(dict(code=blob, name=name, metadata=metadata))
        vertex = gpu[at:at + u(header, 536) * 20]
        require(at + len(vertex) == p['end'], 'Unsupported native material or shader layout')
        grouped[p['block']].append(dict(header=header, states=gpu[p['states_at']:p['states_end']], attrs=attrs, samplers=samplers, stages=stages, vertex=vertex))
    return grouped


def serialize(gpu, grouped):
    """重建可变长元数据，不复用只允许固定绑定数量的正式重建器。"""
    start = u(gpu, 20)
    result = bytearray(gpu[:start + 96])
    result.extend(bytes(-len(result) % 8))
    original_table = align(start + 96)
    for i, block in enumerate(grouped):
        record = bytearray(gpu[original_table + i * 16:original_table + (i + 1) * 16])
        struct.pack_into('<I', record, 8, len(block))
        result.extend(record)
    for block in grouped:
        result.extend(bytes(-len(result) % 8))
        headers_at = len(result)
        result.extend(b''.join((p['header'] for p in block)))
        for number, program in enumerate(block):
            header_at = headers_at + 544 * number
            result.extend(bytes(-len(result) % 8))
            result.extend(program['states'])
            result.extend(bytes(-len(result) % 8))
            struct.pack_into('<I', result, header_at + 24, len(program['attrs']))
            result.extend(b''.join(program['attrs']))
            for sampler in program['samplers']:
                result.extend(bytes(-len(result) % 8))
                result.extend(sampler)
            result.extend(bytes(-len(result) % 8))
            for i, stage in enumerate(program['stages']):
                desc = header_at + 32 + i * 80
                blob = stage['code']
                struct.pack_into('<II', result, desc + 8, len(blob), stage['name'])
                result.extend(blob)
                result.extend(bytes(-len(result) % 4))
                result.extend(struct.pack('<I', stage['name']))
                result.extend(bytes(-len(result) % 8))
                for field, stride, payload in zip((24, 40, 56, 72), (16, 16, 16, 12), stage['metadata']):
                    require(len(payload) % stride == 0, 'Unsupported native material or shader layout')
                    struct.pack_into('<I', result, desc + field, len(payload) // stride)
                    result.extend(payload)
                    result.extend(bytes(-len(result) % 8))
            result.extend(program['vertex'])
    result.extend(bytes(-len(result) % 8))
    struct.pack_into('<I', result, 8, len(result) - 8)
    struct.pack_into('<I', result, 24, len(result) - start - 8)
    parse_gpu(result)
    return bytes(result)


def _u32(data, offset):
    if offset < 0 or offset + 4 > len(data):
        raise ShaderError('原生材质的 GPU 字段越界。')
    return struct.unpack_from('<I', data, offset)[0]


def reflection_counts(data):
    """外围绑定表依赖这些计数，必须保留 RDEF。"""
    reflection = dict(chunks(bytes(data))).get(b'RDEF')
    if reflection is None or len(reflection) < 16:
        raise ShaderError('原生着色器缺少 RDEF 反射信息，请重新编译材质。')
    buffers, buffer_offset, count, offset = struct.unpack_from('<4I', reflection)
    if buffers > 128 or count > 1024 or offset + count * 32 > len(reflection):
        raise ShaderError('原生着色器反射表越界。')
    if buffer_offset + buffers * 24 > len(reflection):
        raise ShaderError('原生着色器常量缓冲区反射表越界。')
    kinds = [_u32(reflection, offset + index * 32 + 4) for index in range(count)]
    return (buffers, kinds.count(2), kinds.count(3))


def parse_gpu(data):
    """按程序表解析每一个着色器，不使用搜索 DXBC 魔数来猜资源边界。"""
    if len(data) < 48 or _u32(data, 0) != 179:
        raise ShaderError('尚未适配此原生材质 GPU 格式。')
    program_offset = _u32(data, 20)
    if _u32(data, 8) != len(data) - 8 or _u32(data, 24) != len(data) - program_offset - 8:
        raise ShaderError('原生材质 GPU 总长度或程序区长度不一致。')
    if _u32(data, 4) != _u32(data, _u32(data, 28) + 4):
        raise ShaderError('原生材质头与名称表的材质标识不一致。')
    try:
        rows, _ = read_layout(data)
    except ValueError as exc:
        raise ShaderError(str(exc)) from exc
    for row in rows:
        counts = reflection_counts(data[row['offset']:row['offset'] + row['size']])
        if counts != row['metadata_counts']:
            raise ShaderError('程序描述符与 RDEF 的资源数量不同。')
    return rows


def _content_id(data):
    """生成着色程序的内容标识；材质名称必须另外绑定资源 FileID。"""
    mask = (1 << 64) - 1
    multiplier = 14313749767032793493
    value = len(data) * multiplier & mask
    end = len(data) // 8 * 8
    for word, in struct.iter_unpack('<Q', data[:end]):
        word = word * multiplier & mask
        word ^= word >> 47
        word = word * multiplier & mask
        value = (value ^ word) * multiplier & mask
    tail = data[end:]
    if tail:
        value = (value ^ int.from_bytes(tail, 'little')) * multiplier & mask
    value ^= value >> 47
    value = value * multiplier & mask
    value ^= value >> 47
    return value >> 32 or 1


def _material_name(file_id):
    if isinstance(file_id, bool) or not isinstance(file_id, int) or (not 0 < file_id < 1 << 64):
        raise ShaderError('材质 FileID 必须是有效的非零 uint64 整数。')
    return file_id >> 32


def bind_material_id(gpu, file_id):
    """确定最终 FileID 后同步两处材质名称；不改动着色程序或资源绑定表。"""
    name = _material_name(file_id)
    parse_gpu(gpu)
    result = bytearray(gpu)
    struct.pack_into('<I', result, 4, name)
    struct.pack_into('<I', result, _u32(result, 28) + 4, name)
    parse_gpu(result)
    return bytes(result)


def validate_native_entries(rows, material_type=16915718763308572383):
    """在加入 Patch 前检查完整封装、材质名称与 FileID、着色程序内容标识。"""
    identities = {}
    count = 0
    for entry in rows:
        if entry['type'] != material_type:
            continue
        gpu = entry['gpu']
        if len(entry['toc']) < 24 or struct.unpack_from('<Q', entry['toc'], 16)[0] != len(gpu):
            raise ShaderError('材质头记录的 GPU 长度与实际数据不一致。')
        try:
            parse_cpu_layout(gpu)
        except CPULayoutError as error:
            raise ShaderError(f"材质 {entry['id']} 的 CPU 常量布局无效，已阻止加入 Patch：{error}") from error
        shaders = parse_gpu(gpu)
        expected = _material_name(entry['id'])
        actual = _u32(gpu, 4)
        if actual != expected:
            raise ShaderError(f"材质 {entry['id']} 的资源 FileID 与 GPU 内部材质标识不匹配：应为 {expected}，实际为 {actual}。")
        for shader in shaders:
            data = gpu[shader['offset']:shader['offset'] + shader['size']]
            digest = hashlib.sha256(data).digest()
            if shader['name'] in identities and identities[shader['name']] != digest:
                raise ShaderError('不同着色程序使用了相同标识，不能加入 Patch。')
            identities[shader['name']] = digest
        count += 1
    return count


def material_values(data):
    """读取标准材质的语义纹理、变量值，供任意同类型子材质迁移。"""
    texture_count = struct.unpack_from('<I', data, 64)[0]
    variable_count = struct.unpack_from('<I', data, 104)[0]
    usage = struct.unpack_from('<' + 'I' * texture_count, data, 136)
    textures = struct.unpack_from('<' + 'Q' * texture_count, data, 136 + texture_count * 4)
    table = 136 + texture_count * 12
    base = table + variable_count * 20
    values = {}
    for i in range(variable_count):
        kind, count, key, offset, stride = struct.unpack_from('<5I', data, table + i * 20)
        require(kind in (0, 1, 2, 3) and (not count) and (not stride), 'Unsupported native material or shader layout')
        values[key] = list(struct.unpack_from('<' + 'f' * (kind + 1), data, base + offset))
    return (dict(zip(usage, textures)), values)


def instruction_rows(data):
    """保留原始 token，合并反汇编中多行的立即常量缓冲区声明。"""
    code = next((payload for name, payload in chunks(data) if name in (b'SHDR', b'SHEX')))
    tokens = list(struct.unpack('<' + 'I' * (len(code) // 4), code))
    require(tokens[1] == len(tokens), 'Unsupported native material or shader layout')
    raw, pos = ([], 2)
    while pos < len(tokens):
        length = tokens[pos + 1] if tokens[pos] & 2047 == 53 else tokens[pos] >> 24 & 127
        require(length > 0 and pos + length <= len(tokens), 'Unsupported native material or shader layout')
        raw.append(tokens[pos:pos + length])
        pos += length
    body = re.split('^\\w+s_\\d_\\d\\s*$', disassemble(data), maxsplit=1, flags=re.M)[1]
    lines, pending, balance = ([], [], 0)
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith('//'):
            continue
        if pending:
            pending.append(line)
            balance += line.count('{') - line.count('}')
            if balance == 0:
                lines.append(' '.join(pending))
                pending = []
        elif line.startswith('dcl_immediateConstantBuffer') and line.count('{') > line.count('}'):
            pending = [line]
            balance = line.count('{') - line.count('}')
        else:
            lines.append(line)
    require(not pending and len(lines) == len(raw), 'DXBC instruction/disassembly row count differs')
    return (tokens[:2], list(zip(lines, raw)))


def signature(code, tag):
    payload = dict(chunks(code))[tag]
    rows = []
    for i in range(struct.unpack_from('<I', payload)[0]):
        at = 8 + i * 24
        name, index, system, component, register = struct.unpack_from('<5I', payload, at)
        rows.append(dict(semantic=payload[name:payload.index(b'\x00', name)].decode(), index=index, system=system, component_type=component, register=register, mask=payload[at + 20], used=payload[at + 21]))
    return rows


def signature_data(rows, output=False):
    """重建标准24字节签名元素，保留旧元素的系统值和掩码。"""
    names, strings, elements = ({}, bytearray(), [])
    offset = 8 + len(rows) * 24
    for row in rows:
        name = row['semantic']
        if name not in names:
            names[name] = offset + len(strings)
            strings += name.encode('ascii') + b'\x00'
        mask, used = (row['mask'], row.get('used', 0 if output else row['mask']))
        elements.append(struct.pack('<5I4B', names[name], row['index'], row.get('system', 0), row.get('component_type', 3), row['register'], mask, used, 0, 0))
    data = struct.pack('<2I', len(rows), 8) + b''.join(elements) + strings
    return data + bytes(-len(data) % 4)


def payload_vectors(capacity):
    # Each shape uses three position floats and one packed normal. Existing
    # UV channels supply six free lanes before the appended float4 inputs.
    return (4 * capacity - 6 + 3) // 4


def helper_source(slot, offsets):
    capacity = len(offsets)
    require(capacity in (len(CONTROL_NAMES), len(EXTENDED_CONTROL_NAMES))
            and len(set(offsets)) == capacity and min(offsets) >= 0,
            'Invalid native morph scalar offsets')
    def location(off):
        require(off % 4 == 0, 'Unsupported native material or shader layout')
        return 'c%d.%s'%(off//16,'xyzw'[(off%16)//4])
    inputs = 'abcdefgh'[:payload_vectors(capacity)]
    semantics = ''.join(f'float4 {name}:TEXCOORD{index};' for index, name in enumerate(inputs, 3))
    fields = [f'i.uv{i}.{c}' for i in range(3) for c in 'zw']
    fields += [f'i.{name}.{c}' for name in inputs for c in 'xyzw']
    declarations = '\n'.join(f'float w{j}:packoffset({location(off)});' for j, off in enumerate(offsets))
    positions = '\n'.join(f'o.p.xyz+=w{j}*float3({",".join(fields[3*j:3*j+3])});' for j in range(capacity))
    normals = '+'.join(f'w{j}*delta({fields[3*capacity+j]},base)' for j in range(capacity))
    nonzero = '||'.join(f'w{j}!=0' for j in range(capacity))
    source=r'''
cbuffer c_per_object:register(bSLOT){DECLS
};
struct Input{float4 p:POSITION;float4 n:NORMAL;
 float4 uv0:TEXCOORD0;float4 uv1:TEXCOORD1;float4 uv2:TEXCOORD2;
 PAYLOAD_FIELDS};
struct Output{float4 p:SV_POSITION;float4 n:TEXCOORD0;};
float3 decode(float2 xy){
 float3 n=float3(xy,1-abs(xy.x)-abs(xy.y));float t=saturate(-n.z);
 n.xy+=float2(n.x>=0?-t:t,n.y>=0?-t:t);return normalize(n);
}
float3 delta(float packed,float3 base){
 uint p=asuint(packed);if(p==0)return float3(0,0,0);p-=1;
 return decode(float2(p&32767,(p>>15)&32767)*(2.0/32767)-1)-base;
}
Output main(Input i){
 Output o;o.p=i.p;o.n=i.n;
 if(NONZERO){
  POSITIONS
  float3 base=decode(i.n.xy*2-1);float3 n=normalize(base+NORMALS);
  n/=abs(n.x)+abs(n.y)+abs(n.z);float2 oct=n.xy;
  if(n.z<0)oct=(1-abs(oct.yx))*float2(oct.x>=0?1:-1,oct.y>=0?1:-1);
  o.n.xy=oct*.5+.5;
 }
 return o;
}
'''
    return (source.replace('SLOT', str(slot)).replace('DECLS', declarations)
            .replace('PAYLOAD_FIELDS', semantics).replace('NONZERO', nonzero)
            .replace('POSITIONS', positions).replace('NORMALS', normals))


def append_helper_cbuffer(original, helper, merge=False):
    """Append the helper's primitive-only CB reflection without touching old records."""
    out = bytearray(original)
    origin = len(out)
    extra = bytearray(helper)
    ncb, cb_at, nbind, bind_at = struct.unpack_from('<4I', extra)
    require(ncb == nbind == 1, 'Unsupported native material or shader layout')
    cb = list(struct.unpack_from('<6I', extra, cb_at))
    seen_types = set()
    for i in range(cb[1]):
        at = cb[2] + 40*i
        row = list(struct.unpack_from('<10I', extra, at))
        type_at = row[4]
        if type_at not in seen_types:
            seen_types.add(type_at)
            kind, primitive, rows, cols, elements, members = struct.unpack_from('<6H', extra, type_at)
            require(primitive == 3 and elements == members == 0 and (kind in (0, 1)), 'Unsupported native material or shader layout')
            require(struct.unpack_from('<5I', extra, type_at + 12) == (0, 0, 0, 0, 0), 'Unsupported native material or shader layout')
            name_at = struct.unpack_from('<I', extra, type_at+32)[0]
            if name_at:
                struct.pack_into('<I', extra, type_at+32, name_at+origin)
        row[0] += origin
        row[4] += origin
        if row[5]:
            row[5] += origin
        struct.pack_into('<10I', extra, at, *row)
    cb[0] += origin
    cb[2] += origin
    resource = list(struct.unpack_from('<8I', extra, bind_at))
    require(resource[1] == 0, 'Unsupported native material or shader layout')
    resource[0] += origin
    out.extend(extra)
    out.extend(bytes(-len(out) % 4))
    old_ncb, old_cb_at, old_nbind, old_bind_at = struct.unpack_from('<4I', original)
    old_cbs = [list(struct.unpack_from('<6I', original, old_cb_at+24*i)) for i in range(old_ncb)]
    if merge:
        matches = [i for i, row in enumerate(old_cbs)
                   if original[row[0]:original.index(b'\0', row[0])] == b'c_per_object']
        require(len(matches) == 1, 'Unsupported native material or shader layout')
        old = old_cbs[matches[0]]
        variables_at = len(out)
        out.extend(original[old[2]:old[2]+old[1]*40])
        out.extend(out[cb[2]:cb[2]+cb[1]*40])
        old[1] += cb[1]
        old[2] = variables_at
        old[3] = max(old[3], cb[3])
    else:
        old_cbs.append(cb)
    new_cb_at = len(out)
    out.extend(b''.join(struct.pack('<6I', *row) for row in old_cbs))
    new_bind_at = len(out)
    out.extend(original[old_bind_at:old_bind_at+old_nbind*32])
    if not merge:
        out.extend(struct.pack('<8I', *resource))
    struct.pack_into('<4I', out, 0, old_ncb+int(not merge), new_cb_at,
                     old_nbind+int(not merge), new_bind_at)
    return bytes(out)


def _object_reflection(code):
    raw = dict(chunks(code))[b'RDEF']
    count, start = struct.unpack_from('<2I', raw)
    matches = []
    for index in range(count):
        row = struct.unpack_from('<6I', raw, start + 24 * index)
        if raw[row[0]:raw.index(b'\0', row[0])] == b'c_per_object':
            variables = []
            for member in range(row[1]):
                item = struct.unpack_from('<10I', raw, row[2] + member * 40)
                name = raw[item[0]:raw.index(b'\0', item[0])].decode('ascii')
                variables.append((name, item[1], item[2]))
            matches.append(dict(size=row[3], variables=variables))
    require(len(matches) <= 1, 'Duplicate c_per_object reflection')
    return matches[0] if matches else None


def inject(code, offsets, validator):
    weights = {f'w{i}': off for i, off in enumerate(offsets)}
    texcoords = range(3 + payload_vectors(len(offsets)))
    original_inputs = signature(code, b'ISGN')
    outputs = signature(code, b'OSGN')
    native = next((item for item in bindings(code) if item['kind'] == 0 and item['name'] == 'c_per_object'), None)
    original_buffer = _object_reflection(code)
    require(bool(original_buffer) == bool(native), 'Object buffer reflection/binding mismatch')
    if original_buffer:
        require(original_buffer['size'] <= min(offsets), 'Morph tail overlaps original reflected fields')
        require(not {item[0] for item in original_buffer['variables']} & weights.keys(),
                'Original object buffer occupies helper variable names')
    if native:
        slot = native['slot']
    else:
        used = {item['slot'] for item in bindings(code) if item['kind'] == 0}
        available = sorted(set(range(14))-used)
        require(available, 'No native constant-buffer slot available')
        slot = available[0]
    require(not any(item['semantic'] == 'TEXCOORD' and 3 <= item['index'] < texcoords.stop for item in original_inputs),
            f'Original VS occupies reserved morph TEXCOORD3..{texcoords.stop - 1}')
    helper = compile_hlsl(helper_source(slot, offsets), target='vs_5_0')
    hheader, hrows = instruction_rows(helper)
    header, rows = instruction_rows(code)
    require(header[0] == hheader[0], 'Unsupported native material or shader layout')
    temps = [int(s.split()[1]) for s, _ in rows if s.startswith('dcl_temps ')]
    require(len(temps) <= 1, 'Unsupported native material or shader layout')
    base = temps[0] if temps else 0
    htemps = next((int(s.split()[1]) for s, _ in hrows if s.startswith('dcl_temps ')), 0)
    input_rows = deepcopy(original_inputs)
    by_semantic = {(s['semantic'], s['index']): s for s in input_rows}
    mapping = {}
    next_register = max(s['register'] for s in input_rows)+1
    for s in signature(helper, b'ISGN'):
        key = s['semantic'], s['index']
        if key not in by_semantic:
            require(key[0] == 'TEXCOORD' and key[1] in texcoords, 'Unsupported native material or shader layout')
            added = deepcopy(s)
            added['register'] = next_register
            next_register += 1
            input_rows.append(added)
            by_semantic[key] = added
        target = by_semantic[key]
        target['mask'] |= s['mask']
        target['used'] |= s['used']
        mapping[s['register']] = (1, target['register'])
    require(next_register <= 32, 'Unsupported native material or shader layout')
    houtputs = signature(helper, b'OSGN')
    omap = {s['register']: (0, base if s['semantic'] == 'SV_POSITION' else base+1) for s in houtputs}
    prep = [remap_instruction(w, temp_base=base+2, input_map=mapping, output_map=omap)
            for s, w in hrows if not s.startswith('dcl_') and s != 'ret']
    original_map = {s['register']: (1, s['register']) for s in original_inputs}
    original_map[by_semantic['POSITION', 0]['register']] = (0, base)
    original_map[by_semantic['NORMAL', 0]['register']] = (0, base+1)
    original_out = {s['register']: (2, s['register']) for s in outputs}
    declared = set()
    declarations = []
    for line, words in rows:
        if not line.startswith('dcl_') or line.startswith('dcl_temps '):
            continue
        words = list(words)
        if line.startswith('dcl_input'):
            match = re.search(r'\bv(\d+)\.', line)
            require(match, 'Unsupported native material or shader layout')
            register = int(match[1])
            declared.add(register)
            target = next(s for s in input_rows if s['register'] == register)
            if line.startswith('dcl_input v'):
                require(len(words) == 3, 'Unsupported native material or shader layout')
                words[1] = words[1] & ~240 | target['mask'] << 4
        if line.startswith('dcl_constantbuffer CB' + str(slot) + '['):
            words[-1] = max(words[-1], (max(offsets)+4+15)//16)
        declarations.append(words)
    for line, words in hrows:
        if line.startswith('dcl_input '):
            register = int(re.search(r'v(\d+)\.', line)[1])
            dest = mapping[register][1]
            if dest not in declared:
                declarations.append(remap_instruction(words, input_map=mapping))
                declared.add(dest)
        elif not native and line.startswith('dcl_constantbuffer '):
            declarations.append(words)
    template = next(w for s, w in hrows if s.startswith('dcl_temps '))
    declarations.append([template[0], base+2+htemps])
    body = [remap_instruction(w, input_map=original_map, output_map=original_out)
            for s, w in rows if not s.startswith('dcl_')]
    combined = declarations + prep + body
    tokens = [header[0], 2+sum(map(len, combined))] + [x for w in combined for x in w]
    encoded = struct.pack('<'+'I'*len(tokens), *tokens)
    parts = []
    for tag, raw in chunks(code):
        if tag in (b'SHEX', b'SHDR'):
            raw = encoded
        elif tag == b'ISGN':
            raw = signature_data(sorted(input_rows, key=lambda s: s['register']))
        elif tag == b'RDEF':
            raw = append_helper_cbuffer(raw, dict(chunks(helper))[b'RDEF'], merge=bool(native))
        elif tag == b'STAT':
            continue
        parts.append((tag, raw))
    result = build_container(parts)
    validator.validate(result, 'vs')
    reflected = _object_reflection(result)
    require(reflected['size'] == align(max(offsets) + 4, 16), 'Private CPU/VS object-buffer size mismatch')
    require({name: off for name, off, size in reflected['variables'] if name in weights} == weights,
            'Private weight reflection offset mismatch')
    require(signature(result, b'OSGN') == outputs, 'Unsupported native material or shader layout')
    require(len(bindings(result)) == len(bindings(code)) + int(not native), 'Unsupported native material or shader layout')
    return result, {'added_object_buffer_binding': not bool(native), 'slot': slot,
                    'object_buffer_reflected_size': reflected['size'], 'weight_offsets': list(offsets),
                    'original_instruction_count': len(body),
                    'payload_input_semantics': [f'TEXCOORD{index}' for index in texcoords],
                    'original_transform_and_skin_instructions_preserved_with_input_remap': True,
                    'zero_weights_bypass_normal_reencoding': True,
                    'shader_validated_on_D3D11_WARP': True,
                    'game_render_verified': False}


def _private_object_buffers(original, namespace, source_names=(), controls=CONTROL_NAMES):
    """Move morph names to appended fields, leaving old shader values at zero."""
    parsed = parse_cpu_layout(original)
    object_name = murmur32('c_per_object')
    control_hashes = {murmur32(name) for name in CONTROL_NAMES}
    weight_hashes = [murmur32(name) for name in controls]
    extra_hashes = set(weight_hashes) - control_hashes
    require(len(set(weight_hashes)) == len(controls) and not extra_hashes.intersection(source_names),
            'Expanded morph scalar name collision')
    donor = None
    for block in parsed['blocks']:
        for index, fields in enumerate(block['cb_fields']):
            raw = original[fields['at']:fields['at'] + fields['count'] * 20]
            records = list(struct.iter_unpack('<5I', raw))
            if control_hashes <= {row[2] for row in records}:
                descriptor = list(struct.unpack_from('<6I', original, block['cb_at'] + index * 24))
                donor = descriptor, raw
                break
        if donor:
            break
    require(donor is not None, 'Material has no reviewed c_per_object scalar definition')
    original_size = donor[0][4]
    require(original_size > 0 and original_size % 16 == 0, 'Unaligned object constant-buffer size')
    offsets = [original_size + index * 4 for index in range(len(controls))]
    tail_size = len(controls) * 4
    parameter_bytes = align(tail_size)
    new_size = align(original_size + tail_size, 16)
    require(new_size <= 65536, 'Extended object constant buffer exceeds D3D11 capacity')
    output = bytearray(original[:parsed['blocks'][0]['start']])
    proof = []

    def append(raw):
        output.extend(bytes(-len(output) % 8))
        output.extend(raw)

    for block in parsed['blocks']:
        entries = list(block['entries'])
        input_indices = [index for index, row in enumerate(entries) if row[0] == object_name]
        require(len(input_indices) <= 1, 'Ambiguous object constant-buffer input')
        descriptors = [list(struct.unpack_from('<6I', original, block['cb_at'] + index * 24))
                       for index in range(block['cb_count'])]
        field_data = [original[fields['at']:fields['at'] + fields['count'] * 20]
                      for fields in block['cb_fields']]
        object_indices = [index for index, raw in enumerate(field_data)
                          if control_hashes <= {row[2] for row in struct.iter_unpack('<5I', raw)}]
        require(len(object_indices) <= 1, 'Ambiguous native scalar fields')
        if input_indices:
            require(len(object_indices) == 1, 'Existing object buffer lacks the six reviewed scalar fields')
            object_index = object_indices[0]
            input_index = input_indices[0]
            require(entries[input_index][1] == 0, 'Object constant-buffer input has an unsupported kind')
        else:
            require(not object_indices, 'Unbound object scalar definition')
            object_index = len(descriptors)
            input_index = len(entries)
            descriptors.append(list(donor[0]))
            field_data.append(donor[1])
            entries.append((object_name, 0, block['parameter_size']))
        descriptor = descriptors[object_index]
        require(descriptor[4] == original_size, 'Inconsistent object-buffer layout across techniques')
        records = [list(row) for row in struct.iter_unpack('<5I', field_data[object_index])]
        names = {row[2] for row in records}
        require(not extra_hashes & names, 'Expanded morph scalar name collision')
        old_fields = []
        for row in records:
            if row[2] in control_hashes:
                require(row[0] == 0 and row[1] == 0 and row[4] == 4, 'Non-scalar native morph parameter')
                original_hash = row[2]
                renamed = murmur32(namespace + '/original_scalar/' + str(original_hash))
                require(renamed and renamed not in names and renamed not in source_names and renamed not in extra_hashes,
                        'Private scalar name collision')
                names.add(renamed)
                row[2] = renamed
                old_fields.append(dict(name_hash=original_hash, isolated_name_hash=renamed, offset=row[3]))
        require(len(old_fields) == 6, 'Missing or duplicated source scalar field')
        records.extend([[0, 0, name, offset, 4] for name, offset in zip(weight_hashes, offsets)])
        field_data[object_index] = b''.join(struct.pack('<5I', *row) for row in records)
        descriptor[2] = len(records)
        descriptor[4] = new_size
        descriptor[5] = block['parameter_size'] + parameter_bytes
        entries[input_index] = (object_name, 0, block['parameter_size'])
        struct.pack_into('<I', output, block['header'] + 16, len(entries))
        struct.pack_into('<I', output, block['header'] + 24, block['parameter_size'] + parameter_bytes + new_size)
        struct.pack_into('<I', output, block['header'] + 40, len(descriptors))
        append(b''.join(struct.pack('<6I', *row) for row in descriptors))
        append(original[block['programs_at']:block['programs_at'] + block['program_count'] * 1040])
        append(original[block['texture_defaults_at']:block['texture_defaults_at'] + block['texture_default_count'] * 24])
        append(b''.join(struct.pack('<3I', *row) for row in entries))
        for raw in field_data:
            append(raw)
        for row in block['vertex']:
            append(original[row['at']:row['at'] + row['count'] * 20])
        proof.append(dict(block=block['block'], input_index=input_index, buffer_size=new_size,
                          weight_offsets=offsets, preserved_zero_fields=old_fields))
    old_tail = u(original, 12)
    output.extend(original[parsed['end']:old_tail])
    difference = len(output) - old_tail
    require(difference % 8 == 0, 'CPU material alignment changed')
    output.extend(original[old_tail:])
    for field in (12, 20, 28, 40):
        struct.pack_into('<I', output, field, u(original, field) + difference)
    struct.pack_into('<I', output, 8, len(output) - 8)
    parse_cpu_layout(output)
    return bytes(output), proof


def _isolate_techniques(gpu, namespace):
    base, end, count = u(gpu, 28), u(gpu, 20), u(gpu, 44)
    routes = u(gpu, base + 20)
    position = (base + 35) // 8 * 8
    require(0 < routes <= 256 and position + 24 * routes <= end, 'Unsupported technique route table')
    headers = [48 + index * 88 for index in range(count)]
    cursor = position + 24 * routes
    references = []
    for index in range(routes):
        number = u(gpu, position + index * 24 + 16)
        require(number <= count and cursor + 24 * number <= end, 'Technique route range')
        fields = [cursor + offset * 24 for offset in range(number)]
        references.extend(fields)
        cursor += 24 * number + sum(u(gpu, field + 16) for field in fields)
        require(cursor <= end, 'Technique condition range')
    require(Counter(u(gpu, field) for field in headers) == Counter(u(gpu, field) for field in references),
            'Technique references do not cover native definitions')
    require(0 <= end - cursor < 8 and not any(gpu[cursor:end]), 'Unexpected technique padding')
    mapping = {identity: murmur32(namespace + '/technique/' + str(identity))
               for identity in {u(gpu, field) for field in headers}}
    require(0 not in mapping.values() and len(set(mapping.values())) == len(mapping), 'Private technique identity collision')
    result = bytearray(gpu)
    for field in headers + references:
        struct.pack_into('<I', result, field, mapping[u(gpu, field)])
    require(result[end:] == gpu[end:], 'Technique isolation changed shader bytes')
    return bytes(result), mapping


def _add_weight_defaults(data, names):
    """Add private scalar defaults to the standard full Material value table."""
    textures = u(data, 64)
    count, value_size = u(data, 104), u(data, 120)
    body_offset, body_size = struct.unpack_from('<2I', data, 8)
    value_start = 136 + 12 * textures + 20 * count
    value_end = value_start + value_size
    require(body_offset == 24 and body_offset + body_size == value_end and value_end <= len(data),
            'Expanded morph requires a complete native Material value table')
    records = b''.join(struct.pack('<5I', 0, 0, murmur32(name), value_size + 4 * index, 0)
                       for index, name in enumerate(names))
    values = bytes(4 * len(names))
    output = bytearray(data[:value_start] + records + data[value_start:value_end] + values + data[value_end:])
    struct.pack_into('<I', output, 12, body_size + len(records) + len(values))
    struct.pack_into('<I', output, 104, count + len(names))
    struct.pack_into('<I', output, 120, value_size + len(values))
    return output


def _native_material(source, original_id, private_id, namespace, validator, shader_cache, controls=CONTROL_NAMES):
    textures, values = material_values(source['toc'])
    require(all(values.get(murmur32(name)) == [0.] for name in CONTROL_NAMES),
            'The six original scalar values must explicitly be zero')
    original = models(source['gpu'])
    expanded, buffers = _private_object_buffers(source['gpu'], namespace, set(values), controls)
    grouped = models(expanded)
    shader_proofs = []
    for block_index, block in enumerate(grouped):
        configuration = buffers[block_index]
        for program_index, program in enumerate(block):
            previous = original[block_index][program_index]
            stage = program['stages'][0]
            require(stage['code'], 'Native material has an empty vertex stage')
            key = sha(stage['code']), tuple(configuration['weight_offsets'])
            if key not in shader_cache:
                shader_cache[key] = inject(stage['code'], configuration['weight_offsets'], validator)
            code, shader_proof = shader_cache[key]
            stage.update(code=code, name=_content_id(code))
            bindings_data = list(struct.iter_unpack('<4I', stage['metadata'][0]))
            if shader_proof['added_object_buffer_binding']:
                bindings_data.append((configuration['input_index'], configuration['buffer_size'], shader_proof['slot'], 1))
            else:
                matched = [index for index, row in enumerate(bindings_data)
                           if row[0] == configuration['input_index'] and row[2] == shader_proof['slot']]
                require(len(matched) == 1, 'Vertex object-buffer binding does not match CPU input')
                index = matched[0]
                row = bindings_data[index]
                bindings_data[index] = row[0], configuration['buffer_size'], row[2], row[3]
            stage['metadata'][0] = b''.join(struct.pack('<4I', *row) for row in bindings_data)
            require(program['stages'][1:] == previous['stages'][1:], 'Non-vertex shader stage changed')
            require(all(program[field] == previous[field] for field in ('states', 'attrs', 'samplers', 'vertex')),
                    'Original native draw or texture state changed')
            shader_proofs.append(dict(source_sha256=key[0], result_sha256=sha(code), **shader_proof))
    gpu = bind_material_id(serialize(expanded, grouped), private_id)
    gpu, techniques = _isolate_techniques(gpu, namespace)
    extra = controls[len(CONTROL_NAMES):]
    toc = _add_weight_defaults(source['toc'], extra) if extra else bytearray(source['toc'])
    struct.pack_into('<Q', toc, 16, len(gpu))
    result = dict(source, toc=bytes(toc), gpu=gpu)
    expected = dict(values)
    expected.update({murmur32(name): [0.] for name in extra})
    require(material_values(result['toc']) == (textures, expected), 'Original texture bindings or TOC values changed')
    validate_native_entries([dict(id=private_id, type=MATERIAL, **{key: result[key] for key in ('toc', 'gpu', 'stream')})])
    return result, dict(original_id=f'{original_id:016x}', private_id=f'{private_id:016x}',
        source_gpu_sha256=sha(source['gpu']), private_gpu_sha256=sha(gpu),
        original_other_stages_and_draw_states_exact=True, original_textures_and_values_exact=True,
        original_scalar_behavior_isolated=True, buffers=buffers, techniques=techniques, shaders=shader_proofs)


_LAYOUT56 = [(5, 4, 0, 0, 4), (0, 2, 0, 4, 12), (1, 30, 0, 16, 4),
             (4, 1, 0, 20, 8), (4, 1, 1, 28, 8), (4, 1, 2, 36, 8),
             (7, 35, 0, 44, 8), (6, 28, 0, 52, 4)]


def _fingerprint(resource):
    digest = hashlib.sha256(struct.pack('<3Q', *(len(resource[key]) for key in ('toc', 'gpu', 'stream'))))
    for key in ('toc', 'gpu', 'stream'):
        digest.update(resource[key])
    return digest.hexdigest()


def _validate_bindings(uid, unit, bindings):
    resource = unit.resource
    fingerprint = _fingerprint(resource)
    expected = {mesh['index'] for mesh in unit.meshes if mesh['lod'] >= 0 and not mesh['culling']}
    require(set(bindings) == expected, uid+': morph must bind every actual render mesh/LOD, with no extra mesh')
    for index, item in sorted(bindings.items()):
        header, mesh = item['header'], unit.meshes[index]
        stream = unit.streams[mesh['stream']]
        prefix = uid+'/mesh'+str(index)+': '
        require(header['unit_sha256'] == fingerprint, prefix+'source Unit fingerprint differs')
        require((header['unit_version'], header['lod_index'], header['stream_index'], header['vertex_count'],
                 header['stream_vertex_count'], header['stride'], header['vertex_buffer_offset'],
                 header['vertex_buffer_size'], header['index_stride']) ==
                (unit.version, mesh['lod'], mesh['stream'], mesh['vertex_count'], stream['vertices'],
                 stream['stride'], stream['vb'], stream['vb_size'], stream['index_stride']),
                prefix+'stream/mesh descriptor differs')
        require(stream['stride'] == 56 and stream['vb_size'] >= stream['vertices'] * 56,
                prefix+'only the reviewed native stride56 layout is supported')
        actual = [(c['kind'], c['format'], c['index'], c['offset']) for c in stream['components']]
        require(actual == [row[:4] for row in _LAYOUT56], prefix+'unsupported vertex component layout')
        declared = [(c['type'], c['format'], c['index'], c['offset'], c['size']) for c in header['components']]
        require(declared == _LAYOUT56, prefix+'sidecar vertex components differ from source')
        first, remainder = divmod(mesh['vertex_start'] - stream['vb'], stream['stride'])
        require(remainder == 0 and first == header['vertex_offset'], prefix+'vertex span offset differs')
        require(sha(resource['gpu'][stream['vb']:stream['vb']+stream['vb_size']]) == header['stream_sha256'],
                prefix+'vertex stream SHA256 differs')
        require(len(header['sections']) == len(mesh['sections']), prefix+'section count differs')
        indices = hashlib.sha256()
        for original, declared_section in zip(mesh['sections'], header['sections']):
            require(original['index_offset'] == declared_section['index_byte_offset']
                    and original['indices'] == declared_section['index_count'], prefix+'section index range differs')
            begin = original['index_offset']
            indices.update(resource['gpu'][begin:begin+original['indices']*stream['index_stride']])
        require(indices.hexdigest() == header['index_sha256'], prefix+'section indices SHA256 differs')
    return fingerprint


def _normal(bits):
    x, y = (bits & 1023)*2/1023-1, ((bits >> 10) & 1023)*2/1023-1
    z = 1-abs(x)-abs(y)
    t = max(-z, 0)
    x += -t if x >= 0 else t
    y += -t if y >= 0 else t
    length = math.sqrt(x*x+y*y+z*z)
    return x/length, y/length, z/length


def _target_normal(bits, delta):
    if max(map(abs, delta)) < 1e-12:
        return 0, 0.
    require(max(map(abs, delta)) <= 2.000001, 'Normalized source normal delta exceeds [-2, 2]')
    target = [a+b for a, b in zip(_normal(bits), delta)]
    length = math.sqrt(sum(value*value for value in target))
    require(length > 1e-12, 'Source target normal has zero length')
    target = [value/length for value in target]
    norm = sum(map(abs, target))
    x, y = target[0]/norm, target[1]/norm
    if target[2] < 0:
        x, y = (1-abs(y))*(1 if x >= 0 else -1), (1-abs(x))*(1 if y >= 0 else -1)
    qx, qy = [max(0, min(32767, round((value*.5+.5)*32767))) for value in (x, y)]
    return (qx | qy << 15)+1, max(abs(qx*2/32767-1-x), abs(qy*2/32767-1-y))


def _ordinary_morph_toc(uid, source, target):
    before, original = target['toc'], source.resource['toc']
    require(len(before) == len(original) and before[:8] == original[:8]
            and before[16:] == original[16:]
            and (before[8:16] == original[8:16] or bool(source.refs[1])),
            uid+': compiled Unit contains unsupported source TOC edits')
    return before


def _extend_unit(uid, source, target, bindings, channel_ids, material_map, capacity):
    vectors = payload_vectors(capacity)
    payload_size = 24 + vectors * 16
    stride = 56 + payload_size
    normal_offset = capacity * 12
    original = source.resource
    require(target['stream'] == original['stream']
            and target['gpu'] == original['gpu'],
            uid+': compiled Unit is not compatible with its ordinary source geometry')
    before = _ordinary_morph_toc(uid, source, target)
    toc, gpu = bytearray(before), bytearray(target['gpu'])
    stream_table = u(toc, 92)
    descriptors = [stream_table+offset for offset in struct.unpack_from('<'+'I'*u(toc, stream_table), toc, stream_table+4)]
    pending = {}
    for index, binding in sorted(bindings.items()):
        mesh = source.meshes[index]
        si = mesh['stream']
        stream = source.streams[si]
        state = pending.setdefault(si, dict(payload=bytearray(stream['vertices'] * payload_size), occupied={}, lods=[], error=0.))
        first = binding['header']['vertex_offset']
        count = binding['header']['vertex_count']
        # Complete sparse maps before assigning a shared span: repeated meshes
        # may share vertices only when all of their semantic payloads agree.
        local = bytearray(count * payload_size)
        for slot, gid in enumerate(channel_ids):
            for vertex, values in binding['deltas'].get(gid, {}).items():
                struct.pack_into('<3f', local, vertex * payload_size + slot * 12, *values[:3])
                normal_bits = u(original['gpu'], stream['vb']+(first+vertex)*56+16)
                packed, error = _target_normal(normal_bits, values[3:])
                struct.pack_into('<I', local, vertex * payload_size + normal_offset + slot * 4, packed)
                state['error'] = max(state['error'], error)
        for vertex in range(count):
            at = (first + vertex) * payload_size
            value = local[vertex * payload_size:(vertex + 1) * payload_size]
            if first+vertex in state['occupied']:
                require(state['payload'][at:at + payload_size] == value, uid+': overlapping mesh payloads conflict')
            state['payload'][at:at + payload_size] = value
            state['occupied'][first+vertex] = True
        state['lods'].append(dict(mesh=index, lod=mesh['lod']))
    proofs = []
    for si, state in sorted(pending.items()):
        stream = source.streams[si]
        vertices, payload = stream['vertices'], state['payload']
        merged = bytearray(vertices * stride)
        original_view = memoryview(original['gpu'])
        for vertex in range(vertices):
            src, dst, p = stream['vb']+vertex*56, vertex * stride, vertex * payload_size
            merged[dst:dst+20] = original_view[src:src+20]
            for uv in range(3):
                merged[dst+20+uv*16:dst+28+uv*16] = original_view[src+20+uv*8:src+28+uv*8]
                merged[dst+28+uv*16:dst+36+uv*16] = payload[p+uv*8:p+8+uv*8]
            merged[dst+68:dst+80] = original_view[src+44:src+56]
            merged[dst+80:dst + stride] = payload[p+24:p + payload_size]
        gpu.extend(bytes(-len(gpu) % 64))
        offset = len(gpu)
        gpu.extend(merged)
        at = descriptors[si]
        for ci, component in enumerate(stream['components']):
            if component['kind'] == 4:
                struct.pack_into('<I', toc, at+8+ci*20+4, 3)
        for ci in range(vectors):
            struct.pack_into('<3IQ', toc, at+8+(8+ci)*20, 4, 3, 3+ci, 0)
        struct.pack_into('<Q', toc, at+328, 8 + vectors)
        struct.pack_into('<I', toc, at+356, stride)
        struct.pack_into('<2I', toc, at+416, offset, len(merged))
        proofs.append(dict(stream=si, vertices=vertices, original_stride=56, stride=stride,
            original_attribute_bytes_exact=True, original_index_bytes_exact=True,
            original_uv_xy_bytes_exact=True, original_skin_and_color_bytes_exact=True,
            position_deltas_float32_exact=True, payload_sha256=sha(payload), lods=state['lods'],
            normal_octahedral_coordinate_max_quantization_error=state['error']))
    table = u(toc, 112)
    count = u(toc, table)
    for index in range(count):
        at = table+4+count*4+index*8
        original_id = struct.unpack_from('<Q', toc, at)[0]
        if original_id in material_map:
            struct.pack_into('<Q', toc, at, material_map[original_id])
    require(gpu[:len(target['gpu'])] == target['gpu'], uid+': original GPU prefix changed')
    # Audit each original vertex against the actual new stream, rather than
    # merely asserting the builder used the intended copy offsets.
    for si, state in pending.items():
        stream = source.streams[si]
        new_start = u(toc, descriptors[si]+416)
        for vertex in range(stream['vertices']):
            at = new_start + vertex * stride
            restored = (gpu[at:at+20] + b''.join(gpu[at+20+uv*16:at+28+uv*16] for uv in range(3))
                        + gpu[at+68:at+80])
            old = stream['vb']+vertex*56
            require(restored == original['gpu'][old:old+56], uid+': extended vertex changed original attributes')
    return dict(target, toc=bytes(toc), gpu=bytes(gpu)), proofs
