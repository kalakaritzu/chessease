@echo off
rem Builds installer\dist\ChessEaseInstaller.exe (needs Python; installs PyInstaller in a temporary folder)
set "HERE=%~dp0.."
set "TMPB=%TEMP%\chessease-build"
python -m venv "%TMPB%\env" || exit /b 1
"%TMPB%\env\Scripts\python.exe" -m pip install -q pyinstaller || exit /b 1
"%TMPB%\env\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --console --name ChessEaseInstaller ^
  --distpath "%HERE%\installer\dist" --workpath "%TMPB%\work" --specpath "%TMPB%\work" ^
  --add-data "%HERE%\chess_ease.py;app" --add-data "%HERE%\bot_vs_bot.py;app" ^
  --add-data "%HERE%\bot_vs_bot_screen.py;app" --add-data "%HERE%\bot_vs_bot_worst.py;app" ^
  --add-data "%HERE%\requirements.txt;app" "%HERE%\installer\chessease_installer.py"
rmdir /s /q "%TMPB%"
