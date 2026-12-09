"""First-person finger chains needed by each private mesh, across all draws."""
import re
import struct
from .native_menu_host import active_nodes, blocks, positions, u
from .profile_common import LUA, hash64
from .model_profile import PREFIX


def chains(target, unit, gpu, rows, records):
    # A model-owned physics script can read transforms independently of skinning.
    if (LUA, hash64((PREFIX+target).encode())) in records:
        return None
    transform=u(unit,52); count=u(unit,transform)
    if not count:
        return None
    palettes=blocks(unit,88,92)
    needed=set()
    for i,m in enumerate(positions(unit,u(unit,100))):
        needed.update((u(unit,m+44),u(unit,m+48)))
        draws=[struct.unpack_from('<6I',unit,m+u(unit,m+124)+24*j) for j in range(u(unit,m+120))]
        if not any(d[4] for d in draws):
            continue
        pal=palettes[u(unit,m+56)]
        nodes=struct.unpack_from('<%dI'%u(pal,0),pal,u(pal,8))
        needed.update(active_nodes(('fp',target,i),unit,gpu,m,draws,nodes,pal))
    # Keep attachment and custom descendants even when not skinned themselves.
    # Unknown nodes may be read by effects. Only prune known, unused standard chains.
    standard={r[0]-1 for r in rows}
    needed.update(set(range(count))-standard)
    seen=set()
    for node in needed:
        while node not in seen and node!=65535:
            if not 0<=node<count:
                return None
            seen.add(node)
            node=struct.unpack_from('<HH',unit,transform+16+128*count+4*node)[1]
    keep={}
    for slot,name,*_ in rows:
        match=re.fullmatch(r'([lr]_(?:thumb|index|middle|ring|pinky))_finger[123]',name)
        if match and slot-1 in seen:
            keep[match[1]]=True
    return keep


def masks(profiles, donor, records):
    result={}
    for key,rows in profiles.items():
        if not any('_finger' in row[1] for row in rows):
            continue
        try:
            data,gpu=donor(key)
            mask=chains(key,data,gpu,rows,records)
        except (ValueError,AssertionError,IndexError,ZeroDivisionError,struct.error,OverflowError):
            mask=None
        if mask is not None:
            result[key]=mask
    return result
