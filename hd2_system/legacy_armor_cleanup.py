"""Native-ID point meshes for the legacy Patch workflow."""
from functools import lru_cache

from .independent_packaging import IndependentPackagingError, load_part_catalog
from .resource_isolation import load_binding_catalog
from .runtime_manifest import load_runtime_target_catalog

# Group membership from AQ_Toolkit/HD2_ArmorID/AQ_HellDivers2_ArmorID.py.
# Only the historical labels are retained. Every Unit comes from SDK catalogs.
REUSED_ARMOR_GROUPS = (
    ('DP-40', 'DP-11', 'TR-9', 'O-44'),
    ('CE-27', 'CW-9', 'I-92'), ('PH-9', 'PH-56'), ('FS-37', 'SC-15'),
    ('CM-09', 'AF-02'), ('CE-81', 'FS-34', 'IE-57', 'UF-50'),
    ('CE-74', 'B-08', 'FS-38'), ('CE-07', 'CM-21'), ('CW-22', 'CW-36'),
    ('EX-03', 'EX-16'), ('CM-10', 'EX-00', 'A-9', 'A-35'), ('AC-1', 'AC-2'),
    ('FS-55', 'AD-49', 'BP-77', 'GS-66', 'I-44'), ('B-27', 'CE-101'),
)
# Shared rig carrier, not an armor plate and not present in semantic part_slots.
BODY_CARRIER = 0x3C33CF10A26CBB3E


def build_catalog(parts, references, bindings):
    main_units = {int(value) for slot in ('Torso', 'Head') for value in parts['part_slots'][slot]}
    main_units.add(BODY_CARRIER)
    chest_units = {int(value) for value in parts['part_slots']['Torso_Armor']}
    rows = {}
    for code, item in parts['items'].items():
        for domain in ('BODY', 'HELMET'):
            slots = {slot: values for slot, values in item['slots'].items()
                     if (slot == 'Head') == (domain == 'HELMET')}
            if not slots:
                continue
            units = {int(row['unit_id']) for values in slots.values() for row in values}
            for archive, target in references['remote_reference_targets'].items():
                if target['armor_code'] != code or target['domain'] != domain:
                    continue
                units.update(int(value) for values in target.get('unclassified_parts', {}).values()
                             for value in values)
                binding = bindings['targets'].get(archive)
                if binding and binding['domain'] == domain:
                    units.update(int(value, 16) for equipment in binding['equipment']
                                 for value in equipment['unit_ids'])
            candidates = units - main_units
            if not candidates:
                continue
            rows[(domain, code)] = dict(domain=domain, codes=(code,), unit_ids=tuple(sorted(candidates)),
                                       chest_ids=tuple(sorted(candidates & chest_units)))

    single = list(rows.values())
    grouped = dict(rows)
    for codes in REUSED_ARMOR_GROUPS:
        members = [grouped.pop(('BODY', code)) for code in codes if ('BODY', code) in grouped]
        if members:
            merged = _merge(members)
            merged['codes'] = tuple(code for code in codes if code in parts['items'])
            grouped[('BODY', '+'.join(codes))] = merged
    # Helmet reuse is accessory reuse. Do not group all bodies by shared legs.
    helmets = [key for key in grouped if key[0] == 'HELMET']
    for index, key in enumerate(helmets):
        if key not in grouped:
            continue
        members = [grouped.pop(key)]
        for other in helmets[index + 1:]:
            if other in grouped and set(members[0]['unit_ids']) == set(grouped[other]['unit_ids']):
                members.append(grouped.pop(other))
        merged = _merge(members)
        grouped[('HELMET', '+'.join(merged['codes']))] = merged

    return {True: _options(single), False: _options(grouped.values())}


def _merge(rows):
    return dict(domain=rows[0]['domain'], codes=tuple(code for row in rows for code in row['codes']),
                unit_ids=tuple(sorted({uid for row in rows for uid in row['unit_ids']})),
                chest_ids=tuple(sorted({uid for row in rows for uid in row['chest_ids']})))


def _options(rows):
    result = {}
    for row in sorted(rows, key=lambda item: (item['domain'], '+'.join(item['codes']))):
        identifier = row['domain'] + ':' + '+'.join(row['codes'])
        kind = '头盔配件' if row['domain'] == 'HELMET' else '护甲'
        result[identifier] = dict(row, label='+'.join(row['codes']) + '（' + kind + '）')
    return result


@lru_cache(maxsize=1)
def catalog():
    return build_catalog(load_part_catalog(), load_runtime_target_catalog(), load_binding_catalog())


def enum_items(single):
    return [(key, row['label'], f"清理该选项未存入当前 Patch 的甲片/配件（最多 {len(row['unit_ids'])} 个）")
            for key, row in catalog()[single].items()]


def candidates(identifier, single, clean_chest, saved_unit_ids):
    try:
        row = catalog()[single][identifier]
    except KeyError as error:
        raise IndependentPackagingError('请选择当前列表中的护甲或头盔配件') from error
    wanted = set(row['unit_ids'])
    if not clean_chest:
        wanted.difference_update(row['chest_ids'])
    # Protect every saved native Unit, including chest armor and repeat cleanup.
    saved = set(map(int, saved_unit_ids))
    return row, sorted(wanted - saved), len(wanted & saved)
