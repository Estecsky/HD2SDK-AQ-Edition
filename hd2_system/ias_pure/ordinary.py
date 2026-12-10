"""Convert ordinary armor Unit replacements to model-owned F4 entries."""
from collections import defaultdict
import hashlib
import json
import struct
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np
from .archive_metadata import conversion_stamp, member_zipinfo, patch_title
from .export_appearance import EXTS, MATERIAL_TYPES, PACKAGE, member_index, verify_group
from .patch_layout import MaterialPatches, member_path, pack_base, read_group
from .profile_common import LUA, STEM, UNIT, hash64, quaternion
from .rc64_model import render_owner
from .lifecycle import descriptor, physical_contracts

from .live_stock import load_catalog, open_stock
from .prepare import put, hx, pairs, make_bones, message, unit_hashes


TEXTURE = hash64(b'texture')
MATERIAL = hash64(b'material')
BONES = hash64(b'bones')


def alternate_shape_units(recipes):
    """Pair a slot only when it has one unambiguous Unit per body shape."""
    slots = defaultdict(lambda: defaultdict(set))
    for recipe in recipes:
        for part in recipe['parts']:
            slots[recipe['key'], recipe['domain'], part['cell']][recipe['shape']].add(part['resource'])
    result = defaultdict(set)
    for (equip, domain, _), shapes in slots.items():
        if len(shapes) > 1 and all(len(ids) == 1 for ids in shapes.values()):
            keys = set.union(*shapes.values())
            for key in keys:
                result[equip, domain, key].update(keys - {key})
    return result


def identify(catalog, units, locations):
    contracts = list(physical_contracts(catalog))
    owners = defaultdict(set)
    for contract in contracts:
        for recipe in contract['recipes']:
            for part in recipe['parts']:
                owners[part['resource']].add(contract['archive'])
    labels = {row['id']: row['display_name'] for row in catalog['stock_descriptions']}
    families = {c['archive']:c.get('solverArchive', c['archive']) for c in catalog['stock_contracts']}
    outfits = {}
    for contract in contracts:
        arc = contract['archive']
        # A common boot patch is already handled by the logical equipment.
        # Route a variant separately only if the input names its physical archive.
        if contract.get('solverArchive') and not any(arc in group for group in locations.values()):
            continue
        alternatives = None
        for recipe in contract['recipes']:
            domain = 'head' if recipe['domain'] == 'helmet' else 'body'
            parts = {p['resource']: p['cell'] for p in recipe['parts']}
            if len(parts) != len(recipe['parts']) or not parts:
                continue
            hit = [key for key in parts if key in units and
                   (arc in locations[key] or STEM.split('.')[0] in locations[key])]
            if not hit:
                continue
            partial = len(hit) != len(parts)
            if partial and not any(arc in locations[k] or owners[k] == {arc} for k in hit):
                continue
            # A cell may comprise several meshes. Replace it only as a whole.
            cells = {parts[k] for k in hit} - {parts[k] for k in parts.keys() - set(hit)}
            hit = [k for k in hit if parts[k] in cells]
            if not hit:
                continue
            key = (arc, recipe['key'], domain)
            if alternatives is None:
                alternatives = alternate_shape_units(contract['recipes'])
            outfit = outfits.setdefault(key, dict(label=labels[contract['id']], shapes={}, slots={}, family=families[arc], alternatives={}))
            for part in hit:
                outfit['alternatives'][part] = alternatives.get((recipe['key'], recipe['domain'], part), ())
            shape = str(recipe['shape'])
            if outfit['shapes'].setdefault(shape, hit) != hit:
                raise ValueError('同一护甲体型有多套部件，请分开转换。')
            if partial:
                outfit['slots'][shape] = sorted(cells)
    return outfits


