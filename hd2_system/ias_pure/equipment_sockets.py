"""Optional authored stowage frames belonging to one BODY rig and its variants."""
import hashlib
import json
import math
import re

import numpy as np


SUFFIX = '.hd2sockets'
PARENTS = {
    'sling': 'spine2',
    'support_mg': 'chest',
    'support': 'chest',
    'pistol': 'r_thigh',
    'target_designator': 'spine1',
    'attach_samplepouch': 'spine1',
    'attach_intelpad': 'spine1',
    'attach_utility_slot': 'spine1',
    'backpack': 'chest',
}


MOUNTS = frozenset(PARENTS.values())


def _validate_pose(name, values):
    if (not isinstance(values, list) or len(values) != 12
            or any(type(x) not in (float, int) or not math.isfinite(x) for x in values)):
        raise ValueError(f'独立装备挂点 {name} 需要 3×4 有限数值矩阵')
    rotation = np.asarray(values, dtype=float).reshape(3, 4)[:, :3]
    if (not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-4, rtol=0)
            or np.linalg.det(rotation) < 0):
        raise ValueError(f'独立装备挂点 {name} 只能调整位置和旋转')


def _validate_weapon_offsets(name, offsets):
    if not isinstance(offsets, dict) or not offsets:
        raise ValueError(f'独立装备挂点 {name} 的装备收纳偏移表无效或为空')
    for uid, delta in offsets.items():
        if not isinstance(uid, str) or not re.fullmatch('[0-9a-f]{16}', uid) or uid == '0000000000000000':
            raise ValueError(f'独立装备挂点 {name} 的装备 Unit ID 无效')
        _validate_pose(f'{name} / {uid}', delta)


def validate_frames(frames):
    if not isinstance(frames, dict) or not frames or frames.keys() - PARENTS.keys():
        raise ValueError('独立装备挂点名称无效或记录为空')
    for name, row in frames.items():
        if not isinstance(row, list) or len(row) not in (2, 3, 4, 5):
            raise ValueError(f'独立装备挂点 {name} 的记录格式无效')
        # Native-only rows follow the live socket without a private mount.
        if row[0] == 'native' and len(row) == 2:
            _validate_weapon_offsets(name, row[1])
            continue
        if not isinstance(row[0], str) or row[0] not in MOUNTS:
            raise ValueError(f'独立装备挂点 {name} 的安装位置无效')
        _validate_pose(name, row[1])
        # Shared poses retain their existing optional motion pair. A weapon
        # map, when present, comes after the complete original row.
        if len(row) >= 4:
            if row[2] not in ('sling', 'support'):
                raise ValueError(f'独立装备挂点 {name} 的摆动来源无效')
            _validate_pose(name, row[3])
        if len(row) in (3, 5):
            _validate_weapon_offsets(name, row[-1])


def decode(data, filename):
    if len(data) > 256 * 1024:
        raise ValueError('独立装备挂点文件过大')
    doc = json.loads(data)
    if not isinstance(doc, dict) or doc.get('schema') != 'HD2EquipmentSockets1':
        raise ValueError('独立装备挂点格式无效')
    project, archive = doc.get('project_id'), doc.get('archive_id')
    if (not isinstance(project, str) or not re.fullmatch('[0-9a-f]{32}', project)
            or not isinstance(archive, str) or not re.fullmatch('[0-9a-f]{16}', archive)
            or filename != project + '.' + archive + SUFFIX):
        raise ValueError('独立装备挂点文件名与项目或归档不匹配')
    units = doc.get('unit_ids')
    if (not isinstance(units, list) or not units
            or any(not isinstance(uid, str) or not re.fullmatch('[0-9a-f]{16}', uid) for uid in units)
            or len(set(units)) != len(units)):
        raise ValueError('独立装备挂点缺少有效的身体部件或存在重复部件')
    validate_frames(doc.get('sockets'))
    return doc


def read_equipment_sockets(side, private, body_archive):
    """Map authored Unit IDs to private ones, retaining only explicitly declared data."""
    paths = [name for name in side.namelist() if name.endswith(SUFFIX)]
    if not paths:
        return {}
    if len(paths) != 1 or not body_archive:
        raise ValueError('独立装备挂点只能由当前身体配套提供一次')
    path = paths[0]
    meta = json.loads(side.read('mod_group.json'))
    owners = [(member, item) for member in meta['members'] for item in member['files']
              if item['path'] == path]
    if len(owners) != 1 or owners[0][0]['archive'] != body_archive:
        raise ValueError('独立装备挂点不属于当前身体归档')
    member, record = owners[0]
    filename = f"{member['project']}.{body_archive}{SUFFIX}"
    data = side.read(path)
    if (path != 'HD2IndependentRig/' + filename
            or hashlib.sha256(data).hexdigest() != record['sha256'].lower()):
        raise ValueError('独立装备挂点路径或文件摘要与配套清单不符')
    doc = decode(data, filename)
    result = {}
    for uid in doc['unit_ids']:
        target = private.get(uid)
        if not target or target in result:
            raise ValueError(f'独立装备挂点绑定的身体部件缺失或重复：{uid}')
        result[target] = doc['sockets']
    return result


def bind_equipment_sockets(equipment_sockets, variants, routes, profiles, model):
    """Mirror the actual active BODY routes. Never use a helmet as an attachment source."""
    result = {}
    for key, targets in variants.items():
        if routes[key][1] != 'body':
            continue
        for target in sorted(targets):
            frames = equipment_sockets.get(target)
            if not frames:
                continue
            parents = {row[1] for row in profiles[target]}
            available = {name: row for name, row in frames.items()
                         if row[0] == 'native' or row[0] in parents}
            if available:
                result[target] = available
    if not result:
        raise ValueError('独立装备挂点找不到对应的身体部件')

    # target_sets has already checked that separate options groups never own the
    # same route. A slot must be supplied by a fixed part or by every choice in
    # at least one group. This checks every combination without expanding them.
    required = set().union(*equipment_sockets.values())
    for shape, keys in model['shapes']['body'].items():
        fixed = set(keys)
        supplied = set()
        for part in model['domains']['body']:
            choices = [option['routes'] for option in part['options']]
            owned = fixed.intersection(set().union(*choices))
            if not owned:
                continue
            fixed.difference_update(owned)
            guaranteed = required.copy()
            for choice in choices:
                available = set()
                for key in owned:
                    target = choice.get(key, routes[key][0])
                    available.update(result.get(target, ()))
                guaranteed.intersection_update(available)
            supplied.update(guaranteed)
        for key in fixed:
            supplied.update(result.get(routes[key][0], ()))
        missing = required - supplied
        if missing:
            labels = '、'.join(
                f"{name} ({next(config[name][0] for config in equipment_sockets.values() if name in config)})"
                for name in sorted(missing)
            )
            raise ValueError(f'体型 {shape} 存在缺少装备挂点配置或父骨的部件组合：{labels}')
    return result
