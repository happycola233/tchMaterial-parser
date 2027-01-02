# 用命令行查找和下载教学资源

从 5.0 起，GitHub [发行页](https://github.com/happycola233/tchMaterial-parser/releases/latest) 同时提供桌面版和命令行版。需要在终端或脚本里批量处理时，下载文件名以 `tchMaterial-cli` 开头的版本，无需另装 Python 或 Tk。

## 先运行一次

以下命令在程序所在目录执行。表中以每个平台的一种架构为例，请按实际下载的文件名替换。

| 运行方式 | 查看帮助 |
| --- | --- |
| Windows x64 · PowerShell | `.\tchMaterial-cli-windows-x64.exe` |
| macOS · Apple 或 Intel 芯片 | 解压对应的 ZIP 文件后运行 `./tchMaterial-cli` |
| Linux x64 | 先运行 `chmod +x tchMaterial-cli-linux-x64`，再运行 `./tchMaterial-cli-linux-x64` |
| 从源码运行（Python 3.10+） | 按 [贡献者指南](../CONTRIBUTING.md#本地开发) 安装依赖，在项目根目录运行 `python src/cli.py` |
| 已使用 `python -m pip install .` 安装 | `tchmaterial` |

下文统一用 `tchmaterial`。只输入子命令（如 `tchmaterial search`）也能查看该命令的帮助，无需加 `--help`。

使用独立程序或源码时，把 `tchmaterial` 换成上表对应的命令。例如，在 Windows x64 上搜索教材可以这样写。

```powershell
.\tchMaterial-cli-windows-x64.exe search 初中 英语 七年级 北师大版 上册 --year all
```

## 下载教材

如果已经在官网打开了教材，复制浏览器地址栏里的完整网址即可。也可以用 `search` 搜索教材，复制结果里对应的链接。

多个关键词用空格分隔。搜索结果须匹配所有关键词，这些词可以分别出现在书名、学科、年级或版本中。

```sh
tchmaterial search 英语 七年级 北师大版
```

写成 `tchmaterial search "英语 七年级 北师大版"` 也会得到相同的结果。

把下面的 `教材链接` 换成复制的网址，保留两边的引号，避免终端把网址中的 `&` 当作命令分隔符。运行后，课本和配套音频会保存到当前目录下的 “七年级英语” 文件夹。

```sh
tchmaterial download "教材链接" --output "七年级英语"
```

如果想先看看有哪些文件、会保存到哪里，可以任选下面一种预览方式。两者都需要联网，但不会下载附件或创建保存目录。

| 想看什么 | 命令 |
| --- | --- |
| 文件用途、格式、画质和已知大小 | `tchmaterial inspect "教材链接"` |
| 计划使用的文件名、保存位置和同名处理方式 | `tchmaterial download "教材链接" --output "七年级英语" --dry-run` |

默认逐册选择最新年度，同时保留未标明年度的教材。`--year 2026` 只列明确标为 2026 年的教材，`--year all` 列出历年版本和未标明年度的教材。`--year` 只适用于电子教材目录 `books`。

同一册不同年度可能沿用相同的文件，也可能修订词表或调整页码。需要核对内容时，可用 `--year all` 找到各年度的链接，分别下载并加 `--no-bookmarks` 保留原件。参见 [同册不同年度的实测结果](platform.md#无凭据复查)。

搜索默认列出前 20 项，`--limit 0` 列出全部。例如，`tchmaterial search 英语 七年级 --year 2026 --limit 10` 只列出 2026 年度的前 10 项。找不到刚发布的内容时，加 `--refresh` 重新获取[当前栏目的目录](#查看和清理缓存)。

## 按课时备课

**已经有课时或附件链接时**，可以直接下载。请保留网址里的全部参数，尤其是区分不同课时的 `classHourId`。同一课时可能有多个附件，可以按下面的表格筛选。

```sh
tchmaterial download "课时或附件链接" --output "备课资料"
```

**想从教材目录查找课时**，先选择栏目。默认搜索 **电子教材**（`books`）。查找课件和教案可以选 **教师备课**（`prepare`），查找视频和随课资料可以选 **自主学习**（`national`）。

例如，在 **教师备课** 中搜索人教版七年级英语上册。

```sh
tchmaterial search 英语 七年级 人教版 上册 --catalog prepare
```

把搜索结果中对应的链接填到下面的 `选册链接` 处。运行 `chapters` 后，复制需要的课时或附件链接，用本节第一条命令下载。去掉 `--chapter` 和 `--limit` 可以列出整册的所有课时和附件页面。

```sh
tchmaterial chapters "选册链接" --chapter "Starter Unit 1" --limit 10
```

`chapters` 每次都联网获取本册的章节和课时。加 `--refresh` 可要求平台重新验证数据。链接已含教材 ID 时直接读取这册。只有选册标签时，程序通过对应栏目的目录查找教材，加 `--refresh` 也会重新获取该目录。

**直接下载选册链接会展开整册。** 如果想按单元批量下载，可以用 `--chapter` 限定章节。多个单元都可能有 “第一课时”，建议同时写上单元名。下面的命令只预览匹配的文件，确认后去掉 `--dry-run` 即可下载。

```sh
tchmaterial download "选册链接" --chapter "第一单元 第一课时" --type pptx,video,pdf --quality 720 --dry-run
```

`inspect` 和 `download` 都接受下列筛选选项。

| 选项 | 用途 |
| --- | --- |
| `--type pptx,video,pdf` | 选择具体扩展名或类别。可用类别有 `video`、`audio`、`document`、`slides` 和 `word`。`slides` 匹配 PPT、PPTX，平台只提供 PDF 预览时需选 `pdf`。 |
| `--match "第14课 编码"` | 在已解析的附件中匹配标题、所属章节、课时、用途或年度。多个关键词用空格分隔，必须同时命中。 |
| `--quality 720` | 优先选择不超过 720p 的最高画质。若所有画质都更高，选最低一档。默认自动选择。 |
| `--no-audio` | 跳过教材额外附带的音频，保留视频自身的音轨。 |
| `--no-bookmarks` | 关闭 PDF 书签。书签默认在下载时按可用的章节映射生成。 |

`--chapter` 在选册目录中筛选课时，`--match` 在已列出的文件中筛选附件。这两个选项的值含有空格时，请用英文双引号括起来。

例如，只想找四年级《数据与编码》第 14 课的演示文稿，可以先用 `tchmaterial search 数据与编码` 找到教材链接，再用课名和文件类型筛选。

```sh
tchmaterial download "教材链接" --type slides --match "第14课 编码也能动起来" --output "备课资料" --dry-run
```

如果同一附件同时提供演示文稿原件和 PDF 预览版，默认选原件。把上面命令里的 `--type slides` 换成 `--type pdf` 即可选 PDF。指定 `--type slides,pdf` 时仍优先选择原件，每个附件只取一个版本。

同一课时出现在多个章节时，`--match` 可以匹配任一来源，多个关键词须在同一条目录路径和文件信息中同时命中。匹配多个来源的同一份文件只下载一次，保存位置按首次选中的来源确定。

## 下载视频

已有平台公开视频直链时，可以直接传给 `inspect` 或 `download`。支持主机名形如 `v1.ykt.cbern.com.cn` 的 HTTPS 地址，路径以 `.mp4` 或 `.m3u8` 结尾，且不含用户信息、查询参数或片段。直链按原链接处理，`--quality` 只用于选择资源页面提供的画质。

独立视频文件可直接下载。未加密的 HLS 点播视频需要 [FFmpeg](#检查和安装-ffmpeg) 将分段封装为 MP4，并保留原有音视频编码。若清单单独列出多条音轨，程序优先使用所选画质关联的默认音轨。封装时请预留约两份视频所需的临时空间。遇到加密视频或直播，请前往官网播放。

普通 `inspect` 只解析页面。想在下载前检查播放清单时，加入 `--check-hls`。程序会读取本机登录设置，依次检查筛选后的 HLS 清单，不请求视频分段，不创建视频文件。

```sh
tchmaterial inspect "课时链接" --type video --quality 720 --check-hls --json
```

对应文件的 `playlist.segments` 为分段数，`playlist.ffmpeg` 表示是否找到 FFmpeg。清单不可用时 `playlist.error` 会说明原因，退出码为 1。缺少 FFmpeg 不影响检查清单。即使清单有效，仍有可能在后续下载某个分段时失败。

## 检查和安装 FFmpeg

只有合并分段视频时才需要 FFmpeg。要查看本机是否已有组件，可以运行以下命令。检查时不联网，也不运行 FFmpeg。即使没有找到组件，也会正常返回并提示当前系统是否支持安装。

```sh
tchmaterial media status
```

如果缺少 FFmpeg，可以运行以下命令下载并安装组件。命令行不会再次询问。已找到可用组件时会直接复用。

```sh
tchmaterial media install
```

只有明确运行 `media install` 才会下载组件。程序从 PyPI 获取适配当前系统的 [imageio-ffmpeg 发行包](https://pypi.org/project/imageio-ffmpeg/)，分别校验下载包和 FFmpeg 可执行文件的 SHA-256，将组件保存到本应用的缓存目录，不修改系统 `PATH`。这两个命令都不读取平台登录设置。若系统没有适配的组件，可自行安装 FFmpeg 并加入 `PATH`。

两条命令都支持 `--json`，例如 `tchmaterial media status --json`。`available` 表示是否已找到 FFmpeg，`can_install` 表示当前系统是否有适配的下载包，`download_size` 是该包的大小（字节，无适配包时为 0）。安装进度写到标准错误。安装失败时查看 `errors`，退出码为 1。按 `Ctrl+C` 取消安装后，程序会等待当前请求结束并清理临时文件，返回 `cancelled: true` 和退出码 130。

## 查看和清理缓存

桌面版与命令行共用目录。电子教材、自主学习、教师备课各保存一份，分别在 24 小时后按需更新。自动更新失败时，有旧目录就继续使用，标准错误会提示目录日期和原因。加 `--json` 时也会写入 `warnings`。

只想更新一个栏目时，用 `search --catalog` 指定栏目并加 `--refresh`。此时会跳过本机目录，要求平台重新验证数据，失败时退出码为 `1`。若获取成功但本机保存失败，本次搜索会使用新数据并给出提示。官网刚发布的内容可能需要一段时间才出现在平台接口中。

```sh
tchmaterial search 语文 --catalog books --refresh
tchmaterial cache info
tchmaterial cache info --json
tchmaterial cache clear --covers
tchmaterial cache clear --catalogs
```

- `cache info` 显示[缓存位置](./desktop.md#文件存在哪里)和可清理的两类文件的占用。命令行搜索不会下载封面，也能管理桌面版保存的缩略图。
- `cache clear` 必须指定范围，执行时不会再次询问。`--covers` 清除封面，`--catalogs` 清除三个栏目的目录，也可以同时指定。清除目录后下次浏览需要联网。已打开的桌面窗口在重新进入栏目或手动刷新时会核对内存中的封面。
- 两条命令都只操作本机，保留下载文件、下载核对记录、FFmpeg 和登录信息。支持 `--json`，结果中的 `path` 为缓存根目录。`catalogs` 和 `covers` 中的 `files`、`bytes` 分别表示统计到或实际删除的文件数、字节数。遇到链接、文件被占用或权限不足等情况时，查看 `skipped`、`failed` 和 `errors`，退出码为 `1`。不相关的文件不计入统计。

## 批量输入与已有文件

| 输入方式 | 示例 |
| --- | --- |
| 直接列出多个链接 | `tchmaterial download "链接一" "链接二" --output "教学资料"` |
| 从文件读取链接 | `tchmaterial download --input urls.txt --output "教学资料" --existing verify` |
| 从标准输入读取，仅预览 PDF | `tchmaterial download --input - --type pdf --dry-run` |

`urls.txt` 使用 UTF-8 编码，每行一个链接，允许空行和以 `#` 开头的注释行。`--input -` 从标准输入读取到结束。直接输入的链接优先，重复链接按首次出现的顺序保留。省略 `--output` 时保存到当前工作目录。

| 同名策略 | 行为 |
| --- | --- |
| `verify`（默认） | 核对本机下载记录、资源版本、文件大小和修改时间。确认是同一个文件时跳过，无法确认时加序号另存。 |
| `skip` | 保留已有同名文件，跳过对应任务。 |
| `rename` | 用带序号的新文件名保存。 |
| `replace` | 下载前和写入前复核原文件，确认未变后替换。 |

排队或下载期间，如果原文件发生变化，或原先空着的位置出现同名文件，程序在复核或保存时发现冲突会保留已有文件，并将这一项标为 `failed`。请检查目录后重新运行。显式选择 `skip` 时，开始处理该项前发现同名普通文件仍会跳过。

对未加工的原文件，`verify` 还会比较平台提供的有效文件大小。大小与记录不符时会另存。添加书签的 PDF 和封装后的 HLS 视频可能与源文件大小不同，不做这项比较。核对记录无法识别版本标识和大小都没变的内容替换。需要重下且想保留旧文件时可用 `--existing rename`。

解析或下载时按 `Ctrl+C` 可停止，已完成的文件会保留。程序会等待正在进行的请求返回并清理临时文件。部分失败或中断后，可在同一保存目录用默认的 `verify` 再运行原命令。程序会跳过能核对成功的文件，未完成的文件从头下载。请先检查原命令里是否带有 `--existing replace` 或 `--existing rename`，避免重跑时覆盖文件或多存一份。

## 本机登录状态

公开资源无需登录。如果已经在桌面版选择了 **保存到本机**，命令行会读取同一份凭据。**仅本次使用** 只对当前桌面程序有效。

如果只安装了命令行版，可以用 `tchmaterial config set` 保存已有的凭据。首次获取凭据时，请在有浏览器的电脑上打开桌面版，点击 **登录管理 → 如何获取？**，按 [登录图解](./login.md) 操作。

| 需要做什么 | 命令 | 会发生什么 |
| --- | --- | --- |
| 查看本机是否已保存凭据 | `tchmaterial config status` | 只读取本机设置，不联网验证权限或有效期。 |
| 保存或更新凭据 | `tchmaterial config set` | 在终端提示时粘贴一整行凭据 JSON 并按回车。输入时不会显示内容，空输入保留原设置。 |
| 移除本机保存的凭据 | `tchmaterial config clear` | 清除桌面版和命令行版共用的本机记录，不影响浏览器登录状态。 |

使用管道或文件重定向时，需明确指定 `tchmaterial config set --stdin`，从可信来源输入 UTF-8 文本。脚本省略 `--stdin` 会返回退出码 2，不会等待交互输入。请勿将凭据放进命令参数、链接列表或共享脚本。

搜索、查看章节、普通 `inspect` 和 `--dry-run` 均不读取本机登录配置。使用 `inspect --check-hls` 检查 HLS 时会读取登录配置。

## 从脚本读取结果

`--json` 可写在子命令之前或之后。执行命令时，标准输出包含一个 UTF-8 JSON 对象，进度和错误提示写入标准错误。`--help` 和 `--version` 始终输出普通文本。

```python
import json
import subprocess

result = subprocess.run(
    ["tchmaterial", "search", "英语 七年级", "--catalog", "prepare", "--json"],
    capture_output=True, text=True, encoding="utf-8", check=True,
)
for item in json.loads(result.stdout)["items"]:
    print(item["title"], item["url"])
```

`search` 和 `chapters` 返回匹配总数 `total` 与本次列出的 `items`。每项有 `id`、`title`、`path`、`url`、`kind` 和 `year`。下一步命令使用完整的 `url`。未标明年度时 `year` 为 `null`。

默认搜索或指定年份搜索时，有多个年度的教材还会列出 `available_years`，例如 `[2026, 2025, 2024]`。使用 `--year all` 时，每个年度都有单独的结果和链接，省略这个字段。

`inspect` 和 `download` 的解析结果包含 `files`、`warnings`、`errors` 和 `cancelled`。文件信息包括 `filename`、`format`、`role`、`size`（字节，0 表示未知）、`quality`、`qualities` 和 `note`。`page` 是官网页面链接，直接传入公开视频时为空。结果不包含认证头和文件直链。

`download` 用 `dry_run` 区分预览和执行。预览中的 `status` 为 `download`、`skip` 或 `replace`。执行后为 `completed`、`skipped`、`failed` 或 `stopped`，`received` 记录已接收的字节数。完成路径规划后才有 `path`。如果在解析期间取消，已经列出的待下载文件会标为 `stopped`。

处理批量结果时，请同时检查退出码和 JSON 内容。用 `files` 确认已完成的文件，用 `errors` 查看失败原因。还要检查 `warnings`。例如，教材正文可用、配套音频列表却加载失败时，命令可能返回 `0`，并在 `warnings` 里说明缺了哪些附件。参数有误或命令提前失败时可能只有 `errors`。

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功。搜索没有匹配项也属于正常结果。 |
| `1` | 运行失败或部分页面、文件失败。检查 `errors` 和已完成的 `files`。 |
| `2` | 输入或参数有误。用 `tchmaterial 命令 --help` 查看用法。 |
| `130` | 用户按 `Ctrl+C` 停止。 |

需要隔离公开目录、封面、下载记录和应用专用 FFmpeg 时，可通过环境变量 `TCHMATERIAL_CACHE_DIR` 指定自己的本机绝对路径。它不改变登录凭据的保存位置。请仅下载您有权使用的资源，并遵守平台服务条款。
