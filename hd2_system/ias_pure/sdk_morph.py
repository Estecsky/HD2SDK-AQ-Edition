"""Compile authenticated AQ HD2Morph1 members to IAS private display resources."""
from collections import defaultdict
from contextlib import ExitStack
import hashlib
import struct
from zipfile import BadZipFile

from .. import morph_format
from . import native_morph_companion as native
from .morph_geometry import Unit
from .morph_layout import relocate_parameters, verify_material, verify_streams
from .patch_layout import MATERIAL
from .profile_common import UNIT, hash64
from .rc64_model import target_sets


def read_programs(side, meta, report):
    pending = {n for n in side.namelist() if n.endswith('.hd2morph')}
    programs = {}
    for member in meta['members']:
        arc = member['archive']
        for item in member['files']:
            name = item['path']
            if not name.endswith('.hd2morph'):
                continue
            pending.discard(name)
            try:
                blob = side.read(name)
                if len(blob) > morph_format.MAX_BYTES:
                    raise ValueError('超过 SDK 单文件上限')
                if hashlib.sha256(blob).hexdigest() != item['sha256'].lower():
                    raise ValueError('成员 SHA-256 不匹配')
                doc = morph_format.decode(blob)
                if (doc['project_id'] != member['project'] or doc['archive_id'] != arc
                        or name != f"HD2IndependentRig/{member['project']}.{arc}.hd2morph"):
                    raise ValueError('项目、归档或文件名与配套清单不符')
                channels = {c['id']: c for c in doc['channels']}
                meshes = defaultdict(list)
                for mesh in doc['meshes']:
                    meshes[mesh['unit_id']].append(mesh)
                if not meshes:
                    raise ValueError('没有网格记录')
                for uid, group in meshes.items():
                    key = arc, uid
                    if key in programs:
                        programs[key] = None
                        report(f'{name} 部件 {uid} 有多份形态来源，保留原外观。')
                    else:
                        programs[key] = channels, group
            except (BadZipFile, KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError) as error:
                report(f'{name} 形态键未启用：{error}。保留原外观。')
    for name in sorted(pending):
        report(f'{name} 未登记在配套清单中，保留原外观。')
    return {key: value for key, value in programs.items() if value is not None}


def resource(parts):
    return dict(zip(('toc', 'stream', 'gpu'), map(bytes, parts), strict=True))


def material_source(records, mid, arc, lookup):
    """Resolve a direct instance only when its entire parameter layout matches."""
    def find(key):
        parts = records.get((MATERIAL, key))
        if parts is None and lookup:
            parts = lookup(arc, key)
        return parts

    parts = find(mid)
    if parts is None:
        raise ValueError(f'缺少形变面引用的材质 {mid:016x}，请在导出时带上配套材质')
    body, stream, gpu = parts
    if gpu:
        return resource((body, stream, gpu))
    parent, = struct.unpack_from('<Q', body, 24)
    parent_parts = find(parent)
    if parent_parts is None:
        raise ValueError(f'材质 {mid:016x} 缺少父材质 {parent:016x} 的着色器')
    root, root_stream, shader = parent_parts
    textures, = struct.unpack_from('<I', body, 64)
    variables, = struct.unpack_from('<I', body, 104)
    start = 136 + 12 * textures
    end = start + 20 * variables
    if (not shader or stream or root_stream or len(body) != len(root) or end > len(body)
            or body[:16] != root[:16] or body[32:136+4*textures] != root[32:136+4*textures]
            or body[start:end] != root[start:end] or any(root[24:32])):
        raise ValueError(f'材质 {mid:016x} 与父材质 {parent:016x} 的着色器布局不匹配')
    # The clone is a standalone root. Keep the instance's textures and constants.
    return resource((bytes(body[:16])+bytes(root[16:32])+bytes(body[32:]), b'', shader))


def bindings_for(unit, channels, meshes):
    bindings, active, materials = {}, {}, set()
    for mesh in meshes:
        index = mesh['mesh_index']
        if index in bindings:
            raise ValueError(f'网格索引重复 {index}')
        bindings[index] = dict(header=mesh, deltas={})
    native._validate_bindings(unit.id, unit, bindings)
    for index, binding in bindings.items():
        affected = set()
        for delta in binding['header']['deltas']:
            key = delta['channel_id']
            c = channels[key]
            if c['muted'] or c['min'] == c['max']:
                continue
            # The SDK baked baseline into the original geometry. Native normals
            # store the unit vector at the sample, not the derivative per slider unit.
            scale = c['normal_sample_weight'] - c['baseline']
            if not scale:
                if any(any(row[4:]) for row in delta['records']):
                    raise ValueError(f"{c['name']} 法线采样权重与基准相同")
                scale = 1.
            values = {i: tuple(v*scale for v in xyz) for i, *xyz in delta['records']}
            if not values:
                continue
            active[key] = dict(id=key, name=c['name'], min=c['min'], max=c['max'],
                               default=c['default'], baseline=c['baseline'], scale=scale,
                               source_object=c['source_object'])
            affected.update(values)
            binding['deltas'][key] = values
        if affected:
            for section in unit.meshes[index]['sections']:
                if not affected.isdisjoint(section['vertex_indices']):
                    mid = section['material']
                    if not mid:
                        raise ValueError(f'网格 {index} 的形变面缺少材质')
                    materials.add(mid)
    if not active or not materials:
        raise ValueError('没有作用于可见三角面的有效形态增量')
    if len(active) > len(native.EXTENDED_CONTROL_NAMES):
        raise ValueError(f'单部件有 {len(active)} 个有效键，原生布局最多容纳 9 个，请拆分部件')
    return bindings, active, materials