def skeleton(body):
    offset, = struct.unpack_from('<I', body, 52)
    count, = struct.unpack_from('<I', body, offset)
    start = offset + 16
    hashes = struct.unpack_from(f'<{count}I', body, start + 132*count)
    worlds = np.frombuffer(body, '<f4', count*16, start + 64*count).reshape(count,4,4)
    parents = struct.iter_unpack('<HH', body[start+128*count:start+132*count])
    return hashes, worlds, [parent for _,parent in parents]


def stock_frames(original, known):
    old_hashes, old_worlds, old_parents = skeleton(original)
    source = {}
    for i,h in enumerate(old_hashes):
        cur = i
        visited = set()
        while cur not in visited and 0 <= cur < len(old_hashes):
            if known.get(old_hashes[cur]) == 'root':
                if h in known:
                    source[h] = old_worlds[i].T.astype(float)
                break
            visited.add(cur)
            cur = old_parents[cur]
    return source


def matched_reference(authored, source, alternatives, known):
    # Culling helpers describe a mesh's bounds, not its skeletal bind pose.
    joints = [h for h in source.keys() & authored.keys() if not known[h].endswith('_culling')]

    def matches(frames):
        return all(h in frames and np.allclose(frames[h], authored[h], atol=2e-5, rtol=0) for h in joints)

    if joints and not matches(source):
        for candidate in alternatives:
            if matches(candidate):
                return {h: candidate.get(h, frame) for h, frame in source.items()}
    return source


def profile(body, source, known, operations, operation_ids, alternatives):
    hashes, worlds, parents = skeleton(body)
    authored = dict(zip(hashes, worlds.transpose(0, 2, 1)))
    source = matched_reference(authored, source, alternatives, known)
    basis = {}
    for i,h in enumerate(hashes):
        if h in source:
            if h in basis:
                raise ValueError('模型含重名的标准骨骼，需要配套 IAS 骨骼包：'+known[h])
            basis[h] = np.linalg.solve(source[h], worlds[i].T)
    rows = []
    for i,h in enumerate(hashes):
        if h not in basis:
            continue
        parent = hashes[parents[i]] if parents[i] < len(hashes) else None
        if known[h] in ('root','boss') or parent not in basis:
            rows.append([i+1, known[h], 0, basis[h].T[:,:3].flatten().tolist()])
        else:
            op = [known[parent], quaternion(basis[parent][:3,:3].T), quaternion(basis[h][:3,:3])]
            sig = (known[h], json.dumps(op))
            if sig not in operation_ids:
                operations.append(op)
                operation_ids[sig] = len(operations)
            rows.append([i+1, known[h], operation_ids[sig]])
    if not rows:
        raise ValueError('无法从原装备匹配模型骨骼，请选择配套 IAS 骨骼包。')
    return rows


def build_model(archive, game_data, output):
    catalog = load_catalog()
    layers = MaterialPatches(lambda model, stem: read_group(model, stem, ordinary_stream_compat=True))
    records, units, packages = {}, {}, {}
    locations = defaultdict(set)
    for arc, stems in archive.groups().items():
        for stem in sorted(stems):
            for (kind,uid), data in layers.read_group(archive,stem).items():
                if kind in (UNIT,PACKAGE):
                    table = units if kind == UNIT else packages
                    if table.setdefault(uid,data) != data:
                        raise ValueError('模型包含相互冲突的资源或多套互斥选项：'+hx(uid))
                    if kind == UNIT:
                        locations[hx(uid)].add(arc)
                elif kind in (MATERIAL,TEXTURE,BONES):
                    layers.put(records,(kind,uid),data,put)
                else:
                    raise ValueError('这个包包含护甲外观以外的资源，请选择单独的护甲模型包。')
    outfits = identify(catalog, {hx(uid) for uid in units}, locations)
    if not outfits:
        if units:
            raise ValueError('模型部件未能对应到已知护甲槽位。使用私有部件编号的模型请选择配套 IAS 骨骼包。')
        raise ValueError('此包没有护甲模型。单独的贴图或材质补丁不能生成可选的 F4 外观。')
    equipment = {(arc, key): (arc, key) for arc, key, _domain in outfits}
    with open_stock(game_data, equipment) as stock:
        _write_model(archive, stock, output, records, units, packages, outfits, layers)


