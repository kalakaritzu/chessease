"""Chess Ease: reads a chess board from the screen, asks Stockfish for the best
move for the side at the bottom of the board and (optionally) clicks it.

    python chess_ease.py learn       # once per piece set, with a new game on screen
    python chess_ease.py debug       # see what the program sees
    python chess_ease.py play        # suggest moves (F8 turns on auto-click)
    python chess_ease.py play --auto
"""
import argparse
import atexit
import collections
import ctypes
import datetime
import itertools
import json
import logging
import os
import queue
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from time import perf_counter   # real clock for timing the search (the tests replace `time`)

import chess
import chess.engine
import cv2
import mss
import numpy as np

HERE = Path(__file__).parent


def _data_dir():
    """Where learned pieces, calibration and debug pictures live: next to the program when run from the
    project folder, in ~/.chessease when installed from npm (an upgrade must not wipe them)."""
    if os.environ.get("CHESSEASE_HOME"):
        return Path(os.environ["CHESSEASE_HOME"])
    if "node_modules" in HERE.parts:
        return Path.home() / ".chessease"
    return HERE


def _engine_path():
    """CHESSEASE_STOCKFISH, else the copy in the project folder, else `stockfish` on the PATH."""
    if os.environ.get("CHESSEASE_STOCKFISH"):
        return Path(os.environ["CHESSEASE_STOCKFISH"])
    bundled = HERE / "stockfish" / "stockfish" / "stockfish-windows-x86-64-universal.exe"
    if bundled.exists():
        return bundled
    try:   # downloaded by "chessease setup"
        saved = Path((DATA / "engine.txt").read_text().strip())
        if saved.exists():
            return saved
    except OSError:
        pass
    found = shutil.which("stockfish")
    return Path(found) if found else bundled


DATA = _data_dir()
DATA.mkdir(parents=True, exist_ok=True)
ENGINE_PATH = _engine_path()
TEMPLATES_PATH = DATA / "templates.npz"
CONFIG_PATH = DATA / "config.json"
DEBUG_DIR = DATA / "debug"

WORK = 64            # resolution each square is analysed at
DESC = 32            # descriptor resolution per square
MIN_BOARD_SCORE = 0.85   # share of square corners that must show the right board colour
MIN_EDGE_SCORE = 0.3     # ...and on each outer edge of the board (labels and highlights may hide some)
SOFT_LEVELS = (170, 150, 190, 130, 210, 110, 230, 90)   # brightness cuts tried for textured boards
BLUR = 0.9               # descriptor blur (pixels at descriptor resolution)
DARK_T = 35              # how much darker than the square a pixel must be to count as "dark"
MARGIN = 0.12            # share of each square ignored at the edges (coordinate labels live there)
RESET_HOLD = 1.5         # seconds a position that is no legal continuation must persist before it is believed
LEARN_SCALES = (0.7, 0.85, 1.2, 1.45)   # extra sizes each learned piece is stored at
HILITE_T = 25            # background colour change that marks a highlighted square
MIN_SIM = 0.7            # template similarity that is always good enough
MIN_SIM_FLOOR = 0.55     # ...below this a piece is never accepted
MIN_CLEAR = 0.25         # ...in between, it must beat every other piece by this much
MIN_MARGIN = 0.10        # best match must beat the best *different* piece by this much
OCC_FACTOR = 0.6         # occupancy threshold, as a share of the way from empty to piece energy


def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# --------------------------------------------------------------------- console log

LOCK = threading.RLock()   # console output comes from the main loop and the hotkey thread


class Log:
    """Timestamped, colour-coded console output. Plain text when colour is off or the output
    is not a terminal (so tests and redirected output stay readable)."""

    TAGS = {   # tag: ANSI codes of its badge
        "INFO": "30;46", "BOARD": "97;44", "MOVE": "30;102", "PROMOTE": "1;97;45", "YOU": "30;42",
        "OPP": "30;103", "CLICK": "97;100", "AUTO": "30;106", "WAIT": "90", "WARN": "30;43",
        "ERROR": "97;41", "RESULT": "97;105", "OK": "30;42", "THINK": "30;47",
    }
    NAMES = {"red": "91", "green": "92", "yellow": "93", "blue": "94", "magenta": "95", "cyan": "96",
             "white": "97", "gray": "90", "bold": "1", "dim": "2"}

    def __init__(self):
        self.color = False
        self.dash = None   # the pinned live panel, when there is one

    def enable(self, want=True):
        """Turn colour on if asked for, we are on a terminal and NO_COLOR is not set."""
        self.color = bool(want) and sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        if self.color:
            try:   # older Windows consoles need ANSI processing switched on
                kernel = ctypes.windll.kernel32
                handle, mode = kernel.GetStdHandle(-11), ctypes.c_uint32()
                if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                    kernel.SetConsoleMode(handle, mode.value | 0x0004)
            except Exception:
                pass
        return self.color

    def p(self, text, *styles):
        """Paint text, e.g. log.p("e4", "bold", "green")."""
        codes = ";".join(self.NAMES.get(s, s) for s in styles)
        return f"\x1b[{codes}m{text}\x1b[0m" if self.color and codes else str(text)

    @staticmethod
    def columns():
        """Usable terminal width (one short of the real width so a full line never wraps by itself)."""
        return max(shutil.get_terminal_size((100, 30)).columns - 1, 20)

    def _indent(self):
        """Width of the 'TAG ' badge in front of the text."""
        return 10

    @staticmethod
    def wrap(text, width):
        """Word-wrap text that may hold colour codes. A colour that is open at a break is closed
        and opened again on the next line."""
        width = max(width, 8)
        lines, line, used, active = [], "", 0, ""
        for word in text.split(" "):
            before = active
            for m in ANSI_CODE.finditer(word):
                active = "" if m.group() == "\x1b[0m" else active + m.group()
            size = len(ANSI_CODE.sub("", word))
            if used and used + 1 + size > width:
                lines.append(line + ("\x1b[0m" if before else ""))
                line, used = before + word, size
            else:
                line, used = (line + " " + word if used else line + word), used + (1 if used else 0) + size
            while used > width and "\x1b" not in word:   # one word longer than a line (a FEN, a path)
                lines.append(line[:width])
                line, used = line[width:], used - width
        lines.append(line)
        return lines

    def _print(self, head, text, styles):
        indent = self._indent()
        painted = self.p(text, *styles) if styles else text
        with LOCK:
            for i, piece in enumerate(self.wrap(painted, self.columns() - indent)):
                print((head if i == 0 else " " * indent) + piece, flush=True)

    def line(self, tag, text="", *styles):
        badge = self.p(f" {tag:<7} ", self.TAGS[tag]) + " "
        self._print(badge, text, styles)

    def cont(self, text="", *styles):   # a further paragraph under the previous line
        self._print(" " * self._indent(), text, styles)

    def block(self, rows):
        """Pre-formatted rows (the board diagram), indented under the previous line; skipped if too narrow."""
        indent = min(self._indent(), 2) if self.columns() < self._indent() + 20 else self._indent()
        if self.columns() >= indent + 19:
            with LOCK:
                for row in rows:
                    print(" " * indent + row, flush=True)

    def gap(self):
        with LOCK:
            print(flush=True)

    def live(self, text=""):
        """One line that is rewritten in place (the engine's search). Only on a real terminal;
        an empty text erases it."""
        if self.dash is not None and self.dash.active:   # the pinned panel shows it instead
            self.dash.thinking = text
            self.dash.update()
            return
        if not sys.stdout.isatty():
            return
        room = self.columns() - self._indent()
        text = text if len(text) <= room else text[:max(room - 3, 0)] + "..."
        head = self.p(" THINK   ", self.TAGS["THINK"]) + " " if text else ""
        with LOCK:
            print("\r" + head + self.p(text, "gray") + "\x1b[K", end="" if text else "\r", flush=True)

    def __getattr__(self, name):   # log.info("..."), log.move("...", "bold"), ...
        tag = name.upper()
        if tag in Log.TAGS:
            return lambda text="", *styles: self.line(tag, text, *styles)
        raise AttributeError(name)


ANSI_CODE = re.compile(r"\x1b\[[0-9;]*m")
log = Log()


BANNER = r'''
      ,....,
      ,::::::<
     ,::/^\"``.
    ,::/, `   e`.
   ,::; |        '.
   ,::|  \___,-.  c)
   ;::|     \   '-'
   ;::|      \
   ;::|   _.=`\
   `;:|.=` _.=`\
     '|_.=`   __\
     `\_..==`` /
      .'.___.-'.
     /          \
    ('--......--')
    /'--......--'\
    `"--......--"
'''.strip("\n").splitlines()


TITLE = [   # the title, already coloured (ANSI codes); plain text when colour is off
    "\033[0;37m \033[0;31m▄▄▄▄▄\033[0;37m \033[0;31m▄▄▄▄▄▄\033[0;37m  \033[0;31m▄▄▄▄▄\033[0;37m  \033[0;31m▄▄▄▄▄\033[0;37m  \033[0;31m▄▄▄▄▄\033[0;37m       \033[0;31m▄▄▄▄▄\033[0;37m  \033[0;31m▄▄▄▄▄\033[0;37m  \033[0;31m▄▄▄▄▄\033[0;37m  \033[0;31m▄▄▄▄▄\033[0m",
    "\033[0;91;41m▒\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0;37m \033[0;91;41m░\033[0;97m█\033[0;91;41m░░\033[0;97;44m█\033[0;91;41m░\033[0;37m \033[0;91;41m▒\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0;37m \033[0;91;41m░\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0;37m \033[0;91;41m░\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0;37m      \033[0;91;41m▒\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0;37m \033[0;91;41m░\033[0;97;41m▄▀▀\033[0;97;44m█\033[0;91;41m░\033[0;37m \033[0;91;41m░\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0;37m \033[0;91;41m▒\033[0;97;41m▄▀▀▀\033[0;91;41m░\033[0m",
    "\033[0;91;41m▓\033[0;97;44m█\033[0;91;41m▓\033[0;37m    \033[0;91;41m▒\033[0;97;44m█\033[0;97;43m▀▀\033[0;97;44m█\033[0;91;41m▒\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;97;41m▀▀\033[0;91;41m▒\033[0;37m  \033[0;91;41m▒\033[0;97;43m▀▀▀\033[0;97;44m█\033[0;91;41m▒\033[0;37m \033[0;91;41m▒\033[0;97;43m▀▀▀\033[0;97;44m█\033[0;91;41m▒\033[0;37m      \033[0;91;41m▓\033[0;97;44m█\033[0;97;41m▀▀\033[0;91;41m▒\033[0;37m  \033[0;91;41m▒\033[0;97;44m█\033[0;97;43m▄▄\033[0;97;44m█\033[0;91;41m▒\033[0;37m \033[0;91;41m▒\033[0;97;43m▀▀▀\033[0;97;44m█\033[0;91;41m▒\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;97;41m▀▀\033[0;91;41m▒\033[0;37m \033[0m",
    "\033[0;91;41m█\033[0;97m█\033[0;97;43m▄▄▄\033[0;91;41m▓\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;91;41m▒▓\033[0;97;44m█\033[0;91;41m▓\033[0;37m \033[0;91;41m█\033[0;97;44m█\033[0;97;41m▄▄▄\033[0;91;41m▓\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;97;43m▄▄▀\033[0;91;41m▓\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;97;43m▄▄▀\033[0;91;41m▓\033[0;37m      \033[0;91;41m█\033[0;97;44m█\033[0;97;41m▄▄▄\033[0;91;41m▓\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;91;41m▒▓\033[0;97;44m█\033[0;91;41m▓\033[0;37m \033[0;91;41m▓\033[0;97;44m█\033[0;97;43m▄▄▀\033[0;91;41m▓\033[0;37m \033[0;91;41m█\033[0;97;44m█\033[0;97;41m▄▄▄\033[0;91;41m▓\033[0m",
    "\033[0;91m▀▀▀▀▀▀\033[0;37m \033[0;91m▀▀▀▀▀▀\033[0;37m \033[0;91m▀▀▀▀▀▀\033[0;37m \033[0;91m▀▀▀▀▀\033[0;37m  \033[0;91m▀▀▀▀▀\033[0;37m       \033[0;91m▀▀▀▀▀▀\033[0;37m \033[0;91m▀▀▀▀▀▀\033[0;37m \033[0;91m▀▀▀▀▀\033[0;37m  \033[0;91m▀▀▀▀▀▀\033[0m",
]


