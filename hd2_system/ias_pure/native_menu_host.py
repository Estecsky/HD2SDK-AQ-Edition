"""Add selectable Dolly LOD0 draws to a native equipment Unit. Preserve its original draws and resource identity."""
import struct as st
import math
from contextlib import contextmanager
from contextvars import ContextVar
from .profile_common import hash32

def u(data, at): return st.unpack_from('<I', data, at)[0]
def put(data, at, v): st.pack_into('<I', data, at, v)
def ints(items): return st.pack('<%dI' % len(items), *items)
def pad(blob, align): blob.extend(bytes(-len(blob) % align))
def hashed(s): return hash32(s.encode())
def positions(data, offset):
    return [offset+u(data,offset+4+i*4) for i in range(u(data,offset))]

def blocks(data,field,next_field):
    p=u(data,field)
    offsets=positions(data,p)
    return [bytearray(data[a:b]) for a,b in zip(offsets,offsets[1:]+[u(data,next_field)])]

def table(blocks, ids=None, streams=False):
    n=len(blocks)
    raw=bytearray(ints([n]+[0]*n+(ids or [])+([0] if streams else [])))
    for i,block in enumerate(blocks):
        put(raw,4+i*4,len(raw));raw.extend(block)
        if streams:pad(raw,16)
    return raw

def lod0(data):
    groups=positions(data,u(data,48))
    if len(groups)>1:
        meshes=positions(data,u(data,100))
        keep=[]
        for g in groups:
            p=g+u(data,g+20)
            ids=st.unpack_from('<%dI'%u(data,p+8),data,p+12)
            if any(u(data,meshes[i]+36)&1 for i in ids):keep.append(g)
        groups=keep
    assert len(groups)==1
    group=groups[0];tier=group+u(data,group+20)
    assert u(data,tier+8)==1
    return u(data,tier+12)

def geometry(data):
    m=positions(data,u(data,100))[lod0(data)]
    draws=[st.unpack_from('<6I',data,m+u(data,m+124)+i*24) for i in range(u(data,m+120))]
    return m,draws

def has_art(data):
    if not u(data,48) or not u(data,u(data,48)):
        # An empty slot in the outfit can be a transform-only unit.
        if not u(data,100) or not any(
                vertices>2 and indices>2 for mesh in positions(data,u(data,100)) if u(data,mesh+36)&1
                for _,_,vertices,_,indices,_ in st.iter_unpack('<6I',data[mesh+u(data,mesh+124):mesh+u(data,mesh+124)+24*u(data,mesh+120)])):
            return False
    _,draws=geometry(data)
    return any(d[2]>2 and d[4]>2 for d in draws)

def expand_lod(stock,new_meshes):
    group=bytearray(stock[8:]); n=u(group,16);nf=u(group,12)
    assert u(stock,0)==1 and u(stock,4)==8 and 1<=nf<=4
    offsets=[u(group,20+4*i) for i in range(n+nf)]
    raw=bytearray(group[:offsets[0]])
    for i,(a,b) in enumerate(zip(offsets,offsets[1:]+[len(group)])):
        put(raw,20+4*i,len(raw))
        part=bytearray(group[a:b])
        if i<n:
            count=u(part,8);assert len(part)==12+4*count
            put(part,8,count+len(new_meshes));part.extend(ints(new_meshes))
        else:
            bounds=st.unpack_from('<6f',part)
            lo=[min(-3.,v) for v in bounds[:3]];hi=[max(3.,v) for v in bounds[3:]]
            st.pack_into('<7f',part,0,*lo,*hi,math.dist(lo,hi)/2)
        raw+=part
    return stock[:8]+raw

def material_dict(d):
    at=u(d,112);n=u(d,at)
    slots=st.unpack_from('<%dI'%n,d,at+4);ids=st.unpack_from('<%dQ'%n,d,at+4+4*n)
    assert all(dict(zip(slots,ids))[s]==i for s,i in zip(slots,ids))
    return list(slots),list(ids)

_weight_cache = ContextVar('ias_preview_weight_cache')


@contextmanager
def weight_cache():
    token = _weight_cache.set({})
    try:
        yield
    finally:
        _weight_cache.reset(token)


