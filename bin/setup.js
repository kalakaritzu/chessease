"use strict";
// First-run setup: makes sure Python, the Python libraries and Stockfish are there, installing
// whatever is missing after asking. Everything it downloads comes from the official sources
// (winget's Python package, the official Stockfish release on GitHub, checked against its published SHA-256).
const { spawnSync } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const readline = require("readline");

const ROOT = path.join(__dirname, "..");
const HOME = process.env.CHESSEASE_HOME || path.join(os.homedir(), ".chessease");
const WIN = process.platform === "win32";
const DRY = !!process.env.CHESSEASE_DRY_RUN;

function ask(question) {
  if (process.env.CHESSEASE_YES) return Promise.resolve(true);
  if (!process.stdin.isTTY) return Promise.resolve(false);
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
  return new Promise((resolve) => rl.question(question + " [Y/n] ", (a) => {
    rl.close();
    resolve(!/^n/i.test(a.trim()));
  }));
}

// ---------------------------------------------------------------- Python
function works(cmd, pre) {
  const r = spawnSync(cmd, [...pre, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"], { stdio: "ignore" });
  return r.status === 0;
}

function findPython() {
  const candidates = WIN ? [["py", ["-3"]], ["python", []], ["python3", []]] : [["python3", []], ["python", []]];
  for (const [cmd, pre] of candidates) if (works(cmd, pre)) return [cmd, pre];
  if (WIN) {   // just installed: this terminal's PATH does not know about it yet
    const roots = [path.join(process.env.LOCALAPPDATA || "", "Programs", "Python"), process.env.ProgramFiles || ""];
    for (const root of roots) {
      let dirs = [];
      try { dirs = fs.readdirSync(root).filter((d) => /^Python3\d+$/i.test(d)).sort().reverse(); } catch (e) { /* none */ }
      for (const d of dirs) {
        const exe = path.join(root, d, "python.exe");
        if (fs.existsSync(exe) && works(exe, [])) return [exe, []];
      }
    }
  }
  return null;
}

async function ensurePython() {
  let py = findPython();
  if (py) return py;
  console.log("Python 3.9 or newer was not found.");
  const hasWinget = WIN && spawnSync("winget", ["--version"], { stdio: "ignore" }).status === 0;
  if (!hasWinget) {
    console.error(WIN ? "Install Python from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') and run this again."
      : "Install Python 3.9+ with your package manager (for example: sudo apt install python3 python3-pip, or brew install python) and run this again.");
    process.exit(1);
  }
  if (!(await ask("Install Python 3.12 now with winget (the official Windows package manager)?"))) {
    console.error("Python is needed. Install it from https://www.python.org/downloads/ and run this again.");
    process.exit(1);
  }
  const args = ["install", "-e", "--id", "Python.Python.3.12", "--accept-package-agreements", "--accept-source-agreements"];
  if (DRY) { console.log("[dry run] winget " + args.join(" ")); process.exit(0); }
  spawnSync("winget", args, { stdio: "inherit" });
  py = findPython();
  if (!py) {
    console.error("Python was installed but could not be found yet. Open a NEW terminal and run this again.");
    process.exit(1);
  }
  return py;
}

function ensureLibs([cmd, pre]) {
  const have = spawnSync(cmd, [...pre, "-c", "import mss, cv2, numpy, pyautogui, chess, keyboard, PIL"], { stdio: "ignore" });
  if (have.status === 0) return;
  console.log("Installing the Python libraries Chess Ease needs (first run only) ...");
  const pip = spawnSync(cmd, [...pre, "-m", "pip", "install", "-r", path.join(ROOT, "requirements.txt")], { stdio: "inherit" });
  if (pip.status !== 0) {
    console.error('Could not install them. Run: python -m pip install -r "' + path.join(ROOT, "requirements.txt") + '"');
    process.exit(1);
  }
}

// ------------------------------------------------------------- Stockfish
function stockfishFound() {
  const candidates = [process.env.CHESSEASE_STOCKFISH];
  try { candidates.push(fs.readFileSync(path.join(HOME, "engine.txt"), "utf8").trim()); } catch (e) { /* none */ }
  candidates.push(path.join(ROOT, "stockfish", "stockfish", "stockfish-windows-x86-64-universal.exe"));
  if (candidates.some((p) => p && fs.existsSync(p))) return true;
  return spawnSync(WIN ? "where" : "which", ["stockfish"], { stdio: "ignore" }).status === 0;
}

function assetName() {
  const arch = process.arch === "arm64" ? "arm64" : "x86-64";
  if (WIN) return `stockfish-windows-${arch}-universal.zip`;
  if (process.platform === "darwin") return "stockfish-macos-universal.tar.gz";
  if (process.platform === "linux") return `stockfish-linux-${arch}-universal.tar.gz`;
  return null;
}

function findExecutable(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      const found = findExecutable(full);
      if (found) return found;
    } else if (/^stockfish/i.test(entry.name) && (WIN ? /\.exe$/i : !/\.[a-z]+$/i.test(entry.name))
               && fs.statSync(full).size > 1e6) {
      return full;
    }
  }
  return null;
}

