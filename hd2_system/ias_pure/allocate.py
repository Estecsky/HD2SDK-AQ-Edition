from .native_menu_host import Host,extend_stock_rig,has_art
from .rc64_model import target_sets
from collections import defaultdict
def allocate(namespace,model,routes,archives,catalog,read_stock,read_private,certify_shared):
    owners=defaultdict(set)
    for c in catalog['stock_contracts']:
        for r in c['recipes']:
            for p in r['parts']:owners[p['resource']].add(c['archive'])
    variants=target_sets(model,routes);out={};native={'hosts':{},'owner':{}}
    for d,arc in archives.items():
        membership=defaultdict(set)
        for shape,keys in model['shapes'][d].items():
            for key in keys:membership[key].add(shape)
        for presence in set(tuple(sorted(x)) for x in membership.values()):
            keys=sorted(k for k in membership if tuple(sorted(membership[k]))==presence)
            src=[k for k in keys if any(has_art(read_private(t)[0]) for t in variants[k])]
            if not src:continue
            pool=[k for k in keys if owners[k]=={arc} or certify_shared(k,owners[k],arc)]
            # One selected mesh per host. Different choices of the same source can use separate hosts.
            taken=set()
            def preview(h,targets):
                host=Host(namespace,h,*read_stock(arc,h))
                for t in targets:host.append(t,*read_private(t))
                u,g,info=host.finish()
                return extend_stock_rig(namespace,h,u,info),g,info
            cache={}
            def candidate(h,targets):
                key=h,tuple(targets)
                if key not in cache:
                    try:preview(h,targets);cache[key]=True
                    except (AssertionError,IndexError,ValueError,ZeroDivisionError):cache[key]=False
                return cache[key]
            def solve(sets):
                opts={ts:sorted((h for h in pool if candidate(h,ts)),key=lambda h:(len(owners[h])!=1,len(owners[h]),h!=k,h)) for k,ts in sets}
                assigned={}
                def place(ts,vis):
                    for h in opts[ts]:
                        if h in vis:continue
                        vis.add(h)
                        if h not in assigned or place(assigned[h],vis):
                            assigned[h]=ts;return True
                    return False
                for ts in sorted(opts,key=lambda x:len(opts[x]),reverse=True):
                    if not place(ts,set()):return None
                return assigned
            sets=[(k,tuple(sorted(variants[k]))) for k in src]
            ans=solve(sets)
            while ans is None:
                options=[(len(v),ix) for ix,(k,v) in enumerate(sets) if sum(has_art(read_private(t)[0]) for t in v)>1]
                if not options:raise ValueError(f'{d}/{presence}: no suitable stock unit for {sets}; {len(pool)} hosts verified. For shared parts supply original peer variants, or choose another preview host.')
                _,ix=max(options);k,v=sets.pop(ix);arts=[t for t in v if has_art(read_private(t)[0])];rest=[t for t in v if t not in arts]
                sets.extend([(k,tuple(arts[:len(arts)//2]+rest)),(k,tuple(arts[len(arts)//2:]))])
                ans=solve(sets)
            for h,targets in ans.items():
                u,g,info=preview(h,targets)
                assert h not in native['hosts']
                native['hosts'][h]=info;out.setdefault(arc,{})[h]=(u,g)
                for t in targets:
                    assert t not in native['owner'];native['owner'][t]=h
    assert native['hosts']
    return out,native
