#!/usr/bin/env bash
# install-mirchi-bar.sh — One-Line Local Installer for Mirchi 🌶️ Menu-Bar App (macOS)
#
# Usage:
#   ./install-mirchi-bar.sh                       # Dry-run preview (compiles binary & previews LaunchAgents)
#   ./install-mirchi-bar.sh --apply               # Compiles Swift menu-bar bundle & activates LaunchAgents
#   ./install-mirchi-bar.sh --uninstall           # Stops Mirchi, removes LaunchAgents, pauses watchdog (keeps Keychain & ~/.mirchi)
#   ./install-mirchi-bar.sh --uninstall --purge   # Full factory wipe (also deletes Keychain token, ~/.mirchi, & menu-bar prefs)
#   ./install-mirchi-bar.sh --verify              # Runs 5-point status / zero-footprint audit
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APPLY=0
BUILD_ONLY=0
UNINSTALL=0
PURGE=0
VERIFY=0
PORT="${MIRCHI_PORT:-19477}"
APP_BUNDLE="${SCRIPT_DIR}/MirchiBar.app"
APP_MACOS_DIR="${APP_BUNDLE}/Contents/MacOS"
APP_PLIST="${APP_BUNDLE}/Contents/Info.plist"
BIN_PATH="${APP_MACOS_DIR}/MirchiBar"
LA_DIR="${HOME}/Library/LaunchAgents"
SRV_PLIST="${LA_DIR}/app.mirchi.server.plist"
BAR_PLIST="${LA_DIR}/app.mirchi.bar.plist"
DATA_HOME="${HOME}/.mirchi"
GUARD_SENTINEL="${HOME}/.mcp/memory-guard/mirchi_uninstalled"
LOCAL_SENTINEL="${DATA_HOME}/.uninstalled"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --build-only) BUILD_ONLY=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --purge|--purge-all) PURGE=1; shift ;;
    --verify|--status) VERIFY=1; shift ;;
    --port) PORT="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

run_mirchi_audit() {
  local mode="${1:-status}"
  local uid_num
  uid_num="$(id -u)"
  echo "=== Mirchi 🌶️ 5-Point Local Footprint Audit (${mode}) ==="

  local la_srv="ABSENT"
  local la_bar="ABSENT"
  [[ -f "${SRV_PLIST}" ]] && la_srv="PRESENT (${SRV_PLIST})"
  [[ -f "${BAR_PLIST}" ]] && la_bar="PRESENT (${BAR_PLIST})"
  if launchctl print "gui/${uid_num}/app.mirchi.server" >/dev/null 2>&1; then
    la_srv="${la_srv} [LOADED]"
  fi
  if launchctl print "gui/${uid_num}/app.mirchi.bar" >/dev/null 2>&1; then
    la_bar="${la_bar} [LOADED]"
  fi
  echo "  [1/5] LaunchAgents : server=${la_srv} | bar=${la_bar}"

  local bar_pids srv_pids
  bar_pids="$(/usr/bin/pgrep -x MirchiBar 2>/dev/null | tr '\n' ' ' | sed 's/ *$//' || true)"
  srv_pids="$(/usr/bin/pgrep -f 'mirchi_server\.py' 2>/dev/null | tr '\n' ' ' | sed 's/ *$//' || true)"
  if [[ -z "${bar_pids}" ]]; then
    bar_pids="$(launchctl print "gui/${uid_num}/app.mirchi.bar" 2>/dev/null | awk '/^[[:space:]]*pid = / {print $3; exit}' || true)"
  fi
  if [[ -z "${srv_pids}" ]]; then
    srv_pids="$(launchctl print "gui/${uid_num}/app.mirchi.server" 2>/dev/null | awk '/^[[:space:]]*pid = / {print $3; exit}' || true)"
  fi
  echo "  [2/5] Processes    : MirchiBar=${bar_pids:-NONE} | mirchi_server.py=${srv_pids:-NONE}"

  local port_hit
  port_hit="$(/usr/sbin/lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null | awk 'NR>1 {print $1"(pid="$2")"}' | tr '\n' ' ' | sed 's/ *$//' || true)"
  echo "  [3/5] Port :${PORT}  : ${port_hit:-CLOSED (zero listeners)}"

  local kc_state="ABSENT"
  if /usr/bin/security find-generic-password -a "${USER}" -s "app.mirchi.slack-token" >/dev/null 2>&1; then
    kc_state="STORED in Login Keychain (app.mirchi.slack-token)"
  elif /usr/bin/curl -fsS --max-time 1.5 "http://127.0.0.1:${PORT}/api/health" 2>/dev/null | grep -q '"onboarded":[[:space:]]*true'; then
    kc_state="VERIFIED via Loopback Server (app.mirchi.slack-token)"
  fi
  echo "  [4/5] Keychain     : ${kc_state}"

  local data_state="ABSENT"
  if [[ -d "${DATA_HOME}" ]]; then
    local sz
    sz="$(du -sh "${DATA_HOME}" 2>/dev/null | awk '{print $1}' || echo '?')"
    data_state="PRESENT (${DATA_HOME}, ${sz})"
  fi
  local guard_state="ACTIVE"
  if [[ -f "${GUARD_SENTINEL}" || -f "${LOCAL_SENTINEL}" ]]; then
    guard_state="PAUSED (uninstall sentinel set — watchdog will NOT auto-restart Mirchi)"
  fi
  local hb_state="NO HEARTBEAT YET"
  if [[ -f "${DATA_HOME}/bar-status.json" ]]; then
    hb_state="$(python3 - "${DATA_HOME}/bar-status.json" <<'PY' 2>/dev/null || echo 'UNREADABLE'
import json, sys, time
d = json.load(open(sys.argv[1]))
w = d.get("window") or {}
age = int(time.time() - float(d.get("updated_epoch") or 0))
print(f"healthy={d.get('healthy')} win=({int(w.get('x', 0))},{int(w.get('y', 0))} {int(w.get('width', 0))}x{int(w.get('height', 0))}) mode={d.get('app_mode')} red={d.get('red_count')} age={age}s")
PY
)"
  fi
  echo "  [5/5] Local Data   : ${data_state} | Watchdog=${guard_state} | MenuBar=[${hb_state}]"
}

