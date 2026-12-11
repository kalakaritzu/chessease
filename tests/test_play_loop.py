"""Runs the real `play` loop against a simulated chess site.

The "site" draws the board from a game state, accepts click-click moves (with a promotion
menu), and answers with a random opponent move after a delay, hiding the moving piece
while it "animates". Screen capture, mouse, keyboard and the clock are faked; Stockfish
is real. A scenario passes if the program only ever clicks legal moves for its own side
and gets through the requested number of moves.

Run from the project folder:  python tests/test_play_loop.py
"""
import argparse
import contextlib
import io
import json
import random
import sys
import tempfile
import types
from pathlib import Path

import chess
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chess_ease as ce
from synth_board import render

tmp = Path(tempfile.mkdtemp(prefix="chess_ease_play_"))
ce.TEMPLATES_PATH = tmp / "templates.npz"
ce.CONFIG_PATH = tmp / "config.json"
PAGE = (1500, 1150)


STATS = {"own promotions": 0, "own castles": 0}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Sim:
    def __init__(self, clock, fen=None, my_color=chess.WHITE, cell=80, origin=(210, 90), theme="green",
                 style="solid", noise=0, max_my_moves=6, seed=0, pre_moves=0, reply_delay=1.0, anim=0.35,
                 highlight="yellow", swap_after=None, relook=None, flaky=0, opp_engine=False, both=False):
        self.clock, self.rng = clock, random.Random(seed)
        self.board = chess.Board(fen) if fen else chess.Board()
        for _ in range(pre_moves):
            if not self.board.is_game_over():
                self.board.push(self.rng.choice(list(self.board.legal_moves)))
        self.my_color, self.flip = my_color, my_color == chess.BLACK
        self.cell, self.origin, self.theme, self.style, self.noise = cell, origin, theme, style, noise
        self.highlight, self.max_my_moves = highlight, max_my_moves
        self.reply_delay, self.anim = reply_delay, anim
        self.selected = self.promo = None
        self.reply_at = None
        self.anim_until, self.anim_sq = -1, None
        self.my_moves, self.errors, self.opp_moves = [], [], []
        self.done_at = None
        self.timed_out = False
        self.swap_after, self.swapped, self.swap_time = swap_after, False, None
        self.counts = {"own castle": 0, "own promotion": 0}
        self.opp = None   # an opponent that plays strong moves (so the program's predictions come true)
        if opp_engine:
            self.opp = chess.engine.SimpleEngine.popen_uci(str(ce.ENGINE_PATH))
            self.opp.configure({"Threads": 1, "Hash": 16})
        self.both = both   # a board where one person moves both colours: no replies, any turn is ours
        self.flaky, self.dropped = flaky, 0   # the site ignores this many destination clicks per move
        self.relook = relook   # (after this many own moves, new theme, new style): the site changes its look
        self.start = clock.time()
        self.pos = (0, 0)

    # -- the site's own clock: opponent replies, animation, end of test
    def _tick(self):
        now = self.clock.time()
        if now - self.start > 25 * self.max_my_moves + 60:   # the program is stuck
            self.timed_out = True
            raise KeyboardInterrupt
        if (self.swap_after and not self.swapped and len(self.my_moves) >= self.swap_after
                and self.board.turn == self.my_color):
            self.swap_time = self.swap_time or now + 2.0
            if now >= self.swap_time:   # a new game starts and the colours are swapped
                self.board = chess.Board()
                self.my_color = not self.my_color
                self.flip = self.my_color == chess.BLACK
                self.selected = self.promo = self.reply_at = None
                self.anim_until = -1
                self.swapped = True
        if self.relook and len(self.my_moves) >= self.relook[0]:
            self.theme, self.style = self.relook[1], self.relook[2]
        if self.reply_at is not None and self.board.is_game_over():
            self.reply_at = None
        if self.reply_at is not None and now >= self.reply_at:
            mv = (self.opp.play(self.board, chess.engine.Limit(depth=8)).move if self.opp
                  else self.rng.choice(list(self.board.legal_moves)))
            self.board.push(mv)
            self.opp_moves.append(mv)
            self.anim_until, self.anim_sq, self.reply_at = now + self.anim, mv.to_square, None
        if (self.reply_at is None and self.board.turn != self.my_color and not self.board.is_game_over()
                and self.done_at is None and not self.both):
            self.reply_at = now + self.reply_delay
        if self.done_at is None and (len(self.my_moves) >= self.max_my_moves or self.board.is_game_over()):
            self.done_at = now + 3.0   # let the program see the final position, then stop it
        if self.done_at is not None and now >= self.done_at:
            raise KeyboardInterrupt

    def page(self):
        self._tick()
        hidden = (self.anim_sq,) if self.clock.time() < self.anim_until else ()
        last = self.board.peek() if self.board.move_stack else None
        return render(self.board, cell=self.cell, flip=self.flip, page=PAGE, origin=self.origin, last_move=last,
                      theme=self.theme, style=self.style, noise=self.noise, highlight=self.highlight,
                      selected=self.selected, hidden=hidden, seed=1)

    # -- mouse
    def square_at(self, x, y):
        col, row = int((x - self.origin[0]) // self.cell), int((y - self.origin[1]) // self.cell)
        if not (0 <= col < 8 and 0 <= row < 8):
            return None
        f, r = (7 - col, row) if self.flip else (col, 7 - row)
        return chess.square(f, r)

    def _play(self, move):
        self.counts["own castle"] += self.board.is_castling(move)
        self.counts["own promotion"] += bool(move.promotion)
        self.board.push(move)
        self.my_moves.append(move)
        self.selected = None
        self.dropped = 0
        self.reply_at = None if self.both else self.clock.time() + self.reply_delay

    def click(self):
        sq = self.square_at(*self.pos)
        b = self.board
        if sq is None:
            self.errors.append(f"click off the board at {self.pos}")
            return
        if self.done_at is not None:   # test is over; the program just has not been stopped yet
            return
        if self.both:
            self.my_color = b.turn
        if b.turn != self.my_color:
            self.errors.append(f"clicked {chess.square_name(sq)} when it was not my turn")
            return
        if self.promo is not None:                       # promotion menu is open
            mv, self.promo = self.promo, None
            if sq == mv.to_square:
                self._play(chess.Move(mv.from_square, mv.to_square, chess.QUEEN))
            else:
                self.errors.append("promotion menu dismissed without choosing the queen")
            return
        piece = b.piece_at(sq)
        if self.selected is None:
            if piece and piece.color == self.my_color:
                self.selected = sq
            else:
                self.errors.append(f"first click on {chess.square_name(sq)} is not one of my pieces")
            return
        if sq == self.selected:
            self.errors.append("clicked the selected piece again (deselected it)")
            self.selected = None
            return
        if self.dropped < self.flaky:   # a quick click on the destination that the site misses
            self.dropped += 1
            return
        plain = chess.Move(self.selected, sq)
        if chess.Move(self.selected, sq, chess.QUEEN) in b.legal_moves:
            self.promo = plain
        elif plain in b.legal_moves:
            self._play(plain)
        elif piece and piece.color == self.my_color:
            self.selected = sq
        else:
            self.errors.append(f"illegal move {chess.square_name(self.selected)}{chess.square_name(sq)}")
            self.selected = None


def install_fakes(sim, clock):
    class FakeSct:
        monitors = [None, {"left": 0, "top": 0, "width": PAGE[0], "height": PAGE[1]}]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def grab(self, region):
            img = sim.page()
            x, y, w, h = region["left"], region["top"], region["width"], region["height"]
            crop = img[y:y + h, x:x + w]
            return np.dstack([crop, np.full(crop.shape[:2], 255, np.uint8)])   # BGRA like mss

    ce.mss = types.SimpleNamespace(mss=lambda: FakeSct(), MSS=lambda: FakeSct())
    ce.time = clock

    class FailSafe(Exception):
        pass

    def move_to(x, y, duration=0):
        sim.pos = (x, y)
        clock.sleep(duration)

    sys.modules["pyautogui"] = types.SimpleNamespace(
        FailSafeException=FailSafe, PAUSE=0, moveTo=move_to, click=lambda: sim.click(),
        mouseDown=lambda: None, mouseUp=lambda: sim.click())
    sys.modules["keyboard"] = types.SimpleNamespace(add_hotkey=lambda *a, **k: None)


def run(name, expect_moves=None, learn_flip=None, allowed_errors=(), think=0.05, must_print=None, lose=False, **kw):
    clock = Clock()
    sim = Sim(clock, **kw)
    flip = sim.flip if learn_flip is None else learn_flip
    img = render(chess.Board(), cell=sim.cell, flip=flip, page=PAGE, origin=sim.origin, theme=sim.theme,
                 style=sim.style, noise=sim.noise, highlight=sim.highlight, seed=1)
    cv2.imwrite(str(tmp / "start.png"), img)
    if sim.noise:   # textured board: use a saved calibration
        ce.CONFIG_PATH.write_text(json.dumps({"x": sim.origin[0], "y": sim.origin[1], "s": sim.cell}))
    ce.cmd_learn(argparse.Namespace(image=str(tmp / "start.png"), monitor=1, manual=bool(sim.noise)))
    install_fakes(sim, clock)
    args = argparse.Namespace(auto=True, color=None, movetime=think, skill=20, elo=None, threads=2, hash=16,
                              interval=0.1, settle=0.4, no_promo_click=False, monitor=1, manual=bool(sim.noise),
                              image=None, both=bool(kw.get("both")), lose=lose)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        ce.cmd_play(args)
    if sim.opp:
        sim.opp.quit()
    STATS["own promotions"] += sim.counts["own promotion"]
    STATS["own castles"] += sim.counts["own castle"]
    want = expect_moves if expect_moves is not None else sim.max_my_moves
    sim.errors = [e for e in sim.errors if e not in allowed_errors]   # errors the scenario expects
    ok = not sim.errors and not sim.timed_out and (len(sim.my_moves) >= want or sim.board.is_game_over())
    if must_print and must_print not in out.getvalue():
        ok = False
        sim.errors.append(f"the output never said {must_print!r}")
    print(("PASS " if ok else "FAIL ") + f"{name}: {len(sim.my_moves)} own moves, {len(sim.opp_moves)} opponent "
          f"moves, {len(sim.errors)} errors, {clock.t - 1000:.0f}s simulated"
          + (" (STUCK)" if sim.timed_out else ""), flush=True)
    if not ok:
        for e in sim.errors[:5]:
            print("    error:", e)
        print("    program output:\n      " + "\n      ".join(out.getvalue().strip().splitlines()[-12:]))
    return ok


def fuzz(n):
    """Random look, size, colour and starting point; plenty of moves so captures,
    promotions and castles come up."""
    from synth_board import STYLES, THEMES
    rng = random.Random(2024)
    out = []
    for i in range(n):
        theme = rng.choice([t for t in THEMES if t != "wood"])
        style = rng.choice(["solid", "big", "gray"])
        cell = rng.choice([64, 72, 80, 96])
        color = rng.choice([chess.WHITE, chess.BLACK])
        out.append(run(f"fuzz #{i}: {theme}/{style} cell={cell} {'white' if color else 'black'}",
                       theme=theme, style=style, cell=cell, my_color=color, pre_moves=rng.choice([0, 0, 10, 25]),
                       origin=(rng.randint(30, 250), rng.randint(30, 120)), max_my_moves=rng.randint(8, 20),
                       seed=rng.randint(0, 10 ** 6), highlight=rng.choice(["yellow", "lime"])))
    return out


if "--fuzz" in sys.argv:
    results = fuzz(int(sys.argv[sys.argv.index("--fuzz") + 1]))
    print(f"\n{results.count(False)} of {len(results)} fuzz game(s) failed; exercised: {STATS}")
    sys.exit(1 if False in results else 0)

results = [
    run("start as white (green/solid)"),
    run("start as black, board flipped (brown/big)", my_color=chess.BLACK, theme="brown", style="big", cell=72,
        origin=(150, 60), seed=2),
    run("join a game in progress as white (blue)", theme="blue", pre_moves=15, seed=3, cell=88, origin=(300, 120)),
    run("join a game in progress as black (gray)", my_color=chess.BLACK, theme="gray", pre_moves=18, seed=4,
        highlight="lime"),
    run("promotion with the queen menu", fen="8/P6k/8/8/8/8/6p1/K7 w - - 0 1", max_my_moves=3, seed=5),
    run("castling position", fen="r3k2r/pppq1ppp/2npbn2/2b1p3/2B1P3/2NPBN2/PPPQ1PPP/R3K2R w KQkq - 0 1",
        max_my_moves=4, seed=6),
    run("textured wood board with saved calibration", theme="wood", noise=8, max_my_moves=4, seed=7),
    run("long game as white", max_my_moves=14, seed=8, theme="brown", cell=64, origin=(120, 40)),
    run("castling rights guessed wrong when joining a game in progress",
        fen="r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w - - 0 1", max_my_moves=4, seed=11,
        allowed_errors=("illegal move e1g1",)),   # one refused click is how it finds out
    run("site changes its piece set and board colours mid-game (self-repair)", relook=(2, "blue", "big"),
        max_my_moves=7, seed=12),
    run("site misses the quick clicks: retries slower, without deselecting", flaky=2, max_my_moves=4, seed=13),
    run("automatic thinking time", think=None, max_my_moves=5, seed=14),
    run("pondering: an opponent that plays the expected replies", think=None, opp_engine=True, max_my_moves=6,
        seed=15, must_print="(pondered)"),
    run("one program plays both colours (best moves)", both=True, max_my_moves=8, seed=16, think=0.05),
    run("one program plays both colours (worst moves)", both=True, lose=True, max_my_moves=8, seed=17, think=0.05),
    run("new game with the colours swapped (white, then black)", swap_after=3, max_my_moves=7, seed=9),
    run("new game with the colours swapped (black, then white)", my_color=chess.BLACK, swap_after=3,
        max_my_moves=7, seed=10, theme="blue"),
]
print(f"\n{results.count(False)} scenario(s) failed")
sys.exit(1 if False in results else 0)
