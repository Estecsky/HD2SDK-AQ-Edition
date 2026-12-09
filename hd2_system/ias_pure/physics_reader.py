"""HD2PHY1 的确定性格式与严格读取器。"""

from __future__ import annotations

import math

import struct

import zlib

from typing import Any

from . import reference


class Gate(ValueError):
    """扩展 HD2PHY1 合同的校验失败。"""


FNV_OFFSET = 14695981039346656037
FNV_PRIME = 1099511628211
GAME_BONE_CAPACITY = 256
PREVIEW_BONE_CAPACITY = 4096


def fnv1a64(data: bytes, seed: int = FNV_OFFSET) -> int:
    value = seed
    for byte in data:
        value ^= byte
        value = (value * FNV_PRIME) & 0xFFFFFFFFFFFFFFFF
    return value


def bone_name_hash(name: str) -> int:
    return fnv1a64(name.encode("utf-8"))


def _name64(value: object, where: str, *, allow_empty: bool = False) -> bytes:
    if not isinstance(value, str) or (not value and not allow_empty):
        raise Gate(f"{where}: 名称必须是{'字符串' if allow_empty else '非空字符串'}")
    encoded = value.encode("utf-8")
    if len(encoded) > 63 or b"\0" in encoded:
        raise Gate(f"{where}: UTF-8 名称最多 63 字节且不能含 NUL")
    return encoded + bytes(64 - len(encoded))

MAGIC = b"HD2PHY1\0"
VERSION = 1

# header: magic, version, header/file sizes, crc, unit/fingerprint, seven counts,
# fixed dt, capabilities, and one reserve.  The frozen 80-byte struct has only
# one reserved uint after capabilities despite the prose contract saying [2].
HEADER = struct.Struct("<8s4I2Q7If2I")
CHAIN = struct.Struct("<64sIIff3f3f4I")
JOINT = struct.Struct("<64sQIfIff3fff3fIBBH3f4fI")
COLLIDER = struct.Struct("<64s64sQiIIII3f3ffI")
CHAIN_LINK = struct.Struct("<IIff4I")
LINK_COLLISION = struct.Struct("<IIIf4I")
# Optional tail table, one entry per Joint, guarded by a new capability.
# group=0, mask=0 means inherit; group>0 means explicit (mask=0 disables).
JOINT_COLLISION_FILTER = struct.Struct("<II")

CAP_LIMIT_REFERENCE_DIRECTION = 1 << 0
CAP_LIMIT_REFERENCE_FRAME = 1 << 1
CAP_DYNAMIC_COLLIDERS = 1 << 2
CAP_CHAIN_GROUP_LINKS = 1 << 3
CAP_LINK_COLLISIONS = 1 << 4
# Reserved legacy wire bit: readable for migration, never emitted or advertised.
CAP_SEGMENT_CONTACTS = 1 << 5
CAP_ROOT_SWING = 1 << 6
CAP_LOCAL_BEND = 1 << 7
CAP_STRIP_LINKS = 1 << 8
CAP_DUAL_ENDPOINT_CAPSULES = 1 << 9
CAP_COLLISION_FILTERS = 1 << 10
CAP_PATCH_SEGMENTS = 1 << 13
CAP_TAIL_RECOVERY = 1 << 14
CAP_DYNAMIC_FOLLOW = 1 << 15
CHAIN_DYNAMIC_FOLLOW = struct.Struct("<f")
KNOWN_CAPABILITIES = (
    CAP_LIMIT_REFERENCE_DIRECTION
    | CAP_LIMIT_REFERENCE_FRAME
    | CAP_DYNAMIC_COLLIDERS
    | CAP_CHAIN_GROUP_LINKS
    | CAP_LINK_COLLISIONS
    | CAP_SEGMENT_CONTACTS
    | CAP_ROOT_SWING
    | CAP_LOCAL_BEND
    | CAP_STRIP_LINKS
    | CAP_DUAL_ENDPOINT_CAPSULES
    | CAP_COLLISION_FILTERS
    | CAP_PATCH_SEGMENTS
    | CAP_TAIL_RECOVERY
    | CAP_DYNAMIC_FOLLOW
)

