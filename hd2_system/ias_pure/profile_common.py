"""Local authoring dependencies for the IAS profile exporter."""
import json
import struct as st
import zlib
import numpy as np
from ...stingray.hash import murmur32_hash as hash32, murmur64_hash as hash64
from .physics_reader import parse as parse_phys

LUA=0xa14e8dfa2cd117e2
UNIT=0xe0a48d0be9a7453f
ROW=st.Struct('<7Q6I')
STEM='9ba626afa44a3aa3.patch_0'

def asrig(b):
    _,_,o,ns,n,crc,_=st.unpack_from('<8s6I',b)
    assert zlib.crc32(b[o:])==crc
    o+=120*ns
    out={}
    for i in range(n):
        uid,count,extra,*_=st.unpack_from('<QIIiII',b,o);o+=28
        raw=list(st.iter_unpack('<64siiIIf12f',b[o:o+count*132]));o+=count*132+extra
        out[uid]=[(r[0].split(bytes(1))[0].decode(),r[3],r[4]) for r in raw]
    return out
def quaternion(rotation):
    r=rotation
    x,y,z,w=np.linalg.eigh(np.array([
        [r[0,0]-r[1,1]-r[2,2], r[0,1]+r[1,0],r[0,2]+r[2,0],r[2,1]-r[1,2]],
        [r[0,1]+r[1,0],r[1,1]-r[0,0]-r[2,2],r[1,2]+r[2,1],r[0,2]-r[2,0]],
        [r[0,2]+r[2,0],r[1,2]+r[2,1],r[2,2]-r[0,0]-r[1,1],r[1,0]-r[0,1]],
        [r[2,1]-r[1,2],r[0,2]-r[2,0],r[1,0]-r[0,1],np.trace(r)]]))[1][:,-1]
    sign=1 if w>=0 else -1
    return [round(float(v*sign),10) for v in (x,y,z,w)]
def literal(v):
    if isinstance(v,dict):return '{'+','.join('['+literal(k)+']='+literal(x) for k,x in v.items())+'}'
    if isinstance(v,(list,tuple)):return '{'+','.join(literal(x) for x in v)+'}'
    return json.dumps(v,ensure_ascii=False,allow_nan=False)
