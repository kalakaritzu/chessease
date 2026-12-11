"use strict";
// Starts one of the Python programs in this package with the arguments given on the command line.
const { spawnSync } = require("child_process");
const path = require("path");

const ROOT = path.join(__dirname, "..");

function findPython() {
  const candidates = process.platform === "win32"
    ? [["py", ["-3"]], ["python", []], ["python3", []]]
    : [["python3", []], ["python", []]];
  for (const [cmd, pre] of candidates) {
    const r = spawnSync(cmd, [...pre, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"], { stdio: "ignore" });
    if (r.status === 0) return [cmd, pre];
  }
  return null;
}

module.exports = function run(script, leading) {
  const py = findPython();
  if (!py) {
    console.error("Python 3.9 or newer is required (https://www.python.org/downloads/). Install it and try again.");
    process.exit(1);
  }
  const [cmd, pre] = py;
  // newer npm versions do not run install scripts until approved, so check the libraries here too
  const have = spawnSync(cmd, [...pre, "-c", "import mss, cv2, numpy, pyautogui, chess, keyboard, PIL"], { stdio: "ignore" });
  if (have.status !== 0) {
    console.log("Installing the Python libraries Chess Ease needs (first run only) ...");
    const pip = spawnSync(cmd, [...pre, "-m", "pip", "install", "-r", path.join(ROOT, "requirements.txt")], { stdio: "inherit" });
    if (pip.status !== 0) {
      console.error("Could not install them. Run: python -m pip install -r \"" + path.join(ROOT, "requirements.txt") + "\"");
      process.exit(1);
    }
  }
  const args = process.argv.slice(2);
  // "chessease --auto" means "chessease play --auto"; "chessease learn" etc. are passed on as they are
  const lead = leading && (args.length === 0 || args[0].startsWith("-")) ? [leading] : [];
  const r = spawnSync(cmd, [...pre, path.join(ROOT, script), ...lead, ...args], { stdio: "inherit" });
  process.exit(r.status === null ? 1 : r.status);
};
