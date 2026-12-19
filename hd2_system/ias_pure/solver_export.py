"""Compile the selected SDK model and open IAS companion directly to a verified solver mod."""
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

from .allocate import allocate
from .archive_metadata import conversion_stamp, member_zipinfo, patch_title
from .compat_rigs import repair_units, unit_rigs
from .credits import read_credits
from .equipment_sockets import read_equipment_sockets
from .export_appearance import EXTS, MATERIAL_TYPES, PACKAGE, host_group, member_index, model_shapes, verify_group
from .fp_usage import masks
from .ias_retarget import compile_rigs
from .lifecycle import descriptor, physical_contracts
from .live_stock import open_stock
from .native_menu_host import weight_cache
from .patch_layout import MATERIAL, RENDER_CONFIG, pack_base, write_paired_metadata
from .pose_rest import read_rest
from .prepare import collect_resources, load_side, pairs, put, write_profiles
from .profile_common import LUA, UNIT, hash64
from .rc64_model import build_hosts, render_owner, target_sets


def _compile_skeleton(rig_files, members, private, active, donor, static, records):
    if not members:
        raise ValueError('需要完整的作者 rigbin。')
    shared = {}
    repair_units(rig_files, members, private, active, records, UNIT, shared)
    try:
        rig = compile_rigs(rig_files, members, private, active, donor, static, shared)
        sources = {key for key, target in private.items() if target in active}
        rig['pose_rest'] = read_rest(rig_files, members, sources, shared)
    except (AssertionError, ValueError):
        # Each fallback profile repeats the bind, slot and parent checks for that Unit.
        rig = unit_rigs(rig_files, members, private, active, donor, static, shared)
    return rig


def _preview_hosts(namespace, model, routes, archives, stock, donor):
    def original(arc, key):
        try:
            main, gpu = stock.preview_units(arc)[key]
        except KeyError as error:
            raise ValueError(f'游戏原始归档 {arc} 缺少预览部件 {key}') from error
        return stock.read(main), stock.read(gpu)

    def verify_shared(key, owners, arc):
        current = original(arc, key)
        for other in sorted(owners - {arc}):
            try:
                if original(other, key) != current:
                    return False
            except (FileNotFoundError, ValueError, struct.error):
                # A missing or invalid peer cannot certify this shared host.
                return False
        return True

    physical = dict(stock.catalog, stock_contracts=list(physical_contracts(stock.catalog)))
    try:
        return build_hosts(namespace, model, routes, archives, physical, original, donor)
    except (ValueError, AssertionError):
        return allocate(namespace, model, routes, archives, physical, original, donor, verify_shared)


def compile_owner(rig_files, members, private, static, records, selections, routes, domains, stock, *,
                  name, model_id, entry, namespace, version, author, preview, export_armory_preview,
                  morph=None, equipment_sockets=None):
    """Compile a descriptor and native hosts against the same private Units used by the packages."""
    archives = {domain: arc for domain, (arc, _) in selections.items()}
    catalog = stock.catalog
    contracts = {contract['archive']: contract for contract in catalog['stock_contracts']}
    equipment = {}
    for domain, (arc, key) in selections.items():
        row = equipment[domain] = dict(archive=arc, equipment=key)
        if 'solverArchive' in contracts[arc]:
            row.update(archive=contracts[arc]['solverArchive'], sourceArchive=arc)
    model = dict(id=model_id, name=name, domains=domains, equipment=equipment,
                 shapes=model_shapes(catalog, selections, routes))
    if author and author != 'IAS 成品转换':
        model['author'] = author
    if preview:
        model['preview_texture'] = preview
    if morph:
        model['morph'] = morph

    def donor(key):
        body, stream, gpu = records[UNIT, int(key, 16)]
        if stream:
            raise ValueError(f'不支持流式预览网格：{key}')
        return body, gpu

    variants = target_sets(model, routes)
    active = set().union(*variants.values())
    rig = _compile_skeleton(rig_files, members, private, active, donor, static, records)
    rest = rig.get('pose_rest')
    with weight_cache():
        if export_armory_preview:
            hosts, native = _preview_hosts(namespace, model, routes, archives, stock, donor)
        else:
            hosts, native = {}, {'hosts': {}, 'owner': {}}
        fp_masks = masks(rig['profiles'], donor, records) if rest is not None else {}
    script = render_owner(entry=entry, author=author, version=version, model=model, routes=routes,
                          operations=rig['operations'], profiles=rig['profiles'], native_menu=native,
                          gait=rig.get('gait'), author_grips=rig.get('author_grips'),
                          pose_rest=rest, unit_pose=rig.get('unit_pose'),
                          fp_masks=fp_masks, equipment_sockets=equipment_sockets).encode()
    script = descriptor(script, name, author, version)
    owner = (LUA, hash64(entry.encode()))
    for domain, arc in archives.items():
        required = {owner}
        for key, targets in variants.items():
            if routes[key][1] == domain:
                required.update((UNIT, int(target, 16)) for target in targets)
                if morph:
                    for target in targets:
                        profile = morph['profiles'].get(target, {})
                        for material in profile.get('materials', ()):
                            resource = (MATERIAL, int(material, 16))
                            if resource not in records:
                                raise ValueError(f'{arc} 缺少部件 {target} 的形态材质 {material}')
                            required.add(resource)
        if preview:
            cover_key = (hash64(b'texture'), int(preview, 16))
            if cover_key not in records or not records[cover_key][2]:
                raise ValueError(f'模型封面缺少游戏纹理：{arc}')
            required.add(cover_key)
        missing = required.difference(pairs(records[PACKAGE, int(arc, 16)][0]))
        if missing:
            raise ValueError(f'装备 {arc} 的 Package 缺少模型依赖：{sorted(missing)}')
    for key, (body, _, _) in records.items():
        if key[0] == LUA and key != owner and bytes(body[8:160]).startswith(b'-- HD2-Addon:'):
            raise ValueError('模型包含多个 Addon 入口。')
    return owner, script, hosts


