"""Derive the body reference frames from the selected authored rig, in IAS model space."""
import struct,zlib
import numpy as np
from .profile_common import quaternion

def read_rest(archive,members,allowed=None,shared_rows=None):
    import re
    def matrix(row):
        m=np.eye(4);m[:3]=np.asarray(row).reshape(3,4);return m
    def name(b):return b.split(b'\0')[0].decode()
    def norm(v):return v/np.linalg.norm(v)
    refs={};female=False;foot_axes={}
    def accept(key):return key in ('chest','hips','spine','spine1','spine2') or bool(re.fullmatch(r'[lr]_(thigh|knee|foot|toe|ball|clavicle|shoulder|elbow|hand|hand_twist|shoulder_twist|(?:thumb|index|middle|ring|pinky)_finger[123])',key))
    for member in members:
        b=archive.read(member);magic,_,off,count,profiles,crc,_=struct.unpack_from('<8s6I',b)
        if magic!=b'HD2IRG1\0' or zlib.crc32(b[off:])!=crc:raise ValueError(member)
        source=[];names=[]
        for i in range(count):
            row=struct.unpack_from('<64siI12f',b,off);off+=120
            names.append(name(row[0]));source.append((source[row[1]] if row[1]>=0 else np.eye(4))@matrix(row[3:]))
        sg=dict(zip(names,source))
        for i in range(profiles):
            uid,n,tail,_,_,flags=struct.unpack_from('<QIIiII',b,off);off+=28
            rows=list(struct.iter_unpack('<64siiIIf12f',b[off:off+132*n]));off+=132*n+tail
            if allowed is not None and f'{uid:016x}' not in allowed:continue
            if shared_rows:rows=shared_rows.get((member,uid),rows)
            target=[];used={}
            for j,row in enumerate(rows):
                nm=name(row[0]);par,si=row[1:3]
                t=(target[par] if par>=0 else np.eye(4))@matrix(row[6:]);target.append(t)
                if row[4]!=1057 or not accept(nm):continue
                s=source[si];used[nm]=[quaternion(t[:3,:3]),t[:3,3].tolist(),quaternion(s[:3,:3]),s[:3,3].tolist(),False,False,name(rows[par][0]) if par>=0 else False]
            for nm,val in used.items():
                if nm in refs and not np.allclose(np.array(refs[nm][1]),val[1],atol=2e-4):
                    raise ValueError(f'incompatible rest positions for {nm}; build each independently authored skeleton separately')
                refs[nm]=val
            if flags&12==8 and 'l_foot' in used:
                female=True
                for side in ('l_','r_'):
                    if side+'toe' in sg and side+'ball' in sg:
                        axis=sg[side+'toe'][:3,3]-sg[side+'ball'][:3,3]
                        if side in foot_axes and not np.allclose(foot_axes[side],axis,atol=2e-4):
                            raise ValueError('所选骨架的脚趾方向不同，请分别制作模型。')
                        foot_axes[side]=axis
    legs={'hips'}|{s+x for s in ('l_','r_') for x in ('foot','thigh','knee')}
    if female and legs<=refs.keys() and len(foot_axes)==2:
        sr=lambda n: np.array(refs[n][3])
        ar=lambda n: np.array(refs[n][1])
        across=sr('r_thigh')-sr('l_thigh')
        if np.linalg.norm(across)<1e-5:return refs
        right=norm(across)
        front=foot_axes['l_']+foot_axes['r_']
        projected=front-right*(front@right)
        if np.linalg.norm(projected)<1e-5:return refs
        forward=norm(projected)
        refs.update(right=right.tolist(),forward=forward.tolist())
        for side in ('l_','r_'):
            t,k,f=[side+x for x in ('thigh','knee','foot')]
            refs[f][4]=foot_axes[side].tolist()
            source_lane=(sr(f)-sr('hips'))@right
            if abs(source_lane)<1e-6:continue
            ratio=((ar(f)-ar('hips'))@right)/source_lane
            reach=lambda fn:np.linalg.norm(fn(k)-fn(t))+np.linalg.norm(fn(f)-fn(k))
            if .01<=ratio<=100 and min(reach(sr),reach(ar))>=1e-5:
                v=np.clip((.95-ratio*reach(sr)/reach(ar))/.45,0,1)
                refs[f][5]=[float(ratio),float(v*v*(3-2*v))]
    return refs
