"""Versioned extension points for Blender add-ons participating in SDK export."""

from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import Callable, Optional

from .utils.constants import MaterialID, TexID, UnitID


API_VERSION = 1
BEFORE_PATCH_WRITE = "before_patch_write"
VALIDATE_MATERIAL_SLOT = "validate_material_slot"
PREPARE_MESH_SEAMS = "prepare_mesh_seams"
_handlers = {stage: [] for stage in (BEFORE_PATCH_WRITE, VALIDATE_MATERIAL_SLOT, PREPARE_MESH_SEAMS)}


class HookError(RuntimeError):
    """An extension rejected the current operation."""


def register_hook(stage, callback):
    """Register once per stage. Callbacks run in registration order."""
    if not callable(callback):
        raise TypeError("callback must be callable")
    handlers = _handlers[stage]
    if callback not in handlers:
        handlers.append(callback)


def unregister_hook(stage, callback):
    handlers = _handlers[stage]
    if callback in handlers:
        handlers.remove(callback)


def has_hooks(stage):
    return bool(_handlers[stage])


@contextmanager
def _handling(stage, callback):
    try:
        yield
    except Exception as error:
        name = getattr(callback, "__qualname__", type(callback).__name__)
        raise HookError(f"{stage} · {name}：{error}") from error


def _notify(stage, *args):
    for callback in tuple(_handlers[stage]):
        with _handling(stage, callback):
            callback(*args)


def validate_material_slot(obj, slot_index, material):
    _notify(VALIDATE_MATERIAL_SLOT, obj, slot_index, material)


def prepare_mesh_seams(source_obj, bm):
    _notify(PREPARE_MESH_SEAMS, source_obj, bm)


@dataclass(frozen=True)
class EntryData:
    TypeID: int
    FileID: int
    TocData: bytes
    GpuData: bytes
    StreamData: bytes


def _snapshot(entry):
    return EntryData(entry.TypeID, entry.FileID, bytes(entry.TocData),
                     bytes(entry.GpuData), bytes(entry.StreamData))


@dataclass(frozen=True)
class ArchiveInfo:
    name: str
    path: str
    lookup: Callable[[int, int], Optional[EntryData]]


@dataclass(frozen=True)
class PatchExport:
    base_archive: Optional[ArchiveInfo]
    patch_name: str
    lookup: Callable[[int, int], Optional[EntryData]]
    _read_entries: Callable[[], tuple]

    @cached_property
    def entries(self):
        return self._read_entries()


def _collect_replacements(base_archive, patch_name, patch, resolve_dependency):
    """Collect changes without mutating the authoring Patch or its entries."""
    entries = list(patch.TocEntries)
    positions = {}
    ambiguous = set()
    for index, entry in enumerate(entries):
        key = (entry.TypeID, entry.FileID)
        if key in positions:
            ambiguous.add(key)
        else:
            positions[key] = index
    dependencies = {}

    def read_entry(index):
        # Add-ons that own a few IDs can query them without copying unrelated textures.
        row = entries[index]
        if not isinstance(row, EntryData):
            row = entries[index] = _snapshot(row)
        return row

    def read_entries():
        return tuple(read_entry(i) for i in range(len(entries)))

    def lookup(type_id, file_id):
        key = (type_id, file_id)
        if key in positions:
            return read_entry(positions[key])
        if type_id not in (MaterialID, TexID):
            return None
        if key not in dependencies:
            entry = resolve_dependency(file_id, type_id, SearchAll=True)
            dependencies[key] = _snapshot(entry) if entry is not None else None
        return dependencies[key]

    def lookup_base(type_id, file_id):
        row = base_archive.GetEntry(file_id, type_id)
        return _snapshot(row) if row is not None else None

    archive = ArchiveInfo(base_archive.Name, str(base_archive.Path), lookup_base) if base_archive else None
    replacements = {}
    for callback in tuple(_handlers[BEFORE_PATCH_WRITE]):
        context = PatchExport(archive, patch_name, lookup, read_entries)
        with _handling(BEFORE_PATCH_WRITE, callback):
            result = callback(context)
            if result is None:
                continue
            pending = {}
            for row in result:
                if not isinstance(row, EntryData):
                    raise TypeError("条目替换应返回 EntryData 序列")
                key = (row.TypeID, row.FileID)
                if row.TypeID != UnitID or key not in positions:
                    raise ValueError(f"只能替换本次 Patch 已有的 Unit：{key}")
                if key in ambiguous:
                    raise ValueError(f"本次 Patch 有多个相同 ID 的 Unit：{row.FileID}")
                if key in pending:
                    raise ValueError(f"重复替换 Unit：{row.FileID}")
                if not all(isinstance(buf, (bytes, bytearray, memoryview))
                           for buf in (row.TocData, row.GpuData, row.StreamData)):
                    raise TypeError(f"Unit {row.FileID} 的三个缓冲必须是字节数据")
                pending[key] = _snapshot(row)
            for key, row in pending.items():
                entries[positions[key]] = row
            replacements.update(pending)
    return replacements
