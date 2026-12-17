"""Resolve model resources and compile the equipment packages used by the solver exporter."""
import hashlib
import json
import struct
from dataclasses import dataclass
from collections import defaultdict

from ...stingray.hash import compute_bone_name_hash
from .cover import cover
from .patch_layout import MaterialPatches, read_group
from .export_appearance import PACKAGE
from .profile_common import parse_rig, hash32, hash64, parse_phys, UNIT, LUA, STEM
from .export_profiles import compile_models, minimum_runtime, profile_modules
from .ias_appearance import manifest, appearance, domain_name, fid
from .model_profile import PREFIX, pose_rules
from .native_menu_host import has_art

BONES = hash64(b'bones')
MAIN = STEM.split('.')[0]

def hx(number):
    return f'{number:016x}'

def message(stage):
    print(stage,flush=True)

def put(records, key, parts):
    if key in records and records[key] != parts:
        raise ValueError('模型包含相互冲突的资源或多套互斥选项：'+hx(key[1]))
    records[key] = parts

def load_side(side):
    names = side.namelist()
    if 'mod_group.json' not in names:
        raise ValueError('IAS 压缩包根目录缺少 mod_group.json。请选择成品 .hd2irpack.zip。')
    if len({n.replace('\\', '/').casefold() for n in names}) != len(names):
        raise ValueError('IAS 包包含重名成员。')
    meta = json.loads(side.read('mod_group.json'))
    owned = defaultdict(set)
    verified = getattr(side, 'verified_hashes', {})
    rig_files = {}
    for member in meta['members']:
        arc = hx(int(member['archive'],16))
        for item in member['files']:
            name = item['path']
            digest = item['sha256'].lower()
            data = None
            if verified.get(name) != digest:
                data = side.read(name)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError('IAS 成员校验失败：'+name)
            if name.endswith('.rigbin') and 'requires' not in name and name not in rig_files:
                rig_files[name] = parse_rig(data if data is not None else side.read(name))
            owned[arc].add(name)
    if not owned:
        raise ValueError('配套组没有装备成员，请选择与模型匹配的配套。')
    files = set().union(*owned.values())
    for n in side.namelist():
        if n.endswith(('.rigbin','.isolation.ini','.difference.ini','.hd2phys','.hd2pose')) and n not in files:
            raise ValueError('IAS 数据缺少成员归属：'+n)
    equipment, rigs, members = {}, {}, []
    full = sorted(n for n in files if n.endswith('.rigbin') and 'requires' not in n)
    for arc,names in owned.items():
        for n in sorted(names):
            if n.endswith('.isolation.ini'):
                fields = dict(manifest(side,n))
                domain = domain_name(fields['domain'])
                selected = [fid(fields['archive']),f"{int(fields['equipment'],16):08x}"]
                if selected[0] != arc or equipment.setdefault(domain,selected) != selected:
                    raise ValueError('同一装备域有冲突的隔离路由：'+n)
    if not full or not equipment:
        raise ValueError('需要完整 rigbin 与 .isolation.ini，请使用匹配模型版本的合并 IAS 成品包。')
    covered = set()
    for n in sorted(full,key=lambda n:('.canonical.' in n,n)):
        tables = {}
        for uid, _, raw_rows in rig_files[n].profiles:
            rows = [(r[0].split(b'\0')[0].decode(), r[3], r[4]) for r in raw_rows]
            tables[uid] = rows
            if rigs.setdefault(uid,rows) != rows:
                raise ValueError('同一部件有两份不同的骨表：'+hx(uid))
        if '.canonical.' not in n or (set(tables)-covered and n.replace('.canonical.','.consumers.') not in full):
            members.append(n)
            covered.update(tables)
    return meta,owned,equipment,rigs,members,rig_files