def active_nodes(target,d,gpu,m,groups,pal,palette):
    cache = _weight_cache.get()
    if target in cache:
        return cache[target]
    import numpy as np
    src=positions(d,u(d,92))[u(d,m+60)]
    off=0;fields={}
    sizes={0:4,1:8,2:12,3:16,4:4,30:4,28:4,35:8,33:4}
    for j in range(u(d,src+328)):
        ty,fmt,idx=st.unpack_from('<3I',d,src+8+j*20)
        if fmt not in sizes or (ty in (6,7) and idx):return set(pal)
        fields[ty]=fmt,off;off+=sizes[fmt]
    if fields.get(6,(None,))[0]!=28 or fields.get(7,(None,))[0] not in (0,35):return set(pal)
    v,vs,io,isz=st.unpack_from('<4I',d,src+416);nv=u(d,src+352);ni=u(d,src+392)
    stride=u(d,src+356);assert off==stride
    idx=np.ndarray((nv,4),dtype='u1',buffer=gpu,offset=v+fields[6][1],strides=(stride,1))
    scalar=fields[7][0]==0
    wt=np.ndarray((nv,1 if scalar else 4),dtype='<f4' if scalar else '<f2',buffer=gpu,offset=v+fields[7][1],strides=(stride,4 if scalar else 2))
    wi=isz//ni;assert wi in (2,4)
    triangles=np.frombuffer(gpu,'<u'+str(wi),ni,io); mp=u(palette,12); result=set()
    for mi,vo,vc,ind,ic,group in groups:
        if not ic:continue
        assert group<u(palette,mp)
        used=np.unique(triangles[ind:ind+ic]);assert max(used)<vc
        used=used.astype('i8')+vo;assert max(used)<nv
        w=wt[used];assert np.isfinite(w).all() and (w>=0).all()
        slots=np.unique(idx[used] if scalar else idx[used][w!=0]);ofs,ct=st.unpack_from('<II',palette,mp+4+8*group)
        assert len(slots) and max(slots)<ct
        for i in slots:result.add(pal[u(palette,mp+ofs+4*int(i))])
    assert result
    cache[target] = result
    return result

