"""Watch two Stockfish bots play each other in the terminal.

    python bot_vs_bot.py
    python bot_vs_bot.py --movetime 0.5 --delay 1
    python bot_vs_bot.py --white-elo 1500 --black-elo 2200
    python bot_vs_bot.py --games 5

Ctrl+C stops it.
"""
import argparse
import os
import random
import sys
import time
from pathlib import Path

import chess
import chess.engine

from chess_ease import ENGINE_PATH

GLYPH = {"P": "♟", "N": "♞", "B": "♝", "R": "♜", "Q": "♛", "K": "♚"}   # filled shapes, coloured per side
LIGHT, DARK, LAST_LIGHT, LAST_DARK = "48;5;180", "48;5;94", "48;5;185", "48;5;136"


def draw(board, last, names, clock_line, status, moves_text):
    out = ["\x1b[H"]
    out.append(f"  {names[chess.BLACK]}  (black)\x1b[K\n")
    for rank in range(7, -1, -1):
        row = [f" {rank + 1} "]
        for file in range(8):
            sq = chess.square(file, rank)
            light = (file + rank) % 2 == 1
            hot = last is not None and sq in (last.from_square, last.to_square)
            bg = (LAST_LIGHT if light else LAST_DARK) if hot else (LIGHT if light else DARK)
            piece = board.piece_at(sq)
            if piece:
                fg = "38;5;255" if piece.color == chess.WHITE else "38;5;16"
                row.append(f"\x1b[{bg};{fg};1m {GLYPH[piece.symbol().upper()]} \x1b[0m")
            else:
                row.append(f"\x1b[{bg}m   \x1b[0m")
        out.append("".join(row) + "\x1b[K\n")
    out.append("    a  b  c  d  e  f  g  h\x1b[K\n")
    out.append(f"  {names[chess.WHITE]}  (white)\x1b[K\n\n")
    out.append(f"  {status}\x1b[K\n")
    out.append(f"  {clock_line}\x1b[K\n")
    out.append(f"  {moves_text}\x1b[K\n")
    out.append("\x1b[J")
    sys.stdout.write("".join(out))
    sys.stdout.flush()


def open_engine(elo, threads, hash_mb):
    eng = chess.engine.SimpleEngine.popen_uci(str(ENGINE_PATH))
    opts = {"Threads": threads, "Hash": hash_mb}
    if elo:
        opts.update({"UCI_LimitStrength": True, "UCI_Elo": elo})
    for k, v in opts.items():
        try:
            eng.configure({k: v})
        except Exception:
            pass
    return eng


def recent(board_moves, start_board, count=8):
    b = start_board.copy()
    parts = []
    for mv in board_moves:
        parts.append((b.fullmove_number, b.turn, b.san(mv)))
        b.push(mv)
    parts = parts[-count:]
    return "  ".join((f"{n}. " if c == chess.WHITE else f"{n}... ") + s for n, c, s in parts)


def random_opening(engine, plies, margin=60):
    """Play `plies` half-moves chosen at random among the engine's top moves that are within
    `margin` centipawns of the best one, so each game starts differently but stays sensible."""
    board = chess.Board()
    moves = []
    for _ in range(plies):
        if board.is_game_over():
            break
        infos = engine.analyse(board, chess.engine.Limit(depth=8), multipv=5)
        if isinstance(infos, dict):
            infos = [infos]
        scored = [(i["score"].pov(board.turn).score(mate_score=10000), i["pv"][0]) for i in infos if i.get("pv")]
        best = max(sc for sc, _ in scored)
        choice = random.choice([m for sc, m in scored if sc >= best - margin])
        board.push(choice)
        moves.append(choice)
    return board, moves


def worst_move(engine, board, movetime):
    """The legal move the engine rates lowest: the quickest way to get mated, else the biggest blunder."""
    infos = engine.analyse(board, chess.engine.Limit(time=movetime, depth=14),
                           multipv=max(1, board.legal_moves.count()))
    if isinstance(infos, dict):
        infos = [infos]
    ranked = [i for i in infos if i.get("pv") and i.get("score") is not None]
    if not ranked:
        return next(iter(board.legal_moves))
    return min(ranked, key=lambda i: i["score"].pov(board.turn).score(mate_score=100000))["pv"][0]


