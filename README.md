# Mirchi (`मिर्ची`) 🌶️ — Scoville-graded Slack & email, because "quick question" rarely is.

> **Why *Mirchi* (`🌶️`)?**
> *Mirchi* (`मिर्ची`) means **chili** in Hindi — built to separate genuine five-alarm fires across Slack & Email from Lukewarm `cc:` noise that just dressed up as an emergency.
>
> **Mirchi v10.0 unites two local engines inside ONE crisp `SF Pro` + `IBM Plex Sans` menu-bar app:**
> 1. **🌶️ Mirchi Council Radar + Passive Commitment Radar (`⏰`):** Sweeps Slack (channels, `im` DMs, and `mpim` group chats — Enterprise Grid safe) & Gmail every 3 hours, supports **`Leads & Peers Only`** (`◆ Exec` / `◇ Peer`) filtering, arbitrates every thread via a **2-Seat AI Council** (`RED` · `YELLOW` · `GREEN` · `BLUE`), and renders a **Side-by-Side Slack + Email GitLab Heatmap**.
> 2. **☀ स्मृति / Smriti Action Scratchpad (Zero-Clutter Single List):** One clean scrollable task sheet with `P1`/`P2`/`P3` priorities, countdown/deadline timers, auto-linkified `https://...` URLs, `💬 Open Slack ↗` / `✉️ Open Email ↗` pills, and a detachable floating sticky (`📌 Sticky`) — disk-backed at `~/.mirchi/smriti_state.json`.
> 3. **Clean 3-Way Operating Mode Switcher + Multi-Monitor Resizing (`⤢ S/L/MAX`, Corner Drag & `⧉` Window):**
>    - **`🌶️ Mirchi`** — 100% Slack & Email Council Radar (hides Smriti completely).
>    - **`🌶️ + Smriti`** — Side-by-side Radar (left) + Smriti Scratchpad (right).
>    - **`☀ Smriti`** — Pure distraction-free Smriti Action Scratchpad (hides Slack/Email radar and urgent counts).
>    - Resize via **`⤢ S` / `⤢ L` / `⤢ MAX` (94% display)**, drag the bottom-right corner **`◢`**, or click **`⧉`** to detach a full native macOS `NSWindow`.
> 4. **Lacquered Cayenne Chili + Call-Safe Weekday Auto-Peek:** Sleek Display-P3 ruby-to-crimson cayenne chili pod that breathes/pulses faster as `RED`s stack up. Passively peeks every ~60m during configurable weekday windows (`10:00–16:00` & `19:00–22:00`) without stealing keyboard focus, and automatically pauses during Zoom / Mic calls (`CoreAudio` + `CptHost`, zero TCC permissions).
>
> **Zero-Trust Architecture & Zero Cloud LLM ($0.00):**
> - **Where does it run?** **100% locally on your MacBook** (`127.0.0.1:19477` LaunchAgent + `~/.mirchi/radar.sqlite` WAL) in pure macOS Swift + Python 3 stdlib (`0` `pip` packages).
> - **How are `RED / YELLOW / GREEN / BLUE` judged & whose LLM?** **No external LLM is called.** Mirchi's **2-Seat Policy Council** (`run_two_person_council` — *Advocate* vs. *Skeptic*) runs deterministically on your CPU in sub-millisecond Python — **zero OpenAI, Anthropic, Gemini, Vertex, or AI gateways calls, zero LLM API keys, and zero message text ever sent to any model provider.**
> - **Whose tokens?** Strictly **yours, stored locally**: your personal Slack `xoxp-...` token in **macOS Login Keychain** (`app.mirchi.slack-token`, plus optional secondary `app.mirchi.slack-rnd-token`), and optional local Gmail OAuth (`~/.gmail-mcp/gcp-oauth.keys.json` + `credentials.json`) refreshed directly against Google OAuth2 over HTTPS.

---

## 📖 User Guide, PDF Guide & Interactive Architecture Deck

- **5-Page PDF User Guide (Light Theme, Copyable Slack Manifest + Technical Q&A):**
  - **[`Mirchi_User_Guide.pdf`](./Mirchi_User_Guide.pdf)** *(live at **`http://127.0.0.1:19477/guide.pdf`**)*
- **Light-Theme HTML User Guide & Triage Workflow (`Mirchi_User_Guide.html`):**
  - **[`Mirchi_User_Guide.html`](./Mirchi_User_Guide.html)** *(live at **`http://127.0.0.1:19477/guide`**, or click **`📖 Guide`** in the Mirchi top bar)*
- **5-Act Interactive Demo & Architecture Deck (`Mirchi_Interactive_Deck.html`):**
  - **[`Mirchi_Interactive_Deck.html`](./Mirchi_Interactive_Deck.html)** *(live at **`http://127.0.0.1:19477/deck`**, or click **`🎬 Demo`** in the Mirchi top bar)*

---

## Highlights in Mirchi v10.0

