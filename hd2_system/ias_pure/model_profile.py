import math, struct as st, zlib
import numpy as np
from ...stingray.hash import compute_bone_name_hash
from .profile_common import quaternion
from .reference import resolve_reference_forward, quaternion_rotate

PREFIX='mods/lc/ias_patch_physics/profiles/v1/'

def pchip_slopes(points):
    """Shape-preserving tangents in output degrees per input degree."""
    h = [right[0]-left[0] for left,right in zip(points,points[1:])]
    if not h or any(delta<=0 for delta in h):
        raise ValueError('PCHIP 需要至少两个严格递增的输入角')
    def endpoint(h0,h1,d0,d1):
        value=((2*h0+h1)*d0-h0*d1)/(h0+h1)
        if value*d0<=0:return 0.
        if d0*d1<0 and abs(value)>3*abs(d0):return 3*d0
        return value
    slopes=[]
    for axis in (1,2,3):
        d=[(b[axis]-a[axis])/width for a,b,width in zip(points,points[1:],h)]
        if len(d)==1:
            slopes.append([d[0],d[0]])
            continue
        component=[endpoint(h[0],h[1],d[0],d[1])]
        for i in range(1,len(d)):
            a,b=d[i-1],d[i]
            if a*b<=0:
                component.append(0.)
            else:
                w1,w2=2*h[i]+h[i-1],h[i]+2*h[i-1]
                component.append((w1+w2)/(w1/a+w2/b))
        component.append(endpoint(h[-1],h[-2],d[-1],d[-2]))
        slopes.append(component)
    return list(zip(*slopes))

def pose_rules(b,rigs):
    magic,ver,hs,size,crc,n,res,uid,_,*basis=st.unpack_from('<8s6IQ32s12f',b)
    if (magic,ver) not in ((b'HD2POSE1',1),(b'HD2POSE2',2)) or hs!=120 or size!=len(b) or zlib.crc32(b[hs:])!=crc:
        raise ValueError('无效的衣物姿态资源或版本')
    rows=rigs[uid];o=hs;out={}
    for i in range(n):
        a=st.unpack_from('<3I2iIf8f',b,o);o+=60
        assert a[5] in (0,1,2,3) and 0<=a[6]<=1 and a[3]>=0
        sources=[]
        for src,ref,q in [(a[0],a[3],a[7:11])]+([(a[2],a[4],a[11:15])] if a[5] else []):
            assert ref>=0
            sources.append([rows[src][0],rows[ref][0],[*q[1:],q[0]]])
        rv=1;targets=[(a[1],1.)]
        if ver==2:
            rv,entries=st.unpack_from('<II',b,o);o+=8
            if rv not in (1,2) or entries>256 or (rv==1 and entries):
                raise ValueError('无效的衣物规则版本或链衰减')
            for _ in range(entries):
                idx,weight=st.unpack_from('<If',b,o);o+=8
                if not 0<weight<=targets[-1][1]:raise ValueError('无效的链节衰减权重')
                targets.append((idx,weight))
        axes=[]
        for j in range(3):
            flags,axis,npts,kind=st.unpack_from('<4I',b,o);o+=16
            if ver==2 and (not 2<=npts<=256 or axis>=3 or flags>3 or kind not in ((0,1,2,3,4) if rv==2 else (0,))):
                raise ValueError('无效的衣物曲线配置')
            pts=list(st.iter_unpack('<4f',b[o:o+16*npts]));o+=16*npts
            if ver==2 and (len(pts)!=npts or any(not all(math.isfinite(v) for v in p) for p in pts) or any(a[0]>=b[0] for a,b in zip(pts,pts[1:]))):
                raise ValueError('衣物曲线输入角点无效')
            row=[-1 if flags&1 else 1,-1 if flags&2 else 1,axis+1,pts]
            if rv==2:
                row.append(kind)
                if kind==2:row.append(pchip_slopes(pts))
                if kind==3:
                    end=o+12*npts
                    if end>len(b):raise ValueError('Hermite 切线数据被截断')
                    tangents=list(st.iter_unpack('<3f',b[o:end]))
                    if any(not math.isfinite(v) for t in tangents for v in t):
                        raise ValueError('Hermite 切线必须是有限数值')
                    row.append(tangents)
                    o=end
            axes.append(row)
        for idx,weight in targets:
            name=rows[idx][0]
            if ver==2 and name in out:raise ValueError('衣物目标重复：'+name)
            rule=dict(inputs=sources,axes=axes,mode=a[5],influence=a[6]*weight if rv==2 else a[6])
            if rv==2:rule['version']=2
            out[name]=rule
    if o!=len(b):raise ValueError('衣物姿态资源长度错误')
    return out

