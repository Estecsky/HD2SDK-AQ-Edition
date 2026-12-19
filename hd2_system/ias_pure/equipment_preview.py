"""Read-only, mesh-only equipment previews for the Batch Tool."""
from contextlib import ExitStack
from math import isfinite
from pathlib import Path
import re
import struct
from types import SimpleNamespace

import bpy

from ...stingray.composite_unit import StingrayCompositeUnit
from ...stingray.hash import murmur32_hash
from ...stingray.unit import StingrayMeshFile
from ...utils.constants import CompositeUnitID, UnitID
from ...utils.memoryStream import MemoryStream
from ..runtime_group_ui import _game_data
from .live_stock import _GameData


# Some stock proxy meshes share a material with visible geometry. Match exact
# native mesh names too, including the numbered collision boxes on weapons.
_HELPER_MESHES = {
    murmur32_hash(name.encode()) for name in (
        'g_body_shadow', 'g_mag_shadow', 'c_collision',
        *(f'c_collision_{i:02}' for i in range(1, 9)),
    )
}
_HELPER_MATERIALS = {
    '9562029338072652909',   # m_collision
    '6453911083847036449',   # m_shadow
    '8500679341943351746',   # m_character_shadow
    '12070197922454493211',  # gore
}


def _named_lod_indices(unit):
    """Some attachments have named LOD siblings but no visual LOD table."""
    from ... import Global_BoneNames

    mesh_ids = {mesh.MeshID for mesh in unit.MeshInfoArray}
    # These two stock attachment names are absent from the SDK's hash list.
    candidates = {'g_assault_rifle_karbin_magazine_standard', 'g_caustic_dart_gun_cylinder'}
    candidates.update(Global_BoneNames[key] for key in mesh_ids if key in Global_BoneNames)
    alternatives = set()
    for name in candidates:
        # Require an exact unsuffixed mesh hash before omitting any sibling.
        if murmur32_hash(name.encode()) in mesh_ids:
            alternatives.update(murmur32_hash(f'{name}_LOD{i}'.encode()) for i in range(1, 65))
    return {i for i, mesh in enumerate(unit.MeshInfoArray) if mesh.MeshID not in alternatives}


def _read_unit(data, archive, uid):
    # Never ask Global_TocManager for entries. A user patch may contain a
    # replacement for either the Unit or its shared geometry.
    entries = {(row[0], row[1]): row for row in data.entries(archive)
               if row[1] in (UnitID, CompositeUnitID)}

    def streams(row):
        main = data.read(archive, row[2], row[7])
        gpu = data.read(archive + '.gpu_resources', row[4], row[9])
        return MemoryStream(main), MemoryStream(gpu)

    class GeometryAssets:
        def GetEntry(self, file_id, kind):
            if kind != CompositeUnitID or (file_id, kind) not in entries:
                return None
            composite = StingrayCompositeUnit()
            composite.Serialize(*streams(entries[file_id, kind]))
            return SimpleNamespace(FileID=file_id, TypeID=kind, LoadedData=composite)

        def Load(self, *_args):
            pass  # GetEntry already decoded the composite.

    row = entries.get((uid, UnitID))
    if row is None:
        raise ValueError(f'游戏归档 {archive} 中没有 Unit {uid}')
    unit = StingrayMeshFile()
    unit.NameHash = uid
    unit.LoadMaterialSlotNames = False
    unit.CreateBlendMaterials = False
    unit.Serialize(*streams(row), GeometryAssets())
    return unit