def show_banner():
    """Clear the terminal and draw the knight with the title next to it. On narrower terminals the
    title goes above the knight, and on very narrow ones only what fits is drawn."""
    if sys.stdout.isatty():
        if log.color:
            print("\x1b[2J\x1b[3J\x1b[H", end="", flush=True)
        else:
            os.system("cls" if os.name == "nt" else "clear")
    title = [row if log.color else ANSI_CODE.sub("", row) for row in TITLE]
    title_w = max(len(ANSI_CODE.sub("", row)) for row in TITLE)
    knight_w = max(len(r) for r in BANNER)
    cols = log.columns()
    if cols >= knight_w + 4 + title_w:   # side by side, the title around the middle of the knight
        top = (len(BANNER) - len(TITLE)) // 2
        for i, row in enumerate(BANNER):
            text = title[i - top] if 0 <= i - top < len(title) else ""
            print(log.p(row.ljust(knight_w + 4), "bold", "yellow") + text, flush=True)
    else:
        if cols >= title_w:
            print("\n".join(title), flush=True)
            print(flush=True)
        if cols >= knight_w + 2:
            print("\n".join(log.p(row, "bold", "yellow") for row in BANNER), flush=True)
    print(flush=True)


def visible_len(text):
    return len(ANSI_CODE.sub("", text))


def clip(text, width):
    """Cut text to `width` visible characters, keeping its colour codes."""
    out, shown = [], 0
    for m in re.finditer(r"\x1b\[[0-9;]*m|.", text, re.S):
        token = m.group()
        if token.startswith("\x1b["):
            out.append(token)
        elif shown < width:
            out.append(token)
            shown += 1
    return "".join(out) + ("\x1b[0m" if "\x1b[" in text else "")


def pad(text, width):
    text = clip(text, width)
    return text + " " * (width - visible_len(text))


class Dashboard:
    """A live panel pinned to the top of the terminal: the title and knight, the board, and the
    status (evaluation, what the engine is thinking, recent moves). The log keeps scrolling below it
    (the terminal's scroll region starts under the panel). Does nothing when the output is not a
    colour terminal. Follows the window size: the full panel when there is room, a compact five-line
    one on a small window, and none (just the log) when even that does not fit. Resizing redraws it."""

    BOARD_W = 22
    MIN_ROWS = 26

    def __init__(self, stats=None, started=None):
        self.enabled = self.active = False
        self.size = None
        self.mode = None   # "full", "compact" or None
        self.board, self.bottom_white, self.last_move = None, True, None
        self.status, self.tone = "Starting", "gray"
        self.side, self.auto = "", False
        self.eval_value, self.eval_text, self.eval_tone, self.depth = None, "", "gray", None
        self.best = self.plan = self.line = self.thinking = ""
        self.moves = collections.deque(maxlen=10)   # (is_me, "10. Qa3")
        self.stats, self.started = stats, started
        self.last_draw = 0.0

    def set(self, **fields):
        for key, value in fields.items():
            setattr(self, key, value)

    def start(self):
        self.enabled = sys.stdout.isatty() and log.color
        if self.enabled:
            log.dash = self
            atexit.register(self.stop)   # never leave the terminal with a pinned scroll region
            self.layout()
        return self.active

    def layout(self):
        """(Re)draw the fixed part for the current window size and set the scrolling area under it.
        The whole screen is cleared first, so nothing of an earlier size is left behind."""
        with LOCK:
            cols, rows = shutil.get_terminal_size((100, 30))
            title_w = max(visible_len(r) for r in TITLE)
            knight_w = max(len(r) for r in BANNER)
            self.size = (cols, rows)
            clear = "[r[2J[3J[H"
            if cols >= title_w + 1 and rows >= self.MIN_ROWS:
                self.mode, self.left_w = "full", title_w
                self.knight = cols >= title_w + 3 + knight_w
                self.header_h = 17 if self.knight else 16
                out = [clear]
                for i, row in enumerate(TITLE):
                    out.append(f"[{i + 1};1H{row}")
                if self.knight:
                    for i, row in enumerate(BANNER):
                        out.append(f"[{i + 1};{title_w + 3}H[1;93m{row}[0m")
            elif cols >= 34 and rows >= 12:
                self.mode, self.header_h = "compact", 6
                out = [clear]
            else:
                self.mode, self.active = None, False
                note = clip("Window too small for panel", cols - 1)
                print(clear + log.p(note, "gray"), flush=True)
                return False
            out.append(f"[{self.header_h + 1};{rows}r[{self.header_h + 1};1H")
            print("".join(out), end="", flush=True)
            self.active = True
            self._draw()
            return True

    def _release(self):
        print(f"[r[{shutil.get_terminal_size((100, 30)).lines};1H", end="", flush=True)
        self.active = False

    def stop(self):
        with LOCK:
            if self.active:
                self._release()
                print(flush=True)
            self.enabled = False
            log.dash = None

    def update(self, force=False):
        if not self.enabled:
            return
        with LOCK:
            if tuple(shutil.get_terminal_size((100, 30))) != self.size:
                self.layout()   # the window was resized
                return
            if not self.active or (not force and time.time() - self.last_draw < 0.05):
                return
            self._draw()

    def _eval_bar(self, width=16):
        if self.eval_value is None:
            return "." * width
        filled = int(round((max(-5.0, min(5.0, self.eval_value)) + 5.0) / 10.0 * width))
        return log.p("█" * filled, self.eval_tone) + log.p("░" * (width - filled), "gray")

    def _recent(self, width):
        """As many of the latest moves as fit in `width`, newest last."""
        recent, used = [], 0
        for mine, text in reversed(self.moves):
            if used + len(text) + 2 > width and recent:
                break
            recent.insert(0, log.p(text, "bold", "green" if mine else "yellow"))
            used += len(text) + 2
        return "  ".join(recent)

    def _compact_rows(self):
        dash = log.p("-", "gray")
        mode = log.p("ON", "bold", "green") if self.auto else log.p("OFF", "bold", "yellow")
        return [
            log.p(" CHESS EASE ", "1;97;41") + " " + log.p(self.status, "bold", self.tone),
            ((self._eval_bar(10) + " " + log.p(self.eval_text, "bold", self.eval_tone)
              + (log.p(f"  depth {self.depth}", "gray") if self.depth else ""))
             if self.eval_value is not None else log.p("eval", "gray") + " " + dash),
            (log.p(self.best, "bold", "green") + "  " + self.plan) if self.best else log.p("best", "gray") + " " + dash,
            log.p(self.thinking, "cyan") if self.thinking else (log.p(self.line, "gray") if self.line else dash),
            (self._recent(self.size[0] - 2) or dash) + log.p(f"   {self.side} auto ", "gray") + mode,
        ]

    def _status_rows(self, width):
        label = lambda name: log.p(f"{name:<9}", "gray")
        dash = log.p("-", "gray")   # nothing to show yet
        recent = self._recent(width - 9)
        seconds = int(time.time() - self.started) if self.started else 0
        s = self.stats or {}
        mode = log.p("ON", "bold", "green") if self.auto else log.p("OFF", "bold", "yellow")
        return [
            label("Status") + log.p(self.status, "bold", self.tone),
            label("Playing") + (self.side or log.p("-", "gray")) + f"   auto {mode}   "
            + log.p("F8 toggle  F9 quit", "gray"),
            label("Eval") + (self._eval_bar() + " " + log.p(self.eval_text, "bold", self.eval_tone)
                             + (log.p(f"  depth {self.depth}", "gray") if self.depth else "")
                             if self.eval_value is not None else dash),
            label("Best") + (log.p(self.best, "bold", "green") if self.best else dash),
            label("Plan") + (self.plan or dash),
            label("Line") + (log.p(self.line, "gray") if self.line else dash),
            label("Thinking") + (log.p(self.thinking, "cyan") if self.thinking else dash),
            label("Moves") + (recent or dash),
            label("Session") + f"{seconds // 60}m{seconds % 60:02d}s  sugg {s.get('suggested', 0)}  "
                               f"click {s.get('clicked', 0)}  you {s.get('you', 0)}  opp {s.get('opponent', 0)}",
        ]

    def _draw(self):
        self.last_draw = time.time()
        if self.mode == "compact":
            width = self.size[0] - 1
            out = ["7"] + [f"[{i + 1};1H" + pad(row, width) for i, row in enumerate(self._compact_rows())]
            print("".join(out) + "8", end="", flush=True)
            return
        width = (self.left_w if self.knight else self.size[0] - 1) - self.BOARD_W
        if self.board is not None:
            board_rows = board_lines(self.board, self.bottom_white, self.last_move)
        else:
            board_rows = board_lines(chess.Board(None), True)   # an empty board until the game is found
        status_rows = self._status_rows(width)
        out = ["\x1b7"]   # save the cursor: the log keeps writing where it was
        for i in range(9):
            left = board_rows[i] if i < len(board_rows) else ""
            out.append(f"\x1b[{7 + i};1H" + pad(left, self.BOARD_W) + pad(status_rows[i], width))
        out.append("\x1b8")
        print("".join(out), end="", flush=True)


def fail(message):
    """Print an error and stop."""
    log.error(message)
    if log.dash is not None:
        log.dash.set(status=message.split(". ")[0].rstrip("."), tone="red", thinking="")
        log.dash.update(force=True)
    sys.exit(1)


PIECE_NAMES = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
               chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}


def move_words(board, move):
    """A move in plain English, from the position before it (not for promotions: see promotion_words)."""
    a, b = chess.square_name(move.from_square), chess.square_name(move.to_square)
    piece = board.piece_at(move.from_square)
    if board.is_castling(move):
        side = "kingside" if chess.square_file(move.to_square) > chess.square_file(move.from_square) else "queenside"
        return f"castle {side}: move the king from {a} to {b} (the rook follows by itself)"
    if board.is_en_passant(move):
        return f"pawn {a} takes en passant, landing on {b}"
    victim = board.piece_at(move.to_square)
    name = PIECE_NAMES[piece.piece_type]
    if victim:
        return f"{name} on {a} takes the {PIECE_NAMES[victim.piece_type]} on {b}"
    return f"move the {name} from {a} to {b}"


