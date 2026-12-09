"""Physical equipment owners and the lazy Lua registration"""


def physical_contracts(catalog):
    contracts = catalog['stock_contracts']
    aliases = {(contract['solverArchive'], key) for contract in contracts if 'solverArchive' in contract
               for key in contract['appearances']}
    for contract in contracts:
        recipes = [r for r in contract['recipes'] if (contract['archive'], r['key']) not in aliases]
        yield dict(contract, recipes=recipes)


def descriptor(source, name, author, version):
    heading, body = source.split(b"\n", 1)
    if not heading.startswith(b"-- HD2-Addon: "):
        raise ValueError("模型缺少 Lua 入口声明")

    def quote(value):
        return b'"' + b''.join(b'\\%03d' % c for c in value.encode('utf8')) + b'"'

    metadata = b'{name=' + quote(name) + b',author=' + quote(author) + b',version=' + quote(version) + b'}'
    return (heading + b"\nlocal function createAddon()\n" + body + b"\nend\nlocal descriptor=" + metadata + b"""
local addon
function descriptor.on_enable(ctx)
    addon=addon or createAddon()
    addon.on_enable(ctx)
    descriptor.on_update=addon.on_update
    descriptor.on_disable=addon.on_disable
end
function descriptor.on_update(...) if addon then return addon.on_update(...) end end
function descriptor.on_disable(...) if addon then return addon.on_disable(...) end end
return descriptor
""")
