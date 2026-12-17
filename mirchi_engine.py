"""mirchi_engine.py — Mirchi 🌶️ Zero-Dependency Local macOS Slack + Email + 2-Agent Council Triage Engine.

Core Capabilities:
  1. 3-Hour Default Cadence (`SCAN_INTERVAL_SECONDS = 3 * 3600`):
     Incremental watermark-diffed Slack crawler (`users.conversations` `updated_ms` pruning) +
     pure-stdlib Gmail OAuth2 Inbox Thread scanner (`gmail/v1/users/me/threads`).
  2. Strict Primary Ask vs. Secondary CC/FYI Separation:
     - `PRIMARY_ASK` (`UNRESOLVED_DIRECT`): User is in the addressed recipient list (`@you` / `To:`)
       AND a question is asked OR user is asked to **notify, let us know, confirm, assign, approve,
       update, sign off, or unblock** — with no resolution posted yet.
     - `SECONDARY_FYI` (`WAITING_ON_TEAM`): User is `cc:`'d as an FYI / awareness readout, OR
       co-tagged with a Team DRI who is actively handling it within SLA.
     - `NEEDS_ACK` (`DELEGATED_NEEDS_ACK`): A primary ask where a Team DRI or peer SME already posted
       the answer/fix/MR after the ask — ready for a 1-click `👍 +1 ACK`.
  3. Leadership Ping (`◆`) vs. Engineer Ping (`●`) Persona Attribution:
     Extracted automatically from Slack `users.info -> profile.title` (VP, SVP, Director, Sr Mgr,
     Engineering Manager, Product Manager, TPM) + configurable `leadership_handles` overrides.
  4. 2-Person AI Council Judge (`Council Agent A: Escalation Advocate` vs. `Council Agent B: Noise Skeptic`):
     Every open Slack & Email item is independently evaluated by two adversarial personas (via LLM
     dual-persona prompt when gateway quota is available, with deterministic 2-persona rubric always
     active), arbitrating each item into **HIGH / MED / LOW** priority and **Immediate Action Candidate**
     vs. **Misc / Awareness** for the unified QA-EPR-style Executive Overview tab.
"""

from __future__ import annotations

import base64
import email.utils
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger("mirchi.engine")

def _default_data_home() -> Path:
    env_home = os.environ.get("MIRCHI_HOME")
    if env_home:
        return Path(env_home)
    return Path.home() / ".mirchi"

MIRCHI_HOME = _default_data_home()
KEYCHAIN_SERVICE_SLACK = "app.mirchi.slack-token"
KEYCHAIN_SERVICE_SLACK_RND = "app.mirchi.slack-rnd-token"
KEYCHAIN_SERVICE_LLM = "app.mirchi.llm-key"

SCAN_INTERVAL_SECONDS = int(os.environ.get("MIRCHI_INTERVAL_S") or (3 * 3600))  # 3 hours default!
DEFAULT_LOOKBACK_DAYS = 14
MAX_ACTIVE_CHANNELS_PER_SWEEP = 140
MAX_MPIMS_PER_SWEEP = 35
MAX_DMS_PER_SWEEP = 65
MAX_EMAIL_THREADS_PER_SWEEP = 40
CHANNEL_HISTORY_LIMIT = 80
DM_CROSS_STREAM_REPLY_WINDOW_SECONDS = 8 * 3600  # 8 hours: check main-stream DM replies even if ask was threaded!

STATE_UNRESOLVED = "UNRESOLVED_DIRECT"     # Primary Ask (Question / Asked to Notify / Confirm / Unblock)
STATE_WAITING_TEAM = "WAITING_ON_TEAM"     # Secondary CC/FYI OR With Team DRI
STATE_NEEDS_ACK = "DELEGATED_NEEDS_ACK"    # Answered by Team/Peer — Ready for +1 ACK
STATE_CLOSED = "CLOSED"

ALL_STATES: tuple[str, ...] = (
    STATE_UNRESOLVED,
    STATE_WAITING_TEAM,
    STATE_NEEDS_ACK,
    STATE_CLOSED,
)

STATE_LABELS: dict[str, str] = {
    STATE_UNRESOLVED: "Primary Ask · Needs Reply",
    STATE_WAITING_TEAM: "Secondary · CC/FYI & Team DRI",
    STATE_NEEDS_ACK: "Answered · Ready for +1 ACK",
    STATE_CLOSED: "Closed",
}

PERSONA_LEADERSHIP = "leadership"
PERSONA_PEER = "peer"
PERSONA_ENGINEER = "engineer"

DEFAULT_PRIORITY_KEYWORDS: tuple[str, ...] = (
    "qa", "release", "hotfix", "incident", "escalation", "ops", "prod", "sev", "urgent",
)

# Primary Ask: Question OR asked to notify, inform, let us know, share, send, review, assign, confirm, approve, sign off, unblock
_PRIMARY_ASK_RE = re.compile(
    r"(\?|"
    r"\b(?:can you|could you|would you|please|pls|plz|notify|let\s+(?:us|me)\s+know|keep\s+(?:us|me)\s+posted|"
    r"share|send|provide|upload|review|check|look\s+at|follow\s+up|prioritize|"
    r"confirm|clarify|thoughts|eta|status|update|assist|assign|ping\s+when|alert\s+when|"
    r"approve|approval|sign[- ]?off|blocked|blocker|urgent|asap|need\s+your|need\s+urgent|wdyt|any\s+idea|who\s+owns|"
    r"can\s+qa|can\s+someone|should\s+we|is\s+this\s+expected|take\s+a\s+look|help\s+with|action\s+required)\b)",
    re.IGNORECASE,
)

_DELIVERABLE_REQUEST_RE = re.compile(
    r"\b(?:can\s+you|could\s+you|would\s+you|please|pls|plz|need\s+you\s+to)?\s*"
    r"(?:share|send|provide|upload|attach|post|generate|prepare|draft|fill|submit|deliver|create)\b",
    re.IGNORECASE,
)

_LEADERSHIP_TITLE_RE = re.compile(
    r"\b(vp|vice\s+president|svp|evp|chief|cto|ciso|ceo|director|sr\.?\s*dir|dir,\s*|"
    r"head\s+of|fellow|distinguished|gm\b|general\s+manager|"
    r"sr\.?\s*mgr|sr\.?\s*manager|senior\s+manager|engineering\s+manager|manager,\s*|"
    r"product\s+manager|product\s+management|sr\.?\s*pm|director\s+of\s+pm|group\s+pm|principal\s+pm|tpm|program\s+manager)\b",
    re.IGNORECASE,
)

_PEER_TITLE_RE = re.compile(
    r"\b(principal|architect|sr\.?\s*staff|senior\s+staff|staff\s+technical\s+marketing|lead)\b",
    re.IGNORECASE,
)

_HIGH_URGENCY_RE = re.compile(
    r"(\b[A-Z]{2,8}-\d{2,7}\b|\bp0\b|\bp1\b|\bsev[- ]?[012]\b|"
    r"\bblocker\b|\bproduction\b|\bprod\b|\bcustomer\b|\bescalat\w*\b|\bhotfix\w*\b|\bhf\d*\b|"
    r"\brollback\b|\boutage\b|\brelease\b|\bsign[- ]?off\b|\bgo\s*/\s*no[- ]?go\b|\burgent\b|\basap\b)",
    re.IGNORECASE,
)

_ARTIFACT_RE = re.compile(
    r"(https?://[^\s>]+|\b[A-Z]{2,8}-\d{2,7}\b|!\d{2,6}\b|#\d{2,6}\b|\bcommit\s+[0-9a-f]{7,40}\b)",
    re.IGNORECASE,
)

_INVESTIGATING_RE = re.compile(
    r"\b(checking|looking into|investigating|will check|on it|taking a look|"
    r"reproducing|let me check|let us check|working on it|following up|syncing with)\b",
    re.IGNORECASE,
)

_RESOLUTION_RE = re.compile(
    r"\b(fixed|resolved|merged|deployed|verified|confirmed|root cause|expected behavior|"
    r"working as designed|fad\b|not a bug|workaround|pushed|cherry[- ]?picked|"
    r"completed|done|green|passed|passing|closed|approved|here is the|issue was)\b",
    re.IGNORECASE,
)

_PURE_GREETING_OR_NAME_RE = re.compile(
    r"^\s*(?:(?:hi|hey|hello|gm|good\s+morning|good\s+afternoon|good\s+evening|yo)\b[\s,!.:;-]*)?"
    r"(?:<@[A-Z0-9_]+>|@?[a-z][a-z0-9_.-]{1,22})(?:\s+(?:and|&)\s+(?:<@[A-Z0-9_]+>|@?[a-z][a-z0-9_.-]{1,22}))?[\s,!.:;-]*$",
    re.IGNORECASE,
)

_COURTESY_CLOSER_RE = re.compile(
    r"^\s*(?:thanks|thank\s+you|thx|ty|got\s+it|sounds\s+good|sg\b|ack\b|acknowledged|noted|awesome|great|perfect|cool|ok|okay|lgtm|\+1|👍|🙏|✅)"
    r"[\s,!.:;-]*(?:<@[A-Z0-9_]+>|@?\w+)*[\s,!.:;-]*$",
    re.IGNORECASE,
)

# Slack emoji reaction names (strip `:skin-tone-N:` before matching) that explicitly mean
# "I completed / approved / signed off / resolved this" — closes ANY ask (even from Leads/Peers or with `?`).
_COMPLETION_REACTION_RE = re.compile(
    r"^(?:white_check_mark|heavy_check_mark|ballot_box_with_check|check(?:mark)?|green[-_]?check\w*|"
    r"done|completed|approved?|lgtm|merged|shipit|yes|resolved|fixed)(?:::skin-tone-\d+)?$",
    re.IGNORECASE,
)

# Soft acknowledgment reactions (`👍`, `🙏`, `👌`, `🫡`) — sufficient when there is NO open `?` question
# and NO concrete deliverable ("share/send/upload the slide/doc") still owed.
_ACK_REACTION_RE = re.compile(
    r"^(?:\+1|thumbsup|thumbs_up|ok_hand|ok|ack|acknowledged|noted|pray|raised_hands|"
    r"saluting_face|100|heart|thank\w*|ty)(?:::skin-tone-\d+)?$",
    re.IGNORECASE,
)

_CC_FYI_RE = re.compile(
    r"(?:^|\s|\()(?:cc|fyi|for\s+visibility|for\s+awareness|looping\s+in)\s*[:/-]?\s*<@",
    re.IGNORECASE,
)
_PEER_MR_REVIEW_RE = re.compile(r"\b(?:hi|hello|hey)\s+team\b.*\b(?:review|approve|apporve)\s+(?:mr|pr)\b", re.IGNORECASE)
_AUTOMATED_EMAIL_RE = re.compile(
    r"(noreply|no-reply|notifications@|donotreply|mailer-daemon|calendar-notification|workday|concur|jira@|confluence@|gitlab@)",
    re.IGNORECASE,
)

# Service/IT/Broadcast/Digest emails that are NOT personal direct asks (never RED unless active back-and-forth thread!)
_BROADCAST_OR_SERVICE_SENDER_RE = re.compile(
    r"(itcommunication|it-?comm|product-security|partnerportal|service-?now\.com|signon@|"
    r"patents@|usbenefits|benefits@|sentinel@|tremendous\.com|bonusly|okta|jamf|corp-?comm|"
    r"all-?hands|newsletter|events@|training@|learning@|compliance@|hr@|people-?team)",
    re.IGNORECASE,
)
_BROADCAST_SALUTATION_OR_SUBJECT_RE = re.compile(
    r"(\b(?:hi|dear|hello)\s+(?:team|all|everyone|customer|customers|partner|partners|inventors|managers|leads|colleagues|palo\s+alto)\b|"
    r"\b(?:weekly\s+(?:admin\s+)?digest|weekly\s+program\s+review|program\s+status\s*:|it\s+emergency\s+notification|"
    r"idf\s+update\s*:|has\s+been\s+submitted\s+for\s+review|recording\s*:\s*here\s+passcode|audit\s+schedule\s+notification|"
    r"introducing\s+\w+|short-term\s+disability|gift\s+card\s+has\s+arrived)\b)",
    re.IGNORECASE,
)
_TICKET_EXTRACT_RE = re.compile(r"\b([A-Z]{2,8}-\d{2,7})\b")
_PT_ZONE = ZoneInfo("America/Los_Angeles")

# ── Passive Commitment & Soft-Promise Radar (Zero-Bot-Noise DM / Email Capture) ──
_COMMIT_ACTION_RE = re.compile(
    r"\b(?:"
    r"i(?:'ll|\s+will)\s+(?:send|share|post|check|look\s+into|follow\s+up|schedule|update|get\s+back|draft|review|file|open|ping|sync|generate)|"
    r"let\s+me\s+(?:schedule|check|send|share|follow\s+up|get\s+back|take\s+a\s+look|add\s+this|sync|generate)|"
    r"let(?:'s|\s+us)\s+(?:add\s+(?:this\s+|it\s+)?to\s+the\s+list|plan\s+for\s+this|schedule\s+(?:a|this)|circle\s+back|revisit\s+this)|"
    r"will\s+(?:send|share|follow\s+up|schedule|get\s+back\s+to\s+you)\b|"
    r"(?:generating|preparing|drafting|putting\s+together|pulling\s+together|working\s+on|sending|sharing)\s+(?:it|this|the\s+\w+)\s+now\b"
    r")",
    re.IGNORECASE,
)
_COMMIT_ASK_FOLLOWUP_RE = re.compile(
    r"\b(?:can\s+you\s+(?:please\s+)?follow\s+up|could\s+you\s+(?:please\s+)?follow\s+up|please\s+follow\s+up|"
    r"add\s+(?:this\s+|it\s+)?to\s+(?:the\s+|our\s+)?(?:list|backlog|tracker))\b",
    re.IGNORECASE,
)
_COMMIT_EARLY_NEXT_MONTH_RE = re.compile(
    r"\b(?:early\s+next\s+month|beginning\s+of\s+next\s+month|start\s+of\s+next\s+month|first\s+week\s+of\s+next\s+month|next\s+month)\b",
    re.IGNORECASE,
)
_COMMIT_EARLY_NEXT_WEEK_RE = re.compile(
    r"\b(?:early\s+next\s+week|start\s+of\s+next\s+week|next\s+monday|monday\s+morning|next\s+week)\b",
    re.IGNORECASE,
)
_COMMIT_END_OF_WEEK_RE = re.compile(
    r"\b(?:end\s+of\s+(?:the\s+)?week|\beow\b|by\s+friday|this\s+friday)\b",
    re.IGNORECASE,
)
_COMMIT_TOMORROW_RE = re.compile(
    r"\b(?:tomorrow|tmrw|first\s+thing\s+tomorrow)\b",
    re.IGNORECASE,
)
_COMMIT_SCHEDULE_PLAN_RE = re.compile(
    r"\b(?:let\s+me\s+schedule|i(?:'ll|\s+will)\s+schedule|let(?:'s|\s+us)\s+add\s+(?:this\s+|it\s+)?to\s+the\s+list|"
    r"let(?:'s|\s+us)\s+plan\s+for\s+this|add\s+(?:this\s+|it\s+)?to\s+(?:the\s+|our\s+)?(?:list|backlog|tracker))\b",
    re.IGNORECASE,
)
_COMMIT_SHORTLY_SOON_RE = re.compile(
    r"\b(?:shortly|soon|in\s+a\s+bit|later\s+today|\beod\b|by\s+end\s+of\s+day)\b",
    re.IGNORECASE,
)


def _next_business_date(d_val: Any, days_ahead: int = 1) -> Any:
    cur = d_val
    rem = max(1, int(days_ahead))
    while rem > 0:
        cur = cur + timedelta(days=1)
        if cur.weekday() < 5:
            rem -= 1
    return cur


