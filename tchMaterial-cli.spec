# -*- mode: python ; coding: utf-8 -*-
"""无窗口系统可独立运行的命令行程序。"""

import sys
import sysconfig
from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata

name = "tchMaterial-cli"
windows = {}
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import StringFileInfo, load_version_info_from_text_file

    # 共用 GUI 的产品版本和版权，只替换命令行程序自身的文件标识。
    info = load_version_info_from_text_file("version_info.txt")
    fields = {"InternalName": name, "OriginalFilename": name + ".exe"}
    for block in info.kids:
        if isinstance(block, StringFileInfo):
            for table in block.kids:
                for field in table.kids:
                    if field.name in fields:
                        field.val = fields[field.name]
    windows = {"version": info, "icon": "src/tchmaterial_parser/assets/icon.ico"}

a = Analysis(
    ["src/cli.py"],
    pathex=["src"],
    datas=copy_metadata("tchMaterial-parser"),
    # pypdf 写入书签无需提取图片。封面、图标和窗口依赖只随桌面版分发。
    excludes=["tkinter", "_tkinter", "sv_ttk", "PIL"],
)
# 保留版本和许可证，排除安装工具写入的本机构建路径及缓存信息。
a.datas = [item for item in a.datas if Path(item[0]).name not in {"direct_url.json", "uv_cache.json"}]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name=name,
    console=True,
    upx=sysconfig.get_platform() == "win-amd64",
    upx_exclude=["python3t.dll"],
    **windows,
)
