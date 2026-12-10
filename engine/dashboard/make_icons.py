"""Generates the PWA icons (black, orange lightning bolt). Run once: python make_icons.py"""
import os
from PIL import Image, ImageDraw
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "icons")
def icon(size, maskable=False, rounded=True):
    S = size * 4; im = Image.new("RGB", (S, S), (0, 0, 0)); d = ImageDraw.Draw(im)
    inset = 0.18 if maskable else 0.0
    if not maskable:
        d.rounded_rectangle((0, 0, S, S), radius=int(S * 0.22), fill=(255, 107, 0) if False else (0, 0, 0), outline=(255, 107, 0), width=int(S * 0.035))
    sc = 1 - 2 * inset - (0.0 if maskable else 0.20)
    bolt = [(0.58, 0.06), (0.22, 0.56), (0.46, 0.56), (0.38, 0.94), (0.78, 0.40), (0.54, 0.40)]
    ox = (1 - sc) / 2
    pts = [((ox + x * sc) * S, (ox + y * sc) * S) for x, y in bolt]
    d.polygon(pts, fill=(255, 107, 0))
    return im.resize((size, size), Image.LANCZOS)
os.makedirs(OUT, exist_ok=True)
icon(192).save(os.path.join(OUT, "icon-192.png")); icon(512).save(os.path.join(OUT, "icon-512.png"))
icon(512, maskable=True).save(os.path.join(OUT, "maskable-512.png"))
icon(180).convert("RGB").save(os.path.join(OUT, "apple-touch-icon.png"))
print("icons written")
