"""SDK companion group and pure Patch export controls."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sys
import uuid

import bpy
from bpy.props import BoolProperty, CollectionProperty, IntProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ExportHelper, ImportHelper

from .runtime_group import write_group
from .runtime_group_paths import absolute_path, output_path, validate_inputs
from .runtime_group_pure import write_pure_group
from . import saved_package_context


def _absolute(value):
    return absolute_path(value, bpy.path.abspath)


def _game_data():
    sdk = sys.modules.get(__package__.rpartition('.')[0])
    return getattr(sdk, 'Global_gamepath', '')


@contextmanager
def _wait_cursor(window):
    if window:
        window.cursor_modal_set('WAIT')
    try:
        yield
    finally:
        if window:
            window.cursor_modal_restore()


def _pure_mode(operator, context):
    if getattr(operator, 'browser_invoked', False):
        return operator.pure_patch
    return context.scene.Hd2ToolPanelSettings.IndependentRuntimeGroupPurePatch


def _normalize_setting(name):
    def update(settings, _context):
        value = getattr(settings, name)
        normalized = _absolute(value)
        if value != normalized:
            setattr(settings, name, normalized)
    return update


# Plain strings plus dedicated browser buttons intentionally avoid Blender's
# built-in path picker (which may store relative paths and cannot fill both rows).
SETTINGS_PROPERTIES = {
    'IndependentRuntimeGroupExpanded': BoolProperty(name='合并 Mod 配套组', default=False),
    'IndependentRuntimeGroupPurePatch': BoolProperty(
        name='合并为纯 Patch', default=True,
        description='自动查找与配套对应的模型 Patch，输出可直接安装的纯 Patch ZIP\n若配套中包含形态键，请将独立材质 Patch 放在模型旁或同一模型 ZIP 中'),
    'IndependentRuntimeGroupArmoryPreview': BoolProperty(
        name='导出军械库模型预览', default=False,
        description='在军械库中预览替换后的模型。关闭时则展示原版军械库模型，F4 封面和游戏内幻化仍可用。\n建议不导出，游戏带有预览资源限制，超出限制会使游戏崩溃'),
    'IndependentRuntimeGroupPathA': StringProperty(
        name='配套文件 1', update=_normalize_setting('IndependentRuntimeGroupPathA')),
    'IndependentRuntimeGroupPathB': StringProperty(
        name='配套文件 2', update=_normalize_setting('IndependentRuntimeGroupPathB')),
    'IndependentOrdinaryModelPath': StringProperty(
        name='普通替换模型', subtype='FILE_PATH',
        description='选择普通替换模型 ZIP、Patch 主文件，或填写模型目录'),
    'IndependentRuntimeGroupName': StringProperty(name='Mod 组名称', maxlen=80,
        description='可选，随最终配套包保存，若留空则沿用独立项目名称'),
    'IndependentRuntimeGroupIcon': StringProperty(name='Mod 组图标（可选）', subtype='FILE_PATH',
        description='显示在面板中的预览图，静态 PNG 或 JPG/JPEG'),
}


def draw_ordinary_converter(layout, settings, addon_prefs):
    if not addon_prefs.ShowOrdinaryModelConverter:
        return
    row = layout.row(align=True)
    row.prop(settings, 'IndependentOrdinaryModelPath')
    row.operator('helldiver2.ordinary_pure_patch', text='转为纯 Patch')


def draw_runtime_group(layout, settings, addon_prefs):
    box = layout.box()
    expanded = settings.IndependentRuntimeGroupExpanded
    box.prop(settings, 'IndependentRuntimeGroupExpanded', emboss=False,
             icon='TRIA_DOWN' if expanded else 'TRIA_RIGHT')
    if not expanded:
        return
    hint = '可选择一套已合并的配套，或双选身体和头盔' if settings.IndependentRuntimeGroupPurePatch else '双选身体和头盔配套，顺序不限'
    box.label(text=hint, icon='INFO')
    for index, name in enumerate(('IndependentRuntimeGroupPathA', 'IndependentRuntimeGroupPathB')):
        row = box.row(align=True)
        row.prop(settings, name)
        row.operator('helldiver2.independent_runtime_group_pick', text='', icon='FILE_FOLDER').slot = index
    box.prop(settings, 'IndependentRuntimeGroupName')
    box.prop(settings, 'IndependentRuntimeGroupIcon')
    row = box.row(align=True)
    row.prop(settings, 'IndependentRuntimeGroupPurePatch')
    if settings.IndependentRuntimeGroupPurePatch:
        box.prop(settings, 'IndependentRuntimeGroupArmoryPreview')
    row = box.row(align=True)
    row.operator('helldiver2.independent_runtime_group', text='合并 Mod 配套组', icon='PACKAGE')
    if settings.IndependentRuntimeGroupPurePatch:
        draw_ordinary_converter(box, settings, addon_prefs)


class IndependentRuntimeGroupPickOperator(Operator, ImportHelper):
    bl_idname = 'helldiver2.independent_runtime_group_pick'
    bl_label = '选择独立配套 ZIP'
    bl_description = '选一个文件填入当前路径栏；同时选两个文件填入两栏，身体或头盔顺序不限'
    filter_glob: StringProperty(default='*.zip', options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    directory: StringProperty(subtype='DIR_PATH')
    slot: IntProperty(default=0, min=0, max=1, options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        settings = context.scene.Hd2ToolPanelSettings
        self.filepath = getattr(settings, ('IndependentRuntimeGroupPathA', 'IndependentRuntimeGroupPathB')[self.slot])
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            paths = [_absolute(os.path.join(self.directory, row.name)) for row in self.files]
            if not paths and self.filepath:
                paths = [_absolute(self.filepath)]
            if len(paths) not in (1, 2):
                raise ValueError('请一次选择一个或两个配套文件；超过两个不会修改路径栏')
            paths = validate_inputs(paths, count=len(paths))
            settings = context.scene.Hd2ToolPanelSettings
            # Validate every selection before touching either field.
            names = ('IndependentRuntimeGroupPathA', 'IndependentRuntimeGroupPathB')
            if len(paths) == 1:
                setattr(settings, names[self.slot], paths[0])
            else:
                for name, path in zip(names, paths):
                    setattr(settings, name, path)
            return {'FINISHED'}
        except (ValueError, OSError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class IndependentRuntimeGroupOperator(Operator, ExportHelper):
    bl_idname = 'helldiver2.independent_runtime_group'
    bl_label = '合并 Mod 配套组'
    bl_description = '根据面板开关导出纯 Patch 或运行时配套组，在下一窗口指定输出文件名'
    filename_ext = '.zip'
    filter_glob: StringProperty(default='*.zip', options={'HIDDEN'})
    input_a: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    input_b: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    group_name: StringProperty(name='Mod 组名称', maxlen=80)
    # Only an invoked file browser may authorize overwrite via its native prompt.
    browser_invoked: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})
    pure_patch: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    export_armory_preview: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def check(self, context):
        normalized = output_path(_absolute(self.filepath), pure_patch=_pure_mode(self, context))
        if normalized == self.filepath:
            return False
        self.filepath = normalized
        return True

    def invoke(self, context, event):
        settings = context.scene.Hd2ToolPanelSettings
        self.pure_patch = settings.IndependentRuntimeGroupPurePatch
        self.export_armory_preview = settings.IndependentRuntimeGroupArmoryPreview
        try:
            paths = validate_inputs([
                _absolute(settings.IndependentRuntimeGroupPathA),
                _absolute(settings.IndependentRuntimeGroupPathB)], count=None if self.pure_patch else 2)
            self.input_a = paths[0]
            self.input_b = paths[1] if len(paths) > 1 else ''
        except (ValueError, OSError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        self.group_name = (settings.IndependentRuntimeGroupName.strip() or
                           settings.IndependentProjectName.strip() or 'Mod 配套组')
        leaf = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', self.group_name).rstrip('. ') or 'Mod 配套组'
        if self.pure_patch:
            leaf += '_纯Patch'
        self.filepath = output_path(os.path.join(os.path.dirname(self.input_a), leaf), pure_patch=self.pure_patch)
        self.check_existing = True
        self.browser_invoked = True
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            settings = context.scene.Hd2ToolPanelSettings
            pure = _pure_mode(self, context)
            if self.browser_invoked:
                values = (self.input_a, self.input_b)
            else:
                values = (self.input_a or settings.IndependentRuntimeGroupPathA,
                          self.input_b or settings.IndependentRuntimeGroupPathB)
            paths = validate_inputs([_absolute(value) for value in values], count=None if pure else 2)
            if not self.filepath.strip():
                raise ValueError('请指定输出 ZIP 路径')
            requested = _absolute(self.filepath)
            if os.path.normcase(os.path.realpath(requested)) in {os.path.normcase(os.path.realpath(p)) for p in paths}:
                raise ValueError('输出路径不能覆盖输入配套文件')
            target = output_path(requested, pure_patch=pure)
            # If an execute caller bypassed check(), do not overwrite a different
            # normalized target than the one the file browser confirmed.
            overwrite = self.browser_invoked and self.check_existing and target == self.filepath
            identity = context.scene.get('HD2IR_RuntimeGroupId') or uuid.uuid4().hex
            name = self.group_name.strip() or settings.IndependentRuntimeGroupName.strip() or settings.IndependentProjectName.strip() or 'Mod 配套组'
            options = dict(identity=identity, name=name, overwrite=overwrite,
                           icon_path=_absolute(settings.IndependentRuntimeGroupIcon))
            morph_status = ''
            warnings = ()

            def report_morph(morph, issues):
                nonlocal morph_status, warnings
                warnings = issues
                if morph:
                    morph_status = f"已转换形态键（{len(morph['profiles'])} 个部件，{len(morph['channels'])} 个通道）"
                else:
                    morph_status = '形态键未启用，已保留原外观'

            if pure:
                options['morph_report'] = report_morph
                options['export_armory_preview'] = (self.export_armory_preview if self.browser_invoked
                                                    else settings.IndependentRuntimeGroupArmoryPreview)
                raw = context.scene.get(saved_package_context.SCENE_PROPERTY, '')
                scene_name = settings.IndependentRuntimeGroupName.strip()
                suggested = scene_name or settings.IndependentProjectName.strip() or 'Mod 配套组'
                override = self.group_name.strip() or scene_name
                if self.browser_invoked and not scene_name and override == suggested:
                    override = ''
                with _wait_cursor(context.window):
                    manifest = write_pure_group(paths, target, locators=raw, game_data=_game_data(),
                                                existing_name=override, **options)
            else:
                manifest = write_group(paths, target, **options)
            if manifest.get('id', identity) == identity:
                context.scene['HD2IR_RuntimeGroupId'] = identity
            kind = '纯 Patch' if pure else '运行时配套组'
            result = f"已将 {len(manifest['members'])} 套配套导出为{kind}：{target}"
            if morph_status:
                result += '。' + morph_status
            if warnings:
                result += f'。有 {len(warnings)} 项跳过，详见系统控制台。{warnings[0]}'
            self.report({'WARNING'} if warnings else {'INFO'}, result)
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class OrdinaryPurePatchOperator(Operator, ExportHelper):
    bl_idname = 'helldiver2.ordinary_pure_patch'
    bl_label = '普通替换模型转纯 Patch'
    bl_description = '将直接替换原版身体或头盔的模型转换为纯 Patch，无需 IAS 配套'
    filename_ext = '.zip'
    filter_glob: StringProperty(default='*.zip', options={'HIDDEN'})
    model_path: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    browser_invoked: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    def source(self, context):
        value = self.model_path or context.scene.Hd2ToolPanelSettings.IndependentOrdinaryModelPath
        if not value.strip():
            raise ValueError('请选择普通替换模型 ZIP、Patch 主文件或模型目录')
        source = Path(_absolute(value))
        if not source.exists():
            raise ValueError(f'模型路径不存在：{source}')
        return source

    def invoke(self, context, event):
        try:
            source = self.source(context)
        except (ValueError, OSError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        self.model_path = str(source)
        name = source.name if source.is_dir() else source.stem
        self.filepath = str(source.parent / ((name or '普通替换模型') + '_纯Patch.zip'))
        self.browser_invoked = True
        self.check_existing = True
        return ExportHelper.invoke(self, context, event)

    def check(self, _context):
        path = output_path(_absolute(self.filepath), pure_patch=True)
        if self.filepath == path:
            return False
        self.filepath = path
        return True

    def execute(self, context):
        from .pure_patch_converter import convert_ordinary
        try:
            source = self.source(context)
            if not self.filepath.strip():
                raise ValueError('请指定输出 ZIP 路径')
            target = output_path(_absolute(self.filepath), pure_patch=True)
            overwrite = self.browser_invoked and self.check_existing and target == self.filepath
            with _wait_cursor(context.window):
                convert_ordinary(source, target, game_data=_game_data(), overwrite=overwrite)
            self.report({'INFO'}, f'普通替换模型已转为纯 Patch：{target}')
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


CLASSES = (IndependentRuntimeGroupPickOperator, IndependentRuntimeGroupOperator, OrdinaryPurePatchOperator)
