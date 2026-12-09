"""Render an F4 cover with Windows imaging when Blender has no Pillow installation."""
import os
from pathlib import Path
import subprocess
import tempfile


def render(raw, name, header):
    with tempfile.TemporaryDirectory(prefix='hd2-cover-') as folder:
        work = Path(folder)
        (work / 'source').write_bytes(raw)
        system = Path(os.environ['SystemRoot'])
        ps = system / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        script = Path(__file__).with_name('render_cover.ps1')
        result = subprocess.run([str(ps), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                 '-File', str(script), str(work)],
                                capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise ValueError('Windows 无法读取或缩放配套的封面图片')
        preview = raw if name == 'icon.png' else (work / 'preview.png').read_bytes()
        return preview, header, (work / 'pixels').read_bytes()
