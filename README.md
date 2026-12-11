# Chess Ease

Reads a chess board off your screen, asks Stockfish for the best move for the side at
the bottom of the board, and can click that move for you.

Intended for playing against bots, practice games and your own chess apps. Do not use it
in games against real people: that breaks every site's fair-play rules.

## Setup (already done on this machine)

    pip install -r requirements.txt

Stockfish lives in `stockfish/stockfish/`.

## Install with the installer (Windows, nothing needed first)

Run `ChessEaseInstaller.exe` (build it with `installer\build.cmd`). It checks the computer, installs what is
missing (Python, the Python libraries, Stockfish), adds the `chessease` and `chessebots` commands, tests them,
and when something cannot be fixed it explains the problem in plain words and what to do. Run it with
`--check` to only look for problems, `--uninstall` to remove everything, `--dir C:\ChessEase` to choose the folder.
Everything goes into `%LOCALAPPDATA%\ChessEase` and its log is `install-log.txt` there. Windows may warn
about an unknown publisher ("More info", then "Run anyway"), and some antivirus programs distrust
unsigned installers.

## Install with npm

    npm install -g https://github.com/kalakaritzu/chessease/archive/refs/heads/main.tar.gz
    chessease setup

Only Node.js is needed (not git). If PowerShell says running scripts is disabled, run
`Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` once, or use Command Prompt. `chessease setup` (it also runs by itself the first time you start the
program) checks for Python 3.9+, its libraries and Stockfish, and installs whatever is missing after
asking: Python through winget (the Windows package manager), the libraries with pip, and Stockfish
as the official release from GitHub, checked against the SHA-256 checksum GitHub publishes for it.
Windows is what it is built and tested on. What you teach it (`chessease learn`) is saved in
`~/.chessease`, so upgrading never loses it. Settings: `CHESSEASE_HOME` (that folder),
`CHESSEASE_STOCKFISH` (use this engine), `CHESSEASE_YES=1` (do not ask before installing).

## Run from anywhere

The project folder is on your PATH, so in any new terminal:

    chessease                  # same as: python chess_ease.py play
    chessease --auto --elo 1500
    chessease learn --add      # other commands (learn, debug, calibrate) work too

## Use

1. Open a new game so the pieces are in the starting position, then teach the program
   what your pieces look like (once per piece set / site theme):

       python chess_ease.py learn

   It only knows the piece style and board colours it was taught. If you change the piece
   set or board theme on the site, start a new game and run `learn` again. To keep the old
   look working too, use `python chess_ease.py learn --add`. It learns from either colour
   at the bottom and works out which side that is.

   `learn` needs a position it knows: the starting position, or, for a game already in
   progress, the moves played so far in order from the first move:

       python chess_ease.py learn --add --moves "e4 e5 Nf3"

   (all twelve piece types should be on the board, so a few moves in is fine). If the
   moves do not match what is on screen it says so.

2. Check what it sees (writes `debug/board.png`):

       python chess_ease.py debug

3. Play. By default it only prints the best move:

       python chess_ease.py play

   In this suggest-only mode it also draws outlines on the board: an orange box on the piece
   to move, a green box on the square it goes to, and an arrow between them. They disappear
   when the position changes and are click-through and invisible to the program's own screen
   capture, so they never get in the way. `--no-overlay` turns them off (the move is still
   printed).

   Add `--auto` to click the moves itself (the outlines are hidden then).

   - **F8** toggles auto-click on and off while it runs
   - **F9** quits
   - moving the mouse into a screen corner is an emergency stop

Useful `play` options: thinking time is automatic by default (a forced move is instant, an obvious one is quick, a hard one gets up to `--max-think 3` seconds); `--movetime 0.1` (also `--think`) sets a fixed time per move instead, e.g. for blitz, `--skill 0-20`,
`--elo 1500` (weaker play), `--color white|black` (override the side at the bottom),
`--monitor 2`, `--no-promo-click`, `--lose` (plays for a loss: it picks the worst move it can find instead of the best, e.g. one that hangs the queen or walks into mate; pondering is off then).

The board is found on its own, including wood-grain boards. It has to be fully visible: if an
edge is hidden behind a bar or off the window it says which one. If the board is not found
automatically (photo or heavily patterned boards), run
`python chess_ease.py calibrate`, click the two corners when asked, then add `--manual`.

## Two bots on a real board

