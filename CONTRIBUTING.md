# 贡献者指南

感谢您愿意帮助改进本项目。这个项目面向**真实用户**，请尽量让每一次提交都保持清晰、可验证，并尊重国家中小学智慧教育平台及相关权利人的资源版权。

## 开始之前

- 提交问题前请**搜索**已有 [Issue](https://github.com/happycola233/tchMaterial-parser/issues) 和 [Pull Request](https://github.com/happycola233/tchMaterial-parser/pulls)，避免重复讨论。
- 发现程序无法运行、下载失败或界面异常时，请提交 [**🐛 Bug 报告**](https://github.com/happycola233/tchMaterial-parser/issues/new?template=bug_report.yml)，并按模板补全相关信息，可以附上已遮盖个人信息的错误截图，以方便定位问题。
- 有新功能或改进建议时，请提交 [**✨ 功能建议**](https://github.com/happycola233/tchMaterial-parser/issues/new?template=feature_request.yml)，先说明您遇到的实际问题，再描述期望做法，这样更容易判断改动是否适合放进本项目。
- **不要**在 Issue、Pull Request、提交信息或代码等地方公开密码、Cookie、登录凭据、签名链接或包含这些信息的截图。

## 本地开发

请使用 **Python 3.10 或更高版本**。可在虚拟环境中做可编辑安装，修改源码后无需重复安装。更新依赖、入口或版本号后重新安装一次。

```sh
git clone https://github.com/happycola233/tchMaterial-parser.git
cd tchMaterial-parser
python -m venv .venv
```

Windows PowerShell 中运行 `.\.venv\Scripts\Activate.ps1`，Linux 和 macOS 中运行 `source .venv/bin/activate`。然后运行下面的命令。

```sh
python -m pip install -e . pytest flake8
python src/main.py
python src/cli.py --help
```

- 本工具的 GUI 使用 Tkinter。部分 Linux 发行版需要安装 Tk 和中文字体，例如在 Debian 或 Ubuntu 上运行 `sudo apt install python3-tk fonts-noto-cjk`。CLI 无需图形界面。
- 对于未加密 HLS 点播，本工具使用系统中的 `ffmpeg` 或通过 **设置**、`tchmaterial media install` 安装的本应用副本。媒体集成测试需要在 `PATH` 中同时提供 `ffmpeg` 和 `ffprobe`，使用本地生成的动态画面和静音音轨。更新可选组件时须核对各平台的发布来源、下载包和二进制文件的大小、SHA-256 及目标架构，验证取消和校验失败不会留下可执行文件。
- 临时输出可放在已忽略的 `.tmp/`。设置环境变量 `TCHMATERIAL_CACHE_DIR` 可隔离目录、封面缓存、视频合并组件和下载记录。登录配置独立存放，测试中必须模拟配置读写。

## 文件布局

| 要改的内容 | 入口 |
| --- | --- |
| 桌面交互、主线程调度 | [app.py](./src/tchmaterial_parser/app.py)、[ui/](./src/tchmaterial_parser/ui/) |
| 终端参数、日志和 JSON 格式 | [cli.py](./src/tchmaterial_parser/cli.py)，输出约定见 [命令行指南](./docs/cli.md) |
| 目录、年度、章节和页面链接 | [catalog.py](./src/tchmaterial_parser/catalog.py)、[library.py](./src/tchmaterial_parser/library.py)、[lessons.py](./src/tchmaterial_parser/lessons.py) |
| 缓存路径、统计、清理与封面缩略图 | [cache.py](./src/tchmaterial_parser/cache.py)、[covers.py](./src/tchmaterial_parser/covers.py) |
| 课时展开、选择源文件和画质 | [resolver.py](./src/tchmaterial_parser/resolver.py)、[api.py](./src/tchmaterial_parser/api.py)、[formats.py](./src/tchmaterial_parser/formats.py) |
| 批次、文件名、断线重试、视频封装 | [download/](./src/tchmaterial_parser/download/)、[staged_download.py](./src/tchmaterial_parser/staged_download.py) |
| 登录与请求边界 | [config.py](./src/tchmaterial_parser/config.py)、[auth.py](./src/tchmaterial_parser/auth.py)、[network.py](./src/tchmaterial_parser/network.py) |
| 发布检查和打包资源 | [updates.py](./src/tchmaterial_parser/updates.py)、[图标说明](./assets/README.md)、[工作流](./.github/workflows/) |

GUI 和 CLI 都通过 `resolver.resolve_many` 解析资源、`plan_downloads` 分配文件路径、`DownloadQueue` 执行下载。新增附件类型时先用最小响应样本验证文件识别和筛选，然后分别验证两个入口。Tk 控件只在主线程中访问，后台任务通过 `runtime.ui_call` 回传结果。

## 测试与检查

```sh
python -m pytest -rs
python -m flake8 src tests --count --select=E9,F63,F7,F82 --show-source --statistics
git diff --check
```

无桌面环境时可在 Linux 安装 Xvfb 后使用 `xvfb-run -a python -m pytest -rs`。检查跳过原因，尤其注意 Tk、FFmpeg 和不同操作系统的文件权限用例。CI 的静态检查主要拦截语法错误和未定义变量。

涉及平台接口的改动请参考 [公开接口核验笔记](./docs/platform.md)。在网页上核对教材年度、课时和文件种类。下载成功后再检查 PDF 页数、PPTX 内容、视频时长和音视频轨道。请将实际下载结果与本地合成样本分开记录。测试数据只保留必要字段，避免将原始响应、教材、视频、凭据和个人目录提交到仓库。

## 打包验证

改动入口、依赖、资源或构建配置时，请在本机验证构建。

```sh
python -m pip install pyinstaller
python -m PyInstaller ./tchMaterial-parser.spec
python -m PyInstaller ./tchMaterial-cli.spec
```

在 `dist/` 中启动桌面程序并检查图标、主题、选册和文件预览。从仓库目录外运行 CLI 的 `--version` 与 `--help`，再用一条公开页面检查 `inspect --json`。在干净虚拟环境中安装项目，确认图标、登录图解和两个入口都可用。

Windows x64 的发布任务会下载并校验 [UPX 5.3.1](https://github.com/upx/upx/releases/tag/v5.3.1)，压缩两个程序中的部分动态库。本机复现时可将同版本的 `upx.exe` 放在 `PATH` 中。未安装时仍可打包，生成的文件稍大。Windows Arm64、Linux 和 macOS 不使用 UPX。

### 维护者发布版本

1. 保持 `pyproject.toml` 和 `version_info.txt` 版本一致。推送代码后，在 GitHub 上给要发布的提交打标签，例如 `v5.0`。
2. 选这个标签，写好更新说明，点击 **Publish release**。也可以在发布页面同时创建标签。仅创建标签不会打包。
3. **Build & Release** 自动测试、构建，并把 Windows、Linux 和 macOS 的 x64、Arm64 桌面版及命令行版共 12 个文件和 `SHA256SUMS.txt` 添加到该版本。构建期间下载页会暂时只有源码。

为了在发布后添加附件，请保持仓库的 **不可变发布** 关闭。

- 上传中断后，在该次运行的 [Actions 记录](https://github.com/happycola233/tchMaterial-parser/actions/workflows/build-release.yml) 中点 **Re-run failed jobs**。构建产物会保留 7 天，期间可以复用原文件补传。
- 如果这个版本还没有附件，也可以手动运行 **Build & Release**，填入使用这套构建配置的已发布标签。手动运行会重新打包，即便源码相同，时间戳也可能让新文件的校验值不同。
- 同名附件只有上传完成且 SHA-256 一致时才会跳过。遇到未传完的附件或校验值不一致时，工作流会停下，已有附件不会被覆盖或删除。

## 代码与文案约定

- 本工具在设计上支持 Windows、Linux、macOS 操作系统，编写代码时应确保**跨平台兼容性**。
- 本程序同时具有 GUI 和 CLI 两套界面，它们**共用一套业务逻辑**，应当**保持行为一致**。
- 命名要**准确表达意图**。重命名变量、函数或模块时，请**同步更新**相关引用。
- 意图不明显的业务逻辑可以添加**简洁中文注释**。能从代码本身读懂的内容一般不需要注释。
- 不要为了理论上不可能发生的内部状态添加复杂兜底逻辑，校验应主要放在用户输入、文件系统、网络请求、外部 API 等**系统边界**。
- 涉及 UI 的改动，需要同时检查**浅色模式与深色模式**、**高 DPI**、**窗口缩放**、滚动条和键盘操作等场景。
- 界面文案应直接面向**普通用户**，避免出现描述需求、规则或适用条件本身的元语言。
- 修改代码后，确保代码中**未出现明文 Access Token 等敏感信息**，且已执行**必要的测试与检查**。
