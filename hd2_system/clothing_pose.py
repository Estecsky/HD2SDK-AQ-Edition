"""Versioned clothing response compiler, separate from HD2PHY1 spring data."""
from __future__ import annotations
import copy
import hashlib
import math
import struct
import zlib
from . import rig_format
from .unit_rig_profiles import _multiply, _inverse_rigid

CAPABILITY='clothing-pose-driver-v1'
CAPABILITY_V2='clothing-pose-driver-v2'
INTERPOLATIONS=('LINEAR','SMOOTHSTEP','PCHIP','HERMITE','SMOOTHERSTEP')
MAGIC=b'HD2POSE1'
GUARD=b'HD2POSE_REQUIRES_V1\0'
HEADER=struct.Struct('<8s6IQ32s12f')
RULE=struct.Struct('<3I2iIf8f')
AXIS=struct.Struct('<4I')
POINT=struct.Struct('<4f')
TANGENT=struct.Struct('<3f')
MODES=('SINGLE','MAX','MIN','ADD')
IDENTITY=[1.,0.,0.,0.,0.,1.,0.,0.,0.,0.,1.,0.]

class ClothingPoseError(ValueError): pass

def _finite(value):
    try: value=float(value)
    except (ValueError,TypeError,OverflowError) as e: raise ClothingPoseError('衣物驱动必须为有限数值') from e
    if not math.isfinite(value): raise ClothingPoseError('衣物驱动包含非有限数值')
    return value

def enabled_rules(project):
    return [r for r in project.get('clothing_pose',{}).get('rules',[]) if r.get('enabled')]

def required_capability(rules):
    return CAPABILITY_V2 if any(r.get('version',1)==2 for r in rules if r['enabled']) else CAPABILITY

def rule_targets(rule):
    return {rule['target']} | {name for name,weight in rule.get('chain_falloff',()) if weight>0}