CHAIN_FLAG_SEGMENT_CONTACTS = 1 << 0
CHAIN_FLAG_SELF_CONTACTS = 1 << 1
CHAIN_FLAG_ROOT_SWING = 1 << 2
CHAIN_FLAG_LOCAL_BEND = 1 << 3
CHAIN_FLAG_TAIL_RECOVERY = 1 << 4
LINK_FLAG_STRIP = 1 << 0
COLLIDER_FLAG_INSIDE = 1 << 0
COLLIDER_FLAG_DYNAMIC_ATTACHMENT = 1 << 1
COLLIDER_FLAG_DUAL_ENDPOINT = 1 << 2

LIMIT_KINDS = {"NONE": 0, "CONE": 1, "HINGE": 2, "SPHERICAL": 3}
LIMIT_KIND_NAMES = {value: key for key, value in LIMIT_KINDS.items()}
_GEOMETRY_EPSILON = 1.0e-6

_WIRE_PI = struct.unpack('<f', struct.pack('<f', math.pi))[0]


def _decode_name(blob: bytes, where: str, *, allow_empty: bool = False) -> str:
    if len(blob) != 64:
        raise Gate(f"{where}: 名称字段长度错误")
    nul = blob.find(b"\0")
    if nul < 0:
        raise Gate(f"{where}: 名称缺少 NUL 终止")
    if any(blob[nul + 1:]):
        raise Gate(f"{where}: 名称 padding 必须为零")
    try:
        value = blob[:nul].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Gate(f"{where}: 名称不是合法 UTF-8") from exc
    _name64(value, where, allow_empty=allow_empty)
    return value


def _unpack(blob: bytes | bytearray | memoryview, *, preview: bool = False) -> tuple:
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise Gate("HD2PHY1 输入必须是 bytes")
    data = bytes(blob)
    if len(data) < HEADER.size:
        raise Gate("HD2PHY1 文件短于 header")
    header = HEADER.unpack_from(data)
    (magic, version, header_size, file_size, crc, unit_id, fingerprint,
     palette_slots, bone_count, chain_count, joint_count, collider_count,
     chain_link_count, link_collision_count, fixed_dt, capabilities, reserved) = header
    if magic != MAGIC or version != VERSION:
        raise Gate("HD2PHY1 magic/version 不受支持")
    if header_size != HEADER.size or file_size != len(data):
        raise Gate("HD2PHY1 header 或文件长度不匹配")
    if not 1 <= unit_id <= 0xFFFFFFFFFFFFFFFF:
        raise Gate("HD2PHY1 unit_id 越界")
    if capabilities & ~KNOWN_CAPABILITIES:
        raise Gate("HD2PHY1 包含未知 capability 位")
    if reserved:
        raise Gate("HD2PHY1 reserved 字段必须为零")
    capacity = PREVIEW_BONE_CAPACITY if preview else GAME_BONE_CAPACITY
    if not 1 <= palette_slots <= 4096 or not 1 <= bone_count <= min(palette_slots, capacity):
        raise Gate("HD2PHY1 骨架数量越界")
    if not 1 <= chain_count <= 1024 or not 2 <= joint_count <= 8192:
        raise Gate("HD2PHY1 骨链或节点数量越界")
    if collider_count > 1024:
        raise Gate("HD2PHY1 碰撞体数量越界")
    if chain_link_count > 1024 or link_collision_count > 8192:
        raise Gate("HD2PHY1 Chain Link/Link Collision 数量越界")
    if not math.isfinite(fixed_dt) or not struct.unpack("<f",struct.pack("<f",1/240))[0] <= fixed_dt <= struct.unpack("<f",struct.pack("<f",1/15))[0]:
        raise Gate("HD2PHY1 fixed_dt 越界")
    expected = (HEADER.size + chain_count * CHAIN.size + joint_count * JOINT.size
                + collider_count * COLLIDER.size + chain_link_count * CHAIN_LINK.size
                + link_collision_count * LINK_COLLISION.size)
    if capabilities & CAP_COLLISION_FILTERS:
        expected += joint_count * JOINT_COLLISION_FILTER.size
    if capabilities & CAP_DYNAMIC_FOLLOW:
        expected += chain_count * CHAIN_DYNAMIC_FOLLOW.size
    if expected != len(data):
        raise Gate("HD2PHY1 表长度与文件大小不匹配")
    payload = data[HEADER.size:]
    if zlib.crc32(payload) & 0xFFFFFFFF != crc:
        raise Gate("HD2PHY1 payload CRC32 不匹配")
    return data, header