def _write_model(archive, stock, output, records, units, packages, outfits, layers):
    catalog = stock.catalog
    index = stock.index
    known = {int(k): v for k, v in json.loads(stock.read('bones.json')).items()}
    selected = defaultdict(set)
    for (arc, _, _), outfit in outfits.items():
        for keys in outfit['shapes'].values():
            for key in keys:
                selected[key].add(arc)
    message(f'已识别 {len(outfits)} 组身体或头盔，共 {len(selected)} 个替换部件。')
    if len(selected) < len(units):
        message(f'另有 {len(units)-len(selected)} 个部件未匹配护甲槽位，不加入 F4。')
    arcs = {arc for arc, _, _ in outfits}
    plan = layers.plan(archive, arcs)
    meta = archive.metadata
    basename = archive.path.stem
    if archive.path.is_dir() and basename in ('人物','模型','Model','model'):
        basename = archive.path.parent.name
    name = meta.get('Name') or basename
    author = meta.get('Author') or ''
    # The installed identity is the same for a loose directory and a ZIP of its contents.
    identity = meta.get('Guid')
    if not identity:
        digest = hashlib.sha256()
        for table in (records, units, packages):
            for key, parts in sorted(table.items()):
                digest.update(str(key).encode('ascii'))
                for part in parts:
                    digest.update(struct.pack('<Q', len(part)))
                    digest.update(part)
        identity = digest.hexdigest()
    guid = uuid.uuid5(uuid.NAMESPACE_URL,'hd2/ordinary/'+str(identity))
    namespace = 'mods/ias_port/ordinary_'+guid.hex
    private = {}
    supplied = set(records)
    dependencies = defaultdict(set)
    for key in sorted(selected):
        uid = int(key,16)
        alias = hash64((namespace+'/unit/'+key).encode())
        bid = hash64((namespace+'/bones/'+key).encode())
        main,stream,gpu = units[uid]
        stock.complete_bone_names(known, unit_hashes(main), selected[key])
        local = bytearray(main)
        original_bones, = struct.unpack_from('<Q',local,8)
        if (BONES,original_bones) in supplied:
            bid = original_bones
        else:
            struct.pack_into('<Q',local,8,bid)
            put(records,(BONES,bid),(make_bones(main,known,[],uid),b'',b''))
        put(records,(UNIT,alias),(local,stream,gpu))
        private[key] = hx(alias)
        for arc in selected[key]:
            dependencies[arc].update(((UNIT,alias),(BONES,bid)))
    minimum = {c['archive']: c['minimumRuntime'] for c in catalog['stock_contracts'] if c.get('minimumRuntime')}
    def required_version(archives):
        return max((minimum.get(a, 'RC3.7.15') for a in archives),
                   key=lambda version: tuple(map(int,version[2:].split('.'))))
    scripts = {}
    by_label = defaultdict(list)
    for key,outfit in sorted(outfits.items()):
        label = outfit['label'].removesuffix('头盔').strip()
        by_label[label].append((key,outfit))
    looks = []
    reference_cache = {}

    def reference(arc, key):
        if key not in index[arc]['units']:
            raise ValueError(f'当前游戏装备索引缺少原始绑定部件：{arc}/{key}')
        resource = index[arc]['units'][key][0]
        if resource not in reference_cache:
            original = stock.read(resource)
            stock.complete_bone_names(known, unit_hashes(original), [arc])
            reference_cache[resource] = stock_frames(original, known)
        return reference_cache[resource]

    for label,parts in by_label.items():
        domains = {key[2] for key,_ in parts}
        if len(domains) == len(parts):
            looks.append((label,parts))
        else:
            # A shared display name cannot pair a helmet with a particular body variant.
            for key,outfit in parts:
                _,equip,domain = key
                part = '头盔' if domain == 'head' else '身体'
                looks.append((f'{label} · {part} {equip}',[(key,outfit)]))
    for label,parts in looks:
        operations, op_ids, profiles, routes = [], {}, {}, {}
        look_id = '_'.join(domain+'_'+equip for (arc,equip,domain),_ in parts)
        title = name if len(looks)==1 else name+' · '+label
        model = dict(id='ordinary_'+guid.hex+'_'+look_id,name=title,domains={},shapes={},
                     equipment={},ordinaryReplacement=True,replacementCells={})
        if author:
            model['author'] = author
        for (arc,equip,domain),outfit in parts:
            model['domains'][domain] = []
            model['shapes'][domain] = outfit['shapes']
            model['equipment'][domain] = dict(archive=outfit['family'],equipment=equip,sourceArchive=arc)
            model['replacementCells'][domain] = outfit['slots']
            for k in sorted({k for shape in outfit['shapes'].values() for k in shape}):
                alternatives = (reference(arc, alt) for alt in sorted(outfit['alternatives'][k]) if alt in index[arc]['units'])
                profiles[private[k]] = profile(units[int(k,16)][0], reference(arc,k), known, operations, op_ids, alternatives)
                routes[k] = [private[k],domain]
        # The loader discovers owners by this entry; private resource IDs stay stable.
        entry = 'mods/ias_port/ias_'+uuid.uuid5(guid,look_id).hex
        version = required_version(a for (a,_,_),_ in parts)
        script = render_owner(entry=entry,author=author,version=version,model=model,routes=routes,
                              operations=operations,profiles=profiles,native_menu={'hosts':{},'owner':{}}).encode()
        script = descriptor(script,title,author,version)
        rid = (LUA, hash64(entry.encode()))
        put(records,rid,(struct.pack('<II',len(script),2)+script,b'',b''))
        scripts[rid] = script
        for (arc,_,_),_ in parts:
            dependencies[arc].add(rid)
    for arc in sorted(arcs):
        pkg = stock.read(index[arc]['package'])
        deps = set(pairs(pkg)) | supplied | dependencies[arc]
        if int(arc,16) in packages:
            for kind,uid in pairs(packages[int(arc,16)][0]):
                if kind == UNIT and hx(uid) in private:
                    uid = int(private[hx(uid)],16)
                deps.add((kind,uid))
        data = pkg[:8]+struct.pack('<I',len(deps))+pkg[12:16]+b''.join(struct.pack('<QQ',*p) for p in sorted(deps))
        put(records,(PACKAGE,int(arc,16)),(data,b'',b''))
    manifest = dict(Version=1,Guid=str(guid),Name=patch_title(name),Author=author,
                    Options=[dict(Name='启用',Include=['Addon'])])
    if arcs.intersection(minimum):
        manifest['Description'] = f'请配合 IAS 2.0 解算前置 {required_version(arcs)} 或更新版本使用。'
    stem = plan['core_stem']
    stamp = conversion_stamp()
    with ZipFile(output,'x',ZIP_DEFLATED,compresslevel=3) as z:
        z.writestr(member_zipinfo('manifest.json',stamp,z),json.dumps(manifest,ensure_ascii=False).encode())
        main_records, material_stems = layers.write(z,archive,records,pack_base,plan,stamp=stamp)
        for ext,blob in zip(EXTS,pack_base(main_records)):
            z.writestr(member_zipinfo(member_path(plan,stem,ext),stamp,z),blob)
    with ZipFile(output) as z:
        members = member_index(z)
        if z.testzip():
            raise ValueError('成品 ZIP 校验失败。')
        for material_stem in material_stems:
            verify_group(z,material_stem,kinds=MATERIAL_TYPES,members=members,ordinary_stream_compat=True)
        verify_group(z, stem, members=members, scripts=scripts)
    message('普通替换 Mod 转换完成：'+str(output))