def validate_author(project):
    doc=project.get('clothing_pose')
    if doc is None:return []
    if doc.get('schema') not in (CAPABILITY,CAPABILITY_V2):raise ClothingPoseError('未知衣物驱动作者协议')
    rules=doc.get('rules')
    if not isinstance(rules,list) or len(rules)>64:raise ClothingPoseError('衣物驱动规则数量无效')
    parents={b['name']:b.get('parent') for b in project['shared_bones']}
    if len(parents)!=len(project['shared_bones']):raise ClothingPoseError('衣物驱动共享骨名重复')
    def ancestors(name):
        seen=set()
        while name:
            if name in seen or name not in parents:raise ClothingPoseError('衣物驱动骨绑定缺失或循环')
            seen.add(name);name=parents[name]
        return seen
    for name in parents:ancestors(name)
    simulated={j['bone'] for c in project.get('chains',[]) for i,j in enumerate(c['joints']) if i or c.get('root_swing')}
    chain_names=[[j['bone'] for j in c['joints']] for c in project.get('chains',())]
    occupied=set()
    edges={name:set() for name in parents}
    for r in rules:
        if type(r.get('enabled')) is not bool:raise ClothingPoseError('驱动启用字段无效')
        target=r.get('target')
        version=r.get('version',1)
        if version not in (1,2) or version==2 and doc['schema']!=CAPABILITY_V2:
            raise ClothingPoseError('衣物规则未声明受支持的版本')
        if target not in parents or (version==1 and target in simulated):
            raise ClothingPoseError('衣物目标缺失或与模拟骨冲突')
        weights=r.get('chain_falloff',[])
        if weights:
            if version!=2 or not isinstance(weights,list) or len(weights)>256:
                raise ClothingPoseError('沿链衰减需要 V2 规则及有效的骨节序列')
            names=[];previous=1.
            for node,weight in weights:
                w=_finite(weight)
                if not 0<=w<=previous or node not in parents or node==target and (names or w!=1):
                    raise ClothingPoseError('沿链衰减权重必须从 1 起逐渐减弱')
                names.append(node);previous=w
            if names[0]!=target:names.insert(0,target)
            if not any(target in chain and chain[chain.index(target):chain.index(target)+len(names)]==names for chain in chain_names):
                raise ClothingPoseError('沿链衰减目标必须位于同一条连续骨链')
        outputs=rule_targets(r)
        if outputs & occupied:raise ClothingPoseError('衣物目标重复（含沿链衰减和停用项）')
        occupied.update(outputs)
    active={n for r in rules if r['enabled'] for n in rule_targets(r)}
    for r in rules:
        if not r['enabled']:continue
        if r.get('combination') not in MODES or not 0<=_finite(r.get('influence'))<=1:
            raise ClothingPoseError('衣物驱动模式或影响系数无效')
        keys=['source','reference','neutral']
        if r['combination']!='SINGLE':keys+=['secondary','secondary_reference','secondary_neutral']
        if r.get('version')==2:
            for source,ref in [('source','reference')]+([('secondary','secondary_reference')] if r['combination']!='SINGLE' else []):
                if not r.get(ref) and not parents.get(r.get(source)):
                    raise ClothingPoseError('V2 根源骨需要显式参考骨')
        for key in keys:
            value=r.get(key)
            if 'neutral' in key:
                if not isinstance(value,(list,tuple)) or len(value)!=4 or sum(_finite(x)**2 for x in value)<1.e-16:
                    raise ClothingPoseError('衣物驱动中立四元数无效')
            elif value or 'reference' not in key:
                if not value or value not in parents:raise ClothingPoseError('衣物输入缺少绑定')
                if r.get('version',1)==1 and ancestors(value)&(active|simulated):
                    raise ClothingPoseError('衣物输入位于驱动/模拟分支或没有绑定')
                edges[value].update(rule_targets(r))
            elif r.get('version')==2:
                source='secondary' if key=='secondary_reference' else 'source'
                edges[parents[r[source]]].update(rule_targets(r))
        axes=r.get('axes')
        if not isinstance(axes,list) or len(axes)!=3 or {a.get('axis') for a in axes}!=set('XYZ'):
            raise ClothingPoseError('衣物驱动必须包含独立XYZ三轴')
        for a in axes:
            if type(a.get('invert')) is not bool or type(a.get('invert_secondary')) is not bool or a.get('secondary_axis') not in ('X','Y','Z'):
                raise ClothingPoseError('衣物驱动输入轴设置无效')
            mode=a.get('interpolation','LINEAR')
            if mode not in INTERPOLATIONS or (r.get('version',1)!=2 and mode!='LINEAR'):
                raise ClothingPoseError('未知或未启用的曲线插值方式')
            points=a.get('points')
            if not isinstance(points,list) or not 2<=len(points)<=256:raise ClothingPoseError('衣物曲线点数超限')
            if mode=='HERMITE':
                tangents=a.get('tangents')
                if not isinstance(tangents,(list,tuple)) or len(tangents)!=len(points):
                    raise ClothingPoseError('每个 Hermite 采样点需要一条 XYZ 切线')
                for tangent in tangents:
                    if not isinstance(tangent,(list,tuple)) or len(tangent)!=3:
                        raise ClothingPoseError('Hermite 切线需要三个输出分量')
                    if any(abs(_finite(value))>3.4028234663852886e38 for value in tangent):
                        raise ClothingPoseError('Hermite 切线超过 float32 范围')
            inputs=[]
            for point in points:
                if len(point)!=2 or len(point[1])!=3:raise ClothingPoseError('衣物曲线采样格式无效')
                values=[_finite(point[0]),*(_finite(v) for v in point[1])]
                if any(abs(v)>180 for v in values):raise ClothingPoseError('衣物采样角度超出正负180度')
                # Game resources use float32 input angles; distinct author points
                # can otherwise collapse into a zero-width cubic segment.
                angle=struct.unpack('<f',struct.pack('<f',values[0]))[0] if r.get('version')==2 else values[0]
                inputs.append(angle)
            if len(set(inputs))!=len(inputs):raise ClothingPoseError('衣物曲线输入角度重复')
    if required_capability(rules)==CAPABILITY_V2:
        for n,p in parents.items():
            if p:edges[p].add(n)
        visiting=set();done=set()
        def visit(n):
            if n in done:return
            if n in visiting:raise ClothingPoseError('衣物驱动依赖形成环：'+n)
            visiting.add(n)
            for child in edges[n]:visit(child)
            visiting.remove(n);done.add(n)
        for n in parents:visit(n)
    return rules

