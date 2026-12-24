# SwapBay

> **One local port. Every engine. Zero OOM.**

You have a 64 GB or 128 GB Apple Silicon Mac. You run **oMLX** for fast daily coding, **Rapid-MLX** as a clean fallback, **Strata** for a heavy 256K reasoning model, **LM Studio** for an always-on realtime voice assistant, and **Ollama** for embeddings.

Then you open two coding agents at once. One hits `:8000`, another wakes up `:8089`, both try to allocate Metal wired memory at the same time, and your Mac freezes or kills your voice lane mid-sentence.

**SwapBay** is a zero-dependency local model switchboard that puts one OpenAI-compatible port (`127.0.0.1:4375/v1`) in front of every engine on your Mac. At most **one** heavy mutex bay runs at a time, while your protected realtime and embedding bays stay hard-locked and untouchable.

## Why Single Engines Collide

```text
  Shells        [ Orca ]          [ T3 Code / IDE ]
                    \                     /
  Harnesses     [ Pi ]   [ OpenCode ]   [ Magpie ]       [ Voice / Realtime ]
                   \          |            /                       |
  Gateway       [         SwapBay Core :4375         ]             | P0 bypass
                  P0-P3 Queue · Wait-to-Drain · 60s Lock           | (never stopped)
                    /       |        \              \              v
  Mutex Bays   [oMLX]  [Rapid-MLX]  [Strata]   [Ollama :11434] [LM Studio :1234]
               (only 1 active at a time)        (always-on protected bays)
```

- **Wait-to-Drain**: Switching bays waits for active replies to finish instead of slicing streams in half.
- **60s Anti-Ping-Pong Cooldown**: Two agents requesting different heavy models won't thrash your unified memory back and forth (`force=true` overrides manually).
- **Graceful `SIGTERM` Orphan Cleanup**: Uses `/usr/sbin/lsof` fallback with a 25s default drain window for oMLX so Metal wired memory and SSD KV caches flush cleanly before any `SIGKILL`.
- **Hard-Locked Protected Ports**: Voice/realtime (`:1234`) and embeddings (`:11434`) sit in `forbidden_stop_ports` — SwapBay refuses to stop or mount weights onto them.
- **100% Sampling Passthrough**: SwapBay owns hardware and memory safety, never style. `temperature`, `top_p`, `top_k`, `presence_penalty`, `reasoning_effort`, `tools`, and `tool_choice` are forwarded untouched.
- **Zero Runtime Dependencies**: Python 3.10+ standard library only on the backend; zero-build vanilla HTML/CSS/SVG/JS on the frontend.

## 30-Second Demo (No Models Required)

Try the full interactive 128 GB switchboard without touching any local engine or config file:

```bash
git clone https://github.com/PhilRobinluo/swapbay.git
cd swapbay
SWAPBAY_DEMO=1 python3 -m swapbay up
```

![SwapBay Interactive Demo](docs/screenshots/swapbay-demo.gif)

## Install

**Option A — Launcher symlink (zero build tools needed):**

```bash
git clone https://github.com/PhilRobinluo/swapbay.git
cd swapbay
./install.sh
swapbay demo
```

**Option B — Standard Python packaging (`uv tool` / `pipx` / editable):**

```bash
uv tool install git+https://github.com/PhilRobinluo/swapbay.git
# or locally:
pipx install .
# or editable dev install:
python3 -m pip install -e .
```

Zero third-party runtime dependencies either way (Python 3.10+ stdlib only; zero-build frontend).

Open `http://127.0.0.1:4375` to click through the 4-layer switchboard, simulate a 1.5s graceful bay switch, inspect the P0 bypass wire, open the format-filtered local weight picker, and test in-memory harness connectors.

![SwapBay 4-Layer Titanium Switchboard (Demo Mode)](docs/screenshots/switchboard-overview.png)

### Safe Local Weight Swapping

Pick any compatible MLX or GGUF weight discovered in your configured directories. Format mismatches return `400`, and protected realtime/embedding weights are hard-blocked with `403`.

![SwapBay Format-Filtered Local Weight Picker (Demo Mode)](docs/screenshots/switchboard-weight-picker.png)

## Auto-Scan Your Mac

SwapBay never hardcodes personal paths or model names. Run a read-only scan to inspect Apple Silicon unified memory, installed engines, local weights, and agent harnesses:

```bash
swapbay scan            # Read-only summary
swapbay scan --json     # Machine-readable output
swapbay scan --write    # Save tailored ~/.config/swapbay/config.json
```

All personal engine commands and paths stay purely inside `~/.config/swapbay/config.json` (never in the repository).

