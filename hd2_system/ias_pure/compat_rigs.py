"""Handle legacy local translations only if the independent bind matrices agree."""
import struct as s
import zlib
from collections import defaultdict
import numpy as np
from .ias_retarget import matrix,compile_rigs,hash32
from .pose_rest import read_rest

def canonical_joints(archive, member, sources):
    if not member.endswith('.consumers.rigbin'):
        return {}
    path = member.removesuffix('.consumers.rigbin') + '.canonical.rigbin'
    if path not in archive.namelist():
        return {}
    data = archive.read(path)
    magic, version, pos, ns, count, crc, _ = s.unpack_from('<8s6I', data)
    if (magic != b'HD2IRG1\0' or version != 1 or count != 1 or
            data[pos:pos+120*ns] != sources or zlib.crc32(data[pos:]) != crc):
        return {}
    pos += 120*ns
    _, n, *_ = s.unpack_from('<QIIiII', data, pos)
    rows = list(s.iter_unpack('<64siiIIf12f', data[pos+28:pos+28+n*132]))
    result = {r[0]: (r, rows[r[1]][0]) for r in rows if r[1] >= 0 and r[4] == 1057}
    return result


def restore_shared_parents(rows, template, unit, tf, nn):
    """Restore a single collapsed edge from the matching canonical rig and native bind hierarchy."""
    parents = tf+16+nn*128
    def parent(node):
        return s.unpack_from('<HH', unit, parents+4*node)[1]
    def world(node):
        return np.frombuffer(unit, '<f4', 16, tf+16+64*(nn+node)).reshape(4,4).T
    def matches(node, local):
        native = np.frombuffer(unit, '<f4', 16, tf+16+64*node)
        return (np.allclose(native[:9].reshape(3,3).T, local[:3,:3], atol=3e-5, rtol=1e-7)
                and np.allclose(native[9:12], local[:3,3], atol=4e-6, rtol=1e-7)
                and np.allclose(native[12:15], 1, atol=3e-5, rtol=1e-7)
                and np.allclose(world(parent(node)) @ local, world(node), atol=3e-5, rtol=1e-7))

    gaps = {}
    named = {r[0] for r in rows}
    for i, row in enumerate(rows):
        name, p, source, node, flags = row[:5]
        if flags != 1057 or p < 0 or name.rstrip(b'\0') in (b'root', b'boss'):
            continue
        actual = parent(node)
        if actual == rows[p][3]:
            continue
        child, missing = template.get(name, (None, None))
        middle, ancestor = template.get(missing, (None, None))
        if child is None or middle is None or missing in named or child[2] != source:
            continue
        if not (actual < nn and parent(actual) == rows[p][3] and ancestor == rows[p][0]):
            continue
        native_id, = s.unpack_from('<I', unit, parents+4*nn+4*actual)
        if native_id != hash32(missing.rstrip(b'\0')):
            continue
        a, b = matrix(middle[6:]), matrix(child[6:])
        if matches(actual,a) and matches(node,b) and np.allclose(a@b, matrix(row[6:]), atol=3e-5, rtol=1e-7):
            gaps[i] = (middle, actual, child[6:])
    if not gaps:
        return rows
    expanded, indices, inserted = [], {}, {}
    for i, row in enumerate(rows):
        parent_index = indices[row[1]] if row[1] >= 0 else row[1]
        local = row[6:]
        if i in gaps:
            middle, actual, local = gaps[i]
            if actual not in inserted:
                inserted[actual] = len(expanded)
                expanded.append((middle[0], parent_index, middle[2], actual, *middle[4:]))
            parent_index = inserted[actual]
        indices[i] = len(expanded)
        expanded.append((row[0], parent_index, *row[2:6], *local))
    return expanded


def repair_units(archive,members,ids,active,records,unit_type,shared_rows=None):
    edits=0
    for member in members:
        b=archive.read(member);magic,version,pos,ns,n,crc,_=s.unpack_from('<8s6I',b)
        assert magic==b'HD2IRG1\0' and version==1 and zlib.crc32(b[pos:])==crc
        template=canonical_joints(archive,member,b[pos:pos+120*ns]) if shared_rows is not None else {}
        pos+=120*ns
        for _ in range(n):
            uid,num,tail,*_=s.unpack_from('<QIIiII',b,pos);pos+=28
            rows=list(s.iter_unpack('<64siiIIf12f',b[pos:pos+num*132]));pos+=num*132+tail
            target=ids.get(f'{uid:016x}')
            if target not in active:continue
            k=unit_type,int(target,16)
            unit,st,gpu=records[k];buf=None
            tf=s.unpack_from('<I',unit,52)[0];nn=s.unpack_from('<I',unit,tf)[0]
            if template:
                expanded=restore_shared_parents(rows,template,unit,tf,nn)
                if expanded is not rows:
                    rows=shared_rows[member,uid]=expanded
            glob=[]
            def packed(slot):
                return np.frombuffer(unit,'<f4',16,tf+16+(nn+slot)*64).reshape(4,4).T
            for r in rows:
                loc=matrix(r[6:]);p,si,slot,flags=r[1:5]
                glob.append((glob[p] if p>=0 else np.eye(4))@loc)
                name=r[0].split(b'\0')[0]
                if flags!=1057 or name in (b'root',b'boss'):continue
                assert 0<=slot<nn and 0<=p<len(glob)-1
                at=tf+16+slot*64
                old=np.frombuffer(unit,'<f4',16,at)
                if np.allclose(old[9:12],loc[:3,3],atol=4e-6,rtol=1e-7):continue
                par=rows[p][3]
                assert s.unpack_from('<I',unit,tf+16+nn*132+slot*4)[0]==hash32(name)
                assert par==s.unpack_from('<HH',unit,tf+16+nn*128+slot*4)[1]
                for actual,ref in [(packed(slot),glob[-1]),(packed(par),glob[p]),(old[:9].reshape(3,3).T,loc[:3,:3]),(old[12:15],[1,1,1])]:
                    if not np.allclose(actual,ref,rtol=1e-7,atol=3e-5):
                        raise ValueError(f'{target}/{name.decode()}: unit and authored rig differ beyond the local translation')
                if buf is None:buf=bytearray(unit)
                s.pack_into('<3f',buf,at+36,*loc[:3,3]);edits+=1
            if buf is not None:records[k]=buf,st,gpu
    return edits

def unit_rigs(z,members,ids,active,donor,static,shared_rows=None):
    reverse={v:k for k,v in ids.items()}
    profiles={};ops=[];sets={};lookup={};by_unit={}
    import json
    for key in sorted(active):
        rig=compile_rigs(z,members,ids,{key},donor,static,shared_rows)
        rest=read_rest(z,members,{reverse[key]},shared_rows)
        config=dict(rest=rest,gait=rig['gait'],grips=rig['author_grips'])
        token=json.dumps(config,sort_keys=True)
        if token not in lookup:
            i=str(len(sets)+1);lookup[token]=i;sets[i]=config
        by_unit[key]=lookup[token]
        chain=rig['profiles'][key]
        for row in chain:
            if row[2]:row[2]+=len(ops)
        profiles[key]=chain;ops.extend(rig['operations'])
    return dict(operations=ops,profiles=profiles,gait={},author_grips={},pose_rest={},unit_pose=dict(sets=sets,byUnit=by_unit))
