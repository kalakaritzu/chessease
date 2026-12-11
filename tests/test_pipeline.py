"""End-to-end check of board finding, piece reading and move tracking on fake screenshots.

Run from the project folder:  python tests/test_pipeline.py
"""
import argparse
import random
import sys
import tempfile
from pathlib import Path

import chess
import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chess_ease as ce
from synth_board import render

tmp = Path(tempfile.mkdtemp(prefix="chess_ease_test_"))
ce.TEMPLATES_PATH = tmp / "templates.npz"
ce.CONFIG_PATH = tmp / "config.json"

failures = 0


def check(name, ok, detail=""):
    global failures
    if not ok:
        failures += 1
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail else ""))


def read(img):
    geom = ce.find_board(img)
    if geom is None:
        return None
    board_img, _ = ce.crop_board(img, geom)
    an = ce.analyze(board_img)
    grid, unknown = ce.read_grid(an, ce.load_templates())
    return geom, an, grid, unknown


# 1. board finding on the start position, several sizes and offsets
for cell, origin in ((64, (100, 50)), (80, (210, 90)), (97, (333, 21))):
    img = render(chess.Board(), cell=cell, origin=origin)
    g = ce.find_board(img)
    ok = g is not None and abs(g[0] - origin[0]) <= 1 and abs(g[1] - origin[1]) <= 1 and abs(g[2] - cell) < 0.6
    check(f"find_board cell={cell}", ok, str(g))

# 1b. fractional square sizes with blurred edges, like a browser at 80% zoom (73.6px squares)
for factor in (0.92, 0.8, 1.13):
    cell, origin = 80, (210, 90)
    img = cv2.resize(render(chess.Board(), cell=cell, origin=origin), None, fx=factor, fy=factor,
                     interpolation=cv2.INTER_AREA)
    g = ce.find_board(img)
    want_s = cell * factor
    ok = (g is not None and abs(g[0] - origin[0] * factor) <= 2 and abs(g[1] - origin[1] * factor) <= 2
          and abs(g[2] - want_s) <= 0.5)
    check(f"find_board on a blurred board, scale {factor} ({want_s:.1f}px squares)", ok, str(g))

# 1d. textured (wood-grain) boards are found without a saved calibration
for noise in (6, 10, 14):
    cell, origin = 80, (210, 90)
    g = ce.find_board(render(chess.Board(), cell=cell, origin=origin, theme="wood", noise=noise))
    ok = g is not None and abs(g[0] - origin[0]) <= 2 and abs(g[1] - origin[1]) <= 2 and abs(g[2] - cell) <= 0.6
    check(f"find_board on a wood-grain board (texture {noise})", ok, str(g))

# 1e. a board with an edge hidden (cut off by a bar or the window) is not accepted
for edge in ("bottom", "right", "top", "left"):
    img = render(chess.Board(), cell=80, origin=(210, 90))
    covered = {"bottom": (slice(90 + 8 * 80 - 40, None), slice(None)), "top": (slice(None, 90 + 40), slice(None)),
               "right": (slice(None), slice(210 + 8 * 80 - 40, None)), "left": (slice(None), slice(None, 210 + 40))}[edge]
    img[covered] = (43, 46, 49)
    check(f"a board with its {edge} edge hidden is rejected", ce.find_board(img) is None)

# 1c. learn and read on such a blurred board
blurred = lambda b, **kw: cv2.resize(render(b, **kw), None, fx=0.92, fy=0.92, interpolation=cv2.INTER_AREA)

# 2. learn from a start position (white at the bottom), then from black at the bottom
img_path = tmp / "start.png"
cv2.imwrite(str(img_path), render(chess.Board(), cell=80))
ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False))

# 3. read random mid-game positions at different sizes / orientations
rng = random.Random(7)
bad = total = waits = 0   # "waits": a square could not be read, so the program just waits
for n in range(60):
    b = chess.Board()
    for _ in range(rng.randint(4, 90)):
        if b.is_game_over():
            break
        b.push(rng.choice(list(b.legal_moves)))
    flip = rng.random() < 0.5
    cell = rng.choice([56, 64, 72, 80, 96])
    last = b.peek() if b.move_stack else None
    img = render(b, cell=cell, flip=flip, last_move=last, origin=(rng.randint(20, 300), rng.randint(20, 100)))
    res = read(img)
    total += 1
    if res is None:
        bad += 1
        print("  no board found", n, cell, flip)
        continue
    _, an, grid, unknown = res
    if unknown:
        waits += 1
        continue
    options = [o.board_fen() for o in ce.candidate_boards(grid, not flip, limit=5000)]
    if b.board_fen() not in options:
        bad += 1
        print(f"  WRONG #{n} cell={cell} flip={flip}")
        print("   want", b.board_fen())
        print("   got ", options[0])
