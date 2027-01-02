<div align="center">

<img src="./assets/logo.png" alt="tchMaterial-parser Logo" width="104" />

# tchMaterial-parser

**[国家中小学智慧教育平台](https://basic.smartedu.cn/) 教学资源下载工具**

支持批量下载电子课本和配套音频，也可按课时下载视频、课件和教案。

[![GitHub Release](https://img.shields.io/github/v/release/happycola233/tchMaterial-parser?style=flat-square&color=4c8bf5&logo=github)](https://github.com/happycola233/tchMaterial-parser/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/happycola233/tchMaterial-parser/total?style=flat-square&color=4c8bf5&label=downloads)](https://github.com/happycola233/tchMaterial-parser/releases)
[![Stars](https://img.shields.io/github/stars/happycola233/tchMaterial-parser?style=flat-square&color=f5a623)](https://github.com/happycola233/tchMaterial-parser/stargazers)
[![Python Version](https://img.shields.io/badge/Python-3.10+-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey?style=flat-square)](https://github.com/happycola233/tchMaterial-parser/releases)
[![License](https://img.shields.io/badge/License-MIT-green.svg?style=flat-square)](LICENSE)

[![Trendshift](https://trendshift.io/api/badge/repositories/13774)](https://trendshift.io/repositories/13774)

感谢每一位使用者与贡献者，本项目于 2025 年 5 月登上 **GitHub Trending 总榜第 3 名**（单日新增约 400 Stars），并获得 [**Trendshift Python 日榜第 3 名**](https://trendshift.io/repositories/13774) 🎉

[**📥 下载桌面版**](#-下载与安装) · [工具特点](#-工具特点) · [快速开始](#%EF%B8%8F-快速开始) · [按课时备课](#-按课时备课) · [下载管理](#-下载管理) · [命令行](./docs/cli.md) · [常见问题](#-常见问题) · [反馈问题](https://github.com/happycola233/tchMaterial-parser/issues)

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/images/main_dark.png" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/images/main.png" />
  <img src="./docs/images/main.png" alt="电子教材封面视图，已勾选小学语文一年级上册和下册" />
</picture>

## ✨ 工具特点

- 按学段、学科、版本和年级查找教材，支持 **封面和列表** 两种视图。同一册有多个年份时，可以选择其中一版，也可以同时下载多版。
- 在 **自主学习** 和 **教师备课** 中按单元、课文和课时选择资料。课本、听力、视频、课件和教案可以一起下载。
- 下载前可以核对文件名、格式和大小，按需筛选。教材 PDF 支持 **章节书签**，打开后可以从书签栏直接跳到对应章节。
- **下载管理** 支持查看进度和速度、暂停、继续和重试。再次下载时，默认跳过已确认相同的文件。
- 桌面版支持 Windows、macOS 和 Linux，适配高分屏，支持深浅色主题。也可以用 [命令行版](./docs/cli.md) 批量处理链接。

## 📥 下载与安装

[桌面版](#github-releases) · [WinGet](#winget) · [Arch 用户软件仓库（AUR）](#arch-用户软件仓库aur) · [从源码运行](#从源码运行) · [命令行版](./docs/cli.md)

### GitHub Releases

下表列出了 [最新正式版](https://github.com/happycola233/tchMaterial-parser/releases/latest) 的下载链接。请根据电脑的系统和处理器选择对应版本，无需安装 Python。

| 系统 | 下载桌面版 | 怎样打开 |
| --- | --- | --- |
| Windows | [Intel / AMD（x64）](https://github.com/happycola233/tchMaterial-parser/releases/latest/download/tchMaterial-parser-windows-x64.exe) · [Arm64](https://github.com/happycola233/tchMaterial-parser/releases/latest/download/tchMaterial-parser-windows-arm64.exe) | 双击下载的 `.exe` 文件 |
| macOS | [Apple 芯片](https://github.com/happycola233/tchMaterial-parser/releases/latest/download/tchMaterial-parser-mac-arm64.zip) · [Intel 芯片](https://github.com/happycola233/tchMaterial-parser/releases/latest/download/tchMaterial-parser-mac-x64.zip) | 解压后打开应用 |
| Linux | [x64](https://github.com/happycola233/tchMaterial-parser/releases/latest/download/tchMaterial-parser-linux-x64) · [Arm64](https://github.com/happycola233/tchMaterial-parser/releases/latest/download/tchMaterial-parser-linux-arm64) | 给文件添加执行权限后运行 |

不确定 Windows 电脑该选哪个？打开 **设置 → 系统 → 关于**，找到 [系统类型](https://support.microsoft.com/zh-cn/windows/experience/find-information-about-your-windows-device) 一栏。显示 “基于 x64 的处理器” 就选 **x64**，显示 “基于 ARM 的处理器” 就选 **Arm64**。

如果 macOS 提示无法验证开发者，请参考 [Apple 的打开应用指南](https://support.apple.com/zh-cn/102445)。在 Linux 上，下载后在文件所在目录打开终端，以 x64 版为例，先运行 `chmod +x tchMaterial-parser-linux-x64`，再运行 `./tchMaterial-parser-linux-x64`。

需要在终端或脚本中使用时，请从 [GitHub Releases](https://github.com/happycola233/tchMaterial-parser/releases/latest) 下载文件名以 `tchMaterial-cli` 开头的 [命令行版](./docs/cli.md)。以 `tchMaterial-parser` 开头的是桌面版。

### WinGet

Windows 用户可以通过 WinGet 安装桌面版。在 PowerShell 或命令提示符中运行以下命令。

```powershell
winget install happycola233.tchMaterial-parser
```

感谢 [@PtJade-Ceramic](https://github.com/PtJade-Ceramic) 在 [#64](https://github.com/happycola233/tchMaterial-parser/issues/64) 中提出的建议。

### Arch 用户软件仓库（AUR）

Arch Linux 用户可以从 [Arch 用户软件仓库](https://aur.archlinux.org/packages/tchmaterial-parser) 安装。使用 yay 时，安装命令如下。

```sh
yay -S tchmaterial-parser
```

感谢 [@iamzhz](https://github.com/iamzhz) 为本项目制作 [AUR 发行包](https://github.com/happycola233/tchMaterial-parser/issues/26)。

WinGet 和 AUR 的版本可能与 GitHub 最新正式版不同。

### 从源码运行

安装 Python 3.10 或更高版本和 Tk 后，在项目根目录依次运行以下命令。

```sh
python -m pip install .
python src/main.py
```

开发环境配置、测试和打包方法见 [贡献者指南](./CONTRIBUTING.md#本地开发)。

## 🛠️ 快速开始

### 📖 选择要下载的资料

打开程序，在左侧选择栏目。可以一次勾选多册课本、多个课时，切换栏目会保留之前的勾选。

| 需要什么 | 在哪里选 | 怎么选 |
| --- | --- | --- |
| 课本 PDF、配套音频 | **电子教材** | 搜索书名，或按学段、学科等条件筛选，勾选需要的课本。只要 PDF 时，取消勾选右下角的 **配套音频**。 |
| 课程视频和随课资料 | **自主学习** | 打开教材，展开单元和课文，勾选需要的课时。 |
| 课件、教案或练习 | **教师备课** | 打开教材，按章节查找资料，勾选需要的附件。 |

同一册课本有多个年份时，点封面左上角的版本按钮，可以同时勾选多个年份。详见 [选教材和课件图解](./docs/desktop.md)。

<details>
<summary>已经在官网找到了教材或课程？也可以用链接添加</summary>

在官网打开需要的教材或课程，复制浏览器地址栏里的网址。回到下载工具，点 **添加链接**，粘贴网址后点 **添加**。一次添加多个网址时，每行填一个。

通过链接添加的资源会和直接勾选的资源一起出现在左下角的 **已选** 列表里。

</details>

### 🚀 确认文件并下载

1. 点 **预览文件**，查看每册课本或每个课时包含哪些文件。默认全部勾选，点文件名前的方框可以取消勾选。
2. 确认 **保存到** 后面的文件夹，点 **加入下载队列**。
3. 打开 **下载管理** 查看进度。下载完成后，选中文件，点 **打开文件夹**。

公开资源无需登录。如果提示需要登录，请按 [登录图解](./docs/login.md) 设置登录凭据，再重试。

## 📚 按课时备课

一个课时可能包含视频、课件和多份文档。可以整节课一起下载，也可以只选其中一份资料。

下图以《春夏秋冬》为例。除了上图勾选的两册语文课本，还在 **自主学习** 中勾选了第一课时，所以左下角显示 **已选 3 项**。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/images/lessons_dark.png" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/images/lessons.png" />
  <img src="./docs/images/lessons.png" alt="自主学习，展开一年级下册第一单元，勾选《春夏秋冬》国家课第一课时" />
</picture>

这 3 项一共包含 **7 个文件**。两册课本各有一份 PDF，第一课时包含视频、课件、教学设计、学习任务单和课后练习。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/images/preview_dark.png" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/images/preview.png" />
  <img src="./docs/images/preview.png" alt="文件预览，两册语文课本和《春夏秋冬》第一课时共勾选 7 个文件" />
</picture>

如果只需要这节课的教案，在 **文件预览** 中搜索 “教学设计”，再点 **只选当前**。**搜索只会隐藏不匹配的文件，原来的勾选仍然保留。**加入队列前，可以核对按钮上的文件数量。

- 要找可编辑的课件，在 **全部类型** 中选 **演示文稿**，可以看到提供的 PPT 和 PPTX 文件。找不到这个选项时，搜索 “课件” 查看平台提供的格式，有些课件只有 PDF。
- 要下载视频，在 **全部类型** 中选 **视频**。同一视频有多种画质时，可以选择 **视频清晰度**。标有 **分段视频** 的文件会 [自动合成 MP4](#-分段视频怎么下载)。

## 📂 下载管理

加入队列后，主窗口会取消勾选已加入的教材和课时。比如选了两册书，预览时只选了上册的文件，回到主窗口时下册仍然勾着。如果左下角显示 **撤销**，点它就能恢复勾选，已经开始的下载会继续。

侧栏 **下载管理** 旁的数字表示尚未下载完成的文件数。显示 **99+** 或 **失败** 时，将鼠标停在上面可以查看具体数量。

打开 **下载管理** 可以查看总下载速度，也可以按课文名或课时搜索。展开教材或课程，就能看到每个文件的进度和开始时间。

- 点 **暂停全部** 可暂时中断下载，点 **继续全部** 恢复下载。
- 点 **取消剩余** 会结束所有未完成的任务，并删除临时文件。已经下载好的文件会保留。
- 下载失败时，点 **需处理** 查看原因。等当前下载结束后，选中文件，点 **重新下载**。要重试全部下载失败的文件，点 **重试失败下载**，搜索结果以外的失败文件也会一起重试。
- 点 **清除失败记录** 或 **清除已完成记录**，可移除当前列表中对应的记录。只想移除几条时，选中后点 **清除所选记录**。只会清除已结束的任务记录，已保存的文件会保留。

只关闭下载管理窗口，下载仍会继续。退出整个程序会清空本次任务列表，已保存的文件仍在原文件夹里。

## ❓ 常见问题

### 🔑 什么时候需要登录？

部分教材、课程视频和课件需要登录。即使已经在浏览器里登录过官网，下载工具仍需要单独设置登录凭据。

看到 **需登录后重试** 时，打开 **登录管理**，点 **如何获取？**，按图示操作。设置完成后，回到 **下载管理** 重试失败的任务。

在自己的电脑上选 **保存到本机**，下次打开时会自动读取。使用公用电脑时，建议选 **仅本次使用**。

<details>
<summary>查看五步登录图解</summary>

![按图登录官网、打开控制台、粘贴工具提供的脚本，并将结果填回登录管理](./src/tchmaterial_parser/assets/login-guide.png)

**复制脚本** 按钮就在第 3 步旁边。浏览器显示的登录凭据只粘贴到本工具的 **登录管理** 里。

</details>

[分步操作和常见问题](./docs/login.md) · [登录凭据保存在哪里？](./docs/login.md#登录凭据保存在哪里)

### 🎬 分段视频怎么下载？

勾选分段视频后，如果提示缺少视频合并组件，点 **安装组件… → 下载并安装**。下载时，工具会把每个视频的分段和音轨合成一个 MP4，完成后自动清理分段文件。建议预留约两倍成品大小的磁盘空间。

下载课本、音频和单个 MP4 文件无需安装组件。如果同时勾选了分段视频和其他资料，可以点 **取消勾选分段视频**，先下载其余文件。

<details>
<summary>哪些视频受支持？合并组件从哪里来？</summary>

支持未加密的 HLS 点播。双击视频，点 **检查播放清单** 可查看分段数量和组件状态。检查时不下载分段。加密视频和直播请在官网观看。

工具优先使用已有的 [FFmpeg](https://ffmpeg.org/)。按需安装时会从 [PyPI](https://pypi.org/project/imageio-ffmpeg/) 下载并校验组件，存入工具的缓存目录。也可在 **设置** 中提前安装。命令行用户请看 [组件检查与安装](./docs/cli.md#检查和安装-ffmpeg)。

</details>

### 🔍 找不到教材或下载失败怎么办？

- 找不到教材时，在对应栏目点 **刷新目录**，检查年份或切到 **全部年度**。已进入一册时，点 **刷新章节** 更新该册的课时和附件列表。
- 预览时少了音频或附件，点 **查看未加载项** 了解原因。可以回到主窗口，确认这册教材或课时仍然勾选，再点 **预览文件**。
- 如果整页资料都没能加载，在 **下载管理 → 需处理** 中选中显示 **解析失败** 的记录，点 **重新预览**。
- 提示需要登录时，先 [更新登录凭据](./docs/login.md)，再重试失败的任务。
- 如果仍然下载失败，在 **下载管理 → 需处理** 中选中文件，查看失败原因。提交 [问题反馈](https://github.com/happycola233/tchMaterial-parser/issues/new?template=bug_report.yml) 时，请附上官网页面链接、程序版本和去掉个人信息的错误提示。

### 本地缓存占多少空间，怎么清理？

在 **设置 → 本地缓存** 查看目录、封面的占用，点 **打开位置** 查看文件夹。封面显示有误时可以单独清除封面。清除目录后，下次浏览需要联网。两项操作都会保留下载文件、下载核对记录、FFmpeg 和登录信息。

目录按栏目分别缓存 24 小时。详见[刷新和清理说明](./docs/desktop.md#本地缓存)和[命令行操作](./docs/cli.md#查看和清理缓存)。

<details>
<summary>课件标着「PDF 预览版」或「PDF 转换版」，有什么区别？</summary>

两种 PDF 都可以阅读、打印。

如果一个课件同时提供演示文稿和 PDF，预览时默认选演示文稿。只想打印时，在 **文件预览** 左上角选择 **PDF 含预览版**，再点 **只选当前**。需要原件时，切回 **演示文稿**。

| 文件标记 | 含义 |
| --- | --- |
| PDF 预览版 | 平台提供的课件预览，可能无法保留原课件中的动画、音视频和交互。“预览版” 不代表只有部分页面。 |
| PDF 转换版 | 由原文档转换而来，本次没有获取到可编辑的原件。 |

</details>

<details>
<summary>遇到同名文件会覆盖吗？</summary>

默认不会覆盖。选择 **自动处理** 时，能确认是同一份文件就跳过，否则给新文件加上序号。要替换原文件，需要在预览时选择 **覆盖**，并在弹窗中确认。

如果排队或下载期间有人改动了原文件，程序复核时发现变化就会停止这一项。请先检查保存文件夹，再重新预览。想保留原文件和新文件，可以选 **保留两份**。

</details>

<details>
<summary>怎样给教材添加 PDF 书签？</summary>

**下载前**，选好教材，点 **预览文件**。在 **文件预览** 窗口右下角，**添加 PDF 书签** 默认已勾选。想保留原 PDF，取消勾选即可。

如果选中的教材都没有提供章节页码，预览窗口就不会显示这个复选框。同一册教材可能只有部分年份提供页码，双击列表里的教材正文可以查看这一版的说明。

**下载后**，用 PDF 阅读器打开课本，展开 **书签** 栏，点击课名就能跳到对应页面。

如果下载时读不到章节页码，工具会保留原 PDF。在 **下载管理** 中选中标有 **无书签** 的文件，可在 **任务详情** 里查看原因。

![用 PDF 阅读器左侧的章节书签跳转到指定内容](./docs/images/bookmark.png)

</details>

<details>
<summary>如何切换深色模式或检查更新？</summary>

在 **设置** 里选 **跟随系统**、**浅色** 或 **深色**，点 **保存**。

点 **检查更新** 会单独打开窗口，不会保存正在编辑的设置。**启动时检查更新** 默认关闭。工具只检查 GitHub 正式版，下载前会请你确认。下载完成后，退出旧版，再按 [对应系统的打开方式](#github-releases) 运行新版。

</details>

## ⭐ Star History

<div align="center">
<a href="https://www.star-history.com/?repos=happycola233%2FtchMaterial-parser&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=happycola233/tchMaterial-parser&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=happycola233/tchMaterial-parser&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=happycola233/tchMaterial-parser&type=date&legend=top-left" />
 </picture>
</a>
</div>

## 🤝 参与贡献

发现问题或有改进建议，欢迎提交 [Issue](https://github.com/happycola233/tchMaterial-parser/issues)。如果想贡献代码，请先阅读 [贡献者指南](./CONTRIBUTING.md)，再提交 [Pull Request](https://github.com/happycola233/tchMaterial-parser/pulls)。

感谢所有为本项目做出贡献的朋友：

<div align="center">
<a href="https://github.com/happycola233/tchMaterial-parser/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=happycola233/tchMaterial-parser" alt="Contributors" />
</a>
</div>

## ⚖️ 免责声明

- 本项目不托管或分发教学资源。工具将您选择的文件保存至本机，资源来自 [国家中小学智慧教育平台](https://basic.smartedu.cn/)。
- 所下载资源的**版权归原平台及相关权利人所有**，请仅用于个人学习与教学参考，**请勿用于商业用途或二次分发**。
- 使用本工具时请遵守该平台的服务条款及您所在地区的法律法规。因使用本工具产生的任何后果由使用者自行承担。
- 本项目与国家中小学智慧教育平台**没有任何隶属或合作关系**。

## 📜 许可证

本项目基于 [MIT 许可证](LICENSE)，欢迎自由使用和二次开发。

本项目使用了 [Microsoft Fluent Emoji](https://github.com/microsoft/fluentui-emoji) 中的部分图片资源，按照 [MIT 许可证](./licenses/Microsoft-Fluent-Emoji.txt) 授权使用。

## 💌 友情链接

- 🪟 [tchMaterial-parser-for-Windows7](https://github.com/Minecraftgoose/tchMaterial-parser-for-Windows7)：本项目的一个分支，支持 **Windows 7**，使用 Python 3.8 语法
- 🎓 [惠窗中小学端](https://github.com/bluseliu50/huichuang_basic)：资源解析部分参考了本项目，使用 Flutter 框架编写，支持 macOS / Windows / Linux / **Android / iOS**（[CC BY-NC-SA 4.0](https://github.com/bluseliu50/huichuang_basic/blob/main/LICENSE) 许可）
- 📚 [ChinaTextbook](https://github.com/TapXWorld/ChinaTextbook)：归档的电子课本 PDF 合集，包含小学、初中、高中和大学的各类教材

<div align="center">
<sub>如果这个工具对您有帮助，欢迎点一个 ⭐ Star 支持一下！</sub>
</div>
