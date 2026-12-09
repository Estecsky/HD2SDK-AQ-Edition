"""Convert the IAS package icon into the 384px RGBA texture used by the F4 panel."""
import io
import struct

from .archive_metadata import read_limited


def texture_header(width=384, height=384, levels=9):
    # Stingray texture prefix followed by the DDS/DX10 header for RGBA8 UNORM.
    data = bytearray(340)
    struct.pack_into('<I', data, 8, 0xffffffff)
    struct.pack_into('<4s7I', data, 192, b'DDS ', 124, 0x21007, height, width, width * 4, 0, levels)
    struct.pack_into('<II4s', data, 268, 32, 4, b'DX10')
    struct.pack_into('<I', data, 300, 0x401008)
    struct.pack_into('<5I', data, 320, 28, 3, 0, 1, 0)
    return bytes(data)



def cover(side):
    names = side.namelist()
    name = next((n for n in ('icon.png', 'icon.jpg', 'icon.jpeg') if n in names), None)
    if name is None:
        return None
    raw = read_limited(side, name, 32 * 1024 * 1024)
    try:
        from PIL import Image, ImageOps
    except ImportError:
        from .cover_windows import render
        return render(raw, name, texture_header())
    with Image.open(io.BytesIO(raw)) as source:
        if source.width*source.height > 32_000_000:
            raise ValueError('封面图片超过 3200 万像素')
        im = ImageOps.exif_transpose(source).convert('RGBA')
    if name != 'icon.png':
        buf = io.BytesIO()
        im.save(buf,'PNG')
        raw = buf.getvalue()
    header = texture_header()
    height,width = struct.unpack_from('<II',header,204)
    levels, = struct.unpack_from('<I',header,220)
    im.thumbnail((width,height),Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA',(width,height),(23,30,37,255))
    canvas.alpha_composite(im,((width-im.width)//2,(height-im.height)//2))
    gpu = bytearray()
    for level in range(levels):
        gpu.extend(canvas.tobytes())
        if level+1 < levels:
            canvas = canvas.resize((max(1,canvas.width//2),max(1,canvas.height//2)),Image.Resampling.BOX)
    return raw,header,bytes(gpu)
