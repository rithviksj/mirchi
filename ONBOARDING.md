# Mirchi (`मिर्ची`) 🌶️ — Scoville-graded Slack & email, because "quick question" rarely is.

> **Why *Mirchi* (`🌶️`)?** *Mirchi* (`मिर्ची`) means **chili** in Hindi — built to spotlight the genuinely hot Slack & Email threads that need your call while quarantining lukewarm broadcast noise.
>
> **Zero-Trust Architecture:** Runs **100% locally** on your MacBook (`127.0.0.1:19477`). Your Slack token is stored strictly inside your own **macOS Login Keychain** (`app.mirchi.slack-token`), optional Gmail OAuth runs locally via `~/.gmail-mcp`, and zero tokens ever touch an external VM or cloud database. Zero `pip install` dependencies — uses pure macOS Swift (`Cocoa` + `WebKit` + `CoreAudio`) and Python 3 stdlib.

---

## What Mirchi Solves (In 20 Seconds)

If you are an **Engineering Manager, Director, Tech Lead, or PM**, standard Slack "Unreads" and Gmail Inboxes mash high-stakes executive asks together with noisy `cc:` FYI pings, IT broadcasts, and threads your team already answered.

Mirchi places a native **Thermal Red Chili (`🌶️`)** icon in your macOS menu bar, runs an **incremental sweep every 3 hours** across Slack & Gmail, and organizes your attention with a **2-Seat AI Council**, **Passive Commitment Radar (`⏰`)**, **Side-by-Side Slack + Email GitLab Heatmap**, and a built-in **1-List `स्मृति / Smriti` Action Scratchpad**:

1. **🌶️ All · Council (`2-Seat AI Council R/Y/G/B Spectrum` — click `? Colors` anytime in-app):**
   - Arbitrates every open Slack & Email item through two adversarial seats (*Seat 1: Escalation Advocate* vs. *Seat 2: Noise Skeptic*) into **`RED` / `YELLOW` / `GREEN` / `BLUE`**:
     - **`RED` (Needs Your Input — Spicy Hot):** Direct personal ask (`@you` / `To:`) OR active back-and-forth waiting on your decision. As `RED`s stack up or age, the menu-bar red chili darkens (`Kashmiri Red` $\rightarrow$ `Scarlet` $\rightarrow$ `Deep Crimson` $\rightarrow$ `Dark Ghost-Pepper Maroon`) and pulses faster.
     - **`YELLOW` (Active / `⏰` Promised Follow-Up):** Team DRI actively investigating within SLA, or a silent 1:1 DM / Email promise (*"I'll send X early next week"*).
     - **`GREEN` (`+1 ACK`):** Someone on your team (or a peer SME) already posted the fix/answer — tap **`👍 ACK`** once to confirm in-thread and close.
     - **`BLUE` (Broadcast / FYI):** IT comms, ServiceNow digests, program blasts, and `Cc:` awareness readouts — quarantined so they never pollute `RED`.
2. **💬 Slack vs. ✉️ Email Highlighted Source Tabs:**
   - Color-accented source tabs (**Violet `💬 Slack`** vs. **Sky-Blue `✉️ Email`** vs. **Crimson `🌶️ All · Council`**) with live `RED · Open` counters and matching `💬 SLACK` / `✉️ EMAIL` pills on every stream card and inspector header.
3. **▦ Side-by-Side Slack + Email GitLab Heatmap (`▦ Split GitLab`):**
   - Dual 5-row GitLab-style contribution matrices rendered side by side — **Slack Heatmap** on the left, **Email Heatmap** on the right — with per-source `R / Y / G / B` quick-jump badges and white inner diamonds (`◆`) marking VP / Director / Sr. Manager / PM pings.

### Technical & Security Q&A — LLM Usage, Runtime, API Keys & AI-IDE Workflows
> **Architecture & Security Summary:** `run_two_person_council()` (`mirchi_engine.py:1160`) is a deterministic, sub-millisecond Python policy engine — it makes **zero external LLM calls**, incurs **$0.00 in model costs**, and never sends Slack or email content to any model provider.

- **Q1: How are `RED / YELLOW / GREEN / BLUE` judged if no LLM is called?**
  - Two deterministic local rule sets arbitrate every thread inside `mirchi_engine.py`:
    - **Seat 1 (*Escalation Advocate*):** Evaluates direct `@you` / DM / personal `To:` asks, leadership sender roles (`◆`), active multi-turn back-and-forth threads where you haven't weighed in, ticket/incident markers, and SLA age.
    - **Seat 2 (*Noise & Delegation Skeptic*):** Checks whether a teammate (`team_handles`) or subject-matter expert already answered (**`GREEN · +1 ACK`**), whether you reacted with `✅` (`white_check_mark`) or replied in DM within 8 hours (**`CLOSED`**), or whether the message is an automated broadcast / mass `To:` ($\ge 6$ recipients) / `Cc:` FYI (**`BLUE`**).