class Host:
    def __init__(self,namespace,key,d,gpu):
        self.namespace=namespace
        self.key=key;self.d=d;self.gpu=bytearray(gpu)
        graph_end=(u(d,52)+16+136*u(d,u(d,52))+15)//16*16
        assert u(d,48)<u(d,52)<graph_end<=u(d,88)<u(d,92)<u(d,100)<u(d,112)<u(d,96)
        assert all(u(d,f)<u(d,48) or u(d,f)>=graph_end for f in (56,60,64,76,80,84)),[u(d,f) for f in (48,52,56,60,64,76,80,84,88)]
        self.meshes=blocks(d,100,112);self.palettes=blocks(d,88,92)
        self.streams=blocks(d,92,100)
        p=u(d,92);n=u(d,p);self.stream_ids=list(st.unpack_from('<%dI'%n,d,p+4+4*n))
        # Each stream descriptor ends at byte 448. Some source records have extra inter-record alignment.
        for stream in self.streams:assert len(stream)>=448
        self.streams=[s[:448] for s in self.streams]
        self.slots,self.ids=material_dict(d)
        self.mesh_ids=[u(m,40) for m in self.meshes]
        self.oldmesh=len(self.meshes)
        self.oldnodes=u(d,u(d,52));self.newnodes=[]
        self.used=set(st.unpack_from('<%dI'%self.oldnodes,d,u(d,52)+16+132*self.oldnodes))
        self.info={'stock':self.oldmesh,'banks':{}}
        self.info['_usedStock']={}
        for j,m in enumerate(positions(d,u(d,100))):
            if not u(d,m+36)&3:continue
            k=u(d,m+56)
            if k>=len(self.palettes):continue
            pal=self.palettes[k];p=u(pal,8);real=st.unpack_from('<%dI'%u(pal,0),pal,p)
            draws=[st.unpack_from('<6I',d,m+u(d,m+124)+24*i) for i in range(u(d,m+120))]
            try:used=active_nodes(('stock',key,j),d,gpu,m,draws,real,pal)
            except (AssertionError,ValueError,IndexError,ZeroDivisionError):used=set(real)
            self.info['_usedStock'].setdefault(k,set()).update(used)
    def append(self,target,d,gpu):
        if not has_art(d):
            self.info['banks'][target]={'mesh':0};return
        m,groups=geometry(d)
        palette_index=u(d,m+56);stream_index=u(d,m+60)
        palette=blocks(d,88,92)[palette_index]
        count=u(palette,0);n=u(palette,8)
        pal=list(st.unpack_from('<%dI'%count,palette,n))
        nodes=sorted(active_nodes(target,d,gpu,m,groups,pal,palette)|{u(d,m+44),u(d,m+48)})
        donor_count=u(d,u(d,52))
        assert min(nodes)>=0 and max(nodes)<donor_count
        base=self.oldnodes+len(self.newnodes)
        remap={node:base+j for j,node in enumerate(nodes)}
        names=[hashed(self.namespace+'/menu/'+self.key+'/'+target+'/%d'%node) for node in nodes]
        assert not self.used.intersection(names) and len(names)==len(set(names))
        self.used.update(names);self.newnodes.extend(names)
        self.info['banks'][target]={'mesh':len(self.meshes)+1,'start':base+1,'nodes':[node+1 for node in nodes]}
        st.pack_into('<%dI'%count,palette,n,*[remap.get(node,base) for node in pal])
        idx=len(self.palettes);self.palettes.append(palette)
        source=positions(d,u(d,92))[stream_index];stream=bytearray(d[source:source+448])
        v0,vs,i0,isz=st.unpack_from('<4I',stream,416)
        stride=u(stream,356); nv=u(stream,352);ni=u(stream,392)
        span=nv*stride
        assert ni>0 and isz%ni==0 and v0+vs<=len(gpu) and i0+isz<=len(gpu)
        assert span<=vs<span+16 or (vs==span+16 and i0==v0+vs and bytes(gpu[v0+span:i0])==bytes(16))
        width=isz//ni; assert width in (2,4)
        assert all(row[1]+row[2]<=nv and row[3]+row[4]<=ni for row in groups)
        firstv=min(row[1] for row in groups)
        endv=max(row[1]+row[2] for row in groups)
        neededi=max(row[3]+row[4] for row in groups)
        pad(self.gpu,16);newv=len(self.gpu);self.gpu.extend(gpu[v0+firstv*stride:v0+endv*stride])
        pad(self.gpu,16);newi=len(self.gpu);self.gpu.extend(gpu[i0:i0+neededi*width])
        put(stream,352,endv-firstv);put(stream,392,neededi)
        st.pack_into('<4I',stream,416,newv,newi-newv,newi,neededi*width)
        end=u(d,m+124)+24*len(groups);mesh=bytearray(d[m:m+end])
        if firstv:
            for j,draw in enumerate(groups):
                put(mesh,u(mesh,124)+24*j+4,draw[1]-firstv)
        meshname=names[nodes.index(u(d,m+48))]
        self.info.setdefault('signature',self.namespace+'/menu/'+self.key+'/'+target+'/%d'%u(d,m+48))
        put(mesh,40,meshname);put(mesh,44,remap[u(d,m+44)]);put(mesh,48,remap[u(d,m+48)])
        put(mesh,56,idx);put(mesh,60,len(self.streams))
        self.stream_ids.append(meshname);self.streams.append(stream)
        slots,ids=material_dict(d);lookup=dict(zip(slots,ids))
        for j in range(u(mesh,104)):
            at=u(mesh,108)+4*j;old=u(mesh,at);mid=lookup[old]
            slot=hashed((self.namespace+'/menu/material/%016x')%mid)
            if slot in self.slots: assert dict(zip(self.slots,self.ids))[slot]==mid
            else:self.slots.append(slot);self.ids.append(mid)
            put(mesh,at,slot)
        self.mesh_ids.append(meshname);self.meshes.append(mesh)
    def finish(self):
        d=self.d;nt=self.oldnodes;k=len(self.newnodes);tf=u(d,52)
        assert nt+k < 512
        self.info['total']=len(self.meshes);self.info['nodeCount']=nt+k
        # Flat children of the native root. Their zero bind scale keeps them collapsed until a menu pose is published.
        loc=st.pack('<16f',1,0,0,0,1,0,0,0,1,0,0,0,.00001,.00001,.00001,0)
        world=st.pack('<16f',.00001,0,0,0,0,.00001,0,0,0,0,.00001,0,0,0,0,1)
        graph=bytearray(d[tf:tf+16]);put(graph,0,nt+k)
        for width,new in [(64,loc*k),(64,world*k),(4,st.pack('<HH',1,0)*k),(4,ints(self.newnodes))]:
            at=tf+16 if len(graph)==16 else start
            graph+=d[at:at+nt*width]+new;start=at+nt*width
        assert len(graph)==16+136*(nt+k)
        a=u(d,112);base_end=a+4+12*u(d,a)
        raw=bytearray(d[:u(d,48)])
        def start_at(field):put(raw,field,len(raw))
        start_at(48)
        lod=d[u(d,48):tf];gs=positions(lod,0);newmeshes=list(range(self.oldmesh,len(self.meshes)))
        if len(gs)==1: raw+=expand_lod(lod,newmeshes)
        else:
            chunks=[];draw_groups=0
            for a,b in zip(gs,gs[1:]+[len(lod)]):
                group=lod[a:b];p=u(group,20)
                mi=st.unpack_from('<%dI'%u(group,p+8),group,p+12)
                if any(u(self.meshes[i],36)&1 for i in mi):
                    draw_groups+=1;group=expand_lod(ints([1,8])+group,newmeshes)[8:]
                chunks.append(group)
            assert draw_groups==1
            raw+=table(chunks)
        pad(raw,16)
        start_at(52);raw+=graph;pad(raw,16)
        orig=(tf+16+136*nt+15)//16*16;delta=len(raw)-orig
        for field in (56,60,64,76,80,84):
            if u(d,field)>=orig:put(raw,field,u(d,field)+delta)
        raw.extend(d[orig:u(d,88)])
        start_at(88);raw+=table(self.palettes);pad(raw,16)
        start_at(92);raw+=table(self.streams,self.stream_ids,True);pad(raw,16)
        start_at(100);raw+=table(self.meshes,self.mesh_ids)
        start_at(112);raw+=ints([len(self.slots)]+self.slots)+st.pack('<%dQ'%len(self.ids),*self.ids)
        raw+=d[base_end:u(d,96)];pad(raw,16);start_at(96);raw+=d[u(d,96):]
        assert u(d,u(d,96))==self.oldmesh
        put(raw,u(raw,96),len(self.meshes))
        return bytes(raw),bytes(self.gpu),self.info


