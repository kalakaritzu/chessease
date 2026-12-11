"use strict";
// Installs the Python libraries the program needs. Never fails the npm install: if pip cannot run,
// it says what to do instead.
const { spawnSync } = require("child_process");
const path = require("path");

const req = path.join(__dirname, "..", "requirements.txt");
const candidates = process.platform === "win32"
  ? [["py", ["-3"]], ["python", []], ["python3", []]]
  : [["python3", []], ["python", []]];

let done = false;
for (const [cmd, pre] of candidates) {
  const probe = spawnSync(cmd, [...pre, "--version"], { stdio: "ignore" });
  if (probe.status !== 0) continue;
  console.log(`chessease: installing Python libraries with ${cmd} -m pip ...`);
  const r = spawnSync(cmd, [...pre, "-m", "pip", "install", "-r", req], { stdio: "inherit" });
  done = r.status === 0;
  break;
}
if (!done) {
  console.warn("\nchessease: could not install the Python libraries automatically.\n" +
    "Install Python 3.9+ and run:  python -m pip install -r \"" + req + "\"\n");
}
console.log("\nchessease: Stockfish is needed too. Install it and put it on your PATH, or set\n" +
  "CHESSEASE_STOCKFISH to the stockfish executable. Then run:  chessease learn   (once), chessease");
