bl_info = {
    "name": "Helldivers 2 SDK: AQ Edition",
    "blender": (4, 0, 0),
    "category": "Import-Export",
    "author": "kboykboy2, AQ_Echoo",
    "warning": "此为修改版",
    "version": (2, 7, 6),
    "doc_url": "https://github.com/Estecsky/HD2SDK-AQ-Edition"
}

#region Imports

# System
import ctypes, os, tempfile, subprocess, time, webbrowser, re, uuid, importlib
import random as r
from copy import deepcopy
import copy
from contextlib import contextmanager
from functools import wraps
from math import ceil , sqrt # type: ignore
import math
import hashlib
from pathlib import Path
import traceback
import json

# Blender
import bpy, bmesh, mathutils
from bpy_extras.io_utils import ImportHelper, ExportHelper
from bpy.props import StringProperty, BoolProperty, IntProperty, EnumProperty, PointerProperty, CollectionProperty
from bpy.types import Panel, Operator, PropertyGroup, Scene, Menu

from . import export_hooks
from .stingray.animation import (
    StingrayAnimation,
    AnimationException,
    action_animation_signature,
    action_has_motion_changes,
    iter_action_fcurves,
)
from .stingray.raw_dump import StingrayRawDump
from .stingray.material import LoadShaderVariables, LoadShaderVariables_CN, StingrayMaterial,Global_ShaderVariables,Global_ShaderVariables_CN, AddMaterialToBlend_EMPTY
from .stingray.composite_unit import StingrayCompositeUnit
from .stingray.bones import LoadBoneHashes, StingrayBones
from .stingray.unit import StingrayMeshFile , CreateModel, GetObjectsMeshData, update_rebuilt_mesh_extents
from .stingray.xaml import StingrayXAML
from .stingray.lua import (
    BOOT_LUA_FILE_ID,
    StingrayLua,
    LuaResourceError,
    decode_lua_source,
    is_luajit_bytecode,
    make_boot_wrapper,
    make_editable_export,
    normalize_lua_input,
    pack_lua_resource,
    unpack_lua_resource,
)
from .stingray.texture import StingrayTexture
from .stingray.particle import StingrayParticles
from .stingray.state_machine import StingrayStateMachine
from .utils.constants import *

# Local
# NOTE: Not bothering to do importlib reloading shit because these modules are unlikely to be modified frequently enough to warrant testing without Blender restarts
from .utils.math import MakeTenBitUnsigned, TenBitUnsigned
from .utils.memoryStream import MemoryStream
from .utils import friendly_names, slim
from .utils.ultra_material import (is_ultra_main, is_ultra_material, is_embedded_shader_root, visible_parameters,
    material_template_name, texture_rows, load_template as load_ultra_template,
    load_default_resources as load_ultra_defaults, rebind_existing_gpu, texture_import_hint,
    editor_view as ultra_editor_view)
from .utils.custom_material_editor import editor_view as custom_material_editor_view
from .utils.logger import PrettyPrint
from .utils.slim import is_slim_version, load_package, get_package_toc, slim_init,reconstruct_package_from_bundles ,get_full_package_list
from .hd2_system import material_packaging as shared_materials
from .hd2_system import resource_isolation as independent_resources
from .hd2_system import saved_package_context as saved_contexts
from .hd2_system import physics_update_io
from .hd2_system import morph_blender, morph_format, morph_packaging
from .hd2_system import test_deployment, author_credit
from .hd2_system import runtime_group_ui
from .hd2_system.independent_scene_graph import clear_discarded_node_offsets, order_independent_unit_nodes
from .hd2_system.physics_packaging import scope_physics_project, published_unit_rows
from .hd2_system.sdk_adapter import weighted_bones_by_save_job
from .preferences.access import AQ_PublicClass, AQ_StaticMeshError
from .hd2_system import (
    IndependentPackagingError,
    PhysicsCompileError,
    PhysicsPackagingError,
    RuntimeManifestError,
    SDKAdapterError,
    UnitRigProfileError,
    all_published_unit_ids,
    apply_temporary_target,
    atomic_write_json,
    build_package_plan,
    build_runtime_difference_manifest,
    build_rig_document,
    build_save_jobs,
    format_save_job_error,
    capture_target_properties,
    compile_physics_pack,
    compile_rig_pack,
    format_plan_summary,
    required_custom_bones_by_unit,
    required_profile_bones_by_unit,
    restore_target_properties,
    split_plan_summary_lines,
    snapshot_from_loaded_unit,
)

import zipfile
import configparser
import struct
import concurrent.futures
from .updates import addon_updater_ops
from .preferences import addon as addonPreferences
from .updates import archive_index as get_update_archivelistCN

if "_version" in globals():
    _version = importlib.reload(_version)
else:
    from . import version as _version

VERSION = _version.VERSION
VERSION_TEXT = _version.VERSION_TEXT

#endregion

#region Global Variables

AddonPath = os.path.dirname(__file__)
BlenderAddonsPath = os.path.dirname(AddonPath)

Global_texconvpath         = f"{AddonPath}/deps/texconv.exe"
Global_palettepath         = f"{AddonPath}/deps/NormalPalette.dat"
Global_materialpath        = f"{AddonPath}/materials"
Global_typehashpath        = f"{AddonPath}/hashlists/typehash.txt"
Global_friendlynamespath   = f"{AddonPath}/hashlists/friendlynames.txt"
Global_animationfriendlynamespath = f"{AddonPath}/hashlists/animation_friendlynames.txt"
Global_archivehashpath   = f"{AddonPath}/hashlists/archivehashes.json"
Global_variablespath       = f"{AddonPath}/hashlists/shadervariables.txt"
Global_bonehashpath      = f"{AddonPath}/hashlists/bonehash.txt"

Global_variablesCNpath     = f"{AddonPath}/hashlists/shadervariables_combine_CN.txt"
Global_updatearchivelistCNpath = f"{AddonPath}/hashlists/update_archive_listCN.txt"

Global_configpath          = f"{BlenderAddonsPath}/io_scene_helldivers2_AQ.ini"
Global_defaultgamepath     = r"C:\Program Files (x86)\Steam\steamapps\common\Helldivers 2\data\ "
Global_defaultgamepath     = Global_defaultgamepath[:len(Global_defaultgamepath) - 1]
Global_gamepath            = ""
Global_gamepathIsValid = False


Global_BoneNames = {}

Global_AnimationMapping = {}

Global_SectionHeader = "---Helldivers 2 AQ魔改---"


Global_updatearchivelistCN_list = []
Global_PatchBasePath = ""
Global_Foldouts = []


def SetEntryFileID(entry, new_id):
    """Atomically rekey root shader identities, including unregistered materials."""
    if entry.FileID == new_id:
        return
    if entry.TypeID == MaterialID and (is_ultra_main(entry.TocData)
            or is_embedded_shader_root(entry.TocData, entry.GpuData)):
        gpu = rebind_existing_gpu(Global_materialpath, entry.GpuData, entry.FileID, new_id)
        old_gpu = entry.GpuData_OLD
        if old_gpu and (is_ultra_main(entry.TocData_OLD)
                or is_embedded_shader_root(entry.TocData_OLD, old_gpu)):
            old_gpu = rebind_existing_gpu(Global_materialpath, old_gpu, entry.FileID, new_id)
        # Commit only after both current and undo payloads have validated.
        entry.GpuData = gpu
        entry.GpuData_OLD = old_gpu
        entry.IsModified = True
    entry.FileID = new_id

#endregion
#region Common Hashes & Lookups

TextureTypeLookup = {
    "original": ("pbr: ",
                 "",
                 "",
                 "alpha mask: ",
                 "",
                 "normal: ",
                 "",
                 "sss color: ",
                 "",
                 "color: ",
                 "",
                 "",
                 ""),
    "basic": ("pbr: ", "color: ", "normal: "),
    "basic+": (
        "PBR: ",
        "Base Color: ",
        "Normal: "
    ),
    "basic+Fixed": (
        "PBR: ",
        "Base Color: ",
        "Normal: "
    ),
    "bloom":  ("normal/ao/cavity: ",
                 "emission: ",
                 "color/metallic: "
    ),
    "glass": (
        "Glass stain: ",""
    ),
    "advanced_default": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_yellow": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_orange": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_red": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_pink": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_purple": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_dark-blue": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_blue": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_light-blue": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_blue-green": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "advanced_green": (
    "",
    "",
    "Normal/AO/Roughness: ",
    "Metallic: ",
    "",
    "Color/Emission Mask: ",
    "",
    "",
    "",
    "",
    ""
    ),
    "flowing": (
        "",
        "Normal_1: ",
        "Normal_2: ",
        "Mask: ",
        ""
    ),
    "translucent_flowing": (
        "Noise02 Mask: ",
        "",
        "Noise01 Mask: ",
        "blank Pos: ",
        "blank Pos: "
    ),
    "alphaclip": (
        "Normal/AO/Roughness: ",
        "Alpha Mask: ",
        "Base Color/Metallic: "
    ),
    "alphaclip+": (
        "Normal/AO/Roughness: ",
        "Emission: ",
        "Base Color/Metallic: ",
        "Alpha Mask: ",
    ),
    "reticle": (
        "Reticle Mask: ",
        "LenOcclusion: ",
        "",
        "Len Mask: ",
    ),
    "cutout_scope": (
        "Base Color: ",
        "",
        "",
        "Normal/AO/Roughness: ",
        "",
        "",
        "",
        "",
        "",
        "Cutout Mask: ",
        "",
        "",
    ),


}

Global_Materials = (
        ("bloom", "Bloom", "A bloom material with two color, normal map which does not render in the UI"),
        ("original", "Original", "The original template used for all mods uploaded to Nexus prior to the addon's public release, which is bloated with additional unnecessary textures. Sourced from a terminid."),

        ("advanced_default", "Advanced 默认无光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("ultra", "ultra", "通用 PBR、单色/多色发光与可选镜头裁剪；下一步选择剔除方式。"),
        ("ultra_alphaclip", "ultra_alphaclip", "通用 PBR 与透明遮罩裁剪；下一步选择剔除方式。"),
        ("ultra_translucent", "ultra_translucent", "贴图透明度与覆盖率弱影；保留多层半透明叠加。"),
        ("ultra_translucent_depth_prepass", "ultra_translucent_depth_prepass", "深度预写半透；下一步选择剔除方式。"),
        ("advanced_orange", "Advanced 橙光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_yellow", "Advanced 黄光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_red", "Advanced 红光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_pink", "Advanced 粉光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_purple", "Advanced 紫光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_dark-blue", "Advanced 深蓝光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_blue", "Advanced 蓝光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_light-blue", "Advanced 浅蓝光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_blue-green", "Advanced 蓝绿光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),
        ("advanced_green", "Advanced 绿光", "A more comlpicated material, that is color, normal, emission and PBR capable which renders in the UI. Sourced from the Illuminate Overseer."),

        ("flowing","流光","光能电塔的流光材质，材质参数中切换uv空间改成负的就是从上往下，正的是从下往上"),
        ("translucent_flowing", "高级流光", "半透明流光材质，可自定义两张流动遮罩与流动方向，来自光能证真者护盾"),
        ("glass", "透明玻璃", "透明玻璃"),
        ("basic+Fixed", "Basic+", "A basic material with a color, normal, and PBR map which renders in the UI, Sourced from a SEAF NPC"),
        ("basic", "Basic", "A basic material with a color, normal, and PBR map. Sourced from a trash bag prop."),
        ("alphaclip", "Alpha Clip", "金属度在颜色贴图的alpha通道，A material that supports an alpha mask which does not render in the UI. Sourced from a skeleton pile"),
        ("alphaclip+", "Alpha Clip+", "一个支持alpha遮罩的材质，金属度在颜色贴图的alpha通道，带有额外的发光功能，不会在UI中显示，来自机器人生物处理器"),
        ("reticle", "准星", "准星材质，带有准星遮罩和发光参数，来自全息瞄准镜的镜片"),
        ("cutout_scope", "带镜头裁剪瞄具", "镜头裁剪瞄具材质，带有裁剪遮罩和法向AO糙度，不可调金属度，镜头缩放参数控制裁剪距离，还需要模型具有第三个UV，来自1.5倍红点瞄准镜"),
    )



#endregion

#region Functions: Miscellaneous


def EntriesFromStrings(file_id_string, type_id_string):
    FileIDs = file_id_string.split(',')
    TypeIDs = type_id_string.split(',')
    Entries = []
    for n in range(len(FileIDs)):
        if FileIDs[n] != "":
            Entries.append(Global_TocManager.GetEntry(int(FileIDs[n]), int(TypeIDs[n])))
    return Entries

def EntriesFromString(file_id_string, TypeID):
    FileIDs = file_id_string.split(',')
    Entries = []
    for n in range(len(FileIDs)):
        if FileIDs[n] != "":
            Entries.append(Global_TocManager.GetEntry(int(FileIDs[n]), int(TypeID)))
    return Entries

def IDsFromString(file_id_string):
    FileIDs = file_id_string.split(',')
    Entries = []
    for n in range(len(FileIDs)):
        if FileIDs[n] != "":
            Entries.append(int(FileIDs[n]))
    return Entries

def GetDisplayData():
    # Set display archive TODO: Global_TocManager.LastSelected Draw Index could be wrong if we switch to patch only mode, that should be fixed
    DisplayTocEntries = []
    DisplayTocTypes   = []
    DisplayTocPatchPath = ""
    DisplayTocArchivePath = ""
    DisplayTocPatchPath_Add = ""
    DisplayArchive = Global_TocManager.ActiveArchive
    if bpy.context.scene.Hd2ToolPanelSettings.PatchOnly:
        if Global_TocManager.ActivePatch != None:
            DisplayTocEntries = [[Entry, True] for Entry in Global_TocManager.ActivePatch.TocEntries]
            DisplayTocTypes   = Global_TocManager.ActivePatch.TocTypes
            DisplayTocPatchPath = Global_TocManager.ActivePatch.Path
            DisplayTocPatchPath_Add = Global_TocManager.ActivePatch.Path
    elif Global_TocManager.ActiveArchive != None:
        DisplayTocEntries = [[Entry, False] for Entry in Global_TocManager.ActiveArchive.TocEntries]
        DisplayTocTypes   = [Type for Type in Global_TocManager.ActiveArchive.TocTypes]
        DisplayTocArchivePath = Global_TocManager.ActiveArchive.Path
        AddedTypes   = [Type.TypeID for Type in DisplayTocTypes]
        AddedEntries = [Entry[0].FileID for Entry in DisplayTocEntries]
        if Global_TocManager.ActivePatch != None:
            for Type in Global_TocManager.ActivePatch.TocTypes:
                if Type.TypeID not in AddedTypes:
                    AddedTypes.append(Type.TypeID)
                    DisplayTocTypes.append(Type)
            for Entry in Global_TocManager.ActivePatch.TocEntries:
                if Entry.FileID not in AddedEntries:
                    AddedEntries.append(Entry.FileID)
                    DisplayTocEntries.append([Entry, True])
        try:
            DisplayTocPatchPath_Add = Global_TocManager.ActivePatch.Path
            DisplayTocPatchPath = Global_TocManager.ActivePatch.Path
        except:
            DisplayTocPatchPath = ""
            DisplayTocPatchPath_Add = ""
    elif Global_TocManager.ActivePatch != None:
        # DisplayTocEntries_Add = [[Entry, True] for Entry in Global_TocManager.ActivePatch.TocEntries]
        # DisplayTocTypes_Add   = Global_TocManager.ActivePatch.TocTypes
        DisplayTocPatchPath_Add = Global_TocManager.ActivePatch.Path

    return [DisplayTocEntries, DisplayTocTypes, DisplayTocArchivePath, DisplayTocPatchPath,
            DisplayTocPatchPath_Add]


#endregion

#region Functions: Blender

def _enable_full_mesh_smoothing(mesh):
    """Enable fully smooth shading without relying on version-specific operators."""

    if mesh is None or not hasattr(mesh, "polygons"):
        return
    if mesh.polygons:
        mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    if hasattr(mesh, "use_auto_smooth"):
        mesh.use_auto_smooth = True
    if hasattr(mesh, "auto_smooth_angle"):
        mesh.auto_smooth_angle = math.pi


def CheckValidMaterial(obj, slot_index):
    material = obj.material_slots[slot_index].material
    export_hooks.validate_material_slot(obj, slot_index, material)
    _clean_material_slot_name(obj, slot_index)


def _preflight_material_slots(objects):
    if not export_hooks.has_hooks(export_hooks.VALIDATE_MATERIAL_SLOT):
        return CheckValidMaterial
    # Validate the entire selection before .001 cleanup can replace a shared material.
    for obj in objects:
        for slot_index, slot in enumerate(obj.material_slots):
            export_hooks.validate_material_slot(obj, slot_index, slot.material)
    return _clean_material_slot_name


def _selected_unit_meshes(active, context):
    yield active
    unit_id = active["Z_ObjectID"]
    for obj in context.selected_objects:
        if obj != active and obj.type == 'MESH' and obj.get("Z_ObjectID") == unit_id:
            yield obj


def _clean_material_slot_name(obj, slot_index):
    material = obj.material_slots[slot_index].material
    if material.name.find(".0") != -1:
        original_material_name = material.name[:-4]

        target_material = bpy.data.materials.get(original_material_name)

        if target_material:
            obj.material_slots[slot_index].material = target_material

            material_users = material.users
            if material_users <= 0:
                bpy.data.materials.remove(material)
        else:
            PrettyPrint("尝试替换为正确的材质名: " + material.name + "该材质不存在，正在新建")
            AddMaterialToBlend_EMPTY(original_material_name)
            new_material = bpy.data.materials.get(original_material_name)
            obj.material_slots[slot_index].material = new_material

            material_users = material.users
            if material_users <= 0:
                bpy.data.materials.remove(material)

        PrettyPrint("材质清理完成")




#endregion

#region Functions: Stingray Hashing

def GetTypeNameFromID(ID):
    for hash_info in Global_TypeHashes:
        if int(ID) == hash_info[0]:
            return hash_info[1]
    return "unknown"

def GetIDFromTypeName(Name):
    for hash_info in Global_TypeHashes:
        if hash_info[1] == Name:
            return int(hash_info[0])
    return None

def GetFriendlyNameFromID(ID, TypeID=None):
    names = (Global_BaseNameHashes
             if TypeID is not None and str(TypeID).strip() and int(TypeID) != AnimationID
             else Global_NameHashes)
    try:
        hash_info_name = names[int(ID)]
        if hash_info_name != "":
            return str(hash_info_name)
    except KeyError:
        pass
    return str(ID)


def EntryMatchesSearch(Entry, SearchField):
    """Use one predicate for both group visibility and individual rows."""
    query = str(SearchField).strip().casefold()
    if not query or query in str(Entry.FileID):
        return True
    if query in GetFriendlyNameFromID(Entry.FileID, Entry.TypeID).casefold():
        return True
    if Entry.TypeID == AnimationID:
        return any(query in str(state_machine_id) for state_machine_id in
                   Global_AnimationMapping.get(Entry.FileID, ()))
    return False


def GetArchiveNameFromID(ArchiveID):
    global Global_updatearchivelistCN_list
    for hash in Global_updatearchivelistCN_list:
        if hash["ArchiveID"].find(ArchiveID) != -1:
            ArchiveNameCN = str(hash["Classify"]).replace("'", "").replace("\n", "") + " - " + hash["Description"]
            return ArchiveNameCN
    return ""

def GetArchiveNameFromID_EN(ArchiveID):
    for hash in Global_ArchiveHashes:
        if hash[0] == ArchiveID:
            return hash[1]
    return ""

def HasFriendlyName(ID, TypeID=None):
    names = (Global_BaseNameHashes
             if TypeID is not None and str(TypeID).strip() and int(TypeID) != AnimationID
             else Global_NameHashes)
    return bool(names.get(int(ID), ''))

def RefreshFriendlyNames():
    Global_NameHashes.clear()
    Global_NameHashes.update(Global_BaseNameHashes)
    Global_NameHashes.update(Global_AnimationNameHashes)
    manager = globals().get('Global_TocManager')
    if manager is not None:
        manager.SavedFriendlyNames = []
        manager.SavedFriendlyNameIDs = []


def IsAnimationFriendlyName(ID, TypeID=None):
    if TypeID is not None and str(TypeID).strip():
        return int(TypeID) == AnimationID
    # Preserve the old two-argument API without relying on the UI selection.
    ID = int(ID)
    if ID in Global_AnimationNameHashes or ID in Global_AnimationMapping:
        return True
    manager = globals().get('Global_TocManager')
    if manager is not None:
        archives = list(manager.LoadedArchives) + list(manager.Patches)
        archives += [manager.ActiveArchive, manager.ActivePatch]
        for archive in archives:
            if archive is not None and ID in archive.TocDict.get(AnimationID, {}):
                return True
    return False


def AddFriendlyName(ID, Name, TypeID=None):
    ID = int(ID)
    Name = friendly_names.normalize_name(Name)
    animation = IsAnimationFriendlyName(ID, TypeID)
    names = dict(Global_AnimationNameHashes if animation else Global_BaseNameHashes)
    if Name or animation:
        # Empty animation labels also mask old labels in the general table.
        names[ID] = Name
    else:
        names.pop(ID, None)
    # Commit disk first so a failed write does not leave a false UI success.
    if animation:
        SaveAnimationFriendlyNames(names)
        Global_AnimationNameHashes.clear()
        Global_AnimationNameHashes.update(names)
    else:
        SaveFriendlyNames(names)
        Global_BaseNameHashes.clear()
        Global_BaseNameHashes.update(names)
    RefreshFriendlyNames()


def SaveFriendlyNames(Names=None):
    friendly_names.save_names(
        Global_friendlynamespath, Global_BaseNameHashes if Names is None else Names)


def SaveAnimationFriendlyNames(Names=None):
    friendly_names.save_names(
        Global_animationfriendlynamespath,
        Global_AnimationNameHashes if Names is None else Names,
        header=friendly_names.ANIMATION_HEADER, keep_empty=True)


def bytes_to_long(bytes):
    assert len(bytes) == 8
    return sum((b << (k * 8) for k, b in enumerate(bytes)))

def murmur64_hash(data, seed: int = 0):

    m = 0xc6a4a7935bd1e995
    r = 47

    MASK = 2 ** 64 - 1

    data_as_bytes = bytearray(data)

    h = seed ^ ((m * len(data_as_bytes)) & MASK)

    off = int(len(data_as_bytes)/8)*8
    for ll in range(0, off, 8):
        k = bytes_to_long(data_as_bytes[ll:ll + 8])
        k = (k * m) & MASK
        k = k ^ ((k >> r) & MASK)
        k = (k * m) & MASK
        h = (h ^ k)
        h = (h * m) & MASK

    l = len(data_as_bytes) & 7

    if l >= 7:
        h = (h ^ (data_as_bytes[off+6] << 48))

    if l >= 6:
        h = (h ^ (data_as_bytes[off+5] << 40))

    if l >= 5:
        h = (h ^ (data_as_bytes[off+4] << 32))

    if l >= 4:
        h = (h ^ (data_as_bytes[off+3] << 24))

    if l >= 3:
        h = (h ^ (data_as_bytes[off+2] << 16))

    if l >= 2:
        h = (h ^ (data_as_bytes[off+1] << 8))

    if l >= 1:
        h = (h ^ data_as_bytes[off])
        h = (h * m) & MASK

    h = h ^ ((h >> r) & MASK)
    h = (h * m) & MASK
    h = h ^ ((h >> r) & MASK)

    return h

def murmur32_hash(data, seed: int = 0):
    return murmur64_hash(data, seed) >> 32

#endregion

#region Functions: Initialization


Global_TypeHashes = []
def LoadTypeHashes():
    with open(Global_typehashpath, 'r') as f:
        for line in f.readlines():
            parts = line.split(" ")
            Global_TypeHashes.append([int(parts[0], 16), parts[1].replace("\n", "")])

Global_NameHashes = {}
Global_BaseNameHashes = {}
Global_AnimationNameHashes = {}
def LoadNameHashes():
    base = friendly_names.load_names(Global_friendlynamespath)
    animations = friendly_names.load_names(Global_animationfriendlynamespath, allow_empty=True)
    Global_BaseNameHashes.clear()
    Global_BaseNameHashes.update(base)
    Global_AnimationNameHashes.clear()
    Global_AnimationNameHashes.update(animations)
    RefreshFriendlyNames()


# 载入Archive收集表条目
def LoadUpdateArchiveList_CN():
    global Global_updatearchivelistCN_list
    Global_updatearchivelistCN_list = []
    with open(Global_updatearchivelistCNpath, 'r', encoding='utf-8') as f:
        for line in f.readlines():
            if "本地更新时间" in line or line.find("None#None#None") != -1:
                continue
            Global_updatearchivelistCN_list.append({"ArchiveID": str(line.split("#")[0]),
                                                    "Classify": line.split("#")[1].split(","),
                                                    "Description": line.split("#")[2].strip() })
    from .hd2_system.ias_pure.live_stock import load_catalog
    get_update_archivelistCN.include_equipment_targets(Global_updatearchivelistCN_list, load_catalog())

Global_ArchiveHashes = []
def LoadArchiveHashes():
    with open(Global_archivehashpath, "r") as file:
        data = json.load(file)

    for title in data:
        for innerKey in data[title]:
            Global_ArchiveHashes.append([innerKey, title + ": " + data[title][innerKey]])

    Global_ArchiveHashes.append([BaseArchiveHexID, "SDK: Base Patch Archive"])

def GetEntryParentMaterialID(entry):
    if entry.TypeID == MaterialID:
        f = MemoryStream(entry.TocData)
        for i in range(6):
            f.uint32(0)
        parentID = f.uint64(0)
        return parentID
    else:
        raise Exception(f"Entry: {entry.FileID} is not a material")
#endregion

#region Configuration

def InitializeConfig():
    global Global_gamepath, Global_configpath, Global_gamepathIsValid
    if os.path.exists(Global_configpath):
        config = configparser.ConfigParser()
        config.read(Global_configpath, encoding='utf-8')
        try:
            Global_gamepath = config['DEFAULT']['filepath']
        except:
            UpdateConfig()

        if os.path.exists(Global_gamepath):
            PrettyPrint(f"Loaded Data Folder: {Global_gamepath}")
            slim_init(Global_gamepath)
            Global_gamepathIsValid = True
        else:
            PrettyPrint(f"Game path: {Global_gamepath} is not a valid directory", 'ERROR')
            Global_gamepathIsValid = False

    else:
        UpdateConfig()

def get_helldivers2_path():
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam")
        steam_path, _ = winreg.QueryValueEx(key, "SteamPath")
        winreg.CloseKey(key)
    except Exception:
        return None

    steam_path = os.path.normpath(steam_path)
    library_vdf = os.path.join(steam_path, "steamapps", "libraryfolders.vdf")

    if not os.path.exists(library_vdf):
        return None

    libraries = [os.path.join(steam_path, "steamapps")]
    with open(library_vdf, "r", encoding="utf-8") as f:
        content = f.read()

    for match in re.finditer(r'"\d+"\s+"([^"]+)"', content):
        lib_path = match.group(1).replace("\\\\", "\\")
        libraries.append(os.path.join(lib_path, "steamapps"))

    for lib in libraries:
        manifest = os.path.join(lib, "appmanifest_553850.acf")
        if os.path.exists(manifest):
            with open(manifest, "r", encoding="utf-8") as f:
                data = f.read()
            m = re.search(r'"installdir"\s+"([^"]+)"', data)
            if m:
                game_folder = m.group(1)
                return os.path.join(lib, "common", game_folder, "data")

    return None

def UpdateConfig():
    global Global_gamepath, Global_defaultgamepath, Global_gamepathIsValid
    if Global_gamepath == "":
        if get_helldivers2_path():
            Global_gamepath = get_helldivers2_path()
        else:
            Global_gamepath = Global_defaultgamepath
    if Global_gamepathIsValid:
        slim_init(Global_gamepath)
    config = configparser.ConfigParser()
    config['DEFAULT'] = {'filepath' : Global_gamepath}
    with open(Global_configpath, 'w') as configfile:
        config.write(configfile)

#endregion

#region Classes and Functions: Stingray Archives

class TocEntry:

    def __init__(self):
        self.FileID = self.TypeID = self.TocDataOffset = self.Unknown1 = self.GpuResourceOffset = self.Unknown2 = self.TocDataSize = self.GpuResourceSize = self.EntryIndex = self.StreamSize = self.StreamOffset = 0
        self.Unknown3 = 16
        self.Unknown4 = 64

        self.TocData =  self.TocData_OLD = b""
        self.GpuData =  self.GpuData_OLD = b""
        self.StreamData =  self.StreamData_OLD = b""

        # Custom Dev stuff
        self.LoadedData = None
        self.IsLoaded   = False
        self.IsModified = False
        self.IsCreated  = False # custom created, can be removed from archive
        self.IsSelected = False
        self.MaterialTemplate = None # for determining tuple to use for labeling textures in the material editor
        self.DEV_DrawIndex = -1

    # -- Serialize TocEntry -- #
    def Serialize(self, TocFile: MemoryStream, Index=0):
        self.FileID             = TocFile.uint64(self.FileID)
        self.TypeID             = TocFile.uint64(self.TypeID)
        self.TocDataOffset      = TocFile.uint64(self.TocDataOffset)
        self.StreamOffset       = TocFile.uint64(self.StreamOffset)
        self.GpuResourceOffset  = TocFile.uint64(self.GpuResourceOffset)
        self.Unknown1           = TocFile.uint64(self.Unknown1)
        self.Unknown2           = TocFile.uint64(self.Unknown2)
        self.TocDataSize        = TocFile.uint32(len(self.TocData))
        self.StreamSize        = TocFile.uint32(len(self.StreamData))
        self.GpuResourceSize    = TocFile.uint32(len(self.GpuData))
        self.Unknown3           = TocFile.uint32(self.Unknown3)
        self.Unknown4           = TocFile.uint32(self.Unknown4)
        self.EntryIndex         = TocFile.uint32(Index)
        return self

    # -- Write TocEntry Data -- #
    def SerializeData(self, TocFile: MemoryStream, GpuFile, StreamFile):
        if TocFile.IsReading():
            TocFile.seek(self.TocDataOffset)
            self.TocData = bytearray(self.TocDataSize)
        elif TocFile.IsWriting():
            self.TocDataOffset = TocFile.tell()
        self.TocData = TocFile.bytes(self.TocData)

        if GpuFile.IsWriting(): self.GpuResourceOffset = ceil(float(GpuFile.tell())/64)*64
        if self.GpuResourceSize > 0:
            GpuFile.seek(self.GpuResourceOffset)
            if GpuFile.IsReading(): self.GpuData = bytearray(self.GpuResourceSize)
            self.GpuData = GpuFile.bytes(self.GpuData)

        if StreamFile.IsWriting(): self.StreamOffset = ceil(float(StreamFile.tell())/64)*64
        if self.StreamSize > 0:
            StreamFile.seek(self.StreamOffset)
            if StreamFile.IsReading(): self.StreamData = bytearray(self.StreamSize)
            self.StreamData = StreamFile.bytes(self.StreamData)
        if GpuFile.IsReading():
            self.TocData_OLD    = bytearray(self.TocData)
            self.GpuData_OLD    = bytearray(self.GpuData)
            self.StreamData_OLD = bytearray(self.StreamData)

    # -- Get Data -- #
    def GetData(self):
        return [self.TocData, self.GpuData, self.StreamData]
    # -- Set Data -- #
    def SetData(self, TocData, GpuData, StreamData, IsModified=True):
        self.TocData = TocData
        self.GpuData = GpuData
        self.StreamData = StreamData
        self.TocDataSize     = len(self.TocData)
        self.GpuResourceSize = len(self.GpuData)
        self.StreamSize      = len(self.StreamData)
        self.IsModified = IsModified
    # -- Undo Modified Data -- #
    def UndoModifiedData(self):
        self.TocData = bytearray(self.TocData_OLD)
        self.GpuData = bytearray(self.GpuData_OLD)
        self.StreamData = bytearray(self.StreamData_OLD)
        self.TocDataSize     = len(self.TocData)
        self.GpuResourceSize = len(self.GpuData)
        self.StreamSize      = len(self.StreamData)
        self.IsModified = False
        if self.IsLoaded:
            self.Load(True, False)
    # -- Load Data -- #
    def Load(self, Reload=False, MakeBlendObject=True, LoadMaterialSlotNames=False):
        callback = None
        if self.TypeID == UnitID: callback = LoadStingrayUnit
        if self.TypeID == TexID: callback = LoadStingrayTexture
        if self.TypeID == MaterialID: callback = LoadStingrayMaterial
        if self.TypeID == ParticleID: callback = LoadStingrayDump
        if self.TypeID == CompositeUnitID: callback = LoadStingrayCompositeUnit
        if self.TypeID == BoneID: callback = LoadStingrayBones
        if self.TypeID == AnimationID: callback = LoadStingrayAnimation
        if self.TypeID == StateMachineID: callback = LoadStingrayStateMachine
        if self.TypeID == XamlID: callback = LoadStingrayXaml
        if self.TypeID == LuaID: callback = LoadStingrayLua
        # if callback == None: callback = LoadStingrayDump

        if callback != None:
            if self.TypeID == UnitID:
                PrettyPrint(f"LoadMaterialSlotNames: {LoadMaterialSlotNames}")
                self.LoadedData = callback(self.FileID, self.TocData, self.GpuData, self.StreamData, Reload, MakeBlendObject, LoadMaterialSlotNames)
            else:
                self.LoadedData = callback(self.FileID, self.TocData, self.GpuData, self.StreamData, Reload, MakeBlendObject)
            if self.LoadedData == None: raise Exception("Archive Entry Load Failed")
            self.IsLoaded = True

    # -- Write Data -- #
    def Save(self, **kwargs):
        if not self.IsLoaded: self.Load(True, False)
        if self.TypeID == UnitID: callback = SaveStingrayMesh
        if self.TypeID == TexID: callback = SaveStingrayTexture
        if self.TypeID == MaterialID: callback = SaveStingrayMaterial
        if self.TypeID == ParticleID: callback = SaveStingrayDump
        if self.TypeID == AnimationID: callback = SaveStingrayAnimation
        if self.TypeID == BoneID: callback = SaveStingrayBones
        if self.TypeID == StateMachineID: callback = SaveStingrayStateMachine
        if self.TypeID == XamlID: callback = SaveStingrayXaml
        if self.TypeID == LuaID: callback = SaveStingrayLua
        # if callback == None: callback = SaveStingrayDump

        if self.IsLoaded:
            data = callback(self, self.FileID, self.TocData, self.GpuData, self.StreamData, self.LoadedData)
            self.SetData(data[0], data[1], data[2])
        return True

class TocFileType:
    def __init__(self, ID=0, NumFiles=0):
        self.unk1     = 0
        self.TypeID   = ID
        self.NumFiles = NumFiles
        self.unk2     = 16
        self.unk3     = 64
    def Serialize(self, TocFile):
        self.unk1     = TocFile.uint64(self.unk1)
        self.TypeID   = TocFile.uint64(self.TypeID)
        self.NumFiles = TocFile.uint64(self.NumFiles)
        self.unk2     = TocFile.uint32(self.unk2)
        self.unk3     = TocFile.uint32(self.unk3)
        return self

class SearchToc:
    def __init__(self):
        self.TocEntries = {}
        self.fileIDs = []
        self.Path = ""
        self.Name = ""

    def HasEntry(self, file_id, type_id):
        try:
            return file_id in self.TocEntries[type_id]
        except KeyError:
            return False

    def FromPackage(self, package_data, package_name):
        self.UpdatePath(os.path.join(Global_gamepath, package_name))
        num_entries = int.from_bytes(package_data[8:12], "little")
        for i in range(num_entries):
            offset = 0x10+i*0x10
            type_id = int.from_bytes(package_data[offset:offset+8], "little")
            file_id = int.from_bytes(package_data[offset+8:offset+16], "little")
            self.fileIDs.append(file_id)
            try:
                self.TocEntries[type_id].append(file_id)
            except KeyError:
                self.TocEntries[type_id] = [file_id]
        return True

    def FromSlimFile(self, path):
        self.UpdatePath(path)
        data = get_package_toc(path)
        if not data:
            PrettyPrint(f"unable to get package {os.path.basename(path)}", 'warn')
            return False
        magic, numTypes, numFiles = struct.unpack_from("<III", data, offset=0)
        if magic != 4026531857:
            PrettyPrint(f"Incorrect magic in package {os.path.basename(path)}: {magic}", 'error')
            return False
        # maybe could save files for later?
        offset = 72 + (numTypes << 5)

        for _ in range(numFiles):
            file_id, type_id, toc_data_offset = struct.unpack_from("<QQQ", data, offset=offset)
            self.fileIDs.append(int(file_id))
            try:
                self.TocEntries[type_id].append(file_id)
            except KeyError:
                self.TocEntries[type_id] = [file_id]
            offset += 80

        return True

    def FromFile(self, path):
        self.UpdatePath(path)
        bin_data = b""
        file = open(path, 'r+b')
        bin_data = file.read(12)
        magic, numTypes, numFiles = struct.unpack("<III", bin_data)
        if magic != 4026531857:
            file.close()
            return False

        offset = 60 + (numTypes << 5)
        bin_data = file.read(offset + 80 * numFiles)
        file.close()
        for _ in range(numFiles):
            file_id, type_id = struct.unpack_from("<QQ", bin_data, offset=offset)
            try:
                self.TocEntries[type_id].append(file_id)
            except KeyError:
                self.TocEntries[type_id] = [file_id]
            offset += 80
        return True

    def UpdatePath(self, path):
        self.Path = path
        self.Name = Path(path).name

class StreamToc:
    def __init__(self):
        self.magic      = self.numTypes = self.numFiles = self.unknown = 0
        self.unk4Data   = bytearray(56)
        self.TocTypes   = []
        self.TocEntries = []
        self.TocDict = {}
        self.Path = ""
        self.Name = ""
        self.LocalName = ""

    def Serialize(self, SerializeData=True):
        # Create Toc Types Structs
        if self.TocFile.IsWriting():
            self.UpdateTypes()
        # Begin Serializing file
        if len(self.TocFile.Data) == 0 and self.TocFile.IsReading(): return False
        self.magic      = self.TocFile.uint32(self.magic)
        if self.magic != 4026531857: return False

        self.numTypes   = self.TocFile.uint32(len(self.TocTypes))
        self.numFiles   = self.TocFile.uint32(len(self.TocEntries))
        self.unknown    = self.TocFile.uint32(self.unknown)
        self.unk4Data   = self.TocFile.bytes(self.unk4Data, 56)

        if self.TocFile.IsReading():
            self.TocTypes   = [TocFileType() for n in range(self.numTypes)]
            self.TocEntries = [TocEntry() for n in range(self.numFiles)]
        # serialize Entries in correct order
        self.TocTypes   = [Entry.Serialize(self.TocFile) for Entry in self.TocTypes]
        TocEntryStart   = self.TocFile.tell()
        if self.TocFile.IsReading():
            self.TocEntries = [Entry.Serialize(self.TocFile) for Entry in self.TocEntries]
            for entry in self.TocEntries:
                try:
                    self.TocDict[entry.TypeID][entry.FileID] = entry
                except KeyError:
                    self.TocDict[entry.TypeID] = {}
                    self.TocDict[entry.TypeID][entry.FileID] = entry
        else:
            Index = 1
            for Type in self.TocTypes:
                for Entry in self.TocEntries:
                    if Entry.TypeID == Type.TypeID:
                        Entry.Serialize(self.TocFile, Index)
                        Index += 1

        # Serialize Data
        if SerializeData:
            for FileEntry in self.TocEntries:
                FileEntry.SerializeData(self.TocFile, self.GpuFile, self.StreamFile)

        # re-write toc entry info with updated offsets
        if self.TocFile.IsWriting():
            self.TocFile.seek(TocEntryStart)
            Index = 1
            for Type in self.TocTypes:
                for Entry in self.TocEntries:
                    if Entry.TypeID == Type.TypeID:
                        Entry.Serialize(self.TocFile, Index)
                        Index += 1
        return True

    def UpdateTypes(self):
        self.TocTypes = []
        for Entry in self.TocEntries:
            exists = False
            for Type in self.TocTypes:
                if Type.TypeID == Entry.TypeID:
                    Type.NumFiles += 1; exists = True
                    break
            if not exists:
                self.TocTypes.append(TocFileType(Entry.TypeID, 1))

    def UpdatePath(self, path):
        self.Path = path
        self.Name = Path(path).name

    def FromFile(self, path, SerializeData=True):
        self.UpdatePath(path)
        toc_data, gpu_data, stream_data = load_package(path)
        self.TocFile = MemoryStream(toc_data)
        self.GpuFile = MemoryStream(gpu_data)
        self.StreamFile = MemoryStream(stream_data)
        return self.Serialize(SerializeData)

    def ToFile(self, path=None):
        global Global_PatchBasePath
        Global_PatchBasePath = ""
        self.TocFile = MemoryStream(IOMode = "write")
        self.GpuFile = MemoryStream(IOMode = "write")
        self.StreamFile = MemoryStream(IOMode = "write")
        self.Serialize()
        if path == None: path = self.Path

        Global_PatchBasePath = path

        with open(path, 'w+b') as f:
            f.write(bytes(self.TocFile.Data))
        with open(path+".gpu_resources", 'w+b') as f:
            f.write(bytes(self.GpuFile.Data))
        with open(path+".stream", 'w+b') as f:
            f.write(bytes(self.StreamFile.Data))

    def GetFileData(self, FileID, TypeID):
        for FileEntry in self.TocEntries:
            if FileEntry.FileID == FileID and FileEntry.TypeID == TypeID:
                return FileEntry.GetData()
        return None
    def GetEntry(self, FileID, TypeID):
        for Entry in self.TocEntries:
            if Entry.FileID == int(FileID) and Entry.TypeID == TypeID:
                return Entry
        return None
    def AddEntry(self, NewEntry, override=False, ReloadUI=True):
        if self.GetEntry(NewEntry.FileID, NewEntry.TypeID) != None:
            if not override:
                raise Exception("Entry with same ID already exists")
            # override=True：先移除旧条目再添加，避免 TocEntries 列表残留重复条目
            self.RemoveEntry(NewEntry.FileID, NewEntry.TypeID, ReloadUI=False)
        try:
            self.TocDict[NewEntry.TypeID][NewEntry.FileID] = NewEntry
        except KeyError:
            self.TocDict[NewEntry.TypeID] = {}
            self.TocDict[NewEntry.TypeID][NewEntry.FileID] = NewEntry
        self.TocEntries.append(NewEntry)
        if ReloadUI: self.UpdateTypes()
    def RemoveEntry(self, FileID, TypeID, ReloadUI=True):
        Entry = self.GetEntry(FileID, TypeID)
        if Entry != None:
            try:
                del self.TocDict[TypeID][FileID]
            except KeyError:
                pass
            self.TocEntries.remove(Entry)
            if ReloadUI: self.UpdateTypes()

class TocManager():
    def __init__(self):
        self.SearchArchives  = []
        self.LoadedArchives  = []
        self.ActiveArchive   = None
        self.Patches         = []
        self.ActivePatch     = None

        self.CopyBuffer      = []
        self.SelectedEntries = []
        self.DrawChain       = []
        self.LastSelected = None # Last Entry Manually Selected
        self.SavedFriendlyNames   = []
        self.SavedFriendlyNameIDs = []
        self._game_archive_read_cache = None
        self._independent_save_templates = None
        self._mesh_save_transaction = None

    @contextmanager
    def game_archive_read_cache(self):
        """Reuse base-game reads only for one synchronous operation."""
        if self._game_archive_read_cache is not None:
            yield
            return
        self._game_archive_read_cache = {'entries': {}, 'archives': {}}
        try:
            yield
        finally:
            self._game_archive_read_cache = None
    #________________________________#
    # ---- Entry Selection Code ---- #
    def SelectEntries(self, Entries, Append=False):
        if not Append: self.DeselectAll()
        if len(Entries) == 1:
            Global_TocManager.LastSelected = Entries[0]

        for Entry in Entries:
            if Entry not in self.SelectedEntries:
                Entry.IsSelected = True
                self.SelectedEntries.append(Entry)
    def DeselectEntries(self, Entries):
        for Entry in Entries:
            Entry.IsSelected = False
            if Entry in self.SelectedEntries:
                self.SelectedEntries.remove(Entry)
    def DeselectAll(self):
        for Entry in self.SelectedEntries:
            Entry.IsSelected = False
        self.SelectedEntries = []
        self.LastSelected = None

    #________________________#
    # ---- Archive Code ---- #
    def LoadArchive(self, path, SetActive=True, IsPatch=False):
        # TODO: Add error if IsPatch is true but the path is not to a patch
        global Global_MaterialParentIDs
        cache = (self._game_archive_read_cache
                 if not SetActive and not IsPatch and '.patch_' not in str(path).lower() else None)
        if cache is not None and path in cache['archives']:
            return cache['archives'][path]

        for Archive in self.LoadedArchives:
            if Archive.Path == path:
                if SetActive and not IsPatch:
                    self.SetActive(Archive)
                return Archive
        archiveID = path.replace(Global_gamepath, '')
        archiveName = GetArchiveNameFromID(archiveID)
        PrettyPrint(f"Loading Archive: {archiveID} {archiveName}")
        toc = StreamToc()
        toc.FromFile(path)

        # add to global animation mapping:
        global Global_AnimationMapping
        if toc.TocDict.get(StateMachineID, None):
            for state_machine in toc.TocDict[StateMachineID].values():
                if not state_machine.IsLoaded:
                    state_machine.Load(False, False)
                for animation_id in state_machine.LoadedData.animation_ids:
                    try:
                        Global_AnimationMapping[animation_id].add(state_machine.FileID)
                    except KeyError:
                        Global_AnimationMapping[animation_id] = set()
                        Global_AnimationMapping[animation_id].add(state_machine.FileID)


        if SetActive and not IsPatch:
            self.LoadedArchives.append(toc)
            self.SetActive(toc)
        elif SetActive and IsPatch:
            self.Patches.append(toc)
            self.ActivePatch = toc
            bpy.context.scene.Hd2ToolPanelSettings.Patches = self.ActivePatch.Name

            # 预载材质模板
            for entry in self.ActivePatch.TocEntries:
                if entry.TypeID == MaterialID:
                    ID = GetEntryParentMaterialID(entry)
                    if (is_ultra_main(entry.TocData)
                            or is_embedded_shader_root(entry.TocData, entry.GpuData)):
                        entry.MaterialTemplate = material_template_name(entry.TocData, entry.GpuData)
                    elif ID in Global_MaterialParentIDs:
                        entry.MaterialTemplate = Global_MaterialParentIDs[ID]
                        # entry.Load()
                        PrettyPrint(f"Find Custom material, Template: {entry.MaterialTemplate}")
                    else:
                        entry.MaterialTemplate = None


        # Get search archives
        if len(self.SearchArchives) == 0:
            if is_slim_version():
                futures = []
                tocs = []
                executor = concurrent.futures.ThreadPoolExecutor()
                bundle_database = open(os.path.join(Global_gamepath, "bundle_database.data"), 'rb')
                bundle_database_data = bundle_database.read()
                num_packages = int.from_bytes(bundle_database_data[4:8], "little")
                for i in range(num_packages):
                    offset = 0x10 + 0x33 * i
                    name = bundle_database_data[offset:offset+0x33].decode().split("\x17")[0]
                    search_toc = SearchToc()
                    tocs.append(search_toc)
                    futures.append(executor.submit(search_toc.FromSlimFile, os.path.join(Global_gamepath, name)))
                for index, future in enumerate(futures):
                    if future.result():
                        self.SearchArchives.append(tocs[index])
                executor.shutdown()
            else:
                futures = []
                tocs = []
                executor = concurrent.futures.ThreadPoolExecutor()
                for root, dirs, files in os.walk(Path(path).parent):
                    for name in files:
                        if Path(name).suffix == "":
                            search_toc = SearchToc()
                            tocs.append(search_toc)
                            futures.append(executor.submit(search_toc.FromFile, os.path.join(root, name)))
                for index, future in enumerate(futures):
                    if future.result():
                        self.SearchArchives.append(tocs[index])
                executor.shutdown()


        if cache is not None:
            cache['archives'][path] = toc
        return toc

    def GetEntryByLoadArchive(self, FileID: int, TypeID: int):
        return self.GetEntry(FileID, TypeID, SearchAll=True, IgnorePatch=True)

    def GetEntryFromGameArchive(self, FileID: int, TypeID: int):
        cache = self._game_archive_read_cache
        if cache is None:
            return self._get_entry_from_game_archive(FileID, TypeID)
        key = int(FileID), int(TypeID)
        if key not in cache['entries']:
            cache['entries'][key] = self._get_entry_from_game_archive(*key)
        return cache['entries'][key]

    def _get_entry_from_game_archive(self, FileID: int, TypeID: int):
        """Get an entry from a base game archive, never from a user Patch.

        GetEntryByLoadArchive ignores ActivePatch but still checks
        ActiveArchive first. When a generated .patch_N file is opened as an
        archive, that returns the modified bone table and makes a reimport
        inherit its Animated flags. SearchArchives contains the extensionless
        base game packages, so query it directly before any active archive.
        """
        for search_archive in self.SearchArchives:
            if not search_archive.HasEntry(FileID, TypeID):
                continue
            game_archive = self.LoadArchive(search_archive.Path, False)
            entry = game_archive.GetEntry(FileID, TypeID)
            if entry is not None:
                return entry

        # Compatibility fallback for unusual/manual data layouts: allow a
        # loaded extensionless archive, but still reject every .patch_N path.
        for archive in self.LoadedArchives:
            if ".patch_" in archive.Path.lower():
                continue
            entry = archive.GetEntry(FileID, TypeID)
            if entry is not None:
                return entry
        return None
    # def GetEntryByPatch(self, FileID: int, TypeID: int):
    #     return self.GetEntry(FileID, TypeID)

    def UnloadArchives(self):
        # TODO: Make sure all data gets unloaded...
        # some how memory can still be too high after calling this
        self.LoadedArchives = []
        self.ActiveArchive  = None
        self.SearchArchives = []

    def UnloadPatches(self):
        self.Patches = []
        self.ActivePatch = None

    def SetActive(self, Archive):
        if Archive != self.ActiveArchive:
            self.ActiveArchive = Archive
            self.DeselectAll()
        settings = getattr(bpy.context.scene, 'Hd2ToolPanelSettings', None)
        if (settings is not None and Archive in self.LoadedArchives
                and settings.LoadedArchives != Archive.Name):
            settings.LoadedArchives = Archive.Name

    def SetActiveByName(self, Name):
        for Archive in self.LoadedArchives:
            if Archive.Name == Name:
                self.SetActive(Archive)

    #______________________#
    # ---- Entry Code ---- #
    def GetEntry(self, FileID, TypeID, SearchAll=False, IgnorePatch=False):
        # Check Active Patch
        if not IgnorePatch and self.ActivePatch != None:
            Entry = self.GetPatchEntry_B(FileID, TypeID)
            if Entry != None:
                return Entry
        # Only the explicitly saved material pack of this Blend project is a
        # cross-Archive authoring source. Never search unrelated user Patches.
        if not IgnorePatch and TypeID in shared_materials.RESOURCE_TYPES:
            Entry = _shared_material_entry(self, int(FileID), TypeID)
            if Entry is not None:
                return Entry
        # Check Active Archive
        if self.ActiveArchive != None:
            Entry = self.ActiveArchive.GetEntry(FileID, TypeID)
            if Entry != None:
                return Entry
        # Check All Loaded Archives
        for Archive in self.LoadedArchives:
            Entry = Archive.GetEntry(FileID, TypeID)
            if Entry != None:
                return Entry
        # Check All Search Archives
        if SearchAll:
            for Archive in self.SearchArchives:
                if Archive.HasEntry(FileID, TypeID):
                    return self.LoadArchive(Archive.Path, False).GetEntry(FileID, TypeID)
            PrettyPrint(f"Could not find entry of FileID: {FileID} TypeID: {TypeID}")
        return None

    def Load(self, FileID, TypeID, Reload=False, SearchAll=False):
        Entry = self.GetEntry(FileID, TypeID, SearchAll)
        if Entry != None: Entry.Load(Reload)

    def Save(self, FileID, TypeID):
        Entry = self.GetEntry(FileID, TypeID)
        if not Global_TocManager.IsInPatch(Entry):
            Entry = self.AddEntryToPatch(FileID, TypeID)

        if Entry != None: Entry.Save()

    def CopyPaste(self, Entry, GenID = False, NewID = None):
        if self.ActivePatch == None:
            raise Exception("No patch exists, please create one first")
        if self.ActivePatch:
            dup = deepcopy(Entry)
            dup.IsCreated = True
            # if self.ActivePatch.GetEntry(dup.FileID, dup.TypeID) != None and NewID == None:
            #     GenID = True
            if GenID and NewID == None: SetEntryFileID(dup, r.randint(0x100000000, 0xffffffffffffffff))
            if NewID != None:
                SetEntryFileID(dup, NewID)

            self.ActivePatch.AddEntry(dup)
    def Copy(self, Entries):
        self.CopyBuffer = []
        for Entry in Entries:
            if Entry != None: self.CopyBuffer.append(Entry)
    def Paste(self, GenID = False, NewID = None):
        if self.ActivePatch == None:
            raise Exception("No patch exists, please create one first")
        if self.ActivePatch:
            for ToCopy in self.CopyBuffer:
                self.CopyPaste(ToCopy, GenID, NewID)
            self.CopyBuffer = []

    def ClearClipboard(self):
        self.CopyBuffer = []

    #______________________#
    # ---- Patch Code ---- #
    def PatchActiveArchive(self, path=None, *, prepared_patch=None):
        patch = self.ActivePatch
        if bpy.context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            patch = (prepared_patch if prepared_patch is not None
                     else _independent_model_export_patch(bpy.context, patch))
            requested = Path(path or patch.Path)
            index = re.search(r"\.patch_(\d+)$", requested.name)
            if index is None:
                raise shared_materials.MaterialPackagingError("模型输出名称缺少合法 Patch 序号")
            # Only the material pack uses 9ba. Keep body/helmet filenames bound
            # to their own base Archive, even with an old Rename toggle set.
            path = str(requested.with_name(self.ActiveArchive.Name + ".patch_" + index.group(1)))
        if export_hooks.has_hooks(export_hooks.BEFORE_PATCH_WRITE):
            changes = export_hooks._collect_replacements(
                self.ActiveArchive, Path(path or patch.Path).name, patch, self.GetEntry)
            if changes:
                patch = _resource_subset_patch(patch, patch.TocEntries)
                for (type_id, file_id), data in changes.items():
                    patch.TocDict[type_id][file_id].SetData(data.TocData, data.GpuData, data.StreamData)
        patch.ToFile(path=path)

    def CreatePatchFromActive(self, NewPatchIndex):
        if self.ActiveArchive is None:
            raise Exception("没有激活的Archive，无法创建Patch，请先载入一个Archive。")
        self.ActivePatch = deepcopy(self.ActiveArchive)
        self.ActivePatch.TocEntries = []
        self.ActivePatch.TocTypes = []
        path = self.ActiveArchive.Path

        if path.find(".patch_") != -1:
            path = path[:path.find(".patch_")] + ".patch_" + str(NewPatchIndex)
        else:
            path = path + ".patch_" + str(NewPatchIndex)

        # A blank Patch must not retain the copied base Archive's lookup table.
        self.ActivePatch.TocDict = {}
        path = self.remove_duplicate_patches(path)

        self.ActivePatch.UpdatePath(path)
        self.Patches.append(self.ActivePatch)
        bpy.context.scene.Hd2ToolPanelSettings.Patches = self.ActivePatch.Name

    def RenameActivePatch(self, NewPath):
        if self.ActivePatch == None:
            raise Exception("没有激活的Patch，无法重命名，请先创建一个Patch。")
        path = self.ActivePatch.Path

        fileNamelist = path.split("\\")[:-1]
        fileNamelist.append(NewPath)
        Rename_path = "\\".join(fileNamelist)
        return Rename_path


    def SetActivePatch(self, Patch):
        self.ActivePatch = Patch

    def SetActivePatchByName(self, Name):
        for Patch in self.Patches:
            if Patch.Name == Name:
                self.SetActivePatch(Patch)
    def CheckActivePatch(self):
        if self.ActivePatch == None:
            return False
        else:
            return True

    def AddNewEntryToPatch(self, Entry, ReloadUI=True):
        if self.ActivePatch == None:
            raise Exception("没有激活的Patch，无法添加Entry，请先创建一个Patch。")
        self.ActivePatch.AddEntry(Entry, ReloadUI=ReloadUI)

    def AddEntryToPatch(self, FileID, TypeID, ReloadUI=True):
        if self.ActivePatch == None:
            raise Exception("没有激活的Patch，无法添加Entry，请先创建一个Patch。")

        # Unit dependencies frequently live outside the active archive. Search
        # every indexed archive so Bones/StateMachine/Animation copies are not
        # silently omitted from the patch.
        Entry = self.GetEntry(FileID, TypeID, SearchAll=True)
        if Entry != None:
            PatchEntry = deepcopy(Entry)
            if PatchEntry.IsSelected:
                self.SelectEntries([PatchEntry], True)
            self.ActivePatch.AddEntry(PatchEntry, ReloadUI=ReloadUI)
            return PatchEntry
        return None

    def AddEntryToPatchID(self, Entry, dest_id, ReloadUI=True):
        if self.ActivePatch == None:
            raise Exception("没有激活的Patch，无法添加Entry，请先创建一个Patch。")
        if Entry != None:
            PatchEntry = deepcopy(Entry)
            SetEntryFileID(PatchEntry, dest_id)
            self.ActivePatch.AddEntry(PatchEntry, override=True, ReloadUI=ReloadUI)
            return PatchEntry
        return None

    def RemoveEntryFromPatch(self, FileID, TypeID, ReloadUI=True):
        if self.ActivePatch != None:
            self.ActivePatch.RemoveEntry(FileID, TypeID, ReloadUI=ReloadUI)
        return None

    def GetPatchEntry(self, Entry):
        if self.ActivePatch != None:
            return self.ActivePatch.GetEntry(Entry.FileID, Entry.TypeID)
        return None
    def GetPatchEntry_B(self, FileID, TypeID):
        if self.ActivePatch != None:
            entry = self.ActivePatch.GetEntry(FileID, TypeID)
            if self._mesh_save_transaction is not None and entry is not None:
                self._mesh_save_transaction.protect(entry)
            return entry
        return None

    def IsInPatch(self, Entry):
        if self.ActivePatch != None:
            PatchEntry = self.ActivePatch.GetEntry(Entry.FileID, Entry.TypeID)
            if PatchEntry != None: return True
            else: return False
        return False

    def DuplicateEntry(self, FileID, TypeID, NewID):
        Entry = self.GetEntry(FileID, TypeID)
        if Entry != None:
            self.CopyPaste(Entry, False, NewID)
    #______________________#
    # ---- Other Code ---- #
    def remove_duplicate_patches(self, path):
        """Choose a numeric free suffix for the same Archive (9 < 10 < 11)."""
        patch_name = os.path.basename(path)
        names = {patch.Name for patch in self.Patches}
        if patch_name not in names:
            return path
        match = re.fullmatch(r"(.+\.patch_)(\d+)", patch_name)
        if match is None:
            raise ValueError("Patch 名称必须以 .patch_数字 结尾")
        prefix = match.group(1)
        indices = [
            int(name[len(prefix):]) for name in names
            if name.startswith(prefix) and name[len(prefix):].isdigit()
        ]
        next_index = max(indices + [int(match.group(2))]) + 1
        return os.path.join(os.path.dirname(path), prefix + str(next_index))


#endregion

#region Classes and Functions: Stingray Animation
def LoadStingrayAnimation(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    toc = MemoryStream(TocData)
    PrettyPrint("Loading Animation")
    animation = StingrayAnimation()
    animation.Serialize(toc)
    PrettyPrint("Finished Loading Animation")
    if MakeBlendObject: # To-do: create action for armature
        context = bpy.context
        armature = context.active_object
        try:
            bones_id = int(armature['BonesID'])
        except ValueError:
            raise Exception(f"\n\nCould not obtain custom property: BonesID from armature: {armature.name}. Please make sure this is a valid value")
        try:
            state_machine_id = int(armature['StateMachineID'])
        except ValueError:
            raise Exception(f"\n\nCould not obtain custom property: StateMachineID from armature: {armature.name}. Please make sure this is a valid value")
        state_machine_entry = Global_TocManager.GetEntryByLoadArchive(int(state_machine_id), StateMachineID)
        if not state_machine_entry:
            raise AnimationException("This animation is not for this armature")
        if not state_machine_entry.IsLoaded:
            state_machine_entry.Load()
        if int(ID) not in state_machine_entry.LoadedData.animation_ids:
            raise AnimationException("This animation is not for this armature")
        bones_entry = Global_TocManager.GetEntry(int(bones_id), BoneID, SearchAll=True, IgnorePatch=False)
        if not bones_entry.IsLoaded:
            bones_entry.Load()
        bones_data = bones_entry.TocData
        state_machine_entry = Global_TocManager.GetEntry(int(state_machine_id), StateMachineID, SearchAll=True, IgnorePatch=False)
        if not state_machine_entry.IsLoaded:
            state_machine_entry.Load()
        state_machine_data = state_machine_entry.LoadedData
        animation.to_action(context, armature, bones_data, state_machine_data, ID)
    return animation

def SaveStingrayAnimation(self, ID, TocData, GpuData, StreamData, Animation):
    toc = MemoryStream(IOMode = "write")
    Animation.Serialize(toc)
    return [toc.Data, b"", b""]

#endregion

#region Classes and Functions: Stingray State Machines
def LoadStingrayStateMachine(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    toc = MemoryStream(TocData)
    state_machine = StingrayStateMachine()
    state_machine.Serialize(toc)
    return state_machine

def SaveStingrayStateMachine(self, ID, TocData, GpuData, StreamData, StateMachine):
    toc = MemoryStream(IOMode = "write")
    StateMachine.Serialize(toc)
    return [toc.Data, b"", b""]
#endregion

#region Classes and Functions: Stingray Materials


def LoadStingrayMaterial(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    exists = True
    force_reload = False
    try:
        mat = bpy.data.materials[str(ID)]
        if not mat.use_nodes: force_reload = True
    except: exists = False


    f = MemoryStream(TocData)
    Material = StingrayMaterial()
    Material.Serialize(f)
    if MakeBlendObject and not (exists and not Reload): AddMaterialToBlend(ID, Material)
    elif force_reload: AddMaterialToBlend(ID, Material, True)
    return Material

def _SaveUltraMaterial(ID, GpuData, StreamData, material):
    """Save embedded shaders transactionally, including roots with no template."""
    patch = Global_TocManager.ActivePatch
    if patch is None:
        raise ValueError('没有激活的Patch，无法保存材质')
    candidate = deepcopy(material)
    random_ids = bpy.context.scene.Hd2ToolPanelSettings.GenerateRandomTextureIDs
    pending = {}
    explicit_import_ids = set()
    for index, texture_id in enumerate(candidate.TexIDs):
        path = candidate.DEV_DDSPaths[index]
        if path is None:
            # Saving a parameter must not rekey every texture or delete defaults
            # used by another root. Still include available external dependencies.
            if patch.GetEntry(texture_id, TexID) is None:
                source = Global_TocManager.GetEntry(texture_id, TexID, SearchAll=True)
                if source is not None:
                    pending.setdefault(texture_id, deepcopy(source))
            continue
        path = path.replace('[-_线性_-] ', '')
        if CheckTextureExtension(path):
            with open(path, 'rb') as f:
                dds = f.read()
        else:
            tempdir = tempfile.gettempdir()
            DDS_Export_Linear(tempdir=tempdir, input_path=path, strict=True)
            converted = os.path.join(tempdir, CheckTextureName(path) + '.dds')
            with open(converted, 'rb') as f:
                dds = f.read()
        if len(dds) <= 148 or dds[:4] != b'DDS ' or dds[84:88] != b'DX10':
            raise ValueError('Ultra 贴图须为含像素数据的 DX10 DDS，未修改材质或旧纹理')
        texture = StingrayTexture()
        texture.FromDDS(dds)
        toc, gpu, stream = (MemoryStream(IOMode='write') for _ in range(3))
        texture.Serialize(toc, gpu, stream)
        if texture.Width <= 0 or texture.Height <= 0:
            raise ValueError('Ultra 贴图尺寸无效，未修改材质或旧纹理')
        if random_ids:
            for attempt in range(100):
                replacement = r.randint(1, 0xffffffffffffffff)
                if (replacement != texture_id and replacement not in pending
                        and Global_TocManager.GetEntry(replacement, TexID, SearchAll=True) is None):
                    texture_id = replacement
                    break
            else:
                raise ValueError('Ultra 贴图随机 ID 冲突，未修改材质或旧纹理')
        entry = TocEntry()
        entry.FileID, entry.TypeID, entry.IsCreated = texture_id, TexID, True
        entry.SetData(toc.Data, gpu.Data, stream.Data, False)
        if texture_id in explicit_import_ids and pending[texture_id].GetData() != entry.GetData():
            raise ValueError('多个槽为同一纹理 ID 指定不同文件，请启用随机纹理 ID')
        pending[texture_id] = entry
        explicit_import_ids.add(texture_id)
        candidate.TexIDs[index] = texture_id
        candidate.DEV_DDSPaths[index] = None
    output = MemoryStream(IOMode='write')
    candidate.Serialize(output)
    # Both conversion and main serialization have succeeded before any mutation.
    entries_before = list(patch.TocEntries)
    dict_before = {kind: dict(entries) for kind, entries in patch.TocDict.items()}
    types_before = list(patch.TocTypes)
    try:
        for entry in pending.values():
            patch.AddEntry(entry, override=True, ReloadUI=False)
        if pending:
            patch.UpdateTypes()
    except Exception:
        patch.TocEntries, patch.TocDict = entries_before, dict_before
        patch.TocTypes = types_before
        raise
    material.TexIDs = candidate.TexIDs
    material.DEV_DDSPaths = candidate.DEV_DDSPaths
    # Old texture entries are retained: other resources can have opaque references.
    return [output.Data, GpuData, StreamData]


def SaveStingrayMaterial(self, ID, TocData, GpuData, StreamData, LoadedData):
    mat = LoadedData
    if is_ultra_material(mat) or (mat.ParentMaterialID == 0 and GpuData):
        return _SaveUltraMaterial(ID, GpuData, StreamData, mat)
    for TexIdx in range(len(mat.TexIDs)):
        oldTexID = mat.TexIDs[TexIdx]
        if mat.DEV_DDSPaths[TexIdx] != None:

            if CheckTextureExtension(mat.DEV_DDSPaths[TexIdx]):
                # get texture data
                StingrayTex = StingrayTexture()
                with open(mat.DEV_DDSPaths[TexIdx], 'r+b') as f:
                    StingrayTex.FromDDS(f.read())
            else: # 如果是tga或png,就使用texconv转换dds并保存到软件缓存路径
                tempdir = tempfile.gettempdir()
                if "[-_线性_-] " in mat.DEV_DDSPaths[TexIdx]:
                    mat.DEV_DDSPaths[TexIdx] = mat.DEV_DDSPaths[TexIdx].replace("[-_线性_-] ", "")
                    DDS_Export_Linear(tempdir=tempdir,input_path=mat.DEV_DDSPaths[TexIdx])

                else:
                    DDS_Export_Linear(tempdir=tempdir,input_path=mat.DEV_DDSPaths[TexIdx])

                tga2dds_path = os.path.join(tempdir, CheckTextureName(mat.DEV_DDSPaths[TexIdx])+".dds")
                StingrayTex = StingrayTexture()
                with open(tga2dds_path, 'r+b') as f:
                    StingrayTex.FromDDS(f.read())

            Toc = MemoryStream(IOMode="write")
            Gpu = MemoryStream(IOMode="write")
            Stream = MemoryStream(IOMode="write")
            StingrayTex.Serialize(Toc, Gpu, Stream)
            # add texture entry to archive
            Entry = TocEntry()

            TextureID = oldTexID
            if bpy.context.scene.Hd2ToolPanelSettings.GenerateRandomTextureIDs:
               TextureID = r.randint(1, 0xffffffffffffffff)

            Entry.FileID = TextureID
            Entry.TypeID = TexID
            Entry.IsCreated = True
            Entry.SetData(Toc.Data, Gpu.Data, Stream.Data, False)
            Global_TocManager.AddNewEntryToPatch(Entry)
            mat.TexIDs[TexIdx] = TextureID

        else:
            Global_TocManager.Load(int(mat.TexIDs[TexIdx]), TexID, False, True)
            Entry = Global_TocManager.GetEntry(int(mat.TexIDs[TexIdx]), TexID, True)
            if Entry != None:
                Entry = deepcopy(Entry)

                TextureID = oldTexID
                if bpy.context.scene.Hd2ToolPanelSettings.GenerateRandomTextureIDs:
                    TextureID = r.randint(1, 0xffffffffffffffff)

                Entry.FileID = TextureID
                Entry.IsCreated = True

                ExistingEntry = Global_TocManager.GetEntry(Entry.FileID, Entry.TypeID)
                if ExistingEntry:
                    Global_TocManager.RemoveEntryFromPatch(ExistingEntry.FileID, ExistingEntry.TypeID)

                Global_TocManager.AddNewEntryToPatch(Entry)
                mat.TexIDs[TexIdx] = TextureID

        if bpy.context.scene.Hd2ToolPanelSettings.GenerateRandomTextureIDs:
            Global_TocManager.RemoveEntryFromPatch(oldTexID, TexID)
    f = MemoryStream(IOMode="write")
    LoadedData.Serialize(f)
    # Complete root materials carry their shaders in the GPU sidecar.
    return [f.Data, GpuData, StreamData]

def AddMaterialToBlend(ID, StringrayMat, EmptyMatExists=False):
    if EmptyMatExists:
        mat = bpy.data.materials[str(ID)]
    else:
        mat = bpy.data.materials.new(str(ID)); mat.name = str(ID)

    mat.diffuse_color = (r.random(), r.random(), r.random(), 1)
    mat.use_nodes = True
    # bsdf = mat.node_tree.nodes["Principled BSDF"]
    idx = 0
    for TextureID in StringrayMat.TexIDs:
        # Create Node
        texImage = mat.node_tree.nodes.new('ShaderNodeTexImage')
        texImage.location = (-450, 850 - 300*idx)

        # Load Texture
        try:    bpy.data.images[str(TextureID)]
        except: Global_TocManager.Load(TextureID, TexID, False, True)
        # Apply Texture
        try: texImage.image = bpy.data.images[str(TextureID)]
        except:
            PrettyPrint(f"Failed to load texture {TextureID}. This is not fatal, but does mean that the materials in Blender will have empty image texture nodes", "warn")
            pass
        idx +=1



# 检查导入纹理的格式
def CheckTextureExtension(TexPath):
    file_name,file_extension = os.path.splitext(os.path.basename(TexPath))
    if file_extension.lower() == ".dds":
        return True
    else:
        return False

def CheckTextureName(TexPath):
    file_name,file_extension = os.path.splitext(os.path.basename(TexPath))
    return file_name


# def DDS_Export_SRGB(tempdir,input_path):
#     subprocess.run([Global_texconvpath, "-y", "-o", tempdir, "-ft", "dds", "-dx10", "-f", "R8G8B8A8_UNORM","-m","1","--ignore-srgb","-alpha","-sepalpha", "--tga-zero-alpha",input_path ], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
#     # subprocess.run([Global_texconvpath, "-y", "-o", tempdir, "-ft", "dds", "-dx10", "-f", "R8G8B8A8_UNORM_SRGB","-m","1","-srgb","-alpha","-sepalpha", "--tga-zero-alpha",input_path ], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
#     PrettyPrint("DDS_Export_SRGB", "info")

def DDS_Export_Linear(tempdir,input_path,strict=False):
    subprocess.run([Global_texconvpath, "-y", "-o", tempdir, "-ft", "dds", "-dx10", "-f", "BC7_UNORM","-m","1","--ignore-srgb","-alpha","-sepalpha", "--tga-zero-alpha",input_path ], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, check=strict)
    PrettyPrint("DDS_Export_Linear", "info")
#endregion

#region Classes and Functions: Stingray Textures



def LoadStingrayTexture(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    exists = True
    try: bpy.data.images[str(ID)]
    except: exists = False

    StingrayTex = StingrayTexture()
    StingrayTex.Serialize(MemoryStream(TocData), MemoryStream(GpuData), MemoryStream(StreamData))
    dds = StingrayTex.ToDDS()

    if MakeBlendObject and not (exists and not Reload):
        tempdir = tempfile.gettempdir()
        dds_path = f"{tempdir}/{ID}.dds"
        tga_path = f"{tempdir}/{ID}.tga"

        with open(dds_path, 'w+b') as f:
            f.write(dds)

        subprocess.run([Global_texconvpath, "-y", "-o", tempdir, "-ft", "tga", "-f", "R8G8B8A8_UNORM","-m","1","--ignore-srgb","-alpha","-sepalpha", "--tga-zero-alpha", dds_path], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

        if os.path.isfile(tga_path):
            image = bpy.data.images.load(tga_path)
            image.name = str(ID)
            image.pack()
        else:
            raise Exception(f"Failed to convert texture {ID} to TGA, or DDS failed to export")

    return StingrayTex

def BlendImageToStingrayTexture(image, StingrayTex):
    tempdir  = tempfile.gettempdir()
    dds_path = f"{tempdir}/blender_img.dds"
    tga_path = f"{tempdir}/blender_img.tga"

    image.file_format = 'TARGA_RAW'
    image.filepath_raw = tga_path
    image.save()

    subprocess.run([Global_texconvpath, "-y", "-o", tempdir, "-ft", "dds", "-dx10", "-f", "BC7_UNORM","-m","1","--ignore-srgb","-alpha","-sepalpha", "--tga-zero-alpha", tga_path], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

    if os.path.isfile(dds_path):
        with open(dds_path, 'r+b') as f:
            StingrayTex.FromDDS(f.read())
    else:
        raise Exception("Failed to convert TGA to DDS")

def SaveStingrayTexture(self,ID, TocData, GpuData, StreamData, LoadedData):
    exists = True
    try: bpy.data.images[str(ID)]
    except: exists = False

    Toc = MemoryStream(IOMode="write")
    Gpu = MemoryStream(IOMode="write")
    Stream = MemoryStream(IOMode="write")

    LoadedData.Serialize(Toc, Gpu, Stream)

    return [Toc.Data, Gpu.Data, Stream.Data]

#endregion

#region Classes and Functions: Stingray Bones

def LoadStingrayBones(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    StingrayBonesData = StingrayBones(Global_BoneNames)
    StingrayBonesData.Serialize(MemoryStream(TocData))
    return StingrayBonesData

def SaveStingrayBones(self, ID, TocData, GpuData, StreamData, LoadedData):
    # A shorter bone table must not retain strings from the old buffer. Those
    # stale names make animation indices resolve to the wrong bones on reload.
    f = MemoryStream(IOMode="write")
    LoadedData.Serialize(f)
    return [f.Data, b"", b""]

#endregion

#region Classes and Functions: Stingray Composite Meshes


def LoadStingrayCompositeUnit(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    StingrayCompositeMeshData = StingrayCompositeUnit()
    StingrayCompositeMeshData.Serialize(MemoryStream(TocData), MemoryStream(GpuData))
    return StingrayCompositeMeshData

#endregion

#region Classes and Functions: Stingray Meshes

def LoadStingrayUnit(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject, LoadMaterialSlotNames=False):
    toc  = MemoryStream(TocData)
    gpu  = MemoryStream(GpuData)

    bone_data = None
    state_machine_data = None
    StingrayMesh = StingrayMeshFile()
    StingrayMesh.NameHash = int(ID)
    StingrayMesh.LoadMaterialSlotNames = LoadMaterialSlotNames
    StingrayMesh.Serialize(toc, gpu, Global_TocManager)
    bones_entry = Global_TocManager.GetEntry(StingrayMesh.BonesRef, BoneID, SearchAll=True, IgnorePatch=False)
    if bones_entry and not bones_entry.IsLoaded:
        bones_entry.Load(False, False)
    source_bones_entry = Global_TocManager.GetEntryFromGameArchive(
        StingrayMesh.BonesRef, BoneID
    )
    if source_bones_entry and not source_bones_entry.IsLoaded:
        source_bones_entry.Load(False, False)
    state_machine_entry = Global_TocManager.GetEntry(StingrayMesh.StateMachineRef, StateMachineID, SearchAll=True, IgnorePatch=False)
    if state_machine_entry and not state_machine_entry.IsLoaded:
        state_machine_entry.Load(False, False)
    if bones_entry: bone_data = bones_entry.LoadedData
    if state_machine_entry: state_machine_data = state_machine_entry.LoadedData
    source_bone_data = (
        source_bones_entry.LoadedData if source_bones_entry is not None else bone_data
    )
    if MakeBlendObject: CreateModel(
        StingrayMesh, str(ID), Global_BoneNames, Global_BaseNameHashes,
        bone_data, state_machine_data, source_bone_data
    )
    return StingrayMesh

def SaveStingrayMesh(self,ID, TocData, GpuData, StreamData, StingrayMesh):
    # model = GetObjectsMeshData(Global_TocManager, Global_BoneNames)
    # # print(f"模型：{model}")
    # # raise Exception("停止")
    # FinalMeshes = [mesh for mesh in StingrayMesh.RawMeshes]
    # for mesh in model:
    #     for n in range(len(StingrayMesh.RawMeshes)):
    #         if StingrayMesh.RawMeshes[n].MeshInfoIndex == mesh.MeshInfoIndex:
    #             FinalMeshes[n] = mesh
    if bpy.context.scene.Hd2ToolPanelSettings.AutoLods:
        lod0 = None
        for mesh in StingrayMesh.RawMeshes:
            if mesh.LodIndex == 0:
                lod0 = mesh
                break
        # print(lod0)
        if lod0 != None:
            for n in range(len(StingrayMesh.RawMeshes)):
                if StingrayMesh.RawMeshes[n].IsLod():
                    newmesh = copy.copy(lod0)
                    newmesh.MeshInfoIndex = StingrayMesh.RawMeshes[n].MeshInfoIndex
                    StingrayMesh.RawMeshes[n] = newmesh
                    StingrayMesh.TransformInfo.TransformMatrices[StingrayMesh.MeshInfoArray[n].TransformIndex] = StingrayMesh.TransformInfo.TransformMatrices[StingrayMesh.MeshInfoArray[lod0.MeshInfoIndex].TransformIndex]
    # Rebuilt LOD copies are complete here; validate their ranges before serialization.
    update_rebuilt_mesh_extents(StingrayMesh)
    # StingrayMesh.RawMeshes = FinalMeshes
    toc  = MemoryStream(IOMode = "write")
    gpu  = MemoryStream(IOMode = "write")
    StingrayMesh.Serialize(toc, gpu, Global_TocManager)
    return [toc.Data, gpu.Data, b""]

def LoadStingrayXaml(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    f = MemoryStream(TocData)
    Xaml = StingrayXAML()
    Xaml.Serialize(f)
    return Xaml

def SaveStingrayXaml(self, ID, TocData, GpuData, StreamData, LoadedData):
    f = MemoryStream(IOMode="write")
    LoadedData.Serialize(f)
    return [f.Data, b"", b""]

def LoadStingrayLua(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    """拆掉 Stingray 资源头，让插件内部只处理 Lua 正文。"""
    return StingrayLua().FromResource(TocData)

def SaveStingrayLua(self, ID, TocData, GpuData, StreamData, LoadedData):
    """保存时自动恢复长度和版本组成的 8 字节资源头。"""
    return [LoadedData.ToResource(), b"", b""]

#endregion

#region Classes and Functions: Stingray Particles
def LoadStingrayParticle(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    f = MemoryStream(TocData)
    Particle = StingrayParticles()
    Particle.Serialize(f)
    return Particle

def SaveStingrayParticle(self, ID, TocData, GpuData, StreamData, LoadedData):
    f = MemoryStream(TocData, IOMode="write") # Load in original TocData before overwriting it
    LoadedData.Serialize(f)
    return [f.Data, b"", b""]

def LoadStingrayDump(ID, TocData, GpuData, StreamData, Reload, MakeBlendObject):
    StingrayDumpData = StingrayRawDump()
    return StingrayDumpData

def SaveStingrayDump(self, ID, TocData, GpuData, StreamData, LoadedData):
    return [TocData, GpuData, StreamData]
#endregion



#region Operators: Panel Settings
class ButtonOpenCacheDirectory(Operator):
    bl_idname ="helldiver2.open_cache_directory"
    bl_label = "Open Cache Directory"
    bl_description = "打开缓存目录"

    def execute(self, context):
        tempdir = tempfile.gettempdir()
        os.startfile(tempdir)

        return {"FINISHED"}


class ButtonOpenPatchOutDirectory(Operator):
    bl_idname ="helldiver2.open_patch_out_directory"
    bl_label = "Open Patch Out Directory"
    bl_description = "打开输出目录"

    @classmethod
    def poll(cls, context):
        return os.path.exists(Global_PatchBasePath)


    def execute(self, context):
        tempdir = tempfile.gettempdir()
        if os.path.dirname(Global_PatchBasePath) != tempdir:
            os.startfile(os.path.dirname(Global_PatchBasePath))


        return {"FINISHED"}

class ButtonAutoRenamePatch(Operator):
    bl_idname ="helldiver2.button_auto_rename_patch"
    bl_label = "auto_rename_patch"
    bl_description = "将patch重命名为基础资产的patch"

    NewRenamePatchIndex : IntProperty(name="序号", default=0)
    def draw(self, context):
        layout = self.layout; row = layout.row()
        row.label(text="Patch末尾序号:")
        row.prop(self, "NewRenamePatchIndex", icon='COPY_ID')

    def execute(self, context):
        bpy.context.scene.Hd2ToolPanelSettings.NewPatchName = "9ba626afa44a3aa3.patch_" + str(self.NewRenamePatchIndex)

            # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return {"FINISHED"}
    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self)

class ButtonUpdateArchivelistCN(Operator):
    bl_label = "更新已知资产列表"
    bl_idname = "helldiver2.update_archivelist_cn"
    bl_description = "从中文共享ID收集表更新已知资产列表"

    def execute(self, context):
        if get_update_archivelistCN.GetAndUpdateArchivelistCN():
            LoadUpdateArchiveList_CN()
            self.report({'INFO'}, "更新完成")
        else:
            with open(get_update_archivelistCN.Global_ErrorLog, 'r', encoding='utf-8') as f:
                self.report({'ERROR'}, f"更新失败，存在错误: {f.read()}. 错误日志见:{get_update_archivelistCN.Global_ErrorLog}")
        return {"FINISHED"}
#endregion

#region Operators: Archives & Patches
def ArchivesNotLoaded(self):
    if len(Global_TocManager.LoadedArchives) <= 0:
        self.report({'ERROR'}, "No Archives Currently Loaded")
        return True
    else:
        return False

def PatchesNotLoaded(self):
    if len(Global_TocManager.Patches) <= 0:
        self.report({'ERROR'}, "No Patches Currently Loaded")
        return True
    else:
        return False

def hex_to_decimal(hex_string):
    try:
        decimal_value = int(hex_string, 16)
        return decimal_value
    except ValueError:
        PrettyPrint(f"Invalid hexadecimal string: {hex_string}")

class DefaultLoadArchiveOperator(Operator):
    bl_label = "Default Archive"
    bl_description = "载入默认基础资产"
    bl_idname = "helldiver2.archive_import_default"

    @classmethod
    def poll(cls, context):
        return True

    def execute(self, context):
        path = os.path.join(Global_gamepath, BaseArchiveHexID)
        if not os.path.exists(Global_gamepath):
            self.report({'ERROR'}, "Current Filepath is Invalid. Change this in the Settings")
            context.scene.Hd2ToolPanelSettings.MenuExpanded = True
            return{'CANCELLED'}
        Global_TocManager.LoadArchive(path, True, False)

        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return{'FINISHED'}

class LoadArchiveOperator(Operator, ImportHelper):
    bl_label = "Load Archive"
    bl_idname = "helldiver2.archive_import"

    filter_glob: StringProperty(default='*', options={'HIDDEN'})

    is_patch: BoolProperty(name="is_patch", default=False, options={'HIDDEN'})

    filepath: StringProperty(name="File Path", subtype='FILE_PATH', default="")

    def execute(self, context):
        # Sanitize path by removing any provided extension, so the correct TOC file is loaded
        if not self.filepath:
            self.report({'ERROR'}, "文件路径不能为空。")
            return {'CANCELLED'}

        path = Path(self.filepath)
        if not path.suffix.startswith(".patch_"): path = path.with_suffix("")

        Global_TocManager.LoadArchive(str(path), True, self.is_patch)

        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        self.filepath = ""
        return{'FINISHED'}

    def invoke(self, context, event):
        wm = context.window_manager

        if self.filepath:
            return {'FINISHED'}
        else:
            self.filepath = bpy.path.abspath(Global_gamepath)
            wm.fileselect_add(self)
            return {'RUNNING_MODAL'}

class UnloadArchivesOperator(Operator):
    bl_label = "Unload Archives"
    bl_idname = "helldiver2.archive_unloadall"

    def execute(self, context):
        Global_TocManager.UnloadArchives()
        return{'FINISHED'}

class UnloadPatchesOperator(Operator):
    bl_label = "Unload Patches"
    bl_idname = "helldiver2.patches_unloadall"
    bl_description = "Unloads All Current Loaded Patches"

    def execute(self, context):
        Global_TocManager.UnloadPatches()

        scn = context.scene
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        return{'FINISHED'}

class CreatePatchFromActiveOperator(Operator):
    """Create one empty Patch; batch creation is not part of this edition."""
    bl_label = "Create Patch"
    bl_idname = "helldiver2.archive_createpatch"

    NewPatchIndex: IntProperty(
        name="新Patch序号", default=0, min=0,
        description="创建一个空 Patch；重复序号自动在当前最大序号基础上递增",
    )

    def draw(self, context):
        self.layout.prop(self, "NewPatchIndex", icon='COPY_ID')

    def execute(self, context):
        try:
            Global_TocManager.CreatePatchFromActive(NewPatchIndex=self.NewPatchIndex)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        self.report({'INFO'}, "成功创建一个Patch")
        if context.screen is not None:
            for area in context.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()
        return {'FINISHED'}

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

def _with_game_archive_read_cache(function):
    @wraps(function)
    def execute(self, context):
        with Global_TocManager.game_archive_read_cache():
            try:
                return function(self, context)
            except export_hooks.HookError as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
    return execute


class PatchArchiveOperator(Operator):
    bl_label = "Patch Archive"
    bl_idname = "helldiver2.archive_export"
    bl_description = "将当前Patch写入当前预览路径，注意同名文件将会被覆盖"

    @_with_game_archive_read_cache
    def execute(self, context):
        global Global_TocManager
        global Global_PatchBasePath
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        independent_plan = None
        independent_physics = None
        independent_patch = None
        if context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            try:
                independent_plan, independent_physics, independent_patch = _prepare_independent_export(context)
            except Exception as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
        New_path = ""

        if bpy.context.scene.Hd2ToolPanelSettings.IsChangeOutPath and bpy.context.scene.Hd2ToolPanelSettings.NewPatchOutPath:
            if bpy.context.scene.Hd2ToolPanelSettings.IsRenamePatch and bpy.context.scene.Hd2ToolPanelSettings.NewPatchName:
                check_name = bpy.context.scene.Hd2ToolPanelSettings.NewPatchName
                if check_name.find(".patch_") == -1:
                    self.report({'ERROR'}, "文件名没有加上.patch_，自行检查")
                    return {'CANCELLED'}
                if check_name.find("9ba626afa44a3aa3.patch_") == -1:
                    self.report({'WARNING'}, "没有重命名为基础资产的patch")
                New_path = os.path.join(bpy.context.scene.Hd2ToolPanelSettings.NewPatchOutPath, check_name)
            else:
                New_path = os.path.join(bpy.context.scene.Hd2ToolPanelSettings.NewPatchOutPath, Global_TocManager.ActivePatch.Name)
            Global_TocManager.PatchActiveArchive(path=New_path, prepared_patch=independent_patch)
        else:
            if bpy.context.scene.Hd2ToolPanelSettings.IsRenamePatch and bpy.context.scene.Hd2ToolPanelSettings.NewPatchName:
                check_name = bpy.context.scene.Hd2ToolPanelSettings.NewPatchName
                if check_name.find(".patch_") == -1:
                    self.report({'ERROR'}, "文件名没有加上.patch_，自行检查")
                    return {'CANCELLED'}
                if check_name.find("9ba626afa44a3aa3.patch_") == -1:
                    self.report({'WARNING'}, "没有重命名为基础资产的patch")
                New_path = Global_TocManager.RenameActivePatch(NewPath = bpy.context.scene.Hd2ToolPanelSettings.NewPatchName)
                Global_TocManager.PatchActiveArchive(path=New_path, prepared_patch=independent_patch)
            else:
                Global_TocManager.PatchActiveArchive(prepared_patch=independent_patch)

        manifest_path = _write_independent_manifest(
            context,
            Global_PatchBasePath,
            independent_plan,
            independent_physics,
            emit_authoring_json=False,
        )
        _remember_exported_physics_patch(context, independent_plan, Global_PatchBasePath)
        manifest_notice = f"；独立清单：{manifest_path}" if manifest_path is not None else ""
        self.report({'INFO'}, f"写入patch完成,文件保存在{Global_PatchBasePath}{manifest_notice}")
        _report_independent_external_materials(self, independent_plan)
        bpy.context.scene.Hd2ToolPanelSettings.IsZipPatch = False
        return{'FINISHED'}

class PatchArchiveTestOperator(Operator):
    bl_label = "Test Patch Archive"
    bl_idname = "helldiver2.test_archive_export"
    bl_description = (
        "检索 data 目录最大 Patch 序号并 +1 写入；同名骨架/物理运行时文件直接覆盖，"
        "删除测试 Patch 建议配合管理器使用"
    )

    @_with_game_archive_read_cache
    def execute(self, context):
        global Global_gamepath
        global Global_TocManager
        global Global_PatchBasePath
        independent_plan = None
        independent_physics = None
        independent_patch = None
        if context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            try:
                independent_plan, independent_physics, independent_patch = _prepare_independent_export(context)
            except Exception as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}

        prefix = (Global_TocManager.ActiveArchive.Name + ".patch_" if independent_plan is not None
                  else "9ba626afa44a3aa3.patch_")

        search_path = Global_gamepath

        if not os.path.exists(search_path):
            highest_num = -1
        else:
            all_files = os.listdir(search_path)
            existing_numbers = []

            for f in all_files:
                if f.startswith(prefix):
                    suffix = f.split(prefix)[-1]
                    import re
                    match = re.search(r'\d+', suffix)
                    if match:
                        num = int(match.group())
                        existing_numbers.append(num)
                else:
                    pass

            if existing_numbers:
                highest_num = max(existing_numbers)
            else:
                highest_num = -1

        file_name = f"{prefix}{highest_num + 1}"

        New_path = os.path.join(Global_gamepath, file_name)

        if os.path.exists(New_path):
            self.report({'ERROR'}, f"文件 {New_path} 已存在,为避免覆盖，停止操作")
            return {'CANCELLED'}

        if independent_plan is not None and context.scene.Hd2ToolPanelSettings.IndependentIncludePhysics:
            old_output = Global_PatchBasePath
            old_manifest = context.scene.get("HD2IR_LastExportManifest")
            try:
                runtime_manifest, isolation_manifest = _independent_runtime_companions(independent_plan, independent_physics)
                runtime_files = test_deployment.runtime_payloads(independent_physics, runtime_manifest, isolation_manifest)
                def committed(patch_path, runtime_directory):
                    _write_independent_manifest(context, patch_path, independent_plan, independent_physics,
                        emit_authoring_json=False, runtime_directory=runtime_directory)
                receipt = test_deployment.deploy(Global_gamepath, file_name,
                    lambda target: Global_TocManager.PatchActiveArchive(path=str(target), prepared_patch=independent_patch),
                    runtime_files, on_committed=committed)
                Global_PatchBasePath = receipt['patch_path']
                _remember_exported_physics_patch(context, independent_plan, receipt['patch_path'])
                self.report(
                    {'INFO'},
                    f"测试 Mod 已部署：{Global_PatchBasePath}；骨架/物理直接写入 "
                    f"{receipt['runtime_directory']}；覆盖 {receipt['overwritten']} 个同名文件"
                )
                _report_independent_external_materials(self, independent_plan)
                return {'FINISHED'}
            except Exception as error:
                Global_PatchBasePath = old_output
                if old_manifest is None:
                    if "HD2IR_LastExportManifest" in context.scene:
                        del context.scene["HD2IR_LastExportManifest"]
                else:
                    context.scene["HD2IR_LastExportManifest"] = old_manifest
                self.report({'ERROR'}, "测试 Mod 未完成：" + str(error))
                return {'CANCELLED'}
        Global_TocManager.PatchActiveArchive(path=New_path, prepared_patch=independent_patch)
        New_path = Global_PatchBasePath
        _write_independent_manifest(
            context, New_path, independent_plan, independent_physics, emit_authoring_json=False
        )
        _remember_exported_physics_patch(context, independent_plan, New_path)
        self.report({'INFO'}, f"写入测试Patch完成，最新编号: {file_name},写入路径: {New_path}")
        _report_independent_external_materials(self, independent_plan)
        # bpy.context.scene.Hd2ToolPanelSettings.IsZipPatch = False
        return {'FINISHED'}

class ZipPatchArchiveOperator(Operator,ExportHelper):
    bl_label = "Zip Patch Export"
    bl_idname = "helldiver2.archive_zippatch_export"
    bl_description = "将patch导出为zip文件"

    filename_ext = ".zip"

    filter_glob: StringProperty(
        default="*.zip",
        options={"HIDDEN"},

    )
    filepath: StringProperty(
        default="patch.zip",
        subtype="FILE_PATH",
    )


    @classmethod
    def poll(cls, context):
        return Global_TocManager.ActivePatch != None


    @_with_game_archive_read_cache
    def execute(self, context):
        tempdir = tempfile.gettempdir()
        global Global_TocManager
        global Global_PatchBasePath
        independent_plan = None
        independent_physics = None
        independent_patch = None
        if context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            try:
                independent_plan, independent_physics, independent_patch = _prepare_independent_export(context)
            except Exception as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}


        if bpy.context.scene.Hd2ToolPanelSettings.IsRenamePatch and bpy.context.scene.Hd2ToolPanelSettings.NewPatchName:
            check_name = bpy.context.scene.Hd2ToolPanelSettings.NewPatchName
            if check_name.find(".patch_") == -1:
                self.report({'ERROR'}, "文件名没有加上.patch_，自行检查")
                return {'CANCELLED'}
            if check_name.find("9ba626afa44a3aa3.patch_") == -1:
                self.report({'WARNING'}, "没有重命名为基础资产的patch")
            # New_path = Global_TocManager.RenameActivePatch(NewPath = bpy.context.scene.Hd2ToolPanelSettings.NewPatchName)
            New_path = os.path.join(tempdir, check_name)
            Global_TocManager.PatchActiveArchive(path= New_path, prepared_patch=independent_patch)
        else:
            New_path = os.path.join(tempdir, Global_TocManager.ActivePatch.Name)
            Global_TocManager.PatchActiveArchive(path= New_path, prepared_patch=independent_patch)

        New_path = Global_PatchBasePath
        manifest_path = _write_independent_manifest(
            context, New_path, independent_plan, independent_physics, emit_authoring_json=False
        )

        # 打包文件
        zipfileOutPath = self.filepath
        # if
        with zipfile.ZipFile(zipfileOutPath, 'w',zipfile.ZIP_DEFLATED) as zipf:
            zipf.write(New_path , arcname= os.path.basename(New_path))
            zipf.write(New_path + ".gpu_resources",arcname= os.path.basename(New_path) + ".gpu_resources")
            zipf.write(New_path + ".stream",arcname= os.path.basename(New_path) + ".stream")
            if independent_plan is not None:
                physics_pack_path = Path(str(New_path) + ".hd2irpack.zip")
                if physics_pack_path.is_file():
                    zipf.write(physics_pack_path, arcname=physics_pack_path.name)

        _remember_exported_physics_patch(context, independent_plan, self.filepath, member=Path(New_path).name)
        bpy.context.scene.Hd2ToolPanelSettings.IsZipPatch = True
        self.report({'INFO'}, f"patch打包完成,文件保存在{self.filepath}")
        _report_independent_external_materials(self, independent_plan)
        return {'FINISHED'}
    def invoke(self, context, event):
        # self.filepath = ""
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

class ChangeFilepathOperator(Operator, ImportHelper):
    bl_label = "Change Filepath"
    bl_idname = "helldiver2.change_filepath"
    bl_description = "更改游戏data目录文件夹路径"
    #filename_ext = "."
    use_filter_folder = True

    filter_glob: StringProperty(options={'HIDDEN'}, default='')

    def __init__(self):
        global Global_gamepath
        self.filepath = bpy.path.abspath(Global_gamepath)

    def execute(self, context):
        global Global_gamepath
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        filepath = self.filepath
        if not addon_prefs.CustomGamePath: # 自定义游戏文件目录，不检查steamapp目录
            steamapps = "steamapps"
            if steamapps in filepath:
                filepath = f"{filepath.partition(steamapps)[0]}steamapps/common/Helldivers 2/data/ "[:-1]
            else:
                self.report({'ERROR'}, f"无法在此目录下找到steamapps文件夹: {filepath}，如果你单独复制了游戏文件目录，请在设置中启用自定义游戏文件目录选项")
                return{'CANCELLED'}
        Global_gamepath = filepath
        UpdateConfig()
        PrettyPrint(f"Changed Game File Path: {Global_gamepath}")
        return{'FINISHED'}

class AddSwapsID_property(Operator):
    bl_label =  "Add_Swaps_ID"
    bl_idname = "helldiver2.add_swaps_id_prop"
    bl_description = "一键添加转移自定义ID属性(可多选物体), 只有先前存在HD2自定义属性的物体才会被添加"


    SwapsID_amount : IntProperty(
        name="需要添加的转移ID数量",
        description="需要添加的转移ID数量，不推荐过多添加",
        default=1,
        min=1,
        max=200,
    )

    def draw(self, context):
        layout = self.layout; row = layout.row()
        row.prop(self, "SwapsID_amount", icon='COPY_ID')

    @classmethod
    def poll(cls, context):
        active_obj = context.active_object
        if active_obj:
            return active_obj.type == "MESH"
        return False

    def execute(self, context):
        active_obj = context.active_object
        if active_obj == None:
            self.report({'ERROR'}, "请至少选择一个物体")
            return{'CANCELLED'}
        select_objs = context.selected_objects
        add_count = 0

        for obj in select_objs:
            has_swap_id = False
            ori_swap = ""
            if obj.type != "MESH":continue
            try:ObjectID = obj["Z_ObjectID"]
            except:continue

            SwapID_keys_id = [int(key.split("_")[-1]) for key in obj.keys() if key.startswith("Z_SwapID_")]



            try:
                obj["Z_SwapID"]
            except:
                pass
            else:
                if obj["Z_SwapID"] != "":
                    has_swap_id = True
                    ori_swap = obj["Z_SwapID"]

                    del obj["Z_SwapID"]
                else:
                    del obj["Z_SwapID"]
                    obj["Z_SwapID_0"] = ""

            if ObjectID  !=  None:
                if len(SwapID_keys_id) != 0:
                    SwapID_keys_id.sort()
                    new_id = SwapID_keys_id[-1] + 1
                    for i in range(self.SwapsID_amount):
                        obj[f"Z_SwapID_{new_id + i}"] = ""
                else:
                    try:
                        obj["Z_SwapID_0"]
                    except:
                        for i in range(self.SwapsID_amount):
                            obj[f"Z_SwapID_{i}"] = ""
                    else:
                        for i in range(self.SwapsID_amount):
                            obj[f"Z_SwapID_{i + 1}"] = ""
                if has_swap_id:
                    obj["Z_SwapID_0"] = ori_swap

                add_count += 1

        self.report({'INFO'}, f"总共为选择的物体添加{add_count * self.SwapsID_amount}个空交换ID属性")

        return {'FINISHED'}

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self)






#endregion

#region Operators: Entries

class ArchiveEntryOperator(Operator):
    bl_label  = "Archive Entry"
    bl_idname = "helldiver2.archive_entry"

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        return{'FINISHED'}

    def invoke(self, context, event):
        Entry = Global_TocManager.GetEntry(int(self.object_id), int(self.object_typeid))
        if event.ctrl:
            if Entry.IsSelected:
                Global_TocManager.DeselectEntries([Entry])
            else:
                Global_TocManager.SelectEntries([Entry], True)
            return {'FINISHED'}
        if event.shift:
            if Global_TocManager.LastSelected != None:
                LastSelected = Global_TocManager.LastSelected
                StartIndex   = LastSelected.DEV_DrawIndex
                EndIndex     = Entry.DEV_DrawIndex
                Global_TocManager.DeselectAll()
                Global_TocManager.LastSelected = LastSelected
                if StartIndex > EndIndex:
                    Global_TocManager.SelectEntries(Global_TocManager.DrawChain[EndIndex:StartIndex+1], True)
                else:
                    Global_TocManager.SelectEntries(Global_TocManager.DrawChain[StartIndex:EndIndex+1], True)
            else:
                Global_TocManager.SelectEntries([Entry], True)
            return {'FINISHED'}

        Global_TocManager.SelectEntries([Entry])
        return {'FINISHED'}

class MaterialShaderVariableEntryOperator(Operator):
    bl_label = "Shader Variable"
    bl_idname = "helldiver2.material_shader_variable"
    bl_description = "Material Shader Variable"

    object_id: StringProperty()
    variable_index: bpy.props.IntProperty()
    value_index: bpy.props.IntProperty()
    value: bpy.props.FloatProperty(
        name="Variable Value",
        description="Enter a floating point number"
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "value")

    def execute(self, context):
        Entry = Global_TocManager.GetEntry(self.object_id, MaterialID)
        if Entry:
            Entry.LoadedData.ShaderVariables[self.variable_index].values[self.value_index] = self.value
            PrettyPrint(f"Set value to: {self.value} at variable: {self.variable_index} value: {self.value_index} for material ID: {self.object_id}")
        else:
            self.report({'ERROR'}, f"Could not find entry for ID: {self.object_id}")
            return {'CANCELLED'}
        return {'FINISHED'}

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

class MaterialShaderVariableColorEntryOperator(Operator):
    bl_label = "Color Picker"
    bl_idname = "helldiver2.material_shader_variable_color"
    bl_description = "Material Shader Variable Color"

    object_id: StringProperty()
    variable_index: bpy.props.IntProperty()
    color: bpy.props.FloatVectorProperty(
                name=f"Color",
                subtype="COLOR",
                size=3,
                min=0.0,
                max=1.0,
                default=(1.0, 1.0, 1.0)
            )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "color")

    def execute(self, context):
        Entry = Global_TocManager.GetEntry(self.object_id, MaterialID)
        if Entry:
            for idx in range(3):
                Entry.LoadedData.ShaderVariables[self.variable_index].values[idx] = self.color[idx]
            PrettyPrint(f"Set color to: {self.color}for material ID: {self.object_id}")
        else:
            self.report({'ERROR'}, f"Could not find entry for ID: {self.object_id}")
            return {'CANCELLED'}

        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return {'FINISHED'}

    def invoke(self, context, event):
        Entry = Global_TocManager.GetEntry(self.object_id, MaterialID)
        if Entry:
            for idx in range(3):
                self.color[idx] = Entry.LoadedData.ShaderVariables[self.variable_index].values[idx]
        else:
            self.report({'ERROR'}, f"Could not find entry for ID: {self.object_id}")
            return {'CANCELLED'}
        return context.window_manager.invoke_props_dialog(self)

class AddEntryToPatchOperator(Operator):
    bl_label = "Add Entry To Patch"
    bl_idname = "helldiver2.archive_addtopatch"

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        Entries = EntriesFromStrings(self.object_id, self.object_typeid)
        for Entry in Entries:
            Global_TocManager.AddEntryToPatch(Entry.FileID, Entry.TypeID)
        return{'FINISHED'}

class RemoveEntryFromPatchOperator(Operator):
    bl_label = "Remove Entry From Patch"
    bl_idname = "helldiver2.archive_removefrompatch"

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        Entries = EntriesFromStrings(self.object_id, self.object_typeid)
        for Entry in Entries:
            Global_TocManager.RemoveEntryFromPatch(Entry.FileID, Entry.TypeID)
        return{'FINISHED'}

class UndoArchiveEntryModOperator(Operator):
    bl_label = "Remove Modifications"
    bl_idname = "helldiver2.archive_undo_mod"

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        Entries = EntriesFromStrings(self.object_id, self.object_typeid)
        for Entry in Entries:
            if Entry != None:
                Entry.UndoModifiedData()
        return{'FINISHED'}

class DuplicateEntryOperator(Operator):
    bl_label = "Duplicate Entry"
    bl_idname = "helldiver2.archive_duplicate"

    NewFileID : StringProperty(name="NewFileID", default="")
    def draw(self, context):
        layout = self.layout; row = layout.row()
        row.prop(self, "NewFileID", icon='COPY_ID')

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        if self.NewFileID == "":
            # 为空则随机生成一个ID，避免重复
            self.NewFileID = str(r.randint(1, 0xffffffffffffffff))
        Global_TocManager.DuplicateEntry(int(self.object_id), int(self.object_typeid), int(self.NewFileID))
        return{'FINISHED'}

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self)

class DuplicateEntriesOperator(Operator):
    bl_label = "Duplicate Entries"
    bl_idname = "helldiver2.archive_duplicate_entries"
    bl_description = "先选择场景中的多个物体，再选择一个条目来批量复制条目，条目名称会从选中的物体中获取材质名"

    @classmethod
    def poll(cls, context):
        if context.selected_objects != None:
            for obj in context.selected_objects:
                if obj.type != "MESH":
                    return False
            return True
        else:
            return False

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        NewFileID_list = []
        selected_objs = context.selected_objects
        if selected_objs:
            for obj in selected_objs:
                if obj.type == "MESH":
                    if "Z_ObjectID" in obj.keys():
                        if len(obj.material_slots) > 0  and obj["Z_ObjectID"] != None:
                            for slot in obj.material_slots.keys():
                                if slot.isnumeric():
                                    NewFileID_list.append(slot)
                                else:
                                    self.report({"ERROR"}, f"物体{obj.name}的材质槽{slot}不是数字")
                                    return {'CANCELLED'}

                        else:
                            self.report({'WARNING'}, f"物体{obj.name}没有材质槽，已跳过")
                            continue
                    else:
                        self.report({'WARNING'}, f"物体{obj.name}没有Z_ObjectID，已跳过")
                        continue

            New_set = set(NewFileID_list) # 去重
            for NewFileID in New_set:
                Global_TocManager.DuplicateEntry(int(self.object_id), int(self.object_typeid), int(NewFileID))
            self.report({'INFO'}, f"已复制生成{len(New_set)}个条目")

            return {'FINISHED'}
        else:
            self.report({'ERROR'}, "没有选中任何物体")
            return {'CANCELLED'}


class RenamePatchEntryOperator(Operator):
    bl_label = "Rename Entry"
    bl_idname = "helldiver2.archive_entryrename"

    NewFileID : StringProperty(name="NewFileID", default="")
    def draw(self, context):
        layout = self.layout; row = layout.row()
        row.prop(self, "NewFileID", icon='COPY_ID')

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        Entry = Global_TocManager.GetPatchEntry_B(int(self.object_id), int(self.object_typeid))
        if Entry == None:
            raise Exception("Entry does not exist in patch (cannot rename non patch entries)")
        if Entry != None and self.NewFileID != "":
            new_id = int(self.NewFileID)
            other = Global_TocManager.ActivePatch.GetEntry(new_id, Entry.TypeID)
            if other is not None and other is not Entry:
                self.report({'ERROR'}, "目标 ID 已存在，未重命名材质或资源。")
                return {'CANCELLED'}
            old_id = Entry.FileID
            SetEntryFileID(Entry, new_id)
            entries = Global_TocManager.ActivePatch.TocDict.setdefault(Entry.TypeID, {})
            if old_id != new_id and entries.get(old_id) is Entry:
                del entries[old_id]
            entries[new_id] = Entry
        return{'FINISHED'}

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self)

class DumpArchiveObjectOperator(Operator):
    bl_label = "Dump Archive Object"
    bl_idname = "helldiver2.archive_object_dump_export"

    directory: StringProperty(name="Outdir Path",description="dump output dir")
    filter_folder: BoolProperty(default=True,options={"HIDDEN"})

    object_id: StringProperty(options={"HIDDEN"})
    object_typeid: StringProperty(options={"HIDDEN"})
    def execute(self, context):
        Entries = EntriesFromStrings(self.object_id, self.object_typeid)
        for Entry in Entries:
            if Entry != None:
                data = Entry.GetData()
                FileName = str(Entry.FileID)+"."+GetTypeNameFromID(Entry.TypeID)
                with open(self.directory + FileName, 'w+b') as f:
                    f.write(data[0])
                if data[1] != b"":
                    with open(self.directory + FileName+".gpu", 'w+b') as f:
                        f.write(data[1])
                if data[2] != b"":
                    with open(self.directory + FileName+".stream", 'w+b') as f:
                        f.write(data[2])
        return{'FINISHED'}

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

class ImportDumpOperator(Operator, ImportHelper):
    bl_label = "Import Dump"
    bl_idname = "helldiver2.archive_object_dump_import"

    object_id: StringProperty(options={"HIDDEN"})
    object_typeid: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        if PatchesNotLoaded(self):
            return {'CANCELLED'}

        # print(f"object_id:{self.object_id},type_id:{self.object_typeid}")
        Entries = EntriesFromStrings(self.object_id, self.object_typeid)
        for Entry in Entries:
            ImportDump(self, Entry, self.filepath)

        return{'FINISHED'}

def ImportDump(self: Operator, Entry: TocEntry, filepath: str):
    if Entry != None:
        if not Entry.IsLoaded: Entry.Load(False, False)
        path = filepath
        GpuResourchesPath = f"{path}.gpu"
        StreamPath = f"{path}.stream"

        with open(path, 'r+b') as f:
            Entry.TocData = f.read()

        if os.path.isfile(GpuResourchesPath):
            with open(GpuResourchesPath, 'r+b') as f:
                Entry.GpuData = f.read()
        else:
            Entry.GpuData = b""

        if os.path.isfile(StreamPath):
            with open(StreamPath, 'r+b') as f:
                Entry.StreamData = f.read()
        else:
            Entry.StreamData = b""

        Entry.IsModified = True
        if Entry.TypeID == MaterialID:
            was_expanded = getattr(Entry.LoadedData, "DEV_ShowEditor", False)
            Entry.Load(True, False)
            Entry.LoadedData.DEV_ShowEditor = was_expanded
            Entry.MaterialTemplate = material_template_name(Entry.TocData, Entry.GpuData)
            if (Entry.MaterialTemplate is None
                    and not is_embedded_shader_root(Entry.TocData, Entry.GpuData)):
                Entry.MaterialTemplate = Global_MaterialParentIDs.get(GetEntryParentMaterialID(Entry))
        if not Global_TocManager.IsInPatch(Entry):
            Global_TocManager.AddEntryToPatch(Entry.FileID, Entry.TypeID)

        self.report({'INFO'}, f"Imported Raw Dump: {path}")

#endregion

#region Operators: Meshes

class ImportStingrayMeshOperator(Operator):
    bl_label = "Import Archive Mesh"
    bl_idname = "helldiver2.archive_mesh_import"

    object_id: StringProperty()
    def execute(self, context):
        EntriesIDs = IDsFromString(self.object_id)
        Errors = []
        StaticMeshError = []
        StaticMeshFriendlyName = []
        for EntryID in EntriesIDs:
            if len(EntriesIDs) == 1:
                try:
                    Global_TocManager.Load(EntryID, UnitID)
                except AQ_StaticMeshError as error:
                    self.report({'ERROR'}, "网格全部为静态网格，开启导入静态网格后再导入！")
            else:
                try:
                    Global_TocManager.Load(EntryID, UnitID)

                except AQ_StaticMeshError as error: # 单独捕获静态网格错误，其他错误另外归类
                    StaticMeshError.append(EntryID)
                except Exception as error:
                    Errors.append([EntryID, error])

        # 单独报告静态网格警告，其他错误另外报告
        if len(StaticMeshError) > 0:
            for entry_id in StaticMeshError:
                StaticMeshFriendlyName.append(GetFriendlyNameFromID(entry_id, UnitID))
            self.report({'WARNING'}, f"导入的多个网格条目中存在全静态网格，ID名称包括： {StaticMeshFriendlyName} 无法导入，请开启导入静态网格后再导入")

        if len(Errors) > 0:
            PrettyPrint("\nThese errors occurred while attempting to load meshes...", "error")
            idx = 0
            for error in Errors:
                PrettyPrint(f"  Error {idx}: for mesh {error[0]}", "error")
                PrettyPrint(f"    {error[1]}\n", "error")
                idx += 1
            raise Exception("One or more meshes failed to load")
        return{'FINISHED'}

INDEPENDENT_PROJECT_ID_PROP = "HD2IR_ProjectId"
INDEPENDENT_SAVED_PLAN_PROP = "HD2IR_LastSavedPackagePlan"
INDEPENDENT_PHYSICS_REVISION_PROP = "HD2IR_LastSavedPhysicsRevision"
INDEPENDENT_SAVED_CONTEXTS_PROP = saved_contexts.SCENE_PROPERTY

from .hd2_system.armor_cleanup import (
    retained_cleanup_rows,
    build_cleanup_plan, make_point_unit, validate_point_unit,
)
from .hd2_system import legacy_armor_cleanup


def _independent_project_id(scene):
    project_id = str(scene.get(INDEPENDENT_PROJECT_ID_PROP, "") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", project_id):
        project_id = uuid.uuid4().hex
        scene[INDEPENDENT_PROJECT_ID_PROP] = project_id
    return project_id


INDEPENDENT_MATERIAL_PACK_PROP = "HD2SDK_IndependentMaterialPack"


@bpy.app.handlers.persistent
def _forget_material_output_bindings(_dummy=None):
    """Remove obsolete output-location caches, never open/delete their files.

    Material exports are standalone snapshots of the current authoring Patch.
    A previous export path is not a source archive or proof of installed data.
    """
    for scene in getattr(bpy.data, "scenes", ()):
        if INDEPENDENT_MATERIAL_PACK_PROP in scene:
            del scene[INDEPENDENT_MATERIAL_PACK_PROP]
        settings = getattr(scene, "Hd2ToolPanelSettings", None)
        if settings is not None and "IndependentMaterialSummary" in settings:
            del settings["IndependentMaterialSummary"]
        raw = scene.get("HD2IR_LastExportManifest", "")
        if raw:
            try:
                manifest = json.loads(raw)
                if isinstance(manifest, dict):
                    manifest.pop("material_pack", None)
                    manifest.pop("missing_optional_material_pack", None)
                    scene["HD2IR_LastExportManifest"] = json.dumps(manifest, ensure_ascii=False)
            except (ValueError, TypeError):
                # Other diagnostic metadata is not an export prerequisite.
                pass
    Global_TocManager._shared_material_cache = None


def _shared_material_entry(manager, file_id, type_id):
    # Compatibility hook for TocManager; never resolve an authoring resource
    # from a historical material-output path. Load source patches explicitly.
    return None


def _resource_subset_patch(patch, entries):
    result = copy.copy(patch)
    result.TocEntries = [copy.copy(entry) for entry in entries]
    result.TocDict = {}
    for entry in result.TocEntries:
        result.TocDict.setdefault(entry.TypeID, {})[entry.FileID] = entry
    result.TocTypes = []
    result.UpdateTypes()
    return result


def _independent_model_export_patch(context, patch, *, plan=None, omitted_resources=None):
    if patch is None:
        raise shared_materials.MaterialPackagingError("没有活动 Patch")
    current = shared_materials.index_entries(patch.TocEntries)
    removed = {key:entry for key, entry in current.items() if key[1] in shared_materials.RESOURCE_TYPES}
    # Material saving is optional for both BODY and HELMET. This is a model-only
    # operation: leave all authoring resources intact and export their Unit
    # references even when external material delivery is handled separately.
    # Model isolation never changes material/texture identity, and does not
    # consult the location or contents of any earlier material export.
    plan = plan if plan is not None else _saved_independent_plan_for_export(context)
    scoped, omitted = independent_resources.scope_model_entries(
        plan, [entry for key, entry in current.items() if key not in removed])
    if omitted_resources is not None:
        omitted_resources.extend(omitted)
    isolated = independent_resources.isolate_model_entries(
        plan, scoped,
        Global_TocManager.GetEntryFromGameArchive,
    )
    return _resource_subset_patch(patch, isolated)


def _independent_external_materials(context, *, plan=None):
    scoped, _omitted = independent_resources.scope_model_entries(
        plan if plan is not None else _saved_independent_plan_for_export(context),
        Global_TocManager.ActivePatch.TocEntries)
    return shared_materials.external_model_material_ids(
        scoped,
        Global_TocManager.GetEntryFromGameArchive,
    )


def _report_independent_external_materials(operator, plan):
    if plan and plan.get('omitted_model_resources'):
        rows = plan['omitted_model_resources']
        operator.report({'WARNING'}, f'本次仅导出已保存计划；{len(rows)} 个旧模型/无关骨骼表未输出，原制作 Patch 中保留。详见日志')
        PrettyPrint('本次未输出的制作资源：' + json.dumps(rows, ensure_ascii=False), 'warning')
    if plan and plan.get("external_material_ids"):
        ids = plan["external_material_ids"]
        summary = "、".join(ids[:4]) + ("…" if len(ids) > 4 else "")
        operator.report({'INFO'},
            f"模型已保存；{len(ids)} 个外部材质引用保留原 ID（{summary}），请配套原材质包")
    elif plan and plan.get("unlinked_authoring_resources"):
        operator.report({'INFO'}, "模型已保存；原资源仍保留在制作 Patch，请另行配套材质包")
    elif plan and plan.get("authoring_material_resources"):
        operator.report({'INFO'}, "模型已保存；制作 Patch 中的材质修改仍保留，请按需另行更新配套材质")


def _independent_unlinked_authoring_resources(context):
    return _independent_authoring_material_resources()


def _independent_authoring_material_resources():
    return [{"id":f"{file_id:016x}", "type":f"{kind:016x}"}
            for file_id,kind in sorted(shared_materials.index_entries(Global_TocManager.ActivePatch.TocEntries))
            if kind in shared_materials.RESOURCE_TYPES]


class IndependentMaterialPackSaveOperator(Operator, ExportHelper):
    bl_idname = "helldiver2.independent_material_pack_save"
    bl_label = "独立保存材质包"
    bl_description = "把当前制作 Patch 的材质和贴图另存 9ba 包；不记录或关联输出路径，材质 ID 和引用保持原样"
    filename_ext = ""
    filter_glob: StringProperty(default="*.patch_*", options={"HIDDEN"})
    filepath: StringProperty(subtype="FILE_PATH", default="", options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return Global_TocManager.ActivePatch is not None

    def invoke(self, context, _event):
        settings = context.scene.Hd2ToolPanelSettings
        if settings.IsChangeOutPath and settings.NewPatchOutPath:
            self.filepath = str(Path(bpy.path.abspath(settings.NewPatchOutPath)) / (BaseArchiveHexID+".patch_2"))
            return self.execute(context)
        directory = Path(bpy.data.filepath).parent if bpy.data.filepath else Path(tempfile.gettempdir())
        self.filepath = str(shared_materials.next_pack_path(directory))
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        global Global_PatchBasePath
        original_output = Global_PatchBasePath
        try:
            patch = Global_TocManager.ActivePatch
            if patch is None:
                raise shared_materials.MaterialPackagingError("没有活动 Patch")
            if not self.filepath:
                raise shared_materials.MaterialPackagingError("请选择材质包输出目录")
            _forget_material_output_bindings()
            project_id = _independent_project_id(context.scene)
            external_refs = set()
            entries = shared_materials.collect_material_entries(
                patch.TocEntries, (), external_refs=external_refs)
            # Include native material dependencies of already saved Units, so
            # a changed texture is redirected through a private material too.
            indexed_materials = shared_materials.index_entries(entries)
            for unit in patch.TocEntries:
                if unit.TypeID != UnitID:
                    continue
                for material_id in shared_materials.unit_material_ids(unit.TocData):
                    if (material_id,MaterialID) in indexed_materials:
                        continue
                    material = Global_TocManager.GetEntryFromGameArchive(material_id,MaterialID)
                    if material is not None:
                        indexed_materials[(material_id,MaterialID)] = material
            entries = list(indexed_materials.values())
            # Author owns material identities. Model Unit isolation is separate:
            # preserve every material/texture FileID and texture reference byte.
            # Do not merge any previous output: it may have been moved,
            # replaced or belong to another separately supplied material pack.
            aliases = []
            external_refs = set(shared_materials.external_texture_ids(entries))
            directory = Path(bpy.path.abspath(self.filepath)).absolute().parent
            path = shared_materials.next_pack_path(directory, (p.Name for p in Global_TocManager.Patches))
            def writer(target, rows):
                _resource_subset_patch(patch, rows).ToFile(path=str(target))
            manifest = shared_materials.write_pack(
                path, entries, project_id, writer, external_refs=external_refs, resource_aliases=aliases,
                emit_manifest=False)
            message = "材质包已保存：" + str(path) + "；材质/贴图 ID 与引用保持原样，不随模型重编号"
            if external_refs:
                message += f"；保留 {len(external_refs)} 项包外贴图引用，仍需原游戏/原依赖"
            self.report({'INFO'}, message)
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, "材质包未保存：" + str(error))
            return {'CANCELLED'}
        finally:
            Global_PatchBasePath = original_output


def _validate_independent_patch_archive_binding():
    archive = Global_TocManager.ActiveArchive
    patch = Global_TocManager.ActivePatch
    if archive is None:
        raise IndependentPackagingError("没有激活的基础 Archive")
    if patch is None:
        raise IndependentPackagingError("没有激活的 Patch，请先为当前 Archive 新建 Patch")
    match = re.fullmatch(r"(.+)\.patch_\d+", str(patch.Name), re.IGNORECASE)
    if match is None:
        raise IndependentPackagingError(
            "独立封包无法识别当前 Patch 的源 Archive，请为当前 Archive 单独新建 Patch"
        )
    patch_archive = match.group(1)
    archive_name = str(archive.Name)
    if patch_archive.casefold() != archive_name.casefold():
        raise IndependentPackagingError(
            f"当前 Patch 属于 {patch_archive}，当前基础 Archive 是 {archive_name}；"
            "请为头和身体分别新建 Patch"
        )


def _independent_target_mesh_layouts(plan):
    """Resolve each target Unit's actual LOD0 mesh/BoneInfo slots read-only."""

    layouts = {}
    for job in build_save_jobs(plan):
        unit_id = str(int(job.native_unit_id))
        if unit_id in layouts:
            continue
        entry = Global_TocManager.GetEntryFromGameArchive(int(unit_id), UnitID)
        if entry is None:
            raise IndependentPackagingError(
                f"无法从基础游戏读取目标 Unit {unit_id}"
            )
        if not entry.IsLoaded:
            entry.Load(True, False, True)
        candidates = [
            mesh
            for mesh in entry.LoadedData.RawMeshes
            if int(mesh.LodIndex) == 0
        ]
        if len(candidates) != 1:
            raise IndependentPackagingError(
                f"目标 Unit {unit_id} 的 LOD0 网格数量为 {len(candidates)}，"
                "无法安全自动指定写入槽位"
            )
        mesh = candidates[0]
        mesh_index = int(mesh.MeshInfoIndex)
        bone_index = int(mesh.DEV_BoneInfoIndex)
        if bone_index < 0 or bone_index >= len(entry.LoadedData.BoneInfoArray):
            raise IndependentPackagingError(
                f"目标 Unit {unit_id} 的 LOD0 BoneInfo 槽位无效：{bone_index}"
            )
        mesh_info = entry.LoadedData.MeshInfoArray[mesh_index]
        transform_index = int(mesh_info.TransformIndex)
        if (
            transform_index < 0
            or transform_index >= len(entry.LoadedData.TransformInfo.TransformMatrices)
        ):
            raise IndependentPackagingError(
                f"目标 Unit {unit_id} 的 LOD0 网格根节点无效：{transform_index}"
            )
        layouts[unit_id] = {
            "native_helpers": {
                int(helper.MeshInfoIndex): deepcopy(helper)
                for helper in entry.LoadedData.RawMeshes
                if helper.CanPreserveNativeStream()
            },
            "mesh_index": mesh_index,
            "bone_index": bone_index,
            "mesh_transform": entry.LoadedData.TransformInfo.TransformMatrices[
                transform_index
            ].ToBlenderMatrix().copy(),
        }
    return layouts


def _independent_mesh_armature(obj):
    for modifier in obj.modifiers:
        if modifier.type == 'ARMATURE' and modifier.object is not None:
            return modifier.object
    if obj.parent is not None and obj.parent.type == 'ARMATURE':
        return obj.parent
    return None


def _independent_source_to_unit_matrix(obj):
    armature = _independent_mesh_armature(obj)
    if armature is None:
        return obj.matrix_world.copy(), None
    return armature.matrix_world.inverted_safe() @ obj.matrix_world, armature


def _independent_object_unit_bounds(obj):
    source_to_unit, _ = _independent_source_to_unit_matrix(obj)
    points = [source_to_unit @ point for point in morph_blender.default_positions(obj)]
    return (
        tuple(min(point[axis] for point in points) for axis in range(3)),
        tuple(max(point[axis] for point in points) for axis in range(3)),
    )


def _make_independent_save_copy(obj, target_mesh_transform=None, *, morph_smoothing=None):
    """Bake a semantic mesh into the target Unit mesh-node coordinate space."""

    morph_blender.require_export_enabled((obj,), bpy.context.scene)
    save_obj = obj.copy()
    save_obj.data = obj.data.copy()
    collections = tuple(obj.users_collection)
    target_collection = collections[0] if collections else bpy.context.scene.collection
    target_collection.objects.link(save_obj)
    save_obj.name = obj.name + "__HD2IR_SAVE"

    source_to_unit, armature = _independent_source_to_unit_matrix(obj)
    if armature is not None:
        # mmd_tools uses these as per-vertex metadata, not skin influences.
        # Remove only known helper groups and only on the disposable copy;
        # unknown weighted names must still fail instead of hiding rig errors.
        for name in ("mmd_edge_scale", "mmd_vertex_order"):
            group = save_obj.vertex_groups.get(name)
            if group is not None and armature.data.bones.get(name) is None:
                save_obj.vertex_groups.remove(group)
    target_mesh_transform = (
        target_mesh_transform.copy()
        if target_mesh_transform is not None
        else mathutils.Matrix.Identity(4)
    )
    relative = target_mesh_transform.inverted_safe() @ source_to_unit
    target_world = target_mesh_transform.copy()
    if armature is not None:
        target_world = armature.matrix_world @ target_world

    # The legacy AQ serializer reads mesh-local coordinates but derives bind
    # matrices from the armature.  Semantic meshes commonly retain PMX/import
    # rotation, scale, and translation, while each target Unit may also place
    # LOD0 below a translated mesh node.  Vertices must therefore be converted
    # from authoring-object space through armature/Unit space into that target
    # mesh-node's local space.  Work on a disposable copy so the .blend remains
    # entirely semantic and reversible.
    try:
        if morph_smoothing is None and obj.data.shape_keys:
            morph_smoothing = bool(AQ_PublicClass.get_addon_prefs().SaveUseAutoSmooth)
        if morph_smoothing is not None:
            if morph_smoothing:
                _enable_full_mesh_smoothing(save_obj.data)
            save_obj['HD2SDK_MorphSmoothingPrepared'] = bool(morph_smoothing)
        save_obj.data.transform(relative, shape_keys=True)
        morph_blender.prepare_export_copy(obj, save_obj)
        if obj.data.shape_keys:
            # Shape masks have already been multiplied into the deltas. A
            # non-bone mask must never compete with skin weights in PrepareMesh.
            masks = {key.vertex_group for key in obj.data.shape_keys.key_blocks if key.vertex_group}
            for name in masks:
                group = save_obj.vertex_groups.get(name)
                if group is not None and (armature is None or armature.data.bones.get(name) is None):
                    save_obj.vertex_groups.remove(group)
    except BaseException:
        _remove_independent_save_copy(save_obj)
        raise
    save_obj.matrix_world = target_world
    save_obj["HD2SDK_IndependentExportBonesOnly"] = True
    return save_obj


def _remove_independent_save_copy(save_obj):
    if save_obj is None:
        return
    mesh_data = save_obj.data
    if mesh_data.shape_keys is not None:
        # Also clean a copy that failed validation before morph extraction.
        morph_blender._clear_temporary_shape_keys(save_obj)
    bpy.data.objects.remove(save_obj, do_unlink=True)
    if mesh_data.users == 0:
        bpy.data.meshes.remove(mesh_data)


def _make_independent_composite_copy(obj, base_obj, target_mesh_transform=None, *, morph_smoothing=None):
    """Join only disposable copies; a free choice always includes its slot base."""
    if morph_smoothing is None and any(source and source.data.shape_keys for source in (obj, base_obj)):
        morph_smoothing = bool(AQ_PublicClass.get_addon_prefs().SaveUseAutoSmooth)
    if base_obj is None:
        return _make_independent_save_copy(obj, target_mesh_transform, morph_smoothing=morph_smoothing)
    if _independent_mesh_armature(obj) != _independent_mesh_armature(base_obj):
        raise IndependentPackagingError("同部位基础网格与自由差分必须使用同一骨架")
    for source in (obj, base_obj):
        if any(modifier.type != 'ARMATURE' for modifier in source.modifiers):
            raise IndependentPackagingError(
                f"{source.name} 仍有非骨架修改器，请手动应用或移除后再合并自由差分；源网格未修改")
    copies, meshes = [], []
    try:
        for source in (obj, base_obj):
            duplicate = _make_independent_save_copy(source, target_mesh_transform, morph_smoothing=morph_smoothing)
            copies.append(duplicate)
            meshes.append(duplicate.data)
            # Do not depend on the authoring collection's visibility/selection.
            for collection in tuple(duplicate.users_collection):
                collection.objects.unlink(duplicate)
            bpy.context.scene.collection.objects.link(duplicate)
            duplicate.hide_viewport = False
            duplicate.hide_select = False
            duplicate.hide_set(False)
        morph_blender.merge_metadata(copies)
        with bpy.context.temp_override(object=copies[0], active_object=copies[0],
                selected_objects=copies, selected_editable_objects=copies):
            result = bpy.ops.object.join()
        if 'FINISHED' not in result:
            raise IndependentPackagingError("自由差分与基础网格的临时合并失败")
        copies[0].select_set(False)
        return copies[0]
    except BaseException:
        for duplicate in copies:
            try:
                if duplicate.name in bpy.data.objects:
                    bpy.data.objects.remove(duplicate, do_unlink=True)
            except ReferenceError:
                pass
        raise
    finally:
        for mesh in meshes:
            try:
                if mesh.users == 0:
                    bpy.data.meshes.remove(mesh)
            except ReferenceError:
                pass


def _independent_composite_unit_bounds(obj, base_obj):
    bounds = [_independent_object_unit_bounds(source)
              for source in (obj, base_obj) if source is not None]
    return (tuple(min(row[0][axis] for row in bounds) for axis in range(3)),
            tuple(max(row[1][axis] for row in bounds) for axis in range(3)))


def _validate_independent_saved_unit(job, target_layout=None, expected_unit_bounds=None):
    """Validate the saved stream and keep original authoring object names in errors."""
    try:
        _validate_independent_saved_unit_data(job, target_layout, expected_unit_bounds)
    except Exception as error:
        raise IndependentPackagingError(format_save_job_error(job, error)) from error


def _validate_independent_saved_unit_data(job, target_layout=None, expected_unit_bounds=None):
    """Reject invalid palettes/weights/coordinates; indices refer to the exported mesh."""

    published_id = job.published_unit_id or job.native_unit_id
    entry = Global_TocManager.ActivePatch.GetEntry(int(published_id), UnitID)
    if entry is None or entry.LoadedData is None:
        raise IndependentPackagingError(
            f"保存后找不到目标 Unit {published_id}，无法执行骨骼映射校验"
        )
    unit = entry.LoadedData
    for mesh in unit.RawMeshes:
        lod_index = int(mesh.LodIndex)
        if lod_index < 0 or not mesh.VertexBoneIndices:
            continue
        if lod_index >= len(unit.BoneInfoArray):
            raise IndependentPackagingError(
                f"Unit {published_id} 的网格 {mesh.MeshInfoIndex} 引用了无效 BoneInfo {lod_index}"
            )
        bone_info = unit.BoneInfoArray[lod_index]
        original_helper = (target_layout or {}).get("native_helpers", {}).get(int(mesh.MeshInfoIndex))
        preserved_helper = (
            original_helper is not None and mesh.CanPreserveNativeStream()
            and mesh.DEV_NativeVertexBytes == original_helper.DEV_NativeVertexBytes
            and mesh.Indices == original_helper.Indices
            and mesh.LodIndex == original_helper.LodIndex
            and [(c.Type, c.Format, c.Index, c.Unknown) for c in mesh.DEV_NativeComponents]
                == [(c.Type, c.Format, c.Index, c.Unknown) for c in original_helper.DEV_NativeComponents]
            and [(m.MatID, m.NumIndices) for m in mesh.Materials]
                == [(m.MatID, m.NumIndices) for m in original_helper.Materials]
        )
        face_cursor = 0
        for material_index, material in enumerate(mesh.Materials):
            palette_index = (
                int(material.DEV_BoneInfoOverride)
                if material.DEV_BoneInfoOverride is not None
                else material_index
            )
            if palette_index < 0 or palette_index >= len(bone_info.Remaps):
                raise IndependentPackagingError(
                    f"Unit {published_id} 的 LOD{lod_index} 材质 {material_index} "
                    "没有 BoneInfo remap"
                )
            remap = bone_info.Remaps[palette_index]
            face_count = int(material.NumIndices) // 3
            faces = mesh.Indices[face_cursor:face_cursor + face_count]
            face_cursor += face_count
            vertices = {vertex for face in faces for vertex in face}
            for vertex in sorted(vertices):
                weights = mesh.VertexWeights[vertex]
                if isinstance(weights, (int, float)):
                    weights = [weights]
                indices = mesh.VertexBoneIndices[0][vertex]
                if any(not math.isfinite(float(weight)) or float(weight) < 0 or float(weight) > 1 for weight in weights):
                    raise IndependentPackagingError(
                        f"Unit {published_id} 的 LOD{lod_index} 材质 {material_index} "
                        f"导出顶点 {vertex} 包含非法权重"
                    )
                total_weight = sum(float(weight) for weight in weights)
                if not preserved_helper and abs(total_weight - 1.0) > 2.0e-3:
                    raise IndependentPackagingError(
                        f"Unit {published_id} 的 LOD{lod_index} 材质 {material_index} "
                        f"导出顶点 {vertex} 权重和为 {total_weight:.6f}，必须归一化为 1。"
                        "导出顶点编号可能因拆边、三角化或合并而不同于源网格编号；"
                        "可在 Batch Tool 的额外工具中检查不规范顶点"
                    )
                for influence, weight in enumerate(weights):
                    if float(weight) <= 1.0e-6 and not preserved_helper:
                        continue
                    if int(indices[influence]) < 0 or int(indices[influence]) >= len(remap):
                        raise IndependentPackagingError(
                            f"Unit {published_id} 的 LOD{lod_index} 材质 {material_index} "
                            f"导出顶点 {vertex} 骨索引 {indices[influence]} 超出 remap "
                            f"长度 {len(remap)}"
                        )

    if target_layout is not None and expected_unit_bounds is not None:
        mesh_index = int(target_layout["mesh_index"])
        candidates = [
            mesh for mesh in unit.RawMeshes
            if int(mesh.MeshInfoIndex) == mesh_index and int(mesh.LodIndex) == 0
        ]
        if len(candidates) != 1:
            raise IndependentPackagingError(
                f"Unit {published_id} 保存后找不到唯一目标 LOD0 网格 {mesh_index}"
            )
        target_transform = target_layout["mesh_transform"]
        points = [
            target_transform @ mathutils.Vector(position)
            for position in candidates[0].VertexPositions
        ]
        actual_bounds = (
            tuple(min(point[axis] for point in points) for axis in range(3)),
            tuple(max(point[axis] for point in points) for axis in range(3)),
        )
        error = max(
            abs(float(actual) - float(expected))
            for actual_row, expected_row in zip(actual_bounds, expected_unit_bounds)
            for actual, expected in zip(actual_row, expected_row)
        )
        if error > 1.0e-4:
            raise IndependentPackagingError(
                f"Unit {published_id} 的 LOD0 网格根节点坐标校验失败，"
                f"包围盒最大误差 {error:.6f}"
            )


def _independent_semantic_domain(obj):
    return "HELMET" if str(obj.get("HD2BT_PartSlot", "")) == "Head" else "BODY"


def _selected_independent_domain(context):
    selected = [
        obj
        for obj in context.selected_objects
        if obj.type == "MESH" and "HD2BT_PartSlot" in obj.keys()
    ]
    if not selected:
        raise IndependentPackagingError("请先选择要存储的身体或头盔网格")
    domains = {_independent_semantic_domain(obj) for obj in selected}
    if len(domains) > 1:
        raise IndependentPackagingError("请分别存储头和身体")
    return next(iter(domains))


def _independent_semantic_objects(context, content_domain=None):
    if content_domain is None:
        content_domain = _selected_independent_domain(context)
    if content_domain not in {"BODY", "HELMET"}:
        raise IndependentPackagingError("已保存的身体/头盔存储范围无效")
    return [
        obj
        for obj in context.scene.objects
        if obj.type == "MESH" and "HD2BT_PartSlot" in obj.keys()
        and _independent_semantic_domain(obj) == content_domain
    ]


def _independent_selection_summary(context):
    """Cheap live selection label; never reuse the last saved plan as preview."""
    if context.mode != 'OBJECT':
        return '当前待存储：请先回到物体模式并选择身体或头盔网格'
    try:
        domain = _selected_independent_domain(context)
    except IndependentPackagingError as exc:
        return '当前待存储：' + str(exc)
    label = '头盔' if domain == 'HELMET' else '身体'
    selected = [obj.name for obj in context.selected_objects
                if obj.type == 'MESH' and 'HD2BT_PartSlot' in obj.keys()]
    return f"当前待存储：{label}（按网格选择）；选中 {len(selected)} 项"


def _build_current_independent_plan(context, content_domain=None, *, archive=None):
    settings = context.scene.Hd2ToolPanelSettings
    archive = archive if archive is not None else Global_TocManager.ActiveArchive
    if archive is None:
        raise IndependentPackagingError("没有激活的基础 Archive")
    if ".patch_" in str(archive.Path).lower():
        raise IndependentPackagingError("独立封包模式不能把 Patch 当作源 Archive")
    if content_domain is None:
        content_domain = _selected_independent_domain(context)
    objects = _independent_semantic_objects(context, content_domain)
    if not objects:
        raise IndependentPackagingError("场景中没有通过 Batch Tool 指定部位的网格")
    try:
        morph_blender.require_export_enabled(objects, context.scene)
        for obj in objects:
            morph_blender.validate_source(obj)
    except morph_blender.MorphGeometryError as error:
        raise IndependentPackagingError(str(error)) from error
    missing_from_view_layer = [
        obj.name
        for obj in objects
        if context.view_layer.objects.get(obj.name) is None
    ]
    if missing_from_view_layer:
        raise IndependentPackagingError(
            "以下语义网格不在当前 View Layer：" + "、".join(missing_from_view_layer)
        )
    active_unit_ids = {
        str(entry.FileID)
        for entry in archive.TocEntries
        if entry.TypeID == UnitID
    }
    rows = [(obj.name, obj) for obj in objects]
    plan = build_package_plan(
        settings.IndependentProjectName,
        archive.Name,
        active_unit_ids,
        rows,
        project_id=_independent_project_id(context.scene),
    )
    if plan.get("content_domain") != content_domain:
        raise IndependentPackagingError("身体/头盔存储范围与语义部位不一致")
    from .hd2_system.free_parts import validate_scene_registry
    batch_settings = getattr(context.scene, 'hd2bt_settings', None)
    validate_scene_registry(plan, getattr(batch_settings, 'free_difference_groups', ()))
    # Resolve the active archive to its truthful runtime equipment identity
    # before any Unit is saved. This keeps an outdated game/catalog pair from
    # producing a patch that Blender can write but the in-game group selector
    # cannot safely activate.
    build_runtime_difference_manifest(plan)
    return plan


def _saved_independent_record(context, *, required=True):
    _validate_independent_patch_archive_binding()
    try:
        record = saved_contexts.find(
            context.scene.get(INDEPENDENT_SAVED_CONTEXTS_PROP, ''),
            _independent_project_id(context.scene), Global_TocManager.ActiveArchive.Name,
            Global_TocManager.ActivePatch.Name)
        if record is None:
            # Legacy metadata has no Patch identity. Only accept it when the
            # actual model/rig and serialized Unit revision prove this binding.
            legacy = saved_contexts.find(
                '', _independent_project_id(context.scene), Global_TocManager.ActiveArchive.Name,
                Global_TocManager.ActivePatch.Name,
                raw_legacy_plan=context.scene.get(INDEPENDENT_SAVED_PLAN_PROP, ''),
                raw_legacy_revision=context.scene.get(INDEPENDENT_PHYSICS_REVISION_PROP, ''))
            if legacy and not required:
                # A re-save will establish a new revision below. Old cleanup
                # aliases are inherited only after their actual Unit presence
                # is checked by _cache_saved_independent_plan.
                record = legacy
            elif legacy and legacy.get('physics_revision') is not None:
                armature, _ = _independent_armature_and_weights(context, legacy['plan'])
                if armature and legacy['physics_revision'] == _independent_physics_revision(context, legacy['plan'], armature):
                    record = legacy
    except saved_contexts.ContextError as error:
        raise IndependentPackagingError(str(error)) from error
    if record is None and required:
        raise IndependentPackagingError('当前项目/Archive/Patch 尚无有效保存记录，请先“保存独立部位与差分”')
    return record


def _snapshot_independent_save_state(context):
    keys = (INDEPENDENT_SAVED_PLAN_PROP, INDEPENDENT_PHYSICS_REVISION_PROP,
            INDEPENDENT_SAVED_CONTEXTS_PROP)
    return ({key: context.scene.get(key) for key in keys},
            context.scene.Hd2ToolPanelSettings.IndependentPlanSummary)


def _restore_independent_save_state(context, snapshot):
    values, summary = snapshot
    for key, value in values.items():
        if value is None:
            if key in context.scene:
                del context.scene[key]
        else:
            context.scene[key] = value
    context.scene.Hd2ToolPanelSettings.IndependentPlanSummary = summary


_MORPH_RECIPE_UNSET = object()


def _cache_saved_independent_plan(context, plan, *, morph_recipe=_MORPH_RECIPE_UNSET):
    # Preserve other cleanup rows, but newly authored slots supersede their old
    # point aliases. Stale point resources may remain in the Patch, not exports.
    previous_record = _saved_independent_record(context, required=False)
    if morph_recipe is _MORPH_RECIPE_UNSET:
        morph_recipe = previous_record.get('morph_recipe') if previous_record else None
    previous = previous_record['plan'] if previous_record else {}
    if ("armor_cleanup" not in plan and previous.get("archive_name") == plan.get("archive_name")
            and previous.get("project_id") == plan.get("project_id")
            and previous.get("content_domain") == plan.get("content_domain")):
        rows = retained_cleanup_rows(plan, previous.get("armor_cleanup", []))
        if rows and all(Global_TocManager.ActivePatch.GetEntry(int(row["point_unit_id"]), UnitID)
                        is not None for row in rows):
            plan["armor_cleanup"] = rows
    armature, _weighted = _independent_armature_and_weights(context, plan)
    revision = _independent_physics_revision(context, plan, armature) if armature else None
    serialized_plan = json.dumps(
        plan,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    serialized_revision = json.dumps(revision, sort_keys=True, allow_nan=False)
    try:
        serialized_contexts = saved_contexts.store(
            context.scene.get(INDEPENDENT_SAVED_CONTEXTS_PROP, ''), plan,
            Global_TocManager.ActivePatch.Name, revision,
            morph_recipe=morph_recipe,
            archive_path=bpy.path.abspath(Global_TocManager.ActiveArchive.Path),
            patch_path=bpy.path.abspath(Global_TocManager.ActivePatch.Path),
            archive_unit_ids=[entry.FileID for entry in Global_TocManager.ActiveArchive.TocEntries
                              if entry.TypeID == UnitID])
    except saved_contexts.ContextError as error:
        raise IndependentPackagingError(str(error)) from error
    summary = format_plan_summary(plan)
    context.scene[INDEPENDENT_SAVED_CONTEXTS_PROP] = serialized_contexts
    context.scene[INDEPENDENT_SAVED_PLAN_PROP] = serialized_plan
    context.scene[INDEPENDENT_PHYSICS_REVISION_PROP] = serialized_revision
    context.scene.Hd2ToolPanelSettings.IndependentPlanSummary = summary


def _saved_independent_plan_for_export(context, *, record=None):
    record = record if record is not None else _saved_independent_record(context)
    saved = record['plan']
    content_domain = saved.get("content_domain")
    if content_domain not in {"BODY", "HELMET"}:
        raise IndependentPackagingError("已保存的身体/头盔存储范围无效，请重新保存")
    _validate_independent_patch_archive_binding()
    if str(saved.get('archive_name', '')) != str(Global_TocManager.ActiveArchive.Name):
        saved_label = '头盔' if content_domain == 'HELMET' else '身体'
        raise IndependentPackagingError(
            f'上次保存的是{saved_label}，其 Archive 与当前不同。选择 Hips/Head 只改变待保存范围，'
            '不会重写已经保存的 Patch；请先点击“保存部位/差分”，再导出当前 Patch'
        )
    current = _build_current_independent_plan(context, content_domain)
    authored_saved = {key: value for key, value in saved.items() if key not in {"armor_cleanup", "rig_gender"}}
    if current != authored_saved:
        raise IndependentPackagingError("部位、差分组或活动 Archive 已变化，请重新保存独立部位与差分")
    _validate_independent_morph_revision(context, saved, record.get('morph_recipe'))
    required = {int(job.published_unit_id or job.native_unit_id) for job in build_save_jobs(saved)}
    required.update(int(row["point_unit_id"]) for row in saved.get("armor_cleanup", ()))
    if any(Global_TocManager.ActivePatch.GetEntry(unit_id, UnitID) is None for unit_id in required):
        raise IndependentPackagingError("当前 Patch 缺少已保存的部位或点网格，请重新保存")
    return saved


def _independent_armature_and_weights(context, plan, *, include_unit_weights=False):
    semantic_objects = _independent_semantic_objects(
        context, plan.get("content_domain")
    )
    armatures = set()
    owner_by_object = {}
    for obj in semantic_objects:
        candidates = {
            modifier.object
            for modifier in obj.modifiers
            if modifier.type == 'ARMATURE' and modifier.object is not None
        }
        if obj.parent is not None and obj.parent.type == 'ARMATURE':
            candidates.add(obj.parent)
        if len(candidates) > 1:
            raise PhysicsPackagingError(f"对象 {obj.name} 同时绑定了多个骨架")
        owner = next(iter(candidates), None)
        if owner is not None:
            armatures.add(owner)
            owner_by_object[obj.name] = owner
    if not armatures:
        return (None, {}, {}) if include_unit_weights else (None, {})
    if len(armatures) != 1:
        raise PhysicsPackagingError("独立封包的全部语义部位必须共用一个工作骨架")
    armature = next(iter(armatures))
    weighted = {}
    weighted_by_object = {}
    bone_names = set(armature.data.bones.keys())
    for obj in semantic_objects:
        if owner_by_object.get(obj.name) not in (None, armature):
            raise PhysicsPackagingError(f"对象 {obj.name} 没有使用共享工作骨架")
        positive_group_indices = {
            group.group
            for vertex in obj.data.vertices
            for group in vertex.groups
            if group.weight > 0.0
        }
        names = {
            obj.vertex_groups[index].name
            for index in positive_group_indices
            if index < len(obj.vertex_groups)
            and obj.vertex_groups[index].name in bone_names
        }
        weighted_by_object[obj.name] = names
        if names:
            weighted.setdefault(str(obj.get("HD2BT_PartSlot")), set()).update(names)
    if include_unit_weights:
        return armature, weighted, weighted_bones_by_save_job(plan, weighted_by_object)
    return armature, weighted


def _armature_authoring_project(armature, project_id):
    """Capture authored target geometry; public animation Rest is bundled separately."""

    from .hd2_system.unit_rig_profiles import load_avatar_source
    source_names = {bone["name"] for bone in load_avatar_source()}
    shared_bones = []
    for bone in armature.data.bones:
        matrix = bone.matrix_local
        if bone.parent is not None:
            matrix = bone.parent.matrix_local.inverted() @ matrix
        shared_bones.append({
            "name": bone.name,
            "parent": bone.parent.name if bone.parent is not None else None,
            "is_avatar_source": bone.name in source_names,
            "rest_local": [
                float(matrix[row][column])
                for row in range(3) for column in range(4)
            ],
        })
    return {
        "schema": "HD2PhysBoneAuthoringProject1",
        "project_uuid": str(project_id),
        "fixed_dt": 1.0 / 60.0,
        "shared_bones": shared_bones,
        "chains": [],
        "colliders": [],
        "chain_links": [],
    }


def _load_independent_physbone_project(context, armature):
    settings = context.scene.Hd2ToolPanelSettings
    if not settings.IndependentIncludePhysics:
        return None
    project = getattr(armature.data, "hd2pb_project", None)
    if project is None or int(getattr(project, "schema_version", 0)) <= 0:
        return None
    if len(getattr(project, "chains", ())) == 0 and not len(getattr(project,"pose_drivers",())):
        return None
    try:
        from .utils.addon_bridge import resolve_addon
        addon = resolve_addon("PHYSBONE", context=context, error_type=PhysicsPackagingError)
        adapter = addon.physbone_blender.adapter_v1
        physbone_core = importlib.import_module(f"{addon.__name__}.physbone")
    except (ImportError, AttributeError) as error:
        raise PhysicsPackagingError(
            "检测到 PhysBone 项目，但 HD2PhysBoneTool 插件没有启用或版本过旧"
        ) from error
    if not hasattr(adapter, "project_document_from_object"):
        raise PhysicsPackagingError("HD2PhysBoneTool 缺少独立封包桥接接口，请安装与 SDK 配套的插件版本")
    return (
        adapter.project_document_from_object(armature),
        physbone_core.build_v1,
    )


def _independent_solver_scope(plan):
    return 'shared_body_v2' if plan.get('content_domain') == 'BODY' else 'single_unit'


def _scoped_independent_physbone_project(context, plan, armature, weighted):
    bridge = _load_independent_physbone_project(context, armature)
    if bridge is None:
        return None
    all_weighted = {slot: set(names) for slot, names in weighted.items()}
    other_domain = "HELMET" if plan.get("content_domain") == "BODY" else "BODY"
    bone_names = set(armature.data.bones.keys())
    for obj in _independent_semantic_objects(context, other_domain):
        owners = {m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object is not None}
        if obj.parent is not None and obj.parent.type == 'ARMATURE':
            owners.add(obj.parent)
        # Another character, unbound mesh or ambiguous ownership cannot be
        # used as evidence for excluding a chain from this work armature.
        if owners != {armature}:
            continue
        indices = {g.group for v in obj.data.vertices for g in v.groups if g.weight > 0.0}
        names = {obj.vertex_groups[i].name for i in indices
                 if i < len(obj.vertex_groups) and obj.vertex_groups[i].name in bone_names}
        all_weighted.setdefault(str(obj.get("HD2BT_PartSlot")), set()).update(names)
    return scope_physics_project(plan, bridge[0], weighted, all_weighted,
        solver_scope=_independent_solver_scope(plan)), bridge[1]


def _independent_physics_revision(context, plan, armature, *, patch=None):
    """Fingerprint model inputs and saved Units, excluding editable physics parameters."""
    from array import array
    patch = patch if patch is not None else Global_TocManager.ActivePatch
    source = hashlib.sha256()
    def add(value):
        source.update(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf8'))
        source.update(b'\0')
    add((armature.name, armature.data.name))
    for bone in armature.data.bones:
        add((bone.name, bone.parent.name if bone.parent else None, bool(bone.use_deform),
             bool(bone.get('HD2BT_CustomBone')), [list(row) for row in bone.matrix_local]))
    unsupported = []
    for obj in sorted(_independent_semantic_objects(context, plan['content_domain']), key=lambda obj: obj.name):
        add((obj.name, [list(row) for row in armature.matrix_world.inverted() @ obj.matrix_world],
             [group.name for group in obj.vertex_groups]))
        for collection, field, width, kind in ((obj.data.vertices, 'co', 3, 'f'),
                (obj.data.loops, 'vertex_index', 1, 'i'), (obj.data.polygons, 'loop_total', 1, 'i')):
            values = array(kind, [0]) * (len(collection) * width)
            collection.foreach_get(field, values)
            add((field, len(values))); source.update(values.tobytes())
        for vertex in obj.data.vertices:
            source.update(struct.pack('<I', len(vertex.groups)))
            for group in vertex.groups:
                source.update(struct.pack('<If', group.group, group.weight))
        for modifier in obj.modifiers:
            if modifier.type != 'ARMATURE':
                unsupported.append(f'{obj.name}/{modifier.name} ({modifier.type})')
            else:
                add((modifier.type, modifier.object.name if modifier.object else None,
                     modifier.show_viewport, modifier.show_render, modifier.use_vertex_groups,
                     modifier.use_bone_envelopes, modifier.use_deform_preserve_volume,
                     modifier.vertex_group, modifier.invert_vertex_group, modifier.use_multi_modifier))
    targets = hashlib.sha256()
    for unit_id in all_published_unit_ids(plan):
        entry = patch.GetEntry(unit_id, UnitID)
        if entry is None:
            raise PhysicsPackagingError('已保存目标 Unit 缺失，请重新保存独立部位与差分')
        targets.update(struct.pack('<Q', unit_id))
        for payload in (entry.TocData, entry.GpuData, entry.StreamData):
            targets.update(hashlib.sha256(bytes(payload)).digest())
    result = dict(schema='HD2PhysicsUpdateRevision1', project_id=plan['project_id'],
                archive_name=plan['archive_name'], content_domain=plan['content_domain'],
                source_sha256=source.hexdigest(), units_sha256=targets.hexdigest(),
                unsupported_modifiers=unsupported)
    morph_revision = _independent_morph_revision(context, plan)
    if morph_revision is not None:
        result['morph_source_sha256'] = morph_revision
    return result


def export_independent_physics_update(context, armature, filepath=None):
    """Update the active Patch's saved domain without writing model/material patches.

    The PhysBone export button calls this only in AQSDK independent mode;
    the companion includes spring physics and/or clothing pose resources. A
    missing/new bone must be serialized by the normal model save first; existing
    Unit palette mappings are always read from the actual saved Unit objects.
    """
    settings = context.scene.Hd2ToolPanelSettings
    if not settings.IndependentPackagingMode or not settings.IndependentIncludePhysics:
        raise PhysicsPackagingError('请启用独立封包模式及“自动整合物理与姿态驱动”后导出配套更新包')
    plan = _saved_independent_plan_for_export(context)
    owner, _weighted = _independent_armature_and_weights(context, plan)
    if owner is not armature:
        raise PhysicsPackagingError('当前物理骨架与已保存的身体/头盔不一致')
    previous = _saved_independent_record(context).get('physics_revision')
    if previous is None:
        raise PhysicsPackagingError('旧保存记录没有物理更新校验信息，请先重新“保存独立部位与差分”一次')
    current = _independent_physics_revision(context, plan, armature)
    if previous != current:
        raise PhysicsPackagingError('模型、权重、骨架或已保存 Unit 已变化，请先重新“保存独立部位与差分”，再更新物理配套包')
    if current['unsupported_modifiers']:
        raise PhysicsPackagingError('快速物理更新暂不支持额外网格修改器，请使用常规封包：' + '、'.join(current['unsupported_modifiers']))
    compiled = _compile_independent_physics(context, plan)
    if compiled is None:
        raise PhysicsPackagingError('当前保存范围没有可导出的运行时骨架')
    ids = [int(row['unit_id'], 16) for row in compiled['manifest']['units']]
    difference = build_runtime_difference_manifest(plan, rig_profile_unit_ids=ids)
    isolation = independent_resources.binding_for_plan(plan, ids)
    domain_name = '身体' if plan['content_domain'] == 'BODY' else '头盔'
    summary = dict(content_domain=plan['content_domain'], domain_name=domain_name,
                   units=len(ids), chains=len(compiled['manifest']['chain_consumers']),
                   solver_scope=compiled['manifest'].get('solver_scope', 'single_unit'),
                   physics_files=sum(name.endswith('.hd2phys') for name in compiled['files']),
                   excluded_chains=compiled.get('export_scope', {}).get('excluded_chains', []),
                   default_name=f"{plan['archive_name']}.hd2irpack.zip")
    if filepath is None:
        return summary
    suffix = '.hd2irpack.zip'
    if not str(filepath).lower().endswith(suffix) or len(Path(filepath).name) <= len(suffix):
        raise PhysicsPackagingError('独立模式必须导出 .hd2irpack.zip 配套包，不是单个 .hd2phys')
    _write_independent_physics_archive(str(filepath)[:-len(suffix)], compiled, difference, isolation)
    return summary


def _physics_update_records(context):
    try:
        return saved_contexts.load(context.scene.get(INDEPENDENT_SAVED_CONTEXTS_PROP, ''))
    except saved_contexts.ContextError as error:
        raise PhysicsPackagingError('保存记录损坏：' + str(error)) from error


def list_independent_physics_update_targets(context, armature):
    """Enumerate persisted identities without changing selection or SDK state."""
    project_id = str(context.scene.get(INDEPENDENT_PROJECT_ID_PROP, '')).lower()
    rows = []
    for key, record in _physics_update_records(context).items():
        plan = record['plan']
        if plan['project_id'] != project_id:
            continue
        rows.append(dict(target_id=key, content_domain=plan['content_domain'],
            domain_name=physics_update_io.DOMAIN_NAMES[plan['content_domain']],
            archive_name=plan['archive_name'], patch_name=record['patch_name'],
            patch_path=record.get('export_patch', {}).get('path') or record.get('patch_path', '')))
    return sorted(rows, key=lambda row: (row['content_domain'], row['archive_name'], row['patch_name']))


def _physics_update_archive(record):
    """Use the saved base inventory, or read a legacy base inventory without activation."""
    from types import SimpleNamespace
    name = record['plan']['archive_name']
    ids = record.get('archive_unit_ids')
    if ids is None:
        archive = next((a for a in Global_TocManager.LoadedArchives
                        if a.Name == name and '.patch_' not in a.Path.lower()), None)
        if archive is not None:
            ids = [entry.FileID for entry in archive.TocEntries if entry.TypeID == UnitID]
        else:
            # Slim/bundled and ordinary data layouts share this read-only index API.
            raw = get_package_toc(name)
            if len(raw) < 72:
                raise PhysicsPackagingError(f'旧保存记录缺少基础 Archive 索引，且无法读取 {name}；请确认 SDK 游戏 data 路径，无需重存模型')
            magic, kinds, count = struct.unpack_from('<III', raw)
            start = 72 + kinds * 32
            if magic != 4026531857 or start + count * 80 > len(raw):
                raise PhysicsPackagingError('基础 Archive 索引损坏，无法验证保存目标')
            ids = [uid for offset in range(start, start + count * 80, 80)
                   for uid, kind in [struct.unpack_from('<QQ', raw, offset)] if kind == UnitID]
    return SimpleNamespace(Name=name, Path=name,
                           TocEntries=[SimpleNamespace(FileID=int(uid), TypeID=UnitID) for uid in ids])


def _physics_update_patch(context, record, override=''):
    """Resolve disk locations first; a saved in-memory Patch is a legacy fallback."""
    # Independent model exports prohibit Patch passwords. Never interpret these
    # files using an unrelated active ordinary Patch's current password setting.
    plan = record['plan']
    archive_name, patch_name = plan['archive_name'], record['patch_name']
    loaded = [patch for patch in Global_TocManager.Patches if patch.Name.lower() == patch_name.lower()]
    locator = record.get('export_patch', {})
    candidates = []
    if override:
        path = Path(bpy.path.abspath(override)).resolve()
        member = ''
        if path.suffix.lower() == '.zip':
            try:
                with zipfile.ZipFile(path) as archive:
                    matches = [name for name in archive.namelist()
                               if re.fullmatch(re.escape(archive_name) + r'\.patch_\d+', name, re.IGNORECASE)]
                if len(matches) != 1:
                    raise PhysicsPackagingError('指定模型 ZIP 中必须恰好包含一个对应 Archive 的 Patch')
                member = matches[0]
            except (OSError, zipfile.BadZipFile) as error:
                raise PhysicsPackagingError(f'无法读取指定模型 ZIP：{path}（{error}）') from error
        return physics_update_io.read_patch(path, archive_name, member=member), dict(path=str(path), member=member)
    if locator:
        candidates.append((locator['path'], locator.get('member', '')))
    if record.get('patch_path'):
        candidates.append((record['patch_path'], ''))
    candidates.extend((patch.Path, '') for patch in loaded if patch.Path)
    directories = [getattr(context.scene.Hd2ToolPanelSettings, 'NewPatchOutPath', ''), Global_gamepath]
    if bpy.data.filepath:
        directories.append(str(Path(bpy.data.filepath).parent))
    if record.get('archive_path'):
        directories.append(str(Path(record['archive_path']).parent))
    candidates.extend((str(Path(directory) / patch_name), '') for directory in directories if directory)
    seen = set()
    for path, member in candidates:
        path = str(Path(bpy.path.abspath(path)).resolve())
        key = (os.path.normcase(path), member)
        if key in seen:
            continue
        seen.add(key)
        if Path(path).is_file():
            return physics_update_io.read_patch(path, archive_name, member=member), dict(path=path, member=member)
    if len(loaded) == 1:
        return physics_update_io.copy_patch(loaded[0]), None
    if len(loaded) > 1:
        raise PhysicsPackagingError(f'找到多个同名 Patch：{patch_name}；请指定对应文件的位置')
    raise PhysicsPackagingError(f'找不到已保存 Patch 文件：{patch_name}；保存记录仍在，请在导出窗口指定已有 Patch 或模型 ZIP 的位置，无需重存模型')


def _physics_update_unit_revision_matches(record, patch, digest):
    """Accept exact disk baselines or the narrowly reversible BonesRef isolation."""
    previous = record['physics_revision']['units_sha256']
    if digest == previous or digest == record.get('export_patch', {}).get('units_sha256'):
        return True
    plan = record['plan']
    restored = {}
    # Older records predate disk locators. The writer only changes BonesRef in
    # saved Units; reverse that one known deterministic alias, then require the
    # ENTIRE original payload digest. Never accept topology-only comparisons.
    stock_archive = next((a for a in Global_TocManager.LoadedArchives
        if a.Name == plan['archive_name'] and '.patch_' not in a.Path.lower()), None)
    if stock_archive is None:
        source_path = record.get('archive_path') or os.path.join(Global_gamepath, plan['archive_name'])
        stock_archive = physics_update_io.parse_patch(load_package(source_path), path=source_path)
    for job in build_save_jobs(plan):
        uid = int(job.published_unit_id or job.native_unit_id)
        entry = patch.GetEntry(uid, UnitID)
        stock = stock_archive.GetEntry(int(job.native_unit_id), UnitID)
        if entry is None or stock is None or len(entry.TocData) < 16 or len(stock.TocData) < 16:
            continue
        native_ref = struct.unpack_from('<Q', stock.TocData, 8)[0]
        current_ref = struct.unpack_from('<Q', entry.TocData, 8)[0]
        alias = independent_resources.private_id(plan['project_id'], BoneID, native_ref, plan['archive_name'])
        if current_ref == alias:
            restored[uid] = native_ref
    return bool(restored) and physics_update_io.units_digest(
        patch, all_published_unit_ids(plan), bones_restore=restored) == previous


def _decode_saved_physics_unit(entry):
    """Parse only Toc structures; no global resolver, scene objects or materials."""
    if len(entry.TocData) < 24 or struct.unpack_from('<Q', entry.TocData, 16)[0]:
        raise PhysicsPackagingError(f'已保存 Unit {entry.FileID:016x} 仍依赖复合模型，无法直接更新物理')
    class NoExternalAssets:
        def GetEntry(self, *_args, **_kwargs):
            return None
    unit = StingrayMeshFile()
    unit.NameHash = entry.FileID
    unit.LoadMaterialSlotNames = False
    # On READ, redo_offsets returns after parsing Toc and before GPU/material
    # import. Rig and preview use these tables and the original GPU bytes only.
    unit.Serialize(MemoryStream(entry.TocData), MemoryStream(entry.GpuData), NoExternalAssets(), redo_offsets=True)
    return unit


def export_independent_physics_updates(context, armature, filepath=None, *, content_domain='BOTH',
        body_target='', helmet_target='', body_patch_path='', helmet_patch_path=''):
    """Compile selected saved targets explicitly, then commit their ZIPs as a batch."""
    settings = context.scene.Hd2ToolPanelSettings
    if not settings.IndependentPackagingMode or not settings.IndependentIncludePhysics:
        raise PhysicsPackagingError('请启用独立封包模式及“自动整合物理与姿态驱动”后导出配套更新包')
    project_id = str(context.scene.get(INDEPENDENT_PROJECT_ID_PROP, '')).lower()
    selected = physics_update_io.choose_targets(_physics_update_records(context), project_id,
        content_domain, body_target, helmet_target)
    prepared = []
    for key, record in selected:
        plan = deepcopy(record['plan'])
        domain = plan['content_domain']
        label = physics_update_io.DOMAIN_NAMES[domain]
        try:
            previous = record.get('physics_revision')
            if previous is None:
                raise PhysicsPackagingError('保存记录缺少物理校验信息：请用当前 SDK 首次保存该部位一次')
            archive = _physics_update_archive(record)
            current_plan = _build_current_independent_plan(context, domain, archive=archive)
            authored_saved = {key: value for key, value in plan.items() if key not in {'armor_cleanup', 'rig_gender'}}
            if current_plan != authored_saved:
                raise PhysicsPackagingError('模型保存范围已变化：部位、差分组或项目名称与记录不同，请重新保存该部位/差分')
            owner, _weighted = _independent_armature_and_weights(context, plan)
            if owner is not armature:
                raise PhysicsPackagingError('所选保存记录使用另一副工作骨架，请选择对应物理项目')
            patch, locator = _physics_update_patch(context, record,
                body_patch_path if domain == 'BODY' else helmet_patch_path)
            required = set(all_published_unit_ids(plan))
            required.update(int(row['point_unit_id']) for row in plan.get('armor_cleanup', ()))
            if any(patch.GetEntry(uid, UnitID) is None for uid in required):
                raise PhysicsPackagingError('已保存 Patch 缺少记录中的部位或点网格，请检查是否选错文件')
            revision = _independent_physics_revision(context, plan, armature, patch=patch)
            if (previous['source_sha256'] != revision['source_sha256'] or
                    previous.get('morph_source_sha256') != revision.get('morph_source_sha256')):
                raise PhysicsPackagingError('模型确实已变化：网格、权重、骨架、Rest 或对象名称与保存时不同，请重新保存该部位/差分')
            if revision['unsupported_modifiers']:
                raise PhysicsPackagingError('快速物理更新不支持额外网格修改器：' + '、'.join(revision['unsupported_modifiers']))
            if not _physics_update_unit_revision_matches(record, patch, revision['units_sha256']):
                raise PhysicsPackagingError('已保存 Patch 内容与记录不一致：文件可能被替换或选错；请指定原文件，模型若已重新制作则重新保存该部位')
            if plan.get('rig_gender') and plan['rig_gender'] != _require_publish_rig_gender(context):
                raise PhysicsPackagingError('发布骨架类型已变化，请恢复保存时的男性/女性类型，或重新保存模型')
            compiled = _compile_independent_physics(context, plan, patch=patch,
                morph_recipe=record.get('morph_recipe'))
            if compiled is None:
                raise PhysicsPackagingError('当前保存范围没有可导出的运行时骨架')
            runtime, isolation = _independent_runtime_companions(plan, compiled)
            summary = dict(target_id=key, content_domain=domain, domain_name=label,
                archive_name=plan['archive_name'], patch_name=patch.Name,
                units=len(compiled['manifest']['units']), chains=len(compiled['manifest']['chain_consumers']),
                physics_files=sum(name.endswith('.hd2phys') for name in compiled['files']),
                solver_scope=compiled['manifest'].get('solver_scope', 'single_unit'))
            prepared.append((record, locator, revision, summary, compiled, runtime, isolation))
        except Exception as error:
            raise PhysicsPackagingError(f'{label}：{error}') from error
    summaries = [item[3] for item in prepared]
    result = dict(targets=summaries, units=sum(row['units'] for row in summaries),
        chains=sum(row['chains'] for row in summaries), outputs=[],
        default_name=(summaries[0]['archive_name'] if len(summaries) == 1 else '物理配套更新') + '.hd2irpack.zip')
    if filepath is None:
        return result
    paths = physics_update_io.output_paths(filepath, [row['content_domain'] for row in summaries])
    source_paths = {os.path.normcase(str(Path(item[1]['path']).resolve()))
                    for item in prepared if item[1]}
    if any(os.path.normcase(str(path.resolve())) in source_paths for path in paths):
        raise PhysicsPackagingError('配套包输出不能覆盖正在读取的模型 ZIP / Patch，请另选文件名')
    # Build all persistent metadata before touching outputs. A failed compile or
    # write leaves both previous ZIPs and Scene save records unchanged.
    raw = context.scene.get(INDEPENDENT_SAVED_CONTEXTS_PROP, '')
    writers = []
    for record, locator, revision, summary, compiled, runtime, isolation in prepared:
        if locator:
            raw = saved_contexts.bind_export(raw, record['plan'], record['patch_name'], locator['path'],
                revision['units_sha256'], member=locator.get('member', ''))
        def writer(path, compiled=compiled, runtime=runtime, isolation=isolation):
            _write_independent_physics_archive(str(path)[:-len(physics_update_io.SUFFIX)], compiled, runtime, isolation)
        writers.append(writer)
    result['outputs'] = physics_update_io.commit_batch(paths, writers)
    context.scene[INDEPENDENT_SAVED_CONTEXTS_PROP] = raw
    return result


def _remember_exported_physics_patch(context, plan, path, *, member=''):
    """Bind successful model writes to final bytes; keep the model source baseline."""
    if plan is None:
        return
    patch = physics_update_io.read_patch(path, plan['archive_name'], member=member)
    raw = context.scene.get(INDEPENDENT_SAVED_CONTEXTS_PROP, '')
    key = saved_contexts.identity(plan['project_id'], plan['archive_name'],
                                  Global_TocManager.ActivePatch.Name, plan['content_domain'])
    if key not in saved_contexts.load(raw):
        legacy = _saved_independent_record(context)
        raw = saved_contexts.store(raw, legacy['plan'], Global_TocManager.ActivePatch.Name,
            legacy.get('physics_revision'), archive_path=Global_TocManager.ActiveArchive.Path,
            archive_unit_ids=[entry.FileID for entry in Global_TocManager.ActiveArchive.TocEntries if entry.TypeID == UnitID])
    context.scene[INDEPENDENT_SAVED_CONTEXTS_PROP] = saved_contexts.bind_export(raw, plan,
        Global_TocManager.ActivePatch.Name, str(Path(path).resolve()),
        physics_update_io.units_digest(patch, all_published_unit_ids(plan)), member=member)


def _require_publish_rig_gender(context):
    settings = getattr(context.scene, 'hd2bt_settings', None)
    gender = getattr(settings, 'publish_rig_gender', 'UNSET')
    if gender not in {'MALE', 'FEMALE'}:
        raise IndependentPackagingError('请先在 Batch「导入工作骨架」框选择发布骨架类型（男性/女性）；未设置不能保存 Mod')
    return gender


def _independent_morph_revision(context, plan):
    objects = _independent_semantic_objects(context, plan['content_domain'])
    try:
        morph_blender.require_export_enabled(objects, context.scene)
    except morph_blender.MorphGeometryError as error:
        raise IndependentPackagingError(str(error)) from error
    if not any(obj.data.shape_keys and len(obj.data.shape_keys.key_blocks) > 1 for obj in objects):
        return None
    digest = hashlib.sha256(morph_blender.source_revision(objects).encode('ascii'))
    # Object transforms and non-morph slot bases also affect joined output.
    for obj in sorted(objects, key=lambda item: item.name):
        matrix, _armature = _independent_source_to_unit_matrix(obj)
        data = (obj.name, [list(row) for row in matrix],
                [group.name for group in obj.vertex_groups],
                [tuple(vertex.co) for vertex in obj.data.vertices],
                [[(group.group, group.weight) for group in vertex.groups] for vertex in obj.data.vertices],
                [(list(face.vertices), face.material_index, face.use_smooth) for face in obj.data.polygons],
                [(list(edge.vertices), edge.use_edge_sharp, edge.use_seam) for edge in obj.data.edges],
                [(layer.name, [tuple(item.uv) for item in layer.data]) for layer in obj.data.uv_layers],
                [slot.name for slot in obj.material_slots])
        digest.update(json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf8'))
    return digest.hexdigest()


def _validate_independent_morph_revision(context, plan, recipe):
    current = _independent_morph_revision(context, plan)
    if current != (recipe or {}).get('source_sha256'):
        raise IndependentPackagingError('形态键、默认值或模型输入已变化，请重新“保存独立部位与差分”后导出')
    return current


def _make_independent_morph_recipe(context, plan, layouts):
    revision = _independent_morph_revision(context, plan)
    if revision is None:
        return None
    units = {}
    for job in build_save_jobs(plan):
        unit_id = int(job.published_unit_id or job.native_unit_id)
        unit = Global_TocManager.ActivePatch.GetEntry(unit_id, UnitID).LoadedData
        mappings = {str(unit.DEV_MeshInfoMap[mesh.MeshInfoIndex]): mesh.DEV_MorphData['mapping_sha256']
                    for mesh in unit.RawMeshes if getattr(mesh, 'DEV_MorphData', None)}
        if mappings:
            matrix = layouts[str(int(job.native_unit_id))]['mesh_transform']
            units[f'{unit_id:016x}'] = dict(mesh_transform=[list(row) for row in matrix], meshes=mappings)
    if not units:
        raise IndependentPackagingError('已保存模型缺少形态映射，未生成配套包')
    return dict(schema='HD2MorphRecipe1', source_sha256=revision,
                auto_lods=bool(context.scene.Hd2ToolPanelSettings.AutoLods),
                save_use_auto_smooth=bool(AQ_PublicClass.get_addon_prefs().SaveUseAutoSmooth), units=units)


def _rebuild_independent_morph_capture(context, job, recipe, smoothing):
    """Re-run the exact mesh preparation without loading rigs or changing authorship."""
    from .stingray.unit import PrepareMesh
    selected, active = tuple(context.selected_objects), context.view_layer.objects.active
    existing_objects = {obj.as_pointer() for obj in bpy.data.objects}
    existing_meshes = {mesh.as_pointer() for mesh in bpy.data.meshes}
    try:
        obj = context.scene.objects.get(job.object_name)
        base = context.scene.objects.get(job.base_object_name) if job.base_object_name else None
        if obj is None or (job.base_object_name and base is None):
            raise IndependentPackagingError('形态重建来源对象缺失，请重新保存')
        duplicate = _make_independent_composite_copy(obj, base, mathutils.Matrix(recipe['mesh_transform']),
                                                     morph_smoothing=smoothing)
        for collection in tuple(duplicate.users_collection):
            collection.objects.unlink(duplicate)
        context.scene.collection.objects.link(duplicate)
        duplicate.hide_viewport = False
        duplicate.hide_select = False
        duplicate.hide_set(False)
        prepared = PrepareMesh(duplicate)
        capture = morph_blender.capture_prepared(prepared)
        if capture is None:
            raise IndependentPackagingError('形态重建未找到保存时的通道，请重新保存')
        return capture
    finally:
        # PrepareMesh can fail after duplicating its input. Remove only objects
        # and orphan meshes created in this synchronous preparation call.
        for obj in list(bpy.data.objects):
            if obj.as_pointer() not in existing_objects:
                bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in list(bpy.data.meshes):
            if mesh.as_pointer() not in existing_meshes and mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        for obj in context.selected_objects:
            obj.select_set(False)
        for obj in selected:
            obj.select_set(True)
        context.view_layer.objects.active = active


def _attach_independent_morph(context, plan, patch, compiled, recipe, isolated_read,
                              prepared_patch=None, morph_revision=_MORPH_RECIPE_UNSET):
    if recipe is _MORPH_RECIPE_UNSET:
        record = _saved_independent_record(context, required=False)
        recipe = record.get('morph_recipe') if record else None
    revision = (_validate_independent_morph_revision(context, plan, recipe)
                if morph_revision is _MORPH_RECIPE_UNSET else morph_revision)
    if revision is None:
        return
    # Hash the model bytes actually published: resource isolation may rewrite
    # the BonesRef in the Toc. A disk baseline is already isolated.
    if prepared_patch is not None:
        entries = prepared_patch.TocEntries
    elif isolated_read:
        entries = patch.TocEntries
    else:
        scoped, _omitted = independent_resources.scope_model_entries(plan, patch.TocEntries)
        entries = independent_resources.isolate_model_entries(plan, scoped, Global_TocManager.GetEntryFromGameArchive)
    entries = {int(entry.FileID): entry for entry in entries if entry.TypeID == UnitID}
    jobs = {f'{int(job.published_unit_id or job.native_unit_id):016x}': job for job in build_save_jobs(plan)}
    units = []
    prepared_captures = {}
    for uid, unit_recipe in sorted(recipe['units'].items()):
        if uid not in jobs or int(uid, 16) not in entries:
            raise IndependentPackagingError('形态配套引用了本次计划以外的 Unit，请重新保存')
        job = jobs[uid]
        capture_key = (job.object_name, job.base_object_name,
                       tuple(tuple(row) for row in unit_recipe['mesh_transform']))
        if capture_key not in prepared_captures:
            prepared_captures[capture_key] = _rebuild_independent_morph_capture(
                context, job, unit_recipe, recipe['save_use_auto_smooth'])
        capture = prepared_captures[capture_key]
        if any(capture['mapping_sha256'] != expected for expected in unit_recipe['meshes'].values()):
            raise IndependentPackagingError('形态来源顶点映射与保存时不同，请重新保存独立部位与差分')
        entry = entries[int(uid, 16)]
        unit = _decode_saved_physics_unit(entry)
        captures = {int(index): capture for index in unit_recipe['meshes']}
        units.append((int(uid, 16), unit, bytes(entry.TocData), bytes(entry.StreamData), bytes(entry.GpuData), captures))
    document = morph_packaging.build_document(plan, revision, units)
    name = f"{plan['project_id']}.{plan['archive_name']}{morph_format.SUFFIX}"
    compiled['files'][name] = morph_format.encode(document)
    compiled['manifest']['morph'] = dict(file=name, channels=len(document['channels']), meshes=len(document['meshes']))
    compiled['manifest'].setdefault('runtime_requirements', []).append(morph_format.CAPABILITY)


def _attach_independent_equipment(context, plan, armature, rig_document, compiled):
    """Read the exporting BODY's actual work rig, including unweighted stowage bones."""
    if plan.get('content_domain') != 'BODY':
        return
    data = armature.data
    if not getattr(data, 'hd2bt_equipment_enabled', data.get('hd2bt_equipment_enabled', False)):
        return
    from .utils.addon_bridge import companion_module
    from .hd2_system.ias_pure.equipment_sockets import SUFFIX, validate_frames
    from .hd2_system.physics_compiler import _runtime_stem

    equipment = companion_module('BATCH', 'utils.equipment', context=context,
                                 error_type=IndependentPackagingError)
    try:
        frames = dict(equipment.equipment_changes(armature) or {})
        # Older batch addons only expose the shared socket poses. Keep those
        # rows intact and carry per-weapon corrections on this BODY alone.
        read_offsets = getattr(equipment, 'weapon_offsets', None)
        if read_offsets is not None:
            offsets = read_offsets(armature)
            if not isinstance(offsets, dict):
                raise ValueError('装备自定义收纳偏移格式无效')
            for name, corrections in offsets.items():
                frames[name] = [*frames.get(name, ['native']), corrections]
        if not frames:
            return
        validate_frames(frames)
    except (RuntimeError, ValueError, AttributeError, TypeError) as error:
        raise IndependentPackagingError(f'读取独立装备挂点失败：{error}') from error

    # Sparse armor parts can share one rig. The converter validates coverage for
    # each shape and option after resolving the final private retarget profiles.
    profiles = rig_document['profiles']
    parents = {bone['name'] for profile in profiles for bone in profile['target_bones']
               if 'source_parent_space' in bone['flags']}
    missing = {row[0] for row in frames.values() if row[0] != 'native'} - parents
    if missing:
        raise IndependentPackagingError(
            '身体骨架缺少装备挂点父骨 ' + '、'.join(sorted(missing)) + '，请重新保存独立部位与差分')
    project, stem = _runtime_stem(plan)
    payload = dict(schema='HD2EquipmentSockets1', project_id=project, archive_id=stem.rsplit('.', 1)[1],
                   unit_ids=sorted(p['unit_id'] for p in profiles), sockets=frames)
    compiled['files'][stem + SUFFIX] = json.dumps(
        payload, allow_nan=False, sort_keys=True, separators=(',', ':')).encode('utf8')
    compiled['manifest'].setdefault('runtime_requirements', []).append('equipment-sockets-v1')


def _compile_independent_physics(context, plan, *, patch=None, morph_recipe=_MORPH_RECIPE_UNSET,
                                 prepared_patch=None, morph_revision=_MORPH_RECIPE_UNSET):
    from .hd2_system.unit_rig_profiles import load_avatar_source
    isolated_read = patch is not None
    patch = patch if patch is not None else Global_TocManager.ActivePatch

    plan['rig_gender'] = _require_publish_rig_gender(context)
    armature, weighted, unit_weights = _independent_armature_and_weights(
        context, plan, include_unit_weights=True)
    if armature is None:
        compiled = dict(files={}, manifest=dict(units=[], chain_consumers=[]))
        _attach_independent_morph(context, plan, patch, compiled, morph_recipe, isolated_read,
                                  prepared_patch, morph_revision)
        if not compiled['files']:
            return None
        settings = context.scene.Hd2ToolPanelSettings
        companions = _independent_runtime_companions(plan, compiled)
        author_credit.attach(compiled, plan, test_deployment.runtime_payloads(compiled, *companions),
                             settings.IndependentAuthorName, settings.IndependentAuthorHomepage)
        return compiled
    bridge = _scoped_independent_physbone_project(context, plan, armature, weighted)
    skeleton_project = _armature_authoring_project(
        armature, plan.get("project_id")
    )
    source_names = {
        bone["name"]
        for bone in skeleton_project["shared_bones"]
        if bone["is_avatar_source"]
    }
    custom_by_unit = required_custom_bones_by_unit(
        plan, weighted, source_names, weighted_bones_by_unit=unit_weights
    )
    if bridge is None:
        authoring_project = skeleton_project
        physbone_build = None
        required_by_unit = {
            unit_id: custom_by_unit.get(unit_id, frozenset())
            for unit_id in all_published_unit_ids(plan)
        }
    else:
        authoring_project, physbone_build = bridge
        required_by_unit = required_profile_bones_by_unit(
            plan, authoring_project, weighted, solver_scope=_independent_solver_scope(plan),
            weighted_bones_by_unit=unit_weights
        )
        # Physics and clothing pose add required inputs/targets/colliders;
        # they do not replace ordinary
        # weighted custom bones. Unsimulated hair/cloth still needs FK targets.
        required_by_unit = {
            unit_id: frozenset(required_by_unit.get(unit_id, ())) |
                     frozenset(custom_by_unit.get(unit_id, ()))
            for unit_id in all_published_unit_ids(plan)
        }
    authored_name_by_hash = {}
    for bone in authoring_project["shared_bones"]:
        name = bone["name"]
        try:
            name_hash = int(name)
        except ValueError:
            name_hash = murmur32_hash(name.encode("utf-8"))
        previous = authored_name_by_hash.get(name_hash)
        if previous is not None and previous != name:
            raise UnitRigProfileError(
                f"共享骨架骨名哈希冲突：{previous}、{name}"
            )
        authored_name_by_hash[name_hash] = name

    snapshots = []
    # Diagnostic context only: these labels never enter the serialized Rig.
    job_by_unit = {int(job.published_unit_id or job.native_unit_id): job
                   for job in build_save_jobs(plan)}
    unit_ids = (
        all_published_unit_ids(plan)
        if bridge is not None
        else tuple(sorted(required_by_unit))
    )
    for unit_id in unit_ids:
        entry = patch.GetEntry(unit_id, UnitID)
        if entry is None:
            raise UnitRigProfileError(
                f"Patch 中找不到刚保存的 Unit {unit_id:016x}，请重新执行独立保存"
            )
        if isolated_read:
            entry.LoadedData = _decode_saved_physics_unit(entry)
        elif entry.LoadedData is None:
            # A cold-reopened Patch contains serialized Units but no editor
            # cache. Decode the actual bytes without creating scene objects;
            # the revision and rig snapshot guards still validate the payload.
            try:
                entry.Load(Reload=True, MakeBlendObject=False)
            except Exception as error:
                raise UnitRigProfileError(
                    f"无法读取已保存的 Unit {unit_id:016x}：{error}"
                ) from error
        snapshot = snapshot_from_loaded_unit(
            unit_id,
            entry.LoadedData,
            Global_BoneNames,
            authored_name_by_hash,
        )
        job = job_by_unit.get(unit_id)
        if job is not None:
            part_name = {"Head": "头盔", "Hips": "腰部", "Torso": "躯干",
                         "Torso_Armor": "胸甲", "LeftArm": "左臂", "RightArm": "右臂",
                         "LeftLeg": "左腿", "RightLeg": "右腿"}.get(job.part_slot, job.part_slot)
            snapshot["source_label"] = f"对象“{job.object_name}” / 部位：{part_name}"
        snapshots.append(snapshot)
    rig_document = build_rig_document(
        authoring_project,
        snapshots,
        required_bones_by_unit=required_by_unit,
        runtime_source_bones=load_avatar_source(),
        weighted_bones_by_unit=unit_weights,
        rig_gender=plan['rig_gender'],
    )
    from .hd2_system.clothing_pose import enabled_rules, attach_single_unit_resources, CAPABILITY as POSE_CAPABILITY, CAPABILITY_V2 as POSE_CAPABILITY_V2
    has_pose=bool(enabled_rules(authoring_project))
    if bridge is None or (not authoring_project.get("chains") and not has_pose):
        compiled = compile_rig_pack(plan, rig_document)
    elif plan.get('content_domain') == 'BODY':
        from .hd2_system.shared_physics import compile_shared_physics_pack, CAPABILITY_RUNTIME
        compiled = compile_shared_physics_pack(plan, authoring_project, weighted,
            weighted, rig_document, physbone_build, runtime_capabilities=(CAPABILITY_RUNTIME,POSE_CAPABILITY,POSE_CAPABILITY_V2),
            weighted_bones_by_unit=unit_weights,
            unify_arm_rest=bool(armature.get("HD2IR_UnifyArmRest", False)))
    else:
        compiled = (compile_physics_pack(plan, authoring_project, weighted, rig_document, physbone_build)
                    if authoring_project.get('chains') else compile_rig_pack(plan,rig_document))
        compiled = attach_single_unit_resources(compiled,authoring_project,rig_document)
    compiled["export_scope"] = deepcopy(authoring_project.get("export_scope", {}))
    if plan.get('content_domain') == 'BODY':
        _attach_independent_equipment(context, plan, armature, rig_document, compiled)
        from .hd2_system.preview_transport import compile_preview
        rig_name = compiled['manifest']['rig']['file']
        preview = compile_preview(plan, rig_document,
            {int(p['unit_id'], 16): patch.GetEntry(int(p['unit_id'], 16), UnitID)
             for p in rig_document['profiles']}, rig_name, compiled['files'][rig_name])
        if preview is not None:
            compiled['files'][preview[0]] = preview[1]
            compiled['manifest'].setdefault('runtime_requirements', []).append('preview-transport-v1')
    _attach_independent_morph(context, plan, patch, compiled, morph_recipe, isolated_read,
                              prepared_patch, morph_revision)
    settings = context.scene.Hd2ToolPanelSettings
    companions = _independent_runtime_companions(plan, compiled)
    author_credit.attach(compiled, plan, test_deployment.runtime_payloads(compiled, *companions),
                         settings.IndependentAuthorName, settings.IndependentAuthorHomepage)
    return compiled


def _write_independent_physics_archive(patch_path, compiled, runtime_manifest=None, isolation_manifest=None):
    target = Path(str(patch_path) + ".hd2irpack.zip")
    if compiled is None and runtime_manifest is None and isolation_manifest is None:
        if target.exists():
            target.unlink()
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        prefix=target.name + ".",
        suffix=".tmp",
        dir=str(target.parent),
    )
    os.close(handle)
    try:
        exported_at = time.localtime()[:6]
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            files = {} if compiled is None else compiled["files"]
            for name, data in sorted(files.items()):
                if name.endswith(".hd2physpack.json"):
                    continue  # Compiler diagnostics, not a game runtime input.
                info = zipfile.ZipInfo("HD2IndependentRig/" + name)
                info.date_time = exported_at
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
            for companion in (runtime_manifest, isolation_manifest):
                if companion is None:
                    continue
                info = zipfile.ZipInfo(
                    "HD2IndependentRig/" + companion["file_name"]
                )
                info.date_time = exported_at
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(
                    info, companion["text"].encode("utf-8")
                )
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError('配套 ZIP 回读校验失败')
        os.replace(temporary, target)
        if compiled and compiled.get('author_export_receipt'):
            try:
                author_credit.remember_export(compiled)
            except OSError as error:
                print(f'配套已导出，本机作者记录未能保存：{error}')
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return target


def _prepare_independent_export(context):
    settings = context.scene.Hd2ToolPanelSettings
    author_credit.validate(settings.IndependentAuthorName, settings.IndependentAuthorHomepage)
    record = _saved_independent_record(context)
    plan = _saved_independent_plan_for_export(context, record=record)
    omitted = []
    model_patch = _independent_model_export_patch(context, Global_TocManager.ActivePatch,
                                                 plan=plan, omitted_resources=omitted)
    plan['omitted_model_resources'] = omitted
    plan["external_material_ids"] = [f"{value:016x}" for value in _independent_external_materials(context, plan=plan)]
    materials = _independent_authoring_material_resources()
    plan["unlinked_authoring_resources"] = materials
    plan["authoring_material_resources"] = materials
    recipe = record.get('morph_recipe')
    compiled = _compile_independent_physics(context, plan, morph_recipe=recipe, prepared_patch=model_patch,
                                             morph_revision=(recipe or {}).get('source_sha256'))
    return plan, compiled, model_patch


_INDEPENDENT_RUNTIME_PACK_NOT_PREPARED = object()


def _independent_runtime_companions(plan, compiled_physics):
    profile_units = () if compiled_physics is None else tuple(
        int(row["unit_id"], 16)
        for row in compiled_physics["manifest"].get("units", ())
    )
    return (
        build_runtime_difference_manifest(plan, rig_profile_unit_ids=profile_units),
        independent_resources.binding_for_plan(plan, profile_units),
    )


def _write_independent_manifest(
    context,
    patch_path,
    plan=None,
    compiled_physics=_INDEPENDENT_RUNTIME_PACK_NOT_PREPARED,
    *, emit_authoring_json=True, runtime_directory=None,
):
    if not context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
        return None
    plan = plan or _saved_independent_plan_for_export(context)
    if compiled_physics is _INDEPENDENT_RUNTIME_PACK_NOT_PREPARED:
        compiled_physics = _compile_independent_physics(context, plan)
    runtime_manifest, isolation_manifest = _independent_runtime_companions(plan, compiled_physics)
    if runtime_directory is None:
        physics_path = _write_independent_physics_archive(
            patch_path, compiled_physics, runtime_manifest, isolation_manifest
        )
    else:
        physics_path = None
        for name, payload in test_deployment.runtime_payloads(compiled_physics, runtime_manifest, isolation_manifest).items():
            if (Path(runtime_directory) / name).read_bytes() != payload:
                raise test_deployment.TestDeploymentError("测试运行时文件最终回读不一致：" + name)
    manifest_path = Path(str(patch_path) + ".hd2ir.json")
    manifest = deepcopy(plan["difference_manifest"])
    manifest["external_material_ids"] = (plan['external_material_ids'] if 'external_material_ids' in plan
        else [f"{value:016x}" for value in _independent_external_materials(context, plan=plan)])
    manifest["external_material_policy"] = "PRESERVE_IDS_SUPPLIED_SEPARATELY_NOT_VERIFIED"
    manifest['material_identity_policy'] = 'PRESERVE_AUTHORING_IDS'
    manifest['rig_gender'] = plan.get('rig_gender')
    manifest['omitted_model_resources'] = deepcopy(plan.get('omitted_model_resources', []))
    materials = (plan['authoring_material_resources'] if 'authoring_material_resources' in plan
                 else _independent_authoring_material_resources())
    manifest["unlinked_authoring_resources"] = materials
    manifest["authoring_material_resources"] = materials
    manifest["armor_cleanup"] = deepcopy(plan.get("armor_cleanup", []))
    manifest["runtime_pack"] = physics_path.name if physics_path is not None else None
    if runtime_directory is not None:
        manifest["runtime_directory"] = str(runtime_directory)
        manifest["runtime_files"] = sorted(test_deployment.runtime_payloads(compiled_physics, runtime_manifest, isolation_manifest))
    # 兼容已读取旧字段的配套工具；新代码以 runtime_pack 为准。
    manifest["physics_pack"] = physics_path.name if physics_path is not None else None
    manifest["runtime_difference_manifest"] = (
        runtime_manifest["file_name"] if runtime_manifest is not None else None
    )
    requirements = set(() if compiled_physics is None else
                       compiled_physics['manifest'].get('runtime_requirements', ()))
    if runtime_manifest is not None and runtime_manifest.get('requires_runtime'):
        requirements.add(runtime_manifest['requires_runtime'])
    if requirements:
        manifest['runtime_requirements'] = sorted(requirements)
    if compiled_physics is not None and compiled_physics['manifest'].get('morph'):
        manifest['morph'] = deepcopy(compiled_physics['manifest']['morph'])
    manifest["runtime_isolation_manifest"] = isolation_manifest["file_name"]
    manifest["resource_target_policy"] = independent_resources.POLICY
    context.scene["HD2IR_LastExportManifest"] = json.dumps(manifest, ensure_ascii=False)
    if emit_authoring_json:
        atomic_write_json(manifest_path, manifest)
        return manifest_path
    return None




class IndependentPackagePreflightOperator(Operator):
    bl_label = "预检独立封包"
    bl_idname = "helldiver2.independent_package_preflight"
    bl_description = "按当前选择确定身体或头盔，只分析对应部位、差分与活动Archive，不修改Patch"

    def execute(self, context):
        try:
            plan = _build_current_independent_plan(context)
            independent_resources.binding_for_plan(plan)
            _independent_target_mesh_layouts(plan)
            summary = format_plan_summary(plan)
            context.scene.Hd2ToolPanelSettings.IndependentPlanSummary = summary
            self.report({'INFO'}, "独立封包预检通过：" + summary)
            return {'FINISHED'}
        except (IndependentPackagingError, RuntimeManifestError,
                SDKAdapterError) as error:
            context.scene.Hd2ToolPanelSettings.IndependentPlanSummary = "预检失败：" + str(error)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class IndependentPackageSaveOperator(Operator):
    bl_label = "保存独立部位与差分"
    bl_idname = "helldiver2.independent_package_save"
    bl_description = "选身体只存身体，选头盔只存头盔；身体与头盔不能混选保存"

    @_with_game_archive_read_cache
    def execute(self, context):
        global Global_TocManager
        if not context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            self.report({'ERROR'}, "请先开启独立封包模式")
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            self.report({'ERROR'}, f"请先切换到物体模式；当前模式：{context.mode}")
            return {'CANCELLED'}
        if not Global_TocManager.CheckActivePatch():
            self.report({'ERROR'}, "没有激活的 Patch，请先创建一个 Patch")
            return {'CANCELLED'}

        try:
            _validate_independent_patch_archive_binding()
            domain = _selected_independent_domain(context)
            gender = _require_publish_rig_gender(context)
            plan = _build_current_independent_plan(context, domain)
            plan['rig_gender'] = gender
            independent_resources.binding_for_plan(plan)
            jobs = build_save_jobs(plan)
            target_layouts = _independent_target_mesh_layouts(plan)
            required_physics_bones = {}
            armature, weighted, unit_weights = _independent_armature_and_weights(
                context, plan, include_unit_weights=True)
            bridge = _scoped_independent_physbone_project(context, plan, armature, weighted) if armature else None
            if bridge is not None:
                required_physics_bones = required_profile_bones_by_unit(plan, bridge[0], weighted,
                    solver_scope=_independent_solver_scope(plan), weighted_bones_by_unit=unit_weights)
        except (IndependentPackagingError, RuntimeManifestError,
                SDKAdapterError, PhysicsPackagingError) as error:
            context.scene.Hd2ToolPanelSettings.IndependentPlanSummary = '保存预检失败：' + str(error)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}

        objects = {
            obj.name: obj
            for obj in _independent_semantic_objects(
                context, plan.get("content_domain")
            )
        }
        missing = [name for job in jobs for name in (job.object_name, job.base_object_name)
                   if name and name not in objects]
        if missing:
            self.report({'ERROR'}, "保存计划引用了不存在的对象：" + "、".join(sorted(set(missing))))
            return {'CANCELLED'}

        active_patch = Global_TocManager.ActivePatch
        patch_snapshot = deepcopy(active_patch)
        saved_state_snapshot = _snapshot_independent_save_state(context)
        patch_index = next(
            (index for index, patch in enumerate(Global_TocManager.Patches) if patch is active_patch),
            None,
        )
        selected_snapshot = tuple(context.selected_objects)
        active_object_snapshot = context.view_layer.objects.active
        target_snapshots = {
            name: capture_target_properties(obj)
            for name, obj in objects.items()
        }
        visibility_snapshots = {
            name: (obj.hide_get(), obj.hide_viewport, obj.hide_select)
            for name, obj in objects.items()
        }
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        previous_templates = Global_TocManager._independent_save_templates
        Global_TocManager._independent_save_templates = {}
        try:
            for job in jobs:
                obj = objects[job.object_name]
                save_obj = None
                try:
                    target_layout = target_layouts[str(int(job.native_unit_id))]
                    base_obj = objects.get(job.base_object_name)
                    expected_unit_bounds = _independent_composite_unit_bounds(obj, base_obj)
                    save_obj = _make_independent_composite_copy(
                        obj, base_obj, target_layout["mesh_transform"]
                    )
                    save_obj["HD2SDK_RequiredPhysicsBones"] = json.dumps(sorted(
                        required_physics_bones.get(int(job.published_unit_id or job.native_unit_id), ())))
                    bpy.ops.object.select_all(action='DESELECT')
                    save_obj.hide_select = False
                    save_obj.hide_viewport = False
                    save_obj.hide_set(False)
                    mesh_index = target_layout["mesh_index"]
                    bone_index = target_layout["bone_index"]
                    apply_temporary_target(
                        save_obj,
                        job,
                        mesh_info_index=mesh_index,
                        bone_info_index=bone_index,
                    )
                    context.view_layer.objects.active = save_obj
                    save_obj.select_set(True)
                    result = bpy.ops.helldiver2.archive_mesh_save(object_id=job.native_unit_id)
                    if 'FINISHED' not in result:
                        raise RuntimeError(
                            f"{job.display_name}/{job.part_slot} 保存失败：{job.native_unit_id}"
                        )
                    _validate_independent_saved_unit(
                        job,
                        target_layout=target_layout,
                        expected_unit_bounds=expected_unit_bounds,
                    )
                except Exception as error:
                    # Include authoring names for preparation/old saver errors as well.
                    raise IndependentPackagingError(format_save_job_error(job, error)) from error
                finally:
                    _remove_independent_save_copy(save_obj)
            morph_recipe = _make_independent_morph_recipe(context, plan, target_layouts)
            active_patch.UpdateTypes()
            compiled_physics = _compile_independent_physics(context, plan, morph_recipe=morph_recipe)
            _cache_saved_independent_plan(context, plan, morph_recipe=morph_recipe)
            # 先继承既有清理路由，再复用手动清理；失败由外层整次保存事务回滚。
            if getattr(addon_prefs, 'AutoCleanArmor', False) and plan.get('content_domain') in ('BODY', 'HELMET'):
                cleaned, added = _apply_independent_armor_cleanup(context, plan)
                context.scene.Hd2ToolPanelSettings.IndependentPlanSummary += (
                    f"；自动清理 {cleaned} 个余下甲片（新增 {added}）"
                )
            if compiled_physics is not None:
                context.scene.Hd2ToolPanelSettings.IndependentPlanSummary += (
                    f"；运行时骨架 {len(compiled_physics['manifest']['units'])} 个 Unit / "
                    f"物理 {len(compiled_physics['manifest']['chain_consumers'])} 条链"
                )
                morph = compiled_physics['manifest'].get('morph')
                if morph:
                    context.scene.Hd2ToolPanelSettings.IndependentPlanSummary += (
                        f"；形态 {morph['channels']} 个通道 / {morph['meshes']} 个网格"
                    )
                scope = compiled_physics.get("export_scope", {})
                isolated = set(scope.get("unconsumed_isolated_chains", ()))
                # excluded = set(scope.get("excluded_chains", ())) - isolated
                # if excluded:
                #     context.scene.Hd2ToolPanelSettings.IndependentPlanSummary += (
                #         f"；还有 {len(excluded)} 条物理链属于其他部位不参与本次保存"
                #     )
                if isolated:
                    context.scene.Hd2ToolPanelSettings.IndependentPlanSummary += (
                        f"；{len(isolated)} 条无消费且无外部相互作用的末端链跳过导出"
                    )
        except BaseException as error:
            if patch_index is not None:
                Global_TocManager.Patches[patch_index] = patch_snapshot
            Global_TocManager.ActivePatch = patch_snapshot
            _restore_independent_save_state(context, saved_state_snapshot)
            self.report({'ERROR'}, f"独立封包保存失败，Patch 已回滚：{error}")
            PrettyPrint(traceback.format_exc(), "error")
            return {'CANCELLED'}
        finally:
            Global_TocManager._independent_save_templates = previous_templates
            for name, obj in objects.items():
                restore_target_properties(obj, target_snapshots[name])
                hidden, hidden_viewport, hidden_select = visibility_snapshots[name]
                obj.hide_select = hidden_select
                obj.hide_viewport = hidden_viewport
                obj.hide_set(hidden)
            bpy.ops.object.select_all(action='DESELECT')
            for obj in selected_snapshot:
                if (
                    context.view_layer.objects.get(obj.name) is not None
                    and not obj.hide_get()
                    and not obj.hide_select
                ):
                    obj.select_set(True)
            if (
                active_object_snapshot is not None
                and context.view_layer.objects.get(active_object_snapshot.name) is not None
            ):
                context.view_layer.objects.active = active_object_snapshot

        self.report(
            {'INFO'},
            "独立封包保存完成：" + context.scene.Hd2ToolPanelSettings.IndependentPlanSummary,
        )
        return {'FINISHED'}


def _apply_independent_armor_cleanup(context, plan):
    """共享手动/自动清理；调用方必须在同一事务内回滚 Patch 与保存记录。"""
    manager = Global_TocManager
    patch = manager.ActivePatch
    rows = build_cleanup_plan(
        plan,
        [entry.FileID for entry in manager.ActiveArchive.TocEntries if entry.TypeID == UnitID],
        [entry.FileID for entry in patch.TocEntries if entry.TypeID == UnitID],
    )
    # Prepare and round-trip EVERY alias before touching the Patch.
    prepared = []
    for row in rows:
        alias = int(row["point_unit_id"])
        existing = patch.GetEntry(alias, UnitID)
        if existing is not None:
            continue
        source = manager.ActiveArchive.GetEntry(int(row["native_unit_id"]), UnitID)
        source = deepcopy(source)
        source.Load(True, False, False)
        point = make_point_unit(source.LoadedData)
        order_independent_unit_nodes(point)
        clear_discarded_node_offsets(point, source.TocData)
        toc, gpu = MemoryStream(IOMode="write"), MemoryStream(IOMode="write")
        point.Serialize(toc, gpu, manager)
        entry = deepcopy(source)
        entry.FileID = alias
        entry.SetData(toc.Data, gpu.Data, b"")
        entry.IsLoaded = False
        entry.Load(True, False, False)
        validate_point_unit(entry.LoadedData)
        prepared.append(entry)
    plan["armor_cleanup"] = rows
    build_runtime_difference_manifest(plan)
    if plan.get('resource_target_policy') == independent_resources.POLICY:
        independent_resources.binding_for_plan(plan)
    for entry in prepared:
        patch.AddEntry(entry, ReloadUI=False)
    _cache_saved_independent_plan(context, plan)
    patch.UpdateTypes()
    return len(rows), len(prepared)


class IndependentArmorCleanupOperator(Operator):
    bl_label = "一键清理未存储甲片"
    bl_idname = "helldiver2.independent_armor_cleanup"
    bl_description = "先保存部位/差分；身体清理未保存甲片，头盔保留已保存主部件并清理同装备配件"

    def execute(self, context):
        if not context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            self.report({'ERROR'}, "请先开启独立封包模式")
            return {'CANCELLED'}
        try:
            plan = deepcopy(_saved_independent_plan_for_export(context))
            manager = Global_TocManager
            patch = manager.ActivePatch
            snapshot = deepcopy(patch)
            saved_state_snapshot = _snapshot_independent_save_state(context)
            try:
                count, added = _apply_independent_armor_cleanup(context, plan)
            except BaseException:
                for index, candidate in enumerate(manager.Patches):
                    if candidate is patch:
                        manager.Patches[index] = snapshot
                manager.ActivePatch = snapshot
                _restore_independent_save_state(context, saved_state_snapshot)
                raise
            self.report({'INFO'}, f"已独立清理 {count} 个甲片（新增 {added}）；请重新导出 Patch 和配套运行时包")
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, f"甲片清理未完成：{error}")
            PrettyPrint(traceback.format_exc(), "error")
            return {'CANCELLED'}

def _legacy_cleanup_point_entry(source):
    # Resolve shared geometry from the base game only. The resulting point Unit
    # owns its buffers, leaving the shared composite and other helmets untouched.
    class GameGeometryAssets:
        def GetEntry(self, uid, kind):
            if kind != CompositeUnitID:
                return None
            original = Global_TocManager.GetEntryFromGameArchive(uid, kind)
            if original is None:
                return None
            composite = StingrayCompositeUnit()
            composite.Serialize(MemoryStream(original.TocData), MemoryStream(original.GpuData))
            entry = deepcopy(original)
            entry.LoadedData = composite
            return entry

        def Load(self, *_args):
            pass  # GetEntry already decoded the composite without Blender data.

    unit = StingrayMeshFile()
    unit.NameHash = source.FileID
    unit.LoadMaterialSlotNames = False
    unit.CreateBlendMaterials = False
    unit.Serialize(MemoryStream(source.TocData), MemoryStream(source.GpuData), GameGeometryAssets())
    point = make_point_unit(unit)
    toc, gpu = MemoryStream(IOMode='write'), MemoryStream(IOMode='write')
    point.Serialize(toc, gpu, GameGeometryAssets())
    decoded = StingrayMeshFile()
    decoded.NameHash = source.FileID
    decoded.LoadMaterialSlotNames = False
    decoded.CreateBlendMaterials = False
    decoded.Serialize(MemoryStream(toc.Data), MemoryStream(gpu.Data), GameGeometryAssets())
    validate_point_unit(decoded)
    entry = deepcopy(source)
    entry.SetData(toc.Data, gpu.Data, b'')
    entry.IsLoaded = False
    entry.LoadedData = None
    entry.IsSelected = False
    return entry


def _apply_legacy_armor_cleanup(identifier, single, clean_chest):
    manager = Global_TocManager
    patch = manager.ActivePatch
    if patch is None:
        raise IndependentPackagingError('请先创建或激活一个 Patch')
    row, ids, skipped = legacy_armor_cleanup.candidates(
        identifier, single, clean_chest,
        (entry.FileID for entry in patch.TocEntries if entry.TypeID == UnitID))
    prepared = []
    with manager.game_archive_read_cache():
        for uid in ids:
            source = manager.GetEntryFromGameArchive(uid, UnitID)
            if source is None:
                raise IndependentPackagingError(f'游戏资源中找不到甲片/配件 Unit {uid:016x}，请检查游戏目录与索引')
            try:
                prepared.append(_legacy_cleanup_point_entry(source))
            except Exception as error:
                raise IndependentPackagingError(f'甲片/配件 Unit {uid:016x} 无法生成点网格：{error}') from error
    if manager.ActivePatch is not patch:
        raise IndependentPackagingError('当前 Patch 已改变，请重新选择要清理的护甲')
    # New entries only. Restore containers on the original Patch if commit fails,
    # retaining all existing Entry identities and the current activation/selection.
    entries = list(patch.TocEntries)
    lookup = {kind: dict(values) for kind, values in patch.TocDict.items()}
    types = list(patch.TocTypes)
    try:
        for entry in prepared:
            patch.AddEntry(entry, ReloadUI=False)
        if prepared:
            patch.UpdateTypes()
    except BaseException:
        patch.TocEntries, patch.TocDict, patch.TocTypes = entries, lookup, types
        raise
    return row['label'], len(prepared), skipped


# Blender enum callbacks require the referenced strings to stay alive.
_LEGACY_CLEANUP_ENUMS = {}


def _legacy_cleanup_items(self, context):
    single = self.single_armor if self.selection_ready else AQ_PublicClass.get_addon_prefs().ShowSingleArmor
    if single not in _LEGACY_CLEANUP_ENUMS:
        _LEGACY_CLEANUP_ENUMS[single] = legacy_armor_cleanup.enum_items(single)
    return _LEGACY_CLEANUP_ENUMS[single]


class LegacyArmorCleanupOperator(Operator):
    bl_label = "一键清理未存储甲片（旧版）"
    bl_idname = "helldiver2.legacy_armor_cleanup"
    bl_description = "清理旧版护甲其他甲片/配件或头盔配件，需要手动确认需要清理的护甲编号，会将空物体甲片/配件直接加入当前patch"
    bl_property = 'armor'

    armor: EnumProperty(name='护甲 / 头盔配件', items=_legacy_cleanup_items)
    single_armor: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    clean_chest: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    selection_ready: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    patch_identity: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return (not context.scene.Hd2ToolPanelSettings.IndependentPackagingMode
                and Global_TocManager.ActivePatch is not None)

    def invoke(self, context, event):
        prefs = AQ_PublicClass.get_addon_prefs()
        self.single_armor, self.clean_chest = prefs.ShowSingleArmor, prefs.CleanChestArmor
        self.selection_ready = True
        self.patch_identity = str(id(Global_TocManager.ActivePatch))
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        try:
            if context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
                raise IndependentPackagingError('请关闭独立封包模式后使用普通护甲清理')
            if self.selection_ready and self.patch_identity != str(id(Global_TocManager.ActivePatch)):
                raise IndependentPackagingError('选择期间当前 Patch 已改变，请重新打开护甲列表')
            prefs = AQ_PublicClass.get_addon_prefs()
            label, count, skipped = _apply_legacy_armor_cleanup(
                self.armor, self.single_armor if self.selection_ready else prefs.ShowSingleArmor,
                self.clean_chest if self.selection_ready else prefs.CleanChestArmor)
            self.report({'INFO'}, f'{label}：已添加 {count} 个点网格，保留 {skipped} 个当前 Patch 已有条目；请导出 Patch')
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, f'普通护甲清理未完成：{error}')
            PrettyPrint(traceback.format_exc(), 'error')
            return {'CANCELLED'}


class _MeshSaveTransaction:
    """Keep the old Patch entries until all selected meshes pass their seam callbacks."""

    def __init__(self, manager, context):
        patch = manager.ActivePatch
        self.entries = patch.TocEntries.copy()
        self.index = {kind: entries.copy() for kind, entries in patch.TocDict.items()}
        self.types = patch.TocTypes
        self.states = {}
        self.selected_entries = manager.SelectedEntries.copy()
        self.last_entry = manager.LastSelected
        self.objects = tuple(context.selected_objects)
        self.active = context.view_layer.objects.active

    def protect(self, entry):
        if (entry.TypeID not in (UnitID, BoneID, StateMachineID, AnimationID)
                or self.index.get(entry.TypeID, {}).get(entry.FileID) is not entry
                or entry in self.states):
            return
        # SetData replaces the byte buffers. Only decoded objects can be edited in place.
        # GetMeshData already creates its own working copy when remapping an animation.
        self.states[entry] = vars(entry).copy()
        if entry.IsLoaded and entry.TypeID != AnimationID:
            entry.LoadedData = deepcopy(entry.LoadedData)

    def restore(self, manager, context):
        patch = manager.ActivePatch
        for entry, state in self.states.items():
            vars(entry).clear()
            vars(entry).update(state)
        patch.TocEntries[:] = self.entries
        patch.TocDict.clear()
        patch.TocDict.update(self.index)
        patch.TocTypes = self.types
        manager.SelectedEntries[:] = self.selected_entries
        manager.LastSelected = self.last_entry
        for obj in context.selected_objects:
            obj.select_set(False)
        for obj in self.objects:
            obj.select_set(True)
        context.view_layer.objects.active = self.active


def _protect_mesh_save(function):
    @wraps(function)
    def execute(self, context):
        manager = Global_TocManager
        if (not export_hooks.has_hooks(export_hooks.PREPARE_MESH_SEAMS)
                or context.scene.Hd2ToolPanelSettings.IndependentPackagingMode
                or context.mode != 'OBJECT' or manager.ActivePatch is None
                or manager._mesh_save_transaction is not None):
            return function(self, context)
        transaction = manager._mesh_save_transaction = _MeshSaveTransaction(manager, context)
        committed = False
        try:
            result = function(self, context)
            committed = 'FINISHED' in result
            return result
        finally:
            manager._mesh_save_transaction = None
            if not committed:
                transaction.restore(manager, context)
    return execute


class SaveStingrayMeshOperator(Operator):
    bl_label  = "Save Mesh"
    bl_idname = "helldiver2.archive_mesh_save"
    bl_options = {'REGISTER', 'UNDO'}
    bl_description = "保存网格，必须选择一个网格物体"

    @classmethod
    def poll(cls, context):
        object = context.active_object
        return object is not None and object.type == "MESH"

    object_id: StringProperty()
    @_protect_mesh_save
    def execute(self, context):
        scn = context.scene
        object = bpy.context.active_object
        if (
            scn.Hd2ToolPanelSettings.IndependentPackagingMode
            and object is not None
            and not object.get("HD2SDK_IndependentExportBonesOnly", False)
        ):
            if "HD2BT_PartSlot" not in object.keys():
                self.report(
                    {'ERROR'},
                    "独立封包模式下请先选择已指定部位的身体或头盔网格",
                )
                return {'CANCELLED'}
            return bpy.ops.helldiver2.independent_package_save()
        if object is not None and object.type == 'MESH' and object.data.shape_keys is not None:
            self.report({'ERROR'}, "带形态键的模型请使用独立封包保存，以生成 .hd2morph 配套；普通保存已取消，源模型未修改")
            return {'CANCELLED'}
        try:
            return self._save_mesh(context, self.object_id)
        except export_hooks.HookError as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}

    def _save_mesh(self, context, object_id, *, materials_prepared=False):
        scn = context.scene
        object = context.active_object
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        # 检查Patch
        has_patch =  Global_TocManager.CheckActivePatch()
        if not has_patch:
            self.report({'ERROR'}, f"没有激活的Patch，无法保存，请先创建一个Patch。")
            return{'CANCELLED'}
        if context.mode != 'OBJECT':
            self.report({'ERROR'}, f"不在物体模式下，当前模式: {context.mode}，保存取消")
            return {'CANCELLED'}
        if object == None:
            self.report({"ERROR"}, "没有物体被选中，必须先选择一个物体再点击保存")
            return {'CANCELLED'}
        try:
            ID = object["Z_ObjectID"]
        except:
            self.report({'ERROR'}, f"{object.name} 没有HD2自定义属性")
            return{'CANCELLED'}
        if not materials_prepared:
            clean_slot = _preflight_material_slots(_selected_unit_meshes(object, context))
            for idx in range(len(object.material_slots)):
                clean_slot(object, idx)
        if addon_prefs.SaveUseAutoSmooth and 'HD2SDK_MorphSmoothingPrepared' not in object:
            _enable_full_mesh_smoothing(object.data)

        # SwapID = ""
        SwapID_list = []
        try:
            object["Z_SwapID"]
        except:
            pass
        else:
            if object["Z_SwapID"] != "":
                object["Z_SwapID_0"] = object["Z_SwapID"]
                del object["Z_SwapID"]

        SwapID_keys = [key for key in object.keys() if key.startswith("Z_SwapID_")]

        if SwapID_keys:
            for key in SwapID_keys:
                if object[key] != "" :
                    if object[key].isnumeric():
                        SwapID_list.append(object[key])
                    else:
                        self.report({"ERROR"}, f"Object: {object.name} 的转换ID: {object[key]} 不是纯数字.")
                        return {'CANCELLED'}

        templates = Global_TocManager._independent_save_templates
        Entry = templates.get(int(ID)) if templates is not None else None
        if Entry is None:
            Entry = Global_TocManager.GetEntryByLoadArchive(int(ID), UnitID)
            if Entry is None:
                self.report({'ERROR'},
                    f"存档中需要保存的条目没有载入. 找不到物体ID: {ID}")
                return{'CANCELLED'}
            # The first read must populate material-slot names even if an
            # earlier preview decoded this Unit without them. Detach dependency
            # lists before caching; each job still receives its own working copy.
            Entry.Load(True, False, True)
            if templates is not None and not Entry.LoadedData.CompositeRef:
                Entry = deepcopy(Entry)
                templates[int(ID)] = Entry
        # 先 deepcopy 入 patch 并改用 patch 副本，后续修改/保存都作用在副本上
        Entry = Global_TocManager.AddEntryToPatchID(Entry, int(ID), ReloadUI=templates is None)
        model = GetObjectsMeshData(Global_TocManager, Global_BoneNames)
        meshes = model[ID]
        for mesh_index, mesh in meshes.items():
            try:
                if Entry.LoadedData.RawMeshes[mesh_index].DEV_BoneInfoIndex == -1 and mesh.DEV_BoneInfoIndex > -1:
                    self.report({'ERROR'},
                                f"尝试用有权重网格覆盖静态网格。请检查网格是否正确。")
                    return{'CANCELLED'}
                Entry.LoadedData.RawMeshes[mesh_index] = mesh
            except IndexError:
                excpectedLength = len(Entry.LoadedData.RawMeshes) - 1
                self.report({'ERROR'}, f"MeshInfoIndex of {mesh_index} for {object.name} 超过了网格数量。预期最大 MeshInfoIndex 为: {excpectedLength}。请检查自定义属性是否匹配此值并重新保存网格。")
                return{'CANCELLED'}

        # Finish the independent Unit hierarchy before serialization and rig compilation.
        if templates is not None:
            order_independent_unit_nodes(Entry.LoadedData)
            clear_discarded_node_offsets(Entry.LoadedData, Entry.TocData)

        have_self_id = False
        # 转换ID检查与修正
        if SwapID_list:
            if ID in SwapID_list:
                have_self_id = True
                if SwapID_list.count(ID) > 1:
                    self.report({"ERROR"}, f"Object: {object.name} 的转换ID栏最多只能填一次自身ID.")
                    return {'CANCELLED'}

                SwapID_list.remove(ID)
                #将其放到末尾
                SwapID_list.append(ID)

            # 为每个转换ID创建 patch 副本并保存（自身ID在列表末尾时也会保存自身ID）。
            # 不再直接保存加载归档里的原始条目，避免其残留 IsModified。
            for SwapID in SwapID_list:
                if SwapID == ID:
                    target_entry = Entry
                    self.report({'INFO'}, f"Entry ID: {Entry.FileID} 保持自身")
                elif templates is not None and len(SwapID_list) == 1:
                    # This independent job owns its only working copy. Move it
                    # to the final ID instead of copying every decoded vertex
                    # a second time. The outer save transaction owns rollback.
                    Global_TocManager.RemoveEntryFromPatch(int(ID), UnitID, ReloadUI=False)
                    SetEntryFileID(Entry, int(SwapID))
                    Global_TocManager.ActivePatch.AddEntry(Entry, override=True, ReloadUI=False)
                    target_entry = Entry
                else:
                    # 其他转换ID：deepcopy 当前（已修改）条目 → 新 patch 副本（FileID=SwapID）
                    self.report({'INFO'}, f"转移 Entry ID: {Entry.FileID} to: {SwapID}")
                    target_entry = Global_TocManager.AddEntryToPatchID(Entry, int(SwapID))

                wasSaved = target_entry.Save()
                if not wasSaved:
                    self.report({"ERROR"}, f"保存失败 unit {bpy.context.selected_objects[0].name}.")
                    return{'CANCELLED'}

                skip = False

            # 自身ID不在转换列表时，移除前面临时加入的自身ID条目（只保存到转换ID，不保存自身ID）
            if not have_self_id:
                Global_TocManager.RemoveEntryFromPatch(int(ID), UnitID, ReloadUI=templates is None)


        else:
            # 无转换ID：Entry 已在前面 AddEntryToPatchID 时加入 patch（FileID=ID），直接保存副本
            wasSaved = Entry.Save()
            if not wasSaved:
                self.report({"ERROR"}, f"保存失败 unit {bpy.context.selected_objects[0].name}.")
                return{'CANCELLED'}
            self.report({'INFO'}, f"已保存 Unit Object ID: {object_id}")


        return{'FINISHED'}

class BatchSaveStingrayMeshOperator(Operator):
    bl_label  = "Save Meshes"
    bl_idname = "helldiver2.archive_mesh_batchsave"
    bl_description = "批量保存选中的网格"

    @classmethod
    def poll(cls, context):
        return len(context.selected_objects) > 0


    @_protect_mesh_save
    def execute(self, context):
        if context.scene.Hd2ToolPanelSettings.IndependentPackagingMode:
            return bpy.ops.helldiver2.independent_package_save()
        if any(obj.type == 'MESH' and obj.data.shape_keys is not None for obj in context.selected_objects):
            self.report({'ERROR'}, "带形态键的模型请使用独立封包保存，以生成 .hd2morph 配套；普通批量保存已取消，源模型未修改")
            return {'CANCELLED'}
        start = time.time()
        errors = False
        objects = bpy.context.selected_objects
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        AutoLods = bpy.context.scene.Hd2ToolPanelSettings.AutoLods
        scn = context.scene
        # 检查Patch
        has_patch =  Global_TocManager.CheckActivePatch()
        if not has_patch:
            self.report({'ERROR'}, f"没有激活的Patch，无法保存，请先创建一个Patch。")
            return{'CANCELLED'}
        if context.mode != 'OBJECT':
            self.report({'ERROR'}, f"不在物体模式下，当前模式: {context.mode}，保存取消")
            return {'CANCELLED'}

        mesh_obj = []
        for i in objects:
            if i.type == "MESH":
                mesh_obj.append(i)
        num_initially_selected = len(mesh_obj)
        num_meshes = num_initially_selected
        slots_preflighted = False
        if any(obj.material_slots for obj in mesh_obj):
            try:
                clean_slot = _preflight_material_slots(obj for obj in mesh_obj if "Z_ObjectID" in obj)
                slots_preflighted = clean_slot is _clean_material_slot_name
            except export_hooks.HookError as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}

        if addon_prefs.SaveUseAutoSmooth:
            for i in objects:
                if i.type == "MESH":
                    _enable_full_mesh_smoothing(i.data)

        IDs = []
        for object in mesh_obj:
            try:
                object["Z_SwapID"]
            except:
                pass
            else:
                if object["Z_SwapID"] != "":
                    object["Z_SwapID_0"] = object["Z_SwapID"]
            SwapID_list = []
            SwapID_keys = [key for key in object.keys() if key.startswith("Z_SwapID_")]
            try:
                ID = object["Z_ObjectID"]

                # 材质名称检查与修正
                for idx in range(len(object.material_slots)):
                    clean_slot(object, idx)

                if SwapID_keys:
                    for key in SwapID_keys:
                        if object[key] != "" :
                            if object[key].isnumeric():
                                SwapID_list.append(object[key])
                            else:
                                self.report({"ERROR"}, f"Object: {object.name} 的转换ID: {object[key]} 不是纯数字.")
                                return {'CANCELLED'}


                IDitem = [ID, SwapID_list]
                if IDitem not in IDs:
                    IDs.append(IDitem)

            except export_hooks.HookError as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            except:
                pass


        entries = []
        for i, IDitem in enumerate(IDs):
            ID = IDitem[0]
            # SwapID_list = IDitem[1]
            Entry = Global_TocManager.GetEntryByLoadArchive(int(ID), UnitID)
            if Entry is None:
                self.report({'ERROR'}, f"保存的网格对应的档案未加载。无法找到 ID: {ID} 的自定义属性对象。")
                # MeshData is built below. Do not reference it on a failed
                # archive lookup or continue into serialization without a Unit.
                return {'CANCELLED'}
            Entry.Load(True, False, True)
            # 先 deepcopy 入 patch 并改用 patch 副本，避免改脏加载归档里的原始条目
            Entry = Global_TocManager.AddEntryToPatchID(Entry, int(ID))
            entries.append(Entry)

        # print(f"IDs: {IDs} selected_objects: {bpy.context.selected_objects}")
        if IDs and bpy.context.selected_objects:
            try:
                MeshData = GetObjectsMeshData(Global_TocManager, Global_BoneNames)
            except export_hooks.HookError as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            for i, IDitem in enumerate(IDs):
                ID = IDitem[0]
                SwapID_list = IDitem[1]
                Entry = entries[i]
                if Entry is None:
                    continue

                MeshList = MeshData[ID]

                have_self_id = False
                if SwapID_list:
                    # 预先检查是否有自身ID,有就放到末尾
                    if ID in SwapID_list:
                        if SwapID_list.count(ID) > 1:
                            self.report({"ERROR"}, f"Object ID 为 {ID} 的转换ID栏最多只能填一次自身ID.")
                            return {'CANCELLED'}

                        have_self_id = True
                        SwapID_list.remove(ID)
                        #将其放到末尾
                        SwapID_list.append(ID)

                    for mesh_index, mesh in MeshList.items():
                        try:
                            if Entry.LoadedData.RawMeshes[mesh_index].DEV_BoneInfoIndex == -1 and mesh.DEV_BoneInfoIndex > -1:
                                self.report({'ERROR'},
                                            f"尝试用有权重网格覆盖静态网格，请检查网格是否正确。")
                                return{'CANCELLED'}
                            Entry.LoadedData.RawMeshes[mesh_index] = mesh
                        except IndexError:
                            excpectedLength = len(Entry.LoadedData.RawMeshes) - 1
                            self.report({'ERROR'},f"MeshInfoIndex of {mesh_index} 超过了网格数量。预期最大 MeshInfoIndex 为: {excpectedLength}。请检查自定义属性是否匹配此值并重新保存网格。")
                            errors = True
                            num_meshes -= 1

                    # 为每个转换ID创建 patch 副本并保存（自身ID在列表末尾时也会保存自身ID）。
                    for SwapID in SwapID_list:
                        if SwapID == ID:
                            target_entry = Entry
                            self.report({'INFO'}, f"Entry ID: {Entry.FileID} 保持自身")
                        else:
                            # 其他转换ID：deepcopy 当前（已修改）条目 → 新 patch 副本（FileID=SwapID）
                            self.report({'INFO'}, f"转移 Entry ID: {Entry.FileID} to: {SwapID}")
                            target_entry = Global_TocManager.AddEntryToPatchID(Entry, int(SwapID))

                        wasSaved = target_entry.Save()
                        if not wasSaved:
                            self.report({"ERROR"}, f"Object ID 为 {ID} 的物体保存失败 ")
                            num_meshes -= len(MeshData[ID])

                        skip = False

                    # 自身ID不在转换列表时，移除前面临时加入的自身ID条目（只保存到转换ID，不保存自身ID）
                    if not have_self_id:
                        Global_TocManager.RemoveEntryFromPatch(int(ID), UnitID)


                else:
                    for mesh_index, mesh in MeshList.items():
                        try:
                            if Entry.LoadedData.RawMeshes[mesh_index].DEV_BoneInfoIndex == -1 and mesh.DEV_BoneInfoIndex > -1:
                                self.report({'ERROR'},
                                            f"尝试用有权重网格覆盖静态网格，请检查网格是否正确。")
                                return{'CANCELLED'}
                            Entry.LoadedData.RawMeshes[mesh_index] = mesh
                        except IndexError:
                            excpectedLength = len(Entry.LoadedData.RawMeshes) - 1
                            self.report({'ERROR'},f"MeshInfoIndex of {mesh_index} 超过了网格数量。预期最大 MeshInfoIndex 为: {excpectedLength}。请检查自定义属性是否匹配此值并重新保存网格。")
                            errors = True
                            num_meshes -= 1

                    # 无转换ID：Entry 已在前面 AddEntryToPatchID 时加入 patch（FileID=ID），直接保存副本
                    wasSaved = Entry.Save()
                    if not wasSaved:
                        self.report({"ERROR"}, f"Object ID 为 {ID} 的物体保存失败 ")
                        num_meshes -= len(MeshData[ID])
                    # for valid_obj in valid_object_list:
                    #     valid_obj.select_set(True)

                    # Global_TocManager.Save(int(ID), UnitID)

        self.report({'INFO'}, f"成功保存 {num_meshes}/{num_initially_selected} 个网格。")
        if errors:
            self.report({'ERROR'}, f"保存网格时发生错误。请点击这里查看。")
        PrettyPrint(f"保存网格耗时: {time.time()-start}")

        return{'FINISHED'}

#endregion

#region Operators: Textures

# save texture from blender to archive button
# TODO: allow the user to choose an image, instead of looking for one of the same name
class SaveTextureFromBlendImageOperator(Operator):
    bl_label = "Save Texture"
    bl_idname = "helldiver2.texture_saveblendimage"
    bl_description = "使用blender文件中相同ID名称的图片进行保存，图片格式必须是tga"

    object_id: StringProperty()
    def execute(self, context):
        Entries = EntriesFromString(self.object_id, TexID)
        for Entry in Entries:
            if Entry != None:
                if not Entry.IsLoaded: Entry.Load()
                try:
                    BlendImageToStingrayTexture(bpy.data.images[self.check_img_name(str(Entry.FileID))], Entry.LoadedData)
                except Exception as e:
                    PrettyPrint("No blend texture was found for saving, using original", "warn")
                    traceback.print_exc()
            Global_TocManager.Save(Entry.FileID, TexID)
        return{'FINISHED'}

    def check_img_name(self, object_id):
        for img in bpy.data.images:
            if object_id in img.name and img.filepath.lower().endswith('.tga'):
                return img.name

# import texture from archive button
class ImportTextureOperator(Operator):
    bl_label = "Import Texture"
    bl_idname = "helldiver2.texture_import"

    object_id: StringProperty()
    def execute(self, context):
        EntriesIDs = IDsFromString(self.object_id)
        for EntryID in EntriesIDs:
            Global_TocManager.Load(int(EntryID), TexID)
        return{'FINISHED'}

# export texture to file
class ExportTextureOperator(Operator, ExportHelper):
    bl_label = "Export Texture"
    bl_idname = "helldiver2.texture_export"
    filename_ext = ".dds"

    object_id: StringProperty(options={"HIDDEN"})
    def execute(self, context):
        Entry = Global_TocManager.GetEntry(int(self.object_id), TexID)
        if Entry != None:
            data = Entry.Load(False, False)
            with open(self.filepath, 'w+b') as f:
                f.write(Entry.LoadedData.ToDDS())
        return{'FINISHED'}

    def invoke(self, context, _event):
        if not self.filepath:
            blend_filepath = context.blend_data.filepath
            if not blend_filepath:
                blend_filepath = self.object_id
            else:
                blend_filepath = os.path.splitext(blend_filepath)[0]

            self.filepath = blend_filepath + self.filename_ext

        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

# batch export texture to file
class BatchExportTextureOperator(Operator):
    bl_label = "Export Textures"
    bl_idname = "helldiver2.texture_batchexport"
    filename_ext = ".dds"

    directory: StringProperty(name="Outdir Path",description="dds output dir")
    filter_folder: BoolProperty(default=True,options={"HIDDEN"})

    object_id: StringProperty(options={"HIDDEN"})
    def execute(self, context):
        EntriesIDs = IDsFromString(self.object_id)
        for EntryID in EntriesIDs:
            Entry = Global_TocManager.GetEntry(EntryID, TexID)
            if Entry != None:
                data = Entry.Load(False, False)
                with open(self.directory + str(Entry.FileID)+".dds", 'w+b') as f:
                    f.write(Entry.LoadedData.ToDDS())
        return{'FINISHED'}

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

# import texture from archive button
class SaveTextureFromDDSOperator(Operator, ImportHelper):
    bl_label = "Save Texture"
    bl_idname = "helldiver2.texture_savefromdds"

    object_id: StringProperty(options={"HIDDEN"})
    def execute(self, context):
        Entry = Global_TocManager.GetEntry(int(self.object_id), TexID)
        if Entry != None:
            if len(self.filepath) > 1:
                # get texture data
                Entry.Load()
                StingrayTex = Entry.LoadedData
                with open(self.filepath, 'r+b') as f:
                    StingrayTex.FromDDS(f.read())
                Toc = MemoryStream(IOMode="write")
                Gpu = MemoryStream(IOMode="write")
                Stream = MemoryStream(IOMode="write")
                StingrayTex.Serialize(Toc, Gpu, Stream)
                # add texture to entry
                Entry.SetData(Toc.Data, Gpu.Data, Stream.Data, False)

                Global_TocManager.Save(int(self.object_id), TexID)

        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return{'FINISHED'}

#endregion

#region Operators: Materials

class SaveMaterialOperator(Operator):
    bl_label = "Save Material"
    bl_idname = "helldiver2.material_save"
    bl_description = "保存材质"

    object_id: StringProperty()
    def execute(self, context):
        # 检查Patch
        has_patch =  Global_TocManager.CheckActivePatch()
        if not has_patch:
            self.report({'ERROR'}, f"没有激活的Patch，无法保存，请先创建一个Patch。")
            return{'CANCELLED'}

        EntriesIDs = IDsFromString(self.object_id)
        for EntryID in EntriesIDs:
            Global_TocManager.Save(int(EntryID), MaterialID)
        return{'FINISHED'}

class ImportMaterialOperator(Operator):
    bl_label = "Import Material"
    bl_idname = "helldiver2.material_import"

    object_id: StringProperty()
    def execute(self, context):
        EntriesIDs = IDsFromString(self.object_id)
        for EntryID in EntriesIDs:
            Global_TocManager.Load(int(EntryID), MaterialID)
        return{'FINISHED'}

def _AddUltraMaterialEntry(context, template_name, report):
    """Create only a verified, fully selected template; never create on menu open."""
    if not Global_TocManager.CheckActivePatch():
        report({'ERROR'}, "没有激活的 Patch，无法创建材质。")
        return {'CANCELLED'}
    Entry = TocEntry()
    Entry.FileID = r.randint(0x100000000, 0xffffffffffffffff)
    Entry.TypeID = MaterialID
    Entry.MaterialTemplate = template_name
    Entry.IsCreated = True
    try:
        data, gpu, stream = load_ultra_template(Global_materialpath, Entry.FileID, template_name)
        defaults = load_ultra_defaults(Global_materialpath, template_name)
        pending = []
        for rid, kind, main, tex_gpu, tex_stream in defaults:
            existing = Global_TocManager.GetEntry(rid, kind)
            if existing is not None and tuple(bytes(p) for p in existing.GetData()) != (main, tex_gpu, tex_stream):
                raise ValueError(f"默认纹理 ID {rid:016x} 已存在且内容不同")
            if Global_TocManager.ActivePatch.GetEntry(rid, kind) is None:
                texture = TocEntry()
                texture.FileID, texture.TypeID, texture.IsCreated = rid, kind, True
                texture.SetData(main, tex_gpu, tex_stream)
                texture.TocData_OLD, texture.GpuData_OLD, texture.StreamData_OLD = main, tex_gpu, tex_stream
                pending.append(texture)
    except (OSError, ValueError, KeyError, TypeError) as error:
        report({'ERROR'}, f"ultra 模板不完整或校验失败: {error}")
        return {'CANCELLED'}
    Entry.SetData(data, gpu, stream)
    Entry.TocData_OLD, Entry.GpuData_OLD, Entry.StreamData_OLD = data, gpu, stream
    committed = []
    try:
        for item in pending + [Entry]:
            Global_TocManager.AddNewEntryToPatch(item, ReloadUI=False)
            committed.append(item)
        Global_TocManager.ActivePatch.UpdateTypes()
    except Exception:
        for item in reversed(committed):
            Global_TocManager.ActivePatch.RemoveEntry(item.FileID, item.TypeID, ReloadUI=False)
        raise
    if context.screen is not None:
        for area in context.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
    return {'FINISHED'}


class AddUltraCullOperator(Operator):
    bl_label = "选择 ultra 剔除方式 / Choose culling"
    bl_idname = "helldiver2.material_add_ultra_cull"
    bl_description = "选择剔除方式后创建对应模板；取消不会创建材质"

    family: EnumProperty(items=(('ultra', 'ultra', ''),
                               ('ultra_alphaclip', 'ultra_alphaclip', '')), options={'HIDDEN'})
    cull_mode: EnumProperty(name="剔除方式 / Culling", default='choose', items=(
        ('choose', '请选择 / Choose...', '选择后才会创建材质'),
        ('cull_back', '背面剔除 / Back', '创建 _cull_back 模板'),
        ('cull_off', '关闭剔除 / Off', '创建 _cull_off 双面模板'),
    ))

    def draw(self, context):
        self.layout.label(text=self.family)
        self.layout.prop(self, 'cull_mode', expand=True)

    def execute(self, context):
        if self.cull_mode == 'choose':
            self.report({'WARNING'}, "尚未选择剔除方式，未创建材质。")
            return {'CANCELLED'}
        return _AddUltraMaterialEntry(context, self.family + '_' + self.cull_mode, self.report)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)


class AddUltraTranslucentDepthCullOperator(Operator):
    bl_label = "选择深度预写半透剔除方式"
    bl_idname = "helldiver2.material_add_ultra_translucent_depth_cull"
    bl_description = "选择剔除方式后创建深度预写半透材质；取消不会创建材质"

    cull_mode: EnumProperty(name="剔除方式", default='back', items=(
        ('back', '背面剔除', '创建深度预写半透背面剔除模板'),
        ('off', '关闭剔除', '创建深度预写半透双面模板'),
    ))

    def draw(self, context):
        self.layout.prop(self, 'cull_mode', expand=True)

    def execute(self, context):
        template = {'back': 'ultra_translucent_depth_prepass',
                    'off': 'ultra_translucent_depth_prepass_cull_off'}.get(self.cull_mode)
        if template is None:
            self.report({'ERROR'}, "剔除方式无效，未创建材质。")
            return {'CANCELLED'}
        return _AddUltraMaterialEntry(context, template, self.report)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)


class AddMaterialOperator(Operator):
    bl_label = "Add Material"
    bl_idname = "helldiver2.material_add"
    bl_description = "添加材质,需要激活一个Patch"

    @classmethod
    def poll(cls, context):
        has_patch =  Global_TocManager.CheckActivePatch()
        return has_patch

    global Global_Materials
    selected_material: EnumProperty(items=Global_Materials, name="Template", default=1)

    def execute(self, context):
                # 检查Patch
        has_patch =  Global_TocManager.CheckActivePatch()
        if not has_patch:
            self.report({'ERROR'}, f"没有激活的Patch，无法创建，请先创建一个Patch。")
            return{'CANCELLED'}

        if self.selected_material in ('ultra', 'ultra_alphaclip'):
            return bpy.ops.helldiver2.material_add_ultra_cull(
                'INVOKE_DEFAULT', family=self.selected_material)
        if self.selected_material == 'ultra_translucent':
            return _AddUltraMaterialEntry(context, 'ultra_translucent', self.report)
        if self.selected_material == 'ultra_translucent_depth_prepass':
            return bpy.ops.helldiver2.material_add_ultra_translucent_depth_cull('INVOKE_DEFAULT')

        Entry = TocEntry()
        Entry.FileID = r.randint(1, 0xffffffffffffffff)
        Entry.TypeID = MaterialID
        Entry.MaterialTemplate = self.selected_material
        Entry.IsCreated = True
        with open(f"{Global_materialpath}/{self.selected_material}.material", 'r+b') as f:
            data = f.read()
        Entry.TocData_OLD   = data
        Entry.TocData       = data

        Global_TocManager.AddNewEntryToPatch(Entry)

        # debug_print_id
        # mat_id = GetEntryParentMaterialID(Entry)
        # self.report({"INFO"}, f"Material {self.selected_material} Parent ID: {mat_id}")
        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return{'FINISHED'}

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

class ShowMaterialEditorOperator(Operator):
    bl_label = "Show Material Editor"
    bl_idname = "helldiver2.material_showeditor"

    object_id: StringProperty()
    def execute(self, context):
        Entry = Global_TocManager.GetEntry(int(self.object_id), MaterialID)
        if Entry != None:
            if not Entry.IsLoaded: Entry.Load(False, False)
            mat = Entry.LoadedData
            if mat.DEV_ShowEditor:
                mat.DEV_ShowEditor = False
            else:
                # Exact GPU recognition belongs to the open action, not redraw.
                if is_ultra_material(mat):
                    Entry.MaterialTemplate = material_template_name(Entry.TocData, Entry.GpuData)
                elif str(Entry.MaterialTemplate).startswith('ultra'):
                    Entry.MaterialTemplate = None
                mat.DEV_ShowEditor = True
        return{'FINISHED'}

class SetMaterialTexture(Operator, ImportHelper):
    bl_label = "Set Material Texture"
    bl_idname = "helldiver2.material_settex"


    filename_ext = ".dds"

    filter_glob: StringProperty(default="*.dds;*.tga", options={'HIDDEN'})



    object_id: StringProperty(options={"HIDDEN"})
    tex_idx: IntProperty(options={"HIDDEN"})
    ultra_hint: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    ultra_texture: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    def draw(self, context):
        if self.ultra_hint:
            for line in self.ultra_hint.splitlines():
                self.layout.label(text=line, icon='INFO')
        if self.ultra_texture:
            text = ('仅所选槽使用新的纹理 ID；其他槽和旧纹理保留' if context.scene.Hd2ToolPanelSettings.GenerateRandomTextureIDs
                    else '保留纹理 ID：所有引用此 ID 的材质会一起更新')
            self.layout.label(text=text, icon='INFO')

    # def ColorSpaceEnum():
    #     return [("sRGB", "sRGB", ""), ("Linear", "Linear", "")]

    # SaveColorSpace: EnumProperty(name="色彩空间", items=[("Linear", "Linear", ""),("sRGB", "sRGB", "")])



    # def draw(self, context):
    #     addon_prefs = AQ_PublicClass.get_addon_prefs()
    #     is_tga_on = addon_prefs.tga_Tex_Import_Switch
    #     is_png_on = addon_prefs.png_Tex_Import_Switch
    #     if is_tga_on or is_png_on:
    #         layout = self.layout
    #         layout.label(text="颜色贴图使用sRGB,法向金属糙度等使用线性",icon="INFO")
    #         layout.label(text="导入的纹理在保存时将会转换为下列的色彩空间",icon="INFO")
    #         layout.label(text="纹理色彩空间为：")
    #         layout.prop(self, "SaveColorSpace")


    def addprefix(self, path, prefix):
        Ori_filename = os.path.basename(path)

        add_prefix_in_path = os.path.join(os.path.dirname(path), f"{prefix}"+ Ori_filename)
        return add_prefix_in_path

    def execute(self, context):
        Entry = Global_TocManager.GetEntry(int(self.object_id), MaterialID)
        if Entry != None:
            if Entry.IsLoaded:
                # if self.SaveColorSpace == "sRGB" and ".tga" in os.path.basename(self.filepath):

                #     Entry.LoadedData.DEV_DDSPaths[self.tex_idx] = self.addprefix(path=self.filepath,prefix="[-_彩色_-]")
                if ".tga" in os.path.basename(self.filepath) or ".png" in os.path.basename(self.filepath):

                    Entry.LoadedData.DEV_DDSPaths[self.tex_idx] = self.addprefix(path=self.filepath,prefix="[-_线性_-] ")
                else:

                    Entry.LoadedData.DEV_DDSPaths[self.tex_idx] = self.filepath
        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return{'FINISHED'}
    def invoke(self, context, event):

        # Snapshot advisory text once per file browser; never an export credential.
        self.ultra_hint, self.ultra_texture = '', False
        entry = Global_TocManager.GetEntry(int(self.object_id), MaterialID)
        if entry is not None:
            self.ultra_texture = is_ultra_main(entry.TocData)
            if self.ultra_texture:
                self.ultra_hint = texture_import_hint(entry.TocData, entry.GpuData, self.tex_idx) or ''
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        is_tga_on = addon_prefs.tga_Tex_Import_Switch
        is_png_on = addon_prefs.png_Tex_Import_Switch

        if not is_tga_on and not is_png_on:
            self.filter_glob = "*.dds"
        elif is_tga_on and is_png_on:
            self.filter_glob = "*.tga;*.png;*.dds"
        elif is_tga_on and not is_png_on:
            self.filter_glob = "*.tga;*.dds"
        elif is_png_on and not is_tga_on:
            self.filter_glob = "*.png;*.dds"

        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}




#endregion

#region Operators : Animation
class ImportStingrayAnimationOperator(Operator):
    bl_label = "Import Animation"
    bl_idname = "helldiver2.archive_animation_import"
    bl_description = "导入动画到场景中，必须选择一个骨架"

    @classmethod
    def poll(cls, context):
        object = context.active_object
        return object is not None and object.type == "ARMATURE"


    object_id: StringProperty()
    def execute(self, context):
        # check if armature selected
        armature = context.active_object
        if armature.type != "ARMATURE":
            self.report({'ERROR'}, "Please select an armature to import the animation to")
            return {'CANCELLED'}
        animation_id = self.object_id
        try:
            Global_TocManager.Load(int(animation_id), AnimationID)
        except AnimationException as e:
            self.report({'ERROR'}, f"{e}")
            return {'CANCELLED'}
        except Exception as error:
            PrettyPrint(f"Encountered unknown animation error: {error}", 'error')
            self.report({'ERROR'}, f"Encountered an error whilst importing animation. See Console for more info.")
            return {'CANCELLED'}
        return{'FINISHED'}

class SaveStingrayAnimationOperator(Operator):
    bl_label  = "Save Animation"
    bl_idname = "helldiver2.archive_animation_save"
    bl_description = "保存动画，必须选择一个骨架"

    @classmethod
    def poll(cls, context):
        object = context.active_object
        return object is not None and object.type == "ARMATURE"


    def execute(self, context):
        if PatchesNotLoaded(self):
            return{'CANCELLED'}
        object = bpy.context.active_object
        if object.animation_data is None or object.animation_data.action is None:
            self.report({'ERROR'}, "Armature has no active action!")
            return {'CANCELLED'}
        if object == None or object.type != "ARMATURE":
            self.report({'ERROR'}, "Please select an armature")
            return {'CANCELLED'}
        action_name = object.animation_data.action.name
        if not iter_action_fcurves(object.animation_data.action):
            self.report({'ERROR'}, f"Action: {action_name} has no keyframe data! Make sure your animation has at least an initial keyframe with a recorded pose.")
            return {'CANCELLED'}
        entry_id = action_name.split(" ")[0].split("_")[0].split(".")[0]
        if entry_id.startswith("0x"):
            entry_id = hex_to_decimal(entry_id)
        try:
            bones_id = object['BonesID']
        except Exception as e:
            PrettyPrint(f"Encountered animation error: {e}", 'error')
            self.report({'ERROR'}, f"Armature: {object.name} is missing HD2 custom property: BonesID")
            return{'CANCELLED'}
        action = object.animation_data.action
        PrettyPrint(f"Getting Animation Entry: {entry_id}")
        source_animation_entry = Global_TocManager.GetEntryByLoadArchive(int(entry_id), AnimationID)
        if not source_animation_entry:
            self.report({'ERROR'}, f"Could not find animation entry for Action: {action_name} as EntryID: {entry_id}. Assure your action name starts with a valid ID for the animation entry.")
            return{'CANCELLED'}
        if not source_animation_entry.IsLoaded:
            source_animation_entry.Load(True, False)

        bones_entry = Global_TocManager.GetEntry(int(bones_id), BoneID, SearchAll=True, IgnorePatch=False)
        if bones_entry is None:
            self.report({'ERROR'}, f"Could not find bones entry: {bones_id}")
            return {'CANCELLED'}
        if not bones_entry.IsLoaded:
            bones_entry.Load(False, False)
        current_bone_names = list(bones_entry.LoadedData.Names)
        if not current_bone_names:
            self.report({'ERROR'}, "当前动画骨表为空；已取消保存，以免覆盖 Patch 中已有动画。")
            return {'CANCELLED'}

        current_signature = action_animation_signature(action)
        current_bone_signature = json.dumps(
            current_bone_names, ensure_ascii=False, separators=(",", ":")
        )
        imported_signature = action.get("HD2SDK_ImportedSignature")
        imported_bone_signature = action.get("HD2SDK_ImportedBoneNames")

        if imported_signature is not None:
            action_changed = current_signature != imported_signature
            bone_table_changed = current_bone_signature != imported_bone_signature
        else:
            # Older .blend files have no import baseline. In that case, require
            # either meaningful motion beyond the initial pose or a bone table
            # that differs from the original archive.
            action_changed = action_has_motion_changes(action)
            source_bones_entry = Global_TocManager.GetEntryByLoadArchive(int(bones_id), BoneID)
            if source_bones_entry is not None and not source_bones_entry.IsLoaded:
                source_bones_entry.Load(False, False)
            source_hashes = (
                list(source_bones_entry.LoadedData.BoneHashes)
                if source_bones_entry is not None else []
            )
            bone_table_changed = list(bones_entry.LoadedData.BoneHashes) != source_hashes

        if not action_changed and not bone_table_changed:
            self.report({"WARNING"},
                "Action 与动画骨表都没有变化，已取消保存，避免覆盖 Patch 中提前制作好的动画。")
            return {'CANCELLED'}

        bones_data = bones_entry.TocData

        # Build into a detached copy and replace the patch entry only after the
        # complete animation has serialized successfully. A failed save must not
        # delete or reset an animation that was already authored in the patch.
        patch_animation_entry = Global_TocManager.GetPatchEntry_B(int(entry_id), AnimationID)
        base_animation_entry = (patch_animation_entry if patch_animation_entry is not None else source_animation_entry)
        animation_entry = deepcopy(base_animation_entry)
        if not animation_entry.IsLoaded:
            animation_entry.Load(True, False)
        try:
            animation_entry.LoadedData.load_from_armature(context, object, bones_data)
        except AnimationException as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        except Exception as e:
            PrettyPrint(f"Failed to build animation {entry_id}: {e}", 'error')
            traceback.print_exc()
            self.report({'ERROR'}, f"Failed to build animation: {e}. See Console for details.")
            return {'CANCELLED'}
        try:
            wasSaved = animation_entry.Save()
        except Exception as e:
            PrettyPrint(f"Failed to serialize animation {entry_id}: {e}", 'error')
            traceback.print_exc()
            self.report({'ERROR'}, f"Failed to serialize animation: {e}. See Console for details.")
            return {'CANCELLED'}
        if not wasSaved:
            self.report({"ERROR"}, f"Failed to save animation for armature {bpy.context.selected_objects[0].name}.")
            return{'CANCELLED'}

        animation_entry = Global_TocManager.AddEntryToPatchID(animation_entry, int(entry_id))
        action["HD2SDK_ImportedSignature"] = current_signature
        action["HD2SDK_ImportedBoneNames"] = current_bone_signature
        action["HD2SDK_SourceAnimationID"] = str(entry_id)
        self.report({'INFO'}, f"Saved Animation")
        return {'FINISHED'}

#region Operators: XAML

class ImportXAMLOperator(Operator, ImportHelper):
    bl_label = "Import XAML"
    bl_idname = "helldiver2.xaml_import"
    bl_description = "Overwrite current entry with a XAML file"

    filename_ext = ".xaml"
    filter_glob: StringProperty(default="*.xaml", options={'HIDDEN'})

    object_id: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        if PatchesNotLoaded(self):
            return {'CANCELLED'}

        EntryIDs = IDsFromString(self.object_id)
        for EntryID in EntryIDs:
            Entry = Global_TocManager.GetEntryByLoadArchive(int(EntryID), XamlID)
            if Entry.IsLoaded == False:
                Entry.Load()

            # 先 deepcopy 入 patch 并改用 patch 副本，避免改脏加载归档里的原始条目
            Entry = Global_TocManager.AddEntryToPatchID(Entry, int(EntryID))

            with open(self.filepath, 'r+b') as f:
                Entry.LoadedData.xamlData = f.read()

            Entry.Save()

            self.report({'INFO'}, f"Imported Xaml File: {self.filepath}")

        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()
        return{'FINISHED'}

class ExportXAMLOperator(Operator):
    bl_label = "Export XAML"
    bl_idname = "helldiver2.xaml_export"
    bl_description = "Export as a XAML file"

    directory: StringProperty(name="Outdir Path",description="xaml output dir")
    filter_folder: BoolProperty(default=True,options={"HIDDEN"})

    object_id: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        if PatchesNotLoaded(self):
            return {'CANCELLED'}

        EntryIDs = IDsFromString(self.object_id)
        for EntryID in EntryIDs:
            Entry = Global_TocManager.GetEntryByLoadArchive(int(EntryID), XamlID)
            if Entry.IsLoaded == False:
                Entry.Load()

            FileName = f"{Entry.FileID}.xaml"
            path = self.directory + FileName
            with open(path, 'w+b') as f:
                f.write(Entry.LoadedData.xamlData)

            self.report({'INFO'}, f"Exported Xaml File: {path}")

        # Redraw
        for area in context.screen.areas:
            if area.type == "VIEW_3D": area.tag_redraw()

        return{'FINISHED'}

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

#endregion

#region Operators: Lua

def _require_active_lua_patch(operator):
    """Lua 写入操作只修改活动 Patch，绝不直接覆盖游戏 data。"""
    if Global_TocManager.ActivePatch is None:
        operator.report({'ERROR'}, "没有活动的 Patch；请先创建或载入一个 Patch")
        return False
    return True


def _read_lua_input_file(filepath):
    """读取明文、裸 LuaJIT 或旧版 Raw Dump，并验证其正文格式。"""
    with open(filepath, "rb") as lua_file:
        raw_data = lua_file.read()
    payload, version, had_resource_header = normalize_lua_input(raw_data)

    # LuaJIT 字节码无法按 UTF-8 检查；其他输入必须是可读的明文 Lua。
    if not is_luajit_bytecode(payload):
        decode_lua_source(payload)
    return payload, version, had_resource_header


def _get_or_copy_lua_patch_entry(file_id):
    """取得 Patch 中的 Lua；不存在时只从未修改的游戏归档复制。"""
    patch_entry = Global_TocManager.ActivePatch.GetEntry(file_id, LuaID)
    if patch_entry is not None:
        return patch_entry

    source_entry = Global_TocManager.GetEntryFromGameArchive(file_id, LuaID)
    if source_entry is None:
        raise LuaResourceError(
            f"找不到游戏原版 Lua 条目 {file_id}；请先载入包含它的基础 Archive"
        )
    return Global_TocManager.AddEntryToPatchID(source_entry, file_id)


def _redraw_lua_ui(context):
    """文件操作完成后刷新 3D 视图侧栏。"""
    screen = getattr(context, "screen", None)
    if screen is None:
        return
    for area in screen.areas:
        if area.type == "VIEW_3D":
            area.tag_redraw()


class ImportLuaOperator(Operator, ImportHelper):
    bl_label = "导入 Lua"
    bl_idname = "helldiver2.lua_import"
    bl_description = "导入明文 Lua、裸 LuaJIT 或带 Stingray 头的旧版 Raw Dump"

    filename_ext = ".lua"
    filter_glob: StringProperty(
        default="*.lua;*.luajit;*.bin", options={'HIDDEN'}
    )
    object_id: StringProperty(options={'HIDDEN'})

    def execute(self, context):
        if not _require_active_lua_patch(self):
            return {'CANCELLED'}

        try:
            payload, input_version, had_resource_header = _read_lua_input_file(
                self.filepath
            )
        except (OSError, LuaResourceError) as error:
            self.report({'ERROR'}, f"Lua 读取失败：{error}")
            return {'CANCELLED'}

        entry_ids = IDsFromString(self.object_id)
        if not entry_ids:
            self.report({'ERROR'}, "没有指定要覆盖的 Lua 条目")
            return {'CANCELLED'}

        imported_count = 0
        for entry_id in entry_ids:
            try:
                entry = _get_or_copy_lua_patch_entry(entry_id)

                # 明文/裸字节码没有版本字段时，沿用目标条目的资源版本。
                version = input_version
                if not had_resource_header:
                    try:
                        unused_payload, version = unpack_lua_resource(entry.TocData)
                    except LuaResourceError:
                        pass

                resource_data = pack_lua_resource(payload, version)
                entry.SetData(resource_data, b"", b"", IsModified=True)
                entry.LoadedData = StingrayLua().FromResource(resource_data)
                entry.IsLoaded = True
                imported_count += 1
            except (LuaResourceError, RuntimeError, ValueError) as error:
                self.report({'ERROR'}, f"Lua 条目 {entry_id} 导入失败：{error}")

        if imported_count == 0:
            return {'CANCELLED'}

        self.report(
            {'INFO'},
            f"已导入 {imported_count} 个 Lua 条目，并自动补齐 Stingray 资源头",
        )
        _redraw_lua_ui(context)
        return {'FINISHED'}


class ExportLuaOperator(Operator):
    bl_label = "导出 Lua"
    bl_idname = "helldiver2.lua_export"
    bl_description = "导出 VS Code 可读 Lua；字节码会同时保留为 .luajit"

    directory: StringProperty(
        name="导出目录", description="Lua 导出目录", subtype='DIR_PATH'
    )
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})
    object_id: StringProperty(options={'HIDDEN'})

    def execute(self, context):
        entry_ids = IDsFromString(self.object_id)
        if not entry_ids:
            self.report({'ERROR'}, "没有指定要导出的 Lua 条目")
            return {'CANCELLED'}

        output_dir = Path(bpy.path.abspath(self.directory))
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.report({'ERROR'}, f"无法创建导出目录：{error}")
            return {'CANCELLED'}

        exported_count = 0
        for entry_id in entry_ids:
            entry = Global_TocManager.GetEntry(entry_id, LuaID, SearchAll=True)
            if entry is None:
                self.report({'ERROR'}, f"找不到 Lua 条目 {entry_id}")
                continue

            friendly_stem = str(entry_id)
            if entry_id == BOOT_LUA_FILE_ID:
                friendly_stem += "_boot"

            try:
                editable, bytecode, strings_report, version = make_editable_export(
                    entry.TocData, friendly_stem
                )
                (output_dir / f"{friendly_stem}.lua").write_bytes(editable)
                if bytecode is not None:
                    (output_dir / f"{friendly_stem}.luajit").write_bytes(bytecode)
                    (output_dir / f"{friendly_stem}.strings.txt").write_bytes(
                        strings_report
                    )
                exported_count += 1
            except (OSError, LuaResourceError) as error:
                self.report({'ERROR'}, f"Lua 条目 {entry_id} 导出失败：{error}")

        if exported_count == 0:
            return {'CANCELLED'}

        self.report({'INFO'}, f"已导出 {exported_count} 个 VS Code 可读 Lua 文件")
        return {'FINISHED'}

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}


class RebuildBootLuaOperator(Operator, ImportHelper):
    bl_label = "重建 Boot Patch"
    bl_idname = "helldiver2.lua_rebuild_boot"
    bl_description = "把当前游戏原版 boot 与你的扩展脚本自动合并到活动 Patch"

    filename_ext = ".lua"
    filter_glob: StringProperty(
        default="*.lua;*.luajit;*.bin", options={'HIDDEN'}
    )

    def execute(self, context):
        if not _require_active_lua_patch(self):
            return {'CANCELLED'}

        try:
            custom_payload, unused_version, unused_header = _read_lua_input_file(
                self.filepath
            )

            # 已生成的完整包装器会再次执行 boot，不能当作“扩展脚本”递归合并。
            if not is_luajit_bytecode(custom_payload):
                custom_source = decode_lua_source(custom_payload)
                generated_markers = (
                    "HD2SDK AQ Modified 自动重建的 boot.lua",
                    "此文件由 HD2SDK AQ Modified 自动生成",
                )
                if any(marker in custom_source for marker in generated_markers):
                    raise LuaResourceError(
                        "选择的是插件生成的完整包装器；重建 Boot 时请只选择你自己写的扩展脚本"
                    )

            # 关键点：始终读取游戏原版 boot，不能拿 Patch 中已合并的 boot 再套一层。
            original_entry = Global_TocManager.GetEntryFromGameArchive(
                BOOT_LUA_FILE_ID, LuaID
            )
            if original_entry is None:
                raise LuaResourceError(
                    "找不到当前游戏原版 boot；请先载入/索引游戏 data 中包含 boot 的 Archive"
                )

            original_payload, original_version = unpack_lua_resource(
                original_entry.TocData
            )
            merged_payload = make_boot_wrapper(
                original_payload, custom_payload, os.path.basename(self.filepath)
            )
            resource_data = pack_lua_resource(merged_payload, original_version)

            # override=True 会用新的原版合并结果替换旧 Boot Patch，避免无限嵌套。
            patch_entry = Global_TocManager.AddEntryToPatchID(
                original_entry, BOOT_LUA_FILE_ID
            )
            patch_entry.SetData(resource_data, b"", b"", IsModified=True)
            patch_entry.LoadedData = StingrayLua().FromResource(resource_data)
            patch_entry.IsLoaded = True
        except (OSError, LuaResourceError, RuntimeError, ValueError) as error:
            self.report({'ERROR'}, f"Boot Patch 重建失败：{error}")
            return {'CANCELLED'}

        self.report(
            {'INFO'},
            "已从当前游戏原版 boot 合并扩展脚本；写入 Patch 后即可测试",
        )
        _redraw_lua_ui(context)
        return {'FINISHED'}


class CreateBootLuaTemplateOperator(Operator, ExportHelper):
    bl_label = "创建 Boot 扩展模板"
    bl_idname = "helldiver2.lua_create_boot_template"
    bl_description = "创建只包含自定义逻辑的 UTF-8 明文 Lua 模板"

    filename_ext = ".lua"
    filter_glob: StringProperty(default="*.lua", options={'HIDDEN'})

    def invoke(self, context, event):
        if not self.filepath:
            self.filepath = "custom_boot.lua"
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        template = (
            "-- HD2SDK AQ Modified：Boot 扩展脚本模板\n"
            "-- 这里只写你自己的逻辑，不要复制或粘贴原版 boot。\n"
            "-- 插件的“重建 Boot Patch”会自动先执行当前游戏原版 boot，再执行本文件。\n"
            "-- 游戏更新后，请重新运行一次“重建 Boot Patch”。\n\n"
            "print(\"[HD2SDK Lua] 自定义 Boot 扩展已加载\")\n\n"
            "-- 在下面继续编写你的 Lua 逻辑：\n"
        )
        try:
            with open(self.filepath, "wb") as template_file:
                template_file.write(template.encode("utf-8"))
        except OSError as error:
            self.report({'ERROR'}, f"Boot 模板保存失败：{error}")
            return {'CANCELLED'}

        self.report({'INFO'}, f"已创建 Boot 扩展模板：{self.filepath}")
        return {'FINISHED'}

#endregion

#region Operators: Clipboard Functionality

class CopyArchiveEntryOperator(Operator):
    bl_label = "Copy Entry"
    bl_idname = "helldiver2.archive_copy"

    object_id: StringProperty()
    object_typeid: StringProperty()
    def execute(self, context):
        Entries = EntriesFromStrings(self.object_id, self.object_typeid)
        Global_TocManager.Copy(Entries)
        return{'FINISHED'}

class PasteArchiveEntryOperator(Operator):
    bl_label = "Paste Entry"
    bl_idname = "helldiver2.archive_paste"

    def execute(self, context):
        Global_TocManager.Paste()
        return{'FINISHED'}

class ClearClipboardOperator(Operator):
    bl_label = "Clear Clipboard"
    bl_idname = "helldiver2.archive_clearclipboard"

    def execute(self, context):
        Global_TocManager.ClearClipboard()
        return{'FINISHED'}

class CopyTextOperator(Operator):
    bl_label  = "Copy ID"
    bl_idname = "helldiver2.copytest"

    text: StringProperty()
    def execute(self, context):
        cmd='echo '+str(self.text).strip()+'|clip'
        subprocess.check_call(cmd, shell=True)
        return{'FINISHED'}

#endregion

#region Operators: UI/UX

class LoadArchivesOperator(Operator):
    bl_label = "Load Archives"
    bl_idname = "helldiver2.archives_import"

    paths_str: StringProperty(name="paths_str")
    def execute(self, context):
        global Global_TocManager
        # paths = self.paths_str.split(',')
        # for path in paths:
        if self.paths_str != "" and (os.path.exists(self.paths_str) or is_slim_version()):
            Global_TocManager.LoadArchive(self.paths_str)
            id = self.paths_str.replace(Global_gamepath, "")
            name = f"{GetArchiveNameFromID(id)} {id}"
            self.report({'INFO'}, f"载入 {name}")
        # self.paths = []
            return{'FINISHED'}
        else:
            message = "Archive 载入失败"
            if not os.path.exists(self.paths_str):
                message = "当前文件路径无效，请在设置中更改"
            self.report({'ERROR'}, message )
            return{'CANCELLED'}


class ManuallyLoadArchivesOperator(Operator):
    bl_label = "Load Archive By ID"
    bl_idname = "helldiver2.archives_import_manual"
    bl_description = "通过Archive ID手动加载Archive"

    archive_id: StringProperty(name="Archive ID")

    @classmethod
    def poll(cls, context):
        return True

    def execute(self, context):
        global Global_TocManager

        if self.archive_id == "":
            return{'CANCELLED'}


        ID = self.archive_id
        if ID.startswith("0x"):
            ID = hex_to_decimal(self.archive_id)

        path = os.path.join(Global_gamepath, ID)

        if path != "" and (os.path.exists(path) or is_slim_version()):
            Global_TocManager.LoadArchive(path)
            name = f"{GetArchiveNameFromID(ID)} {ID}"
            self.report({'INFO'}, f"载入 {name}")
            return{'FINISHED'}
        else:
            message = "Archive Failed to Load"
            if not os.path.exists(self.paths_str):
                message = "Current Filepath is Invalid. Change This in Settings"
            self.report({'ERROR'}, message )
            return{'CANCELLED'}

    def invoke(self, context, event):
        self.archive_id = ""
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "archive_id")


class DecompressSlimPackage(Operator):
    bl_label = "Decompress Slim Package"
    bl_idname = "helldiver2.decompress_slim_archive"
    bl_description = "通过Archive ID从精简版中解压导出Archive"

    archive_id: StringProperty(name="Archive ID")

    def execute(self, context):
        global Global_TocManager
        addon_prefs = AQ_PublicClass.get_addon_prefs()

        if self.archive_id == "":
            return{'CANCELLED'}

        ID = self.archive_id
        if ID.startswith("0x"):
            ID = hex_to_decimal(self.archive_id)

        path = os.path.join(Global_gamepath, ID)

        package_name = ID

        output_folder = addon_prefs.adv_decompress_path
        if not output_folder:
            tempdir = tempfile.gettempdir()
            output_folder = tempdir

        if path != "" and (os.path.exists(path) or is_slim_version()):
            # slim_init(game_data_folder)
            content = reconstruct_package_from_bundles(package_name)
            if content:
                with open(os.path.join(output_folder, package_name), 'wb') as f:
                    f.write(content)

            content = reconstruct_package_from_bundles(f"{package_name}.gpu_resources")
            if content:
                with open(os.path.join(output_folder, f"{package_name}.gpu_resources"), 'wb') as f:
                    f.write(content)

            content = reconstruct_package_from_bundles(f"{package_name}.stream")
            if content:
                with open(os.path.join(output_folder, f"{package_name}.stream"), 'wb') as f:
                    f.write(content)

            name = f"{GetArchiveNameFromID(ID)} {ID}"
            self.report({'INFO'}, f"解压导出 {name} 到 {output_folder}")


            return{'FINISHED'}


        else:
            message = "Archive Failed to Decompress"
            if not os.path.exists(self.paths_str):
                message = "Current Filepath is Invalid. Change This in Settings"
            self.report({'ERROR'}, message )
            return{'CANCELLED'}



    def invoke(self, context, event):
        self.archive_id = ""
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "archive_id")

class ExportArchiveListOperator(Operator):
    bl_idname = "helldiver2.export_archive_list"
    bl_label = "Export Archive List"
    bl_description = "从精简版游戏数据中导出完整的Archive列表到文本文件"

    @classmethod
    def poll(cls, context):
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        return is_slim_version() and addon_prefs.adv_full_package_list_export_path

    def execute(self, context):
        addon_prefs = AQ_PublicClass.get_addon_prefs()

        output_folder = addon_prefs.adv_full_package_list_export_path

        file_name = "full_archive_list.txt"

        if os.path.exists(os.path.join(output_folder, file_name)):
            # 存在则删除原文件
            os.remove(os.path.join(output_folder, file_name))

        with open(os.path.join(output_folder, file_name), 'w', encoding='utf-8') as log_file:
            for key in get_full_package_list():
                log_file.write(f"{key}\n")

        self.report({'INFO'}, f"完整Archive列表已导出到 {os.path.join(output_folder, file_name)}")

        return{'FINISHED'}

class SearchArchivesOperator(Operator):
    bl_label = "搜索已知Archive"
    bl_idname = "helldiver2.search_archives"
    bl_description = "搜索已知Archive "

    SearchField : StringProperty(name="SearchField", default="")
    #======不应该显示的分类资产=========
    hide_classify = [
        "大概环境物体",
        "未知",
        "无网格",
        "已无法搜索",
        "导入失败",
        "None",
        "没有导入确认",
        "音频",
        "视频",
    ]

    @classmethod
    def poll(cls, context):
        return True

    def draw(self, context):
        global Global_updatearchivelistCN_list
        layout = self.layout
        row = layout.row()
        row.scale_y = 1.2
        row.prop(self, "SearchField", icon='VIEWZOOM',text="搜索Archive")
        # Update displayed archives
        if self.PrevSearch != self.SearchField:
            self.PrevSearch = self.SearchField

            self.ArchivesToDisplay = []
            query = self.SearchField.lower()
            packages = None
            if Global_gamepathIsValid and slim.game_data_folder == Global_gamepath:
                if is_slim_version():
                    packages = slim.package_contents or None
                else:
                    packages = {}  # Loose archives are looked up by their exact filename.
            for Entry in Global_updatearchivelistCN_list:
                if (query in Entry["Description"].lower() or query in Entry.get("EquipmentName", "").lower()
                        or query in Entry["Classify"]):
                    if not set(Entry["Classify"]).issubset(set(self.hide_classify)) and self.hide_classify[3] not in Entry["Classify"] and Entry["Classify"] and Entry["Description"].find("None") == -1:

                        archive = Entry["ArchiveID"]
                        missing = ("EquipmentName" in Entry and packages is not None and archive not in packages
                                   and not os.path.isfile(os.path.join(Global_gamepath, archive)))
                        self.ArchivesToDisplay.append([Entry["Classify"], Entry["Description"], archive, missing])

        if self.SearchField != "" and len(self.ArchivesToDisplay) == 0:
            row = layout.row(); row.label(text="没有找到匹配的Archive")
            row = layout.row(); row.label(text="收集表中有的条目却不在这里？")
            row = layout.row(); row.label(text="尝试手动更新本地Archive列表")
            row = layout.row(); row.label(text="或打开Archive中文收集表链接：")
            row = layout.row(); row.operator("helldiver2.archive_spreadsheet", icon= 'URL')

        else:
            for Archive in self.ArchivesToDisplay:
                box = layout.box()
                row = box.row()
                row.label(text=str(Archive[0]).strip("[").strip("]")+": "+ Archive[1], icon='GROUP')
                row.scale_x = 1.5
                if Archive[3]:
                    row.label(text="当前游戏版本无此归档", icon='INFO')
                action = row.row()
                action.enabled = not Archive[3]
                action.operator("helldiver2.archives_import", icon='FILE_NEW', text="").paths_str = os.path.join(Global_gamepath, Archive[2])

    def execute(self, context):
        return {'FINISHED'}

    def invoke(self, context, event):
        self.PrevSearch = "NONE"
        self.ArchivesToDisplay = []

        wm = context.window_manager
        return wm.invoke_props_dialog(self,width=400)

class SelectAllOfTypeOperator(Operator):
    bl_label  = "Select All Of Type"
    bl_idname = "helldiver2.select_type"

    object_typeid: StringProperty()
    def execute(self, context):
        Entries = GetDisplayData()[0]
        for EntryInfo in Entries:
            Entry = EntryInfo[0]
            if Entry.TypeID == int(self.object_typeid):
                DisplayEntry = Global_TocManager.GetEntry(Entry.FileID, Entry.TypeID)
                if DisplayEntry.IsSelected:
                    #Global_TocManager.DeselectEntries([Entry])
                    pass
                else:
                    Global_TocManager.SelectEntries([Entry], True)
        return{'FINISHED'}

class SetEntryFriendlyNameOperator(Operator):
    bl_label = "Set Friendly Name"
    bl_idname = "helldiver2.archive_setfriendlyname"

    NewFriendlyName : StringProperty(name="NewFriendlyName", default="")
    def draw(self, context):
        layout = self.layout; row = layout.row()
        row.prop(self, "NewFriendlyName", icon='COPY_ID')
        row = layout.row()
        if murmur64_hash(str(self.NewFriendlyName).encode()) == int(self.object_id):
            row.label(text="Hash is correct")
        else:
            row.label(text="Hash is incorrect")
        row.label(text=str(murmur64_hash(str(self.NewFriendlyName).encode())))

    object_id: StringProperty()
    object_typeid: StringProperty(default="")
    def execute(self, context):
        try:
            AddFriendlyName(int(self.object_id), str(self.NewFriendlyName), self.object_typeid)
        except (OSError, ValueError) as exc:
            self.report({'ERROR'}, f"保存 Friendly Name 失败：{exc}")
            return {'CANCELLED'}
        return{'FINISHED'}

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self)

#endregion

#region Operators: Help

class HelpOperator(Operator):
    bl_label  = "Help"
    bl_idname = "helldiver2.help"

    def execute(self, context):
        url = "https://docs.google.com/document/d/1SF7iEekmxoDdf0EsJu1ww9u2Cr8vzHyn2ycZS7JlWl0"
        webbrowser.open(url, new=0, autoraise=True)
        return{'FINISHED'}

class ButtonAQGitHub(bpy.types.Operator):
    bl_idname = "helldiver2.aq_githubweb"
    bl_label = "GitHub"
    bl_description = "打开AQ魔改版插件的 GitHub页面"

    def execute(self, context):
        webbrowser.open("https://github.com/Estecsky/HD2SDK-AQ-Edition")
        return {"FINISHED"}

class ArchiveSpreadsheetOperator(Operator):
    bl_label  = "Archive CN Spreadsheet"
    bl_idname = "helldiver2.archive_spreadsheet"
    bl_description = "打开绝地潜兵2中文Archive 收集表"

    def execute(self, context):
        url = "https://www.kdocs.cn/l/csRnAs7QlZvQ"
        webbrowser.open(url, new=0, autoraise=True)
        return{'FINISHED'}

#endregion

#region Operators: Context Menu

def CopyToClipboard(txt):
    cmd='echo '+txt.strip()+'|clip'
    return subprocess.check_call(cmd, shell=True)

class CopyArchiveIDOperator(Operator):
    bl_label = "Copy Archive ID"
    bl_idname = "helldiver2.copy_archive_id"
    bl_description = "将活跃的 Archive ID 复制到剪贴板"

    def execute(self, context):
        if ArchivesNotLoaded(self):
            return {'CANCELLED'}
        archiveID = str(Global_TocManager.ActiveArchive.Name)
        CopyToClipboard(archiveID)
        self.report({'INFO'}, f"复制 Archive ID: {archiveID}")

        return {'FINISHED'}

class EntrySectionOperator(Operator):
    bl_label = "Collapse Section"
    bl_idname = "helldiver2.collapse_section"
    bl_description = "折叠该区域"

    type: StringProperty(default = "")

    def execute(self, context):
        global Global_Foldouts
        for i in range(len(Global_Foldouts)):
            if Global_Foldouts[i][0] == str(self.type):
                Global_Foldouts[i][1] = not Global_Foldouts[i][1]
                # PrettyPrint(f"Folding foldout: {Global_Foldouts[i]}")
        return {'FINISHED'}

stored_custom_properties = {}
class CopyCustomPropertyOperator(Operator):
    bl_label = "Copy HD2 Properties"
    bl_idname = "helldiver2.copy_custom_properties"
    bl_description = "复制绝地潜兵2网格的自定义属性"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        global stored_custom_properties

        selectedObjects = context.selected_objects
        if len(selectedObjects) == 0:
            self.report({'WARNING'}, "没有选中的网格")
            return {'CANCELLED'}
        PrettyPrint(selectedObjects)

        obj = context.active_object
        stored_custom_properties.clear()
        for key, value in obj.items():
            if key not in obj.bl_rna.properties:  # Skip built-in properties
                stored_custom_properties[key] = value

        self.report({'INFO'}, f"复制了 {len(stored_custom_properties)} 个自定义属性")
        return {'FINISHED'}

class PasteCustomPropertyOperator(Operator):
    bl_label = "Paste HD2 Properties"
    bl_idname = "helldiver2.paste_custom_properties"
    bl_description = "粘贴绝地潜兵2网格的自定义属性"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        global stored_custom_properties

        selectedObjects = context.selected_objects
        if len(selectedObjects) == 0:
            self.report({'WARNING'}, "没有选中的网格")
            return {'CANCELLED'}

        obj = context.active_object
        if not stored_custom_properties:
            self.report({'WARNING'}, "没有可粘贴的自定义属性")
            return {'CANCELLED'}

        for key, value in stored_custom_properties.items():
            obj[key] = value

        for area in bpy.context.screen.areas:
            area.tag_redraw()

        self.report({'INFO'}, f"粘贴了 {len(stored_custom_properties)} 个自定义属性")
        return {'FINISHED'}

class CopyDecimalIDOperator(Operator):
    bl_label = "Copy ID"
    bl_idname = "helldiver2.copy_decimal_id"
    bl_description = "复制所选网格的物体ID"

    def execute(self, context):
        object = context.active_object
        if not object:
            self.report({"ERROR"}, "没有选中的网格")
        try:
            ID = str(object["Z_ObjectID"])
        except:
            self.report({'ERROR'}, f"网格: {object.name} 没有 Helldivers 属性 ID")
            return {'CANCELLED'}

        CopyToClipboard(ID)
        self.report({'INFO'}, f"复制了 {object.name} 的物体 {ID}")
        return {'FINISHED'}


class ButtonAQSDKGitHub(bpy.types.Operator):
    bl_idname = "aqsdk_web.githubweb"
    bl_label = "aqsdk_GitHub"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        webbrowser.open("https://github.com/Estecsky/HD2SDK-AQ-Edition")
        return {"FINISHED"}


class ButtonAQSDKBilibili(bpy.types.Operator):
    bl_idname = "aqsdk_web.bilibiliweb"
    bl_label = "aqsdk_Bilibili"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        webbrowser.open("https://space.bilibili.com/3493298962434150")
        return {"FINISHED"}

def CustomPropertyContext(self, context):
    layout = self.layout
    layout.separator()
    layout.label(text=Global_SectionHeader)
    layout.separator()
    # layout.operator("helldiver2.copy_hex_id", icon='COPY_ID')
    layout.operator("helldiver2.copy_decimal_id", icon='COPY_ID')
    layout.separator()
    layout.operator("helldiver2.copy_custom_properties", icon= 'COPYDOWN')
    layout.operator("helldiver2.paste_custom_properties", icon= 'PASTEDOWN')
    layout.separator()
    layout.operator("helldiver2.archive_animation_save", icon='ARMATURE_DATA')
    if bpy.context.object.type == "ARMATURE":
        if bpy.context.object.get("StateMachineID", None) is not None:
            layout.operator("helldiver2.search_animations", text="查找该骨架的动画", icon='VIEWZOOM').state_machine_id = str(bpy.context.object.get("StateMachineID"))

    layout.operator("helldiver2.archive_mesh_batchsave", icon= 'FILE_BLEND')

def CustomBoneContext(self, context):
    layout = self.layout
    layout.separator()
    layout.label(text=Global_SectionHeader)
    layout.separator()
    layout.operator("helldiver2.set_bone_animated", text="设置骨骼为动画状态", icon='ARMATURE_DATA').value = True
    layout.operator("helldiver2.set_bone_animated", text="设置骨骼为非动画状态", icon='ARMATURE_DATA').value = False
    layout.operator("helldiver2.add_light", text="添加 HD2 灯光", icon='OUTLINER_OB_LIGHT')

def EnsureArmatureAnimationMapping(state_machine_id):
    """Resolve real state-machine references even for animation-only Patches."""
    state_machine_id = int(state_machine_id)
    entry = Global_TocManager.GetEntry(state_machine_id, StateMachineID, SearchAll=True)
    if entry is None:
        raise AnimationException(
            f"未找到骨架状态机 {state_machine_id}，请检查游戏 data 目录和资源索引")
    if not entry.IsLoaded:
        entry.Load(False, False)
    animation_ids = {int(value) for value in entry.LoadedData.animation_ids}
    # Refresh this state machine only; preserve other rigs sharing the clips.
    for state_machines in Global_AnimationMapping.values():
        state_machines.discard(state_machine_id)
    for animation_id in animation_ids:
        Global_AnimationMapping.setdefault(animation_id, set()).add(state_machine_id)
    return animation_ids


class SearchArmatureAnimationsOperator(Operator):
    bl_label = "Search Animations"
    bl_idname = "helldiver2.search_animations"
    bl_description = "按骨架状态机过滤当前Archive或Patch中的动画"

    state_machine_id: StringProperty(default="0")

    def execute(self, context):
        try:
            state_machine_id = int(self.state_machine_id)
            EnsureArmatureAnimationMapping(state_machine_id)
        except Exception as exc:
            self.report({'ERROR'}, f"无法查找该骨架的动画：{exc}")
            return {'CANCELLED'}
        # Filtering must not change PatchOnly, visibility, or the user's folds.
        context.scene.Hd2ToolPanelSettings.SearchField = str(state_machine_id)
        return {"FINISHED"}

class SetBoneAnimatedOperator(Operator):
    bl_label = "Set bone animated state"
    bl_idname = "helldiver2.set_bone_animated"
    bl_description = "Sets selected bones' animated state"

    value: BoolProperty(default=True)
    def execute(self, context):
        if bpy.context.object.mode != "EDIT":
            return {"FINISHED"}
        for bone in bpy.context.selected_bones:
            bone["Animated"] = self.value
        return {"FINISHED"}


def _hd2_light_unit_ids_for_armature(armature_object):
    unit_ids = set()
    for candidate in bpy.data.objects:
        if candidate.type != "MESH" or "Z_ObjectID" not in candidate:
            continue
        if any(
            modifier.type == "ARMATURE" and modifier.object is armature_object
            for modifier in candidate.modifiers
        ):
            unit_ids.add(str(candidate["Z_ObjectID"]))
    return sorted(
        unit_ids,
        key=lambda value: (0, int(value)) if value.isdigit() else (1, value),
    )


class AddHD2LightOperator(Operator):
    bl_label = "添加 HD2 灯光"
    bl_idname = "helldiver2.add_light"
    bl_description = "在当前编辑骨上创建可随 Unit 保存的 HD2 聚光灯"
    bl_options = {'REGISTER', 'UNDO'}

    unit_id: StringProperty(
        name="目标 Unit ID",
        description="灯光只会写入这个 Unit；合并骨架时必须明确指定",
        default="",
    )

    @classmethod
    def poll(cls, context):
        return (
            context.active_object is not None
            and context.active_object.type == "ARMATURE"
            and context.active_object.mode == "EDIT"
            and context.active_bone is not None
        )

    def invoke(self, context, event):
        unit_ids = _hd2_light_unit_ids_for_armature(context.active_object)
        if not unit_ids:
            self.report({'ERROR'}, "当前骨架没有关联可保存的 Unit 网格")
            return {'CANCELLED'}
        if len(unit_ids) == 1:
            self.unit_id = unit_ids[0]
            return self.execute(context)
        self.unit_id = unit_ids[0]
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        unit_ids = _hd2_light_unit_ids_for_armature(context.active_object)
        self.layout.label(text="当前骨架关联多个 Unit，请指定灯光归属")
        self.layout.label(text="可用 ID：" + ", ".join(unit_ids))
        self.layout.prop(self, "unit_id")

    def execute(self, context):
        armature_object = context.active_object
        bone = context.active_bone
        unit_ids = _hd2_light_unit_ids_for_armature(armature_object)
        if len(unit_ids) == 1 and not self.unit_id:
            self.unit_id = unit_ids[0]
        if self.unit_id not in unit_ids:
            self.report({'ERROR'}, "目标 Unit ID 不属于当前骨架")
            return {'CANCELLED'}

        while True:
            light_name = f"Light_{r.randint(1, 0xFFFFFFFF)}"
            if light_name not in bpy.data.objects and light_name not in bpy.data.lights:
                break
        light_hash = murmur32_hash(light_name.encode("utf-8"))

        blender_light = bpy.data.lights.new(name=light_name, type="SPOT")
        if hasattr(blender_light, "use_custom_distance"):
            blender_light.use_custom_distance = True
        blender_light.cutoff_distance = 50.0
        blender_light.energy = 1000.0
        blender_light.show_cone = True
        blender_light["Volumetric"] = False
        blender_light["Direct Lighting"] = True

        light_object = bpy.data.objects.new(light_name, blender_light)
        # Text preserves the full unsigned 32-bit range on every supported
        # Blender build; the save path converts it back to an integer.
        light_object["HD2SDK_LightNameHash"] = str(light_hash)
        light_object["HD2SDK_LightUnitID"] = self.unit_id
        light_object.lock_rotation = (True, True, True)
        light_object.lock_location = (True, True, True)
        light_object.lock_scale = (True, True, True)
        light_object.parent = armature_object
        light_object.parent_type = "BONE"
        light_object.parent_bone = bone.name
        light_object.matrix_parent_inverse = mathutils.Matrix.Rotation(
            math.pi / 2.0, 4, "X"
        )

        target_collection = context.collection or context.scene.collection
        target_collection.objects.link(light_object)
        return {"FINISHED"}
#endregion


#region Menus and Panels


def update_abs_path(self, context):
    """更新时强制转换为绝对路径并覆盖存储"""
    if self.NewPatchOutPath:
        # 转换为绝对路径
        abs_path = bpy.path.abspath(self.NewPatchOutPath)
        # 覆盖原值
        self["NewPatchOutPath"] = abs_path

def ChangeActivePatch(self, context):
    Global_TocManager.SetActivePatchByName(self.Patches)

def ChangeActiveArchive(self, context):
    Global_TocManager.SetActiveByName(self.LoadedArchives)


def LoadedArchives_callback(scene, context):
    items = [(Archive.Name,GetArchiveNameFromID_EN(Archive.Name) if GetArchiveNameFromID_EN(Archive.Name) != "" else Archive.Name, Archive.Name) for Archive in Global_TocManager.LoadedArchives]
    return items

def Patches_callback(scene, context):
    return [(Archive.Name, Archive.Name, Archive.Name ) for Archive in Global_TocManager.Patches]

class Hd2ToolPanelSettings(PropertyGroup):
    # Patches
    Patches   : EnumProperty(name="Patches", items=Patches_callback, update=ChangeActivePatch)
    PatchOnly : BoolProperty(name="Show Patch Entries Only", description = "仅显示当前补丁中存在的条目", default = False)
    # Archive
    ContentsExpanded : BoolProperty(default = True)
    LoadedArchives   : EnumProperty(name="LoadedArchives", items=LoadedArchives_callback, update=ChangeActiveArchive)
    # Settings
    MenuExpanded     : BoolProperty(default = False)
    ShowMeshes       : BoolProperty(name="Meshes", description = "Show Meshes", default = True)
    ShowTextures     : BoolProperty(name="Textures", description = "Show Textures", default = True)
    ShowMaterials    : BoolProperty(name="Materials", description = "Show Materials", default = True)
    # ShowAnimations   : BoolProperty(name="Animations", description = "Show Animations", default = False)
    ShowOthers       : BoolProperty(name="Other", description = "Show All Else", default = False)
    ImportMaterials  : BoolProperty(name="Import Materials", description = "导入材质,会同时导入引用的纹理并打包进Blend文件,否则创建ID占位符空材质。\n默认关闭，因为会增加导入耗时和文件体积，建议在需要研究材质贴图位时开启", default = False)
    ImportLods       : BoolProperty(name="Import LODs", description = "导入LODs", default = False)
    ImportGroup0     : BoolProperty(name="Import Group 0 Only", description = "仅导入第一个顶点组,忽略其他组", default = True)
    ImportCulling    : BoolProperty(name="Import Culling", description = "导入剔除网格", default = False)
    # ImportStatic     : BoolProperty(name="Import Static Meshes", description = "导入静态网格", default = False)
    # MakeCollections  : BoolProperty(name="Make Collections", description = "Make new collection when importing meshes", default = True)
    Force2UVs        : BoolProperty(name="Force 2 UV Sets", description = "强制至少2个UV集,某些材质需要此设置", default = True)
    Force1Group      : BoolProperty(name="Force 1 Group", description = "强制网格仅包含1个顶点组", default = True)
    AutoLods         : BoolProperty(name="Auto LODs", description = "根据LOD0自动生成LOD条目,不会实际减少网格质量", default = True)
    SaveBonePositions: BoolProperty(name="Save Animation Bone Positions", description = "保存动画中的骨骼位置 (可能会与添加动画冲突)", default = True)
    ImportArmature   : BoolProperty(name="Import Armatures", description = "导入网格的Armature", default = True)
    MergeArmatures   : BoolProperty(name="Merge Armatures", description = "将导入的Armature合并到选中的Armature", default = True)
    ParentArmature   : BoolProperty(name="Parent Armatures", description = "将导入的Armature设置为导入的网格的父对象", default = True)
    RemoveGoreMeshes : BoolProperty(name="Remove Gore Meshes", description = "自动删除所有使用断肢材质的顶点", default = True)
    shadervariablesUI : BoolProperty(name="Shader Variables UI", description = "显示着色器变量参数UI", default = True)
    LegacyWeightNames     : BoolProperty(name="Legacy Weight Names", description="使用旧版顶点组权重名称", default = False)
    GenerateRandomTextureIDs : BoolProperty(name="Generate Random Texture IDs", description = "保存材质时为导入的纹理生成随机ID，关闭将不改变ID。\n对于保存多个引用贴图相同只是材质参数不同的材质，可以关闭生成随机ID", default = True)
    IndependentPackagingMode : BoolProperty(
        name="独立封包模式",
        description="按当前选择区分身体与头盔，查找对应Archive内的Unit并生成基础组/差分组运行时清单",
        default=False,
    )
    IndependentIncludePhysics : BoolProperty(
        name="自动整合物理与姿态驱动",
        description=(
            "若共享工作骨架上存在 HD2PhysBoneTool 项目，则在保存时自动解析实际 Unit "
            "场景图，按需生成弹簧物理 hd2phys 与衣物姿态驱动 hd2pose，纯姿态项目也可导出；"
            "关闭会同时排除这两类资源，独立辅助骨使用的 rigbin 仍会自动生成"
        ),
        default=True,
    )
    IndependentProjectName : StringProperty(
        name="独立项目名称",
        description="随最终配套包保存，若MOD组名称留空则会沿用此项名称",
        default="独立护甲项目",
    )
    IndependentAuthorName : StringProperty(name="作者署名", default="", maxlen=80,
        description="可选，随最终配套包保存")
    IndependentAuthorHomepage : StringProperty(name="作者主页（可选）", default="", maxlen=512,
        description="HTTP/HTTPS 地址")
    IndependentPlanSummary : StringProperty(
        name="独立封包状态",
        default="尚未预检",
        options={'HIDDEN'},
    )
    # ShadeSmooth      : BoolProperty(name="Shade Smooth", description = "导入模型时平滑着色,开启此项将关闭自动平滑", default = True)
    # Search
    SearchField : StringProperty(default = "", description="搜索条目ID、友好名称或骨架状态机ID；名称不区分大小写")
    LuaPanel : BoolProperty(default=False)
    # add
    IsRenamePatch : BoolProperty(name="RenamePatch",default = False,description = "重命名patch")
    IsChangeOutPath : BoolProperty(name="ChangeOutPath",default = False,description = "修改输出路径")
    NewPatchName : StringProperty(name="NewPatchName",default = "")
    NewPatchOutPath : StringProperty(name="NewOutPath",default = "",subtype='DIR_PATH',update=update_abs_path)
    IsZipPatch : BoolProperty(name="ZipPatch",default = False,description = "压缩patch")
    debug_parent_mat : BoolProperty(name="Debug Parent Mat", description="调试用，打印父材质ID", default=False)

Hd2ToolPanelSettings.__annotations__.update(runtime_group_ui.SETTINGS_PROPERTIES)


class HellDivers2ToolsPanel(Panel):
    bl_label = f"HD2SDK AQ Edition {VERSION_TEXT}"
    bl_idname = "SF_PT_Tools"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Modding"
    bl_order = 0

    def draw_material_editor(self, Entry, layout, row):
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        scene = bpy.context.scene
        filepath = ""
        if Entry.IsLoaded:
            mat = Entry.LoadedData
            if mat.DEV_ShowEditor:
                ultra, template_name, rows, parameters = ultra_editor_view(mat, Entry.MaterialTemplate)
                custom = custom_material_editor_view(mat, bpy.data.materials.get(str(Entry.FileID)))
                if custom is not None:
                    template_name, rows, parameters, custom_names = custom
                else:
                    custom_names = {}
                if scene.Hd2ToolPanelSettings.debug_parent_mat:
                    print("parent mat:",GetEntryParentMaterialID(Entry))
                # Keep real storage indices for texture edits, just as for parameters.
                for i, ultra_label in rows:
                    t = mat.TexIDs[i]
                    row = layout.row(); row.separator(factor=2.0)
                    ddsPath = mat.DEV_DDSPaths[i]
                    if ddsPath != None: filepath = ddsPath
                    labels = TextureTypeLookup.get(template_name, ())
                    prefix = ultra_label + ": " if ultra_label is not None else labels[i] if i < len(labels) else ""
                    label = os.path.basename(filepath) if ddsPath != None else str(t)
                    row.label(text=prefix+label, icon='FILE_IMAGE')
                    props = row.operator("helldiver2.material_settex", icon='FILEBROWSER', text="")
                    props.object_id = str(Entry.FileID)
                    props.tex_idx = i
                #======
                row = layout.row(); row.separator(factor=2.0)
                # row.label(text="材质参数栏",icon='OPTIONS')
                row.prop(scene.Hd2ToolPanelSettings, "shadervariablesUI",
                icon="DOWNARROW_HLT" if scene.Hd2ToolPanelSettings.shadervariablesUI else "RIGHTARROW",
                icon_only=True, emboss=False, text=(f"着色器变量参数栏 | 自定义材质：{template_name}" if custom is not None
                    else f"着色器变量参数栏 | 材质模板：{template_name if template_name != None else '无'}"))
                if scene.Hd2ToolPanelSettings.shadervariablesUI:
                    row.prop(addon_prefs, "ShowshaderVariables_CN",text="")
                #=====
                if scene.Hd2ToolPanelSettings.shadervariablesUI:
                    for i, variable in parameters:
                        row = layout.row(); row.separator(factor=2.0)
                        split = row.split(factor=0.5)
                        row = split.column()
                        row.alignment = 'RIGHT'
                        name = variable.ID
                        if variable.name != "":
                            global Global_ShaderVariables_CN
                            name = variable.name
                            if addon_prefs.ShowshaderVariables_CN:
                                name = Global_ShaderVariables_CN.get(name, name)
                        if variable.ID in custom_names:
                            labels = custom_names[variable.ID]
                            name = labels[1 if addon_prefs.ShowshaderVariables_CN else 0]
                        row.label(text=f"{variable.klassName}: {name}", icon='OPTIONS')
                        row = split.column()
                        row.alignment = 'LEFT'
                        sections = len(variable.values)
                        if sections == 3: sections = 4 # add an extra for the color picker
                        row = row.split(factor=1/sections)
                        for j, value in enumerate(variable.values):
                            ShaderVariable = row.operator("helldiver2.material_shader_variable", text=str(round(value, 2)))
                            ShaderVariable.value = value
                            ShaderVariable.object_id = str(Entry.FileID)
                            ShaderVariable.variable_index = i
                            ShaderVariable.value_index = j
                        if len(variable.values) == 3:
                            ColorPicker = row.operator("helldiver2.material_shader_variable_color", text="", icon='EYEDROPPER')
                            ColorPicker.object_id = str(Entry.FileID)
                            ColorPicker.variable_index = i

    def draw_entry_buttons(self, box, row, Entry, PatchOnly):
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        if Entry.TypeID == UnitID:
            row.operator("helldiver2.archive_mesh_save", icon='FILE_BLEND', text="").object_id = str(Entry.FileID)
            row.operator("helldiver2.archive_mesh_import", icon='IMPORT', text="").object_id = str(Entry.FileID)
            if Global_TocManager.IsInPatch(Entry) and addon_prefs.DisplayRenameButton:
                props = row.operator("helldiver2.archive_entryrename", icon='TEXT', text="")
                props.object_id     = str(Entry.FileID)
                props.object_typeid = str(Entry.TypeID)
        elif Entry.TypeID == TexID:
            row.operator("helldiver2.texture_saveblendimage", icon='FILE_BLEND', text="").object_id = str(Entry.FileID)
            row.operator("helldiver2.texture_import", icon='IMPORT', text="").object_id = str(Entry.FileID)
        elif Entry.TypeID == MaterialID:
            row.operator("helldiver2.material_save", icon='FILE_BLEND', text="").object_id = str(Entry.FileID)
            row.operator("helldiver2.material_import", icon='IMPORT', text="").object_id = str(Entry.FileID)
            row.operator("helldiver2.material_showeditor", icon='MOD_LINEART', text="").object_id = str(Entry.FileID)
            self.draw_material_editor(Entry, box, row)
        elif Entry.TypeID == AnimationID:
            row.operator("helldiver2.archive_animation_save",icon='FILE_BLEND', text="")
            row.operator("helldiver2.archive_animation_import", icon="IMPORT", text="").object_id = str(Entry.FileID)
        elif Entry.TypeID == LuaID:
            row.operator("helldiver2.lua_export", icon='EXPORT', text="").object_id = str(Entry.FileID)
            row.operator("helldiver2.lua_import", icon='IMPORT', text="").object_id = str(Entry.FileID)

        if Global_TocManager.IsInPatch(Entry):
            props = row.operator("helldiver2.archive_removefrompatch", icon='FAKE_USER_ON', text="")
            props.object_id     = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)
        else:
            props = row.operator("helldiver2.archive_addtopatch", icon='FAKE_USER_OFF', text="")
            props.object_id     = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)
        if Entry.IsModified:
            props = row.operator("helldiver2.archive_undo_mod", icon='TRASH', text="")
            props.object_id     = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)
        if Global_TocManager.IsInPatch(Entry) and Global_TocManager.ActiveArchive and not Global_TocManager.ActiveArchive.GetEntry(Entry.FileID, Entry.TypeID) :
            props = row.operator("helldiver2.archive_removefrompatch", icon='X', text="")
            props.object_id     = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)

    def draw(self, context):
        layout = self.layout
        scene = bpy.context.scene
        addon_prefs = AQ_PublicClass.get_addon_prefs()
        # Draw Settings, Documentation and Spreadsheet
        row = layout.row()
        row.prop(scene.Hd2ToolPanelSettings, "MenuExpanded",
            icon="DOWNARROW_HLT" if scene.Hd2ToolPanelSettings.MenuExpanded else "RIGHTARROW",
            icon_only=True, emboss=False, text="Settings")
        row.operator("helldiver2.aq_githubweb", icon='URL', text="")
        row.operator("helldiver2.archive_spreadsheet", icon='INFO', text="")
        if scene.Hd2ToolPanelSettings.MenuExpanded:
            row = layout.row(); row.separator(); row.label(text="显示设置"); box = row.box(); row = box.grid_flow(columns=1)
            row.prop(scene.Hd2ToolPanelSettings, "ShowMeshes",text="显示网格")
            row.prop(scene.Hd2ToolPanelSettings, "ShowTextures",text="显示纹理")
            row.prop(scene.Hd2ToolPanelSettings, "ShowMaterials",text="显示材质")
            row.prop(addon_prefs, "ShowAnimations",text="显示动画")
            row.prop(addon_prefs, "ShowParticles",text="显示粒子")
            row.prop(scene.Hd2ToolPanelSettings, "ShowOthers",text="显示其他")
            row.prop(addon_prefs, "ShowArchivePatchPath",text="实时显示Archive和Patch路径")
            row.prop(addon_prefs,"Layout_search_New",text="显示搜索已知Archive为主的布局")
            row.prop(addon_prefs, "ShowQuickSwitch",text="显示快捷设置按钮")
            row.prop(addon_prefs, "ShowQuickTestButton",text="显示测试Mod按钮")
            row.prop(addon_prefs,"ShowZipPatchButton",text="显示打包Patch为Zip功能")
            row.prop(addon_prefs, "ShowOrdinaryModelConverter",text="显示普通替换模型转换为IAS Pacth")
            row.prop(addon_prefs,"DisplayRenameButton",text="显示重命名按钮")
            row.prop(addon_prefs,"ShowCleanArmorLegacy",text="显示清理普通护甲甲片/头盔配件功能")
            row = layout.row(); row.separator(); row.label(text="导入设置"); box = row.box(); row = box.grid_flow(columns=1)
            row.prop(scene.Hd2ToolPanelSettings, "ImportMaterials",text="导入材质")
            row.prop(scene.Hd2ToolPanelSettings, "ImportLods",text="导入Lods")
            row.prop(scene.Hd2ToolPanelSettings, "ImportGroup0",text="只导入Group 0")
            row.prop(addon_prefs,"DisplayFriendlyName_Mesh_Skel", text="在导入网格和骨架时赋予可读名称（如果有）")
            row.prop(addon_prefs, "MakeCollections",text="为每个物体创建集合")
            row.prop(scene.Hd2ToolPanelSettings, "ImportCulling",text="导入剔除网格")
            row.prop(addon_prefs, "ImportStatic",text="导入静态网格（无权重）")
            row.prop(scene.Hd2ToolPanelSettings, "RemoveGoreMeshes",text="删除断肢网格")
            row.prop(addon_prefs, "ShadeSmooth",text="导入模型时平滑着色")
            row.prop(addon_prefs, "tga_Tex_Import_Switch",text="开启TGA纹理导入")
            row.prop(addon_prefs, "png_Tex_Import_Switch",text="开启PNG纹理导入")
            row.prop(scene.Hd2ToolPanelSettings, "ParentArmature",text="父级Armature")
            row.prop(scene.Hd2ToolPanelSettings, "ImportArmature",text="导入Armature")
            row = layout.row(); row.separator(); row.label(text="导出设置"); box = row.box(); row = box.grid_flow(columns=1)
            row.prop(scene.Hd2ToolPanelSettings, "Force2UVs",text="强制使用2个UV通道")
            row.prop(scene.Hd2ToolPanelSettings, "Force1Group",text="强制使用1个权重组")
            row.prop(scene.Hd2ToolPanelSettings, "AutoLods",text="自动Lods")
            row.prop(scene.Hd2ToolPanelSettings, "SaveBonePositions",text="保存动画骨骼位置")
            row.prop(addon_prefs,"SaveUseAutoSmooth",text="保存网格时开启自动平滑")
            row = layout.row(); row.separator(); row.label(text="其他设置"); box = row.box(); row = box.grid_flow(columns=1)
            row.prop(scene.Hd2ToolPanelSettings, "LegacyWeightNames",text="旧权重名称")
            row.prop(scene.Hd2ToolPanelSettings, "GenerateRandomTextureIDs",text="生成随机纹理ID")
            row.prop(scene.Hd2ToolPanelSettings, "MergeArmatures",text="合并Armature")
            row.prop(addon_prefs, "CustomGamePath",text="自定义游戏文件目录")
            row.prop(addon_prefs, "ShowLuaMenu",text="显示Lua相关功能")
            row.prop(addon_prefs, "advanced_mode",text="附加功能")

            row = layout.row()
            row.separator()
            row.label(text=Global_gamepath)
            row = row.grid_flow(columns=1)
            row.operator("helldiver2.change_filepath", icon='FILEBROWSER',text="更改游戏data目录")
            row = layout.row()
            row.separator()
            row.label(text="缓存目录")
            row = row.grid_flow(columns=1)
            row.operator("helldiver2.open_cache_directory",text="打开缓存目录",icon='FILE_FOLDER')
            row = layout.row(); row.separator(); row.label(text="手动更新本地Archive列表"); box = row.box(); row = box.grid_flow(columns=1)
            row.operator("helldiver2.update_archivelist_cn", text="更新已知资产列表", icon='FILE_REFRESH')
            row = layout.row(); row.separator(); row.label(text="一键添加转移ID属性"); row = row.grid_flow(columns=1)
            row.operator("helldiver2.add_swaps_id_prop", text="添加转移自定义ID属性", icon='ADD')
            if addon_prefs.advanced_mode:
                row = layout.row(); row.alignment = 'CENTER';row.label(text="附加功能")
                row = layout.row();
                row.separator();
                row.label(text="解压导出Archive"); box = row.box(); row = box.grid_flow(columns=1)
                row.label(text="解压导出路径")
                row.prop(addon_prefs, "adv_decompress_path", text="")
                row.label(text="解压提取单个Archive")
                row.operator("helldiver2.decompress_slim_archive",text="解压导出单个Archive",icon="EXPORT")
                row = layout.row(); row.separator(); row.label(text="Archive列表导出"); box = row.box(); row = box.grid_flow(columns=1)
                row.label(text="Archive列表导出路径")
                row.prop(addon_prefs, "adv_full_package_list_export_path", text="")
                row.label(text="Archive列表导出路径")
                row.operator("helldiver2.export_archive_list",text="导出完整Archive列表",icon="EXPORT")
                row = layout.row(); row.separator(); row.label(text="调试用"); box = row.box(); row = box.grid_flow(columns=1)
                row.prop(scene.Hd2ToolPanelSettings, "debug_parent_mat",text="debug_parent_mat")
        # Draw Archive Import/Export Buttons
        if addon_prefs.ShowQuickSwitch:
            row = layout.row(); row = layout.row()
            row.alignment = 'CENTER'
            row.label(text="快捷设置")
            row = layout.row()
            row.prop(scene.Hd2ToolPanelSettings, "ImportLods",text="导入Lods")
            row.prop(addon_prefs, "ImportStatic",text="导入静态网格（无权重）")
            row.prop(scene.Hd2ToolPanelSettings, "AutoLods",text="自动Lods")
            box = layout.box()
            row = box.row()
            row.prop(
                scene.Hd2ToolPanelSettings,
                "IndependentPackagingMode",
                text="独立封包模式",
                icon='PACKAGE',
            )
            if not scene.Hd2ToolPanelSettings.IndependentPackagingMode:
                runtime_group_ui.draw_ordinary_converter(box, scene.Hd2ToolPanelSettings, addon_prefs)
            else:
                row = box.row()
                row.prop(scene.Hd2ToolPanelSettings, "IndependentProjectName", text="项目名称")
                box.prop(scene.Hd2ToolPanelSettings, "IndependentAuthorName")
                box.prop(scene.Hd2ToolPanelSettings, "IndependentAuthorHomepage")
                runtime_group_ui.draw_runtime_group(box, scene.Hd2ToolPanelSettings, addon_prefs)
                row = box.row()
                row.prop(
                    scene.Hd2ToolPanelSettings,
                    "IndependentIncludePhysics",
                    text="自动整合物理与姿态驱动",
                    icon='PHYSICS',
                )
                batch_settings = getattr(scene, "hd2bt_settings", None)
                if hasattr(batch_settings, "shape_key_export_mode"):
                    box.prop(batch_settings, "shape_key_export_mode")
                else:
                    box.label(text="导出形态键需启用 Batch 0.9.7 或更高版本", icon='INFO')
                box.label(text=_independent_selection_summary(context), icon='RESTRICT_SELECT_OFF')
                box.prop(addon_prefs, "AutoCleanArmor", text="保存时自动清理余下甲片")
                row = box.row(align=True)
                row.operator("helldiver2.independent_package_preflight", text="预检部位", icon='CHECKMARK')
                row.operator("helldiver2.independent_package_save", text="保存部位/差分", icon='FILE_TICK')
                row = box.row(align=True)
                row.operator("helldiver2.independent_armor_cleanup", text="清理余下甲片/配件", icon='MESH_DATA')
                row.operator("helldiver2.independent_material_pack_save", text="独立保存材质包", icon='MATERIAL')
                summary_prefix = '上次预检/保存：'
                summary_lines = split_plan_summary_lines(
                    scene.Hd2ToolPanelSettings.IndependentPlanSummary,
                    first_line_prefix=summary_prefix,
                )
                column = box.column(align=True)
                for index, summary_line in enumerate(summary_lines):
                    column.label(
                        text=(summary_prefix if index == 0 else '') + summary_line,
                        icon='INFO' if index == 0 else 'BLANK1',
                    )

        row = layout.row(); row = layout.row()
        row.operator("helldiver2.archive_import_default", icon= 'SOLO_ON', text="")
        if addon_prefs.Layout_search_New:
            row.operator("helldiver2.search_archives", icon= 'VIEWZOOM', text="搜索已知Archive")
        else:
            row.operator("helldiver2.archive_import", icon= 'IMPORT',text="载入Archive").is_patch = False

        row.operator("helldiver2.archive_unloadall", icon= 'FILE_REFRESH', text="")
        row = layout.row()
        row.prop(scene.Hd2ToolPanelSettings, "LoadedArchives", text="Archives")

        row.operator("helldiver2.archives_import_manual", icon= 'VIEWZOOM', text= "")
        if addon_prefs.Layout_search_New:
            row.operator("helldiver2.archive_import", icon= 'FILE_FOLDER',text="").is_patch = False
        else:
            row.operator("helldiver2.search_archives", icon= 'VIEWZOOM', text="")

        # Draw Patch Stuff
        row = layout.row(); row = layout.row()
        row.operator("helldiver2.archive_createpatch", icon= 'COLLECTION_NEW', text="新建Patch")
        row.operator("helldiver2.archive_export", icon= 'DISC', text="写入Patch")

        if addon_prefs.ShowQuickTestButton:
            row.operator("helldiver2.test_archive_export", icon= 'EXPORT', text="测试Mod")
        if addon_prefs.ShowZipPatchButton:
            row.operator("helldiver2.archive_zippatch_export",icon="EXPORT",text="导出为Zip")
        row.operator("helldiver2.patches_unloadall", icon= 'FILE_REFRESH', text="")

        row = layout.row()
        row.prop(scene.Hd2ToolPanelSettings, "Patches", text="Patches")
        # if len(Global_TocManager.Patches) > 0:
        #     Global_TocManager.SetActivePatchByName(scene.Hd2ToolPanelSettings.Patches)
        row.prop(scene.Hd2ToolPanelSettings,"IsRenamePatch",icon = "GREASEPENCIL",text="")
        row.prop(scene.Hd2ToolPanelSettings,"IsChangeOutPath",icon = "FOLDER_REDIRECT",text="")
        row.operator("helldiver2.archive_import", icon= 'IMPORT', text="").is_patch = True
        #-------------add------------

        # Get Display Data
        DisplayData = GetDisplayData()
        DisplayTocEntries = DisplayData[0]
        DisplayTocTypes   = DisplayData[1]
        DisplayTocArchivePath = DisplayData[2]
        DisplayTocPatchPath = DisplayData[3]

        DisplayTocPatchPath_add = DisplayData[4]

        if scene.Hd2ToolPanelSettings.IsRenamePatch:
            row = layout.row()
            row.label(text="重命名已经打开",icon="INFO")
            if scene.Hd2ToolPanelSettings.IndependentPackagingMode:
                row = layout.row()
                row.label(text="独立封包独立命名，不会遵循自定义命名",icon="ERROR")
            row = layout.row()
            row.operator("helldiver2.button_auto_rename_patch",text="自动重命名为基础资产的patch",icon="OUTLINER_DATA_GP_LAYER")
            row = layout.row()
            row.prop(scene.Hd2ToolPanelSettings, "NewPatchName", text="修改为 ")
        if scene.Hd2ToolPanelSettings.IsChangeOutPath:
            # PathSign = "\\"
            row = layout.row()
            row.label(text="修改Patch写入路径已经打开",icon="INFO")
            row = layout.row()
            row.prop(scene.Hd2ToolPanelSettings, "NewPatchOutPath", text="修改路径 ")

        if DisplayTocPatchPath_add != "": #首先判断是否载入patch
            box = layout.box()
            row = box.row()
            if scene.Hd2ToolPanelSettings.IsChangeOutPath: #判断是否打开自定义输出
                if scene.Hd2ToolPanelSettings.NewPatchOutPath != "": #判断是否有自定义路径输入，如果有
                    if scene.Hd2ToolPanelSettings.NewPatchName != "" and scene.Hd2ToolPanelSettings.IsRenamePatch: #判断是否打开重命名，如果打开
                        row.label(text=f"写入路径预览: {scene.Hd2ToolPanelSettings.NewPatchOutPath + scene.Hd2ToolPanelSettings.NewPatchName}",icon="INFO")
                    else: #没打开或者为空就使用原名称
                        row.label(text=f"写入路径预览: {scene.Hd2ToolPanelSettings.NewPatchOutPath + Global_TocManager.ActivePatch.Name}",icon="INFO")
                elif scene.Hd2ToolPanelSettings.NewPatchOutPath == "": #如果没有
                    if scene.Hd2ToolPanelSettings.NewPatchName != "" and scene.Hd2ToolPanelSettings.IsRenamePatch: #判断是否打开重命名，如果打开
                        row.label(text=f"写入路径预览: {os.path.join(os.path.dirname(DisplayTocPatchPath_add),scene.Hd2ToolPanelSettings.NewPatchName)}",icon="INFO")
                    else: #没自定义路径输入和没有重命名就使用原路径加原名称
                        row.label(text=f"写入路径预览: {DisplayTocPatchPath_add}",icon="INFO")
            else: #没打开自定义输出再判断是否使用重命名
                if scene.Hd2ToolPanelSettings.NewPatchName != "" and scene.Hd2ToolPanelSettings.IsRenamePatch:
                    row.label(text=f"写入路径预览: {os.path.join(os.path.dirname(DisplayTocPatchPath_add),scene.Hd2ToolPanelSettings.NewPatchName)}",icon="INFO")
                else:
                    row.label(text=f"写入路径预览: {DisplayTocPatchPath_add}",icon="INFO")

            if os.path.exists(Global_PatchBasePath) and not scene.Hd2ToolPanelSettings.IsZipPatch:
                box = layout.box()
                box.operator("helldiver2.open_patch_out_directory",text="打开Patch保存文件夹")
        else:
            pass
            # row = layout.row()
            # row.label(text="无Patch载入，无法预览写入路径",icon="ERROR")
        if addon_prefs.ShowLuaMenu:
            box = layout.box()
            row = box.row()
            row.prop(scene.Hd2ToolPanelSettings,"LuaPanel",icon="DOWNARROW_HLT" if scene.Hd2ToolPanelSettings.LuaPanel else "RIGHTARROW",
                icon_only=True, emboss=False, text="Lua Export / Import / Rebuild Boot Patch")
            if scene.Hd2ToolPanelSettings.LuaPanel:
                self.draw_lua_menu(box)
        if (not scene.Hd2ToolPanelSettings.IndependentPackagingMode
                and Global_TocManager.ActivePatch is not None and addon_prefs.ShowCleanArmorLegacy):
            row = layout.row()
            row.prop(addon_prefs,"ShowSingleArmor",text="忽略护甲污染")
            row.prop(addon_prefs,"CleanChestArmor",text="清理胸甲甲片")
            row = layout.row()
            row.operator_context = 'INVOKE_DEFAULT'
            row.operator("helldiver2.legacy_armor_cleanup",icon="MESH_DATA",text="清理普通护甲甲片/头盔配件")

        #---------------------------
        # Draw Archive Contents
        row = layout.row(); row = layout.row()
        title = "无Archive载入"
        if Global_TocManager.ActiveArchive != None:
            ArchiveID = Global_TocManager.ActiveArchive.Name
            name = GetArchiveNameFromID(ArchiveID)
            title = f"{name}    ID: {ArchiveID}"
        if Global_TocManager.ActivePatch != None and scene.Hd2ToolPanelSettings.PatchOnly:
            name = Global_TocManager.ActivePatch.Name
            title = f"Patch: {name}"
        row.prop(scene.Hd2ToolPanelSettings, "ContentsExpanded",
            icon="DOWNARROW_HLT" if scene.Hd2ToolPanelSettings.ContentsExpanded else "RIGHTARROW",
            icon_only=True, emboss=False, text= title)
        row.operator("helldiver2.copy_archive_id", icon='COPY_ID', text="")
        row.prop(scene.Hd2ToolPanelSettings, "PatchOnly", text="")


        # Draw Contents
        NewFriendlyNames = []
        NewFriendlyIDs = []
        if scene.Hd2ToolPanelSettings.ContentsExpanded:
            if len(DisplayTocEntries) == 0: return

            # Draw Toc Archive or Patch Path
            if addon_prefs.ShowArchivePatchPath:
                if scene.Hd2ToolPanelSettings.PatchOnly:
                    row = layout.row()
                    row.label(text=f"Patch路径：{DisplayTocPatchPath}",icon="INFO")
                else:
                    col = layout.column()
                    col.label(text=f"Archive路径：{DisplayTocArchivePath}")
                    if DisplayTocPatchPath != "":
                        col.label(text=f"Patch路径：{DisplayTocPatchPath}",icon="INFO")
                    else:
                        col.label(text="No Patch",icon="INFO")
            # Draw Search Bar
            row = layout.row(); row = layout.row()
            row.prop(scene.Hd2ToolPanelSettings, "SearchField", icon='VIEWZOOM', text="")

            DrawChain = []
            SearchEntries = [info for info in DisplayTocEntries
                             if EntryMatchesSearch(info[0], scene.Hd2ToolPanelSettings.SearchField)]
            for Type in DisplayTocTypes:
                bFound = any(info[0].TypeID == Type.TypeID for info in SearchEntries)
                if not bFound: continue

                # Get Type Icon
                type_icon = 'FILE'
                show = None
                global Global_Foldouts
                if Type.TypeID == UnitID:
                    type_icon = 'FILE_3D'
                    if not scene.Hd2ToolPanelSettings.ShowMeshes: continue
                elif Type.TypeID == TexID:
                    type_icon = 'FILE_IMAGE'
                    if not scene.Hd2ToolPanelSettings.ShowTextures: continue
                elif Type.TypeID == MaterialID:
                    type_icon = 'MATERIAL'
                    if not scene.Hd2ToolPanelSettings.ShowMaterials: continue
                elif Type.TypeID == AnimationID:  # 添加显示动画条目
                    type_icon = 'ARMATURE_DATA'
                    if not addon_prefs.ShowAnimations: continue
                elif Type.TypeID == ParticleID:
                    type_icon = 'PARTICLES'
                    if not addon_prefs.ShowParticles: continue
                elif scene.Hd2ToolPanelSettings.ShowOthers:
                    if Type.TypeID == BoneID: type_icon = 'BONE_DATA'
                    elif Type.TypeID == WwiseBankID:  type_icon = 'OUTLINER_DATA_SPEAKER'
                    elif Type.TypeID == WwiseDepID: type_icon = 'OUTLINER_DATA_SPEAKER'
                    elif Type.TypeID == WwiseStreamID:  type_icon = 'OUTLINER_DATA_SPEAKER'
                    elif Type.TypeID == WwiseMetaDataID: type_icon = 'OUTLINER_DATA_SPEAKER'
                    elif Type.TypeID == StateMachineID: type_icon = 'DRIVER'
                    elif Type.TypeID == StringID: type_icon = 'WORDWRAP_ON'
                    elif Type.TypeID == PhysicsID: type_icon = 'PHYSICS'
                else:
                    continue

                for section in Global_Foldouts:
                    if section[0] == str(Type.TypeID):
                        show = section[1]
                        break
                if show == None:
                    fold = False
                    if Type.TypeID == MaterialID or Type.TypeID == TexID or Type.TypeID == UnitID: fold = True
                    foldout = [str(Type.TypeID), fold]
                    Global_Foldouts.append(foldout)
                    PrettyPrint(f"Adding Foldout ID: {foldout}")

                fold_icon = "DOWNARROW_HLT" if show else "RIGHTARROW"
                # Draw Type Header
                box = layout.box(); row = box.row()
                typeName = GetTypeNameFromID(Type.TypeID)
                split = row.split()

                sub = split.row(align=True)
                sub.operator("helldiver2.collapse_section", text=f"{typeName}: {str(Type.TypeID)}", icon=fold_icon, emboss=False).type = str(Type.TypeID)
                # Skip drawling entries if section hidden
                if not show: continue

                row.operator("helldiver2.select_type", icon='RESTRICT_SELECT_OFF', text="").object_typeid = str(Type.TypeID)
                # Draw Add Material Button
                if typeName == "material": row.operator("helldiver2.material_add", icon='FILE_NEW', text="")

                # Draw Archive Entries
                col = box.column()
                for EntryInfo in SearchEntries:
                    Entry = EntryInfo[0]
                    PatchOnly = EntryInfo[1]
                    # Exclude entries that should not be drawn
                    if Entry.TypeID != Type.TypeID: continue
                    # Deal with friendly names
                    NameCacheKey = (Entry.FileID, Entry.TypeID)
                    if len(Global_TocManager.SavedFriendlyNameIDs) > len(DrawChain) and Global_TocManager.SavedFriendlyNameIDs[len(DrawChain)] == NameCacheKey:
                        FriendlyName = Global_TocManager.SavedFriendlyNames[len(DrawChain)]
                    else:
                        try:
                            FriendlyName = Global_TocManager.SavedFriendlyNames[Global_TocManager.SavedFriendlyNameIDs.index(NameCacheKey)]
                        except (ValueError, IndexError):
                            FriendlyName = GetFriendlyNameFromID(Entry.FileID, Entry.TypeID)
                    NewFriendlyNames.append(FriendlyName)
                    NewFriendlyIDs.append(NameCacheKey)


                    # Draw Entry
                    PatchEntry = Global_TocManager.GetEntry(int(Entry.FileID), int(Entry.TypeID))
                    PatchEntry.DEV_DrawIndex = len(DrawChain)

                    row = col.row(align=True); row.separator()
                    props = row.operator("helldiver2.archive_entry", icon=type_icon, text=FriendlyName, emboss=PatchEntry.IsSelected, depress=PatchEntry.IsSelected)
                    props.object_id     = str(Entry.FileID)
                    props.object_typeid = str(Entry.TypeID)
                    # Draw Entry Buttons
                    self.draw_entry_buttons(col, row, PatchEntry, PatchOnly)
                    # Update Draw Chain
                    DrawChain.append(PatchEntry)
            Global_TocManager.DrawChain = DrawChain
        Global_TocManager.SavedFriendlyNames = NewFriendlyNames
        Global_TocManager.SavedFriendlyNameIDs = NewFriendlyIDs
    def filter_entries_Animation(self, fileID):
        return ' '.join(str(state_machine_id) for state_machine_id in
                        sorted(Global_AnimationMapping.get(fileID, ())))

    def draw_lua_menu(self, layout):
        patch = Global_TocManager.ActivePatch

        if patch is None:
            layout.label(text="当前没有活动 Patch", icon='ERROR')
        else:
            layout.label(text=f"写入目标：{patch.Name}", icon='CHECKMARK')

        row = layout.row(align=True)
        row.operator(
            "helldiver2.lua_create_boot_template",
            text="创建扩展模板",
            icon='FILE_NEW',
        )
        row.operator(
            "helldiver2.lua_rebuild_boot",
            text="重建 Boot Patch",
            icon='FILE_REFRESH',
        )

        lua_entries = [
            entry
            for entry in Global_TocManager.SelectedEntries
            if entry is not None and entry.TypeID == LuaID
        ]
        if lua_entries:
            entry_ids = ",".join(str(entry.FileID) for entry in lua_entries)
            row = layout.row(align=True)
            row.operator(
                "helldiver2.lua_export",
                text=f"导出 Lua ({len(lua_entries)})",
                icon='EXPORT',
            ).object_id = entry_ids
            row.operator(
                "helldiver2.lua_import",
                text=f"导入 Lua ({len(lua_entries)})",
                icon='IMPORT',
            ).object_id = entry_ids
        else:
            layout.label(text="选中 Lua 条目后可在这里导入/导出", icon='INFO')

        info = layout.box()
        info.label(text="明文 Lua：导入时自动加头，导出时自动去头")
        info.label(text="LuaJIT：导出可编辑包装器、裸字节码和字符串报告")
        info.label(text="包装器保留原行为，但不是反编译出来的原始源码", icon='INFO')


class AQ_Modified_Credits(bpy.types.Panel):
    bl_order = 99
    bl_label = "作者"
    bl_idname = "AQ_PT_SDK_Credits"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Modding"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="魔改版作者：AQ_Echoo")
        col = box.column()
        col.operator(ButtonAQSDKGitHub.bl_idname, text="GitHub", icon="URL")
        col.operator(ButtonAQSDKBilibili.bl_idname, text="Bilibili", icon="URL")

class WM_MT_button_context(Menu):
    bl_label = "Entry Context Menu"

    def draw_entry_buttons(self, row, Entry):
        if not Entry.IsSelected:
            Global_TocManager.SelectEntries([Entry])

        # Combine entry strings to be passed to operators
        FileIDStr = ""
        TypeIDStr = ""
        for SelectedEntry in Global_TocManager.SelectedEntries:
            FileIDStr += str(SelectedEntry.FileID)+","
            TypeIDStr += str(SelectedEntry.TypeID)+","
        # Get common class
        AreAllMeshes    = True
        AreAllTextures  = True
        AreAllMaterials = True
        AreAllParticles = True
        AreAllXaml = True
        SingleEntry = True
        NumSelected = len(Global_TocManager.SelectedEntries)
        if len(Global_TocManager.SelectedEntries) > 1:
            SingleEntry = False
        for SelectedEntry in Global_TocManager.SelectedEntries:
            if SelectedEntry.TypeID == UnitID:
                AreAllTextures = False
                AreAllMaterials = False
                AreAllParticles = False
                AreAllXaml = False
            elif SelectedEntry.TypeID == TexID:
                AreAllMeshes  = False
                AreAllMaterials = False
                AreAllParticles = False
                AreAllXaml = False
            elif SelectedEntry.TypeID == MaterialID:
                AreAllTextures = False
                AreAllMeshes  = False
                AreAllParticles = False
                AreAllXaml = False
            elif SelectedEntry.TypeID == ParticleID:
                AreAllTextures = False
                AreAllMeshes  = False
                AreAllMaterials = False
                AreAllXaml = False
            elif SelectedEntry.TypeID == XamlID:
                AreAllTextures = False
                AreAllMeshes  = False
                AreAllMaterials = False
                AreAllParticles = False
            else:
                AreAllMeshes = False
                AreAllTextures = False
                AreAllMaterials = False
                AreAllParticles = False
                AreAllXaml = False
        AreAllLua = (
            len(Global_TocManager.SelectedEntries) > 0
            and all(
                selected_entry.TypeID == LuaID
                for selected_entry in Global_TocManager.SelectedEntries
            )
        )

        RemoveFromPatchName = "Remove From Patch" if SingleEntry else f"Remove {NumSelected} From Patch"
        AddToPatchName = "Add To Patch" if SingleEntry else f"Add {NumSelected} To Patch"
        ImportMeshName = "Import Mesh" if SingleEntry else f"Import {NumSelected} Meshes"
        ImportTextureName = "Import Texture" if SingleEntry else f"Import {NumSelected} Textures"
        ImportMaterialName = "Import Material" if SingleEntry else f"Import {NumSelected} Materials"
        ImportRawDumpName = "Import Raw Dump" if SingleEntry else f"Import {NumSelected} Raw Dumps"
        DumpObjectName = "Dump Object" if SingleEntry else f"Dump {NumSelected} Objects"
        SaveTextureName = "Save Blender Texture" if SingleEntry else f"Save Blender {NumSelected} Textures"
        SaveMaterialName = "Save Material" if SingleEntry else f"Save {NumSelected} Materials"
        UndoName = "Undo Modifications" if SingleEntry else f"Undo {NumSelected} Modifications"
        CopyName = "Copy Entry" if SingleEntry else f"Copy {NumSelected} Entries"

        # Draw seperator
        row.separator()
        row.label(text="---------- HellDivers2 ----------")

        # Draw copy button
        row.separator()
        props = row.operator("helldiver2.archive_copy", icon='COPYDOWN', text=CopyName)
        props.object_id     = FileIDStr
        props.object_typeid = TypeIDStr
        if len(Global_TocManager.CopyBuffer) != 0:
            row.operator("helldiver2.archive_paste", icon='PASTEDOWN', text="Paste "+str(len(Global_TocManager.CopyBuffer))+" Entries")
            row.operator("helldiver2.archive_clearclipboard", icon='TRASH', text="Clear Clipboard")
        if SingleEntry:
            props = row.operator("helldiver2.archive_duplicate", icon='DUPLICATE', text="Duplicate Entry")
            props.object_id     = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)
            props = row.operator("helldiver2.archive_duplicate_entries", icon='DUPLICATE', text="Duplicate Entries")
            props.object_id     = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)

        if Global_TocManager.IsInPatch(Entry):
            props = row.operator("helldiver2.archive_removefrompatch", icon='X', text=RemoveFromPatchName)
            props.object_id     = FileIDStr
            props.object_typeid = TypeIDStr
        else:
            props = row.operator("helldiver2.archive_addtopatch", icon='PLUS', text=AddToPatchName)
            props.object_id     = FileIDStr
            props.object_typeid = TypeIDStr

        # Draw import buttons
        # TODO: Add generic import buttons
        row.separator()
        if AreAllMeshes:
            row.operator("helldiver2.archive_mesh_import", icon='IMPORT', text=ImportMeshName).object_id = FileIDStr
        if AreAllTextures:
            row.operator("helldiver2.texture_import", icon='IMPORT', text=ImportTextureName).object_id = FileIDStr
            if SingleEntry:
                row.operator("helldiver2.texture_export", icon='EXPORT', text="Export Texture").object_id = str(Entry.FileID)
            else:
                row.operator("helldiver2.texture_batchexport", icon='EXPORT', text=f"Export {NumSelected} Textures").object_id = FileIDStr
        elif AreAllMaterials:
            row.operator("helldiver2.material_import", icon='IMPORT', text=ImportMaterialName).object_id = FileIDStr
        # Draw export buttons
        row.separator()
        props = row.operator("helldiver2.archive_object_dump_import", icon='PACKAGE', text=ImportRawDumpName)
        props.object_id     = FileIDStr
        props.object_typeid = TypeIDStr
        props = row.operator("helldiver2.archive_object_dump_export", icon='PACKAGE', text=DumpObjectName)
        props.object_id     = FileIDStr
        props.object_typeid = TypeIDStr
        # Draw dump import button
        # if AreAllMaterials and SingleEntry: row.operator("helldiver2.archive_object_dump_import", icon="IMPORT", text="Import Raw Dump").object_id = FileIDStr
        # Draw save buttons
        row.separator()
        if AreAllMeshes:
            if SingleEntry:
                row.operator("helldiver2.archive_mesh_save", icon='FILE_BLEND', text="Save Mesh").object_id = str(Entry.FileID)
            else:
              row.operator("helldiver2.archive_mesh_batchsave", icon='FILE_BLEND', text=f"Save {NumSelected} Meshes")
        elif AreAllTextures:
            row.operator("helldiver2.texture_saveblendimage", icon='FILE_BLEND', text=SaveTextureName).object_id = FileIDStr
            if SingleEntry:
                row.operator("helldiver2.texture_savefromdds", icon='IMAGE_REFERENCE', text="Save Texture From DDS").object_id = str(Entry.FileID)
        elif AreAllMaterials:
            row.operator("helldiver2.material_save", icon='FILE_BLEND', text=SaveMaterialName).object_id = FileIDStr
        elif AreAllXaml:
            row.operator("helldiver2.xaml_import", icon='WORKSPACE', text="Import XAML").object_id = FileIDStr
            row.operator("helldiver2.xaml_export", icon='WORKSPACE', text="Export XAML").object_id = FileIDStr
        elif AreAllLua:
            row.operator("helldiver2.lua_import", icon='IMPORT', text="导入 Lua").object_id = FileIDStr
            row.operator("helldiver2.lua_export", icon='EXPORT', text="导出 Lua").object_id = FileIDStr
        # Draw copy ID buttons
        if SingleEntry:
            row.separator()
            row.operator("helldiver2.copytest", icon='COPY_ID', text="Copy Entry ID").text = str(Entry.FileID)
            row.operator("helldiver2.copytest", icon='COPY_ID', text="Copy Type ID").text  = str(Entry.TypeID)
            row.operator("helldiver2.copytest", icon='COPY_ID', text="Copy Friendly Name").text  = GetFriendlyNameFromID(Entry.FileID, Entry.TypeID)
            if Global_TocManager.IsInPatch(Entry):
                props = row.operator("helldiver2.archive_entryrename", icon='TEXT', text="Rename")
                props.object_id     = str(Entry.FileID)
                props.object_typeid = str(Entry.TypeID)
        if Entry.IsModified:
            row.separator()
            props = row.operator("helldiver2.archive_undo_mod", icon='TRASH', text=UndoName)
            props.object_id     = FileIDStr
            props.object_typeid = TypeIDStr

        if SingleEntry:
            props = row.operator("helldiver2.archive_setfriendlyname", icon='WORDWRAP_ON', text="Set Friendly Name")
            props.object_id = str(Entry.FileID)
            props.object_typeid = str(Entry.TypeID)

    def draw(self, context):
        value = getattr(context, "button_operator", None)
        if type(value).__name__ == "HELLDIVER2_OT_archive_entry":
            layout = self.layout
            FileID = getattr(value, "object_id")
            TypeID = getattr(value, "object_typeid")
            self.draw_entry_buttons(layout, Global_TocManager.GetEntry(int(FileID), int(TypeID)))

#endregion

classes = (
    *runtime_group_ui.CLASSES,
    LoadArchiveOperator,
    PatchArchiveOperator,
    ImportStingrayMeshOperator,
    SaveStingrayMeshOperator,
    ImportStingrayAnimationOperator,
    SaveStingrayAnimationOperator,
    ImportXAMLOperator,
    ExportXAMLOperator,
    ImportLuaOperator,
    ExportLuaOperator,
    RebuildBootLuaOperator,
    CreateBootLuaTemplateOperator,
    ImportMaterialOperator,
    ImportTextureOperator,
    ExportTextureOperator,
    DumpArchiveObjectOperator,
    ImportDumpOperator,
    Hd2ToolPanelSettings,
    HellDivers2ToolsPanel,
    UndoArchiveEntryModOperator,
    AddUltraCullOperator,
    AddUltraTranslucentDepthCullOperator,
    AddMaterialOperator,
    SaveMaterialOperator,
    SaveTextureFromBlendImageOperator,
    ShowMaterialEditorOperator,
    SetMaterialTexture,
    SearchArchivesOperator,
    LoadArchivesOperator,
    ManuallyLoadArchivesOperator,
    SetBoneAnimatedOperator,
    AddHD2LightOperator,
    DecompressSlimPackage,
    ExportArchiveListOperator,
    CopyArchiveEntryOperator,
    PasteArchiveEntryOperator,
    ClearClipboardOperator,
    SaveTextureFromDDSOperator,
    HelpOperator,
    ArchiveSpreadsheetOperator,
    UnloadArchivesOperator,
    ArchiveEntryOperator,
    CreatePatchFromActiveOperator,
    AddEntryToPatchOperator,
    RemoveEntryFromPatchOperator,
    CopyTextOperator,
    BatchExportTextureOperator,
    BatchSaveStingrayMeshOperator,
    IndependentPackagePreflightOperator,
    IndependentPackageSaveOperator,
    IndependentMaterialPackSaveOperator,
    IndependentArmorCleanupOperator,
    LegacyArmorCleanupOperator,
    SelectAllOfTypeOperator,
    RenamePatchEntryOperator,
    DuplicateEntryOperator,
    DuplicateEntriesOperator,
    SetEntryFriendlyNameOperator,
    MaterialShaderVariableEntryOperator,
    MaterialShaderVariableColorEntryOperator,
    ButtonOpenCacheDirectory,
    ButtonAutoRenamePatch,
    ButtonOpenPatchOutDirectory,
    PatchArchiveTestOperator,
    ZipPatchArchiveOperator,
    DefaultLoadArchiveOperator,
    ChangeFilepathOperator,
    ButtonUpdateArchivelistCN,
    CopyArchiveIDOperator,
    EntrySectionOperator,
    ButtonAQGitHub,
    UnloadPatchesOperator,
    AddSwapsID_property,
    CopyCustomPropertyOperator,
    PasteCustomPropertyOperator,
    CopyDecimalIDOperator,
    AQ_Modified_Credits,
    ButtonAQSDKBilibili,
    ButtonAQSDKGitHub,
    SearchArmatureAnimationsOperator,
)

Global_TocManager = TocManager()

def register():
    LoadTypeHashes()
    LoadNameHashes()
    LoadArchiveHashes()
    LoadShaderVariables(Global_variablespath)
    LoadShaderVariables_CN(Global_variablesCNpath)
    LoadUpdateArchiveList_CN()
    InitializeConfig()
    LoadBoneHashes(Global_bonehashpath, Global_BoneNames)
    for cls in classes:
        bpy.utils.register_class(cls)
    Scene.Hd2ToolPanelSettings = PointerProperty(type=Hd2ToolPanelSettings)
    bpy.utils.register_class(WM_MT_button_context)
    addonPreferences.register()
    addon_updater_ops.register(bl_info)
    bpy.types.VIEW3D_MT_object_context_menu.append(CustomPropertyContext)
    bpy.types.VIEW3D_MT_armature_context_menu.append(CustomBoneContext)
    if not bpy.app.timers.is_registered(_forget_material_output_bindings):
        bpy.app.timers.register(_forget_material_output_bindings, first_interval=0.0)
    for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.save_pre):
        if _forget_material_output_bindings not in handlers:
            handlers.append(_forget_material_output_bindings)

def unregister():
    if bpy.app.timers.is_registered(_forget_material_output_bindings):
        bpy.app.timers.unregister(_forget_material_output_bindings)
    for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.save_pre):
        while _forget_material_output_bindings in handlers:
            handlers.remove(_forget_material_output_bindings)
    bpy.utils.unregister_class(WM_MT_button_context)
    del Scene.Hd2ToolPanelSettings
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    addonPreferences.unregister()
    addon_updater_ops.unregister()
    bpy.types.VIEW3D_MT_object_context_menu.remove(CustomPropertyContext)
    bpy.types.VIEW3D_MT_armature_context_menu.remove(CustomBoneContext)

if __name__=="__main__":
    register()
