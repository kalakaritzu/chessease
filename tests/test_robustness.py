"""Reads many fake boards across themes, piece styles and on-screen clutter.

A "miss" (board not found / unreadable squares) only makes the program wait; a "wrong"
read would make it play from a bad position, so that is the number that must stay 0.

Run from the project folder:  python tests/test_robustness.py [positions_per_combo]
"""
import argparse
import itertools
import json
import random
import sys
import tempfile
import zlib
from pathlib import Path

import chess
import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chess_ease as ce
from synth_board import STYLES, THEMES, render

N = int(sys.argv[1]) if len(sys.argv) > 1 else 12
tmp = Path(tempfile.mkdtemp(prefix="chess_ease_rob_"))
ce.TEMPLATES_PATH = tmp / "templates.npz"
ce.CONFIG_PATH = tmp / "config.json"
ORIGIN = (210, 90)


def random_position(rng):
    b = chess.Board()
    for _ in range(rng.randint(2, 100)):
        if b.is_game_over():
            break
        b.push(rng.choice(list(b.legal_moves)))
    return b


def clutter(rng, b, cell):
    """Random on-screen extras: last-move highlight, selected piece + move dots, arrows."""
    opts = {}
    if b.move_stack:
        opts["last_move"] = b.peek()
    if rng.random() < 0.5:
        mine = [m for m in b.legal_moves]
        if mine:
            m = rng.choice(mine)
            sq = m.from_square
            targets = [x.to_square for x in mine if x.from_square == sq]
            opts["selected"] = sq
            opts["dots"] = [t for t in targets if not b.piece_at(t)]
            opts["rings"] = [t for t in targets if b.piece_at(t)]
    if rng.random() < 0.15:
        opts["arrows"] = [(rng.randrange(64), rng.randrange(64))]
    return opts


totals = {"ok": 0, "ambig": 0, "miss": 0, "wrong": 0}
rows = []
for theme, style in itertools.product(THEMES, STYLES):
    noise = 10 if theme == "wood" else 0
    rng = random.Random(zlib.crc32(f"{theme}/{style}".encode()))   # same boards every run
    # learn from a fresh start position in this look
    learn_cell = 80
    img = render(chess.Board(), cell=learn_cell, theme=theme, style=style, noise=noise, origin=ORIGIN)
    if noise:  # textured boards cannot be auto-detected: use a saved calibration
        ce.CONFIG_PATH.write_text(json.dumps({"x": ORIGIN[0], "y": ORIGIN[1], "s": learn_cell}))
    path = tmp / "start.png"
    cv2.imwrite(str(path), img)
    try:
        ce.cmd_learn(argparse.Namespace(image=str(path), monitor=1, manual=bool(noise)))
    except SystemExit as e:
        rows.append((theme, style, "LEARN FAILED: %s" % e))
        totals["miss"] += N
        continue
    templates = ce.load_templates()
    ok = miss = wrong = ambig = 0
    notes = []
    for n in range(N):
        b = random_position(rng)
        flip = rng.random() < 0.5
        cell = rng.choice([56, 64, 72, 80, 96, 110])
        origin = (rng.randint(30, 300), rng.randint(30, 120))
        opts = clutter(rng, b, cell)
        img = render(b, cell=cell, flip=flip, origin=origin, theme=theme, style=style, noise=noise,
                     border=rng.choice([0, 0, 8]), decoys=rng.random() < 0.3,
                     highlight=rng.choice(["yellow", "lime"]), seed=n, **opts)
        if noise:
            ce.CONFIG_PATH.write_text(json.dumps({"x": origin[0], "y": origin[1], "s": cell}))
            geom = ce.load_config_geometry()
        else:
            geom = ce.find_board(img)
        if geom is None:
            miss += 1
            notes.append(f"nofind(cell={cell})")
            continue
        board_img, _ = ce.crop_board(img, geom)
        an = ce.analyze(board_img)
        grid, unknown = ce.read_grid(an, templates)
        if unknown:
            miss += 1
            notes.append(f"unknown={unknown}(cell={cell})")
            continue
        options = [o.board_fen() for o in ce.candidate_boards(grid, not flip, limit=5000)]
        if options == [b.board_fen()]:
            ok += 1
        elif b.board_fen() in options:
            ambig += 1   # look-alike pieces; the game tracker settles these in play
        else:
            wrong += 1
            notes.append(f"WRONG(cell={cell},flip={flip}) {options[0]} != {b.board_fen()}")
    totals["ok"] += ok
    totals["ambig"] += ambig
    totals["miss"] += miss
    totals["wrong"] += wrong
    rows.append((theme, style, f"ok={ok} ambig={ambig} miss={miss} wrong={wrong}  " + "; ".join(notes[:3])))

for theme, style, text in rows:
    print(f"{theme:7s} {style:6s} {text}")
print("\nTOTAL", totals)
sys.exit(1 if totals["wrong"] else 0)
