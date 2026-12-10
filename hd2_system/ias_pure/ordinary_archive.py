"""Read one ordinary armor package from a ZIP, directory, or loose Patch."""

import json
import os
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile

from .archive_metadata import _disk_stamp, zip_member_stamp


_PATCH = re.compile(r"([0-9a-f]{16})\.patch_[0-9]+(\.gpu_resources|\.stream)?", re.I)


def _key(name, *, allow_root=False):
    if not isinstance(name, str) or any(ord(c) < 32 for c in name):
        raise ValueError(f"无效的包内路径：{name!r}")
    path = name.replace("\\", "/")
    parts = path.split("/")
    if path.startswith("/") or ":" in path or ".." in parts:
        raise ValueError(f"包内路径必须相对于模型目录：{name}")
    key = "/".join(part.casefold() for part in parts if part not in ("", "."))
    if not key and not allow_root:
        raise ValueError(f"无效的包内路径：{name}")
    return key


def _scope(files, paths):
    if not isinstance(paths, list):
        raise ValueError("manifest.json 的 Include/Exclude 必须是路径列表。")
    selected = set()
    for entry in paths:
        key = _key(entry, allow_root=True)
        selected.update(name for name in files if not key or name == key or name.startswith(key + "/"))
    return selected


def _body_and_helmet(archive, root, selections):
    """Combine only two disjoint options whose Units belong to known, opposite domains."""
    from .live_stock import load_catalog

    first, second = selections
    if first & second:
        return False
    catalog = load_catalog()
    stock = defaultdict(lambda: defaultdict(set))
    for contract in catalog["stock_contracts"]:
        for recipe in contract["recipes"]:
            stock[contract["archive"]][recipe["domain"]].update(
                int(part["resource"], 16) for part in recipe["parts"])
    domains = set()
    for option in (first, second):
        matches = {"body", "helmet"}
        has_units = False
        for stem in option:
            match = _PATCH.fullmatch(PurePosixPath(stem).name)
            if match[2]:
                continue
            if match[1] not in stock:
                return False
            units = archive.unit_ids(root + stem)
            if units:
                has_units = True
                domain_units = stock.get(match[1], {})
                matches.intersection_update(domain for domain, known in domain_units.items() if units <= known)
        if not has_units or len(matches) != 1:
            return False
        domains.update(matches)
    return domains == {"body", "helmet"}


def _select_files(archive, root, files, metadata):
    mounted = _scope(files, metadata.get("Include", ["."])) - _scope(files, metadata.get("Exclude", []))
    selections = set()

    def visit(options, inherited, excluded):
        if not isinstance(options, list):
            raise ValueError("manifest.json 的 Options/SubOptions 必须是选项列表。")
        for option in options:
            if not isinstance(option, dict):
                raise ValueError("manifest.json 中的选项格式无效。")
            included = _scope(files, option["Include"]) if "Include" in option else inherited
            removed = excluded | _scope(files, option.get("Exclude", []))
            children = option.get("SubOptions", [])
            if "Include" in option or "Exclude" in option or not children:
                active = (included & mounted) - removed
                if active:
                    selections.add(frozenset(active))
            visit(children, included, removed)

    options = metadata.get("Options", [])
    visit(options, files, set())
    if len(selections) > 1:
        if (len(options) != 2 or any(opt.get("SubOptions") for opt in options)
                or not _body_and_helmet(archive, root, selections)):
            raise ValueError("模型包有多个可单独启用的 Patch 选项，请选择所需选项的模型目录。")
    if not mounted or (options and not selections):
        raise ValueError("模型包选项没有包含可用的 Patch，请选择实际模型目录。")
    return set().union(*selections) if selections else mounted


