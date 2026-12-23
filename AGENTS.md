# SwapBay — Contributor & Agent Guidelines

1. **Zero Personal Coupling (Public-First Repository)**
   - Never hardcode personal usernames, absolute `/Users/<name>` or `/home/<name>` paths, emails, API keys, tokens, private tools, or machine-specific model names.
   - All runtime paths and engine/model definitions live in `~/.config/swapbay/config.json` (overridable via `SWAPBAY_CONFIG` / `SWAPBAY_PORT` / `SWAPBAY_DEMO=1`).
   - All screenshots committed under `docs/screenshots/` must be captured in `SWAPBAY_DEMO=1` mode with synthetic generic paths (`~/Models/...`) and zero personal data.

2. **First-Principles Architecture**
   - Zero third-party Python runtime dependencies (Python 3.10+ stdlib only) and zero frontend build chain (vanilla HTML/CSS/SVG/JS).
   - SwapBay owns **hardware & memory safety** (mutex heavy lanes, protected lanes, context ceilings, P0-P3 priority leases, Wait-to-Drain, 60s anti-ping-pong cooldown, graceful `SIGTERM` orphan cleanup).
   - SwapBay **never overrides** client sampling/style parameters (`temperature`, `top_p`, `reasoning_effort`, etc.) — always pass them through untouched.

3. **Craft Floor**
   - Zero colorful system emojis in UI code (use clean 1.75px monochrome stroke SVGs).
   - Zero nested cards, zero eyebrow kickers above headings, zero one-sided accent bars on rounded boxes.
   - Run unit tests, `py_compile`, `node --check`, privacy grep, and `impeccable-safe --offline detect` before committing.
