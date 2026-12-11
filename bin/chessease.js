#!/usr/bin/env node
"use strict";
require("./run")("chess_ease.py", "play").catch((e) => { console.error(e.message || e); process.exit(1); });
