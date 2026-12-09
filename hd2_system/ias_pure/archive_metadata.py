"""Patch member names and ZIP modification times shared by the SDK conversion paths."""
import re
import struct
import time
from zipfile import ZipInfo

GROUP = re.compile(r'([0-9a-f]{16})\.patch_(\d+)(\.stream|\.gpu_resources)?', re.I)


def read_limited(archive, name, limit):
    getinfo = getattr(archive, 'getinfo', None)
    if getinfo is not None and getinfo(name).file_size > limit:
        raise ValueError(f'{name} 超出大小限制（{limit} 字节）')
    data = archive.read(name)
    if len(data) > limit:
        raise ValueError(f'{name} 超出大小限制（{limit} 字节）')
    return data


def patch_title(name, paired_model_stem=None):
    for label in (name, paired_model_stem):
        title = (label or '').strip()
        while title:
            base = re.sub(r'(?<![a-zA-Z0-9])patch$', '', title, flags=re.I)
            if paired_model_stem is not None:
                base = base.removesuffix('配置文件')
            if base == title:
                return title + ' Patch'
            title = re.sub(r'[\s_·-]+$', '', base)
    return '未命名模型 Patch'


# ZIP's DOS clock is local and has two-second precision. Preserve NTFS/UT mtime
# independently: several Windows archivers write a rounded DOS clock alongside it.
_FILETIME_EPOCH = 116444736000000000


def _disk_stamp(ns):
    seconds, fraction = divmod(ns, 1_000_000_000)
    dos = time.localtime(seconds)[:6]
    if dos[0] < 1980:
        dos = (1980, 1, 1, 0, 0, 0)
    elif dos[0] > 2107:
        dos = (2107, 12, 31, 23, 59, 58)
    ticks = _FILETIME_EPOCH + seconds * 10_000_000 + fraction // 100
    ntfs = struct.pack('<HHIHH3Q', 0x000a, 32, 0, 1, 24, ticks, 0, 0)
    return dos, ntfs


def conversion_stamp():
    return _disk_stamp(time.time_ns())


def member_stamp(info, local_extra=None):
    """Carry just timestamps; some ZIPs store the precise time only in the local header."""
    central = _time_fields(info.extra)
    if local_extra:
        for tag, value in _time_fields(local_extra).items():
            central.setdefault(tag, value)
    return info.date_time, b''.join(central.values())


def _time_fields(extra):
    times = {}
    pos = 0
    while pos + 4 <= len(extra):
        tag, size = struct.unpack_from('<HH', extra, pos)
        data = extra[pos+4:pos+4+size]
        if len(data) != size:
            raise ValueError('ZIP 时间扩展字段不完整')
        if tag == 0x5455 and len(data) >= 5 and data[0] & 1:
            times[tag] = struct.pack('<HHB', tag, 5, 1) + data[1:5]
        elif tag == 0x000a:
            at = 4
            while at + 4 <= len(data):
                attr, length = struct.unpack_from('<HH', data, at)
                at += 4
                if at + length > len(data):
                    break
                if attr == 1 and length == 24:
                    times[tag] = struct.pack('<HHIHH', tag, 32, 0, 1, 24) + data[at:at+24]
                    break
                at += length
        pos += 4 + size
    return times


def member_zipinfo(name, stamp, archive):
    date_time, extra = stamp
    info = ZipInfo(name, date_time)
    info.extra = extra
    info.compress_type = archive.compression
    info._compresslevel = archive.compresslevel  # Python 3.12 ZipInfo has no public setter.
    return info


def zip_member_stamp(archive, info):
    # DOS time is in the central directory. Some packers put NTFS/UT only in the local header.
    fp = archive.fp
    position = fp.tell()
    try:
        fp.seek(info.header_offset)
        header = fp.read(30)
        if len(header) != 30 or header[:4] != b'PK':
            raise ValueError('ZIP 本地成员头损坏：' + info.filename)
        name_size, extra_size = struct.unpack_from('<HH', header, 26)
        fp.seek(name_size, 1)
        return member_stamp(info, fp.read(extra_size))
    finally:
        fp.seek(position)


