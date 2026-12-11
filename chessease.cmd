@echo off
rem Run Chess Ease from any folder. "chessease --auto" = play, "chessease learn" = learn, etc.
set "ARG1=%~1"
if "%ARG1%"=="" goto play
if "%ARG1:~0,1%"=="-" goto play
python "%~dp0chess_ease.py" %*
goto :eof
:play
python "%~dp0chess_ease.py" play %*