def extract_commitment_signal(
    text: str,
    *,
    by_owner: bool = False,
    now_ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Detect soft follow-up promises (`I'll send`, `let me schedule it`, `let's add to the list`, `early next week/month`)
    and compute a PT business-aware due timestamp + countdown minutes for 1-click Smriti pinning."""
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return None
    has_commit = bool(_COMMIT_ACTION_RE.search(raw))
    has_ask = bool(_COMMIT_ASK_FOLLOWUP_RE.search(raw))
    if not (has_commit or has_ask):
        return None

    base_ts = float(now_ts if now_ts is not None else time.time())
    dt_pt = datetime.fromtimestamp(base_ts, tz=_PT_ZONE)

    if (m := _COMMIT_EARLY_NEXT_MONTH_RE.search(raw)) is not None:
        yr, mo = (dt_pt.year + 1, 1) if dt_pt.month == 12 else (dt_pt.year, dt_pt.month + 1)
        first = datetime(yr, mo, 1, 9, 30, tzinfo=_PT_ZONE)
        days_to_mon = (0 - first.weekday()) % 7
        target = first + timedelta(days=days_to_mon)
        preset, phrase = "next_month_mon_930", m.group(0)
    elif (m := _COMMIT_EARLY_NEXT_WEEK_RE.search(raw)) is not None:
        days_ahead = (7 - dt_pt.weekday()) % 7 or 7
        nm = dt_pt.date() + timedelta(days=days_ahead)
        target = datetime(nm.year, nm.month, nm.day, 9, 30, tzinfo=_PT_ZONE)
        preset, phrase = "next_mon_930", m.group(0)
    elif (m := _COMMIT_END_OF_WEEK_RE.search(raw)) is not None:
        days_to_fri = (4 - dt_pt.weekday()) % 7
        if days_to_fri == 0 and (dt_pt.hour, dt_pt.minute) >= (11, 0):
            days_to_fri = 7
        fri = dt_pt.date() + timedelta(days=days_to_fri)
        target = datetime(fri.year, fri.month, fri.day, 10, 0, tzinfo=_PT_ZONE)
        preset, phrase = "eow_fri_10", m.group(0)
    elif (m := _COMMIT_TOMORROW_RE.search(raw)) is not None:
        nb = _next_business_date(dt_pt.date(), 1)
        target = datetime(nb.year, nb.month, nb.day, 9, 30, tzinfo=_PT_ZONE)
        preset, phrase = "tomorrow_930", m.group(0)
    elif (m := _COMMIT_SCHEDULE_PLAN_RE.search(raw)) is not None:
        nb2 = _next_business_date(dt_pt.date(), 2)
        target = datetime(nb2.year, nb2.month, nb2.day, 9, 30, tzinfo=_PT_ZONE)
        preset, phrase = "2bd_930", m.group(0)
    elif (m := _COMMIT_SHORTLY_SOON_RE.search(raw)) is not None or has_commit:
        phrase = m.group(0) if m is not None else "shortly"
        if dt_pt.weekday() < 5 and (7, 30) <= (dt_pt.hour, dt_pt.minute) <= (14, 30):
            target = dt_pt + timedelta(hours=4)
        else:
            nb = _next_business_date(dt_pt.date(), 1)
            target = datetime(nb.year, nb.month, nb.day, 9, 30, tzinfo=_PT_ZONE)
        preset = "4h"
    else:
        nb = _next_business_date(dt_pt.date(), 1)
        target = datetime(nb.year, nb.month, nb.day, 9, 30, tzinfo=_PT_ZONE)
        preset, phrase = "tomorrow_930", "follow up"

    due_ts = round(target.timestamp(), 1)
    countdown_min = max(15, int(round((due_ts - base_ts) / 60.0)))
    kind = "owed_by_me" if (by_owner and has_commit) else ("owed_to_me" if has_commit else "followup_ask")
    return {
        "commitment_kind": kind,
        "commitment_due_ts": due_ts,
        "commitment_due_label": target.strftime("%a %b %-d, %-I:%M %p PT"),
        "commitment_preset": preset,
        "commitment_phrase": phrase.strip()[:60],
        "commitment_excerpt": (raw[:197] + "…") if len(raw) > 200 else raw,
        "countdown_minutes": countdown_min,
    }

COUNCIL_COLOR_RED = "RED"
COUNCIL_COLOR_YELLOW = "YELLOW"
COUNCIL_COLOR_GREEN = "GREEN"
COUNCIL_COLOR_BLUE = "BLUE"

_db_lock = threading.Lock()
_scan_lock = threading.Lock()
_user_profile_mem: dict[str, dict[str, Any]] = {}
_scan_state: dict[str, Any] = {
    "running": False,
    "phase": "idle",
    "phase_label": "Idle",
    "progress_pct": 0,
    "last_started_at": None,
    "last_completed_at": None,
    "last_duration_ms": None,
    "last_error": None,
    "last_trigger": None,
    "next_scheduled_at": None,
    "channels_checked": 0,
    "threads_evaluated": 0,
    "emails_evaluated": 0,
    "gmail_connected": False,
}


# ── SSL & Keychain Helpers ────────────────────────────────────────────────────

def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    for ca in ("/opt/homebrew/etc/ca-certificates/cert.pem", os.environ.get("SSL_CERT_FILE", ""), os.environ.get("REQUESTS_CA_BUNDLE", "")):
        if ca and os.path.isfile(ca):
            try:
                ctx.load_verify_locations(cafile=ca)
            except Exception:
                pass
    return ctx


def _ensure_home() -> Path:
    base = _default_data_home()
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


def _account_name() -> str:
    return os.environ.get("USER") or "mirchi-local"


def keychain_set(service: str, secret_value: str) -> bool:
    val = (secret_value or "").strip()
    if not val or sys.platform != "darwin":
        return False
    res = subprocess.run(
        ["/usr/bin/security", "add-generic-password", "-a", _account_name(), "-s", service, "-w", val, "-U"],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def keychain_get(service: str) -> str:
    if service == KEYCHAIN_SERVICE_SLACK:
        env_override = os.environ.get("MIRCHI_TEST_SLACK_TOKEN")
    elif service == KEYCHAIN_SERVICE_SLACK_RND:
        env_override = os.environ.get("MIRCHI_TEST_SLACK_RND_TOKEN")
    else:
        env_override = os.environ.get("MIRCHI_TEST_LLM_KEY")
    if env_override is not None:
        return env_override.strip()
    if sys.platform != "darwin":
        return ""
    res = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-a", _account_name(), "-s", service, "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return ""


def keychain_delete(service: str) -> bool:
    if sys.platform != "darwin":
        return False
    res = subprocess.run(
        ["/usr/bin/security", "delete-generic-password", "-a", _account_name(), "-s", service],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def discover_local_slack_tokens(home_dir: Optional[Path] = None) -> dict[str, str]:
    """Scan standard local CLI/MCP config locations on the user's Mac for existing `xoxp-...` user tokens.

    Returns a dictionary that NEVER exposes secret values to callers unless explicitly imported internally:
      `{"primary": "xoxp-...", "primary_source": "...", "rnd": "xoxp-...", "rnd_source": "..."}`
    """
    base_home = home_dir or Path.home()
    found_primary = ""
    primary_source = ""
    found_rnd = ""
    rnd_source = ""

    # 1. Process environment variables
    for k in ("SLACK_GLOBAL_TOKEN", "SLACK_USER_TOKEN", "SLACK_TOKEN"):
        v = (os.environ.get(k) or "").strip().strip('"').strip("'")
        if v.startswith("xoxp-"):
            found_primary = v
            primary_source = f"env:{k}"
            break
    rnd_env = (os.environ.get("SLACK_RND_TOKEN") or "").strip().strip('"').strip("'")
    if rnd_env.startswith("xoxp-"):
        found_rnd = rnd_env
        rnd_source = "env:SLACK_RND_TOKEN"

    # 2. Local shell/MCP env files (`~/.mcp/slack-credentials.env`, `~/.credentials/dlp-platform.env`, `~/.zshenv`, `~/.zshrc`)
    env_candidates = [
        (base_home / ".mcp" / "slack-credentials.env", "~/.mcp/slack-credentials.env"),
        (base_home / ".credentials" / "dlp-platform.env", "~/.credentials/dlp-platform.env"),
        (base_home / ".zshenv", "~/.zshenv"),
        (base_home / ".zshrc", "~/.zshrc"),
    ]
    kv_re = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$")
    for p, label in env_candidates:
        if found_primary and found_rnd:
            break
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                m = kv_re.match(s)
                if not m:
                    continue
                var_name = m.group(1)
                raw_val = m.group(2).strip()
                if raw_val and raw_val[0] in ('"', "'") and raw_val[-1] == raw_val[0]:
                    raw_val = raw_val[1:-1].strip()
                else:
                    raw_val = raw_val.split("#", 1)[0].strip()
                if not raw_val.startswith("xoxp-"):
                    continue
                if var_name == "SLACK_RND_TOKEN" and not found_rnd:
                    found_rnd = raw_val
                    rnd_source = f"{label} ({var_name})"
                elif var_name in ("SLACK_GLOBAL_TOKEN", "SLACK_USER_TOKEN", "SLACK_TOKEN") and not found_primary:
                    found_primary = raw_val
                    primary_source = f"{label} ({var_name})"
        except OSError:
            continue

    # 3. Claude Code / Cursor MCP config JSONs (`~/.claude.json`, `~/.cursor/mcp.json`)
    json_candidates = [
        (base_home / ".claude.json", "~/.claude.json"),
        (base_home / ".cursor" / "mcp.json", "~/.cursor/mcp.json"),
    ]
    for jp, jlabel in json_candidates:
        if found_primary:
            break
        if not jp.is_file():
            continue
        try:
            data = json.loads(jp.read_text(encoding="utf-8", errors="ignore"))
            servers = data.get("mcpServers") if isinstance(data, dict) else {}
            if isinstance(servers, dict):
                for srv_name, srv_cfg in servers.items():
                    env_map = (srv_cfg or {}).get("env") if isinstance(srv_cfg, dict) else {}
                    if not isinstance(env_map, dict):
                        continue
                    for ek, ev in env_map.items():
                        sv = str(ev or "").strip()
                        if sv.startswith("xoxp-") and not found_primary:
                            found_primary = sv
                            primary_source = f"{jlabel} (mcpServers.{srv_name}.{ek})"
                            break
        except (OSError, ValueError):
            continue

    return {
        "primary": found_primary,
        "primary_source": primary_source,
        "rnd": found_rnd,
        "rnd_source": rnd_source,
    }


# ── User Configuration (`~/.mirchi/config.json`) ──────────────────────────────

_SLACK_CHAN_WRAP_RE = re.compile(r"^<#([A-Z0-9]+)\|([^>]+)>$", re.IGNORECASE)


def parse_monitored_channels(raw_input: Any) -> list[str]:
    """Normalize monitored channel config into `["ALL"]` (wherever pinged/tagged across workspace)
    or a deduplicated list of `#channel-name` tokens (`["#core-qa", "#release-war-room"]`)."""
    if raw_input is None:
        return ["ALL"]
    if isinstance(raw_input, list):
        chunks: list[str] = []
        for item in raw_input:
            chunks.extend(re.split(r"[,;\n\r]+", str(item or "")))
    else:
        chunks = re.split(r"[,;\n\r]+", str(raw_input or ""))

    out: list[str] = []
    seen: set[str] = set()
    for ch in chunks:
        s = ch.strip()
        if not s:
            continue
        m_wrap = _SLACK_CHAN_WRAP_RE.match(s)
        if m_wrap:
            s = f"#{m_wrap.group(2).strip()}"
        lo = s.lower().lstrip("#").strip()
        if lo in ("all", "*"):
            return ["ALL"]
        if not lo:
            continue
        norm = f"#{lo}"
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out if out else ["ALL"]


def parse_watchlist_channels(raw_input: Any) -> list[dict[str, str]]:
    """Normalize high-prio watchlist channel entries into `[{'id': 'C...', 'name': '...', 'workspace': 'global'|'rnd'}]`."""
    if not raw_input:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    items = raw_input if isinstance(raw_input, list) else re.split(r"[,;\n\r]+", str(raw_input or ""))
    for it in items:
        if isinstance(it, dict):
            cid = str(it.get("id") or "").strip().upper()
            nm = str(it.get("name") or "").strip().lstrip("#").lower()
            ws = "rnd" if str(it.get("workspace") or "").strip().lower() == "rnd" else "global"
        else:
            s = str(it or "").strip()
            if not s:
                continue
            ws = "global"
            if ":" in s:
                pfx, rest = s.split(":", 1)
                if pfx.strip().lower() in ("rnd", "global"):
                    ws = pfx.strip().lower()
                    s = rest.strip()
            if re.match(r"^[CG][A-Z0-9]{6,14}$", s, re.IGNORECASE):
                cid, nm = s.upper(), ""
            else:
                cid, nm = "", s.lstrip("#").lower()
        key = cid or f"{ws}:#{nm}"
        if not (cid or nm) or key in seen:
            continue
        seen.add(key)
        out.append({"id": cid, "name": nm, "workspace": ws})
    return out


_AMBIENT_FIRE_RE = re.compile(
    r"(\bp0\b|\bp1\b|\bsev[- ]?[012]\b|\boutage\b|\bcustomer\s+escalat\w*\b|\bescalat\w*\b|"
    r"\bprod(?:uction)?\s+(?:down|fail\w*|broken|issue|regression|incident)\b|"
    r"\b(?:pipeline|smoke|runner)\b.{0,50}\b(?:fail\w*|timeout|broken|blocked|cap\s+at|unreachable)\b|"
    r"\b(?:fail\w*|broken|unreachable|blocked|rollback|hotfix)\b.{0,50}\b(?:prod\w*|stg\d*|ap[-_]stg\d*|release|sign[- ]?off|portal|tenant)\b|"
    r"\bawaiting\s+(?:review|approval)\b|\bapproval\s+is\s+needed\b|\bunanswered\b|\bblocker\b)",
    re.IGNORECASE,
)


def config_path() -> Path:
    return _ensure_home() / "config.json"


def load_user_config() -> dict[str, Any]:
    p = config_path()
    default_cfg: dict[str, Any] = {
        "owner_slack_uid": "",
        "owner_name": "",
        "owner_handle": "",
        "owner_email": "",
        "workspace_url": "https://slack.com",
        "rnd_workspace_url": "https://acme-rnd.slack.com",
        "jira_base_url": "",
        "team_handles": [],
        "leadership_handles": [],
        "peer_handles": [],
        "ignored_people_handles": [],
        "org_discovery_depth": 1,
        "leads_and_peers_only": False,
        "monitored_channels": ["ALL"],
        "high_prio_watchlist": [],
        "ambient_watchlist_fires": True,
        "team_group_keywords": [],
        "priority_channel_keywords": list(DEFAULT_PRIORITY_KEYWORDS),
        "litellm_base": "",
        "litellm_model": "claude-sonnet-4-6",
        "scan_interval_hours": 3,  # Upgraded to 3 hours per Rithvik!
        "desktop_notifications": True,
        "app_mode": "mirchi_only",     # 'mirchi_only' (compact default) | 'mirchi_smriti' | 'smriti_only'
        "workspace_view": "radar",     # 'radar' | 'split' | 'smriti'
        # Weekday Schedule + Auto-Peek + Thermal Ball Settings
        "auto_popup_enabled": True,
        "auto_popup_interval_minutes": 60,   # Auto-peek every 60m during active weekday windows (shrinks when REDs stack up)
        "active_windows": "10:00-16:00,19:00-22:00",  # Mon–Fri active windows (off-hours stay calm & quiet)
        "weekdays_only": True,
        "defer_on_zoom_or_mic": True,        # Zero-permission CoreAudio mic + Zoom call guard
        "auto_install_updates": False,       # Optional silent background updates (default False: show 1-click 'Update Available' badge)
    }
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                default_cfg.update(loaded)
        except Exception:
            pass
    return default_cfg


def save_user_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_user_config()
    for k, v in updates.items():
        if k in cfg:
            cfg[k] = v
    # Keep active lists clean: any handle in `ignored_people_handles` is stripped from active buckets
    ignored_norm = {str(x).strip().lower().lstrip("@") for x in (cfg.get("ignored_people_handles") or []) if str(x).strip()}
    if ignored_norm:
        for list_key in ("team_handles", "leadership_handles", "peer_handles"):
            if isinstance(cfg.get(list_key), list):
                cfg[list_key] = [h for h in cfg[list_key] if str(h).strip().lower().lstrip("@") not in ignored_norm]
    # Normalize `monitored_channels`, `high_prio_watchlist`, and strip accidental `"all"` / `"*"` from `team_group_keywords`
    cfg["monitored_channels"] = parse_monitored_channels(cfg.get("monitored_channels"))
    cfg["high_prio_watchlist"] = parse_watchlist_channels(cfg.get("high_prio_watchlist"))
    if isinstance(cfg.get("team_group_keywords"), list):
        cleaned_kw: list[str] = []
        for kw in cfg["team_group_keywords"]:
            ks = str(kw or "").strip()
            if not ks:
                continue
            if ks.lower() in ("all", "*"):
                cfg["monitored_channels"] = ["ALL"]
                continue
            cleaned_kw.append(ks)
        cfg["team_group_keywords"] = cleaned_kw
    p = config_path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(p)
    _user_profile_mem.clear()
    return cfg


# ── Zero-Prompt Software Updater (`git fetch` + Fast-Forward + Recompile) ──────

_update_lock = threading.Lock()
_update_state: dict[str, Any] = {
    "checked_epoch": 0.0,
    "checked_at": None,
    "updating": False,
    "update_available": False,
    "behind_count": 0,
    "ahead_count": 0,
    "local_sha": "",
    "remote_sha": "",
    "branch": "main",
    "remote_url": "",
    "latest_subject": "",
    "changelog": [],
    "last_updated_at": None,
    "error": None,
}
UPDATE_CHECK_TTL_SECONDS = 1800.0  # 30 minutes


def _git_noninteractive_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["SSH_BATCHMODE"] = "yes"
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8"
    return env


def _run_git(repo: Path, args: list[str], timeout_sec: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=_git_noninteractive_env(),
        stdin=subprocess.DEVNULL,
        check=False,
    )


def get_cached_update_status(repo_dir: Optional[Path] = None) -> dict[str, Any]:
    repo = (repo_dir or Path(__file__).resolve().parent).resolve()
    snap = dict(_update_state)
    if not snap.get("local_sha") and (repo / ".git").exists():
        r_head = _run_git(repo, ["rev-parse", "--short=7", "HEAD"], timeout_sec=3.0)
        if r_head.returncode == 0:
            snap["local_sha"] = r_head.stdout.strip()
            _update_state["local_sha"] = snap["local_sha"]
        r_rem = _run_git(repo, ["remote", "get-url", "origin"], timeout_sec=3.0)
        if r_rem.returncode == 0:
            snap["remote_url"] = r_rem.stdout.strip()
            _update_state["remote_url"] = snap["remote_url"]
    return snap


def check_for_software_update(
    *,
    force: bool = False,
    repo_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Check `origin` for newer commits non-interactively (zero prompts, 30m cache unless `force=True`)."""
    repo = (repo_dir or Path(__file__).resolve().parent).resolve()
    now = time.time()
    if not force and repo_dir is None and (now - float(_update_state.get("checked_epoch") or 0.0)) < UPDATE_CHECK_TTL_SECONDS:
        return get_cached_update_status(repo)

    if not (repo / ".git").exists():
        res_ng = {
            **get_cached_update_status(repo),
            "ok": False,
            "update_available": False,
            "error": "Not a git clone",
        }
        return res_ng

    r_branch = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"], timeout_sec=4.0)
    branch = (r_branch.stdout.strip() if r_branch.returncode == 0 else "") or "main"
    if branch == "HEAD":
        branch = "main"

    r_rem = _run_git(repo, ["remote", "get-url", "origin"], timeout_sec=4.0)
    remote_url = r_rem.stdout.strip() if r_rem.returncode == 0 else ""

    r_local = _run_git(repo, ["rev-parse", "--short=7", "HEAD"], timeout_sec=4.0)
    local_sha = r_local.stdout.strip() if r_local.returncode == 0 else ""

    if not remote_url:
        snap_no_rem = {
            "ok": False,
            "checked_epoch": now,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "updating": bool(_update_state.get("updating")),
            "update_available": False,
            "behind_count": 0,
            "ahead_count": 0,
            "local_sha": local_sha,
            "remote_sha": local_sha,
            "branch": branch,
            "remote_url": "",
            "latest_subject": "",
            "changelog": [],
            "last_updated_at": _update_state.get("last_updated_at"),
            "error": "No git origin remote configured",
        }
        if repo_dir is None:
            _update_state.update(snap_no_rem)
        return snap_no_rem

    r_fetch = _run_git(repo, ["fetch", "--quiet", "origin", branch], timeout_sec=18.0)
    if r_fetch.returncode != 0:
        err_msg = (r_fetch.stderr or r_fetch.stdout or "git fetch failed").strip().splitlines()[-1][:220]
        snap_err = {
            **get_cached_update_status(repo),
            "ok": False,
            "checked_epoch": now,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "local_sha": local_sha,
            "branch": branch,
            "remote_url": remote_url,
            "error": err_msg,
        }
        if repo_dir is None:
            _update_state.update(snap_err)
        return snap_err

    upstream_ref = f"origin/{branch}"
    r_rem_sha = _run_git(repo, ["rev-parse", "--short=7", upstream_ref], timeout_sec=4.0)
    remote_sha = r_rem_sha.stdout.strip() if r_rem_sha.returncode == 0 else local_sha

    r_counts = _run_git(repo, ["rev-list", "--left-right", "--count", f"HEAD...{upstream_ref}"], timeout_sec=4.0)
    ahead_n, behind_n = 0, 0
    if r_counts.returncode == 0:
        parts = r_counts.stdout.strip().split()
        if len(parts) >= 2:
            ahead_n = int(parts[0] or 0)
            behind_n = int(parts[1] or 0)

    changelog: list[str] = []
    latest_subject = ""
    if behind_n > 0:
        r_log = _run_git(repo, ["log", "--oneline", "-n", "6", f"HEAD..{upstream_ref}"], timeout_sec=4.0)
        if r_log.returncode == 0:
            changelog = [ln.strip() for ln in r_log.stdout.splitlines() if ln.strip()]
            if changelog:
                latest_subject = changelog[0]
    else:
        r_cur_sub = _run_git(repo, ["log", "-n", "1", "--format=%s", "HEAD"], timeout_sec=4.0)
        if r_cur_sub.returncode == 0:
            latest_subject = r_cur_sub.stdout.strip()

    snap_ok: dict[str, Any] = {
        "ok": True,
        "checked_epoch": now,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "updating": bool(_update_state.get("updating")),
        "update_available": behind_n > 0,
        "behind_count": behind_n,
        "ahead_count": ahead_n,
        "local_sha": local_sha,
        "remote_sha": remote_sha,
        "branch": branch,
        "remote_url": remote_url,
        "latest_subject": latest_subject,
        "changelog": changelog,
        "last_updated_at": _update_state.get("last_updated_at"),
        "error": None,
    }
    if repo_dir is None:
        _update_state.update(snap_ok)
    return snap_ok


def perform_software_update(
    *,
    repo_dir: Optional[Path] = None,
    skip_installer: bool = False,
) -> dict[str, Any]:
    """Pull latest commits from `origin` with zero prompts, preserve any dirty local files via `git stash`,
    recompile `MirchiBar.app`, and return the new commit summary so the server/bar can hot-reload."""
    repo = (repo_dir or Path(__file__).resolve().parent).resolve()
    if not _update_lock.acquire(blocking=False):
        return {"ok": False, "error": "An update is already in progress."}

    if repo_dir is None:
        _update_state["updating"] = True
        _update_state["error"] = None

    stashed = False
    try:
        status_before = check_for_software_update(force=True, repo_dir=repo)
        if not status_before.get("ok"):
            return {"ok": False, "error": status_before.get("error") or "Unable to reach git remote"}

        branch = str(status_before.get("branch") or "main")
        old_sha = str(status_before.get("local_sha") or "")
        behind_before = int(status_before.get("behind_count") or 0)

        # Stash any tracked modifications so fast-forward merge never fails or prompts
        r_dirty = _run_git(repo, ["status", "--porcelain", "--untracked-files=no"], timeout_sec=5.0)
        if r_dirty.returncode == 0 and r_dirty.stdout.strip():
            r_st = _run_git(repo, ["stash", "push", "-m", f"mirchi-auto-update-{int(time.time())}"], timeout_sec=10.0)
            if r_st.returncode == 0 and "No local changes" not in (r_st.stdout or ""):
                stashed = True

        r_pull = _run_git(repo, ["merge", "--ff-only", f"origin/{branch}"], timeout_sec=20.0)
        if r_pull.returncode != 0:
            err_p = (r_pull.stderr or r_pull.stdout or "Fast-forward merge failed").strip()[:260]
            if stashed:
                _run_git(repo, ["stash", "pop"], timeout_sec=10.0)
                stashed = False
            if repo_dir is None:
                _update_state["error"] = err_p
            return {"ok": False, "error": f"Git fast-forward blocked (diverged local commits): {err_p}"}

        if stashed:
            r_pop = _run_git(repo, ["stash", "pop"], timeout_sec=10.0)
            stashed = False
            if r_pop.returncode != 0:
                # Keep update clean and leave user's stash intact in `git stash list`
                _run_git(repo, ["checkout", "--", "."], timeout_sec=6.0)

        r_after = _run_git(repo, ["rev-parse", "--short=7", "HEAD"], timeout_sec=4.0)
        new_sha = r_after.stdout.strip() if r_after.returncode == 0 else old_sha

        installer_out = ""
        installer_script = repo / "install-mirchi-bar.sh"
        if not skip_installer and installer_script.exists():
            b_res = subprocess.run(
                ["/bin/bash", str(installer_script), "--build-only"],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=90.0,
                env=_git_noninteractive_env(),
                stdin=subprocess.DEVNULL,
                check=False,
            )
            if b_res.returncode != 0:
                err_b = (b_res.stderr or b_res.stdout or "Swift compile failed").strip()[-320:]
                if repo_dir is None:
                    _update_state["error"] = err_b
                return {"ok": False, "error": f"Updated git to {new_sha}, but MirchiBar build failed: {err_b}"}
            installer_out = (b_res.stdout or "").strip()[-240:]

        now_iso = datetime.now(timezone.utc).isoformat()
        after_snap = check_for_software_update(force=True, repo_dir=repo)
        if repo_dir is None:
            _update_state["last_updated_at"] = now_iso
            _update_state["updating"] = False

        return {
            "ok": True,
            "updated": old_sha != new_sha,
            "commits_pulled": behind_before,
            "old_sha": old_sha,
            "new_sha": new_sha,
            "branch": branch,
            "latest_subject": after_snap.get("latest_subject") or status_before.get("latest_subject") or "",
            "changelog": status_before.get("changelog") or [],
            "build_output": installer_out,
            "updated_at": now_iso,
        }
    except subprocess.TimeoutExpired:
        if stashed:
            _run_git(repo, ["stash", "pop"], timeout_sec=8.0)
        return {"ok": False, "error": "Software update timed out while contacting git remote or compiling."}
    finally:
        if repo_dir is None:
            _update_state["updating"] = False
        _update_lock.release()


# ── Disk-Backed Smriti (`स्मृति`) Action Scratchpad Store & Bridge ───────────

_smriti_lock = threading.Lock()


def smriti_state_path() -> Path:
    return _ensure_home() / "smriti_state.json"


def _fresh_smriti_state() -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    return {
        "activeTab": "main",
        "font": "menlo",
        "viewMode": "single",
        "tabs": {
            "main": {
                "label": "Action Scratchpad",
                "accent": "#dc2626",
                "tasks": [
                    {
                        "id": f"seed_{int(time.time()*1000)}_1",
                        "taskType": "text",
                        "text": "Welcome to Mirchi 🌶️ + Smriti — hit [S] or [☀ + Smriti] on any Slack/Email item to pin it to your scratchpad.",
                        "done": False,
                        "priority": 1,
                        "sortIndex": 0,
                        "createdAt": now_iso,
                        "timerMode": "none",
                        "timerDurationMs": 0,
                        "timerStartedAt": None,
                        "dueAt": None,
                        "timerRemainingAtDone": None,
                    }
                ],
            },
        },
        "tabOrder": ["main"],
    }


def _try_import_existing_smriti_state() -> Optional[dict[str, Any]]:
    """One-time zero-loss migration from standalone Smriti (`~/Library/WebKit/com.rithvik.smriti` or `~/smriti/smriti-seed.json`)."""
    user_home = Path.home()
    env_home = (os.environ.get("MIRCHI_HOME") or "").strip()
    if env_home and Path(env_home).resolve() != (user_home / ".mirchi").resolve():
        # Isolated unit test environment — skip reading host user's personal WebKit DB
        home_override = Path(env_home)
        local_seed = home_override / "smriti-seed.json"
        if local_seed.exists():
            try:
                parsed = json.loads(local_seed.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("tabs"), dict):
                    return parsed
            except Exception:
                pass
        return None
    # 1) Prefer live standalone SmritiBar WKWebView SQLite store (most up-to-date tasks)
    wk_root = user_home / "Library" / "WebKit" / "com.rithvik.smriti"
    if wk_root.exists():
        try:
            candidates = sorted(wk_root.rglob("localstorage.sqlite3"), key=lambda x: x.stat().st_mtime, reverse=True)
            for sq in candidates:
                with closing(sqlite3.connect(f"file:{sq}?mode=ro", uri=True, timeout=3.0)) as c:
                    for key_name in ("smriti_v2", "stickies_v2"):
                        row = c.execute("SELECT value FROM ItemTable WHERE key = ?", (key_name,)).fetchone()
                        if row and isinstance(row[0], (bytes, bytearray)):
                            raw_str = bytes(row[0]).decode("utf-16-le", errors="ignore").strip("\x00")
                            parsed = json.loads(raw_str)
                            if isinstance(parsed, dict) and isinstance(parsed.get("tabs"), dict) and parsed["tabs"]:
                                return parsed
        except Exception:
            pass

    # 2) Fallback to `~/smriti/smriti-seed.json`
    seed_file = user_home / "smriti" / "smriti-seed.json"
    if seed_file.exists():
        try:
            parsed = json.loads(seed_file.read_text(encoding="utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("tabs"), dict) and parsed["tabs"]:
                return parsed
        except Exception:
            pass
    return None


def _repair_mojibake(txt: str) -> str:
    if not txt or "â" not in txt:
        return txt
    try:
        return txt.encode("latin-1").decode("utf-8")
    except Exception:
        return (
            txt.replace("â\x86\x92", "→")
            .replace("â\x80\x94", "—")
            .replace("â\x80\x93", "–")
            .replace("â\x80\x99", "’")
        )


def _consolidate_to_single_smriti_list(raw_state: dict[str, Any]) -> dict[str, Any]:
    """Flatten multi-tab Smriti state into ONE clean scrollable Action List (zero data loss + UTF-8 mojibake cleanup)."""
    tabs = raw_state.get("tabs") if isinstance(raw_state, dict) else None
    if not isinstance(tabs, dict) or not tabs:
        return _fresh_smriti_state()
    if list(tabs.keys()) == ["main"] and isinstance(tabs.get("main"), dict):
        raw_state["activeTab"] = "main"
        raw_state["tabOrder"] = ["main"]
        for t_obj in (raw_state["tabs"]["main"].get("tasks") or []):
            if isinstance(t_obj, dict) and isinstance(t_obj.get("text"), str):
                t_obj["text"] = _repair_mojibake(t_obj["text"])
        return raw_state

    merged_tasks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    order = raw_state.get("tabOrder") if isinstance(raw_state.get("tabOrder"), list) else list(tabs.keys())
    for tk in list(order) + [k for k in tabs.keys() if k not in order]:
        tv = tabs.get(tk)
        if not isinstance(tv, dict):
            continue
        for t_obj in (tv.get("tasks") or []):
            if not isinstance(t_obj, dict):
                continue
            tid = str(t_obj.get("id") or f"sm_{len(merged_tasks)}_{int(time.time()*1000)}")
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            t_copy = dict(t_obj)
            t_copy["id"] = tid
            if isinstance(t_copy.get("text"), str):
                t_copy["text"] = _repair_mojibake(t_copy["text"])
            merged_tasks.append(t_copy)

    for idx, item in enumerate(merged_tasks):
        item["sortIndex"] = idx

    return {
        "activeTab": "main",
        "font": "menlo",
        "viewMode": "single",
        "tabs": {
            "main": {
                "label": "Action Scratchpad",
                "accent": "#ff6a00",
                "tasks": merged_tasks,
            }
        },
        "tabOrder": ["main"],
    }


def load_smriti_state() -> dict[str, Any]:
    with _smriti_lock:
        p = smriti_state_path()
        if p.exists():
            try:
                raw_txt = p.read_text(encoding="utf-8")
                d = json.loads(raw_txt)
                if isinstance(d, dict) and isinstance(d.get("tabs"), dict):
                    consolidated = _consolidate_to_single_smriti_list(d)
                    if list(d["tabs"].keys()) != ["main"] or "â" in raw_txt:
                        _write_smriti_state_unlocked(consolidated)
                    return consolidated
            except Exception:
                pass
        migrated = _try_import_existing_smriti_state()
        initial = _consolidate_to_single_smriti_list(migrated) if migrated is not None else _consolidate_to_single_smriti_list(_fresh_smriti_state())
        _write_smriti_state_unlocked(initial)
        return initial


def _write_smriti_state_unlocked(state_obj: dict[str, Any]) -> None:
    p = smriti_state_path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state_obj, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(p)


def save_smriti_state(state_obj: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(state_obj, dict) or not isinstance(state_obj.get("tabs"), dict):
        raise ValueError("Invalid Smriti state payload: missing tabs object")
    with _smriti_lock:
        _write_smriti_state_unlocked(state_obj)
        return state_obj


def smriti_summary_counts(state_obj: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    st = state_obj if state_obj is not None else load_smriti_state()
    tabs = st.get("tabs") or {}
    open_tasks = 0
    done_tasks = 0
    p1_open = 0
    pinned_keys: dict[str, dict[str, Any]] = {}
    for tk, tv in tabs.items():
        if not isinstance(tv, dict):
            continue
        tlabel = str(tv.get("label") or tk)
        for task in (tv.get("tasks") or []):
            if not isinstance(task, dict):
                continue
            is_done = bool(task.get("done"))
            if is_done:
                done_tasks += 1
            else:
                open_tasks += 1
                if int(task.get("priority") or 0) == 1:
                    p1_open += 1
            mref = task.get("mirchiRef")
            if isinstance(mref, dict) and mref.get("thread_key"):
                pinned_keys[str(mref["thread_key"])] = {
                    "task_id": str(task.get("id") or ""),
                    "tab_key": tk,
                    "tab_label": tlabel,
                    "done": is_done,
                }
    return {
        "open_tasks": open_tasks,
        "done_tasks": done_tasks,
        "p1_open": p1_open,
        "pinned_threads": pinned_keys,
    }


def pin_mirchi_item_to_smriti(
    *,
    thread_key: str,
    source: str,
    channel_or_subject: str,
    asker_name: str,
    summary_text: str,
    permalink: str,
    council_color: str = "RED",
    sender_persona: str = "engineer",
    target_tab: str = "",
    countdown_minutes: int = 0,
) -> dict[str, Any]:
    """Pin a Slack/Email request from Mirchi straight into Smriti (`स्मृति`) with idempotent dedupe."""
    with _smriti_lock:
        p = smriti_state_path()
        if p.exists():
            try:
                st = _consolidate_to_single_smriti_list(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                st = _fresh_smriti_state()
        else:
            migrated = _try_import_existing_smriti_state()
            st = _consolidate_to_single_smriti_list(migrated) if migrated is not None else _fresh_smriti_state()

        tabs = st.setdefault("tabs", {})
        order = st.setdefault("tabOrder", ["main"])

        # Deduplicate: if already pinned and open, return existing task!
        for tk, tv in tabs.items():
            for existing in (tv.get("tasks") or []):
                mref = existing.get("mirchiRef") if isinstance(existing, dict) else None
                if isinstance(mref, dict) and mref.get("thread_key") == thread_key:
                    if existing.get("done"):
                        existing["done"] = False
                        _write_smriti_state_unlocked(st)
                    return {
                        "status": "already_pinned",
                        "tab_key": tk,
                        "tab_label": tv.get("label", tk),
                        "task": existing,
                        "summary": smriti_summary_counts(st),
                    }

        # Pick destination tab (unified `"main"` Action Scratchpad by default)
        chosen_tab = target_tab if (target_tab and target_tab in tabs) else ""
        if not chosen_tab:
            if "main" in tabs:
                chosen_tab = "main"
            elif order and order[0] in tabs:
                chosen_tab = order[0]
            else:
                chosen_tab = "main"
                tabs["main"] = _fresh_smriti_state()["tabs"]["main"]
                tabs["main"]["tasks"] = []
                order[:] = ["main"]

        tab_obj = tabs[chosen_tab]
        tasks_list = tab_obj.setdefault("tasks", [])

        src_icon = "✉️" if source == "email" else "💬"
        lead_prefix = "◆ " if sender_persona == "leadership" else ""
        clean_summary = " ".join((summary_text or "").split())
        if len(clean_summary) > 150:
            clean_summary = clean_summary[:147] + "…"
        where_lbl = channel_or_subject if source == "email" else f"#{channel_or_subject.lstrip('#')}"
        task_text = f"{src_icon} {lead_prefix}{asker_name} ({where_lbl}): {clean_summary}" if clean_summary else f"{src_icon} {lead_prefix}{asker_name} ({where_lbl})"

        prio = 1 if (council_color == "RED" or sender_persona == "leadership") else (2 if council_color == "YELLOW" else 3)
        now_iso = datetime.now(timezone.utc).isoformat()
        timer_mode = "countdown" if countdown_minutes > 0 else "none"
        timer_ms = int(countdown_minutes * 60_000) if countdown_minutes > 0 else 0

        new_task = {
            "id": f"mir_{int(time.time()*1000)}_{os.urandom(2).hex()}",
            "taskType": "text",
            "text": task_text,
            "audioData": None,
            "audioDuration": 0,
            "imageData": None,
            "imageCaption": "",
            "done": False,
            "priority": prio,
            "sortIndex": 0,
            "createdAt": now_iso,
            "timerMode": timer_mode,
            "timerDurationMs": timer_ms,
            "timerStartedAt": now_iso if timer_mode == "countdown" else None,
            "dueAt": None,
            "timerRemainingAtDone": None,
            "mirchiRef": {
                "thread_key": thread_key,
                "source": source,
                "asker_name": asker_name,
                "where": where_lbl,
                "permalink": permalink,
                "council_color": council_color,
                "sender_persona": sender_persona,
            },
        }
        # Bump existing sortIndices so pinned item lands right at top of its priority tier
        for t_item in tasks_list:
            if isinstance(t_item, dict):
                t_item["sortIndex"] = int(t_item.get("sortIndex") or 0) + 1
        tasks_list.insert(0, new_task)
        st["activeTab"] = chosen_tab
        _write_smriti_state_unlocked(st)
        return {
            "status": "pinned",
            "tab_key": chosen_tab,
            "tab_label": tab_obj.get("label", chosen_tab),
            "task": new_task,
            "summary": smriti_summary_counts(st),
        }


# ── SQLite WAL Store (Slack + Email + 2-Agent Council Columns) ────────────────

def radar_db_path(override: Optional[Path] = None) -> Path:
    if override is not None:
        return override
    env_db = (os.environ.get("MIRCHI_DB_PATH") or "").strip()
    if env_db:
        return Path(env_db)
    return _ensure_home() / "radar.sqlite"


def _add_column_if_missing(conn: sqlite3.Connection, table: str, col: str, col_def: str) -> None:
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def ensure_radar_db(db_path: Optional[Path] = None) -> Path:
    target = radar_db_path(db_path)
    with _db_lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(target), timeout=10.0)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS radar_channel_watermarks (
                    channel_id     TEXT PRIMARY KEY,
                    channel_name   TEXT NOT NULL DEFAULT '',
                    channel_type   TEXT NOT NULL DEFAULT 'public',
                    updated_ms     INTEGER NOT NULL DEFAULT 0,
                    last_scanned_ts REAL NOT NULL DEFAULT 0,
                    last_latest_ts TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS radar_user_cache (
                    user_id        TEXT PRIMARY KEY,
                    username       TEXT NOT NULL DEFAULT '',
                    real_name      TEXT NOT NULL DEFAULT '',
                    email          TEXT NOT NULL DEFAULT '',
                    title          TEXT NOT NULL DEFAULT '',
                    fetched_at     REAL NOT NULL DEFAULT 0
                )
                """
            )
            _add_column_if_missing(conn, "radar_user_cache", "title", "TEXT NOT NULL DEFAULT ''")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS radar_threads (
                    thread_key            TEXT PRIMARY KEY,
                    source                TEXT NOT NULL DEFAULT 'slack',
                    channel_id            TEXT NOT NULL,
                    channel_name          TEXT NOT NULL,
                    channel_type          TEXT NOT NULL,
                    thread_ts             TEXT NOT NULL,
                    mention_ts            TEXT NOT NULL,
                    asker_id              TEXT NOT NULL DEFAULT '',
                    asker_name            TEXT NOT NULL DEFAULT '',
                    asker_title           TEXT NOT NULL DEFAULT '',
                    sender_persona        TEXT NOT NULL DEFAULT 'engineer',
                    ask_tier              TEXT NOT NULL DEFAULT 'primary_ask',
                    question_excerpt      TEXT NOT NULL DEFAULT '',
                    latest_reply_ts       TEXT NOT NULL DEFAULT '',
                    latest_responder_id   TEXT NOT NULL DEFAULT '',
                    latest_responder_name TEXT NOT NULL DEFAULT '',
                    latest_responder_team INTEGER NOT NULL DEFAULT 0,
                    latest_reply_excerpt  TEXT NOT NULL DEFAULT '',
                    reply_count           INTEGER NOT NULL DEFAULT 0,
                    participant_count     INTEGER NOT NULL DEFAULT 1,
                    owner_replied_after   INTEGER NOT NULL DEFAULT 0,
                    team_replied_after    INTEGER NOT NULL DEFAULT 0,
                    state                 TEXT NOT NULL,
                    urgency_score         INTEGER NOT NULL DEFAULT 50,
                    council_priority      TEXT NOT NULL DEFAULT 'MED',
                    council_bucket        TEXT NOT NULL DEFAULT 'immediate',
                    council_advocate      TEXT NOT NULL DEFAULT '',
                    council_skeptic       TEXT NOT NULL DEFAULT '',
                    council_consensus     TEXT NOT NULL DEFAULT '',
                    ai_summary            TEXT NOT NULL DEFAULT '',
                    ai_suggested_action   TEXT NOT NULL DEFAULT '',
                    analysis_source       TEXT NOT NULL DEFAULT 'council_2p',
                    content_hash          TEXT NOT NULL DEFAULT '',
                    ticket_refs_json      TEXT NOT NULL DEFAULT '[]',
                    permalink             TEXT NOT NULL DEFAULT '',
                    manually_closed       INTEGER NOT NULL DEFAULT 0,
                    ignored               INTEGER NOT NULL DEFAULT 0,
                    ack_reply_ts          TEXT NOT NULL DEFAULT '',
                    updated_at            REAL NOT NULL DEFAULT 0
                )
                """
            )
            for col, cdef in (
                ("source", "TEXT NOT NULL DEFAULT 'slack'"),
                ("asker_title", "TEXT NOT NULL DEFAULT ''"),
                ("sender_persona", "TEXT NOT NULL DEFAULT 'engineer'"),
                ("ask_tier", "TEXT NOT NULL DEFAULT 'primary_ask'"),
                ("council_priority", "TEXT NOT NULL DEFAULT 'MED'"),
                ("council_color", "TEXT NOT NULL DEFAULT 'YELLOW'"),
                ("council_bucket", "TEXT NOT NULL DEFAULT 'immediate'"),
                ("council_advocate", "TEXT NOT NULL DEFAULT ''"),
                ("council_skeptic", "TEXT NOT NULL DEFAULT ''"),
                ("council_consensus", "TEXT NOT NULL DEFAULT ''"),
                ("ignored", "INTEGER NOT NULL DEFAULT 0"),
                ("commitment_kind", "TEXT NOT NULL DEFAULT ''"),
                ("commitment_due_ts", "REAL NOT NULL DEFAULT 0"),
                ("commitment_due_label", "TEXT NOT NULL DEFAULT ''"),
                ("commitment_phrase", "TEXT NOT NULL DEFAULT ''"),
                ("commitment_excerpt", "TEXT NOT NULL DEFAULT ''"),
                ("workspace_key", "TEXT NOT NULL DEFAULT 'global'"),
            ):
                _add_column_if_missing(conn, "radar_threads", col, cdef)

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS radar_email_threads (
                    email_key             TEXT PRIMARY KEY,
                    thread_id             TEXT NOT NULL,
                    subject               TEXT NOT NULL DEFAULT '',
                    sender_name           TEXT NOT NULL DEFAULT '',
                    sender_email          TEXT NOT NULL DEFAULT '',
                    sender_persona        TEXT NOT NULL DEFAULT 'engineer',
                    recipient_role        TEXT NOT NULL DEFAULT 'to',
                    ask_tier              TEXT NOT NULL DEFAULT 'primary_ask',
                    snippet               TEXT NOT NULL DEFAULT '',
                    latest_responder      TEXT NOT NULL DEFAULT '',
                    latest_responder_team INTEGER NOT NULL DEFAULT 0,
                    message_count         INTEGER NOT NULL DEFAULT 1,
                    received_ts           REAL NOT NULL DEFAULT 0,
                    state                 TEXT NOT NULL,
                    urgency_score         INTEGER NOT NULL DEFAULT 50,
                    council_priority      TEXT NOT NULL DEFAULT 'MED',
                    council_color         TEXT NOT NULL DEFAULT 'YELLOW',
                    council_bucket        TEXT NOT NULL DEFAULT 'immediate',
                    council_advocate      TEXT NOT NULL DEFAULT '',
                    council_skeptic       TEXT NOT NULL DEFAULT '',
                    council_consensus     TEXT NOT NULL DEFAULT '',
                    ai_summary            TEXT NOT NULL DEFAULT '',
                    ai_suggested_action   TEXT NOT NULL DEFAULT '',
                    ticket_refs_json      TEXT NOT NULL DEFAULT '[]',
                    permalink             TEXT NOT NULL DEFAULT '',
                    manually_closed       INTEGER NOT NULL DEFAULT 0,
                    ignored               INTEGER NOT NULL DEFAULT 0,
                    updated_at            REAL NOT NULL DEFAULT 0
                )
                """
            )
            _add_column_if_missing(conn, "radar_email_threads", "council_color", "TEXT NOT NULL DEFAULT 'YELLOW'")
            _add_column_if_missing(conn, "radar_email_threads", "ignored", "INTEGER NOT NULL DEFAULT 0")
            for ecol, ecdef in (
                ("commitment_kind", "TEXT NOT NULL DEFAULT ''"),
                ("commitment_due_ts", "REAL NOT NULL DEFAULT 0"),
                ("commitment_due_label", "TEXT NOT NULL DEFAULT ''"),
                ("commitment_phrase", "TEXT NOT NULL DEFAULT ''"),
                ("commitment_excerpt", "TEXT NOT NULL DEFAULT ''"),
            ):
                _add_column_if_missing(conn, "radar_email_threads", ecol, ecdef)

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS radar_sweeps (
                    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at         TEXT NOT NULL,
                    completed_at       TEXT NOT NULL,
                    duration_ms        INTEGER NOT NULL,
                    trigger_source     TEXT NOT NULL,
                    channels_checked   INTEGER NOT NULL DEFAULT 0,
                    threads_evaluated  INTEGER NOT NULL DEFAULT 0,
                    emails_evaluated   INTEGER NOT NULL DEFAULT 0,
                    unresolved_count   INTEGER NOT NULL DEFAULT 0,
                    waiting_team_count INTEGER NOT NULL DEFAULT 0,
                    needs_ack_count    INTEGER NOT NULL DEFAULT 0,
                    closed_count       INTEGER NOT NULL DEFAULT 0,
                    llm_enriched       INTEGER NOT NULL DEFAULT 0,
                    llm_status         TEXT NOT NULL DEFAULT 'council_active'
                )
                """
            )
            _add_column_if_missing(conn, "radar_sweeps", "emails_evaluated", "INTEGER NOT NULL DEFAULT 0")
            conn.commit()
    return target


# ── Persona Detection + 2-Person AI Council Judge ─────────────────────────────

def infer_sender_persona(
    *,
    title: str = "",
    username: str = "",
    email_addr: str = "",
    real_name: str = "",
    user_id: str = "",
    leadership_handles: Optional[set[str]] = None,
    peer_handles: Optional[set[str]] = None,
    ignored_handles: Optional[set[str]] = None,
) -> str:
    """Classify sender as `'leadership'` (VP/Dir/EM/PM/TPM), `'peer'` (Principal/Architect/Sr Staff/explicit peer), or `'engineer'`."""
    lh = leadership_handles or set()
    ph = peer_handles or set()
    ig = ignored_handles or set()
    if ig and _is_in_handle_set(username, email_addr, real_name, ig, user_id=user_id):
        return PERSONA_ENGINEER
    if _is_in_handle_set(username, email_addr, real_name, lh, user_id=user_id):
        return PERSONA_LEADERSHIP
    if title and _LEADERSHIP_TITLE_RE.search(title):
        return PERSONA_LEADERSHIP
    if _is_in_handle_set(username, email_addr, real_name, ph, user_id=user_id):
        return PERSONA_PEER
    if title and _PEER_TITLE_RE.search(title):
        return PERSONA_PEER
    return PERSONA_ENGINEER


def run_two_person_council(
    *,
    source: str,
    state: str,
    ask_tier: str,
    sender_persona: str,
    sender_name: str,
    channel_or_subject: str,
    text_excerpt: str,
    urgency_score: int,
    age_hours: float,
    ticket_refs: list[str],
    team_replied: bool,
    is_broadcast: bool = False,
    is_back_and_forth: bool = False,
) -> dict[str, str]:
    """2-Person Adversarial AI Council (`Agent A: Escalation Advocate` vs. `Agent B: Noise Skeptic`).

    Arbitrates every Slack & Email item into:
      - `council_color`:    `'RED'` (Action/Input Needed) | `'YELLOW'` (DRI Watch / Triage) | `'GREEN'` (Answered / +1 ACK) | `'BLUE'` (Broadcast / Service / CC FYI)
      - `council_priority`: `'HIGH'` | `'MED'` | `'LOW'`
      - `council_bucket`:   `'immediate'` (Immediate Action Candidate) | `'misc'` (Misc / Awareness / Batch ACK)
      - `council_advocate`: 1-line argument from Seat 1 (Risk & SLA Hawk)
      - `council_skeptic`:  1-line counter-check from Seat 2 (Focus & Delegation Guardian)
      - `council_consensus`: Signed 2-seat verdict
    """
    is_lead = sender_persona == PERSONA_LEADERSHIP
    is_lead_or_peer = sender_persona in (PERSONA_LEADERSHIP, PERSONA_PEER)
    has_tix = len(ticket_refs) > 0
    has_fire = bool(_HIGH_URGENCY_RE.search(f"{channel_or_subject} {text_excerpt}"))

    # Seat 1: Escalation Advocate (optimizes for zero dropped executive/peer/customer balls & active thread input)
    if state == STATE_CLOSED:
        adv_vote = "LOW"
        adv_color = COUNCIL_COLOR_GREEN
        adv_note = "Owner already replied or closed loop."
    elif is_broadcast and not is_back_and_forth:
        adv_vote = "LOW"
        adv_color = COUNCIL_COLOR_BLUE
        adv_note = "Vote BLUE — Automated IT/service/program broadcast; no personal response expected."
    elif is_back_and_forth and state == STATE_UNRESOLVED:
        adv_vote = "HIGH"
        adv_color = COUNCIL_COLOR_RED
        adv_note = f"Vote RED — Active multi-message back-and-forth with {sender_name}; your input can unblock and you haven't replied."
    elif state == STATE_UNRESOLVED:
        if is_lead_or_peer or has_tix or has_fire or age_hours >= 18.0:
            adv_vote = "HIGH"
            adv_color = COUNCIL_COLOR_RED
            why = "Leadership ask" if is_lead else ("Senior Peer ask" if sender_persona == PERSONA_PEER else ("Ticket/war-room blocker" if has_tix else f"Unanswered {age_hours:.0f}h"))
            adv_note = f"Vote RED — {why} from {sender_name} with direct reply/request expectation."
        else:
            adv_vote = "MED"
            adv_color = COUNCIL_COLOR_RED
            adv_note = f"Vote RED — Direct personal ask from {sender_name} awaiting your reply."
    elif state == STATE_WAITING_TEAM:
        if ask_tier == "watchlist_fire":
            adv_vote = "HIGH" if (has_tix or urgency_score >= 62) else "MED"
            adv_color = COUNCIL_COLOR_YELLOW
            adv_note = f"Vote YELLOW — High-priority watchlist escalation/failure signal in #{channel_or_subject}; verify DRI ownership."
        elif ask_tier == "secondary_fyi":
            adv_vote = "MED" if is_lead else "LOW"
            adv_color = COUNCIL_COLOR_YELLOW if is_lead else COUNCIL_COLOR_BLUE
            adv_note = f"Vote {adv_color} — CC/FYI visibility ping from {'leadership' if is_lead else 'peer'}."
        else:
            adv_vote = "HIGH" if (is_lead and age_hours >= 12.0) else "MED"
            adv_color = COUNCIL_COLOR_YELLOW
            adv_note = f"Vote YELLOW — Co-tagged team DRI active ({age_hours:.1f}h); watch SLA."
    else:  # STATE_NEEDS_ACK
        adv_vote = "MED" if is_lead else "LOW"
        adv_color = COUNCIL_COLOR_GREEN
        adv_note = f"Vote GREEN — Substantively answered; quick +1 ACK closes loop."

    # Seat 2: Noise & Delegation Skeptic (blocks IT/broadcast/CC false Reds & protects focus)
    if state == STATE_CLOSED:
        skp_vote = "LOW"
        skp_color = COUNCIL_COLOR_GREEN
        skp_note = "Already closed."
    elif is_broadcast and not is_back_and_forth:
        skp_vote = "LOW"
        skp_color = COUNCIL_COLOR_BLUE
        skp_note = "Concur BLUE — Mass announcement/digest; zero direct ask for you."
    elif state == STATE_NEEDS_ACK:
        skp_vote = "LOW"
        skp_color = COUNCIL_COLOR_GREEN
        skp_note = "Vote GREEN — Team/peer already resolved context; batch into 1-click ACK."
    elif ask_tier == "secondary_fyi":
        skp_vote = "LOW"
        skp_color = COUNCIL_COLOR_BLUE
        skp_note = "Vote BLUE — CC/FYI awareness only (no direct deliverable requested)."
    elif state == STATE_WAITING_TEAM and team_replied:
        skp_vote = "LOW" if not is_lead else "MED"
        skp_color = COUNCIL_COLOR_YELLOW
        skp_note = "Vote YELLOW — Team DRI already engaged; monitor without micromanaging."
    elif is_back_and_forth and state == STATE_UNRESOLVED:
        skp_vote = "HIGH"
        skp_color = COUNCIL_COLOR_RED
        skp_note = "Concur RED — Multi-turn thread where you're a participant and haven't weighed in yet."
    elif state == STATE_UNRESOLVED:
        if is_lead_or_peer or (has_tix and has_fire) or urgency_score >= 80:
            skp_vote = "HIGH"
            skp_color = COUNCIL_COLOR_RED
            skp_note = "Concur RED — Direct request/question from lead or peer; cannot delegate silently."
        else:
            skp_vote = "MED"
            skp_color = COUNCIL_COLOR_YELLOW
            skp_note = "Vote YELLOW — Valid direct ask, can be answered in next triage block."
    else:
        skp_vote = "MED"
        skp_color = COUNCIL_COLOR_YELLOW
        skp_note = "Vote YELLOW — Monitor until DRI posts artifact."

    # Council Arbitration Matrix (2-Seat Consensus -> Priority + RED/YELLOW/GREEN/BLUE Spectrum)
    rank = {"HIGH": 3, "MED": 2, "LOW": 1}
    total_pts = rank[adv_vote] + rank[skp_vote]
    if total_pts >= 5:
        final_prio = "HIGH"
    elif total_pts >= 3 and state != STATE_CLOSED:
        final_prio = "MED"
    else:
        final_prio = "LOW"

    if state in (STATE_CLOSED, STATE_NEEDS_ACK):
        final_color = COUNCIL_COLOR_GREEN
    elif is_broadcast and not is_back_and_forth:
        final_color = COUNCIL_COLOR_BLUE
    elif adv_color == COUNCIL_COLOR_RED and skp_color == COUNCIL_COLOR_RED:
        final_color = COUNCIL_COLOR_RED
    elif state == STATE_UNRESOLVED and final_prio == "HIGH":
        final_color = COUNCIL_COLOR_RED
    elif adv_color == COUNCIL_COLOR_BLUE and skp_color == COUNCIL_COLOR_BLUE:
        final_color = COUNCIL_COLOR_BLUE
    elif ask_tier == "secondary_fyi" and not is_lead:
        final_color = COUNCIL_COLOR_BLUE
    else:
        final_color = COUNCIL_COLOR_YELLOW

    bucket = "immediate" if final_color == COUNCIL_COLOR_RED else "misc"

    consensus = (
        f"2/2 Council {final_color} ({final_prio})"
        if adv_color == skp_color
        else f"Split ({adv_color}/{skp_color}) → Council {final_color}"
    )

    return {
        "council_priority": final_prio,
        "council_color": final_color,
        "council_bucket": bucket,
        "council_advocate": adv_note,
        "council_skeptic": skp_note,
        "council_consensus": consensus,
    }


# ── Slack REST & Thread Classifier ────────────────────────────────────────────

def slack_api_get(token: str, method: str, params: Optional[dict[str, Any]] = None, timeout: float = 12.0) -> dict[str, Any]:
    qs = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None and v != ""})
    url = f"https://slack.com/api/{method}" + (f"?{qs}" if qs else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 2:
                time.sleep(min(float(exc.headers.get("Retry-After") or (1.5 + attempt)), 5.0))
                continue
            return {"ok": False, "error": f"http_{exc.code}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:120]}
    return {"ok": False, "error": "rate_limited"}


def slack_api_post(token: str, method: str, payload: dict[str, Any], timeout: float = 12.0) -> dict[str, Any]:
    req = urllib.request.Request(
        f"https://slack.com/api/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}


def verify_slack_token(token: str, api_get: Callable[..., dict[str, Any]] = slack_api_get) -> dict[str, Any]:
    resp = api_get(token, "auth.test")
    if not resp.get("ok"):
        return {"ok": False, "error": resp.get("error", "invalid_auth")}
    uid = str(resp.get("user_id") or "")
    handle = str(resp.get("user") or "")
    ws_url = str(resp.get("url") or "https://slack.com").rstrip("/")
    uinfo = api_get(token, "users.info", {"user": uid}) if uid else {}
    pobj = (uinfo.get("user") or {}).get("profile") or {}
    real_name = str(pobj.get("real_name") or handle or uid)
    email_addr = str(pobj.get("email") or "")
    return {
        "ok": True,
        "user_id": uid,
        "username": handle,
        "real_name": real_name,
        "email": email_addr,
        "team": str(resp.get("team") or ""),
        "workspace_url": ws_url,
    }


def _is_in_handle_set(
    username: str,
    email_addr: str,
    real_name: str,
    handles: set[str],
    user_id: str = "",
) -> bool:
    u = (username or "").strip().lower().lstrip("@")
    em = (email_addr or "").strip().lower()
    em_prefix = em.split("@", 1)[0] if em else ""
    nm = (real_name or "").strip().lower()
    uid_lo = (user_id or "").strip().lower()
    uid_up = (user_id or "").strip().upper()
    return bool(
        (u and u in handles)
        or (em and em in handles)
        or (em_prefix and em_prefix in handles)
        or (nm and nm in handles)
        or (uid_lo and (uid_lo in handles or uid_up.lower() in handles))
    )


_SLACK_UID_TOKEN_RE = re.compile(r"^[UW][A-Z0-9]{6,14}$", re.IGNORECASE)
_SLACK_MENTION_WRAP_RE = re.compile(r"^<@([A-Z0-9_]+)(?:\|[^>]+)?>$", re.IGNORECASE)
_EMAIL_IN_PARENS_OR_ANGLES_RE = re.compile(r"<([^>]+@[^>]+)>")


def parse_flexible_person_tokens(raw_input: Any) -> list[str]:
    """Parse flexible comma/newline/semicolon/whitespace-separated handles, emails (`a@b.com` or `Name <a@b.com>`),
    and Slack User IDs (`U0123...`, `WCFP...`, `<@U0123|name>`) into clean deduplicated tokens."""
    if isinstance(raw_input, list):
        chunks: list[str] = []
        for item in raw_input:
            chunks.extend(re.split(r"[,;\n\r]+", str(item or "")))
    else:
        chunks = re.split(r"[,;\n\r]+", str(raw_input or ""))

    out: list[str] = []
    seen: set[str] = set()
    for ch in chunks:
        s = ch.strip()
        if not s:
            continue
        m_ment = _SLACK_MENTION_WRAP_RE.match(s)
        if m_ment:
            tok = m_ment.group(1).upper()
        else:
            m_ang = _EMAIL_IN_PARENS_OR_ANGLES_RE.search(s)
            if m_ang:
                tok = m_ang.group(1).strip().lower()
            else:
                # Allow space-separated bare tokens if none contain spaces like a full name with no @/ID
                subparts = s.split() if ("@" in s or all(_SLACK_UID_TOKEN_RE.match(p.lstrip("@")) or "@" in p for p in s.split())) else [s]
                for sp in subparts:
                    clean = sp.strip().strip("<>\"'()[]{}").lstrip("@")
                    if not clean:
                        continue
                    norm = clean.upper() if _SLACK_UID_TOKEN_RE.match(clean) else clean.lower()
                    if norm not in seen:
                        seen.add(norm)
                        out.append(norm)
                continue
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def resolve_flexible_person_identifiers(
    raw_input: Any,
    *,
    token: str = "",
    conn: Optional[sqlite3.Connection] = None,
    api_get: Callable[..., dict[str, Any]] = slack_api_get,
) -> dict[str, Any]:
    """Resolve mixed emails (`foo@bar.com`), Slack User IDs (`U...`/`W...`), and `@handles` into canonical
    lowercase handles (plus rich display metadata) via local cache + Slack `users.lookupByEmail` / `users.info`."""
    tokens = parse_flexible_person_tokens(raw_input)
    resolved_handles: list[str] = []
    resolved_profiles: list[dict[str, str]] = []
    seen_handles: set[str] = set()
    now = time.time()

    # Optional local YAML lookup map for instant offline email/ID/handle enrichment
    yaml_people = _load_local_org_yaml_people()
    by_email = {(p.get("email") or "").lower(): p for p in yaml_people.values() if p.get("email")}
    by_uid = {str(p.get("slack_id") or "").upper(): p for p in yaml_people.values() if p.get("slack_id")}

    def _record(handle_val: str, uid_val: str = "", name_val: str = "", email_val: str = "", title_val: str = "") -> None:
        h = (handle_val or "").strip().lstrip("@").lower()
        if not h and email_val:
            h = email_val.split("@", 1)[0].strip().lower()
        if not h and uid_val:
            h = uid_val.strip().lower()
        if not h or h in seen_handles:
            return
        seen_handles.add(h)
        resolved_handles.append(h)
        resolved_profiles.append({
            "handle": h,
            "user_id": uid_val,
            "name": name_val or h,
            "email": email_val,
            "title": title_val,
        })

    for tok in tokens:
        # 1. Slack User ID (`U...` / `W...`)
        if _SLACK_UID_TOKEN_RE.match(tok):
            uid_up = tok.upper()
            if conn is not None:
                crow = conn.execute(
                    "SELECT username, real_name, email, title FROM radar_user_cache WHERE UPPER(user_id) = ?",
                    (uid_up,),
                ).fetchone()
                if crow and crow[0]:
                    _record(str(crow[0]), uid_up, str(crow[1] or ""), str(crow[2] or ""), str(crow[3] or ""))
                    continue
            if uid_up in by_uid:
                yp = by_uid[uid_up]
                _record(yp["username"], uid_up, yp.get("full_name", ""), yp.get("email", ""), yp.get("title", ""))
                continue
            if token:
                resp = api_get(token, "users.info", {"user": uid_up})
                if resp.get("ok") and resp.get("user"):
                    uobj = resp["user"]
                    pobj = uobj.get("profile") or {}
                    uname = str(uobj.get("name") or pobj.get("display_name") or "").strip()
                    rname = str(pobj.get("real_name") or uobj.get("real_name") or uname or uid_up).strip()
                    em = str(pobj.get("email") or "").strip()
                    ttl = str(pobj.get("title") or "").strip()
                    if conn is not None:
                        conn.execute(
                            """INSERT INTO radar_user_cache (user_id, username, real_name, email, title, fetched_at)
                               VALUES (?, ?, ?, ?, ?, ?)
                               ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, real_name=excluded.real_name, email=excluded.email, title=excluded.title, fetched_at=excluded.fetched_at""",
                            (uid_up, uname, rname, em, ttl, now),
                        )
                    _record(uname or (em.split("@", 1)[0] if em else uid_up.lower()), uid_up, rname, em, ttl)
                    continue
            _record(uid_up.lower(), uid_up)
            continue

        # 2. Email address (`user@domain.com`)
        if "@" in tok:
            em_lo = tok.lower()
            em_prefix = em_lo.split("@", 1)[0]
            if conn is not None:
                crow = conn.execute(
                    "SELECT user_id, username, real_name, title FROM radar_user_cache WHERE LOWER(email) = ?",
                    (em_lo,),
                ).fetchone()
                if crow and crow[1]:
                    _record(str(crow[1]), str(crow[0] or ""), str(crow[2] or ""), em_lo, str(crow[3] or ""))
                    continue
            if em_lo in by_email:
                yp = by_email[em_lo]
                _record(yp["username"], str(yp.get("slack_id") or ""), yp.get("full_name", ""), em_lo, yp.get("title", ""))
                continue
            if token:
                resp = api_get(token, "users.lookupByEmail", {"email": em_lo})
                if resp.get("ok") and resp.get("user"):
                    uobj = resp["user"]
                    pobj = uobj.get("profile") or {}
                    uid_found = str(uobj.get("id") or "").strip()
                    uname = str(uobj.get("name") or em_prefix).strip()
                    rname = str(pobj.get("real_name") or uobj.get("real_name") or uname).strip()
                    ttl = str(pobj.get("title") or "").strip()
                    if conn is not None and uid_found:
                        conn.execute(
                            """INSERT INTO radar_user_cache (user_id, username, real_name, email, title, fetched_at)
                               VALUES (?, ?, ?, ?, ?, ?)
                               ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, real_name=excluded.real_name, email=excluded.email, title=excluded.title, fetched_at=excluded.fetched_at""",
                            (uid_found, uname, rname, em_lo, ttl, now),
                        )
                    _record(uname or em_prefix, uid_found, rname, em_lo, ttl)
                    continue
            _record(em_prefix, "", em_prefix, em_lo, "")
            continue

        # 3. Handle / username (`amorgan`)
        h_lo = tok.lower().lstrip("@")
        if h_lo in yaml_people:
            yp = yaml_people[h_lo]
            _record(h_lo, str(yp.get("slack_id") or ""), yp.get("full_name", ""), yp.get("email", ""), yp.get("title", ""))
            continue
        if conn is not None:
            crow = conn.execute(
                "SELECT user_id, username, real_name, email, title FROM radar_user_cache WHERE LOWER(username) = ?",
                (h_lo,),
            ).fetchone()
            if crow:
                _record(str(crow[1] or h_lo), str(crow[0] or ""), str(crow[2] or ""), str(crow[3] or ""), str(crow[4] or ""))
                continue
        _record(h_lo)

    return {"handles": resolved_handles, "profiles": resolved_profiles}


def _parse_minimal_org_yaml_text(raw_yaml: str) -> dict[str, dict[str, Any]]:
    """Zero-dependency line parser for `dlp_org_structure.yaml` / `org_structure.yaml` (keeps Mirchi 100% Python stdlib)."""
    people: dict[str, dict[str, Any]] = {}

    def _save_rec(rec: dict[str, Any], section: str) -> None:
        u = str(rec.get("username") or "").strip().lower()
        if not u or u in ("null", "none"):
            return
        if section == "returned_loaned_resources":
            return
        cur = people.get(u, {"username": u})
        for k in ("full_name", "email", "title", "role", "manager", "slack_id", "team"):
            if rec.get(k) and not cur.get(k):
                cur[k] = str(rec[k]).strip().strip("'\"")
        if not cur.get("title") and cur.get("role"):
            cur["title"] = cur["role"]
        cur["section"] = cur.get("section") or section
        people[u] = cur

    section = ""
    subsection = ""
    current: dict[str, Any] = {}
    current_indent = -1

    for raw_line in raw_yaml.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()

        if indent == 0 and stripped.endswith(":") and " " not in stripped[:-1]:
            if current.get("username"):
                _save_rec(current, section)
                current = {}
            section = stripped[:-1]
            subsection = ""
            continue

        if section in ("pm_team", "dev_engineering") and indent == 2 and stripped.endswith(":") and not stripped.startswith("- "):
            if current.get("username"):
                _save_rec(current, f"{section}.{subsection}" if subsection else section)
                current = {}
            subsection = stripped[:-1]
            continue

        if stripped.startswith("- username:"):
            if current.get("username"):
                _save_rec(current, f"{section}.{subsection}" if subsection else section)
            val = stripped.split(":", 1)[1].strip().strip("'\"")
            current = {"username": val}
            current_indent = indent
            continue

        if ":" in stripped and not stripped.startswith("- "):
            k, v = stripped.split(":", 1)
            k = k.strip()
            v = v.strip().strip("'\"")
            if k == "username" and v and v not in (">", "|"):
                if current.get("username") and current.get("username") != v:
                    _save_rec(current, f"{section}.{subsection}" if subsection else section)
                    current = {}
                current["username"] = v
                current_indent = indent
            elif current.get("username") and indent >= current_indent and k in ("full_name", "name", "email", "title", "role", "manager", "slack_id", "team"):
                if v and v not in (">", "|", "[]", "{}"):
                    current["full_name" if k == "name" else k] = v

    if current.get("username"):
        _save_rec(current, f"{section}.{subsection}" if subsection else section)
    return people


def _load_local_org_yaml_people() -> dict[str, dict[str, Any]]:
    """Load local org graph from `~/org_structure.yaml` or `~/dlp_org_structure.yaml` when present (skipped in isolated tests)."""
    env_home = (os.environ.get("MIRCHI_HOME") or "").strip()
    user_home = Path.home()
    candidates: list[Path] = []
    if env_home and Path(env_home).resolve() != (user_home / ".mirchi").resolve():
        # Unit test isolation: only read org YAML placed inside MIRCHI_HOME
        candidates = [Path(env_home) / "org_structure.yaml", Path(env_home) / "dlp_org_structure.yaml"]
    else:
        candidates = [
            user_home / "org_structure.yaml",
            user_home / "dlp_org_structure.yaml",
            user_home / "rjavgal" / "rithvik-claude-skills" / "dlp_org_structure.yaml",
        ]

    merged: dict[str, dict[str, Any]] = {}
    for p in candidates:
        if p.is_file():
            try:
                parsed = _parse_minimal_org_yaml_text(p.read_text(encoding="utf-8", errors="replace"))
                for u, rec in parsed.items():
                    if u not in merged:
                        merged[u] = rec
                    else:
                        for fk, fv in rec.items():
                            if fv and not merged[u].get(fk):
                                merged[u][fk] = fv
            except Exception:
                pass
    return merged


def _extract_manager_from_slack_profile(
    token: str,
    user_id: str,
    field_labels: dict[str, str],
    api_get: Callable[..., dict[str, Any]] = slack_api_get,
) -> str:
    """Inspect Enterprise Grid `users.profile.get` custom fields for `Manager` / `Reports To` (returns Slack UID, email, or handle)."""
    if not token or not user_id:
        return ""
    up = api_get(token, "users.profile.get", {"user": user_id, "include_labels": "true"})
    pobj = (up.get("profile") or {}) if up.get("ok") else {}
    fields = pobj.get("fields")
    if isinstance(fields, dict):
        for fid, fval in fields.items():
            if not isinstance(fval, dict):
                continue
            lbl = str(fval.get("label") or field_labels.get(fid) or "").strip().lower()
            val = str(fval.get("value") or "").strip()
            alt = str(fval.get("alt") or "").strip()
            if val and any(mk in lbl for mk in ("manager", "reports to", "supervisor", "reporting to", "leader")):
                return val
            if alt and any(mk in lbl for mk in ("manager", "reports to", "supervisor")):
                return alt
    return ""


def discover_org_and_team(
    *,
    depth: int = 1,
    seed_identity: str = "",
    slack_token: Optional[str] = None,
    db_path: Optional[Path] = None,
    api_get: Callable[..., dict[str, Any]] = slack_api_get,
) -> dict[str, Any]:
    """Auto-discover Direct Reports (`team`), Leadership (`leadership`), and Peers (`peers`) at configurable upward depth:
      - `depth = 1`: Direct line manager (1-up) + cross-functional Director/PM leads + same-manager peers + direct reports.
      - `depth = 2`: Line manager (1-up) + Skip-level Boss's Boss (2-up) + Boss's Peers (skip-level's other direct reports)
                     + cross-functional VP/Director leads + your peers + direct reports.
    Combines Slack Enterprise Grid custom profile fields, active DM/MPIM history (`radar_user_cache`), and local `org_structure.yaml`.
    """
    eff_depth = 2 if int(depth or 1) >= 2 else 1
    target_db = ensure_radar_db(db_path)
    tok = slack_token if slack_token is not None else keychain_get(KEYCHAIN_SERVICE_SLACK)
    cfg = load_user_config()
    ignored_set = {str(x).strip().lower().lstrip("@") for x in (cfg.get("ignored_people_handles") or []) if str(x).strip()}

    owner_uid = str(cfg.get("owner_slack_uid") or "").strip()
    owner_handle = str(cfg.get("owner_handle") or "").strip().lower()
    owner_email = str(cfg.get("owner_email") or "").strip().lower()
    owner_name = str(cfg.get("owner_name") or "").strip()

    with closing(sqlite3.connect(str(target_db), timeout=10.0)) as conn:
        if seed_identity.strip():
            seed_res = resolve_flexible_person_identifiers(seed_identity, token=tok, conn=conn, api_get=api_get)
            if seed_res["profiles"]:
                sp = seed_res["profiles"][0]
                owner_handle = sp["handle"] or owner_handle
                owner_uid = sp["user_id"] or owner_uid
                owner_email = sp["email"].lower() or owner_email
                owner_name = sp["name"] or owner_name
        elif tok and (not owner_uid or not owner_handle):
            ident = verify_slack_token(tok, api_get=api_get)
            if ident.get("ok"):
                owner_uid = ident["user_id"]
                owner_handle = str(ident["username"] or "").lower()
                owner_email = str(ident.get("email") or "").lower()
                owner_name = str(ident.get("real_name") or "")

        if not owner_handle and owner_email:
            owner_handle = owner_email.split("@", 1)[0]

        yaml_people = _load_local_org_yaml_people()
        reports_by_mgr: dict[str, list[str]] = {}
        for u_key, rec in yaml_people.items():
            mgr = str(rec.get("manager") or "").strip().lower()
            if mgr:
                reports_by_mgr.setdefault(mgr, []).append(u_key)

        # Slack Enterprise Grid custom field labels (`team.profile.get`)
        field_labels: dict[str, str] = {}
        if tok:
            tp = api_get(tok, "team.profile.get")
            if tp.get("ok"):
                for fdef in (tp.get("profile") or {}).get("fields") or []:
                    if isinstance(fdef, dict) and fdef.get("id") and fdef.get("label"):
                        field_labels[str(fdef["id"])] = str(fdef["label"])

        team_map: dict[str, dict[str, Any]] = {}
        lead_map: dict[str, dict[str, Any]] = {}
        peer_map: dict[str, dict[str, Any]] = {}
        sources_used: list[str] = []

        def _make_entry(handle: str, name: str = "", email_val: str = "", title: str = "", uid_val: str = "", relation: str = "") -> dict[str, Any]:
            h_clean = handle.strip().lower().lstrip("@")
            yp = yaml_people.get(h_clean, {})
            return {
                "handle": h_clean,
                "name": name or yp.get("full_name") or h_clean,
                "email": email_val or yp.get("email") or "",
                "title": title or yp.get("title") or "",
                "user_id": uid_val or yp.get("slack_id") or "",
                "relation": relation,
                "ignored": h_clean in ignored_set,
            }

        def _put(bucket: dict[str, dict[str, Any]], handle: str, **kwargs: Any) -> None:
            h_clean = (handle or "").strip().lower().lstrip("@")
            if not h_clean or h_clean == owner_handle:
                return
            if h_clean in bucket:
                for k_item, v_item in kwargs.items():
                    if v_item and not bucket[h_clean].get(k_item):
                        bucket[h_clean][k_item] = v_item
                return
            bucket[h_clean] = _make_entry(
                h_clean,
                name=str(kwargs.get("name") or ""),
                email_val=str(kwargs.get("email") or ""),
                title=str(kwargs.get("title") or ""),
                uid_val=str(kwargs.get("user_id") or ""),
                relation=str(kwargs.get("relation") or ""),
            )

        # Track A: Local Org Graph (`org_structure.yaml` / `dlp_org_structure.yaml`)
        if yaml_people:
            sources_used.append("local_org_graph")
            # 1) Direct Reports (`manager == owner_handle`)
            for dr in sorted(reports_by_mgr.get(owner_handle, [])):
                _put(team_map, dr, relation="Direct Report (Org Chart)")

            # 2) Upward Manager Chain (`depth=1` -> 1-up; `depth=2` -> 1-up + 2-up Boss's Boss + Boss's Peers)
            owner_rec = yaml_people.get(owner_handle, {})
            mgr1 = str(owner_rec.get("manager") or "").strip().lower()
            if mgr1:
                _put(lead_map, mgr1, relation="Line Manager (1-Up)")
                # Owner's peers (also report to mgr1)
                for p_u in sorted(reports_by_mgr.get(mgr1, [])):
                    if p_u != owner_handle:
                        _put(peer_map, p_u, relation=f"Peer (reports to @{mgr1})")

                mgr1_rec = yaml_people.get(mgr1, {})
                mgr2 = str(mgr1_rec.get("manager") or "").strip().lower()
                if eff_depth >= 2 and mgr2:
                    _put(lead_map, mgr2, relation="Skip-Level Boss (2-Up)")
                    for bp_u in sorted(reports_by_mgr.get(mgr2, [])):
                        if bp_u != mgr1 and bp_u != owner_handle:
                            _put(lead_map, bp_u, relation=f"Boss Peer (reports to @{mgr2})")

            # 3) Cross-functional Directors & Leads in org file
            for u_k, rec in yaml_people.items():
                sec = str(rec.get("section") or "")
                ttl = str(rec.get("title") or "")
                if u_k == owner_handle or u_k in team_map:
                    continue
                if sec in ("pm_team.director", "pm_team.director_of_product", "dev_engineering.director"):
                    _put(lead_map, u_k, relation="Partner Director")
                elif eff_depth >= 2 and (sec in ("dev_engineering.peer_directors", "dev_engineering.team_leads", "qa_management") or re.search(r"\b(vp|vice president|svp|director)\b", ttl, re.I)):
                    _put(lead_map, u_k, relation="Org Director / Sr Lead")
                elif sec == "dev_engineering.team_leads" or (
                    sec != "dev_engineers"
                    and re.search(r"\b(principal|sr\s+manager|senior\s+manager|engineering\s+manager|product\s+manager)\b", ttl, re.I)
                ):
                    if u_k not in lead_map:
                        _put(peer_map, u_k, relation="Partner Eng / PM Lead")

        # Track B: Live Slack Profile Manager Walk (`users.profile.get` custom Manager field)
        if tok and owner_uid:
            mgr1_raw = _extract_manager_from_slack_profile(tok, owner_uid, field_labels, api_get=api_get)
            if mgr1_raw:
                sources_used.append("slack_profile_hierarchy")
                m1_res = resolve_flexible_person_identifiers(mgr1_raw, token=tok, conn=conn, api_get=api_get)
                if m1_res["profiles"]:
                    m1p = m1_res["profiles"][0]
                    _put(lead_map, m1p["handle"], name=m1p["name"], email=m1p["email"], title=m1p["title"], user_id=m1p["user_id"], relation="Line Manager (1-Up · Slack)")
                    if eff_depth >= 2 and m1p.get("user_id"):
                        mgr2_raw = _extract_manager_from_slack_profile(tok, m1p["user_id"], field_labels, api_get=api_get)
                        if mgr2_raw:
                            m2_res = resolve_flexible_person_identifiers(mgr2_raw, token=tok, conn=conn, api_get=api_get)
                            if m2_res["profiles"]:
                                m2p = m2_res["profiles"][0]
                                _put(lead_map, m2p["handle"], name=m2p["name"], email=m2p["email"], title=m2p["title"], user_id=m2p["user_id"], relation="Skip-Level Boss (2-Up · Slack)")

        # Track C: Slack Cached Collaborators & Active Subteam / Channel / DM Signals
        cached_users = conn.execute(
            "SELECT user_id, username, real_name, email, title FROM radar_user_cache WHERE username != ''"
        ).fetchall()
        if cached_users:
            sources_used.append("slack_workspace_activity")
            for u_id, u_name, r_name, u_em, u_ttl in cached_users:
                h_c = str(u_name or "").strip().lower()
                ttl_s = str(u_ttl or "").strip()
                if not h_c or h_c == owner_handle or h_c in team_map:
                    continue
                if eff_depth >= 2 and re.search(r"\b(vp|vice\s+president|svp|evp|chief|director|sr\.?\s*dir|gm)\b", ttl_s, re.I):
                    _put(lead_map, h_c, name=str(r_name or ""), email=str(u_em or ""), title=ttl_s, user_id=str(u_id or ""), relation="Slack Exec / Director")
                elif eff_depth == 1 and re.search(r"\b(vp|vice\s+president|svp|director)\b", ttl_s, re.I) and not lead_map:
                    _put(lead_map, h_c, name=str(r_name or ""), email=str(u_em or ""), title=ttl_s, user_id=str(u_id or ""), relation="Slack Director")
                elif _PEER_TITLE_RE.search(ttl_s) or re.search(r"\b(sr\.?\s*manager|senior\s+manager|engineering\s+manager|product\s+manager|principal)\b", ttl_s, re.I):
                    if h_c not in lead_map:
                        _put(peer_map, h_c, name=str(r_name or ""), email=str(u_em or ""), title=ttl_s, user_id=str(u_id or ""), relation="Slack Peer / Partner")

        # Track D: If `team_map` is still empty (e.g. brand-new user with no local org YAML), scan Slack `@team` usergroups or primary team channel members
        if tok and owner_uid and not team_map:
            ug_resp = api_get(tok, "usergroups.list", {"include_users": "true"})
            if ug_resp.get("ok"):
                for ug in ug_resp.get("usergroups") or []:
                    ug_users = [str(x) for x in (ug.get("users") or [])]
                    ug_handle = str(ug.get("handle") or "").lower()
                    if owner_uid in ug_users and 2 <= len(ug_users) <= 28:
                        sources_used.append(f"slack_usergroup:@{ug_handle}")
                        for member_uid in ug_users[:25]:
                            if member_uid == owner_uid:
                                continue
                            mp = _resolve_user_profile(conn, tok, member_uid, set(), set(), api_get=api_get)
                            if mp.get("username") and not _LEADERSHIP_TITLE_RE.search(mp.get("title", "")):
                                _put(team_map, mp["username"], name=mp["real_name"], email=mp["email"], title=mp["title"], user_id=member_uid, relation=f"@{ug_handle} group")
                        break

        # Also preserve existing configured handles so user never loses custom entries during auto-discover
        for existing_t in cfg.get("team_handles") or []:
            _put(team_map, str(existing_t), relation="Configured Team")
        for existing_l in cfg.get("leadership_handles") or []:
            _put(lead_map, str(existing_l), relation="Configured Lead")
        for existing_p in cfg.get("peer_handles") or []:
            if str(existing_p).strip().lower() not in lead_map:
                _put(peer_map, str(existing_p), relation="Configured Peer")

        conn.commit()

        return {
            "ok": True,
            "depth": eff_depth,
            "owner": {
                "user_id": owner_uid,
                "handle": owner_handle,
                "name": owner_name,
                "email": owner_email,
            },
            "sources": sorted(set(sources_used)),
            "team": [v for k, v in team_map.items() if k not in ignored_set],
            "leadership": [v for k, v in lead_map.items() if k not in ignored_set],
            "peers": [v for k, v in peer_map.items() if k not in ignored_set],
            "ignored_handles": sorted(ignored_set),
        }


def _resolve_user_profile(
    conn: sqlite3.Connection,
    token: str,
    user_id: str,
    team_handles: set[str],
    leadership_handles: set[str],
    peer_handles: Optional[set[str]] = None,
    ignored_handles: Optional[set[str]] = None,
    api_get: Callable[..., dict[str, Any]] = slack_api_get,
) -> dict[str, Any]:
    uid = (user_id or "").strip()
    ph = peer_handles or set()
    ig = ignored_handles or set()
    if not uid:
        return {"user_id": "", "username": "", "real_name": "Unknown", "email": "", "title": "", "is_team": False, "is_ignored_person": False, "persona": PERSONA_ENGINEER}
    if uid in _user_profile_mem:
        cached = dict(_user_profile_mem[uid])
        is_ign_p = _is_in_handle_set(cached["username"], cached["email"], cached["real_name"], ig, user_id=uid)
        cached["is_ignored_person"] = is_ign_p
        cached["is_team"] = (not is_ign_p) and _is_in_handle_set(cached["username"], cached["email"], cached["real_name"], team_handles, user_id=uid)
        cached["persona"] = infer_sender_persona(
            title=cached.get("title", ""), username=cached["username"], email_addr=cached["email"],
            real_name=cached["real_name"], user_id=uid, leadership_handles=leadership_handles, peer_handles=ph, ignored_handles=ig,
        )
        return cached

    row = conn.execute(
        "SELECT username, real_name, email, title, fetched_at FROM radar_user_cache WHERE user_id = ?",
        (uid,),
    ).fetchone()
    now = time.time()
    if row and (now - float(row[4] or 0)) < 7 * 86400 and bool(str(row[3] or "").strip()):
        prof = {"user_id": uid, "username": row[0] or "", "real_name": row[1] or row[0] or uid, "email": row[2] or "", "title": row[3] or ""}
        _user_profile_mem[uid] = prof
        is_ign_p = _is_in_handle_set(prof["username"], prof["email"], prof["real_name"], ig, user_id=uid)
        prof["is_ignored_person"] = is_ign_p
        prof["is_team"] = (not is_ign_p) and _is_in_handle_set(prof["username"], prof["email"], prof["real_name"], team_handles, user_id=uid)
        prof["persona"] = infer_sender_persona(title=prof["title"], username=prof["username"], email_addr=prof["email"], real_name=prof["real_name"], user_id=uid, leadership_handles=leadership_handles, peer_handles=ph, ignored_handles=ig)
        return prof

    resp = api_get(token, "users.info", {"user": uid}) if token else {}
    uobj = resp.get("user") or {}
    pobj = uobj.get("profile") or {}
    username = str(uobj.get("name") or pobj.get("display_name") or "").strip()
    real_name = str(pobj.get("real_name") or uobj.get("real_name") or username or uid).strip()
    email_addr = str(pobj.get("email") or "").strip()
    title = str(pobj.get("title") or "").strip()
    conn.execute(
        """
        INSERT INTO radar_user_cache (user_id, username, real_name, email, title, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username, real_name=excluded.real_name,
            email=excluded.email, title=excluded.title, fetched_at=excluded.fetched_at
        """,
        (uid, username, real_name, email_addr, title, now),
    )
    prof = {"user_id": uid, "username": username, "real_name": real_name, "email": email_addr, "title": title}
    _user_profile_mem[uid] = prof
    is_ign_p = _is_in_handle_set(username, email_addr, real_name, ig, user_id=uid)
    prof["is_ignored_person"] = is_ign_p
    prof["is_team"] = (not is_ign_p) and _is_in_handle_set(username, email_addr, real_name, team_handles, user_id=uid)
    prof["persona"] = infer_sender_persona(title=title, username=username, email_addr=email_addr, real_name=real_name, user_id=uid, leadership_handles=leadership_handles, peer_handles=ph, ignored_handles=ig)
    return prof


def _humanize_slack_text(raw_text: str, owner_uid: str, owner_first: str, known_users: dict[str, str], max_len: int = 280) -> str:
    txt = str(raw_text or "").strip()
    if not txt:
        return ""

    def _sub_user(m: re.Match[str]) -> str:
        uid = m.group(1)
        if uid == owner_uid:
            return f"@{owner_first}"
        name = known_users.get(uid)
        return f"@{name}" if name else f"@{uid}"

    def _sub_link(m: re.Match[str]) -> str:
        url_val, lbl_val = m.group(1), m.group(2).strip()
        if not lbl_val or lbl_val in url_val or url_val.endswith(lbl_val):
            return url_val
        return f"{lbl_val} ({url_val})"

    txt = re.sub(r"<@([A-Z0-9_]+)(?:\|[^>]+)?>", _sub_user, txt)
    txt = re.sub(r"<(https?://[^>|]+)\|([^>]+)>", _sub_link, txt)
    txt = re.sub(r"<(https?://[^>]+)>", r"\1", txt)
    txt = re.sub(r"<!subteam\^[A-Z0-9]+\|(@[^>]+)>", r"\1", txt)
    txt = re.sub(r"<!(here|channel|everyone)>", r"@\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return (txt[: max_len - 1].rstrip() + "…") if len(txt) > max_len else txt


def _mentions_owner_or_team(
    text: str,
    owner_uid: str,
    owner_tokens: tuple[str, ...],
    team_group_keywords: tuple[str, ...],
    is_direct_dm: bool = False,
) -> tuple[bool, bool]:
    raw = str(text or "")
    if not raw:
        return False, False
    lo = raw.lower()
    direct = f"<@{owner_uid}" in raw
    if not direct:
        for tok in owner_tokens:
            if tok and len(tok) >= 3 and re.search(rf"\b{re.escape(tok.lower())}\b", lo):
                direct = True
                break
    team = any(
        kw.lower() in lo
        for kw in team_group_keywords
        if kw and kw.strip().lower() not in ("all", "*") and len(kw.strip()) >= 3
    )
    if is_direct_dm and not direct and (_PRIMARY_ASK_RE.search(raw) or _HIGH_URGENCY_RE.search(raw)):
        direct = True
    return direct, team


def _is_owner_in_cc_clause(text: str, owner_uid: str, owner_tokens: tuple[str, ...]) -> bool:
    """True when the user is mentioned strictly inside a trailing `cc:` / `FYI:` clause rather than the primary recipient list."""
    raw = str(text or "")
    for line in raw.splitlines():
        m = re.search(r"(?:^|\s|\()(?:cc|fyi|for\s+visibility|for\s+awareness|looping\s+in)\s*[:/-]?(.*)$", line, re.IGNORECASE)
        if m:
            tail = m.group(1)
            if f"<@{owner_uid}" in tail:
                return True
            for tok in owner_tokens:
                if tok and len(tok) >= 3 and re.search(rf"\b{re.escape(tok.lower())}\b", tail.lower()):
                    return True
    return False


_DM_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "will", "your", "you", "are", "was",
    "can", "could", "would", "please", "pls", "plz", "also", "just", "some", "reason", "not", "into",
    "about", "what", "when", "where", "which", "who", "how", "why", "need", "help", "check", "look",
    "share", "send", "know", "let", "sure", "thanks", "thank", "hey", "hello", "team", "here", "there",
})


def _extract_topic_tokens(text: str) -> set[str]:
    clean = re.sub(r"<@[^>]+>|<!subteam\^[^>]+>|https?://\S+", " ", str(text or "").lower())
    words = {w for w in re.findall(r"[a-z0-9][a-z0-9_.-]{2,}", clean) if w not in _DM_STOPWORDS and not w.isdigit()}
    tickets = {m.group(1).lower() for m in _TICKET_EXTRACT_RE.finditer(str(text or ""))}
    return words | tickets


def _merge_dm_8hr_stream_followups(
    *,
    ctype: str,
    owner_uid: str,
    owner_tokens: tuple[str, ...],
    team_kw: tuple[str, ...],
    root_msg: dict[str, Any],
    thread_replies: list[dict[str, Any]],
    channel_msgs_asc: list[dict[str, Any]],
    window_seconds: float = DM_CROSS_STREAM_REPLY_WINDOW_SECONDS,
) -> list[dict[str, Any]]:
    """
    In DMs (`im` / `mpim`), people frequently reply in the main DM stream instead of clicking "Reply in thread"
    (especially when the ask was a "thread_broadcast" or a consecutive message 1 minute earlier).
    Inspect all main-stream DM messages within `window_seconds` (default 8h) after the latest ask/mention in this thread
    and merge relevant replies into `thread_replies`!
    """
    if ctype not in ("im", "mpim") or not channel_msgs_asc:
        return thread_replies

    is_dm = ctype == "im"
    ordered_thread = sorted([root_msg] + list(thread_replies or []), key=lambda x: float(x.get("ts") or 0.0))
    existing_ts = {str(x.get("ts") or "") for x in ordered_thread if x.get("ts")}

    # Locate the actual ask/mention timestamp inside the thread (e.g. Casey's `17:21` broadcast reply, not the `16:45` root!)
    anchor_msg = ordered_thread[0]
    for tm in ordered_thread:
        sender = str(tm.get("user") or "").strip()
        if not sender or sender == owner_uid or tm.get("bot_id"):
            continue
        txt_t = str(tm.get("text") or "")
        m_dir, m_tm = _mentions_owner_or_team(txt_t, owner_uid, owner_tokens, team_kw, is_direct_dm=is_dm)
        if m_dir or m_tm or (_COMMIT_ACTION_RE.search(txt_t) or _COMMIT_ASK_FOLLOWUP_RE.search(txt_t)):
            anchor_msg = tm

    anchor_ts = float(anchor_msg.get("ts") or root_msg.get("ts") or 0.0)
    if anchor_ts <= 0:
        return thread_replies

    asker_uid = str(anchor_msg.get("user") or "")
    ask_tokens = _extract_topic_tokens(str(anchor_msg.get("text") or ""))

    merged = list(thread_replies or [])
    intervening_unrelated_ask = False

    for cand in channel_msgs_asc:
        cts_str = str(cand.get("ts") or "").strip()
        if not cts_str or cts_str in existing_ts:
            continue
        cts = float(cts_str or 0.0)
        delta = cts - anchor_ts
        if delta <= 0:
            continue
        if delta > window_seconds:
            break
        # If cand belongs to a DIFFERENT sub-thread (`cand_thread_ts` != `cts_str`), allow it when it's a `thread_broadcast`
        # OR when the owner replied on the exact same topic within the 8h DM window!
        cand_thread_ts = str(cand.get("thread_ts") or "").strip()
        is_broadcast = cand.get("subtype") == "thread_broadcast"
        is_other_subthread = bool(cand_thread_ts and cand_thread_ts != cts_str and not is_broadcast)

        c_uid = str(cand.get("user") or "").strip()
        c_txt = str(cand.get("text") or "").strip()
        if not c_uid or not c_txt or cand.get("bot_id"):
            continue

        cand_tokens = _extract_topic_tokens(c_txt)
        topic_overlap = bool(ask_tokens and (ask_tokens & cand_tokens))
        if is_other_subthread and not (c_uid == owner_uid and topic_overlap):
            continue

        if c_uid != owner_uid:
            # Did someone ask a brand-new, topic-disjoint question in the main DM stream before the owner replied?
            m_dir_c, _ = _mentions_owner_or_team(c_txt, owner_uid, owner_tokens, team_kw, is_direct_dm=is_dm)
            if m_dir_c and ("?" in c_txt or _DELIVERABLE_REQUEST_RE.search(c_txt)) and not topic_overlap and delta > 180:
                intervening_unrelated_ask = True
            elif ctype == "mpim" and (topic_overlap or (asker_uid and f"<@{asker_uid}" in c_txt)):
                merged.append(cand)
                existing_ts.add(cts_str)
            continue

        # Candidate is from `owner_uid` within 8 hours after `anchor_ts`!
        mentions_asker = bool(asker_uid and f"<@{asker_uid}" in c_txt)
        mentions_someone_else_only = bool(
            re.search(r"<@[A-Z0-9_]+", c_txt) and asker_uid and not mentions_asker
        )
        is_pure_new_outbound_question = bool(
            c_txt.endswith("?") and len(c_txt) > 35 and not topic_overlap and delta > 1800
        )

        if is_dm:
            # In a 1:1 DM:
            # - Any non-unrelated reply before a newer disjoint question (e.g. "sure, 1 sec", sharing a link/filter, "done")
            # - OR any reply within 8h that shares topic keywords/links/artifacts with the ask!
            has_link_or_artifact = bool(_ARTIFACT_RE.search(c_txt) or _RESOLUTION_RE.search(c_txt))
            if topic_overlap or (not intervening_unrelated_ask and not is_pure_new_outbound_question) or (has_link_or_artifact and not is_pure_new_outbound_question):
                merged.append(cand)
                existing_ts.add(cts_str)
        else:
            # In a Group DM (`mpim`), require `@asker` tag, topic overlap, or immediate reply (<45m) with no intervening ask
            if mentions_asker or topic_overlap or (not mentions_someone_else_only and not intervening_unrelated_ask and delta <= 2700):
                merged.append(cand)
                existing_ts.add(cts_str)

    return merged


def classify_thread_attention(
    *,
    owner_uid: str,
    owner_name: str = "",
    owner_handle: str = "",
    team_group_keywords: tuple[str, ...] = (),
    channel_name: str,
    channel_type: str,
    root_msg: dict[str, Any],
    replies: list[dict[str, Any]],
    user_lookup: dict[str, dict[str, Any]],
    dm_peer_uid: str = "",
    is_watchlist_channel: bool = False,
    now_ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    now = now_ts if now_ts is not None else time.time()
    is_dm = channel_type == "im"
    owner_first = (owner_name or owner_handle or "Me").split()[0]
    owner_tokens = tuple({t for t in (owner_handle, owner_first) if t})

    ordered: list[dict[str, Any]] = []
    seen_ts: set[str] = set()
    for m in [root_msg] + list(replies or []):
        mts = str(m.get("ts") or "").strip()
        if not mts or mts in seen_ts:
            continue
        if m.get("subtype") in {"channel_join", "channel_leave", "bot_add", "group_join"}:
            continue
        seen_ts.add(mts)
        ordered.append(m)

    if not ordered:
        return None
    ordered.sort(key=lambda x: float(x.get("ts") or 0.0))

    mention_idx = -1
    direct_tag = False
    team_tag = False
    for idx, msg in enumerate(ordered):
        sender = str(msg.get("user") or "").strip()
        if not sender or sender == owner_uid or msg.get("bot_id"):
            continue
        m_direct, m_team = _mentions_owner_or_team(
            str(msg.get("text") or ""), owner_uid, owner_tokens, team_group_keywords, is_direct_dm=is_dm
        )
        if m_direct or m_team:
            mention_idx = idx
            direct_tag = direct_tag or m_direct
            team_tag = team_tag or m_team

    ambient_watchlist_hit = False
    if mention_idx < 0:
        # Passive Commitment Radar: in DMs (`im` / `mpim`) or threads where the owner promised a follow-up
        # (`"I'll send it early next week"`, `"let me schedule it"`, `"let's add to the list"`), surface it silently!
        if channel_type in ("im", "mpim"):
            for idx, msg in enumerate(ordered):
                txt_cand = str(msg.get("text") or "")
                if _COMMIT_ACTION_RE.search(txt_cand) or _COMMIT_ASK_FOLLOWUP_RE.search(txt_cand):
                    mention_idx = idx
                    direct_tag = True
                    break
        elif is_watchlist_channel:
            for idx, msg in enumerate(ordered):
                if str(msg.get("user") or "") == owner_uid:
                    continue
                txt_cand = str(msg.get("text") or "")
                if _AMBIENT_FIRE_RE.search(txt_cand):
                    mention_idx = idx
                    ambient_watchlist_hit = True
                    break
        if mention_idx < 0:
            return None

    mention_msg = ordered[mention_idx]
    mention_ts = str(mention_msg.get("ts") or ordered[0]["ts"])
    mention_text = str(mention_msg.get("text") or "")
    asker_id = str(mention_msg.get("user") or "")

    if not direct_tag and _PEER_MR_REVIEW_RE.search(mention_text):
        return None

    asker_prof = user_lookup.get(asker_id) or {}
    known_names = {k: (v.get("real_name") or v.get("username") or k) for k, v in user_lookup.items()}
    bot_title = str(((mention_msg.get("bot_profile") or {}).get("name") if isinstance(mention_msg.get("bot_profile"), dict) else "") or mention_msg.get("username") or "").strip()
    asker_name = known_names.get(asker_id) or bot_title or asker_id or "Channel Alert"
    asker_title = str(asker_prof.get("title") or "")
    sender_persona = str(asker_prof.get("persona") or infer_sender_persona(title=asker_title, username=str(asker_prof.get("username") or ""), email_addr=str(asker_prof.get("email") or ""), real_name=asker_name))

    if len(mention_text.strip()) <= 54 and not _PRIMARY_ASK_RE.search(mention_text) and _PURE_GREETING_OR_NAME_RE.match(mention_text):
        return None

    if len(mention_text.strip()) <= 64 and not _PRIMARY_ASK_RE.search(mention_text) and _COURTESY_CLOSER_RE.match(mention_text):
        council_closed = run_two_person_council(
            source="slack", state=STATE_CLOSED, ask_tier="courtesy", sender_persona=sender_persona,
            sender_name=asker_name, channel_or_subject=channel_name, text_excerpt=mention_text,
            urgency_score=6, age_hours=0.1, ticket_refs=[], team_replied=False,
        )
        return {
            "source": "slack",
            "thread_ts": str(ordered[0].get("ts") or mention_ts),
            "mention_ts": mention_ts,
            "asker_id": asker_id,
            "asker_name": asker_name,
            "asker_title": asker_title,
            "sender_persona": sender_persona,
            "ask_tier": "courtesy",
            "question_excerpt": _humanize_slack_text(mention_text, owner_uid, owner_first, known_names, 280),
            "latest_reply_ts": str(ordered[-1].get("ts") or mention_ts),
            "latest_responder_id": asker_id,
            "latest_responder_name": asker_name,
            "latest_responder_team": False,
            "latest_reply_excerpt": "",
            "reply_count": max(0, len(ordered) - 1),
            "participant_count": max(1, len({str(m.get("user") or "") for m in ordered if m.get("user")})),
            "owner_replied_after": True,
            "team_replied_after": False,
            "state": STATE_CLOSED,
            "urgency_score": 6,
            "ai_summary": f"Courtesy closer from {asker_name} — no action needed.",
            "ai_suggested_action": "No action needed.",
            "analysis_source": "council_2p",
            "content_hash": hashlib.sha256(f"{mention_ts}|courtesy".encode("utf-8")).hexdigest()[:20],
            "ticket_refs": [],
            "age_hours": round(max(0.05, (now - float(mention_ts)) / 3600.0), 2),
            "commitment_kind": "",
            "commitment_due_ts": 0.0,
            "commitment_due_label": "",
            "commitment_phrase": "",
            "commitment_excerpt": "",
            **council_closed,
        }

    tagged_uids = set(re.findall(r"<@([A-Z0-9_]+)", mention_text))
    cotagged_team_names: list[str] = []
    for tuid in sorted(tagged_uids):
        if tuid == owner_uid:
            continue
        tu_prof = user_lookup.get(tuid) or {}
        if tu_prof.get("is_team") or tu_prof.get("is_qa_team"):
            cotagged_team_names.append(str(tu_prof.get("real_name") or tu_prof.get("username") or tuid))

    # Strict Primary vs Secondary Distinction per Rithvik:
    # - Secondary (`secondary_fyi`): Owner is CC'd as an FYI (`cc: @Rithvik`, `FYI @Rithvik`) OR message has zero question/notify/action request!
    # - Primary (`primary_ask`): Owner is in the addressed recipient list (NOT in `cc:`) AND a question is asked OR asked to notify/let us know/assign/confirm/approve!
    is_cc_fyi = _is_owner_in_cc_clause(mention_text, owner_uid, owner_tokens) or bool(_CC_FYI_RE.search(mention_text) and "?" not in mention_text)
    is_mass_broadcast = len(tagged_uids) >= 8 and "?" not in mention_text
    has_primary_ask = bool(_PRIMARY_ASK_RE.search(mention_text)) and not is_cc_fyi and not is_mass_broadcast
    if ambient_watchlist_hit and not direct_tag and not team_tag:
        ask_tier = "watchlist_fire"
    else:
        ask_tier = "primary_ask" if (direct_tag and has_primary_ask) else "secondary_fyi"

    owner_reaction_names: set[str] = set()
    reaction_targets = [ordered[0]] + ordered[mention_idx:]
    seen_rx_msg_ts: set[str] = set()
    for cm in reaction_targets:
        cm_ts_key = str(cm.get("ts") or "")
        if cm_ts_key in seen_rx_msg_ts:
            continue
        seen_rx_msg_ts.add(cm_ts_key)
        # Reactions on the owner's own message are usually others reacting to owner, not owner acting on asker
        if str(cm.get("user") or "") == owner_uid and cm is not mention_msg:
            continue
        for rx in (cm.get("reactions") or []):
            if owner_uid in (rx.get("users") or []):
                rx_name = str(rx.get("name") or "").strip().split("::")[0]
                if rx_name:
                    owner_reaction_names.add(rx_name)

    owner_reacted = bool(owner_reaction_names)
    owner_completion_reacted = any(_COMPLETION_REACTION_RE.match(rn) for rn in owner_reaction_names)
    owner_ack_reacted = any(_ACK_REACTION_RE.match(rn) for rn in owner_reaction_names)
    # A concrete deliverable ("share the slide", "send the doc") or explicit `?` question needs either a text reply
    # OR an explicit completion checkmark (`✅` / `done` / `approved` / `lgtm`). A bare `👍` (`+1`) on "can you share the slide"
    # means "will do", NOT "done"! Conversely, for approval/review/FYI pings without `?` or deliverable verbs
    # (e.g. "please approve both MRs"), either `✅` OR `👍` confirms action taken.
    needs_written_or_checkmark = bool(
        "?" in mention_text
        or _DELIVERABLE_REQUEST_RE.search(mention_text)
    )
    reacted_sufficient = bool(
        owner_completion_reacted
        or ((owner_ack_reacted or owner_reacted) and not needs_written_or_checkmark)
    )

    owner_replied_after = asker_id == owner_uid
    team_substantive_reply: Optional[dict[str, Any]] = None
    team_investigating_reply: Optional[dict[str, Any]] = None
    peer_substantive_reply: Optional[dict[str, Any]] = None
    peer_investigating_reply: Optional[dict[str, Any]] = None
    followup_unanswered = False

    for msg in ordered[mention_idx + 1 :]:
        uid = str(msg.get("user") or "").strip()
        txt = str(msg.get("text") or "").strip()
        if not uid or not txt:
            continue
        if uid == owner_uid:
            owner_replied_after = True
            followup_unanswered = False
            continue
        re_direct, _ = _mentions_owner_or_team(txt, owner_uid, owner_tokens, team_group_keywords, is_direct_dm=is_dm)
        if (owner_replied_after or reacted_sufficient) and re_direct and _PRIMARY_ASK_RE.search(txt) and not _is_owner_in_cc_clause(txt, owner_uid, owner_tokens):
            later_rx_names = {
                str(rx.get("name") or "").strip().split("::")[0]
                for rx in (msg.get("reactions") or [])
                if owner_uid in (rx.get("users") or [])
            }
            later_done = any(_COMPLETION_REACTION_RE.match(rn) for rn in later_rx_names if rn) or (
                bool(later_rx_names) and "?" not in txt and not _DELIVERABLE_REQUEST_RE.search(txt)
            )
            if not later_done:
                owner_replied_after = False
                followup_unanswered = True

        uprof = user_lookup.get(uid) or {}
        from_team = bool(uprof.get("is_team") or uprof.get("is_qa_team"))
        has_artifact = bool(_ARTIFACT_RE.search(txt))
        has_res = bool(_RESOLUTION_RE.search(txt))
        is_inv = bool(_INVESTIGATING_RE.search(txt)) and not has_res
        substantive = (len(txt) >= 32 and not txt.endswith("?")) and (has_res or has_artifact or len(txt) >= 75)

        if from_team:
            if substantive:
                team_substantive_reply = msg
            elif is_inv or len(txt) >= 15:
                team_investigating_reply = msg
        elif uid != asker_id:
            if substantive:
                peer_substantive_reply = msg
            elif is_inv:
                peer_investigating_reply = msg
        elif uid == asker_id and has_res and not txt.endswith("?"):
            peer_substantive_reply = msg

    mention_epoch = float(mention_ts)
    age_hours = max(0.05, (now - mention_epoch) / 3600.0)
    combined_blob = " ".join(str(m.get("text") or "") for m in ordered[:8])
    urgency_hits = len(_HIGH_URGENCY_RE.findall(combined_blob))
    tickets = sorted({m.group(1).upper() for m in _TICKET_EXTRACT_RE.finditer(combined_blob)})
    is_war_room = bool(re.match(r"^(?:dit|con|inc|sev|p0|p1)-", channel_name, re.IGNORECASE))

    if (owner_replied_after or reacted_sufficient) and not followup_unanswered:
        state = STATE_CLOSED
    elif team_substantive_reply is not None or peer_substantive_reply is not None:
        # Answered by your team or peer SME -> Ready for +1 ACK (Green)
        state = STATE_NEEDS_ACK
    elif ask_tier in ("secondary_fyi", "watchlist_fire"):
        # Secondary FYI or ambient watchlist escalation -> YELLOW/Amber watch ring (never false-positive Primary RED!)
        state = STATE_WAITING_TEAM
    elif team_investigating_reply is not None or peer_investigating_reply is not None:
        state = STATE_WAITING_TEAM
    elif cotagged_team_names and age_hours <= 36.0 and sender_persona not in (PERSONA_LEADERSHIP, PERSONA_PEER):
        # Co-tagged with a Team DRI on a junior engineer ping (<36h) -> With Team DRI;
        # Note: if a Lead or Peer (`leadership` / `peer`) tags you directly with a request/question, mark RED!
        state = STATE_WAITING_TEAM
    else:
        # Primary Ask: Direct recipient list + question or asked to notify/confirm/share/assign/approve -> Primary Red!
        state = STATE_UNRESOLVED

    if state == STATE_UNRESOLVED:
        p_bonus = 7.0 if sender_persona == PERSONA_LEADERSHIP else (5.0 if sender_persona == PERSONA_PEER else 0.0)
        score = 72.0 + p_bonus + (6.0 if (is_war_room or tickets) else 0.0) + (4.0 if is_dm else 0.0)
        score += min(7.0, urgency_hits * 2.0) + min(5.0, math.log1p(age_hours) * 1.3)
        urgency = min(98, max(68, int(round(score))))
    elif state == STATE_WAITING_TEAM:
        base_w = 42.0 if ask_tier == "secondary_fyi" else (55.0 if ask_tier == "watchlist_fire" else 50.0)
        score = base_w + (6.0 if sender_persona == PERSONA_LEADERSHIP else 0.0) + min(8.0, urgency_hits * 1.8) + min(7.0, math.log1p(age_hours) * 1.4)
        urgency = min(67, max(38, int(round(score))))
    elif state == STATE_NEEDS_ACK:
        score = 22.0 + (5.0 if sender_persona == PERSONA_LEADERSHIP else 0.0) + min(9.0, urgency_hits * 1.6) + min(6.0, math.log1p(age_hours) * 1.2)
        urgency = min(42, max(18, int(round(score))))
    else:
        urgency = 8

    best_res = team_substantive_reply or peer_substantive_reply or team_investigating_reply or (ordered[-1] if len(ordered) > 1 else None)
    latest_resp_id = str((best_res or {}).get("user") or "")
    latest_resp_name = known_names.get(latest_resp_id, "") if latest_resp_id else ""
    latest_resp_team = bool((user_lookup.get(latest_resp_id) or {}).get("is_team") or (user_lookup.get(latest_resp_id) or {}).get("is_qa_team")) if latest_resp_id else False
    latest_reply_ts = str(ordered[-1].get("ts") or mention_ts)

    q_exc = _humanize_slack_text(mention_text or str(ordered[0].get("text") or ""), owner_uid, owner_first, known_names, 280)
    r_exc = (
        _humanize_slack_text(str(best_res.get("text") or ""), owner_uid, owner_first, known_names, 280)
        if best_res and best_res is not mention_msg
        else ""
    )

    persona_tag = (
        f"Leadership ({asker_title or 'Exec/PM/EM'})"
        if sender_persona == PERSONA_LEADERSHIP
        else (f"Senior Peer ({asker_title or 'Principal/Staff'})" if sender_persona == PERSONA_PEER else "Engineering")
    )
    if state == STATE_UNRESOLVED:
        summary = f"Primary Ask [{persona_tag}] from {asker_name} in #{channel_name} ({age_hours:.1f}h ago) — question or notify/action requested."
        suggested = "Reply directly with decision/ETA or delegate to a named DRI."
    elif state == STATE_WAITING_TEAM:
        if ask_tier == "watchlist_fire":
            summary = f"Watchlist Signal in #{channel_name} ({age_hours:.1f}h ago) — unaddressed failure, escalation, or pending review."
            suggested = "Verify DRI ownership in Slack or dismiss once triaged."
        elif ask_tier == "secondary_fyi":
            summary = f"Secondary CC/FYI [{persona_tag}] from {asker_name} — looped in for awareness (no direct question to you)."
            suggested = "Read for context or dismiss locally; optional 👍 if helpful."
        else:
            dri = latest_resp_name or (", ".join(cotagged_team_names[:2]) if cotagged_team_names else "Team DRI")
            summary = f"Active with {dri} [{persona_tag} ping] ({age_hours:.1f}h ago) — awaiting final verification."
            suggested = f"Let {dri} close out, or step in if SLA is tight."
    elif state == STATE_NEEDS_ACK:
        resolver = f"{latest_resp_name} (Team)" if latest_resp_team else (latest_resp_name or "Colleague")
        summary = f"Answered by {resolver} after {asker_name}'s ping — ready for your 1-click +1 / ACK."
        suggested = f"Tap 👍 +1 ACK confirming {resolver}'s resolution."
    else:
        summary = f"Closed — replied or acknowledged after {asker_name}'s ping."
        suggested = "No action needed."

    is_slack_back_and_forth = (len(ordered) >= 3 and not owner_replied_after and direct_tag)
    council = run_two_person_council(
        source="slack",
        state=state,
        ask_tier=ask_tier,
        sender_persona=sender_persona,
        sender_name=asker_name,
        channel_or_subject=channel_name,
        text_excerpt=q_exc,
        urgency_score=urgency,
        age_hours=age_hours,
        ticket_refs=tickets,
        team_replied=bool(team_substantive_reply or team_investigating_reply),
        is_broadcast=False,
        is_back_and_forth=is_slack_back_and_forth,
    )

    participants = {str(m.get("user") or "") for m in ordered if m.get("user")}
    rx_sig = ",".join(sorted(owner_reaction_names))
    content_sig = hashlib.sha256(f"{mention_ts}|{latest_reply_ts}|{len(ordered)}|{state}|{sender_persona}|{rx_sig}".encode("utf-8")).hexdigest()[:20]

    # Scan thread messages (newest first) for soft promises / follow-up commitments ("I'll send", "early next week", etc.)
    commit_meta: dict[str, Any] = {
        "commitment_kind": "",
        "commitment_due_ts": 0.0,
        "commitment_due_label": "",
        "commitment_phrase": "",
        "commitment_excerpt": "",
    }
    for cm in reversed(ordered):
        cm_uid = str(cm.get("user") or "").strip()
        if not cm_uid or cm.get("bot_id"):
            continue
        cm_txt = _humanize_slack_text(str(cm.get("text") or ""), owner_uid, owner_first, known_names, 220)
        sig = extract_commitment_signal(cm_txt, by_owner=(cm_uid == owner_uid), now_ts=now)
        if sig is not None:
            # If the owner promised a follow-up ("owed_by_me") and hasn't posted a resolution after that promise, keep visible in YELLOW!
            cm_ts = float(cm.get("ts") or 0.0)
            resolved_after_promise = any(
                float(later.get("ts") or 0.0) > cm_ts
                and str(later.get("user") or "") == owner_uid
                and (_RESOLUTION_RE.search(str(later.get("text") or "")) or _ARTIFACT_RE.search(str(later.get("text") or "")))
                for later in ordered
            )
            if not resolved_after_promise:
                commit_meta = {
                    "commitment_kind": sig["commitment_kind"],
                    "commitment_due_ts": sig["commitment_due_ts"],
                    "commitment_due_label": sig["commitment_due_label"],
                    "commitment_phrase": sig["commitment_phrase"],
                    "commitment_excerpt": sig["commitment_excerpt"],
                }
                if state == STATE_CLOSED and sig["commitment_kind"] == "owed_by_me":
                    state = STATE_WAITING_TEAM
                    urgency = max(urgency, 52)
                    council["council_color"] = COUNCIL_COLOR_YELLOW
                    council["council_priority"] = "MED"
                    summary = f"Commitment Owed by You (due {sig['commitment_due_label']}) — \"{sig['commitment_excerpt'][:95]}\""
                    suggested = f"Follow up before {sig['commitment_due_label']} or pin to ☀ Smriti with 1 click."
            break

    # When `mention_msg` was authored by owner in a DM commitment, attribute counterpart cleanly (including Leadership persona!)
    if asker_id == owner_uid:
        other_uid = next(
            (str(m.get("user") or "") for m in ordered if m.get("user") and str(m.get("user")) != owner_uid),
            dm_peer_uid if (dm_peer_uid and dm_peer_uid != owner_uid) else "",
        )
        if other_uid:
            asker_id = other_uid
            other_prof = user_lookup.get(other_uid) or {}
            asker_name = known_names.get(other_uid) or other_uid
            asker_title = str(other_prof.get("title") or "")
            sender_persona = str(
                other_prof.get("persona")
                or infer_sender_persona(
                    title=asker_title,
                    username=str(other_prof.get("username") or ""),
                    email_addr=str(other_prof.get("email") or ""),
                    real_name=asker_name,
                )
            )
            if commit_meta.get("commitment_kind") == "owed_by_me":
                ask_tier = "commitment_owed"

    return {
        "source": "slack",
        "thread_ts": str(ordered[0].get("ts") or mention_ts),
        "mention_ts": mention_ts,
        "asker_id": asker_id,
        "asker_name": asker_name,
        "asker_title": asker_title,
        "sender_persona": sender_persona,
        "ask_tier": ask_tier,
        "question_excerpt": q_exc,
        "latest_reply_ts": latest_reply_ts,
        "latest_responder_id": latest_resp_id,
        "latest_responder_name": latest_resp_name,
        "latest_responder_team": latest_resp_team,
        "latest_reply_excerpt": r_exc,
        "reply_count": max(0, len(ordered) - 1),
        "participant_count": max(1, len(participants)),
        "owner_replied_after": owner_replied_after or reacted_sufficient,
        "team_replied_after": bool(team_substantive_reply or team_investigating_reply),
        "state": state,
        "urgency_score": urgency,
        "ai_summary": summary,
        "ai_suggested_action": suggested,
        "analysis_source": "council_2p",
        "content_hash": content_sig,
        "ticket_refs": tickets,
        "age_hours": round(age_hours, 2),
        **commit_meta,
        **council,
    }


# ── Pure-Stdlib Gmail OAuth2 Scanner (`To:` Specific Ask vs `Cc:` FYI) ────────

def _get_gmail_access_token() -> Optional[str]:
    """Refresh & return a live Gmail OAuth2 access token from `~/.gmail-mcp/` (if present on Mac)."""
    creds_p = Path.home() / ".gmail-mcp" / "credentials.json"
    keys_p = Path.home() / ".gmail-mcp" / "gcp-oauth.keys.json"
    if not (creds_p.exists() and keys_p.exists()):
        return None
    try:
        keys_obj = json.loads(keys_p.read_text(encoding="utf-8"))
        client_info = keys_obj[next(iter(keys_obj))]
        creds_data = json.loads(creds_p.read_text(encoding="utf-8"))
        refresh_tok = creds_data.get("refresh_token")
        if not refresh_tok:
            return creds_data.get("access_token")
        ctx = _build_ssl_context()
        form = urllib.parse.urlencode({
            "client_id": client_info["client_id"],
            "client_secret": client_info["client_secret"],
            "refresh_token": refresh_tok,
            "grant_type": "refresh_token",
        }).encode("utf-8")
        req = urllib.request.Request(client_info.get("token_uri", "https://oauth2.googleapis.com/token"), data=form, method="POST")
        with urllib.request.urlopen(req, context=ctx, timeout=10.0) as resp:
            tok_j = json.loads(resp.read().decode("utf-8"))
            return str(tok_j.get("access_token") or "")
    except Exception as exc:
        logger.debug("Gmail OAuth token unavailable: %s", exc)
        return None


def classify_email_thread(
    *,
    owner_email: str,
    owner_handle: str,
    team_handles: set[str],
    leadership_handles: set[str],
    peer_handles: Optional[set[str]] = None,
    thread_id: str,
    messages: list[dict[str, Any]],
    now_ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Classify a Gmail thread into Primary Specific Ask (`To:`), Secondary FYI (`Cc:`), Answered (`+1 ACK`), or `CLOSED`."""
    now = now_ts if now_ts is not None else time.time()
    if not messages:
        return None

    owner_em = (owner_email or "").strip().lower()
    owner_loc = (owner_handle or (owner_em.split("@", 1)[0] if "@" in owner_em else "")).strip().lower()

    parsed_msgs: list[dict[str, Any]] = []
    for m in messages:
        hdrs = {str(h.get("name") or "").lower(): str(h.get("value") or "") for h in ((m.get("payload") or {}).get("headers") or [])}
        frm_raw = hdrs.get("from", "")
        frm_name, frm_addr = email.utils.parseaddr(frm_raw)
        frm_addr = frm_addr.lower().strip()
        if _AUTOMATED_EMAIL_RE.search(frm_addr) and len(messages) == 1:
            # Skip pure automated no-reply single-message blasts (Workday, noreply, Jira bot spam)
            return None
        ts_ms = int(m.get("internalDate") or 0)
        ts_sec = (ts_ms / 1000.0) if ts_ms > 0 else now
        parsed_msgs.append({
            "id": str(m.get("id") or ""),
            "ts": ts_sec,
            "from_name": (frm_name or frm_addr.split("@", 1)[0] or "Sender").strip('" '),
            "from_email": frm_addr,
            "to": hdrs.get("to", ""),
            "cc": hdrs.get("cc", ""),
            "subject": hdrs.get("subject", "(No Subject)"),
            "snippet": str(m.get("snippet") or "").strip(),
        })

    parsed_msgs.sort(key=lambda x: x["ts"])

    def _is_owner_addr(addr_str: str) -> bool:
        lo = addr_str.lower()
        return bool((owner_em and owner_em in lo) or (owner_loc and len(owner_loc) >= 3 and f"{owner_loc}@" in lo))

    # Find latest message NOT sent by owner
    inbound_idx = -1
    for idx, pm in enumerate(parsed_msgs):
        if not _is_owner_addr(pm["from_email"]):
            inbound_idx = idx
    if inbound_idx < 0:
        return None

    first_inbound = next((pm for pm in parsed_msgs if not _is_owner_addr(pm["from_email"])), parsed_msgs[0])
    latest_msg = parsed_msgs[-1]
    owner_sent_last = _is_owner_addr(latest_msg["from_email"])
    owner_ever_replied = any(_is_owner_addr(pm["from_email"]) for pm in parsed_msgs)

    # Determine whether owner was in `To:` (specific recipient) vs `Cc:` (secondary FYI)
    in_to = any(_is_owner_addr(pm["to"]) for pm in parsed_msgs if not _is_owner_addr(pm["from_email"]))
    in_cc = any(_is_owner_addr(pm["cc"]) for pm in parsed_msgs if not _is_owner_addr(pm["from_email"]))
    recipient_role = "to" if in_to else ("cc" if in_cc else "group/bcc")

    # Count recipient fan-out on `To:` line (>5 explicit recipients on a 1-msg email = group blast unless owner is named)
    to_fanout = max((pm["to"].count("@") for pm in parsed_msgs if not _is_owner_addr(pm["from_email"])), default=1)
    owner_first_tok = owner_loc.split(".")[0] if owner_loc else ""
    body_names_owner = bool(
        (owner_loc and len(owner_loc) >= 4 and re.search(rf"\b{re.escape(owner_loc)}\b", f"{first_inbound['snippet']} {latest_msg['snippet']}", re.IGNORECASE))
        or (owner_first_tok and len(owner_first_tok) >= 4 and re.search(rf"\b(?:hi|hey|hello|dear|@)\s+{re.escape(owner_first_tok)}\b", f"{first_inbound['snippet']} {latest_msg['snippet']}", re.IGNORECASE))
    )

    subj = first_inbound["subject"]
    combined_snip = f"{subj} {first_inbound['snippet']} {latest_msg['snippet']}"
    has_ask = bool(_PRIMARY_ASK_RE.search(combined_snip))
    tickets = sorted({m.group(1).upper() for m in _TICKET_EXTRACT_RE.finditer(combined_snip)})

    # Detect IT announcements, ServiceNow digests, IP/HR portals, weekly status blasts, & broad group announcements
    is_service_sender = bool(_BROADCAST_OR_SERVICE_SENDER_RE.search(f"{first_inbound['from_email']} {first_inbound['from_name']}"))
    is_broadcast_copy = bool(_BROADCAST_SALUTATION_OR_SUBJECT_RE.search(combined_snip))
    is_mass_to_blast = (len(parsed_msgs) == 1 and to_fanout >= 6 and not body_names_owner)
    is_broadcast = (
        recipient_role == "group/bcc"
        or is_service_sender
        or (len(parsed_msgs) == 1 and is_broadcast_copy and not body_names_owner)
        or is_mass_to_blast
    )

    # Detect active multi-message back-and-forth threads where Rithvik is a participant, hasn't replied yet, and input helps!
    unique_senders = {pm["from_email"] for pm in parsed_msgs if pm["from_email"]}
    is_back_and_forth = (
        len(parsed_msgs) >= 2
        and not owner_ever_replied
        and not is_service_sender
        and (in_to or in_cc)
        and (has_ask or len(unique_senders) >= 2 or len(parsed_msgs) >= 3 or bool(tickets))
    )

    # Did a team member or peer reply AFTER the initial inbound ask?
    team_replied = False
    peer_replied = False
    latest_responder = ""
    for pm in parsed_msgs[1:]:
        if _is_owner_addr(pm["from_email"]):
            continue
        f_loc = pm["from_email"].split("@", 1)[0]
        if _is_in_handle_set(f_loc, pm["from_email"], pm["from_name"], team_handles):
            team_replied = True
            latest_responder = pm["from_name"]
        elif pm["from_email"] != first_inbound["from_email"]:
            peer_replied = True
            latest_responder = pm["from_name"]

    sender_persona = infer_sender_persona(
        title=first_inbound["from_name"],
        username=first_inbound["from_email"].split("@", 1)[0],
        email_addr=first_inbound["from_email"],
        real_name=first_inbound["from_name"],
        leadership_handles=leadership_handles,
        peer_handles=peer_handles,
    )

    age_hours = max(0.05, (now - first_inbound["ts"]) / 3600.0)
    if is_broadcast and not is_back_and_forth:
        ask_tier = "secondary_fyi"
    elif is_back_and_forth and (in_to or (in_cc and (sender_persona == PERSONA_LEADERSHIP or has_ask or len(parsed_msgs) >= 3))):
        ask_tier = "primary_ask"
    elif recipient_role == "to" and has_ask and not is_broadcast:
        ask_tier = "primary_ask"
    else:
        ask_tier = "secondary_fyi"

    if owner_sent_last:
        state = STATE_CLOSED
    elif is_broadcast and not is_back_and_forth:
        state = STATE_WAITING_TEAM
    elif is_back_and_forth and ask_tier == "primary_ask" and not (team_replied and _RESOLUTION_RE.search(latest_msg["snippet"])):
        state = STATE_UNRESOLVED
    elif team_replied or (peer_replied and _RESOLUTION_RE.search(latest_msg["snippet"])):
        state = STATE_NEEDS_ACK
    elif ask_tier == "secondary_fyi":
        state = STATE_WAITING_TEAM
    else:
        state = STATE_UNRESOLVED

    urg_hits = len(_HIGH_URGENCY_RE.findall(combined_snip))
    if state == STATE_UNRESOLVED:
        urgency = min(97, max(72, int(round(72 + (8 if sender_persona == PERSONA_LEADERSHIP else 0) + (5 if is_back_and_forth else 0) + min(10, urg_hits * 2.5) + min(5, math.log1p(age_hours) * 1.3)))))
    elif is_broadcast:
        urgency = min(34, max(16, int(round(20 + min(8, urg_hits * 1.5)))))
    elif state == STATE_WAITING_TEAM:
        urgency = min(66, max(36, int(round(42 + (6 if sender_persona == PERSONA_LEADERSHIP else 0) + min(9, urg_hits * 2.0)))))
    elif state == STATE_NEEDS_ACK:
        urgency = min(42, max(20, int(round(24 + min(8, urg_hits * 1.8)))))
    else:
        urgency = 8

    if state == STATE_UNRESOLVED and is_back_and_forth:
        summary = f"Active {len(parsed_msgs)}-msg back-and-forth thread (started by {first_inbound['from_name']}) — you haven't weighed in yet and your input can unblock."
        suggested = "Open thread in Gmail and provide executive/QA input."
    elif state == STATE_UNRESOLVED:
        summary = f"Personal To: ask from {first_inbound['from_name']} ({age_hours:.1f}h ago) — direct response/input requested."
        suggested = "Open in Gmail and reply directly."
    elif is_broadcast:
        summary = f"Broadcast / service update from {first_inbound['from_name']} — informational only (no personal reply expected)."
        suggested = "Skim if relevant or mark Done."
    elif state == STATE_WAITING_TEAM:
        summary = f"Secondary ({recipient_role.upper().strip()}) email from {first_inbound['from_name']} — FYI / awareness thread."
        suggested = "Review for awareness or dismiss locally."
    elif state == STATE_NEEDS_ACK:
        summary = f"Replied by {latest_responder or 'teammate'} on thread — ready for quick +1 or archive."
        suggested = "Confirm in Gmail or dismiss from radar."
    else:
        summary = "You sent the latest reply on this email thread."
        suggested = "No action needed."

    council = run_two_person_council(
        source="email",
        state=state,
        ask_tier=ask_tier,
        sender_persona=sender_persona,
        sender_name=first_inbound["from_name"],
        channel_or_subject=subj,
        text_excerpt=latest_msg["snippet"] or subj,
        urgency_score=urgency,
        age_hours=age_hours,
        ticket_refs=tickets,
        team_replied=team_replied,
        is_broadcast=is_broadcast,
        is_back_and_forth=is_back_and_forth,
    )

    email_commit: dict[str, Any] = {
        "commitment_kind": "",
        "commitment_due_ts": 0.0,
        "commitment_due_label": "",
        "commitment_phrase": "",
        "commitment_excerpt": "",
    }
    if not is_broadcast:
        for pm in reversed(parsed_msgs):
            esig = extract_commitment_signal(pm["snippet"], by_owner=_is_owner_addr(pm["from_email"]), now_ts=now)
            if esig is not None:
                email_commit = {
                    "commitment_kind": esig["commitment_kind"],
                    "commitment_due_ts": esig["commitment_due_ts"],
                    "commitment_due_label": esig["commitment_due_label"],
                    "commitment_phrase": esig["commitment_phrase"],
                    "commitment_excerpt": esig["commitment_excerpt"],
                }
                if state == STATE_CLOSED and esig["commitment_kind"] == "owed_by_me":
                    state = STATE_WAITING_TEAM
                    urgency = max(urgency, 50)
                    council["council_color"] = COUNCIL_COLOR_YELLOW
                    council["council_priority"] = "MED"
                    summary = f"Email Commitment Owed by You (due {esig['commitment_due_label']}) — \"{esig['commitment_excerpt'][:90]}\""
                    suggested = f"Send promised email follow-up before {esig['commitment_due_label']} or pin to ☀ Smriti."
                break

    return {
        "email_key": f"gmail:{thread_id}",
        "thread_id": thread_id,
        "subject": subj[:220],
        "sender_name": first_inbound["from_name"],
        "sender_email": first_inbound["from_email"],
        "sender_persona": sender_persona,
        "recipient_role": recipient_role.strip(),
        "ask_tier": ask_tier,
        "snippet": (latest_msg["snippet"] or first_inbound["snippet"])[:280],
        "latest_responder": latest_responder,
        "latest_responder_team": team_replied,
        "message_count": len(parsed_msgs),
        "received_ts": first_inbound["ts"],
        "age_hours": round(age_hours, 2),
        "state": state,
        "urgency_score": urgency,
        "ai_summary": summary,
        "ai_suggested_action": suggested,
        "ticket_refs": tickets,
        "permalink": f"https://mail.google.com/mail/u/0/#inbox/{thread_id}",
        **email_commit,
        **council,
    }


def _sweep_gmail_inbox(
    conn: sqlite3.Connection,
    cfg: dict[str, Any],
    lookback_days: int,
    now_ts: float,
) -> tuple[int, bool]:
    """Scan recent Gmail inbox threads if local Gmail OAuth credentials exist."""
    acc_tok = _get_gmail_access_token()
    if not acc_tok:
        return 0, False

    ctx = _build_ssl_context()
    days = max(1, min(14, lookback_days))
    query = f"in:inbox newer_than:{days}d -category:promotions -category:social -category:forums -from:noreply -from:no-reply"
    list_url = f"https://gmail.googleapis.com/gmail/v1/users/me/threads?maxResults={MAX_EMAIL_THREADS_PER_SWEEP}&q={urllib.parse.quote(query)}"

    try:
        req = urllib.request.Request(list_url, headers={"Authorization": f"Bearer {acc_tok}"})
        with urllib.request.urlopen(req, context=ctx, timeout=12.0) as resp:
            t_list = json.loads(resp.read().decode("utf-8")).get("threads") or []
    except Exception as exc:
        logger.debug("Gmail threads.list error: %s", exc)
        return 0, False

    existing_flags = {
        str(r[0]): (int(r[1] or 0), int(r[2] or 0))
        for r in conn.execute("SELECT email_key, manually_closed, ignored FROM radar_email_threads").fetchall()
    }
    team_handles = {str(h).strip().lower().lstrip("@") for h in (cfg.get("team_handles") or []) if str(h).strip()}
    lead_handles = {str(h).strip().lower().lstrip("@") for h in (cfg.get("leadership_handles") or []) if str(h).strip()}
    peer_handles = {str(h).strip().lower().lstrip("@") for h in (cfg.get("peer_handles") or []) if str(h).strip()}
    ignored_people = {str(h).strip().lower().lstrip("@") for h in (cfg.get("ignored_people_handles") or []) if str(h).strip()}
    team_handles -= ignored_people
    lead_handles -= ignored_people
    peer_handles -= ignored_people
    leads_and_peers_only = bool(cfg.get("leads_and_peers_only", False))
    # Enrich leadership & peer handles from Slack `radar_user_cache` titles so VP/Director/EM/PM & Principal/Staff emails automatically classify cleanly
    for u_row in conn.execute("SELECT username, email, title FROM radar_user_cache WHERE title != ''").fetchall():
        t_str = str(u_row[2] or "")
        if _LEADERSHIP_TITLE_RE.search(t_str):
            if u_row[0]:
                lead_handles.add(str(u_row[0]).strip().lower())
            if u_row[1]:
                lead_handles.add(str(u_row[1]).strip().lower())
        elif _PEER_TITLE_RE.search(t_str):
            if u_row[0]:
                peer_handles.add(str(u_row[0]).strip().lower())
            if u_row[1]:
                peer_handles.add(str(u_row[1]).strip().lower())
    owner_email = str(cfg.get("owner_email") or "")
    owner_handle = str(cfg.get("owner_handle") or "")

    def _fetch_one_thread(tid: str) -> Optional[dict[str, Any]]:
        t_url = (
            f"https://gmail.googleapis.com/gmail/v1/users/me/threads/{tid}"
            "?format=metadata&metadataHeaders=From&metadataHeaders=To&metadataHeaders=Cc&metadataHeaders=Subject"
        )
        r = urllib.request.Request(t_url, headers={"Authorization": f"Bearer {acc_tok}"})
        try:
            with urllib.request.urlopen(r, context=ctx, timeout=10.0) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception:
            return None

    fetched_threads: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_fetch_one_thread, str(t.get("id") or "")) for t in t_list if t.get("id")]
        for f in as_completed(futs):
            res = f.result()
            if res:
                fetched_threads.append(res)

    saved_keys: set[str] = set()
    for tobj in fetched_threads:
        tid = str(tobj.get("id") or "")
        cl = classify_email_thread(
            owner_email=owner_email,
            owner_handle=owner_handle,
            team_handles=team_handles,
            leadership_handles=lead_handles,
            peer_handles=peer_handles,
            thread_id=tid,
            messages=list(tobj.get("messages") or []),
            now_ts=now_ts,
        )
        if not cl:
            continue
        if ignored_people and _is_in_handle_set(
            cl["sender_email"].split("@", 1)[0], cl["sender_email"], cl["sender_name"], ignored_people
        ):
            continue
        if leads_and_peers_only and cl["sender_persona"] not in (PERSONA_LEADERSHIP, PERSONA_PEER):
            continue
        ekey = cl["email_key"]
        saved_keys.add(ekey)
        manual, is_ignored = existing_flags.get(ekey, (0, 0))
        if is_ignored:
            cl["state"] = STATE_CLOSED
            cl["urgency_score"] = 5
            cl["council_priority"] = "LOW"
            cl["council_color"] = COUNCIL_COLOR_BLUE
            cl["council_bucket"] = "misc"
            cl["council_consensus"] = "Ignored by Owner · Muted from Warning Graph"
            manual = 1
        elif manual:
            cl["state"] = STATE_CLOSED
            cl["urgency_score"] = 8
            cl["council_priority"] = "LOW"
            cl["council_color"] = COUNCIL_COLOR_GREEN
            cl["council_bucket"] = "misc"

        conn.execute(
            """
            INSERT INTO radar_email_threads (
                email_key, thread_id, subject, sender_name, sender_email, sender_persona,
                recipient_role, ask_tier, snippet, latest_responder, latest_responder_team,
                message_count, received_ts, state, urgency_score, council_priority, council_color,
                council_bucket, council_advocate, council_skeptic, council_consensus,
                ai_summary, ai_suggested_action, ticket_refs_json, permalink, manually_closed, ignored, updated_at,
                commitment_kind, commitment_due_ts, commitment_due_label, commitment_phrase, commitment_excerpt
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(email_key) DO UPDATE SET
                subject=excluded.subject, sender_name=excluded.sender_name, sender_persona=excluded.sender_persona,
                recipient_role=excluded.recipient_role, ask_tier=excluded.ask_tier, snippet=excluded.snippet,
                latest_responder=excluded.latest_responder, latest_responder_team=excluded.latest_responder_team,
                message_count=excluded.message_count, state=excluded.state, urgency_score=excluded.urgency_score,
                council_priority=excluded.council_priority, council_color=excluded.council_color,
                council_bucket=excluded.council_bucket,
                council_advocate=excluded.council_advocate, council_skeptic=excluded.council_skeptic,
                council_consensus=excluded.council_consensus, ai_summary=excluded.ai_summary,
                ai_suggested_action=excluded.ai_suggested_action, ticket_refs_json=excluded.ticket_refs_json,
                manually_closed=excluded.manually_closed, ignored=excluded.ignored, updated_at=excluded.updated_at,
                commitment_kind=excluded.commitment_kind, commitment_due_ts=excluded.commitment_due_ts,
                commitment_due_label=excluded.commitment_due_label, commitment_phrase=excluded.commitment_phrase,
                commitment_excerpt=excluded.commitment_excerpt
            """,
            (
                ekey, tid, cl["subject"], cl["sender_name"], cl["sender_email"], cl["sender_persona"],
                cl["recipient_role"], cl["ask_tier"], cl["snippet"], cl["latest_responder"],
                1 if cl["latest_responder_team"] else 0, cl["message_count"], cl["received_ts"],
                cl["state"], cl["urgency_score"], cl["council_priority"], cl["council_color"], cl["council_bucket"],
                cl["council_advocate"], cl["council_skeptic"], cl["council_consensus"],
                cl["ai_summary"], cl["ai_suggested_action"], json.dumps(cl["ticket_refs"]),
                cl["permalink"], manual, is_ignored, now_ts,
                str(cl.get("commitment_kind") or ""), float(cl.get("commitment_due_ts") or 0.0),
                str(cl.get("commitment_due_label") or ""), str(cl.get("commitment_phrase") or ""),
                str(cl.get("commitment_excerpt") or ""),
            ),
        )
    cutoff_sec = now_ts - (max(1, lookback_days) * 86400.0)
    conn.execute("DELETE FROM radar_email_threads WHERE received_ts < ?", (cutoff_sec,))
    if saved_keys:
        placeholders = ",".join("?" for _ in saved_keys)
        conn.execute(f"DELETE FROM radar_email_threads WHERE manually_closed = 0 AND ignored = 0 AND email_key NOT IN ({placeholders})", tuple(saved_keys))
    return len(saved_keys), True


# ── Unified 3-Hour Slack + Email Sweep ────────────────────────────────────────

def _send_macos_alert(new_red_count: int, top_channel: str) -> None:
    if new_red_count <= 0 or sys.platform != "darwin":
        return
    if not load_user_config().get("desktop_notifications", True):
        return
    try:
        subprocess.run(
            [
                "terminal-notifier",
                "-title",
                f"🐇 Mirchi · {new_red_count} Primary Ask{'s' if new_red_count != 1 else ''}",
                "-message",
                f"Top ask in {top_channel} — click Mirchi chili icon in menu bar.",
                "-sound",
                "Glass",
            ],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def run_sweep(
    *,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    force_full: bool = False,
    trigger_source: str = "manual",
    db_path: Optional[Path] = None,
    slack_token: Optional[str] = None,
    slack_rnd_token: Optional[str] = None,
    api_get: Callable[..., dict[str, Any]] = slack_api_get,
) -> dict[str, Any]:
    if not _scan_lock.acquire(blocking=False):
        return {"status": "already_running", "scan_state": dict(_scan_state)}

    t0 = time.time()
    started_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _scan_state.update({
        "running": True,
        "phase": "discover",
        "phase_label": "Discovering Slack channels, DMs & @mentions…",
        "progress_pct": 8,
        "channels_checked": 0,
        "threads_evaluated": 0,
        "last_started_at": started_iso,
        "last_trigger": trigger_source,
        "last_error": None,
    })

    try:
        target_db = ensure_radar_db(db_path)
        tok = slack_token if slack_token is not None else keychain_get(KEYCHAIN_SERVICE_SLACK)
        if not tok:
            _scan_state["running"] = False
            return {"status": "needs_onboarding", "error": "Connect your Slack token in Mirchi Setup first."}
        rnd_tok = (slack_rnd_token if slack_rnd_token is not None else keychain_get(KEYCHAIN_SERVICE_SLACK_RND)).strip()
        if rnd_tok == tok:
            rnd_tok = ""

        cfg = load_user_config()
        uid = str(cfg.get("owner_slack_uid") or "").strip()
        if not uid or not cfg.get("owner_email"):
            ident = verify_slack_token(tok, api_get=api_get)
            if ident.get("ok"):
                uid = ident["user_id"]
                cfg = save_user_config({
                    "owner_slack_uid": uid,
                    "owner_name": ident["real_name"],
                    "owner_handle": ident["username"],
                    "owner_email": ident.get("email") or cfg.get("owner_email", ""),
                    "workspace_url": ident["workspace_url"],
                })
            elif not uid:
                raise RuntimeError(f"Slack token rejected: {ident.get('error')}")
        if rnd_tok and not cfg.get("rnd_workspace_url"):
            rnd_ident = verify_slack_token(rnd_tok, api_get=api_get)
            if rnd_ident.get("ok") and rnd_ident.get("workspace_url"):
                cfg = save_user_config({"rnd_workspace_url": rnd_ident["workspace_url"]})

        team_handles = {str(h).strip().lower().lstrip("@") for h in (cfg.get("team_handles") or []) if str(h).strip()}
        lead_handles = {str(h).strip().lower().lstrip("@") for h in (cfg.get("leadership_handles") or []) if str(h).strip()}
        peer_handles = {str(h).strip().lower().lstrip("@") for h in (cfg.get("peer_handles") or []) if str(h).strip()}
        ignored_people = {str(h).strip().lower().lstrip("@") for h in (cfg.get("ignored_people_handles") or []) if str(h).strip()}
        team_handles -= ignored_people
        lead_handles -= ignored_people
        peer_handles -= ignored_people
        leads_and_peers_only = bool(cfg.get("leads_and_peers_only", False))
        monitored_channels_cfg = parse_monitored_channels(cfg.get("monitored_channels"))
        monitor_all_channels = ("ALL" in monitored_channels_cfg)
        explicit_channel_names = {c.lstrip("#").lower() for c in monitored_channels_cfg if c != "ALL"}
        watchlist_cfg = parse_watchlist_channels(cfg.get("high_prio_watchlist"))
        ambient_watchlist_fires = bool(cfg.get("ambient_watchlist_fires", True))
        watchlist_ids = {w["id"] for w in watchlist_cfg if w.get("id")}
        watchlist_names = {w["name"] for w in watchlist_cfg if w.get("name")}
        team_kw = tuple(
            str(k).strip()
            for k in (cfg.get("team_group_keywords") or [])
            if str(k).strip() and str(k).strip().lower() not in ("all", "*")
        )
        prio_kw = tuple(str(k).strip().lower() for k in (cfg.get("priority_channel_keywords") or DEFAULT_PRIORITY_KEYWORDS))
        ws_url = str(cfg.get("workspace_url") or "https://slack.com").rstrip("/")
        rnd_ws_url = str(cfg.get("rnd_workspace_url") or "https://acme-rnd.slack.com").rstrip("/")
        ws_tokens: dict[str, str] = {"global": tok}
        if rnd_tok:
            ws_tokens["rnd"] = rnd_tok
        ws_urls: dict[str, str] = {"global": ws_url, "rnd": rnd_ws_url}
        cutoff_sec = t0 - (max(1, lookback_days) * 86400.0)
        cutoff_ms = int(cutoff_sec * 1000)

        known_vip_uids: set[str] = set()
        known_vip_handles: set[str] = set(lead_handles) | set(peer_handles)
        with closing(sqlite3.connect(str(target_db), timeout=15.0)) as conn:
            conn.row_factory = sqlite3.Row
            watermarks = {str(r["channel_id"]): int(r["updated_ms"] or 0) for r in conn.execute("SELECT channel_id, updated_ms FROM radar_channel_watermarks").fetchall()}
            existing_rows = {str(r["thread_key"]): dict(r) for r in conn.execute("SELECT * FROM radar_threads").fetchall()}
            prev_red_keys = {k for k, v in existing_rows.items() if v.get("state") == STATE_UNRESOLVED}
            for uc in conn.execute("SELECT user_id, username, email, real_name, title FROM radar_user_cache").fetchall():
                u_persona = infer_sender_persona(
                    title=str(uc["title"] or ""),
                    username=str(uc["username"] or ""),
                    email_addr=str(uc["email"] or ""),
                    real_name=str(uc["real_name"] or ""),
                    leadership_handles=lead_handles,
                    peer_handles=peer_handles,
                )
                if u_persona in (PERSONA_LEADERSHIP, PERSONA_PEER):
                    if uc["user_id"]:
                        known_vip_uids.add(str(uc["user_id"]))
                    if uc["username"]:
                        known_vip_handles.add(str(uc["username"]).strip().lower())

        # When `monitored_channels` is `"ALL"`, also query `search.messages` (best-effort if `search:read` scope is present)
        # so ANY channel across configured workspaces where `<@uid>` was tagged — even non-member public channels or page-5+ channels — is captured!
        pinged_channels_from_search: dict[str, dict[str, Any]] = {}
        if monitor_all_channels and uid:
            after_date = (datetime.fromtimestamp(cutoff_sec, tz=timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
            for ws_key, ws_tok in ws_tokens.items():
                s_resp = api_get(
                    ws_tok,
                    "search.messages",
                    {"query": f"<@{uid}> after:{after_date}", "sort": "timestamp", "sort_dir": "desc", "count": "80"},
                )
                if s_resp.get("ok"):
                    for sm in ((s_resp.get("messages") or {}).get("matches") or []):
                        ch_info = sm.get("channel") or {}
                        sc_id = str(ch_info.get("id") or "").strip()
                        if not sc_id:
                            continue
                        sc_name = str(ch_info.get("name") or sc_id).strip()
                        is_im = bool(ch_info.get("is_im"))
                        is_mpim = bool(ch_info.get("is_mpim"))
                        is_priv = bool(ch_info.get("is_private"))
                        sc_type = "im" if is_im else ("mpim" if is_mpim else ("private_channel" if is_priv else "public_channel"))
                        pinged_channels_from_search[sc_id] = {
                            "id": sc_id,
                            "name": sc_name,
                            "updated": int(float(sm.get("ts") or t0) * 1000),
                            "_ctype": sc_type,
                            "_ws": ws_key,
                            "user": str(ch_info.get("user") or ""),
                            "priority": 0.95 if is_im else 0.0,
                        }

        all_convs: list[dict[str, Any]] = []
        max_pages_by_type = {"public_channel": 4, "private_channel": 4, "im": 15, "mpim": 12}

        def _list_convs_of_type(ws_key: str, ws_tok: str, ct: str) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            cur = ""
            for _ in range(max_pages_by_type[ct]):
                p_args = {"types": ct, "exclude_archived": "true", "limit": "200"}
                if cur:
                    p_args["cursor"] = cur
                r_page = api_get(ws_tok, "users.conversations", p_args)
                if not r_page.get("ok"):
                    break
                for c_obj in r_page.get("channels") or []:
                    cp = dict(c_obj)
                    cp["_ctype"] = ct
                    cp["_ws"] = ws_key
                    out.append(cp)
                cur = str((r_page.get("response_metadata") or {}).get("next_cursor") or "")
                if not cur:
                    break
            return out

        list_jobs = [
            (ws_key, ws_tok, ct)
            for ws_key, ws_tok in ws_tokens.items()
            for ct in ("public_channel", "private_channel", "im", "mpim")
        ]
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(list_jobs)))) as list_pool:
            for fut_l in as_completed([list_pool.submit(_list_convs_of_type, wk, wt, ct) for wk, wt, ct in list_jobs]):
                for conv_item in fut_l.result():
                    all_convs.append(conv_item)

        seen_conv_ids: set[str] = set()
        deduped_convs: list[dict[str, Any]] = []
        for c_item in all_convs:
            cid_i = str(c_item.get("id") or "")
            if cid_i and cid_i not in seen_conv_ids:
                seen_conv_ids.add(cid_i)
                deduped_convs.append(c_item)
        all_convs = deduped_convs
        existing_conv_ids = set(seen_conv_ids)
        for sc_id, sc_obj in pinged_channels_from_search.items():
            if sc_id not in existing_conv_ids:
                all_convs.append(sc_obj)
                existing_conv_ids.add(sc_id)
        for wl in watchlist_cfg:
            wl_id = wl.get("id") or ""
            wl_ws = wl.get("workspace") or "global"
            if wl_id and wl_id not in existing_conv_ids and wl_ws in ws_tokens:
                all_convs.append({
                    "id": wl_id,
                    "name": wl.get("name") or wl_id,
                    "updated": int(t0 * 1000),
                    "_ctype": "private_channel",
                    "_ws": wl_ws,
                })
                existing_conv_ids.add(wl_id)

        ch_scored: list[tuple[int, int, dict[str, Any]]] = []
        mpim_scored: list[tuple[int, int, dict[str, Any]]] = []
        dm_scored: list[tuple[int, float, int, dict[str, Any]]] = []
        for ch in all_convs:
            cid = str(ch.get("id") or "").strip()
            if not cid or ch.get("is_user_deleted"):
                continue
            upd_raw = int(ch.get("updated") or 0)
            upd_ms = upd_raw * 1000 if (0 < upd_raw < 10_000_000_000) else upd_raw
            ctype = str(ch.get("_ctype") or "public")
            if ctype == "im":
                peer_u = str(ch.get("user") or "")
                if peer_u == uid:
                    continue
                im_prio = float(ch.get("priority") or 0.0)
                is_vip_dm = 1 if (peer_u in known_vip_uids or cid in pinged_channels_from_search) else 0
                # Include DMs that Slack marks sidebar-active (`priority > 0`), VIP lead/peer DMs, OR recently updated DMs!
                # Never prune IMs on `updated_ms` because Enterprise Grid leaves `updated` frozen at channel-creation time!
                if is_vip_dm or im_prio > 0.0 or upd_ms >= cutoff_ms:
                    dm_scored.append((is_vip_dm, round(im_prio, 6), upd_ms, ch))
            elif ctype == "mpim":
                cname_lo = str(ch.get("name") or "").lower()
                mpim_members = {seg.strip() for seg in cname_lo.replace("mpdm-", "").rsplit("-", 1)[0].split("--") if seg.strip()}
                vip_overlap = len(mpim_members & known_vip_handles) + (2 if cid in pinged_channels_from_search else 0)
                if upd_ms >= cutoff_ms or vip_overlap > 0:
                    mpim_scored.append((1 if (upd_ms >= cutoff_ms or cid in pinged_channels_from_search) else 0, vip_overlap * 10_000_000_000 + upd_ms, ch))
            else:
                # NOTE: Slack Enterprise Grid does NOT advance `updated` on `public_channel`/`private_channel` when messages arrive!
                cname_lo = str(ch.get("name") or "").lower().lstrip("#")
                is_wl = (cid in watchlist_ids) or (bool(cname_lo) and cname_lo in watchlist_names)
                if is_wl:
                    ch_scored.append((12, upd_ms, ch))
                    continue
                if not monitor_all_channels:
                    # User specified explicit comma-separated `#channel` names -> scan ONLY those channels (plus DMs/MPIMs)!
                    if cname_lo not in explicit_channel_names and cid.lower() not in explicit_channel_names:
                        continue
                    ch_scored.append((10, upd_ms, ch))
                    continue
                # `"ALL"` mode: prioritize any channel where `search.messages` confirmed a direct `<@uid>` ping first!
                if cid in pinged_channels_from_search:
                    ch_scored.append((10, upd_ms, ch))
                    continue
                # Skip noisy automated alert/feed/bot channels unless owner was directly pinged, on watchlist, or has an open tracked thread
                if any(noise in cname_lo for noise in ("alerts", "feed", "commits", "jenkins", "builds", "notifications", "github", "gitlab-bot")):
                    continue
                has_vip_name = any(vh and len(vh) >= 4 and vh in cname_lo for vh in known_vip_handles)
                is_mgr_or_war = bool(re.search(r"(?:staff|manager|mgr|lead|exec|director|esc-|war-|inc-|sev[012]|war-?room)", cname_lo))
                prio = 4 if has_vip_name else (3 if is_mgr_or_war else (2 if any(k in cname_lo for k in prio_kw) else (1 if ctype == "private_channel" else 0)))
                ch_scored.append((prio, upd_ms, ch))

        ch_scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        mpim_scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        dm_scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
        candidates = (
            [t[2] for t in ch_scored[:MAX_ACTIVE_CHANNELS_PER_SWEEP]]
            + [t[2] for t in mpim_scored[:MAX_MPIMS_PER_SWEEP]]
            + [t[3] for t in dm_scored[:MAX_DMS_PER_SWEEP]]
        )

        selected_ids = {str(c.get("id")) for c in candidates}
        conv_by_id = {str(c.get("id")): c for c in all_convs if c.get("id")}
        for row in existing_rows.values():
            if row.get("state") != STATE_CLOSED and not row.get("manually_closed"):
                cid = str(row.get("channel_id") or "")
                if cid and cid not in selected_ids and cid in conv_by_id:
                    candidates.append(conv_by_id[cid])
                    selected_ids.add(cid)

        histories: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        total_cand = max(1, len(candidates))
        _scan_state.update({
            "phase": "histories",
            "phase_label": f"Scanning {len(candidates)} Slack channels & DMs (0/{len(candidates)})…",
            "progress_pct": 20,
        })

        def _fetch_hist(ch_obj: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            cid = str(ch_obj.get("id") or "")
            ch_tok = ws_tokens.get(str(ch_obj.get("_ws") or "global"), tok)
            # Do NOT pass `oldest` alone to `conversations.history`: on Slack Enterprise Grid, `oldest` without `latest`
            # returns the OLDEST `limit` messages after `cutoff_sec` and silently drops today's newest messages!
            hresp = api_get(ch_tok, "conversations.history", {"channel": cid, "limit": str(CHANNEL_HISTORY_LIMIT)})
            if not hresp.get("ok"):
                return ch_obj, []
            recent_msgs = [
                m_item for m_item in (hresp.get("messages") or [])
                if float(m_item.get("ts") or 0.0) >= cutoff_sec
            ]
            return ch_obj, recent_msgs

        with ThreadPoolExecutor(max_workers=6) as pool:
            for fut in as_completed([pool.submit(_fetch_hist, ch) for ch in candidates]):
                histories.append(fut.result())
                done_h = len(histories)
                if done_h % 5 == 0 or done_h == len(candidates):
                    _scan_state.update({
                        "channels_checked": done_h,
                        "phase_label": f"Scanning Slack histories ({done_h}/{len(candidates)})…",
                        "progress_pct": min(56, 20 + int(round(36.0 * done_h / total_cand))),
                    })

        raw_candidates: list[tuple[dict[str, Any], dict[str, Any], bool, bool, bool, bool]] = []
        reply_fetch_jobs: list[tuple[str, str]] = []
        owner_tokens = tuple({t for t in (str(cfg.get("owner_handle") or ""), str(cfg.get("owner_name") or "").split(" ")[0]) if t})

        tracked_roots: dict[str, set[str]] = {}
        for row in existing_rows.values():
            if row.get("state") != STATE_CLOSED:
                tracked_roots.setdefault(str(row["channel_id"]), set()).add(str(row["thread_ts"]))

        channel_msgs_asc_by_id: dict[str, list[dict[str, Any]]] = {}
        channel_ws_by_id: dict[str, str] = {}
        watchlist_window_sec = max(cutoff_sec, t0 - 12 * 3600.0)  # Fresh 12h window for ambient watchlist fires
        for ch_obj, msgs in histories:
            cid = str(ch_obj.get("id") or "")
            ctype = str(ch_obj.get("_ctype") or "public")
            ch_ws = str(ch_obj.get("_ws") or "global")
            channel_ws_by_id[cid] = ch_ws
            is_dm = ctype == "im"
            cname_lo = str(ch_obj.get("name") or "").lower().lstrip("#")
            is_war_room = bool(re.match(r"^(?:dit|con|inc|sev|p0|p1)-", cname_lo))
            is_wl_chan = ambient_watchlist_fires and ((cid in watchlist_ids) or (bool(cname_lo) and cname_lo in watchlist_names))

            msgs_asc = sorted(msgs, key=lambda x: float(x.get("ts") or 0.0))
            channel_msgs_asc_by_id[cid] = msgs_asc
            consumed_followup_ts: set[str] = set()
            wl_fire_count = 0
            for idx_m, m in enumerate(msgs_asc):
                mts = str(m.get("ts") or "")
                if not mts or mts in consumed_followup_ts or (m.get("thread_ts") and str(m.get("thread_ts")) != mts):
                    continue
                txt = str(m.get("text") or "")
                rc = int(m.get("reply_count") or 0)
                m_direct, m_team = _mentions_owner_or_team(txt, uid, owner_tokens, team_kw, is_direct_dm=is_dm)
                m_dm_commit = bool(ctype in ("im", "mpim") and (_COMMIT_ACTION_RE.search(txt) or _COMMIT_ASK_FOLLOWUP_RE.search(txt)))
                m_wl_fire = bool(
                    is_wl_chan
                    and not (m_direct or m_team)
                    and float(mts) >= watchlist_window_sec
                    and str(m.get("user") or "") != uid
                    and _AMBIENT_FIRE_RE.search(txt)
                    and wl_fire_count < 3
                )
                if m_wl_fire:
                    wl_fire_count += 1
                is_tracked = mts in tracked_roots.get(cid, set())
                reply_users = m.get("reply_users") or []

                # In DMs/MPIMs, even a root message without a direct mention can contain a reply mention inside its sub-thread
                # (like Casey's `@Rithvik also, can you share JIRA filter...` posted inside an earlier DM thread)!
                need_replies_api = bool(rc > 0 and (m_direct or m_team or m_dm_commit or m_wl_fire or is_tracked or (uid in reply_users) or ctype in ("im", "mpim")))
                inline_followups: list[dict[str, Any]] = []
                if rc == 0 and (is_war_room or is_wl_chan) and (m_direct or m_team or m_wl_fire):
                    base_ep = float(mts)
                    inline_followups = [nxt for nxt in msgs_asc[idx_m + 1 : idx_m + 8] if not nxt.get("thread_ts") and (float(nxt.get("ts") or 0.0) - base_ep) <= DM_CROSS_STREAM_REPLY_WINDOW_SECONDS]
                elif ctype in ("im", "mpim") and (m_direct or m_team or m_dm_commit):
                    base_ep = float(mts)
                    inline_followups = [
                        nxt for nxt in msgs_asc[idx_m + 1 :]
                        if str(nxt.get("user") or "") == uid
                        and (not nxt.get("thread_ts") or str(nxt.get("thread_ts")) == str(nxt.get("ts")) or nxt.get("subtype") == "thread_broadcast")
                        and 0 < (float(nxt.get("ts") or 0.0) - base_ep) <= DM_CROSS_STREAM_REPLY_WINDOW_SECONDS
                    ]
                    for inf in inline_followups:
                        if str(inf.get("user") or "") == uid and inf.get("ts") and not inf.get("reply_count"):
                            consumed_followup_ts.add(str(inf["ts"]))

                if not (m_direct or m_team or m_dm_commit or m_wl_fire or is_tracked or need_replies_api or inline_followups):
                    continue
                if need_replies_api:
                    reply_fetch_jobs.append((cid, mts))
                m_copy = dict(m)
                m_copy["_inline_followups"] = inline_followups
                m_copy["_wl_fire"] = m_wl_fire
                raw_candidates.append((ch_obj, m_copy, m_direct, m_team, m_dm_commit, need_replies_api))

        replies_map: dict[tuple[str, str], list[dict[str, Any]]] = {}
        if reply_fetch_jobs:
            total_rj = max(1, len(reply_fetch_jobs))
            _scan_state.update({
                "phase": "replies",
                "phase_label": f"Inspecting {len(reply_fetch_jobs)} threads & 8h DM windows…",
                "progress_pct": 58,
            })

            def _fetch_rep(job: tuple[str, str]) -> tuple[tuple[str, str], list[dict[str, Any]]]:
                rep_tok = ws_tokens.get(channel_ws_by_id.get(job[0], "global"), tok)
                r_resp = api_get(rep_tok, "conversations.replies", {"channel": job[0], "ts": job[1], "limit": "60"})
                return job, (list(r_resp.get("messages") or []) if r_resp.get("ok") else [])

            with ThreadPoolExecutor(max_workers=6) as rep_pool:
                for fut_r in as_completed([rep_pool.submit(_fetch_rep, jb) for jb in reply_fetch_jobs]):
                    k_jb, r_list = fut_r.result()
                    replies_map[k_jb] = r_list
                    done_r = len(replies_map)
                    if done_r % 5 == 0 or done_r == len(reply_fetch_jobs):
                        _scan_state.update({
                            "phase_label": f"Inspecting threads & reactions ({done_r}/{len(reply_fetch_jobs)})…",
                            "progress_pct": min(78, 58 + int(round(20.0 * done_r / total_rj))),
                        })

        # Build a rich DM/MPIM timeline combining main-stream messages AND sub-thread replies so if someone asks in one sub-thread
        # and the owner answers within 8 hours in the main DM stream OR in an adjacent DM sub-thread on the same topic, we see it!
        dm_timeline_by_cid: dict[str, list[dict[str, Any]]] = {}
        for ch_obj, _ in histories:
            cid_t = str(ch_obj.get("id") or "")
            ctype_t = str(ch_obj.get("_ctype") or "public")
            if ctype_t not in ("im", "mpim") or not cid_t:
                continue
            by_ts: dict[str, dict[str, Any]] = {}
            for m_item in channel_msgs_asc_by_id.get(cid_t, []):
                ts_k = str(m_item.get("ts") or "").strip()
                if ts_k:
                    by_ts[ts_k] = m_item
            for (jb_cid, _), rep_list in replies_map.items():
                if jb_cid != cid_t:
                    continue
                for rm_item in rep_list:
                    ts_k = str(rm_item.get("ts") or "").strip()
                    if ts_k and ts_k not in by_ts:
                        by_ts[ts_k] = rm_item
            dm_timeline_by_cid[cid_t] = sorted(by_ts.values(), key=lambda x: float(x.get("ts") or 0.0))

        raw_to_eval: list[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
        needed_uids: set[str] = {uid}
        for ch_obj, m, m_direct, m_team, m_dm_commit, need_replies_api in raw_candidates:
            cid = str(ch_obj.get("id") or "")
            ctype = str(ch_obj.get("_ctype") or "public")
            is_dm = ctype == "im"
            mts = str(m.get("ts") or "")
            if ch_obj.get("user"):
                needed_uids.add(str(ch_obj["user"]))
            inline_fups = list(m.pop("_inline_followups", []) or [])
            m_wl_fire = bool(m.pop("_wl_fire", False))
            base_replies = list(replies_map.get((cid, mts), [])) if need_replies_api else inline_fups
            if ctype in ("im", "mpim"):
                replies = _merge_dm_8hr_stream_followups(
                    ctype=ctype,
                    owner_uid=uid,
                    owner_tokens=owner_tokens,
                    team_kw=team_kw,
                    root_msg=m,
                    thread_replies=base_replies,
                    channel_msgs_asc=dm_timeline_by_cid.get(cid, channel_msgs_asc_by_id.get(cid, [])),
                    window_seconds=DM_CROSS_STREAM_REPLY_WINDOW_SECONDS,
                )
            else:
                replies = base_replies

            if not (m_direct or m_team or m_dm_commit or m_wl_fire):
                has_reply_mention = any(
                    any(_mentions_owner_or_team(str(rm.get("text") or ""), uid, owner_tokens, team_kw, is_direct_dm=is_dm))
                    for rm in replies
                    if str(rm.get("user") or "") != uid
                )
                has_dm_reply_commit = bool(
                    ctype in ("im", "mpim")
                    and any(_COMMIT_ACTION_RE.search(str(rm.get("text") or "")) or _COMMIT_ASK_FOLLOWUP_RE.search(str(rm.get("text") or "")) for rm in replies)
                )
                if not (has_reply_mention or has_dm_reply_commit):
                    continue

            if m_wl_fire:
                m["_is_wl_chan"] = True

            for msg_item in [m] + replies:
                if msg_item.get("user"):
                    needed_uids.add(str(msg_item["user"]))
                for u_in in re.findall(r"<@([A-Z0-9_]+)", str(msg_item.get("text") or "")):
                    needed_uids.add(u_in)
            raw_to_eval.append((ch_obj, m, replies))

        evaluated: list[dict[str, Any]] = []
        emails_count = 0
        gmail_ok = False

        _scan_state.update({
            "phase": "council",
            "phase_label": f"Running 2-Seat AI Council across {len(raw_to_eval)} items…",
            "progress_pct": 82,
        })

        with closing(sqlite3.connect(str(target_db), timeout=15.0)) as conn:
            ulookup = {u: _resolve_user_profile(conn, tok, u, team_handles, lead_handles, peer_handles=peer_handles, ignored_handles=ignored_people, api_get=api_get) for u in sorted(needed_uids)}
            seen_dm_mentions: dict[tuple[str, str], dict[str, Any]] = {}
            staged_evaluated: list[tuple[str, dict[str, Any]]] = []

            for ch_obj, root_m, replies in raw_to_eval:
                cid = str(ch_obj.get("id") or "")
                ctype = str(ch_obj.get("_ctype") or "public")
                ch_ws_key = str(ch_obj.get("_ws") or "global")
                is_wl_item = bool(root_m.pop("_is_wl_chan", False)) or (ambient_watchlist_fires and ((cid in watchlist_ids) or (str(ch_obj.get("name") or "").lower().lstrip("#") in watchlist_names)))
                if ctype == "im":
                    p_uid = str(ch_obj.get("user") or "")
                    cname = f"DM · {(ulookup.get(p_uid) or {}).get('real_name') or p_uid or 'Direct'}"
                elif ctype == "mpim":
                    cname = f"Group · {str(ch_obj.get('name') or cid).replace('mpdm-', '').replace('--', ', ')[:38]}"
                else:
                    cname = str(ch_obj.get("name") or cid)

                cl = classify_thread_attention(
                    owner_uid=uid,
                    owner_name=str(cfg.get("owner_name") or ""),
                    owner_handle=str(cfg.get("owner_handle") or ""),
                    team_group_keywords=team_kw,
                    channel_name=cname,
                    channel_type=ctype,
                    root_msg=root_m,
                    replies=replies,
                    user_lookup=ulookup,
                    dm_peer_uid=str(ch_obj.get("user") or "") if ctype == "im" else "",
                    is_watchlist_channel=is_wl_item,
                    now_ts=t0,
                )
                if not cl:
                    continue
                asker_prof = ulookup.get(str(cl.get("asker_id") or "")) or {}
                if asker_prof.get("is_ignored_person") or (
                    ignored_people and _is_in_handle_set(asker_prof.get("username", ""), asker_prof.get("email", ""), cl.get("asker_name", ""), ignored_people, user_id=str(cl.get("asker_id") or ""))
                ):
                    continue
                if leads_and_peers_only and cl["sender_persona"] not in (PERSONA_LEADERSHIP, PERSONA_PEER) and cl.get("ask_tier") != "watchlist_fire":
                    continue
                tkey = f"{cid}:{cl['thread_ts']}"
                prev = existing_rows.get(tkey)
                if prev and int(prev.get("ignored") or 0):
                    # Sticky Ignore/Mute: stays downgraded & off the warning graph even if new replies arrive!
                    cl["state"] = STATE_CLOSED
                    cl["urgency_score"] = 5
                    cl["council_priority"] = "LOW"
                    cl["council_color"] = COUNCIL_COLOR_BLUE
                    cl["council_bucket"] = "misc"
                    cl["council_consensus"] = "Ignored by Owner · Muted from Warning Graph"
                    cl["manually_closed"] = 1
                    cl["ignored"] = 1
                elif prev and prev.get("manually_closed") and str(prev.get("latest_reply_ts") or "") == cl["latest_reply_ts"]:
                    cl["state"] = STATE_CLOSED
                    cl["urgency_score"] = 8
                    cl["council_priority"] = "LOW"
                    cl["council_color"] = COUNCIL_COLOR_GREEN
                    cl["council_bucket"] = "misc"
                    cl["manually_closed"] = 1
                    cl["ignored"] = 0
                else:
                    cl["manually_closed"] = 0
                    cl["ignored"] = 0

                clean_ts = str(cl["mention_ts"]).replace(".", "")
                ch_base_url = ws_urls.get(ch_ws_key, ws_url)
                cl["permalink"] = str((prev or {}).get("permalink") or f"{ch_base_url}/archives/{cid}/p{clean_ts}")
                cl["ack_reply_ts"] = str((prev or {}).get("ack_reply_ts") or "")
                cl["thread_key"] = tkey
                cl["channel_id"] = cid
                cl["channel_name"] = cname
                cl["channel_type"] = ctype
                cl["workspace_key"] = ch_ws_key

                # Deduplicate rows that resolved to the exact same `(channel_id, mention_ts)`
                # (e.g. an inline follow-up window overlapping a newer top-level message in a DM or watchlist channel) — keep the fuller/closed or canonical entry!
                dedup_key = (cid, str(cl["mention_ts"]))
                existing_m = seen_dm_mentions.get(dedup_key)
                if existing_m is not None:
                    ex_closed = existing_m["state"] == STATE_CLOSED
                    cur_closed = cl["state"] == STATE_CLOSED
                    cur_is_canonical = str(cl["thread_ts"]) == str(cl["mention_ts"])
                    if (cur_closed and not ex_closed) or (cur_closed == ex_closed and (int(cl["reply_count"]) > int(existing_m["reply_count"]) or cur_is_canonical)):
                        seen_dm_mentions[dedup_key] = cl
                        staged_evaluated = [(k, v) if k != existing_m["thread_key"] else (tkey, cl) for k, v in staged_evaluated]
                    continue
                seen_dm_mentions[dedup_key] = cl

                staged_evaluated.append((tkey, cl))

            for tkey, cl in staged_evaluated:
                cid = cl["channel_id"]
                cname = cl["channel_name"]
                ctype = cl["channel_type"]
                evaluated.append(cl)

                conn.execute(
                    """
                    INSERT INTO radar_threads (
                        thread_key, source, channel_id, channel_name, channel_type, thread_ts, mention_ts,
                        asker_id, asker_name, asker_title, sender_persona, ask_tier,
                        question_excerpt, latest_reply_ts, latest_responder_id,
                        latest_responder_name, latest_responder_team, latest_reply_excerpt,
                        reply_count, participant_count, owner_replied_after, team_replied_after,
                        state, urgency_score, council_priority, council_color, council_bucket,
                        council_advocate, council_skeptic, council_consensus,
                        ai_summary, ai_suggested_action, analysis_source,
                        content_hash, ticket_refs_json, permalink, manually_closed, ignored, ack_reply_ts, updated_at,
                        commitment_kind, commitment_due_ts, commitment_due_label, commitment_phrase, commitment_excerpt, workspace_key
                    ) VALUES (?, 'slack', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_key) DO UPDATE SET
                        channel_name=excluded.channel_name, mention_ts=excluded.mention_ts,
                        asker_name=excluded.asker_name, asker_title=excluded.asker_title,
                        sender_persona=excluded.sender_persona, ask_tier=excluded.ask_tier,
                        question_excerpt=excluded.question_excerpt, latest_reply_ts=excluded.latest_reply_ts,
                        latest_responder_name=excluded.latest_responder_name,
                        latest_responder_team=excluded.latest_responder_team, latest_reply_excerpt=excluded.latest_reply_excerpt,
                        reply_count=excluded.reply_count, participant_count=excluded.participant_count,
                        owner_replied_after=excluded.owner_replied_after, team_replied_after=excluded.team_replied_after,
                        state=excluded.state, urgency_score=excluded.urgency_score,
                        council_priority=excluded.council_priority, council_color=excluded.council_color,
                        council_bucket=excluded.council_bucket,
                        council_advocate=excluded.council_advocate, council_skeptic=excluded.council_skeptic,
                        council_consensus=excluded.council_consensus,
                        ai_summary=excluded.ai_summary, ai_suggested_action=excluded.ai_suggested_action,
                        content_hash=excluded.content_hash, ticket_refs_json=excluded.ticket_refs_json,
                        permalink=excluded.permalink,
                        manually_closed=excluded.manually_closed, ignored=excluded.ignored, ack_reply_ts=excluded.ack_reply_ts, updated_at=excluded.updated_at,
                        commitment_kind=excluded.commitment_kind, commitment_due_ts=excluded.commitment_due_ts,
                        commitment_due_label=excluded.commitment_due_label, commitment_phrase=excluded.commitment_phrase,
                        commitment_excerpt=excluded.commitment_excerpt, workspace_key=excluded.workspace_key
                    """,
                    (
                        tkey, cid, cname, ctype, cl["thread_ts"], cl["mention_ts"],
                        cl["asker_id"], cl["asker_name"], cl["asker_title"], cl["sender_persona"], cl["ask_tier"],
                        cl["question_excerpt"], cl["latest_reply_ts"], cl["latest_responder_id"],
                        cl["latest_responder_name"], 1 if cl["latest_responder_team"] else 0, cl["latest_reply_excerpt"],
                        int(cl["reply_count"]), int(cl["participant_count"]),
                        1 if cl["owner_replied_after"] else 0, 1 if cl["team_replied_after"] else 0,
                        cl["state"], int(cl["urgency_score"]),
                        cl["council_priority"], cl.get("council_color", COUNCIL_COLOR_YELLOW), cl["council_bucket"],
                        cl["council_advocate"], cl["council_skeptic"], cl["council_consensus"],
                        cl["ai_summary"], cl["ai_suggested_action"], cl["analysis_source"],
                        cl["content_hash"], json.dumps(cl["ticket_refs"]),
                        cl["permalink"], int(cl["manually_closed"]), int(cl.get("ignored", 0)), cl["ack_reply_ts"], t0,
                        str(cl.get("commitment_kind") or ""), float(cl.get("commitment_due_ts") or 0.0),
                        str(cl.get("commitment_due_label") or ""), str(cl.get("commitment_phrase") or ""),
                        str(cl.get("commitment_excerpt") or ""), str(cl.get("workspace_key") or "global"),
                    ),
                )

            for ch_obj, msgs in histories:
                cid = str(ch_obj.get("id") or "")
                if not cid:
                    continue
                upd_raw = int(ch_obj.get("updated") or 0)
                upd_ms = upd_raw * 1000 if (0 < upd_raw < 10_000_000_000) else upd_raw
                conn.execute(
                    """
                    INSERT INTO radar_channel_watermarks (channel_id, channel_name, channel_type, updated_ms, last_scanned_ts, last_latest_ts)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(channel_id) DO UPDATE SET updated_ms=excluded.updated_ms, last_scanned_ts=excluded.last_scanned_ts, last_latest_ts=excluded.last_latest_ts
                    """,
                    (cid, str(ch_obj.get("name") or cid), str(ch_obj.get("_ctype") or "public"), upd_ms, t0, str(msgs[0].get("ts") or "") if msgs else ""),
                )

            scanned_cids = {str(ch_obj.get("id") or "") for ch_obj, _ in histories if ch_obj.get("id")}
            kept_tkeys = {str(it["thread_key"]) for it in evaluated}
            kept_mention_pairs = {(str(it["channel_id"]), str(it["mention_ts"])) for it in evaluated}
            if scanned_cids:
                for old_k, old_row in existing_rows.items():
                    old_cid = str(old_row.get("channel_id") or "")
                    old_mts = str(old_row.get("mention_ts") or "")
                    if old_cid in scanned_cids and old_k not in kept_tkeys:
                        if not int(old_row.get("ignored") or 0) or (old_cid, old_mts) in kept_mention_pairs:
                            conn.execute("DELETE FROM radar_threads WHERE thread_key = ?", (old_k,))

            conn.execute("DELETE FROM radar_threads WHERE CAST(mention_ts AS REAL) < ?", (cutoff_sec,))
            if not monitor_all_channels and explicit_channel_names:
                for old_k, old_row in existing_rows.items():
                    if str(old_row.get("channel_type") or "") not in ("im", "mpim") and not int(old_row.get("ignored") or 0):
                        ch_nm_lo = str(old_row.get("channel_name") or "").lower().lstrip("#")
                        ch_id_lo = str(old_row.get("channel_id") or "").lower()
                        if ch_nm_lo not in explicit_channel_names and ch_id_lo not in explicit_channel_names and str(old_row.get("channel_id") or "") not in watchlist_ids and ch_nm_lo not in watchlist_names:
                            conn.execute("DELETE FROM radar_threads WHERE thread_key = ?", (old_k,))
            if leads_and_peers_only:
                conn.execute(
                    "DELETE FROM radar_threads WHERE sender_persona NOT IN (?, ?) AND ask_tier != 'watchlist_fire' AND ignored = 0",
                    (PERSONA_LEADERSHIP, PERSONA_PEER),
                )
                conn.execute(
                    "DELETE FROM radar_email_threads WHERE sender_persona NOT IN (?, ?) AND ignored = 0",
                    (PERSONA_LEADERSHIP, PERSONA_PEER),
                )

            # Sweep Gmail Inbox in same pass if local Gmail OAuth exists
            if trigger_source != "unit_test":
                _scan_state.update({
                    "phase": "gmail",
                    "phase_label": "Sweeping local Gmail To: / Cc: threads…",
                    "progress_pct": 92,
                    "threads_evaluated": len(evaluated),
                })
                emails_count, gmail_ok = _sweep_gmail_inbox(conn, cfg, lookback_days, t0)

            c_row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN ignored = 0 AND state = 'UNRESOLVED_DIRECT' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN ignored = 0 AND state = 'WAITING_ON_TEAM' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN ignored = 0 AND state = 'DELEGATED_NEEDS_ACK' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN ignored = 0 AND state = 'CLOSED' THEN 1 ELSE 0 END)
                FROM radar_threads
                """
            ).fetchone()
            c_u, c_w, c_a, c_c = [int((c_row[i] if c_row else 0) or 0) for i in range(4)]
            dur_ms = int(round((time.time() - t0) * 1000))
            done_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                """
                INSERT INTO radar_sweeps (started_at, completed_at, duration_ms, trigger_source, channels_checked, threads_evaluated, emails_evaluated, unresolved_count, waiting_team_count, needs_ack_count, closed_count, llm_enriched, llm_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'council_2p_active')
                """,
                (started_iso, done_iso, dur_ms, trigger_source, len(histories), len(evaluated), emails_count, c_u, c_w, c_a, c_c, len(evaluated) + emails_count),
            )
            conn.commit()

        new_reds = [it for it in evaluated if it["state"] == STATE_UNRESOLVED and it["thread_key"] not in prev_red_keys]
        if new_reds and trigger_source != "unit_test":
            new_reds.sort(key=lambda x: x["urgency_score"], reverse=True)
            _send_macos_alert(len(new_reds), "#" + new_reds[0]["channel_name"])

        _scan_state.update({
            "running": False,
            "phase": "done",
            "phase_label": "Scan complete",
            "progress_pct": 100,
            "last_completed_at": done_iso,
            "last_duration_ms": dur_ms,
            "channels_checked": len(histories),
            "threads_evaluated": len(evaluated),
            "emails_evaluated": emails_count,
            "gmail_connected": gmail_ok,
        })
        return {"status": "ok", "duration_ms": dur_ms, "emails_evaluated": emails_count, "counts": {STATE_UNRESOLVED: c_u, STATE_WAITING_TEAM: c_w, STATE_NEEDS_ACK: c_a, STATE_CLOSED: c_c}}
    except Exception as exc:
        _scan_state.update({"running": False, "phase": "error", "phase_label": "Scan error", "last_error": str(exc)[:200]})
        return {"status": "error", "error": str(exc)[:200]}
    finally:
        _scan_state["running"] = False
        _scan_lock.release()


def read_overview(*, lookback_days: int = DEFAULT_LOOKBACK_DAYS, db_path: Optional[Path] = None) -> dict[str, Any]:
    target_db = ensure_radar_db(db_path)
    has_token = bool(keychain_get(KEYCHAIN_SERVICE_SLACK))
    has_rnd_token = bool(keychain_get(KEYCHAIN_SERVICE_SLACK_RND))
    gmail_available = (Path.home() / ".gmail-mcp" / "credentials.json").exists()
    cfg = load_user_config()
    now = time.time()
    cutoff_sec = now - (max(1, lookback_days) * 86400.0)

    with closing(sqlite3.connect(str(target_db), timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        s_rows = conn.execute(
            """
            SELECT * FROM radar_threads WHERE CAST(mention_ts AS REAL) >= ?
            ORDER BY CASE state WHEN 'UNRESOLVED_DIRECT' THEN 1 WHEN 'WAITING_ON_TEAM' THEN 2 WHEN 'DELEGATED_NEEDS_ACK' THEN 3 ELSE 4 END ASC,
                     urgency_score DESC, CAST(mention_ts AS REAL) DESC
            """,
            (cutoff_sec,),
        ).fetchall()
        e_rows = conn.execute(
            """
            SELECT * FROM radar_email_threads WHERE received_ts >= ?
            ORDER BY CASE state WHEN 'UNRESOLVED_DIRECT' THEN 1 WHEN 'WAITING_ON_TEAM' THEN 2 WHEN 'DELEGATED_NEEDS_ACK' THEN 3 ELSE 4 END ASC,
                     urgency_score DESC, received_ts DESC
            """,
            (cutoff_sec,),
        ).fetchall()
        last_sweep = conn.execute("SELECT * FROM radar_sweeps ORDER BY id DESC LIMIT 1").fetchone()
        cached_uid_lookup = {
            str(ur[0]): (str(ur[1] or ""), str(ur[2] or ""))
            for ur in conn.execute("SELECT user_id, username, email FROM radar_user_cache").fetchall()
        }

    leads_and_peers_only = bool(cfg.get("leads_and_peers_only", False))
    monitored_channels_ov = parse_monitored_channels(cfg.get("monitored_channels"))
    monitor_all_ov = ("ALL" in monitored_channels_ov)
    explicit_ch_ov = {c.lstrip("#").lower() for c in monitored_channels_ov if c != "ALL"}
    wl_ov = parse_watchlist_channels(cfg.get("high_prio_watchlist"))
    wl_ids_ov = {w["id"].lower() for w in wl_ov if w.get("id")}
    wl_names_ov = {w["name"] for w in wl_ov if w.get("name")}
    ignored_people = {str(h).strip().lower().lstrip("@") for h in (cfg.get("ignored_people_handles") or []) if str(h).strip()}
    counts = {s: 0 for s in ALL_STATES}
    persona_counts = {"leadership_open": 0, "peer_open": 0, "engineer_open": 0}
    threads: list[dict[str, Any]] = []
    cmatrix: dict[str, dict[str, Any]] = {}

    seen_ov_mentions: set[tuple[str, str]] = set()
    for r in s_rows:
        ov_mkey = (str(r["channel_id"] or ""), str(r["mention_ts"] or ""))
        if ov_mkey[0] and ov_mkey[1]:
            if ov_mkey in seen_ov_mentions:
                continue
            seen_ov_mentions.add(ov_mkey)
        if not monitor_all_ov and explicit_ch_ov and str(r["channel_type"] or "") not in ("im", "mpim"):
            rn_lo = str(r["channel_name"] or "").lower().lstrip("#")
            rc_lo = str(r["channel_id"] or "").lower()
            if rn_lo not in explicit_ch_ov and rc_lo not in explicit_ch_ov and rc_lo not in wl_ids_ov and rn_lo not in wl_names_ov:
                continue
        r_uid = str(r["asker_id"] or "")
        u_cached, em_cached = cached_uid_lookup.get(r_uid, ("", ""))
        if ignored_people and _is_in_handle_set(u_cached, em_cached, str(r["asker_name"] or ""), ignored_people, user_id=r_uid):
            continue
        persona = str(r["sender_persona"] or PERSONA_ENGINEER)
        r_tier = str(r["ask_tier"] or "primary_ask")
        if leads_and_peers_only and persona not in (PERSONA_LEADERSHIP, PERSONA_PEER) and r_tier != "watchlist_fire":
            continue
        st = str(r["state"] or STATE_UNRESOLVED)
        is_ign = bool(r["ignored"]) if "ignored" in r.keys() else False
        if not is_ign:
            counts[st] = counts.get(st, 0) + 1
        if st != STATE_CLOSED and not is_ign:
            persona_counts[f"{persona}_open"] = persona_counts.get(f"{persona}_open", 0) + 1
        cname = str(r["channel_name"] or r["channel_id"])
        if not is_ign:
            slot = cmatrix.setdefault(cname, {"channel_id": str(r["channel_id"]), "channel_name": cname, STATE_UNRESOLVED: 0, STATE_WAITING_TEAM: 0, STATE_NEEDS_ACK: 0, STATE_CLOSED: 0, "max_urgency": 0, "total": 0})
            slot[st] = slot.get(st, 0) + 1
            slot["total"] += 1
            if st != STATE_CLOSED:
                slot["max_urgency"] = max(int(slot["max_urgency"]), int(r["urgency_score"] or 0))
        m_ep = float(r["mention_ts"] or now)
        s_prio = "LOW" if is_ign else str(r["council_priority"] or "MED")
        s_tier = str(r["ask_tier"] or "primary_ask")
        s_commit_kind = str(r["commitment_kind"] or "") if "commitment_kind" in r.keys() else ""
        s_raw_col = str(r["council_color"] or "") if "council_color" in r.keys() else ""
        if is_ign:
            s_col = COUNCIL_COLOR_BLUE
        elif st in (STATE_CLOSED, STATE_NEEDS_ACK):
            s_col = COUNCIL_COLOR_GREEN
        elif st == STATE_UNRESOLVED and s_prio == "HIGH":
            s_col = COUNCIL_COLOR_RED
        elif s_commit_kind == "owed_by_me":
            s_col = COUNCIL_COLOR_YELLOW
        elif s_raw_col in (COUNCIL_COLOR_RED, COUNCIL_COLOR_YELLOW, COUNCIL_COLOR_GREEN, COUNCIL_COLOR_BLUE) and not (s_raw_col == COUNCIL_COLOR_YELLOW and s_tier == "secondary_fyi" and persona != PERSONA_LEADERSHIP):
            s_col = s_raw_col
        elif s_tier == "secondary_fyi" and persona != PERSONA_LEADERSHIP:
            s_col = COUNCIL_COLOR_BLUE
        else:
            s_col = COUNCIL_COLOR_YELLOW
        threads.append({
            "source": "slack",
            "thread_key": str(r["thread_key"]),
            "channel_id": str(r["channel_id"]),
            "channel_name": cname,
            "channel_type": str(r["channel_type"]),
            "thread_ts": str(r["thread_ts"]),
            "mention_ts": str(r["mention_ts"]),
            "age_hours": round(max(0.05, (now - m_ep) / 3600.0), 2),
            "asker_name": str(r["asker_name"]),
            "asker_title": str(r["asker_title"] or ""),
            "sender_persona": persona,
            "ask_tier": s_tier,
            "question_excerpt": str(r["question_excerpt"]),
            "latest_responder_name": str(r["latest_responder_name"]),
            "latest_responder_team": bool(r["latest_responder_team"]),
            "latest_reply_excerpt": str(r["latest_reply_excerpt"]),
            "reply_count": int(r["reply_count"] or 0),
            "participant_count": int(r["participant_count"] or 1),
            "state": STATE_CLOSED if is_ign else st,
            "state_label": "Ignored · Muted" if is_ign else STATE_LABELS.get(st, st),
            "ignored": is_ign,
            "urgency_score": 5 if is_ign else int(r["urgency_score"] or 0),
            "council_priority": s_prio,
            "council_color": s_col,
            "council_bucket": "misc" if is_ign else str(r["council_bucket"] or "immediate"),
            "council_advocate": str(r["council_advocate"] or ""),
            "council_skeptic": str(r["council_skeptic"] or ""),
            "council_consensus": "Ignored by Owner · Muted from Warning Graph" if is_ign else str(r["council_consensus"] or ""),
            "ai_summary": str(r["ai_summary"] or ""),
            "ai_suggested_action": str(r["ai_suggested_action"] or ""),
            "analysis_source": str(r["analysis_source"] or "council_2p"),
            "ticket_refs": json.loads(r["ticket_refs_json"] or "[]"),
            "permalink": str(r["permalink"] or ""),
            "commitment_kind": "" if is_ign else (str(r["commitment_kind"] or "") if "commitment_kind" in r.keys() else ""),
            "commitment_due_ts": 0.0 if is_ign else (float(r["commitment_due_ts"] or 0.0) if "commitment_due_ts" in r.keys() else 0.0),
            "commitment_due_label": "" if is_ign else (str(r["commitment_due_label"] or "") if "commitment_due_label" in r.keys() else ""),
            "commitment_phrase": "" if is_ign else (str(r["commitment_phrase"] or "") if "commitment_phrase" in r.keys() else ""),
            "commitment_excerpt": "" if is_ign else (str(r["commitment_excerpt"] or "") if "commitment_excerpt" in r.keys() else ""),
        })

    email_counts = {s: 0 for s in ALL_STATES}
    emails: list[dict[str, Any]] = []
    for er in e_rows:
        e_em = str(er["sender_email"] or "")
        if ignored_people and _is_in_handle_set(e_em.split("@", 1)[0], e_em, str(er["sender_name"] or ""), ignored_people):
            continue
        epersona = str(er["sender_persona"] or PERSONA_ENGINEER)
        if leads_and_peers_only and epersona not in (PERSONA_LEADERSHIP, PERSONA_PEER):
            continue
        est = str(er["state"] or STATE_UNRESOLVED)
        e_ign = bool(er["ignored"]) if "ignored" in er.keys() else False
        if not e_ign:
            email_counts[est] = email_counts.get(est, 0) + 1
        if est != STATE_CLOSED and not e_ign:
            persona_counts[f"{epersona}_open"] = persona_counts.get(f"{epersona}_open", 0) + 1
        r_ep = float(er["received_ts"] or now)
        emails.append({
            "source": "email",
            "thread_key": str(er["email_key"]),
            "mention_ts": str(r_ep),
            "channel_name": f"Email · {str(er['recipient_role'] or 'to').upper()}",
            "subject": str(er["subject"]),
            "asker_name": str(er["sender_name"]),
            "asker_title": str(er["sender_email"]),
            "sender_persona": epersona,
            "recipient_role": str(er["recipient_role"] or "to"),
            "ask_tier": str(er["ask_tier"] or "primary_ask"),
            "question_excerpt": f"{er['subject']} — {er['snippet']}",
            "latest_responder_name": str(er["latest_responder"] or ""),
            "latest_responder_team": bool(er["latest_responder_team"]),
            "latest_reply_excerpt": "",
            "reply_count": max(0, int(er["message_count"] or 1) - 1),
            "participant_count": int(er["message_count"] or 1),
            "age_hours": round(max(0.05, (now - r_ep) / 3600.0), 2),
            "state": STATE_CLOSED if e_ign else est,
            "state_label": "Ignored · Muted" if e_ign else STATE_LABELS.get(est, est),
            "ignored": e_ign,
            "urgency_score": 5 if e_ign else int(er["urgency_score"] or 0),
            "council_priority": "LOW" if e_ign else str(er["council_priority"] or "MED"),
            "council_color": COUNCIL_COLOR_BLUE if e_ign else (str(er["council_color"] or "YELLOW") if "council_color" in er.keys() else "YELLOW"),
            "council_bucket": "misc" if e_ign else str(er["council_bucket"] or "immediate"),
            "council_advocate": str(er["council_advocate"] or ""),
            "council_skeptic": str(er["council_skeptic"] or ""),
            "council_consensus": "Ignored by Owner · Muted from Warning Graph" if e_ign else str(er["council_consensus"] or ""),
            "ai_summary": str(er["ai_summary"] or ""),
            "ai_suggested_action": str(er["ai_suggested_action"] or ""),
            "analysis_source": "council_2p",
            "ticket_refs": json.loads(er["ticket_refs_json"] or "[]"),
            "permalink": str(er["permalink"] or ""),
            "commitment_kind": "" if e_ign else (str(er["commitment_kind"] or "") if "commitment_kind" in er.keys() else ""),
            "commitment_due_ts": 0.0 if e_ign else (float(er["commitment_due_ts"] or 0.0) if "commitment_due_ts" in er.keys() else 0.0),
            "commitment_due_label": "" if e_ign else (str(er["commitment_due_label"] or "") if "commitment_due_label" in er.keys() else ""),
            "commitment_phrase": "" if e_ign else (str(er["commitment_phrase"] or "") if "commitment_phrase" in er.keys() else ""),
            "commitment_excerpt": "" if e_ign else (str(er["commitment_excerpt"] or "") if "commitment_excerpt" in er.keys() else ""),
        })

    # Build unified Cross-Channel (Slack + Email) 2-Agent Council Executive Overview Rollup
    all_open = [it for it in (threads + emails) if it["state"] != STATE_CLOSED and not it.get("ignored")]
    all_open.sort(key=lambda x: ({"HIGH": 3, "MED": 2, "LOW": 1}.get(x["council_priority"], 1), x["urgency_score"]), reverse=True)

    immediate_candidates = [it for it in all_open if it["council_bucket"] == "immediate"]
    misc_items = [it for it in all_open if it["council_bucket"] != "immediate"]
    prio_Rollup = {
        "HIGH": sum(1 for it in all_open if it["council_priority"] == "HIGH"),
        "MED": sum(1 for it in all_open if it["council_priority"] == "MED"),
        "LOW": sum(1 for it in all_open if it["council_priority"] == "LOW"),
    }
    color_Rollup = {
        "RED": sum(1 for it in all_open if it.get("council_color") == "RED"),
        "YELLOW": sum(1 for it in all_open if it.get("council_color") == "YELLOW"),
        "GREEN": sum(1 for it in all_open if it.get("council_color") == "GREEN"),
        "BLUE": sum(1 for it in all_open if it.get("council_color") == "BLUE"),
    }

    hm_rows = sorted(cmatrix.values(), key=lambda c: (c[STATE_UNRESOLVED], c[STATE_WAITING_TEAM], c[STATE_NEEDS_ACK], c["max_urgency"], c["total"]), reverse=True)
    sm_summary = smriti_summary_counts()
    red_items = [it for it in all_open if it.get("council_color") == "RED"]
    oldest_red_hours = round(max((float(it.get("age_hours") or 0.0) for it in red_items), default=0.0), 2)
    lead_red_count = sum(1 for it in red_items if it.get("sender_persona") == PERSONA_LEADERSHIP)
    return {
        "status": "ok",
        "onboarded": has_token,
        "rnd_connected": has_rnd_token,
        "watchlist_count": len(wl_ov),
        "app_mode": cfg.get("app_mode", "mirchi_only"),
        "workspace_view": cfg.get("workspace_view", "radar"),
        "schedule": {
            "auto_popup_enabled": bool(cfg.get("auto_popup_enabled", True)),
            "auto_popup_interval_minutes": int(cfg.get("auto_popup_interval_minutes", 60)),
            "active_windows": str(cfg.get("active_windows", "10:00-16:00,19:00-22:00")),
            "weekdays_only": bool(cfg.get("weekdays_only", True)),
            "defer_on_zoom_or_mic": bool(cfg.get("defer_on_zoom_or_mic", True)),
        },
        "thermal": {
            "red_count": len(red_items),
            "lead_red_count": lead_red_count,
            "oldest_red_hours": oldest_red_hours,
        },
        "smriti_summary": sm_summary,
        "gmail_connected": gmail_available,
        "jira_base_url": cfg.get("jira_base_url", ""),
        "owner": {
            "uid": cfg.get("owner_slack_uid", ""),
            "name": cfg.get("owner_name", ""),
            "handle": cfg.get("owner_handle", ""),
            "email": cfg.get("owner_email", ""),
            "team_size": len(cfg.get("team_handles") or []),
        },
        "scan_interval_hours": cfg.get("scan_interval_hours", 3),
        "lookback_days": lookback_days,
        "counts": counts,
        "email_counts": email_counts,
        "persona_counts": persona_counts,
        "council_summary": {
            "priorities": prio_Rollup,
            "colors": color_Rollup,
            "immediate_count": len(immediate_candidates),
            "misc_count": len(misc_items),
            "immediate_candidates": immediate_candidates[:30],
            "misc_candidates": misc_items[:40],
        },
        "total_open": counts[STATE_UNRESOLVED] + counts[STATE_WAITING_TEAM] + counts[STATE_NEEDS_ACK],
        "email_total_open": email_counts[STATE_UNRESOLVED] + email_counts[STATE_WAITING_TEAM] + email_counts[STATE_NEEDS_ACK],
        "threads": threads,
        "emails": emails,
        "channel_heatmap": hm_rows[:24],
        "scan_state": dict(_scan_state),
        "last_sweep": dict(last_sweep) if last_sweep else None,
    }