class OrdinaryArchive:
    def __init__(self, path, entries, archive=None):
        self.path = path
        self._zip = archive
        self.names = {}
        self.metadata = {}
        self.excluded_members = set()
        patches = {}
        manifests = []
        for name, entry in entries:
            basename = PurePosixPath(name.replace("\\", "/")).name.casefold()
            match = _PATCH.fullmatch(basename)
            if match is None and basename != "manifest.json":
                continue
            key = _key(name)
            if key in self.names:
                raise ValueError(f"模型包包含重名成员：{name}")
            self.names[key] = entry
            if match:
                patches[key] = match
            elif basename == "manifest.json":
                manifests.append(key)

        mains = {key for key, match in patches.items() if not match[2]}
        if not mains:
            raise ValueError("未找到模型 Patch，请选择 ZIP、模型目录或 .patch_N 主文件。")
        owners = [manifest for manifest in manifests if any(
            key.startswith(manifest.removesuffix("manifest.json")) for key in mains)]
        if len(owners) > 1:
            raise ValueError("选中的位置包含多个 Mod，请分别选择各自的模型目录。")
        if owners:
            manifest = owners[0]
            root = manifest.removesuffix("manifest.json")
            if any(not key.startswith(root) for key in mains):
                raise ValueError("选中的位置包含 Mod 目录以外的 Patch，请分别转换。")
            self.metadata = json.loads(self.read(manifest).decode("utf-8-sig"))
            if not isinstance(self.metadata, dict):
                raise ValueError("manifest.json 必须是 Mod 描述对象。")
            for field in ("Name", "Author", "Guid"):
                value = self.metadata.get(field)
                if value is not None and not isinstance(value, str):
                    raise ValueError(f"manifest.json 的 {field} 必须是文本。")
            selected = _select_files(self, root, {key[len(root):] for key in patches
                                                  if key.startswith(root)}, self.metadata)
            selected = {root + key for key in selected}
            mains.intersection_update(selected)
            if not mains:
                raise ValueError("模型包选项没有包含可用的 Patch 主文件。")
            self.excluded_members = {key for key, match in patches.items() if match[2]
                                     and key.removesuffix(match[2]) in mains and key not in selected}
        else:
            if len({PurePosixPath(key).name for key in mains}) != len(mains):
                raise ValueError("不同目录含有同名 Patch，请分别选择模型目录。")

        self._groups = defaultdict(list)
        for key in sorted(mains):
            self._groups[patches[key][1]].append(key)
        self.names = {key: self.names[key] for key, match in patches.items()
                      if key.removesuffix(match[2] or "") in mains and key not in self.excluded_members}

    def unit_ids(self, key):
        from .export_appearance import directory
        from .profile_common import ROW, UNIT

        entry = self.names[key]
        size = entry.file_size if self._zip is not None else entry.stat().st_size
        with (self._zip.open(entry) if self._zip is not None else entry.open("rb")) as main:
            start, count = directory(main.read(72), size)
            main.seek(start)
            return {row[0] for row in ROW.iter_unpack(main.read(count * ROW.size)) if row[1] == UNIT}

    def groups(self):
        return self._groups

    def source_path(self, key):
        entry = self.names[key]
        if self._zip is not None:
            return entry.filename.replace(chr(92), '/')
        root = self.path if self.path.is_dir() else self.path.parent
        return entry.relative_to(root).as_posix()

    def source_stamp(self, key):
        entry = self.names[key]
        return zip_member_stamp(self._zip, entry) if self._zip is not None else _disk_stamp(entry.stat().st_mtime_ns)

    def read(self, key):
        entry = self.names[key]
        if self._zip is not None:
            return self._zip.read(entry)
        return entry.read_bytes()


def _directory_entries(root):
    for base, dirs, files in os.walk(root):
        folder = Path(base)
        # Do not traverse junctions or symbolic links into a different package.
        dirs[:] = [name for name in dirs if (folder / name).resolve() == folder / name]
        for name in files:
            if _PATCH.fullmatch(name) or name.casefold() == "manifest.json":
                source = folder / name
                if not source.resolve().is_relative_to(root):
                    raise ValueError(f"模型文件指向所选目录之外：{source}")
                yield source.relative_to(root).as_posix(), source


@contextmanager
def open_model(source):
    path = Path(source).resolve()
    if path.is_dir():
        yield OrdinaryArchive(path, _directory_entries(path))
    elif not path.is_file():
        raise ValueError(f"找不到模型输入：{path}")
    elif path.suffix.casefold() == ".zip":
        with ZipFile(path) as archive:
            entries = ((info.orig_filename, info) for info in archive.infolist() if not info.is_dir())
            yield OrdinaryArchive(path, entries, archive)
    else:
        match = _PATCH.fullmatch(path.name)
        if not match or match[2]:
            raise ValueError("请直接选择 .patch_N 主文件、模型目录或 ZIP。")
        stem = path.name.casefold()
        wanted = {stem, stem + ".gpu_resources", stem + ".stream"}
        files = ((p.name, p) for p in path.parent.iterdir() if p.name.casefold() in wanted and p.is_file())
        yield OrdinaryArchive(path, files)
