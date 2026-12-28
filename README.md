# unified-computer-use

Unified local computer-use runtime: drive a browser (Edge/Chrome via Playwright) and Windows desktop apps (via UI Automation) through **one JSON Action/Observation protocol**, with human-in-the-loop primitives. It is a small execution layer, not a general-purpose computer-use model or enterprise RPA platform.

## What it is

One CLI (`scripts/ucu.py`) and one protocol (`scripts/protocol.py`) cover both browser and desktop GUI automation:

- **Browser** — `navigate` / `click` / `fill` / `read` / `press` / `snapshot` / `evaluate` / `screenshot` (Playwright + system Edge/Chrome; `@eN` token-efficient element refs)
- **Desktop** — `navigate` (launch) / `fill` / `read` / `click` / `snapshot` (Windows UI Automation, ValuePattern/InvokePattern, no mouse simulation)
- **Human-in-the-loop primitives** — `borrow_confirm` / `request_help` / `cooperate`; `borrow_confirm` is enforced by the runtime before any user-tab borrow or CDP takeover (`--cdp`), fail-closed (user-tab borrow falls back to an owned window; CDP refuses to connect)
- **Two modes** — in-process (`ucu run`) and persistent daemon (`ucu serve` + `ucu call`)

## Install

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

Requires Python 3.10+, `playwright>=1.65`, and (for desktop) `uiautomation` on Windows (imported lazily, so `ucu doctor` also runs on macOS/Linux). The browser driver auto-detects system Edge/Chrome/Chromium on Windows, macOS and Linux — no browser download needed; set `UUC_BROWSER_PATH` to override, or run `python -m playwright install chromium` to use Playwright's bundled Chromium as a fallback. Chromium/Node temp directories are redirected to the runtime's controlled `tmp/` (`TMP`, `TEMP`, `TMPDIR`, and `MAC_CHROMIUM_TMPDIR` on macOS), so a restricted sandbox does not need write access to the system temp directory.

`playwright>=1.65` is not a stylistic pin: `@eN` element refs resolve through `Page.get_by_ref`, which is absent in 1.62.0 (measured) and present in 1.65.1 (measured). Below that floor every `@eN` action fails. `ucu doctor` probes the capability rather than only importing the package, so a too-old install reports `MISSING get_by_ref` with the upgrade command and exits 1.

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

A `--cdp` attach is gated by the runtime: before connecting, the runtime issues a `borrow_confirm` human request (`target = cdp:<url>`) and waits for `ucu answer --decision approve`; denial or timeout raises `PermissionError` and no connection is made.

## Runtime safety gates

Borrowed from Skydive's interaction semantics — an action must stay tied to the screen it was planned on, irreversible clicks need approval, and the human can stop at any time:

- **Action–screen version binding** — `snapshot` returns `meta.version`; pass it back in `click`/`fill`/`read`/`press` as `meta.version`. If the page changed after that snapshot (or the version is stale), the action raises `StaleSnapshotError` and you must `snapshot` again.
- **Irreversible-click gate** — a `click` whose target label matches high-risk words (清空/清库/删除/覆盖/重置/提交/发送/支付/下单 …; delete/remove/wipe/reset/submit/send/pay/checkout …) is not dispatched: the runtime issues a `request_help` gate and clicks only after `ucu answer --id <id> --decision approve`; denial or timeout refuses the click. For CSS-selector targets the browser driver reads the element's `aria-label`/visible text first; prefer `@eN` or `role=… name=…` targets. Host opt-out: `UUC_DANGER_GATE=0`.
- **Effect receipt** — `click`/`fill`/`press` return `meta.changed` (url/title/aria fingerprint changed or not), so “dispatched” is not mistaken for “done”.
- **Download capture** — files produced by a click-triggered download are saved under `<workdir>/tmp/downloads/` and listed as absolute paths in `meta.downloads`.
- **Interrupt** — `ucu stop` ends any pending human-gate wait immediately with `PermissionError` and rejects further actions until `ucu handoff --to agent`.
- **Dry run** — `ucu run --dry-run` validates and echoes the action without launching a runtime or dispatching.
- **Password fields are never read** — `read` on an `input[type=password]` returns `••••••` with `meta.redacted=true`.

## Action protocol

Twelve action types share one schema across browser and desktop. Full reference: [`references/action-protocol.md`](references/action-protocol.md).

## Verify

```bash
python scripts/verify.py        # protocol round-trip + browser→notepad e2e + CLI smoke
python scripts/test_actions.py  # action coverage + stale refs + desktop window isolation
```

Known limits, desktop window-binding behavior, and the evidence-based comparison with Playwright CLI, agent-browser, browser-use, visual computer-use APIs, UFO, and RPA platforms are documented in [`references/market-comparison.md`](references/market-comparison.md). The loopback daemon has no authentication; run it only on a trusted local host.

Desktop UIA runs into a recurring set of locator traps that cost whole rounds of ineffective clicking — same-named toolbar icon vs in-page control, coordinates outside the viewport, Electron apps sharing the browser's window class name. They are written up with working code in [`references/desktop-uia-pitfalls.md`](references/desktop-uia-pitfalls.md); read it before writing desktop automation.

## Performance note

The `bsk` backend's `screenshot` carries a fixed ~2 s overhead independent of page content (blank page 1990 ms, content page 2001 ms), while the same page costs ~174 ms through the Playwright backend. It is not bandwidth, encoding, window focus, or the CLI path — the cost sits inside the extension's capture chain, and no CLI flag bypasses it (`--timeout` is a required dependency of `--full-page`). For screenshot-heavy work use `--driver browser` or `--cdp`. Details and the full exclusion chain: `SKILL.md` and [`HANDOFF-2026-12-10-REPLY.md`](HANDOFF-2026-12-10-REPLY.md).

An optional fast path lives in `scripts/drivers/fast_shot.py`: set `UUC_CDP_URL` to a standard CDP endpoint and `screenshot` goes through Playwright instead. It fails closed — connection errors fall back to bsk and the attempt is disabled for the rest of that session. The daemon prewarms this path only when `UUC_FAST_SHOT=1` is set explicitly, and the browser's remote-debugging approval dialog is always left for the user to accept (it is never clicked programmatically).

Three cheaper alternatives were measured and rejected on this platform: `PrintWindow` captures Chromium window chrome but leaves the page area blank (GPU-composited content is not readable that way); `--remote-debugging-port` is ignored on Edge 136+ default profiles; and the `edge://inspect` remote-debugging endpoint speaks Edge's MCP protocol rather than CDP (`/json/version` returns 404, WebSocket handshake to the `DevToolsActivePort` path times out). The constraint is structural — the bsk extension lives in the default profile, while a standard CDP port is closed on that same profile.

## License

Mulan PSL v2 (木兰宽松许可证第 2 版) — see [`LICENSE`](LICENSE).