### Engine Boundaries & Standalone Mode

- **Mutex heavy engines (auto-configured when installed):** `oMLX` (`:8000`, uses parent `--model-dir`), `Rapid-MLX` (`:8080`, positional model arg after `serve`), `Strata` (`:8089`, with `--vision off --tune skip --access local` and inferred `--model`/`--family`), and `llama-server` (`:8081`, resolves shard folders to the first `.gguf`).
- **Protected always-on engines (default):** `LM Studio` (`:1234`) and `Ollama` (`:11434`) stay in `protected_lanes` so SwapBay never stops or unloads them by accident.
- **Only using Ollama or LM Studio?** SwapBay runs cleanly in **standalone protected pass-through mode** — your requests route through `127.0.0.1:4375/v1` with P0–P3 queueing, `/v1/models` aggregation, and harness connectors, without requiring a mutex engine. Add `oMLX`, `Rapid-MLX`, `Strata`, or `llama-server` whenever you want mutex heavy-bay hot-swapping.
- **Custom virtualenv paths (e.g. non-PATH `omlx`):** Put the binary on `PATH`, or set its path directly in `mutex_lanes[].start_cmd` inside `~/.config/swapbay/config.json`.

Minimal `llama-server` mutex bay snippet (optional, add under `mutex_lanes`):

```json
{
  "id": "llama-gguf",
  "label": "Llama.cpp GGUF",
  "engine": "llama-server",
  "model_id": "llama-gguf",
  "port": 8081,
  "start_cmd": ["llama-server", "-m", "~/Models/gguf/model.gguf", "--host", "127.0.0.1", "--port", "8081", "-c", "32768"],
  "format": "gguf"
}
```

## Connect Your Harnesses

```bash
swapbay connect pi --dry-run
swapbay connect opencode --dry-run
swapbay connect magpie --dry-run
```

- **Pi**: Safely merges `providers.swapbay` into `~/.pi/agent/models.json` with a timestamped backup and atomic rollback.
- **OpenCode**: Updates `provider.swapbay` in `opencode.json` **and** checks whether a shadowing `opencode.jsonc` allowlist (`enabled_providers` / `disabled_providers`) hides it.
- **SwapBay + Magpie** (recommended for multi-protocol setups): Registering SwapBay once with `magpie provider add swapbay ...` lets **Magpie** translate Anthropic `/v1/messages` and OpenAI Responses `/v1/responses` — unlocking **Claude Code** and **Codex** directly on top of SwapBay's single local port.

## Configuration

| Environment Variable | Default | Purpose |
| :--- | :--- | :--- |
| `SWAPBAY_CONFIG` | `~/.config/swapbay/config.json` | Path to user config JSON |
| `SWAPBAY_HOST` | `127.0.0.1` | Bind host |
| `SWAPBAY_PORT` | `4375` | Gateway and UI port |
| `SWAPBAY_DEMO` | `0` | Set to `1` for pure in-memory 128 GB sandbox mode |
| `SWAPBAY_STATE_DIR` | `~/.config/swapbay/state` | Runtime state, logs, and model overrides |

See [`config/swapbay.example.json`](config/swapbay.example.json) for a clean starting schema.

## CLI Reference

```text
swapbay up [--config PATH] [--port 4375] [--demo]       Start gateway and switchboard UI
swapbay demo [--port 4375]                              Start pure in-memory 128 GB demo
swapbay scan [--write] [--output PATH] [--json]         Auto-discover RAM, engines, weights, harnesses
swapbay status [--port 4375] [--json]                   Inspect active bay and cooldown
swapbay switch <lane> [--force] [--wait] [--port 4375]  Switch active mutex heavy bay
swapbay connect <pi|opencode|magpie> [--dry-run]        Preview, apply, check, or rollback connector
swapbay doctor [--config PATH] [--port 4375] [--json]   Verify Python, lsof, config, commands, locks
```

## Contributing

Low-friction ways to help:

- Open an issue with `swapbay scan --json` (redacted) if an engine layout on your Mac wasn't detected.
- Add adapters or example recipes for other Apple Silicon servers (`llama-server`, `vllm-mlx`, etc.).
- Test the switchboard UI on smaller screens and report any clipping.

## Roadmap

- [ ] Optional Homebrew tap formula
- [ ] Configurable memory pressure threshold alerts before launching tight-RAM bays
- [ ] Built-in `swapbay benchmark` for side-by-side tok/s and TTFT comparison across bays
- [ ] Linux ROCm / CUDA process-group backend support

## License

MIT — see [`LICENSE`](LICENSE).
