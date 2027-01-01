# 图标资源说明

设计源文件和 macOS 应用包图标保存在本目录。运行时文件以 [src/tchmaterial_parser/assets/](../src/tchmaterial_parser/assets/) 下的实体文件为准，wheel 和 PyInstaller 使用同一份。部分平台检出本目录中的 PNG 符号链接时只会得到路径文本，请直接修改包内文件。

| 文件 | 用途 |
| --- | --- |
| `logo.svg`、`logo.png` | 矢量母版和 1024×1024 位图，用于生成应用图标。 |
| `logo.icns` | macOS 的桌面应用包图标。 |
| 包内 `icon.ico` | Windows 两个可执行文件的图标，以及桌面版窗口、任务栏图标。 |
| 包内 `window_icon.png` | 关于窗口中的标志，以及非 Windows 平台的窗口图标。 |
| 包内 `login-guide.png` | “如何获取？”、README 和登录说明共用的官网图解。只使用不含账号资料和脚本运行结果的截图。 |
| 包内 `*_3d.png` | 设置中的主题和关于窗口图标，来自 [Microsoft Fluent Emoji](https://github.com/microsoft/fluentui-emoji)。 |
| `*_flat.svg` | 同一项目的矢量参考图，供设计使用。 |

侧栏和工具栏的线性图标由 [images.py](../src/tchmaterial_parser/images.py) 绘制，随主题和 DPI 调整。第三方资源的许可见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。

## 更换图标时的操作

修改 `logo.svg` 后，导出一份 1024×1024 的 `logo.png`，然后重新生成下列三个文件。

### 1. 重新生成 `icon.ico`

`icon.ico` 需要包含**多个尺寸**。以 Windows 11 的 150% 缩放为例，标题栏通常用 24×24，常规任务栏用 36×36，系统大图标用 48×48。程序从 ICO 中取出与当前缩放匹配的大图标，交给 Tk 作为所有窗口的默认图标。可执行文件还保留各档尺寸，供系统直接读取。

```python
from PIL import Image

Image.open("assets/logo.png").convert("RGBA").save(
    "src/tchmaterial_parser/assets/icon.ico",
    format="ICO",
    sizes=[(n, n) for n in (16, 20, 24, 28, 30, 32, 36, 40, 42, 48, 54, 56, 60, 64, 72, 80, 96, 128, 256)],
)
```

### 2. 重新生成 `logo.icns`

在 macOS 上可使用系统自带的 `iconutil`（需先按 `icon_16x16.png`、`icon_16x16@2x.png` 等命名规则准备一个 `logo.iconset` 目录）。

```sh
iconutil -c icns logo.iconset -o assets/logo.icns
```

### 3. 更新 `window_icon.png`

替换 `src/tchmaterial_parser/assets/window_icon.png`。重新构建并检查 Windows 任务栏、macOS 应用包和桌面窗口。