check(f"read {total} random positions without a wrong read", bad == 0, f"{bad} wrong, {waits} unreadable (wait)")
check("at most 25% of boards unreadable", waits <= total * 0.25, f"{waits}/{total}")

# 3b. the same on blurred, fractional boards (learn at 0.92 scale, then read)
cv2.imwrite(str(img_path), blurred(chess.Board(), cell=80))
ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False))
rng = random.Random(11)
bad = waits = 0
for n in range(25):
    b = chess.Board()
    for _ in range(rng.randint(4, 90)):
        if b.is_game_over():
            break
        b.push(rng.choice(list(b.legal_moves)))
    flip = rng.random() < 0.5
    res = read(blurred(b, cell=80, flip=flip, last_move=b.peek() if b.move_stack else None))
    if res is None:
        waits += 1
        continue
    _, an, grid, unknown = res
    if unknown:
        waits += 1
    elif b.board_fen() not in [o.board_fen() for o in ce.candidate_boards(grid, not flip, limit=5000)]:
        bad += 1
check("read 25 blurred fractional-size positions without a wrong read", bad == 0, f"{bad} wrong, {waits} unreadable")
check("at most 25% of blurred boards unreadable", waits <= 6, f"{waits}/25")

# 3c. two different looks (piece set + board theme) taught together with `learn --add`
look_a = dict(style="solid", theme="green")
look_b = dict(style="cream", theme="brown")
cv2.imwrite(str(img_path), render(chess.Board(), cell=80, **look_a))
ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False))
cv2.imwrite(str(img_path), render(chess.Board(), cell=80, **look_b))
ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False, add=True))
rng = random.Random(21)
for name, look in (("first look", look_a), ("second look", look_b)):
    bad = waits = 0
    for n in range(20):
        b = chess.Board()
        for _ in range(rng.randint(4, 90)):
            if b.is_game_over():
                break
            b.push(rng.choice(list(b.legal_moves)))
        flip = rng.random() < 0.5
        res = read(render(b, cell=80, flip=flip, last_move=b.peek() if b.move_stack else None, **look))
        if res is None or res[3]:
            waits += 1
        elif b.board_fen() not in [o.board_fen() for o in ce.candidate_boards(res[2], not flip, limit=5000)]:
            bad += 1
    check(f"after learn --add: {name} reads without a wrong read", bad == 0 and waits <= 5, f"{bad} wrong, {waits}/20 unreadable")

# 3d. learn from a game already in progress, with --moves (Black at the bottom, a third look)
look_c = dict(style="big", theme="blue")
mid = chess.Board()
for san in "e4 c5 Nf3 d6".split():
    mid.push_san(san)
cv2.imwrite(str(img_path), render(mid, cell=80, flip=True, last_move=mid.peek(), **look_c))
ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False, add=True, moves="1. e4 c5 2. Nf3 d6"))
bad = waits = 0
for n in range(20):
    b = chess.Board()
    for _ in range(rng.randint(4, 90)):
        if b.is_game_over():
            break
        b.push(rng.choice(list(b.legal_moves)))
    flip = rng.random() < 0.5
    res = read(render(b, cell=80, flip=flip, last_move=b.peek() if b.move_stack else None, **look_c))
    if res is None or res[3]:
        waits += 1
    elif b.board_fen() not in [o.board_fen() for o in ce.candidate_boards(res[2], not flip, limit=5000)]:
        bad += 1
check("learned from a game in progress (--moves): reads without a wrong read", bad == 0 and waits <= 5,
      f"{bad} wrong, {waits}/20 unreadable")
for wrong_moves in ("d4", "e4 e4"):
    try:
        ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False, moves=wrong_moves))
        refused = False
    except SystemExit:
        refused = True
    check(f"learn refuses moves that do not match the screen ({wrong_moves!r})", refused)

# re-learn the plain look for the checks below
cv2.imwrite(str(img_path), render(chess.Board(), cell=80))
ce.cmd_learn(argparse.Namespace(image=str(img_path), monitor=1, manual=False))

# 3e. where the on-screen outlines go (board 640px wide, 80px squares)
check("outline for e2, white at the bottom", ce.square_rect(chess.E2, True, 640) == (320, 480, 400, 560))
check("outline for e2, black at the bottom", ce.square_rect(chess.E2, False, 640) == (240, 80, 320, 160))
check("outline for a8, white at the bottom", ce.square_rect(chess.A8, True, 640) == (0, 0, 80, 80))
check("outline for h1 (top-left when black is at the bottom)", ce.square_rect(chess.H1, False, 640) == (0, 0, 80, 80))
check("outline for h8 (bottom-left when black is at the bottom)", ce.square_rect(chess.H8, False, 640) == (0, 560, 80, 640))