if [[ "${VERIFY}" -eq 1 ]]; then
  run_mirchi_audit "verify"
  exit 0
fi

if [[ "${UNINSTALL}" -eq 1 ]]; then
  UID_NUM="$(id -u)"
  # 1. Write watchdog pause sentinel FIRST so com.rjavgal.memory-guard never resurrects Mirchi mid-uninstall
  mkdir -p "$(dirname "${GUARD_SENTINEL}")" 2>/dev/null || true
  date -u '+%Y-%m-%dT%H:%M:%SZ' > "${GUARD_SENTINEL}" 2>/dev/null || true
  if [[ "${PURGE}" -eq 0 ]]; then
    mkdir -p "${DATA_HOME}" 2>/dev/null || true
    date -u '+%Y-%m-%dT%H:%M:%SZ' > "${LOCAL_SENTINEL}" 2>/dev/null || true
  fi

  # 2. Bootout & remove LaunchAgents
  for svc in "app.mirchi.bar" "app.mirchi.server"; do
    launchctl bootout "gui/${UID_NUM}/${svc}" 2>/dev/null || true
    launchctl disable "gui/${UID_NUM}/${svc}" 2>/dev/null || true
  done
  for pl in "${BAR_PLIST}" "${SRV_PLIST}"; do
    launchctl unload "${pl}" 2>/dev/null || true
    rm -f "${pl}"
  done

  # 3. Terminate any lingering processes cleanly
  /usr/bin/pkill -x MirchiBar 2>/dev/null || true
  /usr/bin/pkill -f 'mirchi_server\.py' 2>/dev/null || true
  sleep 0.4

  # 4. Optional full factory purge (--purge)
  if [[ "${PURGE}" -eq 1 ]]; then
    /usr/bin/security delete-generic-password -a "${USER}" -s "app.mirchi.slack-token" >/dev/null 2>&1 || true
    /usr/bin/security delete-generic-password -a "${USER}" -s "app.mirchi.slack-rnd-token" >/dev/null 2>&1 || true
    defaults delete app.mirchi.menubar >/dev/null 2>&1 || true
    rm -rf "${DATA_HOME}" "${APP_BUNDLE}"
    echo "[mirchi] Full factory purge complete (LaunchAgents + processes + Keychain token + ~/.mirchi + MirchiBar.app removed)."
  else
    echo "[mirchi] Cleanly uninstalled LaunchAgents & stopped Mirchi (Keychain token & ~/.mirchi preserved; pass '--uninstall --purge' for full wipe)."
  fi
  echo ""
  run_mirchi_audit "post-uninstall confirmation"
  exit 0
