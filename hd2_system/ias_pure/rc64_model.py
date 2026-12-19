"""Author a declarative IAS model addon and its native equipment Units.

Read binary inputs through project-supplied callbacks. No game, deployment or project paths are used here.
"""
from pathlib import Path
import re
from .equipment_sockets import bind_equipment_sockets
from .native_menu_host import Host, extend_stock_rig, has_art
from .profile_common import literal

ID = re.compile(r"[0-9a-f]{16}")
TOKEN = re.compile(r"@@([A-Za-z_][A-Za-z0-9_]*)@@")
STABLE = re.compile(r"[A-Za-z0-9_.-]+")
TEMPLATE = Path(__file__).with_name("model_descriptor.lua.in")


def target_sets(model, routes):
    variants = {}
    for key, (default, domain) in routes.items():
        if not ID.fullmatch(key) or not ID.fullmatch(default) or domain not in ('head', 'body'):
            raise ValueError(f'invalid route {key}: {default}, {domain}')
        variants[key] = {default}
    part_ids = set()
    for domain, parts in model['domains'].items():
        owners = {}
        for part in parts:
            ident = part['id']
            if not STABLE.fullmatch(ident) or ident in part_ids:
                raise ValueError(f'part ID collision or invalid setting key: {ident}')
            part_ids.add(ident)
            options = [opt['id'] for opt in part['options']]
            if part['default'] not in options or len(set(options)) != len(options) or not all(STABLE.fullmatch(i) for i in options):
                raise ValueError(f'option IDs or default in {ident}')
            for opt in part['options']:
                for key, target in opt['routes'].items():
                    if key not in routes or routes[key][1] != domain or not ID.fullmatch(target):
                        raise ValueError(f'option route {key}: {target}')
                    if owners.setdefault(key, ident) != ident:
                        raise ValueError(f'combine overlapping free-part routes explicitly: {key}')
                    variants[key].add(target)
    return variants


def build_hosts(namespace, model, routes, archives, catalog, read_stock, read_private):
    """Return ({archive: {stock_id: (main, gpu)}}, nativeMenu). IDs are 16 lowercase hex digits.

    read_stock(archive, stock_id), read_private(target_id) both return (unit_main, unit_gpu).
    Pass all stock_contracts, including foreign armors, to verify a host is equipment-exclusive.
    """
    if not re.fullmatch(r'[a-z0-9_-]+(?:/[a-z0-9_-]+)+',namespace):
        raise ValueError('use an author/model namespace')
    owners = {}
    for contract in catalog['stock_contracts']:
        for recipe in contract['recipes']:
            for part in recipe['parts']:
                owners.setdefault(part['resource'], set()).add(contract['archive'])
    variants = target_sets(model, routes)
    output, native = {}, {'hosts': {}, 'owner': {}}
    for domain, archive in archives.items():
        if not ID.fullmatch(archive) or domain not in ('body','head'):
            raise ValueError(f'invalid domain or archive: {domain}, {archive}')
        shapes = model['shapes'][domain]
        memberships = {}
        for shape, keys in shapes.items():
            for key in keys:
                if routes[key][1] != domain or archive not in owners.get(key,set()):
                    raise ValueError(f'equipment/route mismatch: {domain}/{shape}/{key}')
                memberships.setdefault(key, set()).add(shape)
        # A host and the art it carries must appear in exactly the same set of supported body shapes.
        for presence in sorted({tuple(sorted(shapes)) for shapes in memberships.values()}):
            group = sorted(k for k, v in memberships.items() if tuple(sorted(v)) == presence)
            used = [k for k in group if any(has_art(read_private(t)[0]) for t in variants[k])]
            available = {k for k in group if owners[k] == {archive}}
            if len(available) < len(used):
                raise ValueError(f'{domain}/{presence}: {len(used)} pieces need art, {len(available)} exclusive hosts. Rework host allocation for this equipment.')
            assignment = {k:k for k in used if k in available}
            free = iter(sorted(available - set(assignment)))
            for k in used:
                if k not in assignment:
                    assignment[k] = next(free)
            for key, host_id in assignment.items():
                if host_id in native['hosts']:
                    raise ValueError(f'host already in use: {host_id}')
                host = Host(namespace, host_id, *read_stock(archive,host_id))
                for target in sorted(variants[key]):
                    if target in native['owner']:
                        raise ValueError(f'shared donor {target} needs explicit per-route ownership')
                    host.append(target, *read_private(target))
                    native['owner'][target] = host_id
                unit, gpu, info = host.finish()
                unit = extend_stock_rig(namespace, host_id, unit, info)
                native['hosts'][host_id] = info
                output.setdefault(archive,{})[host_id] = (unit,gpu)
    if not native['hosts']:
        raise ValueError('no native preview geometry')
    return output, native


def render_owner(*, entry, author, version, model, routes, operations, profiles,
                 native_menu, gait=None, author_grips=None,
                 pose_rest=None, unit_pose=None, fp_masks=None, equipment_sockets=None):
    """Render the model's versioned descriptor. The solver owns the executable driver."""
    if not re.fullmatch(r'mods/(?:[a-z0-9_-]+/)+[a-z0-9_-]+',entry):
        raise ValueError('invalid addon path')
    if not STABLE.fullmatch(model['id']) or model['id'] in ('auto','stock'):
        raise ValueError('model.id must be a distinct, persistable registry key')
    variants = target_sets(model,routes)
    missing = set().union(*variants.values())-set(profiles)
    if missing:
        raise ValueError(f'missing retarget profiles for {sorted(missing)}')
    if gait and not {'hips','r_thigh','l_thigh','r_knee','l_knee','r_foot','l_foot'} <= set(gait):
        raise ValueError('incomplete authored gait rig')
    descriptor = dict(schema=1, rig='legacy' if pose_rest is None else 'pose164',
                      model=model, routes=routes, operations=operations, profiles=profiles,
                      nativeMenu=native_menu, GAIT_RIG=gait or {}, authorGrips=author_grips or {})
    if pose_rest is None:
        descriptor['nativeGrips'] = {}
    else:
        descriptor.update(poseRest=pose_rest, unitPose=unit_pose or {}, fpMasks=fp_masks or {})
    if equipment_sockets:
        descriptor['equipmentSockets'] = bind_equipment_sockets(equipment_sockets, variants, routes, profiles, model)
    descriptor.update(author=author, version=version)
    fields = {'entry': entry, 'descriptor': literal(descriptor)}
    return TOKEN.sub(lambda token: fields[token[1]], TEMPLATE.read_text('utf8'))