def dependencies(rule, bones_by_name=None):
    result=rule_targets(rule)
    if rule['enabled']:
        inputs = [('source', 'reference')]
        if rule['combination'] != 'SINGLE':
            inputs.append(('secondary', 'secondary_reference'))
        for source, reference in inputs:
            result.add(rule[source])
            ref = rule.get(reference)
            if not ref and rule.get('version') == 2 and bones_by_name is not None:
                # compile_resource writes the source parent as the implicit V2 reference.
                ref = bones_by_name[rule[source]]['parent']
            if ref:
                result.add(ref)
    return result

def consumer_parts(project, weights, target):
    """Weighted descendants plus explicitly retained collider dependencies.

    A static collider may intentionally serve independently saved body/head
    chains. Its driver is copied to those domains, not mistaken for shared
    skinned geometry. Match the existing conservative collider retention rule.
    """
    direct={part for part,bones in weights.items() if target in bones}
    parents={b['name']:b.get('parent') for b in project['shared_bones']}
    colliders=[]
    for collider in project.get('colliders',()):
        found=False
        for key in ('bone','bone_b'):
            name=collider.get(key)
            seen=set()
            while name:
                if name in seen or name not in parents:raise ClothingPoseError('碰撞依赖骨绑定缺失或循环')
                seen.add(name)
                if name==target:found=True
                name=parents[name]
        if found:colliders.append(collider)
    indirect=set()
    if colliders:
        for chain in project.get('chains',()):
            affected={j['bone'] for i,j in enumerate(chain['joints']) if i or chain.get('root_swing')}
            if any(not c.get('dynamic') or c.get('bone') in affected for c in colliders):
                indirect.update(part for part,bones in weights.items() if affected & bones)
    return direct,indirect


def scope_rules(project, selected, weights):
    rules=validate_author(project)
    keep=[]
    for rule in rules:
        direct,indirect=consumer_parts(project,weights,rule['target'])
        consumers=direct|indirect
        current=consumers&selected
        if current:
            if direct and not direct<=selected:raise ClothingPoseError('衣物目标跨身体/头盔或未保存部位')
            if any((p=='Head')==('Head' in selected) for p in indirect-selected):
                raise ClothingPoseError('衣物碰撞驱动依赖本次未保存的同域部位')
            keep.append(copy.deepcopy(rule))
        elif consumers:
            if any((p=='Head')==('Head' in selected) for p in consumers):
                raise ClothingPoseError('衣物目标依赖本次未保存的同域部位')
        elif rule['enabled']:
            raise ClothingPoseError('衣物目标没有可验证的加权后代消费部位：'+rule['target'])
    return {'schema':(CAPABILITY_V2 if any(r.get('version')==2 for r in keep) else CAPABILITY),'rules':keep}

def profile_digest(profile):
    bones=profile['target_bones']
    flags=rig_format._flags(profile.get('flags'),rig_format.PROFILE_FLAGS,'clothing profile')
    uid=int(profile['unit_id'],16) if isinstance(profile['unit_id'],str) else int(profile['unit_id'])
    body=struct.pack('<QIII',uid,profile['palette_slots'],flags,len(bones))
    for b in bones:
        body+=rig_format.TARGET.pack(rig_format._name64(b['name'],'clothing bone'),b['parent'],b['source_index'],
            b['palette_slot'],rig_format._flags(b.get('flags'),rig_format.TARGET_FLAGS,'clothing bone'),
            b.get('translation_scale',1.),*rig_format._matrix(b['rest_local'],'clothing Rest'))
    return hashlib.sha256(body).digest()

