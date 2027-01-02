# -*- coding: utf-8 -*-
"""导航图标与封面。统一使用逻辑尺寸，按显示器缩放比例重新采样。"""

from PIL import Image, ImageDraw, ImageOps


def navigation_icon(name: str, size: int, color: str) -> Image.Image:
    """在 24 × 24 坐标系内画线，放大后抗锯齿，避免依赖系统图标字体。"""
    step = 6
    image = Image.new("RGBA", (24 * step, 24 * step))
    draw = ImageDraw.Draw(image)
    width = round(1.85 * step)

    def line(*points):
        draw.line(tuple(p * step for p in points), color, width, joint="curve")

    def stroke(*points):
        line(*points)
        radius = (width - 1) / 2
        for x, y in zip(points[::2], points[1::2]):
            cx, cy = x * step, y * step
            draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=color)

    def rect(x, y, right, bottom):
        draw.rounded_rectangle((x * step, y * step, right * step, bottom * step), 2 * step, outline=color, width=width)

    def circle(x, y, radius):
        draw.ellipse(((x - radius) * step, (y - radius) * step, (x + radius) * step, (y + radius) * step),
                     outline=color, width=width)

    if name == "books":
        line(12, 20, 8, 18.5, 2.5, 18.5, 2.5, 4, 8, 4, 12, 5.5, 16, 4, 21.5, 4, 21.5, 18.5, 16, 18.5, 12, 20, 12, 5.5)
    elif name == "national":
        rect(1.5, 3.5, 22.5, 18.5)
        line(7, 21, 17, 21)
        draw.polygon(((10 * step, 7 * step), (16 * step, 11 * step), (10 * step, 15 * step)), fill=color)
    elif name == "prepare":
        rect(2, 3, 22, 17)
        line(7, 22, 12, 16, 17, 22)
        line(6.5, 12.5, 10, 9, 13, 11, 17.5, 6.5)
    elif name == "downloads":
        line(12, 2.5, 12, 15)
        line(6.5, 10, 12, 15.5, 17.5, 10)
        line(3, 15.5, 3, 20, 21, 20, 21, 15.5)
    elif name == "pause":
        width = round(2.8 * step)
        for x in (7.5, 16.5):
            stroke(x, 5, x, 19)
    elif name == "resume":
        stroke(6.5, 4, 20, 12, 6.5, 20, 6.5, 4)
    elif name in ("cancel", "reset"):
        stroke(5, 5, 19, 19)
        stroke(19, 5, 5, 19)
    elif name == "account":
        circle(12, 7, 5)
        draw.arc((3 * step, 14 * step, 21 * step, 29 * step), 180, 360, fill=color, width=width)
    elif name == "settings":
        for x, y in ((9, 5), (16, 12), (8, 19)):
            line(2, y, x - 2, y)
            circle(x, y, 3)
            line(x + 2, y, 22, y)
    elif name == "about":
        circle(12, 12, 10)
        line(12, 7, 12, 9)
        line(12, 11, 12, 17)
    elif name == "search":
        circle(10, 10, 7.5)
        line(15, 15, 21, 21)
    elif name == "back":
        stroke(4, 12, 20, 12)
        stroke(11, 4.5, 3.5, 12, 11, 19.5)
    elif name == "clear":
        stroke(3, 5, 21, 5)
        stroke(3, 12, 10, 12)
        stroke(3, 19, 10, 19)
        stroke(14, 12, 21, 19)
        stroke(21, 12, 14, 19)
    elif name == "undo":
        stroke(8, 3, 3, 8, 8, 13)
        stroke(3, 8, 15, 8)
        # 圆弧向内描边，上下各外扩半个线宽，与两段直线对齐。
        inset = width // 2
        draw.arc((8 * step, 8 * step - inset, 22 * step, 20 * step + inset), -90, 90, fill=color, width=width)
        stroke(15, 20, 7, 20)
    elif name in ("select_all", "deselect_all"):
        stroke(2.5, 16, 2.5, 4, 4, 2.5, 16, 2.5)
        rect(6, 6, 22, 22)
        if name == "select_all":
            stroke(10, 14, 13, 17, 18, 11.5)
    elif name == "grid":
        for x in (3, 13.5):
            for y in (3, 13.5):
                rect(x, y, x + 7.5, y + 7.5)
    elif name == "list":
        for y in (5, 12, 19):
            line(2, y, 5, y)
            line(8, y, 22, y)
    elif name == "link":
        # 先画水平方向的两个半圆环和连接线，整体旋转，保证两端对称。
        for cx, end, angle in ((6.5, 9.5, 90), (17.5, 14.5, -90)):
            draw.arc(((cx - 5.5) * step, 6.5 * step, (cx + 5.5) * step, 17.5 * step),
                     angle, angle + 180, fill=color, width=width)
            for y in (7.4, 16.6):
                stroke(cx, y, end, y)
        stroke(7.8, 12, 16.2, 12)
        image = image.rotate(45, resample=Image.Resampling.BICUBIC)
    elif name in ("refresh", "retry"):
        # 圆弧在右上方沿切线接入箭头，留出完整的开口。
        draw.arc((2 * step, 2 * step, 22 * step, 22 * step), 17, 315, fill=color, width=width)
        stroke(18.35, 5.55, 20.9, 8.1)
        stroke(15.5, 8.1, 20.9, 8.1, 20.9, 2.7)
    elif name in ("right", "down"):
        width = round(2.4 * step)
        stroke(9, 5.5, 15.5, 12, 9, 18.5)
        if name == "down":
            image = image.transpose(Image.Transpose.ROTATE_270)
    else:
        raise ValueError(name)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def badge_background(width: int, height: int, color: str) -> Image.Image:
    """透明边缘随侧栏底色变化，文字由 Tk 按实际字号绘制。"""
    image = Image.new("RGBA", (width * 4, height * 4))
    radius = image.height // 2 if width == height else round(image.height * 0.28)
    ImageDraw.Draw(image).rounded_rectangle((0, 0, image.width - 1, image.height - 1), radius, fill=color)
    return image.resize((width, height), Image.Resampling.LANCZOS)


def fit_cover_image(image: Image.Image, size: tuple[int, int], *, first_page: bool = False) -> Image.Image:
    """按原始比例将封面居中放进透明画布。"""
    cover = ImageOps.exif_transpose(image)
    # 有些教材首页是左封底、右正封的展开图。只处理接近两张竖版并排的比例，保留其他横图。
    if first_page and 1.38 <= cover.width / cover.height <= 1.48:
        cover = cover.crop((cover.width // 2, 0, cover.width, cover.height))
    cover = cover.convert("RGBA")
    cover.thumbnail(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas.alpha_composite(cover, ((size[0] - cover.width) // 2, (size[1] - cover.height) // 2))
    return canvas
