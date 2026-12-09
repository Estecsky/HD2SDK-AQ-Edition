"""Build model-owned IAS v1 resources from exported unit, rig, pose and physics data."""
import fnmatch
import hashlib
import json
from .model_profile import compile_profile, pose_rules, PREFIX
from .profile_common import asrig, parse_phys, literal

def members(archive,pattern):
    hits=[name for name in archive.namelist() if fnmatch.fnmatchcase(name,pattern)]
    if len(hits)!=1:
        raise ValueError(f'{pattern}: expected one member, matched {hits}')
    return archive.read(hits[0])

def minimum_runtime(definitions):
    garments=[d for d in definitions.values() if d.get('poseVersion')==2]
    if garments:
        for d in garments:
            for rule in d['rules']:
                if any(len(axis)>4 and axis[4] in (3,4) for axis in rule['axes']):
                    return 'RC3.7.19'
        return 'RC3.7.18'
    for definition in definitions.values():
        if (definition.get('tailRecovery') or
                any(ch.get('segment_count') or ch.get('dynamic_follow') for ch in definition['chains'])):
            return 'RC3.7.14'
        for row in definition.get('dynamic', ()):
            shape = definition['cols'][row[0]-1]
            if len(row) > 2 or shape[0] != shape[1] or shape[9] == 2 or (len(shape) > 10 and shape[10]):
                return 'RC3.7.14'
    return 'RC3.7.12'


def shared_candidates(definition, rows, source):
    """Compare effective chain parameters in bone-name space, not unit slot space."""
    if (definition.get('poseVersion')==2 or any(definition.get(k) for k in ('nested','links','dynamic','tailRecovery'))
            or any(ch.get('segment_count') for ch in definition['chains'])):
        return
    names={slot+1:name for name,slot,_ in rows}
    driven={j[0][0] for ch in definition['chains'] for j in ch['j'][0 if ch.get('root_swing') else 1:]}
    for chain in definition['chains']:
        if chain.get('attach') or not chain.get('root_swing') and chain['j'][0][0][0] in driven:
            continue
        nodes=[]
        colliders={}
        key={k:v for k,v in chain.items() if k!='j'}
        joints=[]
        try:
            for j in chain['j']:
                if len(j[0])!=1:break
                bone=names[j[0][0]]
                nodes.append(j[0][0])
                contacts=[]
                for i in j[6]:
                    c=definition['cols'][i-1]
                    colliders[i]=None
                    contacts.append([names[c[0]],names[c[1]],*c[2:]])
                joints.append([bone,*j[1:6],contacts,*j[7:]])
            else:
                payload=[source,definition.get('fixed_dt',1/60),key,joints]
                digest=hashlib.sha256(json.dumps(payload,sort_keys=True,allow_nan=False,
                    separators=(',',':')).encode()).hexdigest()
                yield digest,chain,nodes,list(colliders)
        except KeyError:
            continue  # Unnamed engine anchors cannot be matched across rigs.

def packed_definition(definition):
    # The runtime independently checks every local bone's exact (slot, name)
    # before binding. Keep source bones and other names for the same slot.
    local_bones = {(bone[0], bone[5]) for bone in definition['localBones']}
    guards = [guard for guard in definition['guards'] if tuple(guard) not in local_bones]
    # shared_candidates hashes the full authored chain, including bend=False.
    # Drop this field only in the serialized copy, after assigning shareKey.
    chains = []
    for chain in definition['chains']:
        if chain.get('bend') is False:
            chain = chain.copy()
            del chain['bend']
        chains.append(chain)
    return dict(definition, guards=guards, chains=chains)


def compile_models(archive,bindings,open_unit):
    rigs={}
    for name in archive.namelist():
        if name.endswith('.rigbin') and 'requires' not in name:
            for uid,rows in asrig(archive.read(name)).items():
                if uid in rigs and rigs[uid]!=rows:
                    raise ValueError(f'{name}: conflicting rig tables for {uid:016x}')
                rigs[uid]=rows
    modules={}
    definitions={}
    groups={}
    for item in bindings:
        unit_id=int(item['unit'],16)
        key=f'{unit_id:016x}'
        if key in definitions:raise ValueError('duplicate private unit '+key)
        blob=members(archive,item['physics']) if item.get('physics') else None
        physics=parse_phys(blob) if blob else None
        rules=pose_rules(members(archive,item['pose']),rigs) if item.get('pose') else {}
        rows=rigs[int(item['rig_unit'],16)]
        source_rows=rigs.get(int(physics['unit_id'],16)) if physics else None
        facing_member = item.get('dynamic_facing')
        if facing_member and not physics:
            raise ValueError('dynamic_facing requires an authored physics resource')
        facing = json.loads(members(archive,facing_member).decode('utf-8-sig')) if facing_member else None
        definition=compile_profile(rows,open_unit(item),physics,rules,source_rows,dynamic_facing=facing)
        definitions[key]=definition
        if blob and item['physics'].endswith('.canonical.hd2phys'):
            for sig,ch,nodes,cols in shared_candidates(definition,rows,hashlib.sha256(blob).hexdigest()):
                groups.setdefault(sig,[]).append((key,ch,nodes,cols))
    for sig,entries in groups.items():
        if len({entry[0] for entry in entries})>1:
            for _,ch,nodes,cols in entries:
                ch['shareKey'],ch['shareInputs'],ch['shareColliders']=sig,nodes,cols
    for key,definition in definitions.items():
        version=definition.get('revision',1)
        modules[PREFIX+key]='return '+literal(dict(version=version,unit=key,definition=packed_definition(definition)))+'\n'
    if not modules:raise ValueError('empty bindings')
    return modules,definitions