- **Q2: Where does the service run, whose LLM is wired in, and whose tokens are used?**
  - **Where It Runs:** **100% locally on your MacBook** (`127.0.0.1:19477` LaunchAgent + `~/.mirchi/radar.sqlite` WAL) in pure Swift + Python 3 stdlib. Non-loopback / DNS-rebinding requests are rejected with `HTTP 403`.
  - **Whose LLM?** **None ($0.00).** Zero calls to OpenAI, Anthropic, Gemini, Vertex AI, Bedrock, or AI gateways.
  - **Whose Tokens?** **Strictly your own, stored locally** — zero LLM API keys exist in Mirchi; only your personal Slack `xoxp-...` in **macOS Login Keychain** (`app.mirchi.slack-token` + optional `app.mirchi.slack-rnd-token`) and optional local Gmail OAuth in `~/.gmail-mcp/`.
- **Q3: Do I need LLM API keys configured, and how can I verify network & token state myself?**
  - **No LLM keys or AI gateways are needed** (no `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, Vertex, or AI gateways setup required). Verify outbound endpoints + local Keychain/Gmail status in 5 seconds:
    ```bash
    grep -rnE "https://" mirchi_engine.py mirchi_server.py   # Strictly slack.com + googleapis.com
    ./install-mirchi-bar.sh --verify && curl -s http://127.0.0.1:19477/api/settings
    ```
- **Q4: How does Mirchi work alongside Claude Code, Cursor, IDEX, Windsurf, or Gemini CLI?**
  - Mirchi includes **`CLAUDE.md` / `AGENTS.md`**, so AI coding tools can assist with setup or local querying using their own existing IDE session while Mirchi itself never reads IDE keys or exposes tokens:
    1. **Guided Setup:** Open the repo in Claude Code / Cursor / IDEX and ask *"Set up Mirchi for me."* The agent compiles Mirchi, runs the 16 unit tests, writes non-secret settings to `~/.mirchi/config.json`, and prompts you to paste your `xoxp-` token directly into the macOS Keychain modal (**never** into chat).
    2. **On-Demand Local Triage:** Ask your IDE agent *"Read `http://127.0.0.1:19477/api/mirchi/overview` and summarize or draft replies for my top 3 ◆ RED items."*

---

## 2-Minute Onboarding Guide (For Humans)

### Prerequisites
- macOS 13+ with Xcode Command Line Tools (`xcode-select --install` — already present on developer Macs) and Python 3 (`python3 --version`).

### Step 1 — Run the 1-Line Installer
```bash
git clone https://github.com/rithviksj/mirchi.git
cd mirchi
./install-mirchi-bar.sh --apply
```
Look up at your **top-right macOS menu bar** — you will immediately see the **Red Chili (`🌶️`)** icon.

![Step 1 — Mirchi Menu-Bar Red Chili Icon](screenshots/step1-menubar-chili.png)

### Step 2 — Connect Your Personal Slack Token (0-Second Fast Path or New Manifest)
- **Option A — Zero-Wait Fast Path (Already Set Up Claude Code / Slack MCP?):**
  - If you already configured Slack MCP locally, `./install-mirchi-bar.sh --apply` (or clicking **`⚡ 1-Click Auto-Import Token`** inside `🌶️ -> ⚙ Setup`) automatically imports your existing `xoxp-...` token from `~/.mcp/slack-credentials.env` or `~/.claude.json` into macOS Login Keychain!
  - Or open your existing app at `https://api.slack.com/apps` $\rightarrow$ **OAuth & Permissions** $\rightarrow$ copy **User OAuth Token (`xoxp-...`)**.
- **Option B — Create a New Personal App (`https://api.slack.com/apps?new_app=1`):**
  1. Click **Create New App** $\rightarrow$ **Paste a manifest** $\rightarrow$ **Continue**.
  2. Switch to the **YAML** tab, paste the 11-scope allowlist manifest below (or click **`📋 Copy slack-app-manifest.yaml`** in `⚙ Setup` / `/guide`), select **Global** (primary) or **RND**, and click **Next** $\rightarrow$ **Create**:
     ```yaml
     display_information:
       name: Mirchi Personal Radar
       description: Local macOS Menu-Bar Slack & Email Radar
       background_color: "#9f2f37"
     oauth_config:
       scopes:
         user:
           - channels:history
           - channels:read
           - chat:write
           - groups:history
           - groups:read
           - im:history
           - im:write
           - mpim:history
           - mpim:write
           - users:read
           - users:read.email
       pkce_enabled: false
     settings:
       org_deploy_enabled: false
       socket_mode_enabled: false
       token_rotation_enabled: false
     ```
  3. Open **OAuth & Permissions** $\rightarrow$ click **Request to Workspace Install** $\rightarrow$ submit a 1-line note (*"Personal Slack triage"*).
  4. Once Slackbot notifies approval, click **Install** $\rightarrow$ **Allow** $\rightarrow$ copy **User OAuth Token (`xoxp-...`)**. *(Do **not** use `xoxe-` App Configuration Tokens — those only edit app manifests and expire in 12h.)*

![6-Step Slack App Manifest Walkthrough](screenshots/slack-setup-6step-strip.png)

### Step 3 — Paste Into Mirchi Keychain Setup
1. **Left-click** the **Red Chili (`🌶️`)** icon in your macOS menu bar (and click `⚙ Team & Keychain Setup` anytime to edit).
2. Fill in the **60-Second Local Keychain & Org Auto-Discovery** modal:
   - **Field 1 (`Slack User Token`):** Paste your `xoxp-...` token (`⌘V` or `📋 Paste` — saved directly to macOS Keychain `app.mirchi.slack-token`).
   - **✨ Auto-Discover Org Chain, Peers & Team:** Click **`⚡ Scan Org & Peers`** (choose **Depth 1** Line Manager or **Depth 2** Boss + Skip-Level Boss's Boss & Boss's Peers) or **`👥 Scan Team`**, then curate discovered chips with **`+`** (Approve) or **`✕`** (Exclude). Every field accepts `@handles`, `emails`, or `U.../W...` Slack User IDs!
   - **Field 2 (`Your Direct Reports / Team`):** Handles/emails/IDs of your team so Mirchi auto-flags `GREEN · +1 ACK`. *Leave blank if IC.*
   - **Field 3 (`Boss / Leadership`, `Peers`, & `Excluded`):** Optional handles to mark as `◆ Leadership` / `◇ Peer`, plus an optional **`Leads & Peers Only`** toggle so `RED` alerts stay focused strictly on your leads and peers.
   - **Field 4a (`Channels to Monitor`):** Defaults to **`ALL`** (monitors DMs, MPIMs, and every channel across Slack wherever you are `@pinged`/tagged) — or enter comma-separated `#channel` names.
   - **Field 4b & 5 (`Team Group Aliases` & `Scan Interval`):** Optional group handles (e.g., `@my-team`) and scan interval (defaults to **3 hours**).
   - **Field 6 (`Issue Tracker Base URL`):** Optional Jira URL (e.g., `https://jira.yourcompany.com`) so ticket chips become clickable links.
   - **Field 7 (`Weekday Auto-Peek & Call-Safe Schedule`):** Active windows (defaults to `10:00-16:00,19:00-22:00`, `Mon–Fri`), auto-peek interval (`60` min), and automatic Zoom / Mic Call Guard.
3. Click **Save to Keychain & Scan**. Within ~15 seconds, your **Side-by-Side Slack + Email GitLab Heatmap** and **Council Stream** populate!

![Step 3 — 60-Second Keychain Onboarding Modal](screenshots/step3-keychain-modal.png)

![Step 4 — Live Mirchi Split GitLab Workbench](screenshots/step4-split-gitlab-workbench.png)

### Optional Step 4 — Enable Local Gmail `To:` vs. `Cc:` Radar (Step-by-Step)
Mirchi sweeps Gmail directly from your Mac using pure Python stdlib HTTPS (`gmail.googleapis.com` + `oauth2.googleapis.com`) — **zero email bodies or tokens ever go to an external server or LLM**.

1. **Already using Gmail / Google Workspace MCP in Claude Code or IDEX?**
   - If `~/.gmail-mcp/gcp-oauth.keys.json` and `~/.gmail-mcp/credentials.json` already exist on your Mac, **zero setup is needed** — Mirchi auto-detects them (`"gmail_connected": true` on `http://127.0.0.1:19477/api/health`) and populates the sky-blue **`✉️ Email`** tab and right-hand **Email Heatmap** every 3 hours (or immediately when you click **Scan**).
2. **Setting up Gmail on a fresh Mac (one-time, ~2 minutes):**
   - In Google Cloud Console (**APIs & Services $\rightarrow$ Library**), enable the **Gmail API** on a personal/internal project and create an **OAuth 2.0 Client ID** of type **Desktop App**.
   - Download the client JSON and save it to `~/.gmail-mcp/gcp-oauth.keys.json` (`mkdir -p ~/.gmail-mcp && chmod 700 ~/.gmail-mcp`).
   - Run one browser OAuth consent pass to create `~/.gmail-mcp/credentials.json`:
     ```bash
     npx -y @gongrzhe/server-gmail-autoauth-mcp auth
     ```
   - Click **Scan** inside Mirchi (or verify with `curl -s http://127.0.0.1:19477/api/health | grep gmail_connected`).
3. **How Mirchi Grades Your Inbox (`classify_email_thread`):**
   - **Query Scope:** `in:inbox newer_than:14d -category:promotions -category:social -category:forums -from:noreply -from:no-reply` (up to 45 recent inbox threads per sweep; automated single-message Workday/Jira/noreply blasts are skipped).
   - **`RED` (Needs Your Reply):** Personal `To:` ask directed at you, OR an active multi-message (`2+` replies) back-and-forth thread where you are on `To:`/`Cc:` and haven't weighed in yet.
   - **`GREEN` (`+1 ACK`):** A direct report (`team_handles`) or peer SME already replied with the answer after the inbound ask.
   - **`YELLOW` (`⏰` Promise / Team Watch):** Mirchi detected a follow-up commitment you made on the thread (*"I'll send Monday"*), or an active leadership awareness thread.
   - **`BLUE` (Broadcast / FYI):** Mass `To:` blasts ($\ge 6$ recipients where your name isn't called out), passive `Cc:`/`Bcc:` threads, and IT/ServiceNow/program announcements — quarantined out of `RED` and bulk-clearable in 1 click.
   - **`CLOSED`:** Any thread where **you** sent the latest reply.

---

## Streamlined Visualizers, 3-Way Modes & Keyboard Shortcuts
- **`▦ Split GitLab` (Default):** Side-by-side **💬 Slack** + **✉️ Email** 5-row GitLab heatmaps with clickable `R/Y/G/B` mini-pills, `T1..T5` hover tooltips, and `◆` Exec diamonds.
- **`▦ Unified Grid`:** Combined 5-row GitLab contribution matrix + 4 Spectrum KPI cards.
- **3-Way Mode Switcher:** **`🌶️ Mirchi`** (Radar only) · **`🌶️ + Smriti`** (Radar + 1-list Scratchpad side-by-side) · **`☀ Smriti`** (Scratchpad only).
- **Flexible Window Sizing (`⤢ S/L/MAX`, `◢` Drag & `⧉` Desktop Window) + Keyboard Triage:** Opens compact (`680×575`) and expands on `Enter` / `D` / **`Details ▸`** (`Esc` folds back); cycle **`⤢ S` / `⤢ L` / `⤢ MAX` (94% screen)**, drag the bottom-right **`◢`** corner grip, or detach into a native macOS `NSWindow` (**`⧉`**) · `J`/`K` navigate · `S` Pin to Smriti · `A` instant `+1 ACK` · `E` Mark Done · `X` Sticky `⊘ Ignore` / Mute · `O` (or click **`💬 Open Slack ↗`** / **`✉️ Open Gmail ↗`**) to jump straight into the thread · `/` Search.
- **How To Remove / Uninstall Mirchi & Confirm Zero Footprint (Also in `⚙ Setup` -> Section 8):**
  ```bash
  # Option A: Stop & unload LaunchAgents (keeps Keychain token & ~/.mirchi Smriti notes; pauses watchdog)
  ./install-mirchi-bar.sh --uninstall

  # Option B: Full Factory Wipe (removes LaunchAgents, processes, Keychain token, ~/.mirchi, & MirchiBar.app)
  ./install-mirchi-bar.sh --uninstall --purge

  # Option C: 5-Point Confirmation Audit (or run raw macOS checks directly)
  ./install-mirchi-bar.sh --verify
  launchctl list | grep mirchi || echo "0 LaunchAgents"
  pgrep -fl "MirchiBar|mirchi_server" || echo "0 Processes"
  lsof -nP -iTCP:19477 -sTCP:LISTEN || echo "Port 19477 CLOSED"
  security find-generic-password -a "$USER" -s "app.mirchi.slack-token" >/dev/null 2>&1 && echo "Keychain: PRESENT" || echo "Keychain: REMOVED"
  ```
