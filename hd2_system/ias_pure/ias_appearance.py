"""Read free_parts and isolation records without flattening repeated keys like an INI dictionary."""
from .rc64_model import target_sets


def domain_name(value):
    if value not in ('body','armor','armour','helmet','head'):
        raise ValueError(f'unknown IAS domain {value}')
    return 'head' if value in ('helmet','head') else 'body'


def manifest(archive, path):
    rows=[]
    for line in archive.read(path).decode('utf-8-sig').splitlines():
        line=line.strip()
        if line and not line.startswith((';','#')):
            key,value=line.split('=',1)
            rows.append((key.strip(),value.strip()))
    return rows


def fid(value):
    value=value.strip()
    if not value.lower().startswith('0x') or len(value)!=18:
        raise ValueError(f'invalid IAS unit/archive ID: {value}')
    return f'{int(value,16):016x}'


def body_groups(rows, fields, base, routes, private_ids):
    """Translate an authored group into one F4 choice that changes all its parts together."""
    base_group = fields['body_base_group']
    group_ids = [base_group] + [v for k,v in rows if k=='body_group']
    choices = {g:dict(id=g,label=g,routes={}) for g in group_ids}
    if len(choices)!=len(group_ids):
        raise ValueError('身体配色组 ID 重复')
    parts, variants = {}, {}
    for k,v in rows:
        if k=='body_part':
            part, source, _, _ = v.split(',')
            parts[part] = fid(source)
        elif k=='body_option':
            part, option, source, target = v.split(',')
            variants[part,option] = (fid(source),fid(target))
        elif k in ('body_base_group_display_name','body_group_display_name'):
            group, label = v.split(',',1)
            choices[group]['label'] = label
    # Older manifests may refer to the stock unit or to the author's isolated default.
    sources = {}
    for stock,(default,domain) in routes.items():
        if domain=='body':
            for key in {stock,base[stock]}:
                sources.setdefault(key,[]).append(stock)
    defaults = {}
    for source in parts.values():
        for stock in sources[source]:
            defaults[stock] = routes[stock][0]
    for choice in choices.values():
        choice['routes'] = defaults.copy()
    refs = set()
    for k,v in rows:
        if k=='body_group_member':
            group,part,option = v.split(',')
            source,target = variants[part,option]
            if source!=parts[part]:
                raise ValueError(f'身体配色 {group} 的部件与选项来源不一致：{part}')
            for stock in sources[source]:
                choices[group]['routes'][stock] = routes[stock][0] if target==source else private_ids[target]
        elif k=='rig_profile':
            domain,part,option = v.split(',')
            if domain=='body':
                source,target = variants[part,option]
                if target==source:
                    refs.update(base[s] for s in sources[source])
                else:
                    refs.add(target)
    return dict(id=fields['manifest_id'],label='身体外观',default=base_group,options=list(choices.values())),refs


def appearance(archive, private_ids, selections):
    """selections maps each supported domain to (archive ID, equipment key) in normalized lower hex."""
    routes,base={},{}
    domains={domain:[] for domain in selections}
    diffs=[]
    grouped=[]
    for path in archive.namelist():
        if not path.endswith(('.difference.ini','.isolation.ini')):
            continue
        rows=manifest(archive,path)
        fields=dict(rows)
        if path.endswith('.difference.ini') and fields.get('manifest_version')=='4' and 'body_base_group' in fields:
            selected=selections.get('body')
            if selected and int(fields['body_appearance_key'],16)==int(selected[1],16):
                if 'body_archive' not in fields or fid(fields['body_archive'])==selected[0]:
                    grouped.append((rows,fields))
            continue
        domain=domain_name(fields['domain'])
        if domain not in selections or (fid(fields['archive']),fields['equipment'].lower().removeprefix('0x'))!=tuple(selections[domain]):
            continue
        if path.endswith('.difference.ini'):
            diffs.append((domain,path,fields,rows))
            continue
        for key,value in rows:
            if key!='unit':
                continue
            stock,author=map(fid,value.split(','))
            route=[private_ids[author],domain]
            if stock in routes and (routes[stock]!=route or base[stock]!=author):
                raise ValueError(f'conflicting isolation for {stock}')
            routes[stock]=route
            base[stock]=author

    rig_refs=set()
    for rows,fields in grouped:
        choice,refs=body_groups(rows,fields,base,routes,private_ids)
        domains['body'].append(choice)
        rig_refs.update(refs)
    for domain,path,fields,rows in diffs:
        if fields.get('difference_logic')!='free_parts':
            raise ValueError(f'adapt difference logic in {path}: {fields.get("difference_logic")}')
        parts,options={},{}
        for key,value in rows:
            if key=='free_part':
                p,_,default=value.split(',')
                if p in parts:raise ValueError(f'duplicate part {p}')
                parts[p]=dict(id=p,label=p,default=default,options=[])
            elif key=='free_option':
                p,o,_=value.split(',')
                if (p,o) in options:raise ValueError(f'duplicate option {p}/{o}')
                options[p,o]=dict(id=o,label=o,routes={})
                parts[p]['options'].append(options[p,o])
        for key,value in rows:
            if key=='free_part_display_name':
                p,label=value.split(',',1);parts[p]['label']=label
            elif key=='free_option_display_name':
                p,o,label=value.split(',',2);options[p,o]['label']=label
            elif key=='free_route':
                p,o,stock,default,target=value.split(',')
                stock,default,target=map(fid,(stock,default,target))
                if base.get(stock)!=default:raise ValueError(f'isolation mismatch for {stock}')
                opt=options[p,o]['routes']
                if stock in opt and opt[stock]!=private_ids[target]:raise ValueError(f'conflicting option {p}/{o}/{stock}')
                opt[stock]=private_ids[target]
            elif key=='free_rig_profile':
                p,o,target=value.split(',')
                if (p,o) not in options:raise ValueError(f'unknown option {p}/{o}')
                rig_refs.add(fid(target))
            elif key.startswith('free_') and key not in ('free_part','free_option'):
                raise ValueError(f'adapt IAS field {key} in {path}')
        domains[domain].extend(parts.values())
    if {v[1] for v in routes.values()}!=set(selections):
        raise ValueError('selected equipment missing isolation routes')
    target_sets({'domains':domains},routes)
    return routes,domains,rig_refs