def _visible_indices(unit):
    """Keep the highest detail per group and parts outside the LOD table.

    MeshInfo.LodIndex addresses skinning data, not visual detail levels.
    """
    data = unit.UnreversedLODGroupListData
    count = len(unit.MeshInfoArray)
    referenced = set()
    selected = set()

    def word(at):
        return struct.unpack_from('<I', data, at)[0]

    if not data or not word(0):
        return _named_lod_indices(unit)
    for i in range(word(0)):
        group = word(4 + 4 * i)
        best = -float('inf')
        highest = ()
        for j in range(word(group + 16)):
            level = group + word(group + 20 + 4 * j)
            detail, _, size = struct.unpack_from('<ffI', data, level)
            if not isfinite(detail) or size > count:
                raise ValueError('装备 Unit 的 LOD 记录无效')
            indices = struct.unpack_from(f'<{size}I', data, level + 12)
            if any(index >= count for index in indices):
                raise ValueError('装备 Unit 的 LOD 网格索引越界')
            referenced.update(indices)
            if detail > best:
                best, highest = detail, indices
        selected.update(highest)
    return selected | (set(range(count)) - referenced)


def _visible_faces(raw):
    if raw.MeshID in _HELPER_MESHES or raw.IsCullingBody():
        return []
    # Several material sections can share one mesh. Discard only proxy faces.
    faces = []
    for section in raw.Materials:
        if section.MatID not in _HELPER_MATERIALS:
            start = section.StartIndex // 3
            faces.extend(raw.Indices[start:start + section.NumIndices // 3])
    if any(i < 0 or i >= len(raw.VertexPositions) for face in faces for i in face):
        raise ValueError('装备 Unit 的顶点索引越界')
    return faces


def import_equipment_preview(context, archive_id, unit_id):
    """Import a stock Unit as unparented mesh objects in native Unit space.

    archive_id is a 16-digit hex archive name. unit_id is a decimal string.
    Each matrix_world maps mesh vertices into Unit space. Callers apply the
    equipment mounting transform on the left and manage the preview lifetime.
    """
    archive = str(archive_id).strip().lower()
    identifier = str(unit_id).strip()
    if not re.fullmatch('[0-9a-f]{16}', archive):
        raise ValueError('装备归档名应为 16 位十六进制数字')
    if not re.fullmatch('[0-9]{1,20}', identifier) or not 0 < int(identifier) < 2**64:
        raise ValueError('装备 Unit ID 应为十进制正整数')
    root = _game_data()
    if not root or not Path(root).is_dir():
        raise ValueError('请先在 HD2 SDK 中设置有效的游戏 data 目录')

    objects = []
    meshes = []
    try:
        with ExitStack() as stack:
            data = _GameData(Path(root).resolve(), {archive, archive + '.gpu_resources'}, stack)
            unit = _read_unit(data, archive, int(identifier))

        selected = _visible_indices(unit)
        for raw in unit.RawMeshes:
            if raw.MeshInfoIndex not in selected:
                continue
            faces = _visible_faces(raw)
            if not faces:
                continue
            # Only the geometry and bind transform from CreateModel are needed.
            # Do not create a rig, materials, or SDK/Batch export properties.
            name = f'HD2 Preview {identifier} · {raw.MeshInfoIndex}'
            mesh = bpy.data.meshes.new(name)
            meshes.append(mesh)
            mesh.from_pydata(raw.VertexPositions, [], faces)
            mesh.update()
            if len(raw.VertexNormals) == len(raw.VertexPositions):
                if hasattr(mesh, 'use_auto_smooth'):
                    mesh.use_auto_smooth = True
                mesh.shade_smooth()
                if not isinstance(raw.VertexNormals[0], int):
                    mesh.normals_split_custom_set_from_vertices(raw.VertexNormals)
            obj = bpy.data.objects.new(name, mesh)
            objects.append(obj)
            obj.rotation_mode = 'QUATERNION'
            obj.matrix_world = raw.DEV_Transform
            obj.hide_render = True
            context.scene.collection.objects.link(obj)
        if not objects:
            raise ValueError('该装备 Unit 没有可预览的网格')
        context.view_layer.update()
        return objects
    except Exception as exc:
        for obj in objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in meshes:
            if not mesh.users:
                bpy.data.meshes.remove(mesh)
        raise ValueError(f'读取装备预览 {identifier} 失败，{exc}') from exc
