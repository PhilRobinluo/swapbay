# SwapBay Design System

SwapBay uses a tactile **Brushed Space-Titanium & Silver-Ceramic** hardware switchboard aesthetic rather than a generic white SaaS dashboard. Every surface reflects a physical patchbay where one local port safely routes multiple inference engines without OOM crashes.

## Palette Tokens

| Token | Hex | Role |
| :--- | :--- | :--- |
| `--bg-aluminum` | `#d4d8df` | Outer workspace bed (anodized aluminum) |
| `--bg-ceramic` | `#f3f5f8` | Inspector and secondary panels (silver-ceramic) |
| `--ti-dark-top` / `--ti-dark-bot` | `#25272c` → `#181a1e` | Sidebar and switchboard chassis (space-titanium) |
| `--ti-well` | `#121316` | Recessed telemetry bar, code blocks, live lamps |
| `--ti-plate` | `#2e3138` | Interactive switchboard bay plates |
| `--vermilion-btn` / `--vermilion-needle` | `#b93808` / `#ea580c` | Explicit manual switch action, tight-RAM pointer |
| `--emerald-jewel` | `#22c55e` | Active healthy bay & connected harness signal |
| `--amber-bypass` | `#f59e0b` | Protected P0 bypass lane & cooling state |

## Craft Rules

1. **Zero colorful system emojis**: Every icon is an authored `1.75px` monochrome vector stroke SVG (`stroke="currentColor"`).
2. **Flat hierarchy**: Inside the chassis and ceramic inspector, use hairline dividers (`1px`) and surface shifts — never nested rounded card borders.
3. **No eyebrow kickers**: Headings carry their own weight without decorative small labels above them.
4. **No one-sided accent bars**: Indicate state through full borders, subtle background tints, or leading indicator dots.
5. **Tabular numerals**: Ports, memory allocations, queue positions, and countdowns always use `font-variant-numeric: tabular-nums`.
6. **Progressive disclosure**: Secondary views (`Queue & History`, `Host Scan & Config`, `Doctor`) live inside a collapsed **Under the Hood** sidebar group.
7. **On-demand X-Ray mode**: Pressing `?` overlays non-destructive tooltips explaining any node or button without firing actions.
8. **Offline-first assets**: Zero CDN font calls, zero build step, zero third-party JS dependencies.
