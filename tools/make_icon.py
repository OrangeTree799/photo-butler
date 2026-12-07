"""生成应用图标（相机造型）。运行：python tools/make_icon.py"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(exist_ok=True)
S = 1024


def rounded(draw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# 背景圆角方块（深蓝）
rounded(d, (40, 40, S - 40, S - 40), 200, (18, 42, 66, 255))

# 相机机身
rounded(d, (170, 300, S - 170, 790), 90, (245, 246, 248, 255))
# 顶部取景凸起
rounded(d, (400, 215, 624, 320), 40, (245, 246, 248, 255))
# 快门按钮（橙色）
rounded(d, (300, 235, 390, 300), 26, (232, 145, 58, 255))
# 镜头外圈
d.ellipse((330, 390, 694, 754), fill=(28, 58, 88, 255))
d.ellipse((360, 420, 664, 724), fill=(232, 145, 58, 255))
d.ellipse((400, 460, 624, 684), fill=(18, 42, 66, 255))
# 镜头反光
d.ellipse((420, 480, 520, 580), fill=(255, 255, 255, 70))
# 小指示灯
d.ellipse((720, 350, 760, 390), fill=(232, 145, 58, 255))

img.save(OUT / "icon.png")
img.save(
    OUT / "icon.ico",
    sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
)
print("saved", OUT / "icon.ico", OUT / "icon.png")
