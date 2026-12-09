"""Open an existing IAS author declaration through Windows and a local authorized input."""
import json
import os
from pathlib import Path
import subprocess


def _local_reader():
    import winreg
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local')
    inputs = local / 'HD2BuildInputs'
    for variable, default in [('HD2_AUTHOR_KEY', 'author.key'), ('HD2_AUTHOR_READER', 'HD2AuthorReader.dll')]:
        path = Path(os.environ.get(variable) or inputs / default)
        if path.is_file():
            return path.resolve()
    installs = [local / 'Programs' / 'HD2IntegratedArmorSystem']
    subkey = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\{2EEBD062-0422-47DB-B026-2C4313F27A17}_is1'
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                installs.append(Path(winreg.QueryValueEx(key, 'InstallLocation')[0]))
        except OSError:
            pass
    for directory in installs:
        for leaf in ('app/HD2综合护甲系统.dll', 'HD2综合护甲系统.dll', 'HD2AuthorReader.dll'):
            path = directory / leaf
            if path.is_file():
                return path.resolve()
    raise ValueError('旧配套的加密署名需要 IAS 作者读取组件。可从原工程重新导出配套，或将 HD2_AUTHOR_READER 指向已有的 IAS 客户端 DLL。')


def open_legacy(envelope):
    # Use the released IAS reader's stdin/stdout contract whenever its .NET host is installed.
    # The current user's own SDK export receipts are checked before reaching this path.
    reader = Path(__file__).with_name('credit_reader') / 'CreditReader.exe'
    host = Path(os.environ['ProgramFiles']) / 'dotnet' / 'dotnet.exe'
    if reader.is_file() and host.is_file():
        result = subprocess.run([str(host), str(reader)], input=envelope, capture_output=True,
                                cwd=reader.parent, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        if not result.returncode:
            return json.loads(result.stdout)
        # Host framework missing. Keep supporting the separate authorized legacy installation.
        if result.returncode & 0xffffffff != 0x80008096:
            raise ValueError('官方 IAS 读取器无法读取此作者声明，请检查配套完整性。')
    env = os.environ.copy()
    env['HD2_INPUT_FILE'] = str(_local_reader())
    env['HD2_READER_SOURCE'] = str(Path(__file__).with_name('AuthorDeclaration.cs'))
    command = 'Add-Type -Path $env:HD2_READER_SOURCE; $plain=[HD2AuthorPrivate.Seal]::Decrypt($data,$env:HD2_INPUT_FILE)'
    script = ("$ErrorActionPreference='Stop'; $inputBytes=New-Object IO.MemoryStream; "
              "[Console]::OpenStandardInput().CopyTo($inputBytes); $data=$inputBytes.ToArray(); "
              + command + '; [Console]::OpenStandardOutput().Write($plain,0,$plain.Length)')
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([str(ps), '-NoProfile', '-NonInteractive', '-Command', script],
                            input=envelope, capture_output=True, env=env, timeout=30,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise ValueError('作者声明解密失败，请检查配套完整性及本机读取凭据')
    return json.loads(result.stdout)