def promotion_words(board, move):
    """'pawn e7 to e8' (and what it captures, if anything) for a promotion."""
    a, b = chess.square_name(move.from_square), chess.square_name(move.to_square)
    victim = board.piece_at(move.to_square)
    takes = f", taking the {PIECE_NAMES[victim.piece_type]} on {b}" if victim else ""
    return f"pawn {a} to {b}{takes}"


def numbered(fullmove, color, san):
    """'12. Nf3' for White, '12... e5' for Black."""
    return f"{fullmove}. {san}" if color == chess.WHITE else f"{fullmove}... {san}"


def board_lines(board, bottom_white, last_move=None):
    """The position as small text diagram, seen from the side at the bottom of the screen.
    White pieces are capitals, black pieces lowercase; the last move's squares are highlighted."""
    ranks = range(7, -1, -1) if bottom_white else range(8)
    files = range(8) if bottom_white else range(7, -1, -1)
    hot = {last_move.from_square, last_move.to_square} if last_move else set()
    rows = [log.p("    " + " ".join("abcdefgh"[f] for f in files), "gray")]
    for r in ranks:
        cells = []
        for f in files:
            sq = chess.square(f, r)
            piece = board.piece_at(sq)
            if piece is None:
                text = log.p(".", "gray")
            else:
                text = log.p(piece.symbol(), "bold", "white" if piece.color == chess.WHITE else "cyan")
            cells.append(log.p(text, "43;30") if sq in hot and log.color else text)
        rows.append(f"{log.p(str(r + 1), 'gray')}   " + " ".join(cells))
    return rows


def pv_text(board, pv, plies=4):
    """The engine's expected continuation as '12. Nf3 d5 13. d4'."""
    try:
        return board.variation_san(list(pv)[:plies])
    except Exception:
        return ""


# ---------------------------------------------------------------- board finding

def _pitch(group):
    """Distance between neighbouring squares, from where the flat squares sit. (Their
    flat part can be a few pixels narrower than the pitch: edges are blurred when the
    board is not a whole number of pixels per square, e.g. browser zoom 80%.)"""
    size = float(np.median([c[3] for c in group]))
    gaps = []
    for axis in (1, 2):
        centers = []
        for v in sorted(float(c[axis]) for c in group):
            if centers and v - centers[-1][-1] < 0.35 * size:
                centers[-1].append(v)
            else:
                centers.append([v])
        means = [np.mean(c) for c in centers]
        gaps += [b - a for a, b in zip(means, means[1:]) if b - a >= 0.9 * size]
    if not gaps:
        return size
    gaps.sort()
    return float(np.median([g for g in gaps if g < gaps[0] * 1.15]))


def _best_window(group, s):
    """Keep only the squares that fit one 8x8 grid: the grid-aligned window that holds
    the most of them. Drops look-alike squares elsewhere on the page."""
    if len(group) < 2:
        return group
    pts = np.array([(c[1], c[2]) for c in group], np.float64)
    best_n, best_mask = 0, None
    for ref in pts:
        d = (pts - ref) / s
        idx = np.round(d).astype(int)
        aligned = np.abs(d - idx).max(axis=1) < 0.1
        for a in range(-7, 1):
            for b in range(-7, 1):
                inside = (aligned & (idx[:, 0] >= a) & (idx[:, 0] <= a + 7)
                          & (idx[:, 1] >= b) & (idx[:, 1] <= b + 7))
                n = int(inside.sum())
                if n > best_n:
                    best_n, best_mask = n, inside
    return [c for c, keep in zip(group, best_mask) if keep]


def find_board(img):
    """Locate the 8x8 board in a BGR image. Returns (x, y, cell_size) or None.

    Flat-coloured boards are found exactly. For textured ones (wood grain, where every pixel
    differs a little) the brightness is cut at a few levels, which turns light and dark
    squares into two flat shades."""
    _find_board.hidden_edge = None
    geom = _find_board(img, None)
    if geom is not None:
        return geom
    gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (0, 0), 2)
    for level in SOFT_LEVELS:
        geom = _find_board(img, (gray > level).astype(np.uint32))
        if geom is not None:
            return geom
    return None


def _find_board(img, labels):
    """Looks for many equally sized, flat-coloured squares (the empty board squares), then
    picks the grid placement whose square corners show the two board colours alternating.
    `labels`: a per-pixel colour number for textured boards (None = use the exact colours)."""
    soft = labels is not None
    packed = labels if soft else ((img[:, :, 0].astype(np.uint32) << 16)
                                  | (img[:, :, 1].astype(np.uint32) << 8)
                                  | img[:, :, 2])
    colors, counts = np.unique(packed, return_counts=True)
    cands = []  # (color, x, y, size)
    for idx in np.argsort(-counts)[:30]:
        if counts[idx] < 600:
            break
        mask = (packed == colors[idx]).astype(np.uint8)
        if soft:   # cut the thin bridges that join squares at their corners, and specks
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
        _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
        for x, y, cw, ch, area in stats[1:]:
            if 20 <= cw <= 400 and abs(int(cw) - int(ch)) <= max(2, 0.08 * cw) and area >= 0.9 * cw * ch:
                cands.append((int(colors[idx]), int(x), int(y), int(cw), int(ch)))
    if not cands:
        return None

    best = None
    for ref in {c[3] for c in cands}:
        group = [c for c in cands if abs(c[3] - ref) <= max(2, 0.06 * ref)]
        per_color = collections.Counter(c[0] for c in group)
        board_colors = [col for col, n in per_color.most_common(2) if n >= 3]
        if len(board_colors) < 2:
            continue
        group = [c for c in group if c[0] in board_colors]
        group = _best_window(group, _pitch(group))
        if best is None or len(group) > len(best[0]):
            best = (group, board_colors)
    if best is None or len(best[0]) < 10:
        return None
    group, board_colors = best

    xs = np.array([c[1] for c in group], np.float64)
    ys = np.array([c[2] for c in group], np.float64)
    s_est = _pitch(group)
    ix = np.round((xs - xs.min()) / s_est).astype(int)
    iy = np.round((ys - ys.min()) / s_est).astype(int)
    n = len(group)
    A = np.zeros((2 * n, 3))
    A[:n, 0] = 1
    A[n:, 1] = 1
    A[:n, 2] = ix
    A[n:, 2] = iy
    (x0, y0, s), *_ = np.linalg.lstsq(A, np.concatenate([xs, ys]), rcond=None)
    if not 0.9 * s_est < s < 1.1 * s_est:
        s = s_est
    nx, ny = ix.max() + 1, iy.max() + 1
    if nx > 8 or ny > 8:
        return None
    # the flat part of a square can be narrower than the square (blurred edges): centre it
    x0 -= (s - np.mean([c[3] for c in group])) / 2
    y0 -= (s - np.mean([c[4] for c in group])) / 2

    h, w = packed.shape
    inset = max(3, int(round(0.06 * s)))
    far = s - 1 - inset
    members = list(zip(ix, iy, (c[0] for c in group)))

    def hit(ox, oy, expect, gi, gj, dx, dy):
        px, py = int(round(ox + gi * s + dx)), int(round(oy + gj * s + dy))
        return 0 <= px < w and 0 <= py < h and int(packed[py, px]) == expect[(gi + gj) % 2]

    scored = []
    for a in range(0, 8 - nx + 1):
        for b in range(0, 8 - ny + 1):
            # if the board started a columns and b rows earlier, which colour is on which squares?
            expect, consistent = {}, True
            for mx, my, col in members:
                if expect.setdefault((mx + a + my + b) % 2, col) != col:
                    consistent = False
                    break
            if not consistent:
                continue
            if len(expect) == 1:
                (q, col), = expect.items()
                expect[1 - q] = next(c for c in board_colors if c != col)
            ox, oy = x0 - a * s, y0 - b * s
            hits = total = 0
            for gi in range(8):
                for gj in range(8):
                    for dx, dy in ((inset, inset), (far, inset), (inset, far), (far, far)):
                        total += 1
                        hits += hit(ox, oy, expect, gi, gj, dx, dy)
            scored.append((hits / total, ox, oy, expect))
    if not scored:
        return None
    scored.sort(key=lambda t: -t[0])
    score, ox, oy, expect = scored[0]
    _find_board.last_score = score   # (for diagnostics)
    if score < MIN_BOARD_SCORE:
        return None
    # a wrong guess puts a whole row or column (1/8 = 0.125) off the board
    if len(scored) > 1 and scored[1][0] > score - 0.06:
        return None
    # every outer edge of the board must be visible (not hidden behind a bar or the window edge)
    edges = {"top": [(gi, 0, dx, inset) for gi in range(8) for dx in (inset, far)],
             "bottom": [(gi, 7, dx, far) for gi in range(8) for dx in (inset, far)],
             "left": [(0, gj, inset, dy) for gj in range(8) for dy in (inset, far)],
             "right": [(7, gj, far, dy) for gj in range(8) for dy in (inset, far)]}
    for name, points in edges.items():
        if np.mean([hit(ox, oy, expect, *p) for p in points]) < MIN_EDGE_SCORE:
            _find_board.hidden_edge = name
            return None
    return float(ox), float(oy), float(s)


def load_config_geometry():
    if CONFIG_PATH.exists():
        c = json.loads(CONFIG_PATH.read_text())
        return float(c["x"]), float(c["y"]), float(c["s"])
    return None


def locate_board(img, manual=False):
    geom = load_config_geometry() if manual else find_board(img)
    if geom is None and not manual:
        geom = load_config_geometry()
        if geom:
            log.warn("Auto-detect failed, using the saved calibration (config.json).")
    if geom is None:
        edge = getattr(_find_board, "hidden_edge", None)
        fail("Could not find the board. "
                 + (f"It looks like its {edge} edge is cut off or covered: make the whole board visible "
                    "(zoom the page out, or enlarge the window). " if edge else
                    "Make sure it is fully visible and nothing covers it. ")
                 + "If it is fully visible, run 'python chess_ease.py calibrate' once.")
    return geom


def crop_board(img, geom):
    x, y, s = geom
    size = int(round(8 * s))
    x, y = int(round(x)), int(round(y))
    return img[y:y + size, x:x + size], (x, y, size)


# ------------------------------------------------------------- square analysis

class Analysis:
    def __init__(self, bg, canon, energy, dark, vec):
        self.bg, self.canon, self.energy, self.dark, self.vec = bg, canon, energy, dark, vec


def _label_zones():
    """The four corners of a square (as analysed): sites draw rank and file labels there,
    and which pieces stand on labelled squares depends on which side is at the bottom."""
    zone = np.zeros((WORK, WORK), bool)
    top, bottom, side = int(0.25 * WORK), int(0.78 * WORK), int(0.17 * WORK)
    zone[:top, :side] = zone[:top, -side:] = True
    zone[bottom:, :side] = zone[bottom:, -side:] = True
    return zone


LABEL_ZONES = _label_zones()