IDENTITY_LOCAL = st.pack('<16f',1,0,0,0,1,0,0,0,1,0,0,0,1,1,1,0)
PARK_LOCAL = st.pack('<16f',1,0,0,0,1,0,0,0,1,0,0,-4,.00001,.00001,.00001,0)
PARK_WORLD = st.pack('<16f',.00001,0,0,0,0,.00001,0,0,0,0,.00001,0,0,0,-4,1)

def extend_stock_rig(namespace, key, data, info):
    original=bytes(data)
    edited=bytearray(data)
    native=positions(edited,u(edited,100))[:info['stock']]
    palettes=positions(edited,u(edited,88))
    graph=u(edited,52)
    count=u(edited,graph)
    assert count==info['nodeCount']
    draw_indices=set()
    other_indices=set()
    for m in native:
        idx=u(edited,m+56)
        if u(edited,m+36)&3:    # draw and shadow meshes; the other meshes include occlusion volumes
            assert idx<len(palettes)
            draw_indices.add(idx)
        elif idx<len(palettes):
            other_indices.add(idx)
    assert draw_indices and not draw_indices.intersection(other_indices)
    references=[];weighted=info.pop('_usedStock')
    for idx in sorted(draw_indices):
        p=palettes[idx]
        start=p+u(edited,p+8)
        references += [start+4*j for j in range(u(edited,p)) if u(edited,start+4*j) in weighted[idx]]
    parents=sorted({u(edited,offset) for offset in references})
    assert parents and all(0<=i<count for i in parents)
    redirect={node:count+1+j for j,node in enumerate(parents)}
    for offset in references:
        put(edited,offset,redirect[u(edited,offset)])
    local_end=graph+16+64*count
    world_end=local_end+64*count
    hierarchy_end=world_end+4*count
    hash_end=hierarchy_end+4*count
    names=[hashed(f'{namespace}/stock_visibility/{key}/{name}') for name in ['park',*parents]]
    assert len(set(names))==len(names) and not set(names).intersection(st.unpack_from(f'<{count}I',edited,hierarchy_end))
    # Park is a child of the equipment root. Each extra skin joint is an identity child of the original joint at rest.
    assert edited[local_end:local_end+64]==st.pack('<16f',1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1)
    added=len(names)
    block=bytearray(edited[graph:graph+16])
    put(block,0,count+added)
    block+=edited[graph+16:local_end]+PARK_LOCAL+IDENTITY_LOCAL*len(parents)
    block+=edited[local_end:world_end]+PARK_WORLD
    for parent in parents:block+=edited[local_end+64*parent:local_end+64*(parent+1)]
    block+=edited[world_end:hierarchy_end]+st.pack('<HH',1,0)
    for parent in parents:block+=st.pack('<HH',1,parent)
    block+=edited[hierarchy_end:hash_end]+st.pack(f'<{added}I',*names)
    next_section=(hash_end+15)//16*16
    assert next_section<=u(edited,88)
    result=bytearray(edited[:graph])+block
    result+=bytes(-len(result)%16)
    delta=len(result)-next_section
    result+=edited[next_section:]
    for field in (48,52,56,60,64,76,80,84,88,92,96,100,112):
        if u(edited,field)>=next_section:put(result,field,u(edited,field)+delta)
    assert count+added<=256 and len(result)==len(original)+delta
    info.update(nodeCount=count+added,park=count+1,stockBegin=count+2,stockParents=[p+1 for p in parents])
    return bytes(result)