def _unit_hash_table(unit):
    transform = struct.unpack_from('<I', unit, 52)[0]
    count = struct.unpack_from('<I', unit, transform)[0]
    offset = transform + 16 + 132 * count
    return offset, struct.unpack_from(f'<{count}I', unit, offset)


def unit_hashes(unit):
    return _unit_hash_table(unit)[1]


def make_bones(unit, known, rows, uid, *, hashes=None):
    hashes = unit_hashes(unit) if hashes is None else hashes
    return _pack_bones(hashes, _bone_names(hashes, known, rows, uid))


def _bone_names(hashes, known, rows, uid):
    count = len(hashes)
    names = [known[h] if h in known else f'#ID[{h:08x}]' for h in hashes]
    for name, slot, _ in rows:
        if not 0 <= slot < count or hashes[slot] != compute_bone_name_hash(name):
            raise ValueError(f'模型和 IAS 骨架不匹配：{hx(uid)} / {name} / 槽位 {slot}')
        # A different Unit may use a text label for the same numeric ID.
        names[slot] = name
    return names


def _pack_bones(hashes, names):
    count = len(hashes)
    return (struct.pack('<II6f',count,6,.25,.15,.07,.04,.02,.01)
            +struct.pack(f'<{count}I',*hashes)
            +struct.pack('<6I',*([count]*6))+b''.join(name.encode() + b'\0' for name in names))


def _numeric_aliases(ids, reserved):
    # Unit.node hashes every string, including decimal strings that the SDK reads as IDs.
    aliases = {}
    for bone_id in sorted(ids):
        stem = f'n_{bone_id:08x}'
        name, suffix = stem, 0
        while (key := hash32(name.encode())) in reserved:
            suffix += 1
            name = f'{stem}_{suffix}'
        reserved.add(key)
        aliases[bone_id] = name, key
    return aliases


def _remap_numeric_bones(records, definitions, bone_names):
    """Rename only private slots queried by the solver, after all authored rig checks."""
    references = defaultdict(list)
    ids = set()
    for key, definition in definitions.items():
        for field, column in (('guards', 1), ('localBones', 5)):
            for row in definition[field]:
                if row[column].isdecimal():
                    ids.add(int(row[column]))
                    references[key].append((row, column))
    if not ids:
        return

    reserved = {0}
    for key in definitions:
        reserved.update(unit_hashes(records[UNIT, int(key, 16)][0]))
    aliases = _numeric_aliases(ids, reserved)
    for key, rows in references.items():
        unit_key = UNIT, int(key, 16)
        body, stream, gpu = records[unit_key]
        offset, original = _unit_hash_table(body)
        names = bone_names[key]
        count = len(original)
        if len(names) != count:
            raise ValueError(f'部件 {key} 的 Unit 与 Bones 骨表长度不一致')
        # A driven node can occur in both lists. Validate before changing its slot.
        slots = {}
        for row, column in rows:
            slot = row[0] - 1
            bone_id = int(row[column])
            if not 0 <= slot < count or original[slot] != bone_id or names[slot] != row[column]:
                raise ValueError(f'部件 {key} 的数字骨 {bone_id} 与槽位 {slot} 不匹配')
            if slots.setdefault(bone_id, slot) != slot:
                raise ValueError(f'部件 {key} 的数字骨 {bone_id} 引用了多个槽位')
            row[column] = aliases[bone_id][0]
        hashes = list(original)
        for bone_id, slot in slots.items():
            names[slot], hashes[slot] = aliases[bone_id]

        # A preview host may still reference body. Only replace the private Unit.
        unit = bytearray(body)
        struct.pack_into(f'<{count}I', unit, offset, *hashes)
        bones_key = BONES, struct.unpack_from('<Q', body, 8)[0]
        records[unit_key] = unit, stream, gpu
        records[bones_key] = _pack_bones(hashes, names), b'', b''


