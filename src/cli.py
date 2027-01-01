# -*- coding: utf-8 -*-
"""命令行入口：供源码运行与 PyInstaller 控制台程序共用。"""

from tchmaterial_parser.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
