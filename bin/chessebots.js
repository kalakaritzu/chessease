#!/usr/bin/env node
"use strict";
require("./run")("bot_vs_bot_screen.py", null).catch((e) => { console.error(e.message || e); process.exit(1); });
