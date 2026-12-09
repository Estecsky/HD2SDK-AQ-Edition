"""Compile standard-bone retargets from matching full IAS rig members and the model being packed."""
import json
import struct
import zlib
import numpy as np
from .profile_common import hash32,quaternion

def textname(raw):return raw.split(bytes(1))[0].decode()

def matrix(values):
    result=np.eye(4)
    result[:3]=np.array(values).reshape(3,4)
    return result

def literal(value):return json.dumps(value,ensure_ascii=False,allow_nan=False)

def compile_rigs(z,members,private,active,donor,static=(),shared_rows=None):
    profiles={k:[] for k in sorted(active)}
    ops=[];lookup={};samples={};seen=set();grips={}
    for path in members:
        data=z.read(path)
        magic,version,hs,n,count,crc,_=struct.unpack_from('<8s6I',data)
        assert magic==b"HD2IRG1\0" and version==1
        assert zlib.crc32(data[hs:])==crc
        pos=hs+n*120
        src=list(struct.iter_unpack('<64siI12f',data[hs:pos]));sg=[]
        for row in src:
            sg.append((sg[row[1]] if row[1]>=0 else np.eye(4))@matrix(row[3:]))
        selected_profiles=set()
        for j in range(count):
            uid,n,tail,*_=struct.unpack_from('<QIIiII',data,pos);pos+=28
            rows=list(struct.iter_unpack('<64siiIIf12f',data[pos:pos+n*132]));pos+=n*132+tail
            key=private.get(f'{uid:016x}')
            if key not in active:continue
            if shared_rows:rows=shared_rows.get((path,uid),rows)
            selected_profiles.add(j)
            if key in seen:raise ValueError(f"duplicate full rig for {key}")
            seen.add(key)
            u=donor(key)[0];t=struct.unpack_from('<I',u,52)[0];nn=struct.unpack_from('<I',u,t)[0]
            tg=[];basis=[]; chain=[];check=[]
            for i,row in enumerate(rows):
                nm=textname(row[0]);p,si,slot,flags,scale=row[1:6]
                target=(tg[p] if p>=0 else np.eye(4))@matrix(row[6:])
                tg.append(target);corr=np.linalg.solve(sg[si],target);basis.append(corr)
                if flags!=1057:continue
                assert nm==textname(src[si][0]) and 0<=slot<nn
                assert struct.unpack_from("<I",u,t+16+132*nn+4*slot)[0]==hash32(nm.encode())
                packed_global=np.frombuffer(u,'<f4',16,t+16+64*(nn+slot)).reshape(4,4).T
                np.testing.assert_allclose(packed_global,target,atol=2e-5)
                if nm in ('boss','root'):
                    chain.append([slot+1,nm,0,corr.T[:,:3].flatten().tolist()])
                else:
                    assert p>=0 and rows[p][4]==1057
                    engine_parent=struct.unpack_from('<2H',u,t+16+128*nn+slot*4)[1]
                    assert engine_parent==rows[p][3]
                    local=np.frombuffer(u,'<f4',16,t+16+64*slot)
                    np.testing.assert_allclose(local[9:12],matrix(row[6:])[:3,3],atol=4e-6)
                    pn=textname(rows[p][0]);op=[pn,quaternion(basis[p][:3,:3].T),quaternion(corr[:3,:3])]
                    signature=(nm,literal(op))
                    if signature not in lookup:
                        ops.append(op);lookup[signature]=len(ops)
                    chain.append([slot+1,nm,lookup[signature]])
                check.append((nm,slot+1,p,si,target,sg[si],matrix(row[6:])))
            profiles[key]=chain;samples[key]=check

        if data[pos:pos+8]==b'HD2GRIP1':
            number,reserved=struct.unpack_from('<II',data,pos+8)
            assert not reserved and len(data)-pos==16+64*number
            for profile,_,side,reserved,*values in struct.iter_unpack('<4I12f',data[pos+16:]):
                assert profile<count
                if profile not in selected_profiles:continue
                assert side in (0,1) and reserved==0
                mat=matrix(values);name=('r','l')[side]
                val=[quaternion(mat[:3,:3]),mat[:3,3].tolist()]
                if name in grips:np.testing.assert_allclose(np.concatenate(val),np.concatenate(grips[name]),atol=1.e-5)
                grips[name]=val
        else:assert pos==len(data)
    if set(active)-seen-set(static):
        raise ValueError(f"missing full rig; confirm static units explicitly: {sorted(set(active)-seen-set(static))}")
    names={'hips'}|{s+n for s in ('r_','l_') for n in ('thigh','knee','foot')}
    gait={}
    for rows in samples.values():
        for name,_,_,_,target,source,local in rows:
            if name in names:
                if name in gait:np.testing.assert_allclose(gait[name][0],target,atol=3.e-6)
                else:gait[name]=(target,source,local)
    rig={}
    if set(gait)==names:
        for name,(target,source,local) in gait.items():
            rig[name]=[quaternion(np.linalg.solve(source,target)[:3,:3]),local[:3,3].tolist(),abs(target[0,3]-gait['hips'][0][0,3])]
    return dict(operations=ops,profiles=profiles,gait=rig,author_grips=grips)