def _facing_specs(config, colliders):
    if config is None:
        return {}
    if not isinstance(config, dict) or not isinstance(config.get('colliders'), dict):
        raise ValueError('dynamic_facing 需要按碰撞体名称提供外侧方向')
    specs = config['colliders']
    eligible = {c['name'] for c in colliders if c['dynamic'] and c['kind']=='CAPSULE' and not c['inside']}
    for name, spec in specs.items():
        if name not in eligible or not isinstance(spec, dict):
            raise ValueError(f'{name}: dynamic_facing 只能配置已制作的外部动态胶囊')
        driver, normal, threshold = spec.get('driver'), spec.get('local_normal'), spec.get('min_dot', .5)
        if (not isinstance(driver, str) or not driver or not isinstance(normal, (list,tuple))
                or len(normal) != 3 or any(type(v) not in (int,float) or not math.isfinite(v) for v in normal)
                or abs(math.hypot(*normal)-1)>1e-5 or type(threshold) not in (int,float)
                or not -1 <= threshold <= 1):
            raise ValueError(f'{name}: dynamic_facing 需要参考骨、局部单位向量和有效阈值')
    return specs

def pose_chain_order(chains, rules, bones):
    """Sort the skeleton + driver graph, then schedule whole chains without renumbering links."""
    parents={b[0]:b[1] for b in bones}
    deps={n:{p} for n,p in parents.items()}
    for r in rules:
        deps.setdefault(r['target'],set()).update(n for src,ref,_ in r['inputs'] for n in (src,ref))
    owner={j[0][0]:i for i,ch in enumerate(chains,1) for j in ch['j'][0 if ch.get('root_swing') else 1:]}
    before={i:set() for i in range(1,len(chains)+1)}
    visiting=set();seen={}
    def collect(node):
        if node in seen:return seen[node]
        if node in visiting:raise ValueError('衣物姿态定义中存在骨依赖环')
        visiting.add(node); upstream=set()
        for parent in deps.get(node,()):
            upstream.update(collect(parent))
        if node in owner:
            chain=owner[node]
            before[chain].update(upstream-{chain})
            upstream={chain}
        visiting.remove(node);seen[node]=upstream
        return upstream
    for node in deps:collect(node)
    for i,ch in enumerate(chains,1):
        if ch.get('attach'):before[i].update(collect(ch['attach'])-{i})
    # Stable order for unrelated chains, identical indices for links/shape filters.
    order=[];done=set()
    while len(done)<len(chains):
        ready=[i for i in before if i not in done and before[i]<=done]
        if not ready:raise ValueError('衣物规则在两条物理链间形成循环依赖')
        order.extend(ready);done.update(ready)
    return order

