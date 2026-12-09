"""Resolve material overlays on armor units before allocating private unit IDs."""
from pathlib import PurePosixPath
import struct

from ..material_packaging import MATERIAL_TYPE as MATERIAL, TEXTURE_TYPE as TEXTURE, UNIT_TYPE as UNIT, unit_material_ids


def is_model_material_pair(archive, prefix, options):
    """Combine two separate manager options when one supplies the other's missing materials."""
    from .export_appearance import table

    if len(options) != 2:
        return False
    first, second = options
    if first & second:
        return False
    supplies = []
    references = []
    for option in (first, second):
        keys, used = set(), set()
        for stem in option:
            main = archive.read(prefix + stem)
            if len(main) < 72:
                return False
            for row in table(main)[1]:
                uid, kind, offset = row[:3]
                keys.add((kind, uid))
                if kind == UNIT:
                    used.update(unit_material_ids(memoryview(main)[offset:offset + row[7]]))
        supplies.append(keys)
        references.append(used)
    if supplies[0] & supplies[1]:
        return False
    for model, addon in ((0, 1), (1, 0)):
        keys = supplies[addon]
        if all(kind in (MATERIAL, TEXTURE) for kind, _ in keys):
            materials = {uid for kind, uid in keys if kind == MATERIAL}
            if materials and materials <= references[model]:
                return True
    return False


def slot(stem):
    return int(stem.rsplit('_', 1)[1])


def same_mesh_material_edit(old, new, materials):
    if not materials or len(new) != len(old):
        return False
    old_ids, ids = unit_material_ids(old), unit_material_ids(new)
    changed = {value for before, value in zip(old_ids, ids) if before != value}
    if len(ids) != len(old_ids) or not changed or not changed <= materials:
        return False
    offset, = struct.unpack_from('<I', old, 112)
    start = offset + 4 + len(ids) * 4
    end = start + len(ids) * 8
    return old[:start] == new[:start] and old[end:] == new[end:]


def is_material_overlay(previous, current, materials):
    old, old_stream, old_gpu = previous
    new, new_stream, new_gpu = current
    return (len(new_gpu) == len(old_gpu) and len(new_stream) == len(old_stream)
            and same_mesh_material_edit(old, new, materials))


def armor_groups(model, stems, armor, read_group):
    if not armor or len(stems) == 1 or len({PurePosixPath(s).parent for s in stems}) != 1:
        for stem in sorted(stems):
            yield read_group(model, stem)
        return
    units = {}
    owners = {}
    for stem in sorted(stems, key=slot):
        resources = read_group(model, stem)
        materials = {uid for kind, uid in resources if kind == MATERIAL}
        for key in list(resources):
            if key[0] != UNIT:
                continue
            data = resources.pop(key)
            if key in units and units[key] != data:
                previous = owners[key]
                if slot(previous) >= slot(stem) or not is_material_overlay(units[key], data, materials):
                    raise ValueError(f'模型部件 {key[1]:016x} 在 {previous} 和 {stem} 中有不同版本，请分别选择所需模型。')
            owners[key] = stem
            units[key] = data
        yield resources
    yield units