def _write_verified(target, model, assets, hosts, owner, script, ident, title, author, credits):
    layout = assets.layout
    stem = layout['core_stem']
    stamp = conversion_stamp()
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.hd2-solver-', dir=target.parent) as directory:
        candidate = Path(directory) / 'result.zip'
        with ZipFile(candidate, 'x', ZIP_DEFLATED, compresslevel=3) as out:
            core, materials = assets.materials.write(out, model, assets.records, pack_base, layout, stamp=stamp)
            expected_art = {(hash64(b'texture'), int(assets.preview, 16))} if assets.preview else set()
            if assets.morph:
                expected_art.update((MATERIAL, int(mid, 16)) for profile in assets.morph['profiles'].values()
                                    for mid in profile['materials'])
            if {key for key in core if key[0] in MATERIAL_TYPES} != expected_art:
                raise ValueError('独立模型主补丁包含意外的材质或贴图。')
            for ext, data in zip(EXTS, pack_base(core), strict=True):
                out.writestr(member_zipinfo(stem + ext, stamp, out), data)
            del data
            # All authored groups other than material groups are either empty or standalone render_config.
            checks = dict.fromkeys(layout['source_members'], {RENDER_CONFIG})
            checks.update(dict.fromkeys(materials, MATERIAL_TYPES))
            for arc, units in hosts.items():
                destination = layout['host_stems'][arc]
                for ext, data in zip(EXTS, host_group(destination, units), strict=True):
                    out.writestr(member_zipinfo(destination + ext, stamp, out), data)
                del data
                checks[destination] = {UNIT}
            thumbnail = assets.picture[0] if assets.picture else None
            write_paired_metadata(out, layout, ident, title, thumbnail, stamp=stamp,
                                  author=author, credits=credits)
        with ZipFile(candidate) as result:
            members = member_index(result)
            corrupt = result.testzip()
            if corrupt is not None:
                raise ValueError(f'成品 ZIP 成员 CRC 校验失败：{corrupt}')
            verify_group(result, stem, scripts={owner: script}, members=members)
            for path, kinds in checks.items():
                verify_group(result, path, kinds=kinds, members=members)
        # Publish without overwriting a concurrent export after verification.
        if os.name == 'nt':
            candidate.rename(target)
        else:
            os.link(candidate, target)


def export_paired(model, side, side_path, target, *, game_data=None, export_armory_preview=False, morph_report=None):
    """Export using the caller's open model/companion. Return the newly published ZIP path."""
    target = Path(target)
    if target.suffix.lower() != '.zip':
        raise ValueError('纯 Patch 输出文件名需要以 .zip 结尾。')
    if target.exists():
        raise FileExistsError(target)
    loaded = load_side(side)
    meta, _, equipment, _, members, rig_files = loaded
    credits = read_credits(side, meta)
    author = ' / '.join(dict.fromkeys(row['name'] for row in credits))
    source_stem = Path(getattr(model, 'path', None) or side_path).stem
    name = meta.get('name') or source_stem
    identity = getattr(model, 'selected_identity', str)(meta['id'])
    ident = uuid.uuid5(uuid.NAMESPACE_URL, 'hd2/ias/' + identity)
    model_id = 'ias_' + ident.hex
    namespace = 'ias_port/' + model_id
    entry = 'mods/' + namespace
    with open_stock(game_data, equipment) as stock:
        assets = collect_resources(model, side, stock, stock.index, loaded, entry,
                                   export_armory_preview=export_armory_preview)
        body = equipment.get('body')
        sockets = read_equipment_sockets(side, assets.private, body[0] if body else None)
        owner, script, hosts = compile_owner(rig_files, members, assets.private, assets.static, assets.records,
                                             equipment, assets.routes, assets.domains, stock,
                                             name=name, model_id=model_id, entry=entry, namespace=namespace,
                                             version=assets.version, author=author, preview=assets.preview,
                                             export_armory_preview=export_armory_preview, morph=assets.morph,
                                             equipment_sockets=sockets)
    # Morph compilation, retarget validation and armory hosts use the authored bone IDs.
    write_profiles(assets)
    put(assets.records, owner, (struct.pack('<II', len(script), 2) + script, b'', b''))
    _write_verified(target, model, assets, hosts, owner, script, ident, patch_title(name, source_stem), author, credits)
    if morph_report and (assets.morph or assets.morph_warnings):
        morph_report(assets.morph, assets.morph_warnings)
    return target
