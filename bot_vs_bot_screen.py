"""Two Stockfish bots play each other on a REAL board on your screen, the way Chess Ease plays:
it reads the board and clicks the pieces for white and black in turn. Both bots play their WORST
move by default. Open a board where you can move both colours (an analysis board, a local
two-player game, a board editor) with the pieces in the starting position, then:

    python bot_vs_bot_screen.py
    python bot_vs_bot_screen.py --best             # both play their best moves instead
    python bot_vs_bot_screen.py --movetime 0.3 --elo 1500

Any other option of "chess_ease.py play" works too. F9 or Ctrl+C stops it, the mouse in a screen
corner is an emergency stop. Teach it the board first with: python chess_ease.py learn
"""
import sys

import chess_ease

if __name__ == "__main__":
    extra = sys.argv[1:]
    mode = [] if "--best" in extra else ["--lose"]
    extra = [a for a in extra if a != "--best"]
    sys.argv = [sys.argv[0], "play", "--both", "--auto"] + mode + extra
    chess_ease.main()
