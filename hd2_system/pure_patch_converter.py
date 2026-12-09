"""Build a standalone IAS Patch from SDK companions or an ordinary replacement."""
from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile


@contextmanager
def paired_output(target, overwrite):
    if target.suffix.lower() != '.zip':
        raise ValueError('纯 Patch 输出文件名需要以 .zip 结尾。')
    if target.exists() and not overwrite:
        raise ValueError('目标已存在，请另选文件名或在保存窗口确认覆盖')
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.hd2-pure-', dir=target.parent) as scratch:
        result = Path(scratch) / 'result.zip'
        try:
            yield result
        except BadZipFile as exc:
            raise ValueError(f'纯 Patch 转换失败，ZIP 文件损坏：{exc}') from exc
        except AssertionError as exc:
            raise ValueError(f'纯 Patch 转换失败，模型、骨表或资源格式校验未通过：{exc}') from exc
        if overwrite:
            os.replace(result, target)
        elif os.name == 'nt':
            os.rename(result, target)
        else:
            os.link(result, target)


def compile_paired(model, side, side_path, target, *, game_data):
    from .ias_pure.solver_export import export_paired
    export_paired(model, side, side_path, target, game_data=game_data)


def convert(model_zip, group_zip, destination, *, game_data=None):
    """Compile only the explicitly supplied model ZIP and disk companion group."""
    from .runtime_group_models import open_selected_models
    from .runtime_group_pure import CompanionReader, existing_group

    model_path = Path(model_zip).resolve()
    group = Path(group_zip).resolve()
    target = Path(destination).resolve()
    if not model_path.is_file() or not group.is_file() or model_path == group:
        raise ValueError('需要模型 Patch 包和对应的独立配套组文件。')
    with paired_output(target, False) as result:
        existing = existing_group(group)
        if existing is None:
            raise ValueError('IAS 压缩包根目录缺少 mod_group.json。请选择成品 .hd2irpack.zip。')
        _, files, members = existing
        with open_selected_models(members, grouped=True, model_zip=model_path) as model:
            compile_paired(model, CompanionReader(files), group, result, game_data=game_data)
    return target


def convert_ordinary(source, destination, *, game_data, overwrite=False):
    """Convert a single ordinary armor replacement into a verified F4 Patch ZIP."""
    import os
    import struct
    from numpy.linalg import LinAlgError
    from .ias_pure.ordinary import build_model
    from .ias_pure.ordinary_archive import open_model

    model = Path(source).resolve()
    target = Path(destination).absolute()
    if target.suffix.casefold() != ".zip":
        raise ValueError("纯 Patch 输出文件名需要以 .zip 结尾。")
    if model == target.resolve() or (target.exists() and model.exists() and target.samefile(model)):
        raise ValueError("纯 Patch 输出不能覆盖输入模型。")
    if target.exists() and not overwrite:
        raise FileExistsError(f"目标已存在，请另选文件名或确认覆盖：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix=".hd2-ordinary-", dir=target.parent) as scratch:
        result = Path(scratch) / "result.zip"
        try:
            with open_model(model) as archive:
                build_model(archive, game_data, result)
        except BadZipFile as exc:
            raise ValueError(f"模型 ZIP 文件无效：{exc}") from exc
        except (AssertionError, IndexError, struct.error, LinAlgError) as exc:
            raise ValueError(f"普通护甲转换失败，模型资源或骨骼绑定无效：{exc}") from exc
        if overwrite:
            os.replace(result, target)
        elif os.name == "nt":
            os.rename(result, target)
        else:
            os.link(result, target)
    return target
