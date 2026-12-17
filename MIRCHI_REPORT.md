# Mirchi 🌶️ — Architecture, Capabilities & Engineering Report (v8.0)

**Classification:** Zero-Trust Local macOS Engineering Attention & Council Triage Engine  
**Runtime Footprint:** `127.0.0.1:19477` · macOS Login Keychain (`app.mirchi.slack-token`) · Pure Swift (`Cocoa` + `WebKit`) + Python 3 Stdlib (`sqlite3` WAL)  
**Zero External Dependencies:** `0` `pip` packages · `0` cloud databases · `0` external webhooks

---

## 1. Executive Summary

Engineering leaders, TPMs, and senior ICs drown in a single undifferentiated stream where **VP/Director release sign-off blockers** sit next to **ServiceNow automated broadcasts**, **`cc:` awareness threads**, and **war-room questions a direct report already answered two hours ago**.

**Mirchi** (`मिर्ची` — Hindi for **chili**, surfacing spicy hot topics `🌶️`) solves this strictly on-device:
1. **Menu-Bar Presence:** Native CoreGraphics red chili `NSStatusItem` with live `RED` + `+1 ACK` badge counts and automatic MacBook camera-notch / lid-wake self-healing (`NSWorkspace.didWakeNotification`).
2. **Highlighted `💬 Slack` vs. `✉️ Email` Channels:** Distinct high-contrast color coding (**Violet `💬 Slack`**, **Sky-Blue `✉️ Email`**, **Crimson `🌶️ All · Council`**) across the top command bar, queue stream pills, and inspector headers.
3. **Side-by-Side Slack + Email GitLab Heatmap (`▦ Split GitLab`):** Dual 5-row GitLab-style contribution matrices rendered side by side so you can compare Slack channel heat against Gmail inbox heat in a single glance, complete with white inner diamonds (`◆`) for executive pings and clickable `R / Y / G / B` jump pills.
4. **Adversarial 2-Seat AI Council (`Advocate` vs. `Skeptic`):** Arbitrates every open thread into a deterministic 4-color spectrum (**`RED`** Action · **`YELLOW`** DRI Watch · **`GREEN`** Ready for `+1 ACK` · **`BLUE`** Broadcast/FYI).

---

## 2. System Architecture

```text
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                         macOS User Session (100% On-Device)                          │
│                                                                                      │
│  ┌─────────────────────────┐      HTTP Loopback Only       ┌──────────────────────┐  │
│  │  MirchiBar.app (Swift)  │ ◄───────────────────────────► │  mirchi_server.py    │  │
│  │  • Red Chili NSImage    │     http://127.0.0.1:19477    │  • DNS-Rebind Guard  │  │
│  │  • Notch/Wake Healer    │     (Host/Origin Verified)    │  • 3h Wake Scheduler │  │
│  │  • WKWebView NSPopover  │                               └──────────┬───────────┘  │
│  └─────────────────────────┘                                          │              │
│                                                                       ▼              │
│  ┌─────────────────────────┐                               ┌──────────────────────┐  │
│  │  macOS Login Keychain   │ ◄─── /usr/bin/security ─────► │  mirchi_engine.py    │  │
│  │  • app.mirchi.slack-    │      (Zero tokens on disk)    │  • Watermark Crawler │  │
│  │    token (xoxp-...)     │                               │  • Exec ◆ Detector   │  │
│  │  • ~/.gmail-mcp OAuth   │                               │  • 2-Seat AI Council │  │
│  └─────────────────────────┘                               └──────────┬───────────┘  │
│                                                                       │              │
│                                                                       ▼              │
│                                                            ┌──────────────────────┐  │
│                                                            │ ~/.mirchi/           │  │
│                                                            │   radar.sqlite (WAL) │  │
│                                                            │   config.json (0600) │  │
│                                                            └──────────────────────┘  │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. What Changed in Mirchi v8.0

| Area | Upgrade Delivered |
|---|---|
| **Mirchi Native Runtime** | Native macOS app bundle (`MirchiBar.app`), LaunchAgents (`app.mirchi.server` / `app.mirchi.bar`), Keychain vault (`app.mirchi.slack-token`), local SQLite WAL (`~/.mirchi`), notifications (`🐇 Mirchi`), and loopback security test suite (`tests/test_mirchi_local.py`). |
| **Red Chili Icon (`🌶️`)** | Preserved the exact hand-tuned CoreGraphics sage-stem + terracotta-crimson curved chili `NSImage` in `mirchi-bar.swift`. |
| **Highlighted Slack & Email Tabs** | Upgraded top segmented tabs with dedicated channel identity accents (Violet `💬 Slack`, Sky-Blue `✉️ Email`, Crimson `🌶️ All · Council`), live `RED · Open` counters, and matching `💬 SLACK` / `✉️ EMAIL` pills on every card. |
| **Side-by-Side GitLab Heatmap (`▦ Split GitLab`)** | Added dual side-by-side 5-row GitLab heatmaps (**Slack Heatmap** left, **Email Heatmap** right) with per-channel `R / Y / G / B` filter pills, `◆` Leadership diamonds, and 1-click cell-to-inspector selection. |
| **Sticky `⊘ Ignore` / Mute (`X` Shortcut)** | Added persistent SQLite `ignored = 1` state that downgrades `urgency_score` to `5`, strips muted threads off all warning heatmaps & `RED` counters even across future 3-hour sweeps, and keeps them recoverable via the `⊘ Ignored` audit chip. |

---

## 4. Security & Privacy Guarantees

- **Zero Secrets on Disk:** `mirchi_engine.py` reads/writes Slack tokens strictly via macOS `/usr/bin/security` in your Login Keychain. `~/.mirchi/config.json` (`0600`) stores only non-secret team handles and preferences.
- **DNS-Rebinding Protection:** `MirchiRequestHandler._is_loopback_safe()` rejects any request whose `client_address` is non-loopback or whose `Host`/`Origin` header does not match `127.0.0.1` / `localhost` with `HTTP 403`.
- **No `search:read` Scope Required:** Incremental `updated_ms` conversation watermarks prune unchanged channels so sweeps finish in ~12 seconds with minimal Slack API calls.

---

## 5. Bundle Contents (`Mirchi` Folder)

- **`Mirchi_Interactive_Deck.html`** — Standalone 3-page interactive HTML presentation (Page 1: Architecture & Zero-Trust Flow · Page 2: How-To-Use & Live Split GitLab Heatmap Simulator · Page 3: 60-Second Onboarding Runbook).
- **`ONBOARDING.md`** — Copy-paste human onboarding & daily workflow guide.
- **`MIRCHI_REPORT.md`** — This engineering & architecture summary report.
- **`slack-app-manifest.yaml`** — 45-second Slack App Manifest for personal `xoxp-` user token creation.
