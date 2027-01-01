# -*- mode: python ; coding: utf-8 -*-
import sys
import sysconfig
from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

# sv-ttk 通过 Path(__file__).with_name() 加载主题文件，需把随包的 .tcl 与 .png 一并收集进来；图标文件是程序运行时读取的自有资源
runtime_assets = [
    (str(path), "tchmaterial_parser/assets")
    for path in Path("src/tchmaterial_parser/assets").glob("*") if path.suffix in {".png", ".ico"}
] # Windows 任务栏图标需要多尺寸的 .ico
data_files = collect_data_files("sv_ttk") + runtime_assets + copy_metadata("tchMaterial-parser")

a = Analysis(
    # 入口位于包外：PyInstaller 会把入口脚本当作 __main__ 分析，包内脚本的相对导入在此情形下不成立
    # pathex 指向 src/，使入口里的 import tchmaterial_parser 能被解析到
    ['src/main.py'],
    pathex=['src'],
    binaries=[],
    datas=data_files,
    # Pillow 的 _imagingtk 在非 Windows 平台通过 C 层动态导入此模块，PyInstaller 无法静态发现
    hiddenimports=["PIL._tkinter_finder"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# 保留版本和许可证，排除安装工具写入的本机构建路径及缓存信息。
a.datas = [item for item in a.datas if Path(item[0]).name not in {"direct_url.json", "uv_cache.json"}]
pyz = PYZ(a.pure)


if sys.platform == "darwin":
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='tchMaterial-parser',
        debug=False,
        bootloader_ignore_signals=False,
        strip=True,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )

    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name='tchMaterial-parser',
    )

    bundle_version = version("tchMaterial-parser")
    if bundle_version.count(".") == 1:
        bundle_version += ".0"
    app = BUNDLE(
        coll,
        name='tchMaterial-parser.app',
        icon='assets/logo.icns',
        bundle_identifier="io.github.happycola233.tchmaterial-parser",
        version=bundle_version,
        info_plist={"CFBundleVersion": bundle_version},
    )

else:
    windows = {}
    if sys.platform == "win32":
        windows = {"version": "version_info.txt", "icon": "src/tchmaterial_parser/assets/icon.ico"}
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name='tchMaterial-parser',
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=sysconfig.get_platform() == "win-amd64",
        # UPX 5.3.1 无法压缩这个转发库，保留原文件。
        upx_exclude=["python3t.dll"],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        **windows,
    )