# 3f. the wording of the log, especially promotions
promo = chess.Board("1r5k/P7/8/8/8/8/8/K7 w - - 0 1")
take_promo, plain_promo = chess.Move.from_uci("a7b8q"), chess.Board("7k/P7/8/8/8/8/8/K7 w - - 0 1")
check("promotion with a capture names the piece taken",
      ce.promotion_words(promo, take_promo) == "pawn a7 to b8, taking the rook on b8")
check("plain promotion", ce.promotion_words(plain_promo, chess.Move.from_uci("a7a8r")) == "pawn a7 to a8")
check("the piece to promote to is named", ce.PIECE_NAMES[chess.KNIGHT].upper() == "KNIGHT"
      and ce.PIECE_NAMES[chess.QUEEN].upper() == "QUEEN")
start_board = chess.Board()
check("move in words", ce.move_words(start_board, chess.Move.from_uci("g1f3")) == "move the knight from g1 to f3")
castle_board = chess.Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
check("castling in words", "castle kingside" in ce.move_words(castle_board, chess.Move.from_uci("e1g1")))
capture_board = chess.Board("4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 1")
check("capture in words", ce.move_words(capture_board, chess.Move.from_uci("e4d5")) == "pawn on e4 takes the pawn on d5")
check("numbered moves", ce.numbered(12, chess.WHITE, "Nf3") == "12. Nf3" and ce.numbered(12, chess.BLACK, "e5") == "12... e5")
check("score text from the player's side", ce.score_info(chess.engine.PovScore(chess.engine.Cp(150), chess.WHITE), chess.WHITE)[:2] == ("+1.50", "green")
      and ce.score_info(chess.engine.PovScore(chess.engine.Cp(150), chess.WHITE), chess.BLACK)[1] == "red"
      and ce.score_info(chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE), chess.WHITE)[0] == "mate in 3")
ce.log.color = False
check("log text is plain when colour is off", ce.log.p("e4", "bold", "green") == "e4")
ce.log.color = True
check("log text is coloured when colour is on", ce.log.p("e4", "bold", "green") == "\x1b[1;92me4\x1b[0m")
ce.log.color = False


# the pinned live panel: draws, follows resizes, and stays out of the way when it cannot fit
import io, os, shutil


class _Tty(io.StringIO):
    def isatty(self):
        return True


def _dashboard_run(cols, rows):
    real_out, real_size = sys.stdout, shutil.get_terminal_size
    shutil.get_terminal_size = lambda fallback=None: os.terminal_size((cols, rows))
    sys.stdout = buf = _Tty()
    ce.log.color = True
    try:
        dash = ce.Dashboard({"suggested": 2, "clicked": 1, "you": 3, "opponent": 3}, 0)
        dash.start()
        dash.set(board=chess.Board(), status="Your move", best="1. e4", eval_text="+0.30", eval_value=0.3,
                 eval_tone="green", depth=12)
        dash.moves.append((True, "1. e4"))
        dash.update(force=True)
        ce.log.live("depth 5  +0.2  1. e4 e5")
        ce.log.info("hello")
        active = dash.active
        dash.stop()
        return active, buf.getvalue()
    finally:
        sys.stdout, shutil.get_terminal_size = real_out, real_size
        ce.log.color = False
        ce.log.dash = None


active, text = _dashboard_run(110, 36)
check("dashboard draws on a big enough colour terminal",
      active and "Eval" in text and "1. e4" in text and "\x1b[18;36r" in text and "hello" in text and text.endswith("\n"))
active, text = _dashboard_run(110, 20)
check("dashboard falls back to a compact panel on a short window", active and "CHESS EASE" in text and "Eval" not in text)
active, text = _dashboard_run(60, 40)
check("dashboard falls back to a compact panel on a narrow window", active and "CHESS EASE" in text)
active, text = _dashboard_run(30, 10)
check("dashboard hides itself when even the compact panel does not fit", not active and "too small" in text)
sys.stdout.flush()

# 4. who moved last, from highlights
b = chess.Board()
b.push_san("e4")
res = read(render(b, last_move=b.peek()))
check("last mover after 1.e4 is white", ce.last_mover(res[1], res[2]) == chess.WHITE)

# 5. tracker follows a whole game, including castling / captures / promotion-ish play
for seed in range(5):
    rng = random.Random(seed)
    b = chess.Board()
    tr = ce.Tracker()
    ok = True
    for ply in range(120):
        if b.is_game_over():
            break
        b.push(rng.choice(list(b.legal_moves)))
        obs = chess.Board(None)
        for sq, pc in b.piece_map().items():
            obs.set_piece_at(sq, pc)
        tr.sync(obs, b.turn)
        if tr.board.board_fen() != b.board_fen() or tr.board.turn != b.turn:
            ok = False
            print(f"  tracker drifted at ply {ply}, seed {seed}")
            break
    check(f"tracker game seed={seed}", ok)

print(f"\n{failures} failure(s)")
sys.exit(1 if failures else 0)