def write_profiles(assets):
    _remap_numeric_bones(assets.records, assets.definitions, assets.bone_names)
    for path, source in profile_modules(assets.definitions):
        data = source.encode()
        put(assets.records, (LUA, hash64(path.encode())), (struct.pack('<2I', len(data), 2) + data, b'', b''))


def make_binding(side, files, rigs, uid, private):
    key = hx(uid)
    bones = {r[0] for r in rigs[uid]}
    binding = dict(unit=private,rig_unit=key)
    for ext in ('hd2phys','hd2pose'):
        names = [n for n in files if n.endswith('.'+key+'.'+ext)]
        if not names:
            names = [n for n in files if n.endswith('.canonical.'+ext)]
        if len(names)>1:
            raise ValueError(f'{key} 有多个候选 {ext}：{sorted(names)}')
        if names:
            data = side.read(names[0])
            if ext=='hd2phys' and any(j['bone'] in bones for j in parse_phys(data)['joints'] if j['local_index']>0):
                binding['physics'] = names[0]
            if ext=='hd2pose' and bones.intersection(pose_rules(data,rigs)):
                binding['pose'] = names[0]
    return binding if len(binding)>2 else None

def pairs(data):
    if len(data)<16 or (len(data)-16)%16:
        raise ValueError('装备依赖表长度错误。')
    return struct.iter_unpack('<QQ',data[16:])

@dataclass
class PairedResources:
    records: dict
    definitions: dict
    bone_names: dict
    private: dict
    static: list
    routes: dict
    domains: dict
    materials: MaterialPatches
    layout: dict
    picture: tuple | None
    preview: str | None
    version: str
    morph: dict | None
    morph_warnings: list


