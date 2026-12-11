"""Watch two Stockfish bots each play their WORST move, white against black, on a board.

    python bot_vs_bot_worst.py
    python bot_vs_bot_worst.py --games 5 --delay 1
    python bot_vs_bot_worst.py --opening-plies 0

Same options as bot_vs_bot.py. Ctrl+C stops it.
"""
from bot_vs_bot import main

if __name__ == "__main__":
    main(worst=True)
