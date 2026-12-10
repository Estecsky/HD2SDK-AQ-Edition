"""Local authoring dependencies for the IAS profile exporter."""
from dataclasses import dataclass
from functools import cached_property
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

@dataclass
class RigMember:
    source_bytes: memoryview
    sources: tuple
    profiles: list
    grips: tuple

    @cached_property
    def source_frames(self):
        frames = []
        for row in self.sources:
            local = np.eye(4)
            local[:3] = np.asarray(row[3:]).reshape(3, 4)
            parent = frames[row[1]] if row[1] >= 0 else np.eye(4)
            frames.append(parent @ local)
        return frames


def parse_rig(data):
    view = memoryview(data)
    magic, version, pos, source_count, profile_count, crc, _ = st.unpack_from('<8s6I', view)
    if magic != b'HD2IRG1\0' or version != 1 or not 32 <= pos <= len(view) or zlib.crc32(view[pos:]) != crc:
        raise ValueError('rigbin 文件头或 CRC 无效')
    end = pos + source_count * 120
    if end > len(view):
        raise ValueError('rigbin 源骨表截断')
    source_bytes = view[pos:end]
    sources = tuple(st.iter_unpack('<64siI12f', source_bytes))
    profiles = []
    pos = end
    for _ in range(profile_count):
        uid, count, tail, _, _, flags = st.unpack_from('<QIIiII', view, pos)
        pos += 28
        end = pos + count * 132
        if end + tail > len(view):
            raise ValueError('rigbin 部件骨表截断')
        rows = tuple(st.iter_unpack('<64siiIIf12f', view[pos:end]))
        profiles.append((uid, flags, rows))
        pos = end + tail
    grips = ()
    if pos != len(view):
        if view[pos:pos+8] != b'HD2GRIP1':
            raise ValueError('rigbin 尾部格式无效')
        count, reserved = st.unpack_from('<II', view, pos + 8)
        if reserved or len(view) != pos + 16 + count * 64:
            raise ValueError('rigbin 持握数据长度无效')
        grips = tuple(st.iter_unpack('<4I12f', view[pos+16:]))
    return RigMember(source_bytes, sources, profiles, grips)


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
