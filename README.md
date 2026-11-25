# unified-computer-use

Unified local computer-use runtime: drive a browser (Edge/Chrome via Playwright) and Windows desktop apps (via UI Automation) through **one JSON Action/Observation protocol**, with human-in-the-loop primitives. It is a small execution layer, not a general-purpose computer-use model or enterprise RPA platform.

## What it is

One CLI (`scripts/ucu.py`) and one protocol (`scripts/protocol.py`) cover both browser and desktop GUI automation:

- **Browser** — `navigate` / `click` / `fill` / `read` / `press` / `snapshot` / `evaluate` / `screenshot` (Playwright + system Edge/Chrome; `@eN` token-efficient element refs)
- **Desktop** — `navigate` (launch) / `fill` / `read` / `click` / `snapshot` (Windows UI Automation, ValuePattern/InvokePattern, no mouse simulation)
- **Human-in-the-loop primitives** — `borrow_confirm` / `request_help` / `cooperate`; approvals must be requested explicitly by the caller, not automatically enforced by the runtime
- **Two modes** — in-process (`ucu run`) and persistent daemon (`ucu serve` + `ucu call`)

## Install

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

Requires Python 3.10+, `playwright`, and (for desktop) `uiautomation` on Windows. The browser driver auto-detects system Edge/Chrome — no browser download needed.

## Usage

```bash
python scripts/ucu.py doctor

# one-shot, in-process
python scripts/ucu.py run --json '{"type":"navigate","target":"https://example.com"}'
echo '{"type":"snapshot"}' | python scripts/ucu.py run
# Desktop actions require a bound window; use one daemon session rather than a fresh `run`.

# daemon (persistent; avoids per-action browser/app startup cost)
python scripts/ucu.py serve --port 52810
python scripts/ucu.py call --json '{"type":"snapshot"}'
# Desktop must be bound first; use a task-owned file/title and follow the protocol example.
# Never launch blank Notepad for unattended verification: it may restore user documents.
```

Output is always one JSON object on stdout: `{"ok":true,"observation":{...}}` or `{"ok":false,"error":"..."}` (exit 0/1). Any agent that can run a shell can drive it.

## Take over a running browser (CDP)

Attach to an already-running headed browser over the DevTools Protocol instead of launching a new one (`--cdp` works in both run and serve modes):

```bash
python scripts/ucu.py run --cdp http://localhost:9222 --json '{"type":"navigate","target":"https://example.com"}'
python scripts/ucu.py serve --cdp http://localhost:9222 --port 52810
```

The target browser must have remote debugging enabled. Chrome/Edge **136+** ignore `--remote-debugging-*` on the default profile (use a separate `--user-data-dir`); on **144+**, approve the connection dialog in `chrome://inspect/#remote-debugging` as prompted. Disconnecting never closes the user's browser. Do not use this to bypass protections on a personal profile.

## Action protocol

Twelve action types share one schema across browser and desktop. Full reference: [`references/action-protocol.md`](references/action-protocol.md).

## Verify

```bash
python scripts/verify.py        # protocol round-trip + browser→notepad e2e + CLI smoke
python scripts/test_actions.py  # action coverage + stale refs + desktop window isolation
```

Known limits, desktop window-binding behavior, and the evidence-based comparison with Playwright CLI, agent-browser, browser-use, visual computer-use APIs, UFO, and RPA platforms are documented in [`references/market-comparison.md`](references/market-comparison.md). The loopback daemon has no authentication; run it only on a trusted local host.