def compile_resource(project, profile, rules=None):
    validate_author(project)
    rules=enabled_rules(project) if rules is None else [r for r in rules if r['enabled']]
    if not rules:raise ClothingPoseError('不输出没有启用规则的衣物资源')
    bones=profile['target_bones'];index={b['name']:i for i,b in enumerate(bones)}
    author=project['shared_bones'];aindex={b['name']:i for i,b in enumerate(author)}
    # Author list order is not a runtime index. Resolve parent-first explicitly.
    world={}
    def author_world(name):
        if name not in world:
            b=author[aindex[name]];parent=b.get('parent')
            world[name]=_multiply(author_world(parent),b['rest_local']) if parent else b['rest_local']
        return world[name]
    actual=rig_format.rest_globals(bones,'clothing targets')
    basis=_multiply(author_world(bones[0]['name']),_inverse_rigid(actual[0]))
    rig_format._matrix(basis,'clothing basis')
    for b,m in zip(bones,actual):
        if b['name'] not in aindex or max(abs(x-y) for x,y in zip(_multiply(basis,m),author_world(b['name'])))>2.e-4:
            raise ClothingPoseError('衣物坐标基与最终Unit Rest不一致：'+b['name'])
    def resolve(name):
        if not name:return -1
        if name not in index:raise ClothingPoseError('最终运行骨架缺少衣物依赖：'+name)
        return index[name]
    v2=required_capability(rules)==CAPABILITY_V2
    payload=b''
    for r in rules:
        dual=r['combination']!='SINGLE'
        reference=r.get('reference');secondary_reference=r.get('secondary_reference')
        if r.get('version')==2:
            reference=reference or author[aindex[r['source']]]['parent']
            if dual:secondary_reference=secondary_reference or author[aindex[r['secondary']]]['parent']
        payload+=RULE.pack(resolve(r['source']),resolve(r['target']),resolve(r['secondary']) if dual else 0,
            resolve(reference),resolve(secondary_reference) if dual else -1,
            MODES.index(r['combination']),r['influence'],*r['neutral'],*(r['secondary_neutral'] if dual else [1.,0.,0.,0.]))
        if v2:
            weights=[(name,w) for name,w in r.get('chain_falloff',()) if name!=r['target'] and w>0]
            payload+=struct.pack('<II',r.get('version',1),len(weights))
            payload+=b''.join(struct.pack('<If',resolve(name),w) for name,w in weights)
        for axis in 'XYZ':
            a=next(a for a in r['axes'] if a['axis']==axis)
            ordered=sorted(enumerate(a['points']),key=lambda item:item[1][0])
            kind=INTERPOLATIONS.index(a.get('interpolation','LINEAR')) if v2 else 0
            payload+=AXIS.pack(int(a['invert'])|int(a['invert_secondary'])<<1,'XYZ'.index(a['secondary_axis']),len(ordered),kind)
            payload+=b''.join(POINT.pack(x,*xyz) for _,(x,xyz) in ordered)
            if kind==3:
                tangents=a['tangents']
                payload+=b''.join(TANGENT.pack(*map(float,tangents[i])) for i,_ in ordered)
    uid=int(profile['unit_id'],16) if isinstance(profile['unit_id'],str) else int(profile['unit_id'])
    return HEADER.pack(b'HD2POSE2' if v2 else MAGIC,2 if v2 else 1,HEADER.size,HEADER.size+len(payload),zlib.crc32(payload),len(rules),0,
                       uid,profile_digest(profile),*basis)+payload

def attach_single_unit_resources(compiled, project, rig_document):
    rules=enabled_rules(project)
    if not rules:return compiled
    # Called only for the separately saved helmet domain. Shared BODY gets one
    # canonical program, never one copy for each rendering part.
    files=dict(compiled['files']);manifest=copy.deepcopy(compiled['manifest'])
    for p in rig_document['profiles']:
        uid=int(p['unit_id'],16) if isinstance(p['unit_id'],str) else int(p['unit_id'])
        stem=manifest['rig']['file'][:-7]+f'.{uid:016x}'
        name=stem+'.hd2pose'
        if name in files:raise ClothingPoseError('衣物资源文件重复')
        files[name]=compile_resource(project,p,rules)
        if required_capability(rules)==CAPABILITY_V2:
            files[stem+'.requires-clothing-v2.rigbin']=b'HD2POSE_REQUIRES_V2\0'
        else:
            files[stem+'.requires-clothing-v1.rigbin']=GUARD
    manifest.setdefault('runtime_requirements',[]).append(required_capability(rules))
    # Keep diagnostic JSON consistent without putting it into the runtime ZIP.
    import json
    for name in files:
        if name.endswith('.hd2physpack.json'):
            files[name]=(json.dumps(manifest,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n').encode('utf-8')
    result=dict(compiled);result.update(files=files,manifest=manifest);return result