async function ensureStockfish() {
  if (stockfishFound()) return;
  const name = assetName();
  console.log("Stockfish (the chess engine) was not found.");
  if (!name) {
    console.error("Install Stockfish for your system, then put it on your PATH or set CHESSEASE_STOCKFISH to it.");
    process.exit(1);
  }
  if (!(await ask("Download the official Stockfish release from GitHub (about 80 MB)?"))) {
    console.error("Stockfish is needed. Install it, then put it on your PATH or set CHESSEASE_STOCKFISH to it.");
    process.exit(1);
  }
  const headers = { "User-Agent": "chessease-setup" };
  const rel = await (await fetch("https://api.github.com/repos/official-stockfish/Stockfish/releases/latest", { headers })).json();
  const asset = (rel.assets || []).find((a) => a.name === name);
  if (!asset || !/^sha256:[0-9a-f]{64}$/.test(asset.digest || "")) {
    console.error("Could not find a verifiable Stockfish download for this system. Install Stockfish yourself.");
    process.exit(1);
  }
  if (DRY) { console.log(`[dry run] download ${asset.browser_download_url}`); return; }
  fs.mkdirSync(path.join(HOME, "stockfish"), { recursive: true });
  const archive = path.join(HOME, "stockfish", name);
  console.log(`Downloading ${name} (${(asset.size / 1e6).toFixed(0)} MB) ...`);
  const res = await fetch(asset.browser_download_url, { headers });
  if (!res.ok) { console.error("Download failed: HTTP " + res.status); process.exit(1); }
  const hash = crypto.createHash("sha256");
  const out = fs.createWriteStream(archive);
  let got = 0, shown = 0;
  for await (const chunk of res.body) {
    hash.update(chunk);
    out.write(chunk);
    got += chunk.length;
    if (got - shown > 8e6) { shown = got; process.stdout.write(`\r  ${(got / 1e6).toFixed(0)} / ${(asset.size / 1e6).toFixed(0)} MB`); }
  }
  await new Promise((r) => out.end(r));
  process.stdout.write("\n");
  if ("sha256:" + hash.digest("hex") !== asset.digest) {
    fs.rmSync(archive, { force: true });
    console.error("The download does not match the checksum GitHub publishes for it, so it was deleted. Try again later.");
    process.exit(1);
  }
  const dest = path.join(HOME, "stockfish", "release");
  fs.rmSync(dest, { recursive: true, force: true });
  fs.mkdirSync(dest, { recursive: true });
  // Windows' own tar (not a GNU tar that might be first on the PATH, which reads "C:" as a host name)
  const tarExe = WIN ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe") : "tar";
  const untar = spawnSync(tarExe, ["-xf", archive, "-C", dest], { stdio: "inherit" });
  fs.rmSync(archive, { force: true });
  const exe = untar.status === 0 ? findExecutable(dest) : null;
  if (!exe) { console.error("Could not unpack Stockfish."); process.exit(1); }
  if (!WIN) fs.chmodSync(exe, 0o755);
  fs.writeFileSync(path.join(HOME, "engine.txt"), exe + "\n");
  console.log("Stockfish installed: " + exe);
}

async function ensureAll() {
  const py = await ensurePython();
  ensureLibs(py);
  await ensureStockfish();
  return py;
}

module.exports = { ensureAll, findPython };
