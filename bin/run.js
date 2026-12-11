"use strict";
// Starts one of the Python programs in this package with the arguments given on the command line,
// after making sure Python, its libraries and Stockfish are installed.
const { spawnSync } = require("child_process");
const path = require("path");
const { ensureAll } = require("./setup");

const ROOT = path.join(__dirname, "..");

module.exports = async function run(script, leading) {
  const args = process.argv.slice(2);
  const setupOnly = args[0] === "setup";
  if (setupOnly) process.env.CHESSEASE_YES = "1";   // they asked for it by name
  const [cmd, pre] = await ensureAll();
  if (setupOnly) {
    console.log("Everything is installed. Next: open a new game and run  chessease learn  (once), then  chessease");
    return;
  }
  // "chessease --auto" means "chessease play --auto"; "chessease learn" etc. are passed on as they are
  const lead = leading && (args.length === 0 || args[0].startsWith("-")) ? [leading] : [];
  const r = spawnSync(cmd, [...pre, path.join(ROOT, script), ...lead, ...args], { stdio: "inherit" });
  process.exit(r.status === null ? 1 : r.status);
};