def compile_profile(rows, u, phys, rules, source_rows=None, *, dynamic_facing=None):
    phys=phys or {'chains':[],'colliders':[]}
    dt=phys.get('fixed_dt',1/60)
    if abs(dt-1/60)<1e-8:dt=1/60
    extended=dt!=1/60
    filters={}
    names={n:slot+1 for n,slot,_ in rows}
    flags={n:f for n,_,f in rows}
    facing = _facing_specs(dynamic_facing, phys['colliders'])
    # Old single-joint shapes keep their original particle-only contact list.
    # A dual dynamic bar, a newly supported shape, or explicit contact data opts in.
    bars = any(c['dynamic'] and (c['palette_slot_b'] != -1 or c['inside'] or c['kind']=='PLANE')
               for c in phys['colliders'])
    dynamic_body = bool(facing) or bars or any(ch.get('patch_segments') or ch.get('tail_recovery')
                                               for ch in phys['chains'])
    # Every shared profile must prune mounts to the chains simulated by this
    # consumer. Legacy single-joint shapes still collide only with particles.
    dynamic_shapes = any(c['dynamic'] for c in phys['colliders'])
    authored_v2 = any(r.get('version')==2 for r in (rules or {}).values())
    chain_joints = []
    for ch in phys['chains']:
        js = phys['joints'][ch['start']:ch['start']+ch['count']]
        if ch.get('patch_segments') or dynamic_shapes or authored_v2:
            prefix = next((i for i,j in enumerate(js) if j['bone'] not in names), len(js))
            js = js[:prefix]
            if len(js) < 2:
                continue
        else:
            if not any(j['bone'] in names for j in js[1:]):
                continue
            assert all(j['bone'] in names for j in js)
        chain_joints.append((ch, js))
    # A lower-detail unit can retain bones beyond a missing intermediate node.
    # These bones still exist in the rig but no longer have a simulated chain.
    if dynamic_shapes:
        simulated = {j['bone'] for ch, js in chain_joints
                     for j in (js if ch['root_swing'] else js[1:])}
        joint_names={j['palette_slot']:j['bone'] for j in phys['joints']}
        phys={**phys,'colliders':[c for c in phys['colliders'] if not c['dynamic']
              or (c['bone'] in simulated and (c['palette_slot_b']==-1
                  or joint_names.get(c['palette_slot_b']) in simulated))]}
    tf=st.unpack_from('<I',u,52)[0]
    count=st.unpack_from('<I',u,tf)[0]
    sources=set();driven={};chains=[];col=[];selected=[]
    def bind(name):
        node=names[name]
        assert 1<=node<=count, f'{name}: target node outside unit'
        h=st.unpack_from('<I',u,tf+16+132*count+4*(node-1))[0]
        assert compute_bone_name_hash(name) == h
        return node
    for ch, js in chain_joints:
        segments = ch.get('patch_segments', ())
        # Like 1.6.4, consume validated legacy segment/self flags as retired.
        chain=[]
        for i,j in enumerate(js):
            name=j['bone'];node=bind(name)
            if i or ch['root_swing']:
                eligible = (flags[name] & 256 and not flags[name] & 64) if i==0 else flags[name]==288
                if not eligible or node in driven:
                    raise ValueError(f"{ch['name']}/{name}: 摆动骨必须是独立的可驱动自定义骨")
                driven[node]=name
            else:
                sources.add(node)
            if i:
                parent=1+st.unpack_from('<2H',u,tf+16+128*count+4*(node-1))[1]
                assert parent==bind(js[i-1]['bone'])
            group=j['group_mask'] if j['override_collision_filter'] else ch['group_mask']
            mask=j['collision_mask'] if j['override_collision_filter'] else ch['collision_mask']
            hits=[k+1 for k,c in enumerate(phys['colliders']) if not c['dynamic'] and c['group_mask']&mask and c['collision_mask']&group]
            if i and j['radius']>0:filters[node]=(group,mask)
            angle=j['limit_angle'] if j['limit_kind']=='CONE' else math.pi
            row=[[node],1-math.exp(-ch['stiffness']*j['stiffness_scale']*dt),min(.999,ch['damping']*j['damping_scale']),math.cos(angle),math.sin(angle),j['radius'],hits]
            mode=j['reference_mode']
            if mode=='EXPLICIT_LOCAL':
                row.extend(j['reference_direction'])
            elif mode in ('PARENT_REST','EXPLICIT_FRAME'):
                row.extend(resolve_reference_forward(mode,parent_rest=j['reference_direction'],
                                                      explicit_frame=j['reference_frame']))
            elif mode!='ANIMATED_SEGMENT':
                raise ValueError(f"{ch['name']}/{name}: {j['limit_kind']} 不支持参考模式 {mode}")
            if j['limit_kind'] in ('HINGE','SPHERICAL'):
                extended=True
                if len(row)==7:row.extend([False,False,False])
                axis=j['limit_axis']
                if mode=='EXPLICIT_FRAME':axis=quaternion_rotate(j['reference_frame'],axis)
                row.extend([j['limit_kind'],j['limit_angle'],j['limit_angle2'],*axis])
            chain.append(row)
        chains.append(dict(j=chain,bend=ch['local_bend'],force=[(a+b)*dt*dt for a,b in zip(ch['gravity'],ch['wind'])]))
        if segments:
            first, last = segments[0], min(segments[-1], len(chain)-1)
            if first <= last:
                chains[-1].update(segment_start=first, segment_count=last-first+1)
        if ch.get('dynamic_follow') and len(chain)>2:
            chains[-1]['dynamic_follow']=ch['dynamic_follow']
        if ch['root_swing']:
            chains[-1]['root_swing']=True
        selected.append(ch['name'])

    source_slots={}
    for name,slot,_ in source_rows or ():
        source_slots.setdefault(slot,set()).add(name)
    if dynamic_body and chains and any(c['palette_slot_b'] != -1 for c in phys['colliders']):
        # The second attachment only stores a source palette slot on the wire.
        # A stale source table can resolve it to a valid but unrelated target.
        for record in (*phys['joints'], *phys['colliders']):
            name, slot = record['bone'], record.get('palette_slot')
            mapped = source_slots.get(slot)
            if name and mapped and name not in mapped:
                raise ValueError(f"源骨架 {phys['unit_id']} 槽 {slot} 不匹配：物理数据为 {name}，"
                                 f"rig 数据为 {', '.join(sorted(mapped))}。请使用同次导出的骨架与物理数据。")
    dynamic=[]
    def contacts(group,mask,exclude=()):
        return [n for n,(g,m) in filters.items() if n not in exclude and g&mask and m&group]
    neighbours={}
    for ch in chains:
        nodes=[j[0][0] for j in ch['j']]
        for a,b in zip(nodes,nodes[1:]):
            neighbours.setdefault(a,set()).add(b)
            neighbours.setdefault(b,set()).add(a)
    for c in phys['colliders'] if chains else []:
        kind = c['kind']
        label = f"{c['name']} ({kind})"
        if kind == 'PLANE':
            # RC3.2 adds the collider radius to the particle radius and has no inside flag.
            length = math.hypot(*c['b'])
            if not math.isfinite(length) or length < 1e-6:
                raise ValueError(f'{label}: 平面法线必须是有限的非零向量')
            node = bind(c['bone']) if c['bone'] else 1  # Stingray unit root
            sign = -1 if c['inside'] else 1
            normal = [sign * component / length for component in c['b']]
            col.append([node, node, *c['a'], *normal, 0, 2])
        elif kind in ('SPHERE', 'CAPSULE'):
            node = bind(c['bone']) if c['bone'] else 1
            end=node
            slot=c['palette_slot_b']
            if slot!=-1:
                # The wire slot belongs to the physics owner's rig, not the consumer.
                matches=source_slots.get(slot,()) if source_rows or not c['dynamic'] else (joint_names[slot],)
                if kind!='CAPSULE' or not c['bone'] or len(matches)!=1:
                    raise ValueError(f"{label}: 无法在源骨架 {phys['unit_id']} 唯一解析终点槽 {slot}")
                name=next(iter(matches))
                if name not in names:
                    raise ValueError(f'{label}: 目标骨架缺少终点骨 {name}')
                end=bind(name)
                sources.add(end)
            col.append([node, end, *c['a'], *c['b'], c['radius'], int(kind == 'CAPSULE')])
            if c['inside']:
                extended=True
                col[-1].append(True)
            if c['dynamic'] and not dynamic_body:
                if node not in driven:raise ValueError(f'{label}: 动态碰撞体需要所属模拟骨')
                dynamic.append([len(col),contacts(c['group_mask'],c['collision_mask'],[node])])
        else:
            raise ValueError(f'{label}: RC3.2 不支持此类型或其内侧约束')
        if c['dynamic'] and dynamic_body:
            end=col[-1][1]
            if node not in driven or end not in driven:
                raise ValueError(f'{label}: 动态碰撞体的挂点必须属于模拟节点')
            excluded={node,end}
            if end!=node:
                # The transverse capsule shares its endpoints with these two
                # chain segments. Neighbouring joints form its sewn topology.
                excluded.update(neighbours[node],neighbours[end])
            hits=contacts(c['group_mask'],c['collision_mask'],excluded)
            static=[]
            if kind!='PLANE' and not c['inside']:
                static=[i for i,target in enumerate(phys['colliders'],1)
                        if not target['dynamic'] and target['group_mask'] & c['collision_mask']
                        and c['group_mask'] & target['collision_mask']]
            if hits or static:
                entry=[len(col),hits]
                if static:entry.append(static)
                if c['name'] in facing and static:
                    spec = facing[c['name']]
                    normal = spec['local_normal']
                    threshold = spec.get('min_dot', .5)
                    driver = spec['driver']
                    if driver not in names or names[driver] in driven:
                        raise ValueError(f'{label}: 动态碰撞方向参考骨必须由角色动画驱动')
                    source_node = bind(driver)
                    sources.add(source_node)
                    entry.append([source_node,*normal,threshold])
                dynamic.append(entry)
        sources.add(node)
    applied=[];targets={};physical_nodes=set(driven)
    authored_simulated={j['bone'] for ch in phys['chains'] for j in phys['joints'][
        ch['start']+(0 if ch['root_swing'] else 1):ch['start']+ch['count']]} if authored_v2 else set()
    if rules:
        for name,r in rules.items():
            if name not in names:continue
            node=bind(name)
            modern=r.get('version')==2
            if modern and name in authored_simulated and node not in physical_nodes:continue
            if modern:
                if node not in physical_nodes and flags[name]!=288:raise ValueError('衣物目标必须是可驱动自定义骨：'+name)
                if any(x not in names or x in authored_simulated and names[x] not in physical_nodes
                       for a,b,_ in r['inputs'] for x in (a,b)):
                    raise ValueError(f'{name}: 消费骨架缺少 V2 衣物规则所需的源骨、参考骨或模拟链')
            else:
                assert node not in driven and flags[name]==288, 'pose targets must be custom bones outside the simulated joints'
            driven[node]=name;targets[node]=1+len(applied)
            item=dict(mode=r.get('mode',2),influence=r.get('influence',1),axes=r['axes'],inputs=[[bind(a),bind(b),q] for a,b,q in r['inputs']])
            if modern:
                item['version']=2
                if node in physical_nodes:item['physical']=True
            applied.append(item)
    v2=any(r.get('version')==2 for r in applied)
    if v2:
        for node,index in targets.items():applied[index-1]['target']=node
    for r in applied:
        if r.get('version')!=2:
            for driver,reference,_ in r['inputs']:
                assert driver not in driven and reference not in driven, 'pose and physics control overlap'
    def parent_of(node):
        return 1+st.unpack_from('<H',u,tf+18+128*count+4*(node-1))[0]

    # A nested chain is posed in the simulated frame of its nearest owned
    # ancestor. A passive bone on the path contributes its live local pose.
    passive=set()
    by_name=dict(zip(selected,chains))
    if chains:
        owner={row[0][0]:i for i,ch in enumerate(chains)
               for row in ch['j'][0 if ch.get('root_swing') else 1:]}
        depths=[]
        for ch in chains:
            root=ch['j'][0][0][0]
            path=[];node=parent_of(root);seen={root}
            while 1<=node<=count and node not in seen:
                seen.add(node)
                if node in owner and 'attach' not in ch:
                    ch['attach']=node
                    passive.update(n for n in path if n not in driven)
                    if root not in driven:
                        passive.add(root)
                path.append(node)
                node=parent_of(node)
            depths.append(len(path))
        if any('attach' in ch for ch in chains):
            selected=[name for _,name in sorted(zip(depths,selected),key=lambda pair:pair[0])]
            chains=[by_name[name] for name in selected]
    if v2:
        # Inputs under a driven parent inherit this tick's solver transforms.
        # Only external animation roots are read from the engine.
        inputs={n for r in applied for a,b,_ in r['inputs'] for n in (a,b)}
        for node in inputs | {parent_of(n) for n in driven}:
            path=[];cur=node
            while 1<=cur<=count and cur not in driven and cur not in passive:
                if cur in path:break
                path.append(cur);cur=parent_of(cur)
            if cur in driven or cur in passive:passive.update(path)
            elif node in inputs:sources.add(node)
    node_names={slot+1:name for name,slot,_ in rows}
    localbones=[];done=set()
    def visit(node):
        if node in done:return
        i=node-1;parent=parent_of(node)
        if parent in driven or parent in passive:visit(parent)
        else:sources.add(parent)
        local=st.unpack_from('<16f',u,tf+16+64*i)
        np.testing.assert_allclose(local[12:15],[1,1,1],atol=.0001)
        localbones.append([node,parent,list(local[9:12]),quaternion(np.array(local[:9]).reshape(3,3).T),targets.get(node,False),driven[node] if node in driven else node_names[node]])
        if node in passive:
            localbones[-1].append(True)
        done.add(node)
    for node in driven:visit(node)
    if v2:
        for node in sorted(passive):visit(node)
    definition=dict(chains=chains,cols=col,localBones=localbones,sources=sorted(sources-set(driven)-passive),rules=applied,count=count)
    recovery_names={ch['name'] for ch in phys['chains'] if ch.get('tail_recovery')}
    recovery=[i for i,name in enumerate(selected,1) if name in recovery_names and len(chains[i-1]['j'])>=3]
    if recovery:definition['tailRecovery']=recovery
    indices={id(ch):i for i,ch in enumerate(chains,1)}
    links=[]
    for link in phys.get('chain_links',[]):
        a=by_name.get(link['chain_a']);b=by_name.get(link['chain_b'])
        if a is None and b is None:continue
        if a is None or b is None:raise ValueError('链间约束需要两条骨链都在同一个目标骨架中')
        capsules=[]
        for cap in link['collisions']:
            i=cap['local_joint_index']
            ends=(a['j'][i][0][0],b['j'][i][0][0])
            capsules.append([i+1,cap['radius'],contacts(cap['group_mask'],cap['collision_mask'],ends)])
        links.append([indices[id(a)],indices[id(b)],link['coupling'],link['max_correction'],bool(link['flags']&1),capsules])
    if links:definition['links']=links
    if dynamic:definition['dynamic']=dynamic
    if dt!=1/60:definition['fixed_dt']=dt
    if extended or links or dynamic or any(ch.get('root_swing') or ch.get('attach') for ch in chains):
        definition['revision']=2

    if v2:
        definition.update(revision=3,poseVersion=2,poseChainOrder=pose_chain_order(chains,applied,localbones))
    if any('attach' in ch for ch in chains):
        definition['nested']=True
    assert definition['localBones'], 'no matching physics or pose rules'
    required=set(definition['sources'])|set(driven)
    for rule in applied:
        for src,ref,neutral in rule['inputs']:
            required.update([src,ref])
    definition['guards']=[[slot+1,name] for name,slot,_ in rows if slot+1 in required]
    return definition