def square_view(board_img, r, c):
    cell = board_img.shape[0] / 8
    return board_img[int(round(r * cell)):int(round((r + 1) * cell)),
                     int(round(c * cell)):int(round((c + 1) * cell))]


def ring_bg(sq):
    ring = np.concatenate([sq[:2].reshape(-1, 3), sq[-2:].reshape(-1, 3),
                           sq[:, :2].reshape(-1, 3), sq[:, -2:].reshape(-1, 3)])
    return np.median(ring, axis=0)


def analyze_square(sq, canon=None):
    """Raw background colour, outline energy, share of dark pixels and a descriptor built
    from outlines plus "much darker than the square" pixels. If the square is highlighted
    (its background differs from the normal colour `canon`), the flat background pixels are
    swapped back to the normal colour first, so highlights do not change what a piece looks like."""
    h, w = sq.shape[:2]
    raw = bgc = ring_bg(sq)
    if canon is not None and np.abs(bgc - canon).max() > HILITE_T:
        near = np.abs(sq.astype(np.int16) - bgc.astype(np.int16)).max(axis=2) <= 12
        sq = np.where(near[..., None], canon.astype(np.uint8), sq)
        bgc = canon
    m = max(2, int(round(MARGIN * min(h, w))))
    gray = cv2.cvtColor(sq[m:h - m, m:w - m], cv2.COLOR_BGR2GRAY)
    g = cv2.resize(gray, (WORK, WORK), interpolation=cv2.INTER_AREA).astype(np.float32)
    bg_gray = 0.114 * bgc[0] + 0.587 * bgc[1] + 0.299 * bgc[2]
    gx = cv2.Sobel(g / 255, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g / 255, cv2.CV_32F, 0, 1, ksize=3)
    edge = np.clip(np.sqrt(gx * gx + gy * gy) / 2, 0, 1)
    dk = (g < bg_gray - DARK_T).astype(np.float32)
    edge[LABEL_ZONES] = 0   # board coordinates (a-h, 1-8) are drawn in the corners of some squares
    dk[LABEL_ZONES] = 0
    energy, dark = float(edge.mean()), float(dk.mean())

    # Crop to the piece itself and fit it into a square, so piece size and exact
    # position on the square do not matter (and small pieces keep their detail).
    ys, xs = np.nonzero((edge > 0.2) | (dk > 0))
    if len(ys) >= 4:
        edge = edge[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        dk = dk[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    side = max(edge.shape)
    maps = []
    for mp in (edge, dk):
        canvas = np.zeros((side, side), np.float32)
        oy, ox = (side - mp.shape[0]) // 2, (side - mp.shape[1]) // 2
        canvas[oy:oy + mp.shape[0], ox:ox + mp.shape[1]] = mp
        canvas = cv2.resize(canvas, (DESC, DESC), interpolation=cv2.INTER_AREA if side > DESC else cv2.INTER_LINEAR)
        maps.append(cv2.GaussianBlur(canvas, (0, 0), BLUR).ravel())
    v = np.concatenate(maps)
    v -= v.mean()
    v /= np.linalg.norm(v) + 1e-6
    return raw, energy, dark, v


def analyze(board_img):
    views = [[square_view(board_img, r, c) for c in range(8)] for r in range(8)]
    bg = np.array([[ring_bg(views[r][c]) for c in range(8)] for r in range(8)], np.float32)
    parity = np.indices((8, 8)).sum(axis=0) % 2
    canon = [np.median(bg[parity == p], axis=0) for p in (0, 1)]  # normal colour of each square colour
    energy = np.zeros((8, 8), np.float32)
    dark = np.zeros((8, 8), np.float32)
    vec = np.zeros((8, 8, 2 * DESC * DESC), np.float32)
    for r in range(8):
        for c in range(8):
            _, energy[r, c], dark[r, c], vec[r, c] = analyze_square(views[r][c], canon[parity[r, c]])
    return Analysis(bg, canon, energy, dark, vec)


def _key(sym):
    return ("w" if sym.isupper() else "b") + sym.lower()


def _sym(key):
    return key[1].upper() if key[0] == "w" else key[1]


def save_templates(samples, occ_threshold, path=None):
    arrays = {_key(sym): np.array(vs) for sym, vs in samples.items()}
    np.savez(path or TEMPLATES_PATH, occ=np.array([occ_threshold], np.float32), **arrays)


def load_templates(path=None):
    path = path or TEMPLATES_PATH
    if not Path(path).exists():
        fail("No piece templates yet. Start a new game (pieces in the starting "
             "position) and run: python chess_ease.py learn")
    data = np.load(path)
    labels, rows = [], []
    for key in data.files:
        if key == "occ":
            continue
        for v in data[key]:
            labels.append(_sym(key))
            rows.append(v)
    return np.array(rows, np.float32), labels, float(data["occ"][0])


def read_grid(an, templates):
    """Returns (grid, unknown). Each grid cell is None (empty), a piece symbol, a tuple
    of look-alike symbols (best first; the game tracker decides) or '?' (unreadable)."""
    T, labels, occ_t = templates
    grid = [[None] * 8 for _ in range(8)]
    unknown = 0
    for r in range(8):
        for c in range(8):
            if an.energy[r, c] < occ_t:
                continue
            per_symbol = {}
            for s, label in zip(T @ an.vec[r, c], labels):
                if s > per_symbol.get(label, -1):
                    per_symbol[label] = s
            ranked = sorted(per_symbol.items(), key=lambda kv: -kv[1])
            top = ranked[0][1]
            runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
            # a so-so match is fine if no other piece comes close (e.g. a king on a bright highlight)
            if top < MIN_SIM_FLOOR or (top < MIN_SIM and top - runner_up < MIN_CLEAR):
                grid[r][c] = "?"
                unknown += 1
                continue
            near = [sym for sym, s in ranked if s >= top - MIN_MARGIN][:3]
            grid[r][c] = near[0] if len(near) == 1 else tuple(near)
    return grid, unknown


def unreadable_squares(grid, bottom_white):
    """Names (e.g. 'd1') of the squares read_grid could not make out."""
    names = []
    for r in range(8):
        for c in range(8):
            if grid[r][c] == "?":
                file, rank = (c, 7 - r) if bottom_white is not False else (7 - c, r)
                names.append(chess.square_name(chess.square(file, rank)))
    return names


FAST_SETTLE = 0.1   # a picture that is the tracked position plus one legal move only has to hold this long


def is_quick_move(grid, bottom_white, tracked, cache={}):
    """True if the screen shows exactly the tracked position plus one legal move: that is almost
    certainly a finished move, not a piece in flight, so it does not need the full settle time."""
    if any(isinstance(cell, tuple) or cell == "?" for row in grid for cell in row):
        return False
    key = tracked.fen()
    if cache.get("key") != key:
        after = set()
        for move in tracked.legal_moves:
            tracked.push(move)
            after.add(tracked.board_fen())
            tracked.pop()
        cache["key"], cache["after"] = key, after
    return grid_to_board(grid, bottom_white).board_fen() in cache["after"]


def best_label(cell):
    return cell[0] if isinstance(cell, tuple) else cell


def candidate_boards(grid, bottom_white, limit=8, prior=None):
    """The piece placements the screen could mean, best guess first (look-alike pieces
    multiply the options). With `prior` (the tracked board), a look-alike square keeps
    the piece that was already there, which leaves only the squares that changed."""
    spots = [(r, c) for r in range(8) for c in range(8) if isinstance(grid[r][c], tuple)]
    options = []
    for r, c in spots:
        before = prior.piece_at(to_square(r, c, bottom_white)) if prior else None
        options.append((before.symbol(),) if before and before.symbol() in grid[r][c] else grid[r][c])
    out = []
    for combo in itertools.product(*options):
        g = [row[:] for row in grid]
        for (r, c), sym in zip(spots, combo):
            g[r][c] = sym
        out.append(grid_to_board(g, bottom_white))
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------- orientation and turns

def to_square(row, col, bottom_white):
    f, r = (col, 7 - row) if bottom_white else (7 - col, row)
    return chess.square(f, r)


def to_cell(sq, bottom_white):
    f, r = chess.square_file(sq), chess.square_rank(sq)
    return (7 - r, f) if bottom_white else (r, 7 - f)


def grid_to_board(grid, bottom_white):
    b = chess.Board(None)
    for row in range(8):
        for col in range(8):
            sym = best_label(grid[row][col])
            if sym:
                b.set_piece_at(to_square(row, col, bottom_white), chess.Piece.from_symbol(sym))
    return b


def detect_bottom_white(grid):
    """True if white is at the bottom. Each side's pieces tend to sit on its own side of
    the board, kings most reliably, so every piece votes (kings count triple)."""
    score = 0
    for row in range(8):
        for col in range(8):
            sym = best_label(grid[row][col])
            if not sym or sym == "?":
                continue
            weight = 3 if sym in "Kk" else 1
            at_bottom = row >= 4
            score += weight if (sym.isupper() == at_bottom) else -weight
    if score == 0:
        return None
    return score > 0


def last_mover(an, grid):
    """Colour that moved last, judged from highlighted (last-move) squares."""
    base = {}
    for parity in (0, 1):
        vals = [tuple(int(v) for v in an.bg[r, c])
                for r in range(8) for c in range(8) if (r + c) % 2 == parity]
        base[parity] = collections.Counter(vals).most_common(1)[0][0]
    movers = set()
    for r in range(8):
        for c in range(8):
            sym = best_label(grid[r][c])
            if not sym or sym == "?":
                continue
            dist = np.abs(an.bg[r, c] - np.array(base[(r + c) % 2])).max()
            if dist > 12:
                movers.add(chess.WHITE if sym.isupper() else chess.BLACK)
    return movers.pop() if len(movers) == 1 else None


class Tracker:
    """Follows the game by matching what is on screen to legal moves, so castling
    rights and en passant are known without reading them off the screen."""

    def __init__(self):
        self.board = None
        self.last_moves = []   # (colour, move number, SAN) of the moves the last follow() found

    def _advance(self, target):
        b = self.board
        for m in list(b.legal_moves):
            b.push(m)
            if b.board_fen() == target:
                return True
            b.pop()
        for m1 in list(b.legal_moves):
            b.push(m1)
            for m2 in list(b.legal_moves):
                b.push(m2)
                if b.board_fen() == target:
                    return True
                b.pop()
            b.pop()
        return False

    def follow(self, target):
        """'same' / 'moved' if the screen is the tracked game (plus up to two plies), else None."""
        self.last_moves = []
        if self.board is None:
            return None
        if self.board.board_fen() == target:
            return "same"
        before = len(self.board.move_stack)
        if not self._advance(target):
            return None
        new_moves = self.board.move_stack[before:]
        replay = self.board.copy()
        for _ in new_moves:
            replay.pop()
        for m in new_moves:   # remember what was played, for the log
            self.last_moves.append((replay.turn, replay.fullmove_number, replay.san(m)))
            replay.push(m)
        return "moved"

    def reset(self, observed, turn_hint):
        """Start tracking from what is on screen. Returns 'reset', or 'invalid' if the
        placement cannot be a real position (e.g. a king is missing mid-animation)."""
        self.last_moves = []
        if observed.board_fen() == chess.STARTING_BOARD_FEN:
            self.board = chess.Board()
            return "reset"
        for turn in (turn_hint, not turn_hint):
            b = observed.copy()
            b.turn = turn
            b.castling_rights = chess.BB_CORNERS
            b.castling_rights = b.clean_castling_rights()
            if b.is_valid():
                self.board = b
                return "reset"
        return "invalid"

    def sync(self, observed, turn_hint):
        return self.follow(observed.board_fen()) or self.reset(observed, turn_hint)


# ---------------------------------------------------------------------- engine

def open_engine(args):
    if not ENGINE_PATH.exists():
        fail(f"Stockfish not found. Install it, then put it on your PATH or set CHESSEASE_STOCKFISH to "
             f"the stockfish executable (looked at {ENGINE_PATH})")
    eng = chess.engine.SimpleEngine.popen_uci(str(ENGINE_PATH))
    opts = {"Threads": args.threads or max(1, (os.cpu_count() or 4) // 2), "Hash": args.hash}
    if args.elo:
        opts.update({"UCI_LimitStrength": True, "UCI_Elo": args.elo})
    elif args.skill < 20:
        opts["Skill Level"] = args.skill
    for name, value in opts.items():
        try:
            eng.configure({name: value})
        except Exception as e:
            log.warn(f"Engine option {name} not applied: {e}")
    strength = (f"limited to Elo {args.elo}" if args.elo else
                f"skill level {args.skill}/20" if args.skill < 20 else "full strength")
    thinking = (f"automatic thinking time (up to {getattr(args, 'max_think', AUTO_MAX_THINK)}s)"
                if args.movetime is None else f"{args.movetime}s per move")
    log.info(f"Engine: {eng.id.get('name', 'Stockfish')}, {opts['Threads']} threads, {args.hash} MB hash, "
             f"{strength}, {thinking}")
    return eng


AUTO_MAX_THINK = 3.0   # longest an automatic search may run (seconds)
AUTO_MIN_DEPTH = 11    # an automatic search is never settled before this depth


def search_settled(history, elapsed):
    """Automatic thinking time: stop once the engine has liked the same move for three depths in a
    row and its evaluation has stopped moving (or the position is clearly decided). `history` is
    [(depth, move, pawns)] for the finished depths."""
    if len(history) < 3 or history[-1][0] < AUTO_MIN_DEPTH or elapsed < 0.12:
        return False
    last = history[-3:]
    if len({move for _, move, _ in last}) != 1:
        return False
    values = [v for _, _, v in last if v is not None]
    if not values:
        return False
    decided = abs(values[-1]) >= 6
    return max(values) - min(values) < (0.6 if decided else 0.2)


def position_key(board):
    """What makes two positions the same for the engine: pieces, side to move, castling and en passant."""
    return (board.board_fen(), board.turn, board.castling_rights, board.ep_square)


class Ponder:
    """The engine thinking about the reply it expects while the opponent is still deciding. If the
    opponent plays that reply, the answer is ready (and deeper than a fresh search would be);
    if not, the search is simply dropped."""

    def __init__(self, engine, expected):
        self.key = position_key(expected)
        self.board = expected.copy(stack=False)
        self.started = perf_counter()
        self.analysis = engine.analysis(expected.copy(stack=False), info=chess.engine.INFO_ALL)   # no limit

    def matches(self, board):
        return position_key(board) == self.key

    def cancel(self):
        stop_analysis(self.analysis)


def stop_analysis(analysis):
    try:
        analysis.stop()
        analysis.wait()
    except Exception:
        pass


def think_worst(engine, board, args, root, mine):
    """The opposite of think(): rank every legal move and return the one the engine rates lowest
    (the quickest way to get checkmated, otherwise the biggest blunder). Used by --lose."""
    moves = [m for m in board.legal_moves if root is None or m in root]
    cap = args.movetime if args.movetime is not None else min(getattr(args, "max_think", AUTO_MAX_THINK), 1.0)
    log.live("looking for the worst move...")
    infos = engine.analyse(board, chess.engine.Limit(time=cap, depth=14), multipv=max(1, len(moves)),
                           info=chess.engine.INFO_ALL, root_moves=root)
    log.live("")
    if isinstance(infos, dict):
        infos = [infos]
    ranked = [i for i in infos if i.get("pv") and i.get("score") is not None]
    if not ranked:
        return moves[0], {"pondered": False}
    worst = min(ranked, key=lambda i: i["score"].pov(mine).score(mate_score=100000))
    info = dict(worst)
    info["pondered"] = False
    return worst["pv"][0], info


def think(engine, board, args, root, mine, ponder=None):
    """Ask the engine for a move, showing its search live (depth, evaluation, best line so far).
    With no fixed --movetime it decides for itself how long to think: no search for a forced move,
    a short one when the best move is obvious, up to --max-think when it is not. With a matching
    `ponder` the search that was already running is used (and finished the same way).
    Returns (move, info); info["pondered"] is True when the answer came from pondering."""
    if getattr(args, "lose", False):
        return think_worst(engine, board, args, root, mine)
    auto = args.movetime is None
    cap = getattr(args, "max_think", AUTO_MAX_THINK) if auto else args.movetime
    if auto and sum(1 for m in board.legal_moves if root is None or m in root) == 1:
        cap = 0.05   # only one legal move
    history, last_shown, timer = [], 0.0, None
    if ponder is not None:
        analysis, started = ponder.analysis, ponder.started
        timer = threading.Timer(cap, analysis.stop)   # the search has no limit of its own
        timer.daemon = True
        timer.start()
    else:
        analysis, started = engine.analysis(board, chess.engine.Limit(time=cap), info=chess.engine.INFO_ALL,
                                            root_moves=root), perf_counter()
    try:
        for info in analysis:
            pv = info.get("pv")
            if not pv:
                continue
            if time.time() - last_shown >= 0.1:
                last_shown = time.time()
                text, _ = score_info(info.get("score"), mine)
                log.live(f"depth {info.get('depth', '?')}  {text}  {pv_text(board, pv, 5)}")
            if auto and info.get("depth") and not info.get("lowerbound") and not info.get("upperbound"):
                entry = (info["depth"], pv[0], score_value(info.get("score"), mine))
                if history and history[-1][0] == entry[0]:
                    history[-1] = entry
                else:
                    history.append(entry)
                if search_settled(history, perf_counter() - started):
                    break
            if ponder is not None and not auto and analysis.empty():
                break   # a fixed time per move: what the ponder search has found by now is the answer
        info, move = dict(analysis.info), None
        if info.get("pv"):
            move = info["pv"][0]
    finally:
        if timer is not None:
            timer.cancel()
        stop_analysis(analysis)
    log.live("")
    if ponder is not None and (move is None or (root is not None and move not in root)):
        return think(engine, board, args, root, mine)   # nothing usable: search again from scratch
    if move is None:   # no usable search output: let the engine just answer
        result = engine.play(board, chess.engine.Limit(time=cap), info=chess.engine.INFO_ALL, root_moves=root)
        move, info = result.move, result.info
    info["pondered"] = ponder is not None
    return move, info


def describe(score, color):
    return score_info(score, color)[0]


def score_value(score, color):
    """The score in pawns from `color`'s point of view (mate counts as +-10), or None."""
    if score is None:
        return None
    s = score.pov(color)
    if s.is_mate():
        return 10.0 if s.mate() > 0 else -10.0
    return s.score() / 100


def score_info(score, color):
    """(text, colour) for an engine score from `color`'s point of view."""
    if score is None:
        return "?", "gray"
    s = score.pov(color)
    if s.is_mate():
        n = s.mate()
        return (f"mate in {n}" if n > 0 else f"you get mated in {-n}"), ("green" if n > 0 else "red")
    pawns = s.score() / 100
    return f"{pawns:+.2f}", "green" if pawns > 0.5 else "red" if pawns < -0.5 else "yellow"


# --------------------------------------------------------------------- clicking

MAX_TRIES = 5
# Each retry of the same move is slower and more deliberate, for sites that miss quick clicks:
# (seconds the cursor takes to glide there, wait before pressing, how long the button is held,
#  wait after releasing)
CLICK_PROFILES = [
    (0.00, 0.00, 0.00, 0.08),   # first try: the cursor jumps there and clicks
    (0.00, 0.10, 0.08, 0.15),
    (0.20, 0.20, 0.15, 0.30),
    (0.40, 0.30, 0.25, 0.50),
    (0.70, 0.50, 0.40, 0.80),
]


def click_move(move, bottom_white, origin, size, promo_click, effort=0, skip_first=False):
    """Click the piece, then its destination. `effort` is how many times this move has already failed:
    the more, the slower the cursor, the longer the pause and the longer the button is held.
    `skip_first` leaves out the click on the piece (it is already selected)."""
    import pyautogui
    pyautogui.PAUSE = 0   # no built-in delay: all waiting is spelled out here
    glide, before, hold, after = CLICK_PROFILES[min(effort, len(CLICK_PROFILES) - 1)]
    ox, oy = origin
    cell = size / 8

    def click_at(x, y):
        pyautogui.moveTo(x, y, duration=glide)
        if before:
            time.sleep(before)
        if hold:
            pyautogui.mouseDown()
            time.sleep(hold)
            pyautogui.mouseUp()
        else:
            pyautogui.click()
        time.sleep(after)

    for sq in (move.to_square,) if skip_first else (move.from_square, move.to_square):
        row, col = to_cell(sq, bottom_white)
        click_at(ox + (col + 0.5) * cell, oy + (row + 0.5) * cell)
    if move.promotion == chess.QUEEN and promo_click:
        time.sleep(0.15 + 0.1 * effort)
        pyautogui.click()  # the promotion menu offers the queen on the destination square


# --------------------------------------------------------------------- overlay

def square_rect(sq, bottom_white, size):
    """(left, top, right, bottom) of a square, in pixels from the board's top-left corner."""
    row, col = to_cell(sq, bottom_white)
    cell = size / 8
    return col * cell, row * cell, (col + 1) * cell, (row + 1) * cell


class NullOverlay:
    def show(self, move, bottom_white):
        pass

    def hide(self):
        pass

    def close(self):
        pass


class Overlay:
    """Outlines the piece to move and the square to move it to, right on the board.

    A borderless window on top of the board that clicks go straight through, and that is
    excluded from screen capture, so the program never "sees" its own outlines."""

    KEY = "#010203"          # colour that is see-through
    FROM, TO, PROMO = "#ff9f1a", "#2ee66b", "#ffd23f"

    def __init__(self, region, exclude_from_capture=True):
        self.region, self.exclude = region, exclude_from_capture
        self.commands = queue.Queue()
        self.ready = threading.Event()
        self.ok, self.error, self.shown = False, None, None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(5)

    def _run(self):
        try:
            import tkinter as tk
            r = self.region
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.configure(bg=self.KEY)
            root.attributes("-transparentcolor", self.KEY)
            root.geometry(f"{r['width']}x{r['height']}+{r['left']}+{r['top']}")
            canvas = tk.Canvas(root, width=r["width"], height=r["height"], bg=self.KEY, highlightthickness=0)
            canvas.pack()
            root.update()
            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(root.winfo_id(), 2)          # the real top-level window
            style = user32.GetWindowLongW(hwnd, -20)                # GWL_EXSTYLE
            # layered + transparent to mouse + no focus + no taskbar button
            user32.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20 | 0x08000000 | 0x80)
            if self.exclude:
                user32.SetWindowDisplayAffinity(hwnd, 0x11)         # WDA_EXCLUDEFROMCAPTURE
            self.ok = True
            self.ready.set()

            def poll():
                try:
                    while True:
                        items = self.commands.get_nowait()
                        if items is None:
                            root.destroy()
                            return
                        canvas.delete("all")
                        for kind, coords, color, *text in items:
                            if kind == "box":
                                x0, y0, x1, y1 = coords
                                canvas.create_rectangle(x0 + 3, y0 + 3, x1 - 3, y1 - 3, outline=color, width=5)
                            elif kind == "label":   # badge at the top of a square, e.g. PROMOTE / QUEEN
                                x0, y0, x1, y1 = coords
                                px = max(9, int((x1 - x0) * 0.17))
                                height = int(px * 3.0)
                                canvas.create_rectangle(x0 + 4, y0 + 4, x1 - 4, y0 + 4 + height, fill=color,
                                                        outline="#000000", width=2)
                                canvas.create_text((x0 + x1) / 2, y0 + 4 + height / 2, text=text[0], fill="#000000",
                                                   font=("Segoe UI", -px, "bold"), justify="center")
                            else:
                                canvas.create_line(*coords, fill=color, width=6, arrow="last", arrowshape=(18, 22, 9))
                except queue.Empty:
                    pass
                root.after(30, poll)

            root.after(30, poll)
            root.mainloop()
            # let go of the Tk objects here, in the thread that made them (otherwise Python
            # frees them later from another thread and prints a 'Tcl interpreter is leaked' warning)
            root = canvas = poll = None
            import gc
            gc.collect()
        except Exception as e:   # no display, no tkinter, ...: carry on without outlines
            self.error = e
            self.ready.set()

    def show(self, move, bottom_white):
        if not self.ok or self.shown == (move, bottom_white):
            return
        size = self.region["width"]
        a = square_rect(move.from_square, bottom_white, size)
        b = square_rect(move.to_square, bottom_white, size)
        (ax, ay), (bx, by) = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2), ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        length = max(1.0, ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5)
        trim = size / 8 * 0.35   # start and end the arrow inside the two boxes, not on the pieces
        ux, uy = (bx - ax) / length, (by - ay) / length
        items = [("box", a, self.FROM), ("box", b, self.TO)]
        if length > 2 * trim:
            items.append(("arrow", (ax + ux * trim, ay + uy * trim, bx - ux * trim, by - uy * trim), self.TO))
        if move.promotion:   # say which piece the pawn becomes
            items.append(("label", b, self.PROMO, f"PROMOTE\n{PIECE_NAMES[move.promotion].upper()}"))
        self.commands.put(items)
        self.shown = (move, bottom_white)

    def hide(self):
        if self.ok and self.shown is not None:
            self.commands.put([])
            self.shown = None

    def close(self):
        if self.ok:
            self.commands.put(None)
            self.thread.join(timeout=3)


# --------------------------------------------------------------------- commands

def new_screen():
    return (getattr(mss, "MSS", None) or mss.mss)()   # mss.mss is deprecated in newer versions


def grab_monitor(monitor_index):
    with new_screen() as sct:
        mon = sct.monitors[monitor_index]
        return np.ascontiguousarray(np.array(sct.grab(mon))[:, :, :3]), mon


def get_image(args):
    if args.image:
        img = cv2.imread(args.image)
        if img is None:
            fail(f"Cannot read {args.image}")
        return img
    return grab_monitor(args.monitor)[0]


def learn_samples(board_img, an, known, bottom_white, expected):
    """Piece images (descriptors) for every occupied square of a position whose pieces are known.
    Every piece is also learned on the other square colour (a queen starts on only one of them):
    keep the pixels that differ from the square, swap in the other background."""
    samples = collections.defaultdict(list)
    for r in range(8):
        for c in range(8):
            if not expected[r, c]:
                continue
            symbol = known.piece_at(to_square(r, c, bottom_white)).symbol()
            sq = square_view(board_img, r, c)
            is_piece = np.abs(sq.astype(np.int16) - an.bg[r, c].astype(np.int16)).max(axis=2) > 6
            other = an.canon[1 - (r + c) % 2].astype(np.uint8)
            swapped = np.where(is_piece[..., None], sq, other)
            samples[symbol].append(an.vec[r, c])
            # ...and at other board sizes, so resizing the window later does not break reading
            for version in (sq, swapped):
                if version is swapped:
                    samples[symbol].append(analyze_square(version)[3])
                for scale in LEARN_SCALES:
                    resized = cv2.resize(version, None, fx=scale, fy=scale,
                                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
                    samples[symbol].append(analyze_square(resized)[3])
    return samples


def add_templates(templates, samples, occ_threshold):
    """The in-memory templates plus new piece images (what `learn --add` does on disk)."""
    T, labels, occ_t = templates
    new_labels = [sym for sym, vs in samples.items() for _ in vs]
    new_rows = [v for vs in samples.values() for v in vs]
    return (np.vstack([T, np.array(new_rows, np.float32)]), list(labels) + new_labels,
            min(occ_t, occ_threshold))


def save_merged(samples, occ_threshold):
    """Write new piece images into templates.npz next to the ones already there."""
    merged = collections.defaultdict(list)
    if Path(TEMPLATES_PATH).exists():
        old = np.load(TEMPLATES_PATH)
        for key in old.files:
            if key != "occ":
                merged[_sym(key)] = list(old[key])
        occ_threshold = min(occ_threshold, float(old["occ"][0]))
    for sym, vs in samples.items():
        merged[sym] += vs
    save_templates(merged, occ_threshold)


def repair_look(board_img, an, tracked, bottom_white, templates):
    """The screen no longer matches what was learned (new piece set, theme or zoom) but the game
    is being tracked: if the pieces on screen sit exactly where the tracked position (or up to two legal
    moves after it) puts them, learn what the pieces look like now. Returns (templates, samples,
    occupancy threshold, board) or None."""
    options = {tracked.board_fen(): tracked}
    for first in tracked.legal_moves:   # my own click and the opponent's reply may not have been read yet
        one = tracked_after(tracked, first)
        options.setdefault(one.board_fen(), one)
        for second in one.legal_moves:
            two = tracked_after(one, second)
            options.setdefault(two.board_fen(), two)
    best, layouts = None, {}
    for option in options.values():
        expected = np.array([[option.piece_at(to_square(r, c, bottom_white)) is not None
                              for c in range(8)] for r in range(8)])
        lo, hi = float(an.energy[expected].min()), float(an.energy[~expected].max())
        if lo > hi * 1.5:
            layouts.setdefault(expected.tobytes(), []).append(option.board_fen())
            if best is None or lo - hi > best[0]:
                best = (lo - hi, lo, hi, option, expected)
    if best is None:
        return None
    _, lo, hi, option, expected = best
    if len(set(layouts[expected.tobytes()])) > 1:
        return None   # two different positions would fit what is on screen
    threshold = hi + OCC_FACTOR * (lo - hi)
    samples = learn_samples(board_img, an, option, bottom_white, expected)
    merged = add_templates(templates, samples, threshold)
    grid, unknown = read_grid(an, merged)
    if unknown or option.board_fen() not in {b.board_fen() for b in candidate_boards(grid, bottom_white, prior=option)}:
        return None   # the new templates do not even read this position back: do not trust them
    return merged, samples, threshold, option


def tracked_after(board, move):
    after = board.copy(stack=False)
    after.push(move)
    return after


def cmd_learn(args):
    img = get_image(args)
    board_img, _ = crop_board(img, locate_board(img, args.manual))
    an = analyze(board_img)
    # The position on screen must be known: the starting position, or the one after the
    # moves given with --moves (e.g. --moves "e4 e5 Nf3").
    known = chess.Board()
    for token in re.sub(r"\d+\.+", " ", getattr(args, "moves", None) or "").replace(",", " ").split():
        try:
            known.push_san(token)
        except ValueError:
            try:
                known.push_uci(token)
            except ValueError:
                fail(f"'{token}' is not a legal move at that point. Give the moves played so far, "
                     "in order from the start of the game, e.g. --moves \"e4 e5 Nf3\".")

    def layout(white_at_bottom):
        return np.array([[known.piece_at(to_square(r, c, white_at_bottom)) is not None
                          for c in range(8)] for r in range(8)])

    def gap(white_at_bottom):   # how cleanly "piece here, nothing there" fits what is on screen
        exp = layout(white_at_bottom)
        return round(float(an.energy[exp].min() - an.energy[~exp].max()), 3)

    def darkness(white_at_bottom):   # black pieces have more dark pixels than white ones
        by_colour = {chess.WHITE: [], chess.BLACK: []}
        for r in range(8):
            for c in range(8):
                piece = known.piece_at(to_square(r, c, white_at_bottom))
                if piece:
                    by_colour[piece.color].append(an.dark[r, c])
        return np.mean(by_colour[chess.BLACK]) - np.mean(by_colour[chess.WHITE])

    bottom = getattr(args, "bottom", None)
    sides = [bottom == "white"] if bottom else [True, False]
    bottom_white = max(sides, key=lambda w: (gap(w), darkness(w)))
    expected = layout(bottom_white)
    lo_piece, hi_empty = an.energy[expected].min(), an.energy[~expected].max()
    if lo_piece <= hi_empty * 1.5:
        fail("The pieces on screen do not match "
             + ("the position after those moves." if getattr(args, "moves", None) else
                "the starting position (pieces on the first and last two ranks, the rest empty). "
                "Start a new game, or give the moves played so far with --moves \"e4 e5 ...\".")
             + " Move the mouse off the board and retry.")
    occ_threshold = hi_empty + OCC_FACTOR * (lo_piece - hi_empty)
    samples = learn_samples(board_img, an, known, bottom_white, expected)
    if getattr(args, "add", False) and Path(TEMPLATES_PATH).exists():
        # keep what was learned before (another piece set / board theme) and add this look
        old = np.load(TEMPLATES_PATH)
        for key in old.files:
            if key != "occ":
                samples[_sym(key)] = list(old[key]) + samples[_sym(key)]
        occ_threshold = min(occ_threshold, float(old["occ"][0]))
        log.info("Added to the pieces learned before.")
    save_templates(samples, occ_threshold)
    log.ok(f"Learned {sum(len(v) for v in samples.values())} piece images "
           f"({len(samples)} piece types). {'White' if bottom_white else 'Black'} is at the bottom.", "bold")


def cmd_debug(args):
    img = get_image(args)
    geom = locate_board(img, args.manual)
    board_img, (x, y, size) = crop_board(img, geom)
    log.board(f"Board found at x={x}, y={y}, size {size}px (squares {size / 8:.1f}px)")
    an = analyze(board_img)
    grid, unknown = read_grid(an, load_templates())
    bw = detect_bottom_white(grid)
    side = "white" if bw else "black" if bw is not None else "undecided"
    (log.ok if unknown == 0 else log.warn)(f"Unreadable squares: {unknown}   side at the bottom: {side}")
    if bw is not None and unknown == 0:
        log.board(f"Position: {grid_to_board(grid, bw).board_fen()}")
        log.block(board_lines(grid_to_board(grid, bw), bw))
        if any(isinstance(cell, tuple) for row in grid for cell in row):
            log.info("Orange squares look like more than one piece; `play` decides from the game.")
    out = board_img.copy()
    cell = size / 8
    for r in range(8):
        for c in range(8):
            if grid[r][c]:
                look_alike = isinstance(grid[r][c], tuple)
                color = (0, 0, 255) if grid[r][c] == "?" else (0, 140, 255) if look_alike else (0, 160, 0)
                cv2.putText(out, "/".join(grid[r][c]) if look_alike else grid[r][c],
                            (int(c * cell + cell * 0.25), int(r * cell + cell * 0.65)),
                            cv2.FONT_HERSHEY_SIMPLEX, cell / 45, color, 2)
    DEBUG_DIR.mkdir(exist_ok=True)
    cv2.imwrite(str(DEBUG_DIR / "board.png"), out)
    log.ok(f"Saved {DEBUG_DIR / 'board.png'} (what the program sees, with each piece labelled)")


def cmd_calibrate(args):
    import pyautogui
    log.info("Put the mouse on the TOP-LEFT corner of the board and press Enter...")
    input()
    x1, y1 = pyautogui.position()
    log.info("Now the BOTTOM-RIGHT corner of the board and press Enter...")
    input()
    x2, y2 = pyautogui.position()
    mon = new_screen().monitors[args.monitor]
    size = ((x2 - x1) + (y2 - y1)) / 2
    CONFIG_PATH.write_text(json.dumps({"x": x1 - mon["left"], "y": y1 - mon["top"], "s": size / 8}))
    log.ok(f"Saved calibration to {CONFIG_PATH}")


def cmd_play(args):
    stats = {"suggested": 0, "clicked": 0, "you": 0, "opponent": 0}
    started = time.time()
    dash = Dashboard(stats, started)
    dash.start()
    templates = load_templates()
    log.info(f"Pieces known: {len(templates[1])} learned piece images")
    engine = open_engine(args)
    both = getattr(args, "both", False)   # one program plays BOTH colours, each with its own engine
    engines = {chess.WHITE: engine, chess.BLACK: open_engine(args) if both else engine}
    state = {"auto": args.auto, "quit": False}
    dash.set(auto=state["auto"], status="Looking for the board", tone="cyan")
    dash.update(force=True)

    def toggle():
        state["auto"] = not state["auto"]
        dash.set(auto=state["auto"])
        dash.update(force=True)
        if state["auto"]:
            log.auto("Auto-click ON: I play the suggested moves (F8 to stop)", "bold")
        else:
            log.auto("Auto-click OFF: suggestions only (F8 to start)", "bold")

    def quit_():
        state["quit"] = True

    try:
        import keyboard
        keyboard.add_hotkey("f8", toggle)
        keyboard.add_hotkey("f9", quit_)
    except Exception as e:
        log.warn(f"Hotkeys unavailable ({e}): use Ctrl+C to stop")

    import pyautogui
    tracker = Tracker()
    with new_screen() as sct:
        mon = sct.monitors[args.monitor]
        full = np.ascontiguousarray(np.array(sct.grab(mon))[:, :, :3])
        geom = locate_board(full, args.manual)
        _, (bx, by, size) = crop_board(full, geom)
        region = {"left": mon["left"] + bx, "top": mon["top"] + by, "width": size, "height": size}
        origin = (region["left"], region["top"])
        log.board(f"Board found at x={bx}, y={by}: {size}px wide ({size / 8:.1f}px squares), monitor {args.monitor}")
        overlay = NullOverlay()
        if getattr(args, "no_overlay", True):   # (tests leave it off)
            log.info("Outlines off: suggestions are only printed")
        else:
            overlay = Overlay(region)
            if overlay.ok:
                log.info("Outlines on: orange = piece to move, green = where it goes")
            else:
                log.warn(f"No outlines ({overlay.error}): suggestions are only printed")
                overlay = NullOverlay()
        log.info("Keys: F8 auto-click on/off, F9 or Ctrl+C quit. Mouse in a screen corner = emergency stop")
        log.auto("Auto-click is ON" if state["auto"] else "Auto-click is OFF (press F8 to let me play)", "bold")

        bottom_white = {"white": True, "black": False}.get(args.color)
        auto_side = args.color is None   # re-check which side is at the bottom (new games can flip the board)
        last_key, stable_since = None, 0.0
        pending_fen, move, attempts, acted_at = None, None, 0, 0.0
        last_warn = last_hint = unreadable_since = last_repair = 0.0
        ponder = None   # the engine thinking about the opponent's expected reply
        pending_save = None   # a repaired look is written to disk once a real move was read with it
        waiting_fen = over_fen = gave_up_fen = None
        try:
            while not state["quit"]:
                time.sleep(args.interval)
                now = time.time()
                dash.update()
                board_img = np.ascontiguousarray(np.array(sct.grab(region))[:, :, :3])
                an = analyze(board_img)
                grid, unknown = read_grid(an, templates)
                if unknown:
                    unreadable_since = unreadable_since or now
                    where = ", ".join(unreadable_squares(grid, bottom_white))
                    dash.set(status=f"Cannot read {unknown} square{'s' if unknown != 1 else ''} ({where})", tone="yellow")
                    if (unknown >= 1 and now - unreadable_since > 5 and now - last_repair > 5
                            and tracker.board is not None and bottom_white is not None):
                        # self-repair: the game is tracked, so what the pieces look like now can be learned
                        last_repair = now
                        fix = repair_look(board_img, an, tracker.board, bottom_white, templates)
                        if fix:
                            templates, new_samples, threshold, _ = fix
                            pending_save = (new_samples, threshold)
                            log.ok("The board looks different now. Learned the new look from the game in "
                                   "progress, carrying on", "bold")
                            unreadable_since, last_key = 0.0, None
                            continue
                    # brief gaps (a piece sliding, the mouse over a square) are normal: say nothing
                    if now - unreadable_since > 4 and now - last_warn > 20:
                        log.warn(f"Cannot read {unknown} square{'s' if unknown != 1 else ''} ({where}), waiting")
                        last_warn = now
                        shot = board_img.copy()
                        for r in range(8):
                            for c in range(8):
                                if grid[r][c] == "?":
                                    q = size / 8
                                    cv2.rectangle(shot, (int(c * q), int(r * q)), (int((c + 1) * q), int((r + 1) * q)),
                                                  (0, 0, 255), 3)
                        DEBUG_DIR.mkdir(exist_ok=True)
                        cv2.imwrite(str(DEBUG_DIR / "unreadable.png"), shot)
                    if now - unreadable_since > 12 and now - last_hint > 60:
                        log.cont("Still cannot read the board. If a menu, pop-up or the mouse covers it, move it away. "
                                 "If the pieces or board colours changed since you ran 'learn' (other piece set, "
                                 "theme or browser zoom), start a new game and run: "
                                 "python chess_ease.py learn --add", "gray")
                        last_hint = now
                    last_key = None
                    continue
                unreadable_since = 0.0
                # act only on a picture that has stayed the same for a moment, so a piece
                # sliding across the board is never mistaken for a position
                key = tuple(tuple(row) for row in grid)
                if key != last_key:
                    last_key, stable_since = key, now
                quick = (tracker.board is not None and bottom_white is not None
                         and not tracker.board.is_game_over() and is_quick_move(grid, bottom_white, tracker.board))
                if now - stable_since < (min(FAST_SETTLE, args.settle) if quick else args.settle):
                    continue

                def set_side(white_at_bottom):
                    nonlocal bottom_white
                    if white_at_bottom != bottom_white:
                        flipped = bottom_white is not None
                        bottom_white = white_at_bottom
                        who = "WHITE" if bottom_white else "BLACK"
                        log.info((f"Board flipped, now playing {who}" if flipped else
                                  f"Playing as {who} (the side at the bottom)"), "bold")

                def follow_game(white_at_bottom):
                    # Look-alike pieces give several possible boards: take the one that is the
                    # tracked game plus a legal move or two.
                    for ob in (candidate_boards(grid, white_at_bottom, prior=tracker.board)
                               + candidate_boards(grid, white_at_bottom)):
                        status = tracker.follow(ob.board_fen())
                        if status:
                            return status
                    return None

                if bottom_white is None:
                    first = detect_bottom_white(grid)
                    if first is None:
                        continue
                    set_side(first)
                status = follow_game(bottom_white) if tracker.board else None
                if status is None and auto_side and tracker.board:
                    # the board may have been flipped (a new game with the other colour)
                    status = follow_game(not bottom_white)
                    if status:
                        set_side(not bottom_white)
                if status is None:
                    if auto_side:
                        guess = detect_bottom_white(grid)
                        if guess is not None:
                            set_side(guess)
                    if tracker.board is not None and now - stable_since < RESET_HOLD:
                        continue  # not a legal continuation: only believe it if it stays that way
                    mover = last_mover(an, grid)
                    hint = (not mover) if mover is not None else (chess.WHITE if bottom_white else chess.BLACK)
                    # Of the possible readings keep those that can be a real position (a
                    # pawn where a bishop should be would give nine pawns); the standard
                    # starting position wins if it is one of them.
                    fresh = []
                    for option in candidate_boards(grid, bottom_white, limit=16):
                        scratch = Tracker()
                        if scratch.reset(option, hint) == "reset":
                            fresh.append(scratch.board)
                    starts = [b for b in fresh if b.board_fen() == chess.STARTING_BOARD_FEN]
                    pick = starts[0] if starts else fresh[0] if len(fresh) == 1 else None
                    if pick is None:
                        if fresh and now - last_warn > 5:
                            log.warn("Some pieces look alike and no legal move explains them, waiting")
                            last_warn = now
                        continue
                    tracker.board = pick
                    pending_fen = waiting_fen = over_fen = gave_up_fen = None
                    if pick.board_fen() == chess.STARTING_BOARD_FEN:
                        log.gap()
                        log.board("New game, starting position", "bold")
                    else:
                        log.gap()
                        log.board("Joined a game in progress (castling rights are a guess)", "bold")
                    log.cont(f"{'White' if pick.turn else 'Black'} to move", "gray")
                    log.block(board_lines(pick, bottom_white))
                mine = chess.WHITE if bottom_white else chess.BLACK
                board = tracker.board
                if both:
                    mine = board.turn   # every move is ours, whichever colour is to move
                dash.set(board=board, bottom_white=bottom_white, side="White" if bottom_white else "Black",
                         last_move=board.peek() if board.move_stack else None, auto=state["auto"])

                if status == "moved":   # what was just played, as seen on the board
                    if pending_save:
                        save_merged(*pending_save)
                        pending_save = None
                        log.info("Saved the new look to templates.npz", "gray")
                    for color, number, san in tracker.last_moves:
                        text = numbered(number, color, san)
                        if color == mine or both:
                            stats["you"] += 1
                            dash.moves.append((True, text))
                            log.you(f"You played {log.p(text, 'bold')}")
                        else:
                            stats["opponent"] += 1
                            dash.moves.append((False, text))
                            log.gap()   # a new turn starts with the opponent's move
                            log.opp(f"{'White' if color == chess.WHITE else 'Black'} played "
                                    f"{log.p(text, 'bold')}")

                if board.is_game_over():
                    if ponder is not None:
                        ponder.cancel()
                        ponder = None
                    overlay.hide()
                    dash.set(status="Game over", tone="magenta", thinking="")
                    if over_fen != board.fen():
                        over_fen = board.fen()
                        outcome = board.outcome(claim_draw=True)
                        how = outcome.termination.name.lower().replace("_", " ") if outcome else "game over"
                        if outcome is None or outcome.winner is None:
                            log.result(f"Game over, draw ({how})", "bold", "yellow")
                        elif both:
                            log.result(f"Game over, {how}: {'White' if outcome.winner else 'Black'} wins", "bold", "green")
                        elif outcome.winner == mine:
                            log.result(f"Game over, {how}: YOU WIN", "bold", "green")
                        else:
                            log.result(f"Game over, {how}: you lost", "bold", "red")
                    continue
                if board.turn != mine:
                    pending_fen = None
                    overlay.hide()
                    watching = ""   # what the engine is working out meanwhile (their expected reply)
                    pinfo = dict(ponder.analysis.info) if ponder is not None else {}
                    if pinfo.get("pv") and pinfo.get("depth"):
                        watching = (f"their reply: depth {pinfo['depth']}  {score_info(pinfo.get('score'), mine)[0]}  "
                                    f"{pv_text(ponder.board, pinfo['pv'], 4)}")
                    dash.set(status="Opponent's turn, pondering" if ponder is not None else "Opponent's turn, waiting",
                             tone="gray", thinking=watching)
                    continue

                if (state["auto"] and move is not None and pending_fen == board.fen() and attempts >= 1
                        and time.time() - acted_at > 2.0 + 0.5 * attempts and board.is_castling(move)):
                    # Castling rights are only a guess when joining a game in progress; if the
                    # site did not take the move, stop assuming castling is allowed.
                    board.castling_rights &= ~(chess.BB_RANK_1 if mine == chess.WHITE else chess.BB_RANK_8)
                    log.warn("Castling was not accepted, assuming it is no longer allowed. Picking another move")
                    pending_fen = None

                fen = board.fen()
                if fen != pending_fen:
                    # a queen almost always does as well as another piece, and the promotion
                    # menu is only reliable for the queen
                    root = None
                    if not getattr(args, "allow_underpromotion", False):
                        root = [m for m in board.legal_moves if not m.promotion or m.promotion == chess.QUEEN]
                    hit = None
                    if ponder is not None:
                        if ponder.matches(board):
                            hit = ponder
                        else:
                            ponder.cancel()
                        ponder = None
                    dash.set(status="Reading the pondered reply" if hit else "Thinking", tone="cyan", thinking="")
                    dash.update(force=True)
                    move, info = think(engines[board.turn], board, args, root, mine, ponder=hit)
                    pending_fen, attempts, acted_at = fen, 0, 0.0
                    stats["suggested"] += 1
                    score_text, tone = score_info(info.get("score"), mine)
                    depth = info.get("depth")
                    dash.set(eval_value=score_value(info.get("score"), mine), eval_text=score_text, eval_tone=tone,
                             depth=depth, best=numbered(board.fullmove_number, mine, board.san(move)),
                             plan=promotion_words(board, move) if move.promotion else move_words(board, move),
                             thinking="", status=(f"{'White' if mine else 'Black'} to move" if both else "Your move"),
                             tone="green")
                    log.move(f"{log.p(numbered(board.fullmove_number, mine, board.san(move)), 'bold', 'green')}"
                             f"   eval {log.p(score_text, tone)}" + (f"   depth {depth}" if depth else "")
                             + (log.p("   (pondered)", "gray") if info.get("pondered") else ""))
                    if not move.promotion:
                        log.cont(move_words(board, move))
                    after, rest = board.copy(), list(info.get("pv", []))[1:]
                    after.push(move)
                    line = pv_text(after, rest)
                    dash.set(line=line)
                    pv = list(info.get("pv", []))
                    if getattr(args, "ponder", True) and not getattr(args, "lose", False) and not both and len(pv) >= 2:
                        expected = board.copy(stack=False)
                        expected.push(pv[0])
                        expected.push(pv[1])
                        if not expected.is_game_over():
                            ponder = Ponder(engine, expected)
                    if line:
                        log.cont(f"then: {line}", "gray")
                    if move.promotion:
                        name = PIECE_NAMES[move.promotion].upper()
                        if move.promotion == chess.QUEEN:
                            log.promote(f"Promote to {log.p(name, 'bold', 'magenta')}: "
                                        f"{promotion_words(board, move)}")
                            log.cont("When the site asks what to promote to, pick the QUEEN." if not state["auto"] else
                                     "I will click the destination again to pick the QUEEN.", "magenta")
                        else:
                            log.promote(f"Underpromote to {log.p(name, 'bold', 'yellow')}: "
                                        f"{promotion_words(board, move)}")
                            log.cont(f"This is not a queen. Play it yourself and pick the {name}.", "yellow")
                            attempts = 99

                # suggest-only: outline the piece and where it goes; auto-click needs no outlines
                if state["auto"]:
                    overlay.hide()
                else:
                    overlay.show(move, bottom_white)

                retry_after = 0.0 if attempts == 0 else 2.0 + 0.5 * attempts   # a slower try needs longer to show
                if state["auto"] and attempts < MAX_TRIES and time.time() - acted_at > retry_after:
                    src_row, src_col = to_cell(move.from_square, bottom_white)
                    already_selected = False
                    if attempts == 0:
                        src_before = an.bg[src_row, src_col].copy()
                    else:
                        # a click that did register leaves the piece selected (highlighted): clicking it
                        # again would deselect it, so only the destination is clicked this time
                        already_selected = bool(np.abs(an.bg[src_row, src_col] - src_before).max() > 25)
                        log.warn(f"Move not accepted after {time.time() - acted_at:.0f}s, trying again, slower "
                                 f"(try {attempts + 1}/{MAX_TRIES})"
                                 + (", piece is already selected" if already_selected else ""))
                    pick_queen = move.promotion == chess.QUEEN and not args.no_promo_click
                    log.click((f"to {chess.square_name(move.to_square)}" if already_selected else
                               f"{chess.square_name(move.from_square)} then {chess.square_name(move.to_square)}")
                              + (", then again to pick the QUEEN" if pick_queen else "")
                              + (f" (try {attempts + 1}/{MAX_TRIES})" if attempts else ""))
                    try:
                        click_move(move, bottom_white, origin, size, not args.no_promo_click,
                                   effort=attempts, skip_first=already_selected)
                    except pyautogui.FailSafeException:
                        state["auto"] = False
                        log.error("Emergency stop (mouse in a screen corner): auto-click is OFF")
                    stats["clicked"] += attempts == 0
                    attempts += 1
                    acted_at = time.time()
                    stable_since = acted_at
                elif (state["auto"] and MAX_TRIES <= attempts < 99 and time.time() - acted_at > retry_after
                      and gave_up_fen != fen):
                    gave_up_fen = fen
                    log.error(f"The site did not accept the move after {MAX_TRIES} tries. Please play "
                              f"{board.san(move)} yourself")
        except KeyboardInterrupt:
            pass
        finally:
            if ponder is not None:
                ponder.cancel()
            overlay.close()
            for e in {id(e): e for e in engines.values()}.values():
                e.quit()
            seconds = int(time.time() - started)
            dash.set(status="Stopped", tone="gray")
            dash.update(force=True)
            log.gap()
            log.info(f"Stopped after {seconds // 60}m {seconds % 60:02d}s. Suggested {stats['suggested']} moves, "
                     f"clicked {stats['clicked']}, you played {stats['you']}, opponent played {stats['opponent']}")
            dash.stop()


def main():
    set_dpi_aware()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--monitor", type=int, default=1, help="monitor number (1 = primary)")
        sp.add_argument("--manual", action="store_true", help="use the saved calibration instead of auto-detect")
        sp.add_argument("--image", help="read this screenshot instead of the screen (testing)")
        sp.add_argument("--no-color", action="store_true", help="plain black-and-white output")

    for name, fn in (("learn", cmd_learn), ("debug", cmd_debug), ("calibrate", cmd_calibrate)):
        sp = sub.add_parser(name)
        common(sp)
        if name == "learn":
            sp.add_argument("--add", action="store_true",
                            help="keep the pieces learned before and add this look (another piece set or board theme)")
            sp.add_argument("--moves", help="moves played so far, if the game is not at the start, "
                                            "e.g. \"e4 e5 Nf3\" (in order, from the first move)")
            sp.add_argument("--bottom", choices=["white", "black"],
                            help="which side is at the bottom (normally worked out automatically)")
        sp.set_defaults(fn=fn)
    sp = sub.add_parser("play")
    common(sp)
    sp.add_argument("--auto", action="store_true", help="start with auto-click on")
    sp.add_argument("--color", choices=["white", "black"], help="override the side at the bottom")
    sp.add_argument("--movetime", "--think", type=float, default=None, dest="movetime",
                    help="fixed seconds of thinking per move (lower = faster, weaker; e.g. 0.1 for blitz). "
                         "Default: automatic, it decides how long each move needs")
    sp.add_argument("--max-think", type=float, default=AUTO_MAX_THINK, dest="max_think",
                    help="longest automatic thinking time per move, in seconds")
    sp.add_argument("--lose", action="store_true",
                    help="play for a loss: pick the WORST move instead of the best (for fun against bots)")
    sp.add_argument("--both", action="store_true",
                    help="play both colours on a board you can move for both sides on (two engines, one per colour)")
    sp.add_argument("--skill", type=int, default=20, help="Stockfish skill level 0-20")
    sp.add_argument("--elo", type=int, help="limit playing strength to this Elo")
    sp.add_argument("--threads", type=int)
    sp.add_argument("--hash", type=int, default=256, help="hash size in MB")
    sp.add_argument("--interval", type=float, default=0.1, help="seconds between screen reads")
    sp.add_argument("--no-ponder", action="store_false", dest="ponder",
                    help="do not think about the opponent's expected reply while waiting for it")
    sp.add_argument("--settle", type=float, default=0.4,
                    help="seconds the board must stay unchanged before acting (skips piece animations)")
    sp.add_argument("--no-promo-click", action="store_true", help="do not click again to pick a queen")
    sp.add_argument("--no-overlay", action="store_true",
                    help="do not draw outlines on the board in suggest-only mode (just print the move)")
    sp.add_argument("--allow-underpromotion", action="store_true",
                    help="let the engine promote to a rook/bishop/knight (you then play that move yourself)")
    sp.set_defaults(fn=cmd_play)
    args = p.parse_args()
    try:   # the title uses block characters: never let a legacy console encoding stop the program
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    log.enable(not args.no_color)
    show_banner()
    logging.getLogger("chess.engine").setLevel(logging.CRITICAL)   # keep python-chess PV parse noise out of the log
    args.fn(args)


if __name__ == "__main__":
    main()
