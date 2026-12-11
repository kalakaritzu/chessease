"""Draws fake chess-site screenshots so the reader can be tested without a real site."""
import random

import chess
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = "C:/Windows/Fonts/seguisym.ttf"
GLYPH = {"k": "\u265a", "q": "\u265b", "r": "\u265c", "b": "\u265d", "n": "\u265e", "p": "\u265f"}
PAGE = (49, 46, 43)

THEMES = {  # light, dark (RGB)
    "green": ((238, 238, 210), (118, 150, 86)),
    "brown": ((240, 217, 181), (181, 136, 99)),
    "blue": ((222, 227, 230), (140, 162, 173)),
    "gray": ((232, 232, 232), (125, 135, 150)),
    "wood": ((222, 184, 135), (160, 110, 60)),
}
STYLES = {
    "solid": dict(scale=0.85, wf=(250, 250, 250), ws=(0, 0, 0), bf=(35, 35, 35), bs=(0, 0, 0)),
    "big": dict(scale=1.0, wf=(255, 255, 255), ws=(0, 0, 0), bf=(20, 20, 20), bs=(0, 0, 0)),
    "small": dict(scale=0.7, wf=(250, 250, 250), ws=(0, 0, 0), bf=(35, 35, 35), bs=(0, 0, 0)),
    "cream": dict(scale=0.9, wf=(245, 235, 210), ws=(40, 30, 20), bf=(70, 60, 55), bs=(225, 225, 225)),
    "gray": dict(scale=0.9, wf=(255, 255, 255), ws=(90, 90, 90), bf=(20, 20, 20), bs=(20, 20, 20)),
}
HIGHLIGHTS = {"yellow": ((255, 255, 51), 0.5), "lime": ((155, 199, 0), 0.41)}


def _blend(base, color, alpha):
    return tuple(int(round(b * (1 - alpha) + c * alpha)) for b, c in zip(base, color))


def render(board, cell=80, flip=False, page=(1500, 1150), origin=(210, 90), last_move=None,
           labels=True, theme="green", style="solid", highlight="yellow", selected=None,
           dots=(), rings=(), arrows=(), noise=0, border=0, decoys=False, hidden=(), seed=0):
    """Returns a BGR image. `hidden` squares draw no piece (to fake a piece in flight)."""
    rng = np.random.default_rng(seed)
    light, dark = THEMES[theme]
    st = STYLES[style]
    img = Image.new("RGB", page, PAGE)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, int(cell * st["scale"]))
    small = ImageFont.truetype(FONT, max(8, cell // 5))
    ox, oy = origin
    hl_color, hl_alpha = HIGHLIGHTS[highlight]

    if border:
        d.rectangle([ox - border, oy - border, ox + 8 * cell + border - 1, oy + 8 * cell + border - 1],
                    fill=(90, 60, 30))
    if decoys:  # a small checker thumbnail with the same colours and square size
        for i in range(3):
            for j in range(2):
                x, y = ox + 8 * cell + 30 + i * cell, oy + j * cell
                if x + cell < page[0]:
                    d.rectangle([x, y, x + cell - 1, y + cell - 1], fill=light if (i + j) % 2 == 0 else dark)

    overlay = Image.new("RGBA", page, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    def center(sq):
        f, r = chess.square_file(sq), chess.square_rank(sq)
        col, row = (7 - f, r) if flip else (f, 7 - r)
        return ox + col * cell + cell / 2, oy + row * cell + cell / 2

    for row in range(8):
        for col in range(8):
            f, r = (7 - col, row) if flip else (col, 7 - row)
            sq = chess.square(f, r)
            base = light if (f + r) % 2 == 1 else dark
            if last_move and sq in (last_move.from_square, last_move.to_square):
                base = _blend(base, hl_color, hl_alpha)
            if selected is not None and sq == selected:
                base = _blend(base, (20, 85, 30), 0.5)
            x, y = ox + col * cell, oy + row * cell
            patch = np.empty((cell, cell, 3), np.float32)
            patch[:] = base
            if noise:
                gy, gx = np.mgrid[0:cell, 0:cell].astype(np.float32) / cell
                patch += (gx[..., None] - 0.5) * noise * 1.5 + (gy[..., None] - 0.5) * noise
                patch += rng.normal(0, noise / 3, (cell, cell, 1)) + rng.normal(0, noise / 4, (cell, cell, 3))
                patch += rng.normal(0, noise / 2)
            img.paste(Image.fromarray(np.clip(patch, 0, 255).astype(np.uint8)), (x, y))
            if labels and col == 0:
                d.text((x + 2, y + 1), str(r + 1), fill=light if base == dark else dark, font=small)
            if labels and row == 7:
                d.text((x + cell - cell // 5, y + cell - cell // 4), "abcdefgh"[f],
                       fill=light if base == dark else dark, font=small)
            if sq in rings:
                cx, cy = center(sq)
                rad = cell * 0.46
                od.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(20, 85, 0, 110), width=max(2, cell // 10))
            piece = board.piece_at(sq)
            if piece and sq not in hidden:
                white = piece.color == chess.WHITE
                fill, stroke = (st["wf"], st["ws"]) if white else (st["bf"], st["bs"])
                d.text((x + cell / 2, y + cell / 2 + cell * 0.03), GLYPH[piece.symbol().lower()], font=font,
                       fill=fill, stroke_width=max(1, cell // 40), stroke_fill=stroke, anchor="mm")

    for sq in dots:
        cx, cy = center(sq)
        rad = cell * 0.17
        od.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(20, 85, 0, 100))
    for a, b in arrows:
        (x1, y1), (x2, y2) = center(a), center(b)
        od.line([x1, y1, x2, y2], fill=(255, 170, 0, 200), width=max(4, cell // 6))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    return np.array(img)[:, :, ::-1].copy()  # BGR