def source_unit(uid, source, current, records):
    # The SDK fingerprints the original Unit, including its external BonesRef.
    # prepare.make_bones already checked its slots and rebuilt that same table
    # under the private ID. A standalone SDK patch need not ship the stock Bones.
    if current[0][:8] != source['toc'][:8] or current[0][16:] != source['toc'][16:]:
        raise ValueError('模型数据已被其他转换步骤替换')
    ref, = struct.unpack_from('<Q', source['toc'], 8)
    bones = None
    if ref:
        private, = struct.unpack_from('<Q', current[0], 8)
        table = records.get((hash64(b'bones'), private))
        if table is None:
            raise ValueError(f'部件 {uid} 缺少转换骨架 {private:016x}')
        bones = dict(id=ref, resource=resource(table))
    return Unit(uid, source, external_bones=bones)


def compile_programs(programs, sources, entry, ids, records, domains, routes, deps, report, *,
                     material_lookup=None):
    routed = set().union(*target_sets({'domains': domains}, routes).values())
    profiles, channels, cache = {}, {}, {}
    device = None
    with ExitStack() as stack:
        for (arc, uid), (definitions, meshes) in programs.items():
            try:
                target = ids.get(uid)
                if target not in routed or (arc, uid) not in sources:
                    raise ValueError('该归档没有匹配的显示部件')
                key = UNIT, int(target, 16)
                source = resource(sources[arc, uid])
                current = records[key]
                unit = source_unit(uid, source, current, records)
                bindings, active, used = bindings_for(unit, definitions, meshes)
                if any(k in channels and channels[k] != c for k, c in active.items()):
                    raise ValueError('同一通道 ID 在不同部件上的定义冲突')
                names = native.CONTROL_NAMES if len(active) <= len(native.CONTROL_NAMES) else native.EXTENDED_CONTROL_NAMES
                control = dict(zip(sorted(active), names))
                private, added = {}, {}
                for mid in sorted(used):
                    path = f'{entry}/morph/{target}/{len(names)}/{mid:016x}'
                    alias = hash64(path.encode())
                    private[mid] = alias
                    dest = MATERIAL, alias
                    if not alias or dest in records or dest in added:
                        raise ValueError(f'私有材质编号冲突 {alias:016x}')
                    original = material_source(records, mid, arc, material_lookup)
                    if device is None:
                        device = native.DeviceValidator()
                        stack.callback(device.close)
                    print(f'编译形态材质 {mid:016x} …', flush=True)
                    material, _ = native._native_material(original, mid, alias, path, device, cache, names)
                    parts = material['toc'], material['stream'], relocate_parameters(original['gpu'], material['gpu'])
                    verify_material(f'{alias:016x}', parts, control.values())
                    added[dest] = parts
                result, _ = native._extend_unit(uid, unit, source, bindings, sorted(active), private, len(names))
                body = bytearray(result['toc'])
                body[8:16] = current[0][8:16]  # retain IAS's private BonesRef
                mats = [f'{alias:016x}' for alias in private.values()]
                verify_streams(body, mats, control.values())
                # Commit a whole Unit only after all its draws and shaders pass.
                records.update(added)
                records[key] = body, current[1], result['gpu']
                deps[arc].update((MATERIAL, alias) for alias in private.values())
                deps[arc].update((MATERIAL, mid) for mid in used)
                profiles[target] = dict(controls=control, materials=mats)
                channels.update(active)
            except (BadZipFile, ValueError, KeyError, IndexError, TypeError, OverflowError, struct.error, StopIteration,
                    RuntimeError, OSError, AssertionError) as error:
                report(f'{arc} 部件 {uid} 形态键未启用：{error or type(error).__name__}。保留原部件。')
    if not profiles:
        return None
    eyes = [k for k, c in channels.items() if c['name'].casefold() in
            ('eye_close', 'eyes_closed', 'blink', 'まばたき', '眨眼', '闭眼')]
    declaration = dict(version=3, backend='native_vertex_morph_v1', native_face_preserved=True,
                       profiles=profiles, channels=list(channels.values()),
                       blink=eyes[0] if len(eyes) == 1 else False,
                       automatic_default=False, idle_automatic_default=False)
    return declaration