`chessebots` (or `python bot_vs_bot_screen.py`) makes two Stockfish bots play each other on a real
board on your screen: it reads the board and clicks the pieces for white and black in turn. Use a board
where one person can move both colours (an analysis board, a local two-player game) at the starting
position. Both bots play their worst move by default; `chessebots --best` makes them play their best.
Other `play` options work too (`--movetime`, `--elo`, ...). Underneath it is `chess_ease.py play --both`.

## How it works

1. `find_board` finds the 8x8 grid from the flat-coloured squares.
2. Each square is compared against the piece images learned in step 1.
3. The side at the bottom is "you". The screen is matched to legal moves so castling and
   en passant are tracked; the last-move highlight tells whose turn it is if you join mid-game.
4. Stockfish picks the move and the program clicks the two squares.

## The live panel

While `play` runs, the top of the terminal is a fixed panel that never scrolls: the title and knight,
the board (last move highlighted), and a status block with what it is doing (thinking, your move,
opponent's turn), the evaluation as a bar with the depth, the best move and what it means, the line
it expects, the engine's search as it happens, the latest moves and a session summary. The log
keeps scrolling underneath. It needs a colour terminal at least about 70 columns wide and 26 rows
high (the knight appears from about 97 columns); resize the window and it redraws. Otherwise, with
`--no-color`, or when the output is redirected, you get the plain scrolling log.

## What the log shows

Every line starts with a colour-coded tag: `INFO` (setup), `BOARD` (what it sees, with a small
board diagram), `MOVE` (the best move with its evaluation, depth, a plain-English instruction and
the line that should follow), `PROMOTE` (which piece to promote to), `YOU` and `OPP` (moves
that were played; a blank line starts each new turn), `CLICK` (what it is clicking), `AUTO` (F8 on/off),
`WARN`, `ERROR` and `RESULT` (game over). It ends with a summary of the session. The log follows the
width of the terminal: text wraps under its tag and the board diagram is left out when there is no
room for it. `--no-color` (or the `NO_COLOR`
environment variable) gives plain text, and output that is not a terminal is always plain.
When the best move is a promotion the on-screen outline also carries a "PROMOTE / QUEEN" badge.

## Good to know

- **Self-repair:** if the site changes its look mid-game (piece set, board colours, zoom) and some squares
  stay unreadable for a few seconds, it learns the new look from the game it has been tracking. This works
  when the pieces on screen sit where the tracked position (or up to two moves after it) puts them, so a
  pop-up covering the board does not trigger it. The new look is saved to `templates.npz` after the first
  move it reads with it. Starting on a look it has never seen still needs `learn`.
- **Promotions:** it always promotes to a queen (the site's menu offers the queen on the
  destination square). `--allow-underpromotion` lets the engine pick a rook/bishop/knight;
  it then tells you to play that move yourself.
- **Fast replies:** while the opponent thinks, the engine already analyses the reply it expects (pondering).
  If the opponent plays it, the answer is ready at once and deeper than a fresh search; if not, the search
  is dropped and nothing is lost. A picture that is exactly the last position plus one legal move is
  accepted after 0.1 s instead of the full `--settle` time, and the screen is read every 0.1 s
  (`--interval`). `--no-ponder` turns pondering off (it uses the CPU while waiting).
- **Missed clicks:** if a move was clicked but nothing happened, it tries again up to 5 times, each try slower
  than the last (the cursor glides instead of jumping, pauses before pressing, holds the button longer).
  If the first click already selected the piece it only clicks the destination, so it never deselects it.
- **Joining a game in progress:** it cannot see whether castling is still allowed, so it
  assumes it is. If the site refuses the castle it stops assuming that and picks another move.
  Starting the program on a new game avoids the guess.

## Safety behaviour

- It acts only on a picture that has stayed the same for `--settle` seconds (default 0.4),
  so a piece sliding across the board is never read as a position.
- Pieces that look alike (queen/king) are settled by which one makes a legal move from
  the last known position. Squares it cannot read at all (capture hint rings, arrows
  drawn over pieces) make it wait instead of guessing.
- A position that is not a legal continuation is only believed after it stays for 1.5 s.

## Tests

Fake boards and a fake site, no real screen or mouse involved:

    python tests/test_pipeline.py        # board finding, reading, move tracking
    python tests/test_robustness.py      # 5 board themes x 5 piece styles with clutter
    python tests/test_play_loop.py       # full play loop against a simulated site
    python tests/test_play_loop.py --fuzz 12   # random looks, sizes, colours and start points

In `test_robustness.py` a "miss" (square unreadable, program waits) is acceptable; a "wrong"
read is not. A few wrong reads remain on deliberately extreme fake looks (tiny pieces,
low-contrast pieces on a noisy wood texture).