def parse(blob: bytes | bytearray | memoryview, *, preview: bool = False) -> dict[str, Any]:
    """严格解析扩展 v1，返回 wire inspection view。

    Chain Link 作者名称不进入 wire，因此这里不会伪造 ``name``；解析结果用于检查，
    不保证能不经 canonical authoring 层补全后直接回送 :func:`build`。
    """

    data, header = _unpack(blob, preview=preview)
    (_, _, _, file_size, crc, unit_id, fingerprint, palette_slots, bone_count,
     chain_count, joint_count, collider_count, chain_link_count, link_collision_count,
     fixed_dt, capabilities, _reserved) = header
    offset = HEADER.size
    chains: list[dict] = []
    chain_by_name: dict[str, dict] = {}
    chain_for_joint: list[tuple[str, int]] = [None] * joint_count  # type: ignore[list-item]
    for index in range(chain_count):
        values = CHAIN.unpack_from(data, offset)
        offset += CHAIN.size
        name = _decode_name(values[0], f"chains[{index}]")
        start, count, stiffness, damping = values[1:5]
        gravity = tuple(values[5:8])
        wind = tuple(values[8:11])
        group_mask, collision_mask, flags, reserved = values[11:15]
        first_segment, segment_count = reserved & 0xff, reserved >> 8
        if reserved and (not capabilities & CAP_PATCH_SEGMENTS or not first_segment or not segment_count
                         or first_segment + segment_count > count):
            raise Gate("骨段碰撞范围越界或缺少 capability")
        if (flags & ~(CHAIN_FLAG_SEGMENT_CONTACTS | CHAIN_FLAG_SELF_CONTACTS | CHAIN_FLAG_ROOT_SWING | CHAIN_FLAG_LOCAL_BEND | CHAIN_FLAG_TAIL_RECOVERY)
                or not group_mask or (not collision_mask and not capabilities & CAP_COLLISION_FILTERS)
                or flags & CHAIN_FLAG_SELF_CONTACTS and not flags & CHAIN_FLAG_SEGMENT_CONTACTS
                or not all(math.isfinite(value) for value in
                           (stiffness, damping, *gravity, *wind))
                or not 0.0 <= stiffness <= 1000.0 or not 0.0 <= damping <= 1.0
                or not 2 <= count <= 64
                or index and name.encode("utf-8") <= chains[-1]["name"].encode("utf-8")):
            raise Gate("HD2PHY1 骨链必须按名称严格排序且 reserved 为零")
        if start != (chains[-1]["start"] + chains[-1]["count"] if chains else 0):
            raise Gate("HD2PHY1 骨链 joint 范围不连续")
        item = {"name": name, "start": start, "count": count,
                "stiffness": stiffness, "damping": damping,
                "gravity": gravity, "wind": wind, "group_mask": group_mask,
                "collision_mask": collision_mask,
                "segment_contacts": bool(flags & CHAIN_FLAG_SEGMENT_CONTACTS),
                "self_contacts": bool(flags & CHAIN_FLAG_SELF_CONTACTS),
                "root_swing": bool(flags & CHAIN_FLAG_ROOT_SWING),
                "local_bend": bool(flags & CHAIN_FLAG_LOCAL_BEND)}
        if reserved:
            item["patch_segments"] = list(range(first_segment, first_segment + segment_count))
        if flags & CHAIN_FLAG_TAIL_RECOVERY:
            item["tail_recovery"] = True
        chain_by_name[name] = item
        chains.append(item)
        for local_index in range(count):
            if start + local_index >= joint_count:
                raise Gate("HD2PHY1 骨链 joint 范围越界")
            chain_for_joint[start + local_index] = (name, local_index)
    if any(item is None for item in chain_for_joint):
        raise Gate("HD2PHY1 骨链 joint 范围没有覆盖全部节点")
    joints: list[dict] = []
    simulated_names: set[str] = set()
    driver_names: set[str] = set()
    required_direction = False
    required_frame = False
    for index in range(joint_count):
        values = JOINT.unpack_from(data, offset)
        offset += JOINT.size
        (name_blob, name_hash, palette_slot, radius, kind_value, angle, angle2,
         axis_x, axis_y, axis_z, stiffness_scale, damping_scale, head_x, head_y,
         head_z, reserved, mode, flags, reference_reserved, dir_x, dir_y, dir_z,
         qx, qy, qz, qw, extension_reserved) = values
        name = _decode_name(name_blob, f"joints[{index}]")
        if name_hash != bone_name_hash(name) or reserved or reference_reserved or extension_reserved:
            raise Gate(f"joints[{index}]: hash 或 reserved 字段错误")
        if not 0 <= palette_slot < palette_slots or not 0.0 <= radius <= 10.0:
            raise Gate(f"joints[{index}]: palette/radius 越界")
        if kind_value not in LIMIT_KIND_NAMES or not 0.0 <= angle <= _WIRE_PI or not 0.0 <= angle2 <= _WIRE_PI:
            raise Gate(f"joints[{index}]: 角限字段越界")
        if not all(math.isfinite(value) for value in (radius, angle, angle2, axis_x, axis_y, axis_z,
                                                       stiffness_scale, damping_scale,
                                                       head_x, head_y, head_z)):
            raise Gate(f"joints[{index}]: 存在非有限字段")
        if not 0.0 <= stiffness_scale <= 100.0 or not 0.0 <= damping_scale <= 100.0:
            raise Gate(f"joints[{index}]: stiffness/damping scale 越界")
        if kind_value in (LIMIT_KINDS["HINGE"], LIMIT_KINDS["SPHERICAL"]):
            if math.sqrt(axis_x * axis_x + axis_y * axis_y + axis_z * axis_z) < _GEOMETRY_EPSILON:
                raise Gate(f"joints[{index}]: 角限轴不能为零")
        if mode not in reference.REFERENCE_MODE_VALUES or flags != 0:
            raise Gate(f"joints[{index}]: reference mode/flags 不受支持")
        if kind_value == LIMIT_KINDS["NONE"] and mode != int(reference.ReferenceMode.ANIMATED_SEGMENT):
            raise Gate(f"joints[{index}]: 无角限节点不能使用显式参考方向")
        try:
            normalized_direction = reference.normalize((dir_x, dir_y, dir_z), f"joints[{index}].direction")
            normalized_frame = reference.normalize_quaternion((qx, qy, qz, qw), f"joints[{index}].frame")
        except reference.ReferenceError as exc:
            raise Gate(str(exc)) from exc
        if mode == int(reference.ReferenceMode.EXPLICIT_FRAME):
            required_frame = True
        elif mode in (int(reference.ReferenceMode.PARENT_REST), int(reference.ReferenceMode.EXPLICIT_LOCAL)):
            required_direction = True
        chain_name, local_index = chain_for_joint[index]
        if local_index == 0:
            if mode != int(reference.ReferenceMode.ANIMATED_SEGMENT):
                raise Gate(f"joints[{index}]: driver 不能使用显式参考方向")
        root_swing = chain_by_name[chain_name]["root_swing"]
        if local_index == 0 and not root_swing:
            driver_names.add(name)
        else:
            if name in simulated_names:
                raise Gate(f"joints[{index}]: 模拟骨骼重复")
            simulated_names.add(name)
        joints.append({
            "bone": name, "bone_hash": name_hash, "palette_slot": palette_slot,
            "radius": radius, "limit_kind": LIMIT_KIND_NAMES[kind_value],
            "limit_angle": angle, "limit_angle2": angle2,
            "limit_axis": (axis_x, axis_y, axis_z),
            "stiffness_scale": stiffness_scale, "damping_scale": damping_scale,
            "rest_head": (head_x, head_y, head_z), "reference_mode": reference.REFERENCE_MODE_VALUES[mode],
            "reference_direction": normalized_direction, "reference_frame": normalized_frame,
            "chain": chain_name, "local_index": local_index,
        })
    if driver_names & simulated_names:
        raise Gate("HD2PHY1 driver 与模拟骨骼集合重叠")
    if required_direction and not capabilities & CAP_LIMIT_REFERENCE_DIRECTION:
        raise Gate("HD2PHY1 缺少 reference direction capability")
    if required_frame and not capabilities & CAP_LIMIT_REFERENCE_FRAME:
        raise Gate("HD2PHY1 缺少 reference frame capability")

    follow_size = chain_count * CHAIN_DYNAMIC_FOLLOW.size if capabilities & CAP_DYNAMIC_FOLLOW else 0
    extension_size = joint_count * JOINT_COLLISION_FILTER.size if capabilities & CAP_COLLISION_FILTERS else 0
    for index, joint in enumerate(joints):
        node_group, node_mask = (JOINT_COLLISION_FILTER.unpack_from(
            data, len(data) - follow_size - extension_size + index * JOINT_COLLISION_FILTER.size)
            if extension_size else (0, 0))
        if (node_group == 0 and node_mask != 0) or (joint['local_index'] == 0 and node_group != 0):
            raise Gate(f"joints[{index}]: 碰撞继承标记或固定根覆盖非法")
        joint.update(override_collision_filter=node_group != 0, group_mask=node_group, collision_mask=node_mask)

    colliders: list[dict] = []
    collider_names: set[str] = set()
    simulated_bindings = {j["bone"]: j["palette_slot"] for j in joints if j["bone"] in simulated_names}
    simulated_slots = set(simulated_bindings.values())
    collider_kind_names = {0: "SPHERE", 1: "CAPSULE", 2: "PLANE"}
    for index in range(collider_count):
        values = COLLIDER.unpack_from(data, offset)
        offset += COLLIDER.size
        (name_blob, bone_blob, name_hash, palette_slot, kind, group_mask,
         collision_mask, flags,
         ax, ay, az, bx, by, bz, radius, reserved) = values
        name = _decode_name(name_blob, f"colliders[{index}]")
        bone = _decode_name(bone_blob, f"colliders[{index}].bone", allow_empty=True)
        dual = bool(flags & COLLIDER_FLAG_DUAL_ENDPOINT)
        if name in collider_names or kind not in collider_kind_names or (reserved and not dual):
            raise Gate(f"colliders[{index}]: 名称、类型或 reserved 错误")
        collider_names.add(name)
        if (group_mask == 0 or (collision_mask == 0 and not capabilities & CAP_COLLISION_FILTERS)
                or flags & ~(COLLIDER_FLAG_INSIDE | COLLIDER_FLAG_DYNAMIC_ATTACHMENT | COLLIDER_FLAG_DUAL_ENDPOINT)
                or not (0.0 <= radius <= 10.0 if kind == 2 else 0.0 < radius <= 10.0)):
            raise Gate(f"colliders[{index}]: mask/flags/radius 越界")
        dynamic = bool(flags & COLLIDER_FLAG_DYNAMIC_ATTACHMENT)
        inside = bool(flags & COLLIDER_FLAG_INSIDE)
        if dual:
            if kind != 1 or not bone or not 1 <= reserved <= palette_slots:
                raise Gate(f"colliders[{index}]: 双端胶囊类型或终点槽位非法")
            if (reserved - 1 in simulated_slots) != dynamic or (dynamic and reserved - 1 == palette_slot):
                raise Gate(f"colliders[{index}]: 胶囊两端的模拟类别不同")
        if bone:
            if name_hash != bone_name_hash(bone) or not 0 <= palette_slot < palette_slots:
                raise Gate(f"colliders[{index}]: 附着骨骼 hash/slot 错误")
            if (dynamic != (bone in simulated_names)
                    or dynamic != (palette_slot in simulated_slots)
                    or (dynamic and simulated_bindings[bone] != palette_slot)):
                raise Gate(f"colliders[{index}]: dynamic 与附着骨类别或槽位不一致")
        elif name_hash != 0 or palette_slot != -1:
            raise Gate(f"colliders[{index}]: Unit 根碰撞体必须使用空骨骼字段")
        elif dynamic:
            raise Gate(f"colliders[{index}]: Unit 根碰撞体不能为动态")
        if kind == 2 and math.sqrt(bx * bx + by * by + bz * bz) < _GEOMETRY_EPSILON:
            raise Gate(f"colliders[{index}]: 平面法线不能为零")
        if not all(math.isfinite(value) for value in (ax, ay, az, bx, by, bz, radius)):
            raise Gate(f"colliders[{index}]: 存在非有限字段")
        colliders.append({
            "name": name, "bone": bone, "palette_slot": palette_slot, "kind": collider_kind_names[kind],
            "group_mask": group_mask, "collision_mask": collision_mask,
            "inside": inside, "dynamic": dynamic,
            "a": (ax, ay, az), "b": (bx, by, bz), "radius": radius,
            "palette_slot_b": reserved - 1 if dual else -1,
        })
    if any(colliders[index]["name"].encode("utf-8") >= colliders[index + 1]["name"].encode("utf-8")
           for index in range(len(colliders) - 1)):
        raise Gate("HD2PHY1 碰撞体必须按名称严格排序")
    for collider_index, collider in enumerate(colliders):
        if not collider["inside"] or collider["kind"] == "PLANE":
            continue
        for joint in joints:
            if joint["local_index"] == 0:
                continue
            chain = chain_by_name[joint["chain"]]
            filtered = joint if joint['override_collision_filter'] else chain
            if ((filtered["group_mask"] & collider["collision_mask"])
                    and (collider["group_mask"] & filtered["collision_mask"])
                    and joint["radius"] > collider["radius"]):
                raise Gate(f"colliders[{collider_index}]: inside 小于受影响节点半径")

    chain_links: list[dict] = []
    link_pairs: set[tuple[int, int]] = set()
    child_cursor = 0
    for index in range(chain_link_count):
        values = CHAIN_LINK.unpack_from(data, offset)
        offset += CHAIN_LINK.size
        (chain_a_index, chain_b_index, coupling, max_correction, flags,
         first_collision, child_count, reserved) = values
        if (chain_a_index >= chain_count or chain_b_index >= chain_count
                or chain_a_index >= chain_b_index or flags & ~LINK_FLAG_STRIP or reserved
                or not math.isfinite(coupling) or not 0.0 < coupling <= 1.0
                or not math.isfinite(max_correction) or not 0.0 < max_correction <= 10.0):
            raise Gate(f"chain_links[{index}]: 索引、参数、flags 或 reserved 非法")
        pair = chain_a_index, chain_b_index
        if pair in link_pairs:
            raise Gate(f"chain_links[{index}]: 规范化 chain pair 重复")
        link_pairs.add(pair)
        if first_collision != child_cursor or child_cursor + child_count > link_collision_count:
            raise Gate(f"chain_links[{index}]: child range 不连续或越界")
        count_a = chains[chain_a_index]["count"] - 1
        count_b = chains[chain_b_index]["count"] - 1
        if flags & LINK_FLAG_STRIP and count_a != count_b:
            raise Gate(f"chain_links[{index}]: 布条横向约束要求两链节点数相等")
        if child_count and (count_a != count_b or child_count != count_a):
            raise Gate(f"chain_links[{index}]: Link Collision 必须等长完整覆盖")
        chain_links.append({
            "chain_a_index": chain_a_index, "chain_b_index": chain_b_index,
            "chain_a": chains[chain_a_index]["name"],
            "chain_b": chains[chain_b_index]["name"],
            "coupling": coupling, "max_correction": max_correction,
            "first_link_collision": first_collision,
            "link_collision_count": child_count, "collisions": [], "flags": flags,
        })
        child_cursor += child_count
    if child_cursor != link_collision_count:
        raise Gate("HD2PHY1 Chain Link child range 未覆盖 Link Collision 表")

    for index in range(link_collision_count):
        values = LINK_COLLISION.unpack_from(data, offset)
        offset += LINK_COLLISION.size
        (owner_index, local_index, group_mask, radius, collision_mask,
         flags, reserved0, reserved1) = values
        if owner_index >= chain_link_count:
            raise Gate(f"link_collisions[{index}]: owner 越界")
        owner = chain_links[owner_index]
        expected_index = owner["first_link_collision"] + len(owner["collisions"])
        max_local_index = chains[owner["chain_a_index"]]["count"] - 1
        if (index != expected_index or local_index != len(owner["collisions"]) + 1
                or local_index == 0 or local_index > max_local_index
                or group_mask == 0 or collision_mask == 0
                or not math.isfinite(radius) or not 0.0 < radius <= 10.0
                or flags or reserved0 or reserved1):
            raise Gate(f"link_collisions[{index}]: 顺序、字段或 reserved 非法")
        owner["collisions"].append({
            "local_joint_index": local_index, "radius": radius,
            "group_mask": group_mask, "collision_mask": collision_mask,
        })
    if any(len(link["collisions"]) != link["link_collision_count"] for link in chain_links):
        raise Gate("HD2PHY1 Link Collision child range 不完整")

    offset += extension_size
    expected_capabilities = CAP_PATCH_SEGMENTS if any(c.get("patch_segments") for c in chains) else 0
    if follow_size:
        for chain in chains:
            weight, = CHAIN_DYNAMIC_FOLLOW.unpack_from(data, offset)
            offset += CHAIN_DYNAMIC_FOLLOW.size
            if not math.isfinite(weight) or not 0 <= weight <= 1:
                raise Gate("Invalid per-chain dynamic follow weight")
            if weight:
                chain["dynamic_follow"] = weight
        if any(chain.get("dynamic_follow") for chain in chains):
            expected_capabilities |= CAP_DYNAMIC_FOLLOW
    if any(c.get("tail_recovery") for c in chains):
        expected_capabilities |= CAP_TAIL_RECOVERY
    if (any(j['override_collision_filter'] for j in joints)
            or any(c['collision_mask'] == 0 for c in chains + colliders)):
        expected_capabilities |= CAP_COLLISION_FILTERS
    if required_direction:
        expected_capabilities |= CAP_LIMIT_REFERENCE_DIRECTION
    if required_frame:
        expected_capabilities |= CAP_LIMIT_REFERENCE_FRAME
    if any(collider["dynamic"] for collider in colliders):
        expected_capabilities |= CAP_DYNAMIC_COLLIDERS
    if any(collider["palette_slot_b"] >= 0 for collider in colliders):
        expected_capabilities |= CAP_DUAL_ENDPOINT_CAPSULES
    if chain_links:
        expected_capabilities |= CAP_CHAIN_GROUP_LINKS
    if link_collision_count:
        expected_capabilities |= CAP_LINK_COLLISIONS
    if any(chain["segment_contacts"] for chain in chains):
        expected_capabilities |= CAP_SEGMENT_CONTACTS
    if any(chain["root_swing"] for chain in chains):
        expected_capabilities |= CAP_ROOT_SWING
    if any(chain["local_bend"] for chain in chains):
        expected_capabilities |= CAP_LOCAL_BEND
    if any(link["flags"] & LINK_FLAG_STRIP for link in chain_links):
        expected_capabilities |= CAP_STRIP_LINKS
    if capabilities != expected_capabilities:
        raise Gate("HD2PHY1 capability 位与 payload 实际内容不一致")
    if offset != len(data):
        raise Gate("HD2PHY1 存在未声明的尾部数据")
    return {
        "version": VERSION, "unit_id": f"{unit_id:016x}",
        "skeleton_fingerprint": f"{fingerprint:016x}", "palette_slots": palette_slots,
        "target_bones": bone_count, "fixed_dt": fixed_dt, "capabilities": capabilities,
        "chains": chains, "joints": joints, "colliders": colliders,
        "chain_links": chain_links, "link_collisions": link_collision_count,
        "payload_crc32": f"{crc:08x}", "bytes": file_size,
    }
