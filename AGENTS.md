# CLAUDE.md / AGENTS.md — AI Agent Onboarding & Customization Spec for `mirchi` (Mirchi 🌶️ + Smriti ☀)

> **Mirchi — Scoville-graded Slack & email, because "quick question" rarely is.**
>
> **For Claude Code, Cursor, IDEX, Windsurf, or Gemini CLI:** When a user clones `https://github.com/rithviksj/mirchi` (*Mirchi* = Hindi for chili `🌶️` + embedded `स्मृति / Smriti` action scratchpad) and asks *"set this up for me"* or *"customize Mirchi for my team"*, execute this runbook step by step.

---

## 1. Non-Negotiable Security & Privacy Invariants

1. **NEVER write Slack tokens (`xoxp-...` / `xoxb-...`), OAuth tokens, or API keys to disk** (not in `~/.mirchi/config.json`, not in `.env`, not in `plist` files, and never in git commits).
   - Slack tokens live **exclusively** in the user's local **macOS Login Keychain** under service `app.mirchi.slack-token` via `/usr/bin/security`.
   - Optional Gmail OAuth reads existing local credentials from `~/.gmail-mcp/` read-only over loopback and never transmits tokens off-device.
2. **Loopback-Only Binding (`127.0.0.1`):**
   - `mirchi_server.py` MUST bind strictly to `127.0.0.1` (default port `19477`) and retain its `Host` / `Origin` DNS-rebinding check (`_is_loopback_safe`). Never change binding to `0.0.0.0`.
3. **Zero Third-Party Python Dependencies:**
   - Keep `mirchi_engine.py` and `mirchi_server.py` 100% Python 3 stdlib so colleagues never hit `pip` / virtualenv / SSL proxy failures on corporate Macs.

---

## 2. Guided Agent Setup Workflow (Run When User Says *"Onboard Me"*)

### Step A — Verify Prerequisites, Compile Binary & Run Unit Tests
```bash
swiftc --version && python3 --version
./install-mirchi-bar.sh          # dry-run compile check
python3 -m unittest tests/test_mirchi_local.py -v
```

### Step B — Install & Launch Menu-Bar App (3-Hour Incremental Sweep)
```bash
./install-mirchi-bar.sh --apply
curl -fsS http://127.0.0.1:19477/api/health
```

### Step C — Choose Mode (`🌶️ Mirchi` / `🌶️ + Smriti` / `☀ Smriti`) & Roster (`~/.mirchi/config.json`)
- If the user wants **pure offline sticky notes only**, set `"app_mode": "smriti_only"` via `POST http://127.0.0.1:19477/api/mode` (zero Slack token required).
- Otherwise, ask two quick questions (do **not** ask them to paste their secret `xoxp-` token into the AI chat window!):
  1. *"What are the Slack usernames/handles of your direct reports or teammates (comma-separated)?"*
  2. *"Are there specific leadership handles, team group mentions (e.g. `@core-infra`), or a Jira base URL you want linked?"*

Update `~/.mirchi/config.json` directly (non-secret metadata only; default `"scan_interval_hours": 3`), then instruct the user to **click the Red Chili (`🌶️`) in their macOS menu bar $\rightarrow$ `⚙ Setup`** to paste their `xoxp-...` token straight into their local macOS Keychain.

---

## 3. Repository Architecture Map

| File | Responsibility |
|---|---|
| `mirchi-bar.swift` | Native macOS `NSStatusItem` (`MirchiBar.app`, Display-P3 lacquered cayenne red chili `🌶️` vector icon with smooth ruby-crimson pulse scaling), global outside-click & app-resign dismissal, weekday `10:00–16:00` & `19:00–22:00` non-activating auto-peek, zero-permission `CoreAudio` Mic + Zoom `CptHost` call guard, `S`/`L`/`MAX` + drag-resizable `NSPopover`, **detachable desktop `NSWindow` (`⧉`)**, **floating Smriti Sticky `NSPanel` (`📌`)**, and right-click 3-way mode switcher. |
| `mirchi_engine.py` | Keychain wrapper (`/usr/bin/security`), SQLite WAL store (`~/.mirchi/radar.sqlite`), consolidated single-list Smriti state (`~/.mirchi/smriti_state.json`), idempotent `pin_mirchi_item_to_smriti()` bridge, Enterprise-Grid-safe 3h Slack (`im`/`mpim`/channel) + Gmail crawler, `Leads & Peers Only` (`◆ Exec` / `◇ Peer`) gate, Passive Commitment Radar (`⏰`), thermal metrics, and **2-Seat AI Council** (`RED`/`YELLOW`/`GREEN`/`BLUE`). |
| `mirchi_server.py` | `127.0.0.1:19477` `ThreadingHTTPServer`, DNS-rebinding guard, lid-wake 3h scheduler, `/deck` UI route, and `/api/mirchi/*`, `/api/smriti/{state,pin}`, `/api/settings`, `/api/mode`, `/api/onboarding/*` endpoints. |
| `static/index.html` | Unified Mirchi shell (`SF Pro` + `IBM Plex Sans`) with 3-way mode switcher (`🌶️ Mirchi` / `🌶️ + Smriti` / `☀ Smriti`), `⤢ S/L/MAX` size cycler, `◢` corner drag grip, `⧉` desktop window button, `📌 Sticky` pop-out, and Keychain + Schedule Setup modal. |
| `static/smriti-native.js` | Minimal single-list `स्मृति / Smriti` Action Scratchpad (clickable `https://...` URLs, `💬 Open Slack ↗` / `✉️ Open Email ↗` pills, `P1`/`P2`/`P3` priorities, countdown/deadline timers, and 1-click `↩ ACK & Close`). |
| `static/mirchi-radar.js` | Highlighted `💬 Slack` / `✉️ Email` / `🌶️ All` tabs, prominent `💬 Open Slack ↗` / `✉️ Open Gmail ↗` row links, `? Colors` Council definitions guide, `☀ +Smriti` pin (`S`), sticky `⊘ Ignore` (`X`), and `▦ Split GitLab` / `▦ Unified Grid` heatmaps. |
| `static/mirchi-radar.css` | Crisp `SF Pro Text` + `IBM Plex Sans` typography (`JetBrains Mono` for numerals/badges), Council R/Y/G/B tokens, `? Colors` legend styles, Split GitLab matrix, and `☀ +Smriti` accent tokens. |
| `tests/test_mirchi_local.py` | 8-part unit & loopback security test suite (delegated resolution, DNS-rebinding `403`, 2-Seat Council, sticky Ignore, Smriti single-list marriage, Passive Commitment Radar, thermal/schedule endpoints, and Enterprise Grid DM/MPIM + Leads/Peers RED gate). |

---

## 4. Verification Gate Before Finishing Any Edit

```bash
python3 -m py_compile mirchi_engine.py mirchi_server.py tests/test_mirchi_local.py
node --check static/mirchi-radar.js && node --check static/smriti-native.js
bash -n install-mirchi-bar.sh
python3 -m unittest tests/test_mirchi_local.py -v
./install-mirchi-bar.sh --apply
```
