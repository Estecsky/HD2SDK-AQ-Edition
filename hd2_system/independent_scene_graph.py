"""Keep the final independent Unit's scene graph in parent-first order."""

from collections import defaultdict
from heapq import heappop, heappush
import struct


def clear_discarded_node_offsets(unit, original):
    """Remove only the verified v10800438 extension pair omitted by Serialize.

    The original offsets identify two tables between TransformInfo and the
    following section. The independent writer emits just the transform table
    there. Check the untouched archive bytes, before custom bones changed its
    count, and use the native no-extension header for this working copy.
    """
    if unit.Version != 10800438 or unit.CompositeRef or not any(unit.HeaderData2):
        return
    if len(original) < 128 or original[68:76] != unit.HeaderData2:
        return
    header = struct.unpack_from("<32I", original)
    graph = header[13]
    first, second = header[17:19]
    end = header[19] or header[20] or header[21] or header[22]
    if header[11] != unit.Version or not 128 <= graph < first < second < end <= len(original):
        return
    if graph + 16 > first or first + 20 > second or second + 16 > end:
        return

    def aligned(offset):
        return (offset + 15) & ~15

    count = struct.unpack_from("<I", original, graph)[0]
    size, reserved, nodes, _, repeated_size = struct.unpack_from("<5I", original, first)
    if not count or first != aligned(graph + 16 + 136 * count):
        return
    if reserved or nodes != count or repeated_size != size or second != aligned(first + 8 + size):
        return
    if end != aligned(second + 16 + 4 * count):
        return
    if struct.unpack_from("<4I", original, second) != (1, 0, 16, count):
        return
    indices = struct.unpack_from(f"<{count}I", original, second + 16)
    if indices[0] == 0xffffffff and sorted(indices[1:]) == list(range(1, count)):
        unit.HeaderData2 = bytearray(8)


def _parent_first_slots(parents):
    """Return old -> new slots, or None if the native order is already valid."""
    if not parents or parents[0] != 0:
        raise ValueError("Unit 场景图必须以 0 号自引用根节点开始")
    for node, parent in enumerate(parents):
        if not 0 <= parent < len(parents):
            raise ValueError(f"Unit 节点 {node} 的父节点 {parent} 越界")
        if node and parent == node:
            raise ValueError(f"Unit 非根节点 {node} 自引用")

    # Restrict the stable topological sort to conflicting slots. Moving an
    # ancestor can expose another conflict, so expand the set until all edges
    # are ordered. Unrelated mesh nodes and already ordered tails stay put.
    slots = list(range(len(parents)))
    affected = set()
    while True:
        previous_size = len(affected)
        for node, parent in enumerate(parents):
            if slots[parent] > slots[node]:
                affected.update((parent, node))
        if len(affected) == previous_size:
            return slots if affected else None

        children = defaultdict(list)
        ready = []
        for node in affected:
            parent = parents[node]
            if parent in affected:
                children[parent].append(node)
            else:
                heappush(ready, node)
        for destination in sorted(affected):
            if not ready:
                raise ValueError("Unit 场景图父子关系存在环")
            node = heappop(ready)
            slots[node] = destination
            for child in children[node]:
                heappush(ready, child)


def _remap_lod_bounds(data, remap):
    """Only bounds anchor nodes change. Level records refer to mesh indices."""
    if not data:
        return data
    result = bytearray(data)

    def word(offset):
        if offset + 4 > len(data):
            raise ValueError("Unit LOD 组记录不完整")
        return struct.unpack_from("<I", data, offset)[0]

    count = word(0)
    start = 4 + 4 * count
    for index in range(count):
        group = word(4 + 4 * index)
        end = word(8 + 4 * index) if index + 1 < count else len(data)
        if not start <= group < end <= len(data):
            raise ValueError("Unit LOD 组偏移无效")
        bounds = word(group + 12)
        levels = word(group + 16)
        cursor = group + 20 + 4 * (levels + bounds)
        for item in range(levels + bounds):
            record = group + word(group + 20 + 4 * item)
            if record != cursor or record >= end:
                raise ValueError("Unit LOD 子记录偏移无效")
            if item < levels:
                cursor += 12 + 4 * word(record + 8)
            else:
                cursor += 44
                node = remap(word(record + 28), "LOD 包围盒")
                struct.pack_into("<I", result, record + 28, node)
        if cursor > end:
            raise ValueError("Unit LOD 组记录越界")
    return result


def order_independent_unit_nodes(unit):
    """Remap Unit node references after merging the authored and native rigs."""
    graph = unit.TransformInfo
    tables = (graph.Transforms, graph.TransformMatrices, graph.TransformEntries, graph.NameHashes)
    if any(len(table) != graph.NumTransforms for table in tables):
        raise ValueError("Unit 场景图变换表长度不一致")
    parents = [entry.ParentBone for entry in graph.TransformEntries]
    slots = _parent_first_slots(parents)
    if slots is None:
        return

    def remap(node, label):
        if not 0 <= node < len(slots):
            raise ValueError(f"Unit {label}引用的节点 {node} 越界")
        return slots[node]

    # Validate every consumer before mutating the working Unit. Skin palette
    # slots, inverse binds, per-material remaps and vertex streams keep their
    # original order. The first two mesh fields below can point at different
    # nodes (culling and geometry).
    palettes = [[remap(node, "蒙皮") for node in info.RealIndices]
                for info in unit.BoneInfoArray]
    meshes = [(remap(mesh.unk3, "网格剔除"), remap(mesh.TransformIndex, "网格变换"))
              for mesh in unit.MeshInfoArray]
    lights = [remap(light.bone_index, "灯光") for light in unit.LightList.lights]
    lod = _remap_lod_bounds(unit.UnreversedLODGroupListData, remap)

    order = sorted(range(len(slots)), key=slots.__getitem__)
    for entry, parent in zip(graph.TransformEntries, parents):
        entry.ParentBone = slots[parent]
    for table in tables:
        table[:] = [table[node] for node in order]
    for info, indices in zip(unit.BoneInfoArray, palettes):
        info.RealIndices = indices
    for mesh, indices in zip(unit.MeshInfoArray, meshes):
        mesh.unk3, mesh.TransformIndex = indices
    for light, node in zip(unit.LightList.lights, lights):
        light.bone_index = node
    unit.UnreversedLODGroupListData = lod