def play_game(engines, names, args, game_no, total):
    board, moves = chess.Board(), []
    if args.opening_plies > 0:
        board, moves = random_opening(engines[chess.WHITE], args.opening_plies)
    last = moves[-1] if moves else None
    while not board.is_game_over(claim_draw=True):
        eng = engines[board.turn]
        draw(board, last, names, f"Game {game_no}/{total}   move {board.fullmove_number}",
             f"{names[board.turn]} is thinking...", recent(moves, chess.Board()))
        started = time.perf_counter()
        if args.worst:
            last = worst_move(eng, board, args.movetime)
        else:
            last = eng.play(board, chess.engine.Limit(time=args.movetime)).move
        spent = time.perf_counter() - started
        san = board.san(last)
        board.push(last)
        moves.append(last)
        draw(board, last, names, f"Game {game_no}/{total}   move {board.fullmove_number}",
             f"{names[not board.turn]} played {san} ({spent:.1f}s)", recent(moves, chess.Board()))
        if args.delay > 0:
            time.sleep(max(0.0, args.delay - spent))
    outcome = board.result(claim_draw=True)
    reason = board.outcome(claim_draw=True)
    why = reason.termination.name.replace("_", " ").lower() if reason else "game over"
    draw(board, last, names, f"Game {game_no}/{total}   finished",
         f"Result {outcome} ({why})", recent(moves, chess.Board()))
    return outcome


def main(worst=False):
    ap = argparse.ArgumentParser(description="Two Stockfish bots play " + ("their worst moves against each other." if worst else "each other."))
    ap.add_argument("--movetime", type=float, default=0.3, help="seconds each bot thinks per move (default 0.3)")
    ap.add_argument("--delay", type=float, default=0.8,
                    help="minimum seconds between moves so you can follow along (default 0.8, 0 = as fast as possible)")
    ap.add_argument("--white-elo", type=int, default=None, help="limit white to this Elo (1320-3190)")
    ap.add_argument("--black-elo", type=int, default=None, help="limit black to this Elo (1320-3190)")
    ap.add_argument("--opening-plies", type=int, default=6,
                    help="half-moves of random (but sensible) opening played before the bots take over "
                         "(default 6, 0 = always start from the normal opening position)")
    ap.add_argument("--games", type=int, default=1, help="how many games to play in a row")
    ap.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 4) // 4), help="threads per bot")
    ap.add_argument("--hash", type=int, default=64, help="hash MB per bot")
    args = ap.parse_args()
    args.worst = worst

    if not ENGINE_PATH.exists():
        sys.exit(f"Stockfish not found at {ENGINE_PATH}")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if os.name == "nt":
        os.system("")  # enables ANSI colours in older Windows consoles

    def label(elo):
        return f"Stockfish ({elo})" if elo else "Stockfish"
    names = {chess.WHITE: label(args.white_elo), chess.BLACK: label(args.black_elo)}
    if names[chess.WHITE] == names[chess.BLACK]:
        names = {chess.WHITE: "Stockfish A", chess.BLACK: "Stockfish B"}

    engines = {chess.WHITE: open_engine(args.white_elo, args.threads, args.hash),
               chess.BLACK: open_engine(args.black_elo, args.threads, args.hash)}
    score = {"1-0": 0, "0-1": 0, "1/2-1/2": 0}
    sys.stdout.write("\x1b[2J\x1b[3J\x1b[H\x1b[?25l")
    try:
        for g in range(1, args.games + 1):
            score[play_game(engines, names, args, g, args.games)] += 1
            if g < args.games:
                time.sleep(2)
        print(f"\n  Final: {names[chess.WHITE]} {score['1-0']}  -  {score['1/2-1/2']} draws  -  "
              f"{score['0-1']} {names[chess.BLACK]}")
    except KeyboardInterrupt:
        print("\n  Stopped.")
    finally:
        sys.stdout.write("\x1b[?25h")
        for e in engines.values():
            try:
                e.quit()
            except Exception:
                pass


if __name__ == "__main__":
    main()