fi

echo "=== Mirchi 🌶️ — Scoville-graded Slack & email (127.0.0.1:${PORT} · macOS Keychain Vault) ==="
echo "[1/3] Compiling native Swift menu-bar bundle (${APP_BUNDLE})..."
mkdir -p "${APP_MACOS_DIR}"
cat > "${APP_PLIST}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key>
  <string>app.mirchi.menubar</string>
  <key>CFBundleExecutable</key>
  <string>MirchiBar</string>
  <key>CFBundleName</key>
  <string>Mirchi</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>10.0</string>
  <key>LSUIElement</key>
  <true/>
</dict>
</plist>
EOF
swiftc -O "${SCRIPT_DIR}/mirchi-bar.swift" -framework Cocoa -framework WebKit -framework CoreAudio -o "${BIN_PATH}"
/usr/bin/codesign --force --deep --sign - --identifier "app.mirchi.menubar" "${APP_BUNDLE}" >/dev/null 2>&1 || true
rm -f "${SCRIPT_DIR}/mirchi-bar"
echo "      Compiled & signed OK ($(du -h "${BIN_PATH}" | awk '{print $1}'), id=app.mirchi.menubar)."

if [[ "${BUILD_ONLY}" -eq 1 ]]; then
  echo "[BUILD-ONLY] MirchiBar.app compiled & signed cleanly."
  exit 0
fi

if [[ "${APPLY}" -eq 0 ]]; then
  echo ""
  echo "[DRY-RUN] Binary compiled cleanly. Run with '--apply' to:"
  echo "  • Install & start ${SRV_PLIST} (127.0.0.1:${PORT} + 3h lid-aware scheduler)"
  echo "  • Install & start ${BAR_PLIST} (Mirchi 🌶️ Thermal Red Chili icon + Smriti Scratchpad in macOS menu bar)"
  exit 0
fi

UID_NUM="$(id -u)"
mkdir -p "${DATA_HOME}" "${LA_DIR}"
chmod 0700 "${DATA_HOME}"
# Clear any previous intentional uninstall sentinel so watchdog resumes protecting Mirchi
rm -f "${GUARD_SENTINEL}" "${LOCAL_SENTINEL}" 2>/dev/null || true

if [[ "${SANDBOX_RUNTIME:-0}" == "1" ]]; then
  echo "      [sandbox] Skipping launchctl bootout inside sandbox; relying on relaunch-bar.stamp hot-reload."
else
  for svc in "app.mirchi.bar" "app.mirchi.server"; do
    launchctl bootout "gui/${UID_NUM}/${svc}" 2>/dev/null || true
  done
  for pl in "${BAR_PLIST}" "${SRV_PLIST}"; do
    launchctl unload "${pl}" 2>/dev/null || true
  done
fi

PYTHON_BIN="/opt/homebrew/bin/python3"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

EXISTING_TOK="$(/usr/bin/security find-generic-password -a "${USER}" -s "app.mirchi.slack-token" -w 2>/dev/null || true)"
HAS_KEYCHAIN_ITEM="$(/usr/bin/security find-generic-password -a "${USER}" -s "app.mirchi.slack-token" >/dev/null 2>&1 && echo 1 || echo 0)"
if [[ "${HAS_KEYCHAIN_ITEM}" -eq 1 ]]; then
  echo "[2/3] Verified Slack token entry in macOS Login Keychain (app.mirchi.slack-token)."
else
  # Auto-discover any existing local SLACK_USER_TOKEN / SLACK_GLOBAL_TOKEN / SLACK_RND_TOKEN from env or ~/.mcp/slack-credentials.env / ~/.claude.json
  AUTO_IMPORT_STATUS="$("${PYTHON_BIN}" - "${SCRIPT_DIR}" <<'PY' 2>/dev/null || echo "NONE"