def collect_resources(model, side, stock, index, loaded, entry, *, export_armory_preview):
    """Resolve authored resources and compile the loadable equipment packages in memory."""
    meta, owned, equipment, rigs, _, _ = loaded
    programs = {}
    sources = {}
    morph_warnings = []
    if any(name.endswith('.hd2morph') for names in owned.values() for name in names):
        from .sdk_morph import read_programs, compile_programs
        programs = read_programs(side, meta, morph_warnings.append)
    known = {int(k):v for k,v in json.loads(stock.read('bones.json')).items()}
    for rows in rigs.values():
        for bone,_,_ in rows:
            known[compute_bone_name_hash(bone)] = bone
    arcs = {arc for arc,key in equipment.values()}
    groups = model.groups()
    missing = arcs-set(groups)
    if missing:
        raise ValueError('模型包与 IAS 目标装备不匹配，缺少归档：'+', '.join(sorted(missing)))
    if arcs-set(index):
        raise ValueError('游戏原始装备归档缺少目标：'+', '.join(sorted(arcs-set(index))))
    message('正在读取所选模型 Patch…')
    records = {}
    packages = defaultdict(list)
    ids,static,bindings = {},[],{}
    bone_names = {}
    deps = defaultdict(set)
    common = set()
    layers = MaterialPatches(read_group)
    for arc,stems in groups.items():
        for group in model.resource_groups(stems,arc in arcs,layers.read_group):
            for (kind,uid),parts in group.items():
                if kind==PACKAGE and hx(uid) in arcs:
                    packages[hx(uid)].append(parts[0])
                    continue
                if kind!=UNIT or arc not in arcs:
                    if kind==UNIT and arc!=MAIN:
                        raise ValueError('IAS 与模型包包含不同装备，额外模型归档：'+arc)
                    layers.put(records,(kind,uid),parts,put)
                    if arc in arcs:
                        deps[arc].add((kind,uid))
                    else:
                        common.add((kind,uid))
                    continue
                private,bid = [hash64(f'{entry}/{hx(k)}/{hx(uid)}'.encode()) for k in (UNIT,BONES)]
                if parts[1]:
                    raise ValueError('该装备 unit 使用流式网格，RC3.7 预览构建器暂不支持：'+hx(uid))
                # HD2Morph1 identifies the serialized Unit before its BonesRef is remapped.
                if programs and (arc, hx(uid)) in programs:
                    sources[arc, hx(uid)] = parts
                rows = rigs.get(uid,[])
                if not rows and has_art(parts[0]):
                    raise ValueError('可见模型缺少匹配的完整 rigbin：'+hx(uid))
                hashes = unit_hashes(parts[0])
                stock.complete_bone_names(known, hashes, [arc])
                names = _bone_names(hashes, known, rows, uid)
                bone = _pack_bones(hashes, names)
                local = bytearray(parts[0])
                struct.pack_into('<Q',local,8,bid)
                put(records,(BONES,bid),(bone,b'',b''))
                put(records,(UNIT,private),(local,parts[1],parts[2]))
                ids[hx(uid)] = hx(private)
                deps[arc].update(((UNIT,private),(BONES,bid)))
                if not rows:
                    static.append(hx(private))
                else:
                    binding = make_binding(side,owned[arc],rigs,uid,hx(private))
                    if binding:
                        if bindings.setdefault(private,binding)!=binding:
                            raise ValueError('部件的物理配置发生冲突：'+hx(uid))
                        bone_names[hx(private)] = names
                        deps[arc].add((LUA,hash64((PREFIX+hx(private)).encode())))
    plan = layers.plan(model, arcs, reserve_hosts=export_armory_preview)
    message('正在编译骨架、物理链和姿态规则…')
    defs = {}
    if bindings:
        defs = compile_models(side, bindings.values(), lambda item: records[UNIT, int(item['unit'], 16)][0], rigs)
    try:
        routes,domains,refs = appearance(side,ids,equipment)
    except KeyError as exc:
        raise ValueError('IAS 路由在模型中找不到对应部件：'+str(exc)) from exc
    if refs-set(ids):
        raise ValueError('差分配置引用缺失部件：'+str(refs-set(ids)))
    morph = None
    if programs:
        morph = compile_programs(programs, sources, entry, ids, records, domains, routes, deps, morph_warnings.append,
                                 material_lookup=getattr(model, 'morph_material', None))
        programs.clear()
        sources.clear()
    for warning in morph_warnings:
        message(warning)
    if morph:
        message(f"形态键 HD2Morph1：{len(morph['profiles'])} 个显示部件，{len(morph['channels'])} 个通道。")
    picture = cover(side)
    preview = None
    if picture:
        uid = hash64((entry+'/preview').encode())
        key = (hash64(b'texture'),uid)
        if key in records:
            raise ValueError('模型已占用生成封面的保留贴图 ID：'+hx(uid))
        put(records,key,(picture[1],b'',picture[2]))
        common.add(key)
        preview = hx(uid)
    for arc in arcs:
        original = stock.read(index[arc]['package'])
        deps[arc].update(pairs(original))
        deps[arc].update(common)
        deps[arc].add((LUA,hash64(entry.encode())))
        for pkg in packages[arc]:
            for kind,uid in pairs(pkg):
                deps[arc].add((kind,int(ids.get(hx(uid),hx(uid)),16) if kind==UNIT else uid))
        items = sorted(deps[arc])
        records[PACKAGE,int(arc,16)] = (original[:8]+struct.pack('<I',len(items))+original[12:16]
                                        +b''.join(struct.pack('<QQ',*p) for p in items),b'',b'')
    message(f'正在准备 Patch 归档（{len(ids)} 个模型部件，{len(defs)} 份物理与姿态配置）…')
    minimum = minimum_runtime(defs)
    for contract in stock.catalog['stock_contracts']:
        if contract['archive'] in arcs and contract.get('minimumRuntime'):
            minimum = max((minimum,contract['minimumRuntime']),key=lambda v:tuple(map(int,v.removeprefix('RC').split('.'))))
    return PairedResources(records, defs, bone_names, ids, static, routes, domains, layers, plan,
                           picture, preview, minimum, morph, morph_warnings)