- **1-Click Org-Chart Auto-Discovery (`Depth 1` / `Depth 2`), Flexible Identifier Resolver & `🌐 ALL` Channels:** Auto-discovers your manager chain, skip-level leadership, peers, and direct reports from Slack profiles into an interactive `+` (Approve) / `✕` (Exclude) review tray; resolves `@handles`, `emails`, and `U.../W...` Slack IDs automatically; and monitors **`ALL`** channels wherever you are `@pinged` (or specific `#channels`).
- **Notch-Safe Pulsating Cayenne Red Chili Menu-Bar Icon (`🌶️`):** Custom CoreGraphics Display-P3 lacquered cayenne pod + emerald stem pinned to the notch-safe right menu-bar zone (`NSScreen.auxiliaryTopRightArea`, slot `156.0`) whose ruby-crimson pulse scales with `RED` count & age, while pausing during Zoom / Mic calls.
- **Readable `SF Pro` + `IBM Plex Sans` UI & Flexible Window Sizing (`⤢ S/L/MAX` · `◢` Drag · `⧉` Window):** Opens compact by default, closes cleanly whenever you click outside, flaps open on **`Details ▸`** / `Enter` (`Esc` folds back), cycles `S` / `L` / `MAX` (94% screen), supports freehand corner drag, and detaches into a native macOS `NSWindow` (`⧉`). Every row includes a direct **`💬 Open Slack ↗`** / **`✉️ Open Gmail ↗`** button, plus an inline **`? Colors`** Council legend.
- **1-Click "Pin to Smriti" (`S` Shortcut / `☀ +Smriti`) & Two-Way Closure:**
  - Press **`S`** (or click **`☀ +Smriti`**) on any Slack/Email item in Mirchi to pin it straight onto your single-list Smriti scratchpad with sender, channel/subject, priority (`P1` for `RED`/`◆`), and thread permalink.
  - Tick the task **`✓ Done`** inside Smriti and click **`↩ ACK & Close`** to post your Slack confirmation and close the radar item in one shot!
- **3-Way Mode Switcher + Detachable Floating Sticky (`📌 Sticky`):**
  - Switch between **`🌶️ Mirchi`**, **`🌶️ + Smriti`**, and **`☀ Smriti`** (zero Slack token required in `☀ Smriti` mode).
  - Click **`📌 Sticky`** (or right-click the menu-bar chili $\rightarrow$ **`Pop Out Floating स्मृति Sticky Window`**) for an always-on-top `NSWindowLevel.floating` sticky across all macOS Spaces.
- **Side-by-Side Slack + Email GitLab Heatmap (`▦ Split GitLab`) + Sticky `⊘ Ignore` (`X`):** Dual 5-row R/Y/G/B GitLab contribution grids with `◆` Leadership diamonds, `T1..T5` hover tooltips, and permanent thread mute.

---

## Quick Start (60 Seconds)

```bash
git clone https://github.com/rithviksj/mirchi.git
cd mirchi
./install-mirchi-bar.sh --apply
```

1. Click the **Red Chili (`🌶️`)** icon in your macOS menu bar.
2. **Want pure offline sticky notes first?** Click **`Use ☀ Smriti Only`** — zero tokens needed!
3. **Want full Slack triage?**
   - **0-Second Fast Path:** If you already configured a Slack `xoxp-...` token for Claude Code / Slack MCP (`~/.mcp/slack-credentials.env` or `~/.claude.json`), `./install-mirchi-bar.sh --apply` or **`⚡ 1-Click Auto-Import Token`** inside `⚙ Setup` imports it straight into macOS Keychain automatically!
   - **New App:** Open `https://api.slack.com/apps?new_app=1` $\rightarrow$ **Paste a manifest** $\rightarrow$ **YAML** tab (`slack-app-manifest.yaml`) $\rightarrow$ **Request to Workspace Install** $\rightarrow$ copy `xoxp-...` $\rightarrow$ click **`⚡ Scan Org`** / **`👥 Scan Team`** $\rightarrow$ **Save to Keychain & Scan**.
4. **Want Gmail `To:` vs. `Cc:` scan too (Optional)?** If `~/.gmail-mcp/gcp-oauth.keys.json` + `credentials.json` exist on your Mac (standard Gmail MCP setup), Mirchi **auto-detects them with zero extra config** (`gmail_connected: true`). On a fresh Mac, create a Google Cloud Desktop OAuth client saved to `~/.gmail-mcp/gcp-oauth.keys.json` and run `npx -y @gongrzhe/server-gmail-autoauth-mcp auth` once — Mirchi will sweep `in:inbox newer_than:14d`, grade personal `To:` & active back-and-forth threads `RED`, teammate replies `GREEN`, promises `YELLOW ⏰`, and mass `Cc:`/broadcasts `BLUE`.

---

## Clean Uninstall & Zero-Footprint Confirmation (Anytime)

Mirchi uses zero root daemons and zero `pip` packages (also copyable anytime in-app via **`⚙ Setup` -> Section 8**):

```bash
# Stop & unload Mirchi (keeps Keychain token & ~/.mirchi Smriti notes)
./install-mirchi-bar.sh --uninstall

# Full factory wipe (also deletes Keychain token, ~/.mirchi, & MirchiBar.app)
./install-mirchi-bar.sh --uninstall --purge

# 5-point verification audit (LaunchAgents, PIDs, port :19477, Keychain, local data)
./install-mirchi-bar.sh --verify
```

---

## Documentation & Guides

- **[`Mirchi_Interactive_Deck.html`](./Mirchi_Interactive_Deck.html)** — 5-act Big Splash Demo & Architecture Deck (with presenter talk-track cues & live timer).
- **[`ONBOARDING.md`](./ONBOARDING.md)** — Full step-by-step human onboarding & daily 90-second triage guide.
- **[`MIRCHI_REPORT.md`](./MIRCHI_REPORT.md)** — Engineering architecture & security guarantees report.
- **[`CLAUDE.md`](./CLAUDE.md)** — AI agent customization & setup spec (Claude Code, IDEX, Cursor, Gemini CLI).