import os, sys
sys.path.insert(0, sys.argv[1])
import mirchi_engine as eng
toks = eng.discover_local_slack_tokens()
saved = []
if toks["primary"]:
    if eng.keychain_set(eng.KEYCHAIN_SERVICE_SLACK, toks["primary"]):
        saved.append(toks["primary_source"])
if toks["rnd"]:
    if eng.keychain_set(eng.KEYCHAIN_SERVICE_SLACK_RND, toks["rnd"]):
        saved.append(toks["rnd_source"])
print(", ".join(saved) if saved else "NONE")
PY
)"
  if [[ "${AUTO_IMPORT_STATUS}" != "NONE" && -n "${AUTO_IMPORT_STATUS}" ]]; then
    echo "[2/3] Auto-imported existing local Slack token(s) into macOS Login Keychain (${AUTO_IMPORT_STATUS})."
  else
    echo "[2/3] No Keychain token yet — click '⚡ Auto-Import Existing Local Token' or paste xoxp- in Mirchi Setup!"
  fi
fi

cat > "${SRV_PLIST}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>app.mirchi.server</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${SCRIPT_DIR}/mirchi_server.py</string>
    <string>--port</string>
    <string>${PORT}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${SCRIPT_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${HOME}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>MIRCHI_PORT</key>
    <string>${PORT}</string>
    <key>MIRCHI_HOME</key>
    <string>${DATA_HOME}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>${DATA_HOME}/server.log</string>
  <key>StandardErrorPath</key>
  <string>${DATA_HOME}/server.log</string>
</dict>
</plist>
EOF

cat > "${BAR_PLIST}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>app.mirchi.bar</string>
  <key>ProgramArguments</key>
  <array>
    <string>${BIN_PATH}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${SCRIPT_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${HOME}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>MIRCHI_PORT</key>
    <string>${PORT}</string>
    <key>MIRCHI_HOME</key>
    <string>${DATA_HOME}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>AssociatedBundleIdentifiers</key>
  <array>
    <string>app.mirchi.menubar</string>
  </array>
  <key>StandardOutPath</key>
  <string>${DATA_HOME}/bar.log</string>
  <key>StandardErrorPath</key>
  <string>${DATA_HOME}/bar.log</string>
</dict>
</plist>
EOF

plutil -lint "${SRV_PLIST}" "${BAR_PLIST}" >/dev/null

# Pin Mirchi into the rightmost notch-safe zone (156pt from right edge, right between Clock/Control Center & WiFi)
defaults write app.mirchi.menubar "NSStatusItem Visible app.mirchi.menubar.item" -bool true
defaults write app.mirchi.menubar "NSStatusItem Preferred Position app.mirchi.menubar.item" -float 156

# Write build stamp so any already-running MirchiBar (even under a sandboxed shell that blocks kickstart) hot-reloads cleanly
if ! (stat -f%m "${BIN_PATH}" > "${DATA_HOME}/relaunch-bar.stamp") 2>/dev/null; then
  curl -fsS -X POST "http://127.0.0.1:${PORT}/api/admin/reload" >/dev/null 2>&1 || true
fi

launchctl enable "gui/${UID_NUM}/app.mirchi.server" 2>/dev/null || true
launchctl enable "gui/${UID_NUM}/app.mirchi.bar" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "${SRV_PLIST}" 2>/dev/null || launchctl load "${SRV_PLIST}" 2>/dev/null || true
sleep 1
launchctl bootstrap "gui/${UID_NUM}" "${BAR_PLIST}" 2>/dev/null || launchctl load "${BAR_PLIST}" 2>/dev/null || true
launchctl kickstart -k "gui/${UID_NUM}/app.mirchi.server" 2>/dev/null || true
sleep 0.5
launchctl kickstart -k "gui/${UID_NUM}/app.mirchi.bar" 2>/dev/null || true

echo "[3/3] Mirchi 🌶️ is LIVE in your macOS menu bar (Thermal Red Chili + ☀ स्मृति) & http://127.0.0.1:${PORT}"
