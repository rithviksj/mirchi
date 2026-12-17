/* mirchi-radar.js — Mirchi v9.2 Compact Council Spectrum Workbench + On-Demand Flap Detail Inspector
 *
 * Core Design:
 *   1. Compact-First Menu-Bar Footprint (`660x560` default):
 *      - Shows Source Tabs (`All` · `Slack` · `Email`), compact Council Spectrum chips, GitLab Heatmap (`▦ Split GitLab` / `▦ Unified Grid`),
 *        and the full action-ready Stream Queue (`☀ +Smriti`, `👍 ACK`, `✓ Done`, `⊘ Ignore`, `Details ▸`) with zero horizontal bloat.
 *      - Expands ("flaps open") the right-hand Inspector Drawer ONLY when the user explicitly requests details
 *        (clicking `Details ▸`, clicking a heatmap cell, or pressing `Enter`/`Space`/`D`), and folds right back shut on `✕ Fold` or `Esc`.
 *   2. Visualizers (Streamlined — Beehive & Flow removed):
 *      - `▦ Split GitLab` (Side-by-Side Slack + Email Heatmap)
 *      - `▦ Unified Grid` (Combined 5-row GitLab Matrix + 4 Spectrum KPI Cards)
 */
(function () {
  'use strict';

  let _lookbackDays = 14;
  let _activeSubtab = (function () {
    try { return localStorage.getItem('mirchi.subtab.v8') || 'overview'; } catch (_) { return 'overview'; }
  })();
  let _colorFilter = 'OPEN';       // 'OPEN' | 'RED' | 'YELLOW' | 'GREEN' | 'BLUE' | 'CLOSED' | 'IGNORED'
  let _personaFilter = 'ALL';      // 'ALL' | 'leadership' | 'engineer'
  let _commitOnly = false;         // Passive Commitment Radar slice (`⏰ Commitments`)
  let _channelFilter = '';
  let _searchQuery = '';
  let _vizMode = (function () {
    try {
      const v = localStorage.getItem('mirchi.vizMode.v92') || localStorage.getItem('mirchi.vizMode.v8') || 'gitlab-split';
      return (v === 'gitlab' || v === 'gitlab-split') ? v : 'gitlab-split';
    } catch (_) {
      return 'gitlab-split';
    }
  })();
  let _lensCollapsed = (function () {
    try { return localStorage.getItem('mirchi.lensCollapsed.v8') === '1'; } catch (_) { return false; }
  })();
  let _colorDefsOpen = false;      // Toggleable 4-Color + ◆ Exec Legend strip
  let _detailFlapOpen = false;     // Compact by default! Flaps open ONLY when user requests details.
  let _lensManualWhenFlap = false; // Auto-collapse heatmap when Detail Flap opens in split/menubar mode unless manually toggled
  let _selectedKey = '';
  let _payload = null;
  let _pollTimer = null;
  let _bgHealthTimer = null;
  let _awaitTickerTimer = null;
  let _freshPopulateAnim = false;
  let _lastSeenCompletedAt = '';
  let _selectedBulkKeys = new Set(); // Strictly GREEN & BLUE open items ONLY — never RED or YELLOW!
  let _hotkeysBound = false;

  const COLOR_META = {
    RED:    { label: 'RED · Needs Input',    short: 'Needs Input', hexLight: '#e11d48', hexDark: '#ef4444' },
    YELLOW: { label: 'YELLOW · DRI / Watch', short: 'DRI / Watch', hexLight: '#f59e0b', hexDark: '#f59e0b' },
    GREEN:  { label: 'GREEN · Answered',     short: '+1 ACK',      hexLight: '#10b981', hexDark: '#10b981' },
    BLUE:   { label: 'BLUE · Broadcast/FYI', short: 'FYI / Info',  hexLight: '#3b82f6', hexDark: '#3b82f6' },
  };

  function setDetailFlap(openState) {
    _detailFlapOpen = Boolean(openState);
    if (!_detailFlapOpen) {
      _lensManualWhenFlap = false;
    }
    if (window.MirchiAppState) {
      window.MirchiAppState.detailFlapOpen = _detailFlapOpen;
    }
    if (typeof window.syncNativePopoverDimensions === 'function') {
      window.syncNativePopoverDimensions();
    }
  }

  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatExcerptHtml(raw) {
    let txt = String(raw || '(No text)');
    // Collapse legacy duplicated `domain/path (https://domain/path)` patterns
    txt = txt.replace(/([^\s(]{12,})\s+\((https?:\/\/[^\s)]+)\)/g, function (full, lbl, url) {
      return url.indexOf(lbl.replace(/…$/, '')) !== -1 ? url : full;
    });
    const safe = esc(txt);
    return safe.replace(/(https?:\/\/[^\s<)]+)/g, function (url) {
      let shortUrl = url.replace(/^https?:\/\//i, '');
      if (shortUrl.length > 46) shortUrl = shortUrl.slice(0, 43) + '…';
      return `<a href="${url}" target="_blank" rel="noopener" class="sr-chan-link" onclick="event.stopPropagation();" style="color:var(--sr-accent);font-weight:500;" title="${url}">${shortUrl} ↗</a>`;
    });
  }

  function itemCouncilColor(it) {
    if (!it) return 'BLUE';
    if (it.ignored) return 'BLUE';
    if (it.state === 'CLOSED' || it.state === 'DELEGATED_NEEDS_ACK') return 'GREEN';
    const explicit = String(it.council_color || '').toUpperCase();
    if (explicit === 'RED' || explicit === 'YELLOW' || explicit === 'GREEN' || explicit === 'BLUE') {
      return explicit;
    }
    if (it.state === 'UNRESOLVED_DIRECT') return 'RED';
    if (it.ask_tier === 'secondary_fyi' && it.sender_persona !== 'leadership') return 'BLUE';
    return 'YELLOW';
  }

  function isBulkEligibleItem(it) {
    // Strict invariant: ONLY open GREEN (+1 ACK Ready) and BLUE (Broadcast/FYI) items can be bulk-selected or bulk-acted on!
    // RED and YELLOW items NEVER show checkboxes and are NEVER included in Select All.
    if (!it || it.ignored || it.state === 'CLOSED') return false;
    const col = itemCouncilColor(it);
    return col === 'GREEN' || col === 'BLUE';
  }

  function colorPillHtml(it) {
    if (it && it.ignored) {
      return `<span class="sr-cpill sr-cpill-IGNORED" title="Muted / Dismissed — excluded from warning graph">⊘ IGNORED</span>`;
    }
    const c = itemCouncilColor(it);
    const lbl = it.state === 'CLOSED' ? 'CLOSED' : (COLOR_META[c] ? COLOR_META[c].short : c);
    return `<span class="sr-cpill sr-cpill-${esc(c)}"><span class="sr-cdot sr-cdot-${esc(c)}"></span>${esc(lbl)}</span>`;
  }

  function personaBadgeHtml(item) {
    const isLead = item.sender_persona === 'leadership';
    const isPeer = item.sender_persona === 'peer';
    const glyph = isLead ? '◆' : (isPeer ? '◇' : '●');
    const label = isLead ? 'Exec' : (isPeer ? 'Peer' : 'Eng');
    const cls = isLead ? 'sr-persona-leadership' : (isPeer ? 'sr-persona-peer' : '');
    const tip = item.asker_title ? ` title="${esc(item.asker_title)}"` : '';
    return `<span class="sr-persona-badge ${cls}"${tip}>${glyph} ${label}</span>`;
  }

  function resolveTheme() {
    const docTheme = document.documentElement.getAttribute('data-ruby-theme') || document.documentElement.getAttribute('data-theme');
    if (docTheme === 'dark') return 'dark';
    if (docTheme === 'light' || docTheme === 'editorial' || docTheme === 'paper') return 'light';
    try {
      const saved = localStorage.getItem('ruby-theme-mode-v1') || localStorage.getItem('ruby-theme');
      if (saved === 'dark') return 'dark';
    } catch (_) { /* ignore */ }
    return 'light';
  }

  function authHeaders(extra) {
    if (window.RubyAuth && typeof window.RubyAuth.authHeaders === 'function') {
      return window.RubyAuth.authHeaders(extra);
    }
    return Object.assign({}, extra || {});
  }

  function isOwnerAndUnlocked() {
    if (!window.RubyAuth) return false;
    const owner = typeof window.RubyAuth.isOwner === 'function' ? window.RubyAuth.isOwner() : false;
    const unlocked = typeof window.RubyAuth.isUnlocked === 'function' ? window.RubyAuth.isUnlocked() : false;
    return owner && unlocked;
  }

  function fmtAge(hours) {
    const h = Number(hours || 0);
    if (h < 1) return Math.max(1, Math.round(h * 60)) + 'm';
    if (h < 36) return h.toFixed(1) + 'h';
    return (h / 24).toFixed(1) + 'd';
  }

  function itemOriginEpochSec(it) {
    if (!it) return 0;
    const mTs = Number(it.mention_ts || 0);
    if (mTs > 1_000_000_000) return mTs;
    const h = Number(it.age_hours || 0);
    if (h > 0) return (Date.now() / 1000) - (h * 3600);
    return 0;
  }

  function fmtElapsedLive(epochSec, fallbackHours) {
    let totalSec = 0;
    if (epochSec > 1_000_000_000) {
      totalSec = Math.max(30, Math.floor((Date.now() / 1000) - epochSec));
    } else {
      totalSec = Math.max(30, Math.floor(Number(fallbackHours || 0) * 3600));
    }
    const days = Math.floor(totalSec / 86400);
    const hrs = Math.floor((totalSec % 86400) / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    if (days >= 1) return `${days}d ${hrs}h`;
    if (hrs >= 1) return `${hrs}h ${String(mins).padStart(2, '0')}m`;
    return `${Math.max(1, mins)}m`;
  }

  function awaitingReplyTimerHtml(it) {
    if (!it) return '';
    const ep = itemOriginEpochSec(it);
    const dur = fmtElapsedLive(ep, it.age_hours);
    if (it.ignored) {
      return `<span class="sr-await-pill">⊘ Muted · ${esc(dur)}</span>`;
    }
    if (it.state === 'CLOSED') {
      return `<span class="sr-await-pill is-green">✓ Replied · ${esc(dur)} ago</span>`;
    }
    const col = itemCouncilColor(it);
    if (col === 'RED') {
      return `<span class="sr-await-pill is-red" data-await-ts="${esc(ep)}" data-await-prefix="⏳ Awaiting reply · " title="Pending your reply for ${esc(dur)}">⏳ Awaiting reply · ${esc(dur)}</span>`;
    }
    if (col === 'YELLOW') {
      const lbl = it.commitment_kind === 'owed_by_me' ? '⏰ Follow-up open · ' : '⏳ Awaiting DRI / reply · ';
      return `<span class="sr-await-pill is-yellow" data-await-ts="${esc(ep)}" data-await-prefix="${esc(lbl)}" title="Open for ${esc(dur)}">${esc(lbl + dur)}</span>`;
    }
    if (col === 'GREEN') {
      return `<span class="sr-await-pill is-green" data-await-ts="${esc(ep)}" data-await-prefix="⏳ Awaiting +1 ACK · " title="Answered by team — awaiting your +1 ACK (${esc(dur)})">⏳ Awaiting +1 ACK · ${esc(dur)}</span>`;
    }
    return `<span class="sr-await-pill is-blue" data-await-ts="${esc(ep)}" data-await-prefix="🕒 FYI · " title="Received ${esc(dur)} ago">🕒 FYI · ${esc(dur)}</span>`;
  }

  function fmtIsoShort(iso) {
    if (!iso) return 'never';
    try {
      const d = new Date(iso);
      return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    } catch (_) {
      return String(iso);
    }
  }

  function getRawPoolForSubtab(data) {
    if (!data) return [];
    const cRank = { RED: 4, YELLOW: 3, GREEN: 2, BLUE: 1 };
    const base = _activeSubtab === 'slack'
      ? (data.threads || [])
      : (_activeSubtab === 'email' ? (data.emails || []) : [].concat(data.threads || [], data.emails || []));

    return base.slice().sort((a, b) => {
      const ca = a.state === 'CLOSED' ? 0 : (cRank[itemCouncilColor(a)] || 1);
      const cb = b.state === 'CLOSED' ? 0 : (cRank[itemCouncilColor(b)] || 1);
      if (cb !== ca) return cb - ca;
      if ((b.sender_persona === 'leadership') !== (a.sender_persona === 'leadership')) {
        return b.sender_persona === 'leadership' ? 1 : -1;
      }
      return Number(b.urgency_score || 0) - Number(a.urgency_score || 0);
    });
  }

  function commitmentBadgeHtml(item) {
    if (!item || !item.commitment_kind || item.ignored) return '';
    const isMine = item.commitment_kind === 'owed_by_me';
    const prefix = isMine ? '⏰ You promised' : '⏰ Follow-Up';
    const due = item.commitment_due_label ? ` · ${item.commitment_due_label}` : '';
    const tip = item.commitment_excerpt ? ` title="${esc(item.commitment_excerpt)}"` : '';
    return `<span class="sr-ticket-chip" style="border-color:rgba(217,119,6,0.45);background:rgba(245,158,11,0.12);color:#b45309;"${tip}>${esc(prefix + due)}</span>`;
  }

  function computeSpectrumCounts(pool) {
    const c = { OPEN: 0, RED: 0, YELLOW: 0, GREEN: 0, BLUE: 0, CLOSED: 0, IGNORED: 0, LEAD_OPEN: 0, COMMITMENTS: 0 };
    (pool || []).forEach((it) => {
      if (it.ignored) {
        c.IGNORED += 1;
        return;
      }
      if (it.state === 'CLOSED') {
        c.CLOSED += 1;
        return;
      }
      c.OPEN += 1;
      const col = itemCouncilColor(it);
      c[col] = (c[col] || 0) + 1;
      if (it.sender_persona === 'leadership') c.LEAD_OPEN += 1;
      if (it.commitment_kind) c.COMMITMENTS += 1;
    });
    return c;
  }

  function filterPool(pool) {
    const q = (_searchQuery || '').trim().toLowerCase();
    return (pool || []).filter((t) => {
      if (_colorFilter === 'IGNORED') {
        if (!t.ignored) return false;
      } else {
        if (t.ignored) return false;
        if (_colorFilter === 'OPEN' && t.state === 'CLOSED') return false;
        if (_colorFilter === 'CLOSED' && t.state !== 'CLOSED') return false;
        if (_colorFilter !== 'OPEN' && _colorFilter !== 'CLOSED') {
          if (t.state === 'CLOSED') return false;
          if (itemCouncilColor(t) !== _colorFilter) return false;
        }
      }
      if (_commitOnly && !t.commitment_kind) return false;
      if (_personaFilter !== 'ALL' && t.sender_persona !== _personaFilter) return false;
      if (_channelFilter && t.channel_name !== _channelFilter) return false;
      if (q) {
        const blob = [
          t.channel_name,
          t.subject || '',
          t.asker_name,
          t.asker_title || '',
          t.latest_responder_name,
          t.question_excerpt,
          t.latest_reply_excerpt,
          t.ai_summary,
          (t.ticket_refs || []).join(' '),
        ].join(' ').toLowerCase();
        if (!blob.includes(q)) return false;
      }
      return true;
    });
  }

  async function postThreadAction(threadKey, action, message) {
    const resp = await fetch('/api/mirchi/ack', {
      method: 'POST',
      credentials: 'same-origin',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({
        thread_key: threadKey,
        action: action,
        message: message || '👍 Confirmed — thanks!',
      }),
    });
    if (!resp.ok) {
      let detail = 'HTTP ' + resp.status;
      try {
        const j = await resp.json();
        if (j && j.detail) detail = j.detail;
      } catch (_) { /* ignore */ }
      throw new Error(detail);
    }
    return resp.json();
  }

  function getSmritiPinMeta(threadKey) {
    const map = (_payload && _payload.smriti_summary && _payload.smriti_summary.pinned_threads)
      || (window.MirchiAppState && window.MirchiAppState.pinnedThreads)
      || {};
    return map[threadKey] || null;
  }

  async function pinItemToSmriti(item, countdownMinutes) {
    if (!item) return;
    const isEmail = item.source === 'email' || String(item.thread_key || '').startsWith('gmail:');
    const col = itemCouncilColor(item);
    let effCountdown = Number(countdownMinutes || 0);
    if (!effCountdown && item.commitment_due_ts) {
      const minsLeft = Math.round((Number(item.commitment_due_ts) * 1000 - Date.now()) / 60000);
      if (minsLeft > 5) effCountdown = minsLeft;
    }
    const resp = await fetch('/api/smriti/pin', {
      method: 'POST',
      credentials: 'same-origin',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({
        thread_key: item.thread_key,
        source: isEmail ? 'email' : 'slack',
        channel_or_subject: isEmail ? (item.subject || item.channel_name) : item.channel_name,
        asker_name: item.asker_name || 'Colleague',
        summary_text: item.commitment_excerpt || item.ai_summary || item.question_excerpt || '',
        permalink: item.permalink || '',
        council_color: col,
        sender_persona: item.sender_persona || 'engineer',
        countdown_minutes: effCountdown,
      }),
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const j = await resp.json();
    if (_payload && j.summary) {
      _payload.smriti_summary = j.summary;
    }
    if (window.updateSmritiBadgeFromSummary && j.summary) {
      window.updateSmritiBadgeFromSummary(j.summary);
    }
    if (window.notifySmritiIframeRefresh) {
      window.notifySmritiIframeRefresh();
    }
    if (window.showMirchiBannerToast) {
      const verb = j.status === 'already_pinned' ? 'Already pinned in ☀ Smriti' : 'Pinned to ☀ Smriti';
      window.showMirchiBannerToast(`🌶️ ${verb}!`);
    }
    const el = document.getElementById('page-mirchi-radar');
    if (el && _payload) renderWorkbench(el, _payload);
    return j;
  }

  function applyOptimisticTransition(item, newState, currentFiltered) {
    if (!item || !_payload) return;
    const idx = currentFiltered.findIndex((x) => x.thread_key === item.thread_key);
    if (newState === 'IGNORED') {
      item.ignored = true;
      item.state = 'CLOSED';
      item.urgency_score = 5;
      item.council_priority = 'LOW';
      item.council_color = 'BLUE';
      item.council_bucket = 'misc';
      item.council_consensus = 'Ignored by Owner · Muted from Warning Graph';
    } else if (newState === 'CLOSED') {
      item.ignored = false;
      item.state = 'CLOSED';
      item.urgency_score = 8;
      item.council_priority = 'LOW';
      item.council_color = 'GREEN';
      item.council_bucket = 'misc';
    } else if (newState === 'UNRESOLVED_DIRECT') {
      item.ignored = false;
      item.state = 'UNRESOLVED_DIRECT';
      item.urgency_score = 78;
      item.council_priority = 'HIGH';
      item.council_color = 'RED';
      item.council_bucket = 'immediate';
    } else {
      item.state = newState;
    }
    const leavingActiveSlice =
      (newState === 'IGNORED' && _colorFilter !== 'IGNORED') ||
      (newState === 'CLOSED' && _colorFilter !== 'CLOSED') ||
      (newState === 'UNRESOLVED_DIRECT' && (_colorFilter === 'CLOSED' || _colorFilter === 'IGNORED'));
    if (leavingActiveSlice && currentFiltered.length > 1) {
      const nextCandidate = currentFiltered[idx + 1] || currentFiltered[idx - 1];
      if (nextCandidate) _selectedKey = nextCandidate.thread_key;
    }
    const el = document.getElementById('page-mirchi-radar');
    if (el) renderWorkbench(el, _payload);
  }

  // ── Visualizer A: Unified GitLab Activity Grid (`▦ Unified Grid`) ───────────

  function renderGitLabGridHtml(items, selectedItem, specCounts) {
    if (!items.length) {
      const isIgnView = _colorFilter === 'IGNORED';
      const emptyTitle = isIgnView
        ? 'Viewing Muted / Ignored Threads (⊘)'
        : 'No items match the active filter';
      const emptySub = isIgnView
        ? `${esc(specCounts.IGNORED || 0)} muted item(s) hidden from the priority heatmap — click below to return to your ${esc(specCounts.OPEN || 0)} open items (${esc(specCounts.RED || 0)} RED).`
        : `Active filter hid all ${esc(specCounts.OPEN || 0)} open items.`;
      return `
        <div style="height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;padding:8px 14px;text-align:center;">
          <div style="font-size:12px;font-weight:700;color:var(--sr-ink);">${emptyTitle}</div>
          <div style="font-size:11px;color:var(--sr-muted);max-width:460px;">${emptySub}</div>
          <button type="button" class="sr-btn sr-btn-primary" data-sr-color="OPEN" style="margin-top:2px;padding:4px 12px;font-size:11px;">
            ← Show All Open (${esc(specCounts.OPEN || 0)})
          </button>
        </div>
      `;
    }
    const rows = 5;
    const cols = Math.max(11, Math.ceil(items.length / rows));
    const rowLabels = ['T1', 'T2', 'T3', 'T4', 'T5'];
    const rowTips = [
      'Slot 1 of each 5-item priority column (sorted left->right: RED -> YELLOW -> GREEN -> BLUE)',
      'Slot 2 of each 5-item priority column',
      'Slot 3 of each 5-item priority column',
      'Slot 4 of each 5-item priority column',
      'Slot 5 of each 5-item priority column',
    ];

    let matrixHtml = '';
    for (let r = 0; r < rows; r++) {
      let cells = '';
      for (let c = 0; c < cols; c++) {
        const idx = c * rows + r;
        const it = items[idx];
        if (!it) {
          cells += `<span class="sr-gl-cell c-EMPTY"></span>`;
        } else {
          const col = itemCouncilColor(it);
          const isSel = selectedItem && it.thread_key === selectedItem.thread_key;
          const isLead = it.sender_persona === 'leadership';
          const tip = `#${idx + 1} · ${col} · ${it.asker_name} · ${it.source === 'email' ? (it.subject || '') : ('#' + it.channel_name)} (${fmtAge(it.age_hours)}) — Click to flap open details`;
          const animStyle = _freshPopulateAnim ? ` style="animation-delay:${Math.min(360, c * 18 + r * 10)}ms"` : '';
          cells += `<span class="sr-gl-cell c-${esc(col)} ${isLead ? 'is-lead' : ''} ${isSel ? 'is-selected' : ''}" data-sr-glidx="${idx}" title="${esc(tip)}"${animStyle}></span>`;
        }
      }
      matrixHtml += `<div class="sr-gl-row"><span class="sr-gl-daylbl" title="${esc(rowTips[r])}">${rowLabels[r]}</span>${cells}</div>`;
    }

    return `
      <div class="sr-gl-wrap">
        <div class="sr-gl-matrix">${matrixHtml}</div>
        <div class="sr-gl-summary">
          <div class="sr-gl-stat" data-sr-color-jump="RED">
            <div class="sr-gl-stat-num" style="color:var(--c-red);">${esc(specCounts.RED)}</div>
            <div class="sr-gl-stat-lbl">RED · Input</div>
          </div>
          <div class="sr-gl-stat" data-sr-color-jump="YELLOW">
            <div class="sr-gl-stat-num" style="color:var(--c-yellow);">${esc(specCounts.YELLOW)}</div>
            <div class="sr-gl-stat-lbl">YELLOW · DRI</div>
          </div>
          <div class="sr-gl-stat" data-sr-color-jump="GREEN">
            <div class="sr-gl-stat-num" style="color:var(--c-green);">${esc(specCounts.GREEN)}</div>
            <div class="sr-gl-stat-lbl">GREEN · +1 ACK</div>
          </div>
          <div class="sr-gl-stat" data-sr-color-jump="BLUE">
            <div class="sr-gl-stat-num" style="color:var(--c-blue);">${esc(specCounts.BLUE)}</div>
            <div class="sr-gl-stat-lbl">BLUE · FYI</div>
          </div>
        </div>
      </div>
    `;
  }

  // ── Visualizer B: Side-by-Side Slack + Email GitLab Heatmap (`▦ Split GitLab`) ──

  function sortItemsForHeatmap(rawList) {
    const cRank = { RED: 4, YELLOW: 3, GREEN: 2, BLUE: 1 };
    return (rawList || []).slice().sort((a, b) => {
      const ca = a.state === 'CLOSED' ? 0 : (cRank[itemCouncilColor(a)] || 1);
      const cb = b.state === 'CLOSED' ? 0 : (cRank[itemCouncilColor(b)] || 1);
      if (cb !== ca) return cb - ca;
      if ((b.sender_persona === 'leadership') !== (a.sender_persona === 'leadership')) {
        return b.sender_persona === 'leadership' ? 1 : -1;
      }
      return Number(b.urgency_score || 0) - Number(a.urgency_score || 0);
    });
  }

  function buildHalfMatrixHtml(items, selectedItem, minCols) {
    const rows = 5;
    const cols = Math.max(minCols || 10, Math.ceil((items || []).length / rows));
    const rowLabels = ['T1', 'T2', 'T3', 'T4', 'T5'];
    let matrixHtml = '';
    for (let r = 0; r < rows; r++) {
      let cells = '';
      for (let c = 0; c < cols; c++) {
        const idx = c * rows + r;
        const it = items[idx];
        if (!it) {
          cells += `<span class="sr-gl-cell c-EMPTY"></span>`;
        } else {
          const col = itemCouncilColor(it);
          const isSel = selectedItem && it.thread_key === selectedItem.thread_key;
          const isLead = it.sender_persona === 'leadership';
          const srcTag = it.source === 'email' ? 'EMAIL' : 'SLACK';
          const tip = `#${idx + 1} [${srcTag} · ${col}] ${it.asker_name} · ${it.source === 'email' ? (it.subject || '') : ('#' + it.channel_name)} (${fmtAge(it.age_hours)}) — Click for Details`;
          const animStyle = _freshPopulateAnim ? ` style="animation-delay:${Math.min(360, c * 18 + r * 10)}ms"` : '';
          cells += `<span class="sr-gl-cell c-${esc(col)} ${isLead ? 'is-lead' : ''} ${isSel ? 'is-selected' : ''}" data-sr-tkey="${esc(it.thread_key)}" data-sr-tsrc="${esc(it.source === 'email' ? 'email' : 'slack')}" title="${esc(tip)}"${animStyle}></span>`;
        }
      }
      const rTip = `Priority Tier row ${r + 1} of 5 — items fill top-to-bottom (T1->T5), then left-to-right from highest urgency (RED ◆) to FYI (BLUE)`;
      matrixHtml += `<div class="sr-gl-row"><span class="sr-gl-daylbl" title="${esc(rTip)}">${rowLabels[r]}</span>${cells}</div>`;
    }
    return `<div class="sr-gl-split-matrix">${matrixHtml}</div>`;
  }

  function renderSplitGitLabHtml(data, selectedItem) {
    if (_colorFilter === 'IGNORED') {
      const allSpec = computeSpectrumCounts([].concat(data.threads || [], data.emails || []));
      return `
        <div style="height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;padding:8px 14px;text-align:center;">
          <div style="font-size:12px;font-weight:700;color:var(--sr-ink);">Viewing Muted / Ignored Threads (⊘)</div>
          <div style="font-size:11px;color:var(--sr-muted);max-width:460px;">${esc(allSpec.IGNORED || 0)} muted item(s) excluded from Slack &amp; Email heatmaps — click below to return to your ${esc(allSpec.OPEN || 0)} open items (${esc(allSpec.RED || 0)} RED).</div>
          <button type="button" class="sr-btn sr-btn-primary" data-sr-color="OPEN" style="margin-top:2px;padding:4px 12px;font-size:11px;">
            ← Show All Open (${esc(allSpec.OPEN || 0)})
          </button>
        </div>
      `;
    }
    const slackAll = sortItemsForHeatmap((data.threads || []).filter((t) => !t.ignored));
    const emailAll = sortItemsForHeatmap((data.emails || []).filter((t) => !t.ignored));
    const slackItems = filterPool(slackAll);
    const emailItems = filterPool(emailAll);
    const slackSpec = computeSpectrumCounts(slackAll);
    const emailSpec = computeSpectrumCounts(emailAll);

    const emailBody = (!emailItems.length && !data.gmail_connected)
      ? `<div style="flex:1;display:flex;align-items:center;justify-content:center;font-size:10.5px;color:var(--sr-muted);text-align:center;padding:4px 8px;">
           Connect local Gmail (<code>~/.gmail-mcp</code>) to populate Email cells.
         </div>`
      : buildHalfMatrixHtml(emailItems, selectedItem, 10);

    return `
      <div class="sr-gl-split-wrap">
        <div class="sr-gl-half is-slack">
          <div class="sr-gl-half-head">
            <span class="sr-gl-half-title" data-sr-jump-subtab="slack" title="Click to focus Slack stream">
              <span class="sr-src-dot sr-src-dot-slack"></span> 💬 Slack <span class="sr-mono" style="font-size:9.5px;color:var(--sr-muted);">(${esc(slackItems.length)})</span>
            </span>
            <div class="sr-gl-half-pills">
              <span class="sr-gl-mini-pill c-RED" data-sr-split-jump="slack:RED" title="Filter Slack RED">${esc(slackSpec.RED)}R</span>
              <span class="sr-gl-mini-pill c-YELLOW" data-sr-split-jump="slack:YELLOW" title="Filter Slack YELLOW">${esc(slackSpec.YELLOW)}Y</span>
              <span class="sr-gl-mini-pill c-GREEN" data-sr-split-jump="slack:GREEN" title="Filter Slack GREEN">${esc(slackSpec.GREEN)}G</span>
              <span class="sr-gl-mini-pill c-BLUE" data-sr-split-jump="slack:BLUE" title="Filter Slack BLUE">${esc(slackSpec.BLUE)}B</span>
            </div>
          </div>
          ${buildHalfMatrixHtml(slackItems, selectedItem, 10)}
        </div>

        <div class="sr-gl-half is-email">
          <div class="sr-gl-half-head">
            <span class="sr-gl-half-title" data-sr-jump-subtab="email" title="Click to focus Email stream">
              <span class="sr-src-dot sr-src-dot-email"></span> ✉️ Email <span class="sr-mono" style="font-size:9.5px;color:var(--sr-muted);">(${esc(emailItems.length)})</span>
            </span>
            <div class="sr-gl-half-pills">
              <span class="sr-gl-mini-pill c-RED" data-sr-split-jump="email:RED" title="Filter Email RED">${esc(emailSpec.RED)}R</span>
              <span class="sr-gl-mini-pill c-YELLOW" data-sr-split-jump="email:YELLOW" title="Filter Email YELLOW">${esc(emailSpec.YELLOW)}Y</span>
              <span class="sr-gl-mini-pill c-GREEN" data-sr-split-jump="email:GREEN" title="Filter Email GREEN">${esc(emailSpec.GREEN)}G</span>
              <span class="sr-gl-mini-pill c-BLUE" data-sr-split-jump="email:BLUE" title="Filter Email BLUE">${esc(emailSpec.BLUE)}B</span>
            </div>
          </div>
          ${emailBody}
        </div>
      </div>
    `;
  }

  // ── Flap-Open Right Pane: Live Thread Inspector + Council Verdict + Composer ──

  function renderInspectorHtml(item, data) {
    if (!item) {
      return `
        <div style="height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;color:var(--sr-muted);text-align:center;gap:6px;padding:20px;">
          <div style="font-size:20px;">🌶️</div>
          <div style="font-family:var(--sr-font-serif);font-size:15px;font-weight:700;color:var(--sr-ink);">Zero Items Selected</div>
          <button type="button" class="sr-btn" id="sr-insp-close-flap">◂ Fold Flap</button>
        </div>
      `;
    }

    const isEmail = item.source === 'email' || String(item.thread_key || '').startsWith('gmail:');
    const col = itemCouncilColor(item);
    const ownerFirst = ((data.owner && data.owner.name) || 'you').split(' ')[0];
    const jiraBase = data.jira_base_url || '';

    const defaultAckText = item.state === 'DELEGATED_NEEDS_ACK' && item.latest_responder_name
      ? `👍 Confirmed — thanks ${item.latest_responder_name.split(' ')[0]}!`
      : '👍 Acknowledged — following up on this.';

    const ticketHtml = (item.ticket_refs || [])
      .map((k) => jiraBase
        ? `<a class="sr-ticket-chip" href="${esc(jiraBase.replace(/\/$/, ''))}/browse/${encodeURIComponent(k)}" target="_blank" rel="noopener" style="text-decoration:none;">${esc(k)} ↗</a>`
        : `<span class="sr-ticket-chip">${esc(k)}</span>`)
      .join('');

    const isWide = document.body.classList.contains('is-wide-surface') || window.innerWidth >= 1220;
    const isSplitLayout = Boolean(window.MirchiAppState && window.MirchiAppState.appMode === 'mirchi_smriti') && !isWide;
    const foldLabel = isSplitLayout ? '← Back to Stream' : '✕ Fold';

    return `
      <div class="sr-detail-head">
        <div class="sr-detail-toprow">
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;min-width:0;">
            <span class="sr-src-pill ${isEmail ? 'sr-src-pill-email' : 'sr-src-pill-slack'}">${isEmail ? '✉️ EMAIL' : '💬 SLACK'}</span>
            ${colorPillHtml(item)}
            ${personaBadgeHtml(item)}
            ${awaitingReplyTimerHtml(item)}
            <span class="sr-mono" style="font-size:9.8px;color:var(--sr-muted);white-space:nowrap;">Urg ${esc(item.urgency_score)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;flex-wrap:wrap;">
            <button type="button" class="sr-btn sr-btn-smriti ${getSmritiPinMeta(item.thread_key) ? 'is-pinned' : ''}" id="sr-insp-pin-smriti" title="Pin to Smriti Scratchpad (S)">
              ${getSmritiPinMeta(item.thread_key) ? '☀ In Smriti' : '☀ +Smriti'}
            </button>
            ${item.permalink ? `
              <a class="sr-btn sr-btn-primary" href="${esc(item.permalink)}" target="_blank" rel="noopener" title="Shortcut: O">
                ${isEmail ? 'Gmail ↗' : 'Slack ↗'}
              </a>
            ` : ''}
            ${item.ignored ? `
              <button type="button" class="sr-btn" id="sr-insp-reopen">↺ Restore</button>
            ` : (item.state !== 'CLOSED' ? `
              <button type="button" class="sr-btn" id="sr-insp-dismiss" title="Mark Done (E)">✓</button>
              <button type="button" class="sr-btn sr-btn-ignore" id="sr-insp-ignore" title="Ignore / Mute (X)">⊘</button>
            ` : `
              <button type="button" class="sr-btn" id="sr-insp-reopen">↺</button>
            `)}
            <button type="button" class="sr-btn" id="sr-insp-close-flap" title="Close details (Esc)">${foldLabel}</button>
          </div>
        </div>
        <div>
          <h3 class="sr-detail-title">${isEmail ? esc(item.subject || item.channel_name) : ('#' + esc(item.channel_name))}</h3>
          <div style="font-size:10.5px;color:var(--sr-muted);margin-top:2px;">
            From <b style="color:var(--sr-ink);">${esc(item.asker_name)}</b>${item.asker_title ? ` (${esc(item.asker_title)})` : ''}
          </div>
        </div>
      </div>

      <div class="sr-detail-scroll">
        ${(ticketHtml || item.commitment_kind) ? `<div style="display:flex;gap:5px;flex-wrap:wrap;align-items:center;">${commitmentBadgeHtml(item)}${ticketHtml}</div>` : ''}

        <div>
          <div class="sr-mono" style="font-size:9.5px;font-weight:700;color:var(--sr-muted);text-transform:uppercase;letter-spacing:0.05em;margin-bottom:3px;">
            ${isEmail ? 'Inbound Email Snippet' : 'Inbound Slack Mention'}
          </div>
          <div class="sr-quote-box c-${esc(col)}">${esc(item.question_excerpt || '(No preview text)')}</div>
        </div>

        ${item.latest_reply_excerpt ? `
        <div>
          <div class="sr-mono" style="font-size:9.5px;font-weight:700;color:var(--sr-muted);text-transform:uppercase;letter-spacing:0.05em;margin-bottom:3px;">
            Latest Reply · <b style="color:var(--sr-ink);">${esc(item.latest_responder_name || 'Teammate')}</b>
            ${item.latest_responder_team ? '<span class="sr-ticket-chip" style="margin-left:5px;">Team DRI</span>' : ''}
          </div>
          <div class="sr-quote-box is-reply">${esc(item.latest_reply_excerpt)}</div>
        </div>
        ` : ''}

        <div class="sr-council-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <span class="sr-mono" style="font-size:9.5px;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;color:var(--sr-muted);">
              ⚖️ 2-Seat Council · ${esc(item.council_consensus || ('Council ' + col))}
            </span>
            <span class="sr-cpill sr-cpill-${esc(col)}">Council ${esc(col)}</span>
          </div>
          <div style="font-size:11.5px;font-weight:600;color:var(--sr-ink);">${esc(item.ai_summary)}</div>
          ${(item.council_advocate || item.council_skeptic) ? `
            <div class="sr-council-box">
              <div class="sr-council-seat"><b>Advocate:</b> ${esc(item.council_advocate || '—')}</div>
              <div class="sr-council-seat"><b>Skeptic:</b> ${esc(item.council_skeptic || '—')}</div>
            </div>
          ` : ''}
        </div>
      </div>

      ${!isEmail ? `
      <div class="sr-composer">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;">
          <span style="font-size:10.5px;font-weight:650;color:var(--sr-ink);">1-Click Reply (as ${esc(ownerFirst)})</span>
          <div style="display:flex;gap:4px;flex-wrap:wrap;">
            <button type="button" class="sr-mini-act" data-sr-preset="👍 Confirmed — thanks!">👍 Confirmed</button>
            <button type="button" class="sr-mini-act" data-sr-preset="+1 — aligned, thank you!">+1 Aligned</button>
            <button type="button" class="sr-mini-act" data-sr-preset="On it — our team will follow up shortly here.">On it</button>
          </div>
        </div>
        <div class="sr-composer-row">
          <textarea class="sr-textarea" id="sr-insp-reply-text" rows="1">${esc(defaultAckText)}</textarea>
          <button type="button" class="sr-btn sr-btn-ack" id="sr-insp-send-ack" style="height:32px;flex-shrink:0;">Send ↵</button>
        </div>
        <div id="sr-insp-status" style="font-size:10.5px;color:var(--sr-muted);display:none;"></div>
      </div>
      ` : `<div class="sr-composer" style="flex-direction:row;align-items:center;justify-content:space-between;"><span style="font-size:10.5px;color:var(--sr-muted);">Press <span class="sr-kbd">O</span> to reply in Gmail or <span class="sr-kbd">E</span> to mark Done.</span><a class="sr-btn sr-btn-primary" href="${esc(item.permalink || '#')}" target="_blank" rel="noopener">Reply in Gmail ↗</a></div>`}
    `;
  }

  // ── Master Workbench Render ─────────────────────────────────────────────────

  function renderWorkbench(el, data) {
    _payload = data;
    if (data && data.smriti_summary && window.updateSmritiBadgeFromSummary) {
      window.updateSmritiBadgeFromSummary(data.smriti_summary);
    }
    const theme = resolveTheme();
    const scanState = (data && data.scan_state) || {};
    if (scanState.last_completed_at) {
      _lastSeenCompletedAt = scanState.last_completed_at;
    }
    const isScanning = Boolean(scanState.running);
    const scanPct = Math.max(6, Math.min(99, Number(scanState.progress_pct || 12)));
    const scanLabel = String(scanState.phase_label || 'Scanning Slack & Gmail threads…');
    const ringCircumference = 100.53; // 2 * pi * 16
    const ringOffset = (ringCircumference * (1 - scanPct / 100)).toFixed(2);

    const rawPool = getRawPoolForSubtab(data);
    const specCounts = computeSpectrumCounts(rawPool);
    const filtered = filterPool(rawPool);

    let selectedItem = filtered.find((x) => x.thread_key === _selectedKey) || filtered[0] || null;
    _selectedKey = selectedItem ? selectedItem.thread_key : '';
    if (!selectedItem && _detailFlapOpen) {
      setDetailFlap(false);
    }

    const allSpec = computeSpectrumCounts([].concat(data.threads || [], data.emails || []));
    const slackSpec = computeSpectrumCounts(data.threads || []);
    const emailSpec = computeSpectrumCounts(data.emails || []);

    const hasActiveFacet = _colorFilter !== 'OPEN' || _personaFilter !== 'ALL' || _commitOnly || Boolean(_channelFilter) || Boolean(_searchQuery);

    // Prune `_selectedBulkKeys` so only currently-open GREEN/BLUE items remain selected
    const allOpenEligibleMap = new Map();
    [].concat(data.threads || [], data.emails || []).forEach((it) => {
      if (isBulkEligibleItem(it)) allOpenEligibleMap.set(it.thread_key, it);
    });
    Array.from(_selectedBulkKeys).forEach((k) => {
      if (!allOpenEligibleMap.has(k)) _selectedBulkKeys.delete(k);
    });

    const visibleEligible = filtered.filter(isBulkEligibleItem);
    const visibleGreen = visibleEligible.filter((it) => itemCouncilColor(it) === 'GREEN');
    const visibleBlue = visibleEligible.filter((it) => itemCouncilColor(it) === 'BLUE');
    const selectedVisibleItems = visibleEligible.filter((it) => _selectedBulkKeys.has(it.thread_key));
    const selectedSlackGreenCount = selectedVisibleItems.filter((it) => it.source !== 'email' && itemCouncilColor(it) === 'GREEN').length;
    const allVisibleEligibleChecked = visibleEligible.length > 0 && selectedVisibleItems.length === visibleEligible.length;

    const showBulkBar = visibleEligible.length > 0 && (_colorFilter === 'GREEN' || _colorFilter === 'BLUE' || _colorFilter === 'OPEN');
    const bulkBarHtml = showBulkBar ? `
      <div class="sr-bulk-bar" id="sr-bulk-bar" role="region" aria-label="Bulk Triage for GREEN &amp; BLUE Items">
        <div class="sr-bulk-left">
          <button type="button" class="sr-bulk-pill" id="sr-bulk-select-all" title="Select / deselect all visible GREEN &amp; BLUE items (RED &amp; YELLOW are never bulk-selected)">
            ${allVisibleEligibleChecked ? '☑ Deselect All' : `☐ Select All ${_colorFilter === 'GREEN' ? 'GRN' : (_colorFilter === 'BLUE' ? 'BLU' : 'GRN+BLU')} (${esc(visibleEligible.length)})`}
          </button>
          ${(_colorFilter === 'OPEN' && visibleGreen.length > 0 && visibleBlue.length > 0) ? `
            <button type="button" class="sr-bulk-pill is-green" id="sr-bulk-sel-green" title="Select all ${esc(visibleGreen.length)} GREEN (+1 ACK Ready) items">☑ GRN (${esc(visibleGreen.length)})</button>
            <button type="button" class="sr-bulk-pill is-blue" id="sr-bulk-sel-blue" title="Select all ${esc(visibleBlue.length)} BLUE (FYI / Broadcast) items">☑ BLU (${esc(visibleBlue.length)})</button>
          ` : ''}
          ${selectedVisibleItems.length > 0 ? `
            <span class="sr-mono" style="font-size:10px;font-weight:700;color:var(--sr-ink);">${esc(selectedVisibleItems.length)} selected</span>
            <button type="button" class="sr-bulk-pill" id="sr-bulk-clear" style="padding:2px 6px;">✕ Clear</button>
          ` : `<span style="color:var(--sr-muted);font-size:10px;">Bulk actions enabled for <b>GRN</b> &amp; <b>BLU</b> only</span>`}
        </div>
        <div class="sr-bulk-right">
          ${selectedSlackGreenCount > 0 ? `
            <button type="button" class="sr-bulk-pill is-green" id="sr-bulk-act-ack" title="Post 👍 +1 ACK reply in Slack on ${esc(selectedSlackGreenCount)} GREEN thread(s) &amp; mark selected Done">
              👍 Post +1 ACK (${esc(selectedSlackGreenCount)})
            </button>
          ` : ''}
          <button type="button" class="sr-bulk-pill is-done" id="sr-bulk-act-done" ${selectedVisibleItems.length === 0 ? 'disabled' : ''} title="Mark selected GREEN/BLUE items Done locally (zero Slack posts)">
            ✓ Mark Done (${esc(selectedVisibleItems.length)})
          </button>
          <button type="button" class="sr-bulk-pill is-ignore" id="sr-bulk-act-ignore" ${selectedVisibleItems.length === 0 ? 'disabled' : ''} title="Mute / Ignore selected GREEN/BLUE threads permanently">
            ⊘ Mute (${esc(selectedVisibleItems.length)})
          </button>
        </div>
      </div>
    ` : '';

    const queueRowsHtml = filtered.length
      ? filtered.map((it, idx) => {
          const isEmail = it.source === 'email';
          const col = it.ignored ? 'IGNORED' : itemCouncilColor(it);
          const isSel = selectedItem && it.thread_key === selectedItem.thread_key;
          const isExpandedRow = isSel && _detailFlapOpen;
          const bulkEligible = isBulkEligibleItem(it);
          const isBulkChecked = bulkEligible && _selectedBulkKeys.has(it.thread_key);
          const chkHtml = bulkEligible
            ? `<input type="checkbox" class="sr-row-chk" data-sr-bulkchk="${esc(it.thread_key)}" ${isBulkChecked ? 'checked' : ''} onclick="event.stopPropagation();" title="Select ${esc(col)} item for bulk action" />`
            : '';
          const chanDisp = isEmail ? (it.subject || it.channel_name) : ('#' + it.channel_name);
          const tickets = (it.ticket_refs || []).slice(0, 2).map((k) => `<span class="sr-ticket-chip">${esc(k)}</span>`).join('');
          const chanNodeHtml = it.permalink
            ? `<a class="sr-qitem-chan sr-chan-link" href="${esc(it.permalink)}" target="_blank" rel="noopener" onclick="event.stopPropagation();" title="Open ${isEmail ? 'Email in Gmail' : 'Slack thread'} (${esc(chanDisp)})">${esc(chanDisp)} ↗</a>`
            : `<span class="sr-qitem-chan" title="${esc(chanDisp)}">${esc(chanDisp)}</span>`;
          const jumpPillHtml = it.permalink
            ? `<a class="sr-open-link ${isEmail ? 'is-email' : 'is-slack'}" href="${esc(it.permalink)}" target="_blank" rel="noopener" onclick="event.stopPropagation();" title="Jump straight to actual ${isEmail ? 'Gmail thread' : 'Slack conversation'} (Shortcut: O)">${isEmail ? '✉️ Open Gmail ↗' : '💬 Open Slack ↗'}</a>`
            : `<span class="sr-src-pill ${isEmail ? 'sr-src-pill-email' : 'sr-src-pill-slack'}">${isEmail ? '✉️ EMAIL' : '💬 SLACK'}</span>`;
          return `
            <div class="sr-qitem ${isSel ? 'is-selected' : ''} ${isBulkChecked ? 'is-bulk-checked' : ''}" data-ccolor="${esc(col)}" data-sr-qidx="${idx}">
              <div class="sr-qitem-top">
                <div class="sr-qitem-meta">
                  ${chkHtml}
                  ${colorPillHtml(it)}
                  ${personaBadgeHtml(it)}
                  ${chanNodeHtml}
                </div>
                <div class="sr-qitem-actions" onclick="event.stopPropagation();">
                  <button type="button" class="sr-mini-act is-smriti ${getSmritiPinMeta(it.thread_key) ? 'is-pinned' : ''}" data-sr-qsmriti="${idx}" title="Pin to ☀ Smriti Scratchpad (S)">${getSmritiPinMeta(it.thread_key) ? '☀' : '+☀'}</button>
                  ${(!isEmail && it.state !== 'CLOSED' && !it.ignored) ? `<button type="button" class="sr-mini-act is-ack" data-sr-qack="${idx}" title="Quick +1 ACK (A)">👍 ACK</button>` : ''}
                  ${(it.state !== 'CLOSED' && !it.ignored) ? `<button type="button" class="sr-mini-act" data-sr-qdone="${idx}" title="Mark Done (E)">✓</button>` : ''}
                  ${!it.ignored ? `<button type="button" class="sr-mini-act is-ignore" data-sr-qignore="${idx}" title="Ignore / Mute (X)">⊘</button>` : `<button type="button" class="sr-mini-act" data-sr-qunignore="${idx}" title="Restore">↺</button>`}
                  <button type="button" class="sr-mini-act is-flap ${isExpandedRow ? 'is-open' : ''}" data-sr-qflap="${idx}" title="Flap open / close full thread & Council details (Enter)">${isExpandedRow ? '◂ Fold' : 'Details ▸'}</button>
                </div>
              </div>
              <div class="sr-qitem-ask">${commitmentBadgeHtml(it)}${tickets}${formatExcerptHtml(it.question_excerpt)}</div>
              <div class="sr-qitem-sub">
                <span><b>${esc(it.asker_name)}</b>${isEmail && it.participant_count > 1 ? ` · ${esc(it.participant_count)} msgs` : ''}${it.latest_responder_name ? ` · ↪ ${esc(it.latest_responder_name.split(' ')[0])}` : ''}</span>
                <div class="sr-qitem-sub-right">
                  ${awaitingReplyTimerHtml(it)}
                  ${jumpPillHtml}
                </div>
              </div>
            </div>
          `;
        }).join('')
      : `<div style="padding:32px 16px;text-align:center;color:var(--sr-muted);">
           ${_activeSubtab === 'email' && !data.gmail_connected
             ? 'Gmail OAuth runs locally via Mirchi (<code>~/.gmail-mcp</code>).'
             : 'Zero items in this Council filter.'}
         </div>`;

    let lensInnerHtml = '';
    const graphPool = filtered.filter((it) => !it.ignored);
    const isWideSurface = document.body.classList.contains('is-wide-surface') || window.innerWidth >= 1220;
    const isSplitMode = Boolean(window.MirchiAppState && window.MirchiAppState.appMode === 'mirchi_smriti');
    const effectiveLensCollapsed = _lensCollapsed || (_detailFlapOpen && isSplitMode && !isWideSurface && !_lensManualWhenFlap);
    const scanOverlayHtml = isScanning ? `
      <div class="sr-scan-overlay" id="sr-scan-overlay" role="status" aria-live="polite">
        <div class="sr-scan-hud">
          <div class="sr-radar-orb">
            <div class="sr-radar-sweep"></div>
            <svg class="sr-radar-ring-svg" viewBox="0 0 40 40" aria-hidden="true">
              <circle cx="20" cy="20" r="16" fill="none" stroke="rgba(148,163,184,0.22)" stroke-width="3"></circle>
              <circle id="sr-scan-ring-arc" cx="20" cy="20" r="16" fill="none" stroke="var(--c-red-fill)" stroke-width="3" stroke-linecap="round" stroke-dasharray="${ringCircumference}" stroke-dashoffset="${ringOffset}"></circle>
            </svg>
            <span class="sr-radar-chili">🌶️</span>
          </div>
          <div class="sr-scan-meta">
            <div class="sr-scan-title" id="sr-scan-phase-lbl">${esc(scanLabel)}</div>
            <div class="sr-scan-sub">
              <span id="sr-scan-pct-lbl">${esc(scanPct)}%</span>
              <span>· Auto-populating grid as soon as Council arbitration finishes</span>
            </div>
          </div>
        </div>
      </div>
    ` : '';
    const gridKeyBarHtml = `
      <div class="sr-grid-keybar" aria-label="Grid Color &amp; Symbol Definitions">
        <div class="sr-grid-keyitems">
          <span class="sr-gkey" data-sr-color-jump="RED" title="Click to filter RED — Direct @you / DM / To: ask or escalation waiting on your reply/approval">
            <i class="sr-cdot sr-cdot-RED"></i><b style="color:var(--c-red);">RED:</b> Needs Your Reply / Decision
          </span>
          <span class="sr-gkey" data-sr-color-jump="YELLOW" title="Click to filter YELLOW — Team DRI investigating within SLA or ⏰ follow-up promise">
            <i class="sr-cdot sr-cdot-YELLOW"></i><b style="color:var(--c-yellow);">YEL:</b> Team DRI / ⏰ Promise
          </span>
          <span class="sr-gkey" data-sr-color-jump="GREEN" title="Click to filter GREEN — Teammate/peer already answered; tap 👍 ACK to close">
            <i class="sr-cdot sr-cdot-GREEN"></i><b style="color:var(--c-green);">GRN:</b> Answered (+1 ACK Ready)
          </span>
          <span class="sr-gkey" data-sr-color-jump="BLUE" title="Click to filter BLUE — Broadcasts, digests, and passive Cc: / FYI pings">
            <i class="sr-cdot sr-cdot-BLUE"></i><b style="color:var(--c-blue);">BLU:</b> FYI / CC Broadcast
          </span>
        </div>
        <div class="sr-grid-keyitems">
          <span class="sr-gkey-sym" title="White inner diamond inside any square = VP / Director / Sr. Manager / PM ping"><i class="sr-gkey-exec-swatch"></i> ◆ Exec / Lead</span>
          <span class="sr-gkey-sym" title="Squares fill T1→T5 top-to-bottom, ordered left-to-right from highest urgency (RED ◆) to FYI (BLUE)">T1–T5: Priority Rank · Click square to inspect</span>
        </div>
      </div>
    `;
    if (!effectiveLensCollapsed) {
      const stageCls = `sr-lens-stage${_freshPopulateAnim ? ' is-fresh-populate' : ''}`;
      if (_vizMode === 'gitlab') {
        lensInnerHtml = `<div class="${stageCls}">${renderGitLabGridHtml(graphPool, selectedItem, specCounts)}${scanOverlayHtml}</div>${gridKeyBarHtml}`;
      } else {
        lensInnerHtml = `<div class="${stageCls}">${renderSplitGitLabHtml(data, selectedItem)}${scanOverlayHtml}</div>${gridKeyBarHtml}`;
      }
    } else if (isScanning) {
      lensInnerHtml = `<div class="sr-lens-stage" style="height:62px;">${scanOverlayHtml}</div>`;
    }

    const lensHeading = _vizMode === 'gitlab'
      ? '▦ Unified GitLab Activity Map'
      : '▦ Side-by-Side Slack + Email GitLab Heatmap';

    el.innerHTML = `
      <div class="sr-root" data-theme="${esc(theme)}">
        <!-- Row 1: Compact Command Bar -->
        <div class="sr-cmdbar">
          <div class="sr-seg-tabs" role="tablist">
            <button type="button" class="sr-seg-btn ${_activeSubtab === 'overview' ? 'is-on' : ''}" data-sr-subtab="overview">
              🌶️ All <span class="sr-seg-count ${allSpec.RED ? 'is-hot' : ''}">${esc(allSpec.RED)}R · ${esc(allSpec.OPEN)}</span>
            </button>
            <button type="button" class="sr-seg-btn ${_activeSubtab === 'slack' ? 'is-on' : ''}" data-sr-subtab="slack">
              <span class="sr-src-dot sr-src-dot-slack"></span> Slack <span class="sr-seg-count ${slackSpec.RED ? 'is-hot' : ''}">${esc(slackSpec.RED)}R · ${esc(slackSpec.OPEN)}</span>
            </button>
            <button type="button" class="sr-seg-btn ${_activeSubtab === 'email' ? 'is-on' : ''}" data-sr-subtab="email">
              <span class="sr-src-dot sr-src-dot-email"></span> Email <span class="sr-seg-count ${emailSpec.RED ? 'is-hot' : ''}">${data.gmail_connected ? (esc(emailSpec.RED) + 'R · ' + esc(emailSpec.OPEN)) : 'OAuth'}</span>
            </button>
          </div>

          <div style="display:flex;align-items:center;gap:5px;flex-wrap:nowrap;">
            <input type="search" class="sr-input" id="sr-search-input" placeholder="Search… (/)" value="${esc(_searchQuery)}" style="width:138px;">
            <select class="sr-select" id="sr-lookback-select" title="Lookback window">
              <option value="7" ${_lookbackDays === 7 ? 'selected' : ''}>7d</option>
              <option value="14" ${_lookbackDays === 14 ? 'selected' : ''}>14d</option>
              <option value="30" ${_lookbackDays === 30 ? 'selected' : ''}>30d</option>
            </select>
            <button type="button" class="sr-btn sr-btn-primary ${isScanning ? 'is-scanning' : ''}" id="sr-scan-now-btn" ${isScanning ? 'disabled' : ''}>
              ${isScanning
                ? `<svg class="sr-btn-spin-svg" viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="9" stroke="rgba(255,255,255,0.28)" stroke-width="2.8"></circle><path d="M21 12a9 9 0 0 0-9-9" stroke="#ffffff" stroke-width="2.8" stroke-linecap="round"></path></svg><span>Scanning…</span>`
                : '↻ Scan'}
            </button>
          </div>
        </div>

        <!-- Row 2: Compact Council R/Y/G/B Spectrum Strip -->
        <div class="sr-filter-strip">
          <div class="sr-chip-group">
            <button type="button" class="sr-fchip ${_colorFilter === 'OPEN' ? 'is-active' : ''}" data-sr-color="OPEN">
              Open <span class="sr-fchip-num">${esc(specCounts.OPEN)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorFilter === 'RED' ? 'is-active' : ''}" data-sr-color="RED" title="Direct personal ask or active back-and-forth">
              <span class="sr-cdot sr-cdot-RED"></span> RED <span class="sr-fchip-num">${esc(specCounts.RED)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorFilter === 'YELLOW' ? 'is-active' : ''}" data-sr-color="YELLOW" title="Team DRI investigating">
              <span class="sr-cdot sr-cdot-YELLOW"></span> YEL <span class="sr-fchip-num">${esc(specCounts.YELLOW)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorFilter === 'GREEN' ? 'is-active' : ''}" data-sr-color="GREEN" title="Ready for +1 ACK">
              <span class="sr-cdot sr-cdot-GREEN"></span> GRN <span class="sr-fchip-num">${esc(specCounts.GREEN)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorFilter === 'BLUE' ? 'is-active' : ''}" data-sr-color="BLUE" title="Broadcast / CC FYI">
              <span class="sr-cdot sr-cdot-BLUE"></span> BLU <span class="sr-fchip-num">${esc(specCounts.BLUE)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorFilter === 'CLOSED' ? 'is-active' : ''}" data-sr-color="CLOSED" title="Closed threads">
              Done <span class="sr-fchip-num">${esc(specCounts.CLOSED)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorFilter === 'IGNORED' ? 'is-active' : ''}" data-sr-color="IGNORED" title="Muted threads (click again or Open to return)">
              ⊘ Muted <span class="sr-fchip-num">${esc(specCounts.IGNORED)}</span>
            </button>
          </div>

          <div class="sr-chip-group">
            <button type="button" class="sr-fchip ${_commitOnly ? 'is-active' : ''}" id="sr-toggle-commit" title="Passive Commitment Radar">
              ⏰ <span class="sr-fchip-num">${esc(specCounts.COMMITMENTS)}</span>
            </button>
            <button type="button" class="sr-fchip sr-fchip-lead ${_personaFilter === 'leadership' ? 'is-active' : ''}" id="sr-toggle-lead" title="Leadership / Exec pings only">
              ◆ <span class="sr-fchip-num">${esc(specCounts.LEAD_OPEN)}</span>
            </button>
            <button type="button" class="sr-fchip ${_colorDefsOpen ? 'is-active' : ''}" id="sr-toggle-defs" title="Show / hide Council Color &amp; Badge Definitions">
              ? Colors
            </button>
            ${hasActiveFacet ? `<button type="button" class="sr-btn" id="sr-reset-filters" style="padding:2px 6px;font-size:9.5px;">Reset</button>` : ''}
          </div>
        </div>

        ${_colorDefsOpen ? `
          <div class="sr-defs-card">
            <div><span class="sr-cdot sr-cdot-RED"></span> <b style="color:var(--c-red);">RED · Needs Your Input:</b> Direct <code>@you</code> / <code>To:</code> ask OR multi-turn thread where you haven't replied &amp; your call unblocks.</div>
            <div><span class="sr-cdot sr-cdot-YELLOW"></span> <b style="color:var(--c-yellow);">YEL · DRI Watch:</b> Co-tagged with a Team DRI actively investigating within SLA, or scheduled follow-up.</div>
            <div><span class="sr-cdot sr-cdot-GREEN"></span> <b style="color:var(--c-green);">GRN · +1 ACK Ready:</b> Answered by your team/peer with a fix — tap <code>👍 ACK</code> to confirm in Slack &amp; close.</div>
            <div><span class="sr-cdot sr-cdot-BLUE"></span> <b style="color:var(--c-blue);">BLU · Broadcast / FYI:</b> IT blasts, ServiceNow digests &amp; passive <code>Cc:</code> readouts (quarantined away from RED).</div>
            <div><b>◆ Exec:</b> VP / Director / Sr. Manager / PM &nbsp;·&nbsp; <b>◇ Peer:</b> Principal / Architect / Sr. Staff &nbsp;·&nbsp; <b>⏰:</b> Promised follow-up &nbsp;·&nbsp; <b>⊘:</b> Muted forever.</div>
          </div>
        ` : ''}

        <!-- Row 3: GitLab Heatmap Lens (Split GitLab / Unified Grid ONLY — Beehive & Flow removed) -->
        <section class="sr-lens-card">
          <div class="sr-lens-bar">
            <div class="sr-lens-title">
              <span>${lensHeading}</span>
              <div class="sr-lens-legend">
                <span><i class="sr-cdot sr-cdot-RED"></i>Act</span>
                <span><i class="sr-cdot sr-cdot-YELLOW"></i>DRI</span>
                <span><i class="sr-cdot sr-cdot-GREEN"></i>ACK</span>
                <span><i class="sr-cdot sr-cdot-BLUE"></i>FYI</span>
                <span><b>◆</b>Exec</span>
              </div>
            </div>
            <div style="display:flex;align-items:center;gap:5px;">
              <div class="sr-mode-toggle">
                <button type="button" class="sr-mode-btn ${_vizMode === 'gitlab-split' ? 'is-active' : ''}" data-sr-viz="gitlab-split" title="Side-by-Side Slack + Email GitLab Heatmap">▦ Split GitLab</button>
                <button type="button" class="sr-mode-btn ${_vizMode === 'gitlab' ? 'is-active' : ''}" data-sr-viz="gitlab" title="Unified GitLab Matrix">▦ Unified Grid</button>
              </div>
              <button type="button" class="sr-btn" id="sr-collapse-lens" style="padding:2.5px 7px;font-size:10.5px;">
                ${effectiveLensCollapsed ? '▾ Map' : '▴ Hide'}
              </button>
            </div>
          </div>
          ${lensInnerHtml}
        </section>

        <!-- Row 4: Stream Queue + On-Demand Flap-Open Detail Drawer -->
        <div class="sr-workbench ${_detailFlapOpen ? 'is-flap-open' : 'is-flap-closed'}">
          <section class="sr-queue-pane">
            <div class="sr-queue-head">
              <span>Council Stream (${esc(filtered.length)})</span>
              <span>${_detailFlapOpen ? 'Click ✕ Fold or Esc to shrink' : 'Click row or Details ▸ to flap open'}</span>
            </div>
            ${bulkBarHtml}
            <div class="sr-queue-list" id="sr-queue-list">${queueRowsHtml}</div>
          </section>

          ${_detailFlapOpen ? `
            <aside class="sr-detail-pane" id="sr-detail-pane">
              ${renderInspectorHtml(selectedItem, data)}
            </aside>
          ` : ''}
        </div>

        <!-- Row 5: Compact Keyboard Bar -->
        <div class="sr-kbd-bar">
          <div>
            <span class="sr-kbd">J</span><span class="sr-kbd">K</span> Move
            · <span class="sr-kbd">↵</span> Flap Details
            · <span class="sr-kbd">S</span> +Smriti
            · <span class="sr-kbd">A</span> ACK
            · <span class="sr-kbd">E</span> Done
            · <span class="sr-kbd">X</span> Ignore
            · <span class="sr-kbd">O</span> Open
          </div>
          <div class="sr-mono" style="font-size:9.5px;" title="Mirchi — Scoville-graded Slack &amp; email, because &quot;quick question&quot; rarely is.">🌶️ Mirchi · Scoville-graded Slack &amp; email</div>
        </div>
      </div>
    `;

    bindWorkbenchEvents(el, filtered, selectedItem);
    ensureGlobalHotkeys();
    ensureBackgroundScanWatcher();
    ensureLiveAwaitTicker();
    if (isScanning) {
      watchActiveScanAndPopulate();
    }
  }

  function ensureLiveAwaitTicker() {
    if (_awaitTickerTimer) return;
    _awaitTickerTimer = setInterval(() => {
      document.querySelectorAll('[data-await-ts]').forEach((node) => {
        const ep = Number(node.getAttribute('data-await-ts') || 0);
        if (ep <= 1_000_000_000) return;
        const pfx = node.getAttribute('data-await-prefix') || '⏳ Awaiting reply · ';
        node.textContent = pfx + fmtElapsedLive(ep, 0);
      });
    }, 30000);
  }

  function triggerFreshGridPopulate(el, data) {
    _freshPopulateAnim = true;
    renderWorkbench(el, data);
    setTimeout(() => { _freshPopulateAnim = false; }, 650);
  }

  function updateScanOverlayDom(st) {
    if (!st) return;
    const pct = Math.max(6, Math.min(99, Number(st.progress_pct || 14)));
    const lblEl = document.getElementById('sr-scan-phase-lbl');
    const pctEl = document.getElementById('sr-scan-pct-lbl');
    const arcEl = document.getElementById('sr-scan-ring-arc');
    if (lblEl && st.phase_label) lblEl.textContent = String(st.phase_label);
    if (pctEl) pctEl.textContent = `${pct}%`;
    if (arcEl) {
      const circ = 100.53;
      arcEl.setAttribute('stroke-dashoffset', (circ * (1 - pct / 100)).toFixed(2));
    }
  }

  function watchActiveScanAndPopulate() {
    if (_pollTimer) return;
    let ticks = 0;
    _pollTimer = setInterval(async () => {
      ticks += 1;
      if (ticks > 160) {
        clearInterval(_pollTimer);
        _pollTimer = null;
        return;
      }
      try {
        const r = await fetch('/api/health', { credentials: 'same-origin', headers: authHeaders() });
        if (!r.ok) return;
        const hb = await r.json();
        const st = hb.scan_state || {};
        const el = document.getElementById('page-mirchi-radar');
        if (hb.running || st.running) {
          if (_payload) {
            _payload.scan_state = st;
          }
          if (el && !document.getElementById('sr-scan-overlay') && _payload) {
            renderWorkbench(el, _payload);
          } else {
            updateScanOverlayDom(st);
          }
          return;
        }
        // Scan finished! Stop fast poll, fetch fresh overview, and auto-populate the grid with staggered animation!
        clearInterval(_pollTimer);
        _pollTimer = null;
        const ovResp = await fetch(
          `/api/mirchi/overview?lookback_days=${encodeURIComponent(_lookbackDays)}&include_closed=true`,
          { credentials: 'same-origin', headers: authHeaders() }
        );
        if (ovResp.ok && el) {
          const ovData = await ovResp.json();
          triggerFreshGridPopulate(el, ovData);
          if (window.showMirchiToast) {
            const openN = computeSpectrumCounts([].concat(ovData.threads || [], ovData.emails || [])).RED;
            window.showMirchiToast(`Scan complete · Grid updated (${openN} RED need input)`);
          }
        }
      } catch (_) {}
    }, 850);
  }

  function ensureBackgroundScanWatcher() {
    if (_bgHealthTimer) return;
    _bgHealthTimer = setInterval(async () => {
      if (_pollTimer) return;
      if (window.MirchiAppState && window.MirchiAppState.appMode === 'smriti_only') return;
      try {
        const r = await fetch('/api/health', { credentials: 'same-origin', headers: authHeaders() });
        if (!r.ok) return;
        const hb = await r.json();
        const st = hb.scan_state || {};
        if (hb.running || st.running) {
          const el = document.getElementById('page-mirchi-radar');
          if (el && _payload) {
            _payload.scan_state = st;
            renderWorkbench(el, _payload);
          }
          watchActiveScanAndPopulate();
          return;
        }
        if (st.last_completed_at && _lastSeenCompletedAt && st.last_completed_at !== _lastSeenCompletedAt) {
          _lastSeenCompletedAt = st.last_completed_at;
          const el = document.getElementById('page-mirchi-radar');
          const ovResp = await fetch(
            `/api/mirchi/overview?lookback_days=${encodeURIComponent(_lookbackDays)}&include_closed=true`,
            { credentials: 'same-origin', headers: authHeaders() }
          );
          if (ovResp.ok && el) {
            triggerFreshGridPopulate(el, await ovResp.json());
          }
        }
      } catch (_) {}
    }, 8000);
  }

  window.watchMirchiScanAndPopulate = watchActiveScanAndPopulate;

  function bindWorkbenchEvents(el, filtered, selectedItem) {
    el.querySelectorAll('[data-sr-subtab]').forEach((btn) => {
      btn.onclick = () => {
        _activeSubtab = btn.getAttribute('data-sr-subtab') || 'overview';
        _channelFilter = '';
        if (_colorFilter === 'IGNORED' || _colorFilter === 'CLOSED') {
          _colorFilter = 'OPEN';
        }
        try { localStorage.setItem('mirchi.subtab.v8', _activeSubtab); } catch (_) {}
        renderWorkbench(el, _payload);
      };
    });

    el.querySelectorAll('[data-sr-jump-subtab]').forEach((hdr) => {
      hdr.onclick = () => {
        const target = hdr.getAttribute('data-sr-jump-subtab') || 'overview';
        _activeSubtab = _activeSubtab === target ? 'overview' : target;
        _channelFilter = '';
        try { localStorage.setItem('mirchi.subtab.v8', _activeSubtab); } catch (_) {}
        renderWorkbench(el, _payload);
      };
    });

    el.querySelectorAll('[data-sr-split-jump]').forEach((pill) => {
      pill.onclick = () => {
        const [src, col] = (pill.getAttribute('data-sr-split-jump') || '').split(':');
        if (src) _activeSubtab = src;
        if (col) _colorFilter = (_colorFilter === col ? 'OPEN' : col);
        try { localStorage.setItem('mirchi.subtab.v8', _activeSubtab); } catch (_) {}
        renderWorkbench(el, _payload);
      };
    });

    // Clicking a heatmap cell selects the item AND flaps open Details!
    el.querySelectorAll('[data-sr-tkey]').forEach((cell) => {
      cell.onclick = () => {
        const tkey = cell.getAttribute('data-sr-tkey') || '';
        const tsrc = cell.getAttribute('data-sr-tsrc') || '';
        if (!tkey) return;
        if (_selectedKey === tkey && _detailFlapOpen) {
          setDetailFlap(false);
        } else {
          _selectedKey = tkey;
          setDetailFlap(true);
        }
        if ((_activeSubtab === 'slack' && tsrc === 'email') || (_activeSubtab === 'email' && tsrc === 'slack')) {
          _activeSubtab = 'overview';
          try { localStorage.setItem('mirchi.subtab.v8', _activeSubtab); } catch (_) {}
        }
        renderWorkbench(el, _payload);
        const selDom = el.querySelector('.sr-qitem.is-selected');
        if (selDom && selDom.scrollIntoView) selDom.scrollIntoView({ block: 'nearest' });
      };
    });

    el.querySelectorAll('[data-sr-glidx]').forEach((cell) => {
      cell.onclick = () => {
        const it = filtered[Number(cell.getAttribute('data-sr-glidx'))];
        if (!it) return;
        if (_selectedKey === it.thread_key && _detailFlapOpen) {
          setDetailFlap(false);
        } else {
          _selectedKey = it.thread_key;
          setDetailFlap(true);
        }
        renderWorkbench(el, _payload);
        const selDom = el.querySelector('.sr-qitem.is-selected');
        if (selDom && selDom.scrollIntoView) selDom.scrollIntoView({ block: 'nearest' });
      };
    });

    el.querySelectorAll('[data-sr-color]').forEach((btn) => {
      btn.onclick = () => {
        const c = btn.getAttribute('data-sr-color') || 'OPEN';
        _colorFilter = (_colorFilter === c && c !== 'OPEN') ? 'OPEN' : c;
        renderWorkbench(el, _payload);
      };
    });

    el.querySelectorAll('[data-sr-color-jump]').forEach((card) => {
      card.onclick = () => {
        const c = card.getAttribute('data-sr-color-jump') || 'OPEN';
        _colorFilter = _colorFilter === c ? 'OPEN' : c;
        renderWorkbench(el, _payload);
      };
    });

    const commitBtn = el.querySelector('#sr-toggle-commit');
    if (commitBtn) {
      commitBtn.onclick = () => {
        _commitOnly = !_commitOnly;
        renderWorkbench(el, _payload);
      };
    }

    const leadBtn = el.querySelector('#sr-toggle-lead');
    if (leadBtn) {
      leadBtn.onclick = () => {
        _personaFilter = _personaFilter === 'leadership' ? 'ALL' : 'leadership';
        renderWorkbench(el, _payload);
      };
    }

    const defsBtn = el.querySelector('#sr-toggle-defs');
    if (defsBtn) {
      defsBtn.onclick = () => {
        _colorDefsOpen = !_colorDefsOpen;
        renderWorkbench(el, _payload);
      };
    }

    const resetBtn = el.querySelector('#sr-reset-filters');
    if (resetBtn) {
      resetBtn.onclick = () => {
        _colorFilter = 'OPEN';
        _personaFilter = 'ALL';
        _commitOnly = false;
        _channelFilter = '';
        _searchQuery = '';
        renderWorkbench(el, _payload);
      };
    }

    el.querySelectorAll('[data-sr-viz]').forEach((btn) => {
      btn.onclick = () => {
        _vizMode = btn.getAttribute('data-sr-viz') || 'gitlab-split';
        _lensCollapsed = false;
        try {
          localStorage.setItem('mirchi.vizMode.v92', _vizMode);
          localStorage.setItem('mirchi.lensCollapsed.v8', '0');
        } catch (_) {}
        renderWorkbench(el, _payload);
      };
    });

    const colBtn = el.querySelector('#sr-collapse-lens');
    if (colBtn) {
      colBtn.onclick = () => {
        const isSplitM = Boolean(window.MirchiAppState && window.MirchiAppState.appMode === 'mirchi_smriti');
        if (_detailFlapOpen && isSplitM && !_lensCollapsed && !_lensManualWhenFlap) {
          _lensManualWhenFlap = true;
        } else {
          _lensCollapsed = !_lensCollapsed;
          _lensManualWhenFlap = false;
          try { localStorage.setItem('mirchi.lensCollapsed.v8', _lensCollapsed ? '1' : '0'); } catch (_) {}
        }
        renderWorkbench(el, _payload);
      };
    }

    const searchInp = el.querySelector('#sr-search-input');
    if (searchInp) {
      searchInp.oninput = () => {
        _searchQuery = searchInp.value || '';
        renderWorkbench(el, _payload);
        const restored = el.querySelector('#sr-search-input');
        if (restored) {
          restored.focus();
          restored.setSelectionRange(_searchQuery.length, _searchQuery.length);
        }
      };
    }

    const lbSel = el.querySelector('#sr-lookback-select');
    if (lbSel) {
      lbSel.onchange = () => {
        _lookbackDays = Number(lbSel.value || 14);
        window.loadMirchiRadar(true);
      };
    }

    const scanBtn = el.querySelector('#sr-scan-now-btn');
    if (scanBtn) {
      scanBtn.onclick = async () => {
        if (_payload) {
          _payload.scan_state = Object.assign({}, _payload.scan_state || {}, {
            running: true,
            phase: 'discover',
            phase_label: 'Discovering Slack channels, DMs & @mentions…',
            progress_pct: 8,
          });
          renderWorkbench(el, _payload);
        }
        try {
          const resp = await fetch('/api/mirchi/scan', {
            method: 'POST',
            credentials: 'same-origin',
            headers: authHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({ lookback_days: _lookbackDays, force_full: true, use_ai: true, async: true }),
          });
          if (resp.ok) {
            const j = await resp.json();
            if (j && j.overview) {
              triggerFreshGridPopulate(el, j.overview);
              return;
            }
            watchActiveScanAndPopulate();
            return;
          }
        } catch (_) { /* fallback */ }
        watchActiveScanAndPopulate();
      };
    }

    // Bulk Selection & Action Handlers (Strictly GREEN & BLUE Only)
    el.querySelectorAll('[data-sr-bulkchk]').forEach((chk) => {
      chk.onchange = () => {
        const tkey = chk.getAttribute('data-sr-bulkchk') || '';
        const targetItem = filtered.find((x) => x.thread_key === tkey);
        if (!tkey || !isBulkEligibleItem(targetItem)) return;
        if (chk.checked) _selectedBulkKeys.add(tkey);
        else _selectedBulkKeys.delete(tkey);
        renderWorkbench(el, _payload);
      };
    });

    const bulkSelAllBtn = el.querySelector('#sr-bulk-select-all');
    if (bulkSelAllBtn) {
      bulkSelAllBtn.onclick = () => {
        const elig = filtered.filter(isBulkEligibleItem);
        const allChecked = elig.length > 0 && elig.every((it) => _selectedBulkKeys.has(it.thread_key));
        elig.forEach((it) => {
          if (allChecked) _selectedBulkKeys.delete(it.thread_key);
          else _selectedBulkKeys.add(it.thread_key);
        });
        renderWorkbench(el, _payload);
      };
    }

    const bulkSelGrnBtn = el.querySelector('#sr-bulk-sel-green');
    if (bulkSelGrnBtn) {
      bulkSelGrnBtn.onclick = () => {
        filtered.filter((it) => isBulkEligibleItem(it) && itemCouncilColor(it) === 'GREEN').forEach((it) => {
          _selectedBulkKeys.add(it.thread_key);
        });
        renderWorkbench(el, _payload);
      };
    }

    const bulkSelBluBtn = el.querySelector('#sr-bulk-sel-blue');
    if (bulkSelBluBtn) {
      bulkSelBluBtn.onclick = () => {
        filtered.filter((it) => isBulkEligibleItem(it) && itemCouncilColor(it) === 'BLUE').forEach((it) => {
          _selectedBulkKeys.add(it.thread_key);
        });
        renderWorkbench(el, _payload);
      };
    }

    const bulkClearBtn = el.querySelector('#sr-bulk-clear');
    if (bulkClearBtn) {
      bulkClearBtn.onclick = () => {
        _selectedBulkKeys.clear();
        renderWorkbench(el, _payload);
      };
    }

    async function executeBulkAction(actionKind) {
      const selItems = filtered.filter((it) => isBulkEligibleItem(it) && _selectedBulkKeys.has(it.thread_key));
      if (!selItems.length) return;
      if (actionKind === 'ack') {
        const slackGrn = selItems.filter((it) => it.source !== 'email' && itemCouncilColor(it) === 'GREEN');
        if (slackGrn.length > 3) {
          const ok = window.confirm(`Post "👍 Confirmed — thanks!" in ${slackGrn.length} GREEN Slack threads (and mark ${selItems.length} selected Done)?`);
          if (!ok) return;
        }
      }
      const keys = selItems.map((it) => it.thread_key);
      // Optimistically update local payload immediately
      selItems.forEach((it) => {
        _selectedBulkKeys.delete(it.thread_key);
        if (actionKind === 'ignore') {
          it.ignored = true;
          it.state = 'CLOSED';
          it.urgency_score = 5;
          it.council_color = 'BLUE';
        } else {
          it.ignored = false;
          it.state = 'CLOSED';
          it.urgency_score = 8;
          it.council_color = 'GREEN';
        }
      });
      renderWorkbench(el, _payload);
      try {
        const resp = await fetch('/api/mirchi/bulk-ack', {
          method: 'POST',
          credentials: 'same-origin',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ thread_keys: keys, action: actionKind }),
        });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const res = await resp.json();
        if (window.showMirchiToast) {
          const verb = actionKind === 'ack' ? 'Posted +1 ACK & closed' : (actionKind === 'ignore' ? 'Muted' : 'Marked Done');
          window.showMirchiToast(`✓ ${verb} ${res.processed_count || keys.length} GRN/BLU item(s)`);
        }
      } catch (_) {
        window.loadMirchiRadar(false);
      }
    }

    const bulkAckBtn = el.querySelector('#sr-bulk-act-ack');
    if (bulkAckBtn) bulkAckBtn.onclick = () => executeBulkAction('ack');

    const bulkDoneBtn = el.querySelector('#sr-bulk-act-done');
    if (bulkDoneBtn) bulkDoneBtn.onclick = () => executeBulkAction('dismiss');

    const bulkIgnBtn = el.querySelector('#sr-bulk-act-ignore');
    if (bulkIgnBtn) bulkIgnBtn.onclick = () => executeBulkAction('ignore');

    // Clicking a queue row flaps open Details (or folds it back shut if clicking the already-expanded row!)
    el.querySelectorAll('[data-sr-qidx]').forEach((row) => {
      row.onclick = () => {
        const item = filtered[Number(row.getAttribute('data-sr-qidx'))];
        if (!item) return;
        if (_selectedKey === item.thread_key && _detailFlapOpen) {
          setDetailFlap(false);
        } else {
          _selectedKey = item.thread_key;
          setDetailFlap(true);
        }
        renderWorkbench(el, _payload);
      };
    });

    el.querySelectorAll('[data-sr-qflap]').forEach((btn) => {
      btn.onclick = () => {
        const item = filtered[Number(btn.getAttribute('data-sr-qflap'))];
        if (!item) return;
        if (_selectedKey === item.thread_key && _detailFlapOpen) {
          setDetailFlap(false);
        } else {
          _selectedKey = item.thread_key;
          setDetailFlap(true);
        }
        renderWorkbench(el, _payload);
      };
    });

    const closeFlapBtn = el.querySelector('#sr-insp-close-flap');
    if (closeFlapBtn) {
      closeFlapBtn.onclick = () => {
        setDetailFlap(false);
        renderWorkbench(el, _payload);
      };
    }

    el.querySelectorAll('[data-sr-qsmriti]').forEach((btn) => {
      btn.onclick = async () => {
        const item = filtered[Number(btn.getAttribute('data-sr-qsmriti'))];
        if (!item) return;
        const already = getSmritiPinMeta(item.thread_key);
        if (already && window.applyMirchiLayout && window.MirchiAppState && window.MirchiAppState.appMode === 'mirchi_only') {
          window.applyMirchiLayout('mirchi_smriti', null, true);
          return;
        }
        try {
          await pinItemToSmriti(item, 0);
        } catch (_) {}
      };
    });

    el.querySelectorAll('[data-sr-qack]').forEach((btn) => {
      btn.onclick = async () => {
        const item = filtered[Number(btn.getAttribute('data-sr-qack'))];
        if (!item) return;
        const first = item.latest_responder_name ? item.latest_responder_name.split(' ')[0] : '';
        const msg = first ? `👍 Confirmed — thanks ${first}!` : '👍 Confirmed — thanks!';
        applyOptimisticTransition(item, 'CLOSED', filtered);
        try {
          await postThreadAction(item.thread_key, 'ack', msg);
        } catch (_) {
          window.loadMirchiRadar(false);
        }
      };
    });

    el.querySelectorAll('[data-sr-qdone]').forEach((btn) => {
      btn.onclick = async () => {
        const item = filtered[Number(btn.getAttribute('data-sr-qdone'))];
        if (!item) return;
        applyOptimisticTransition(item, 'CLOSED', filtered);
        try {
          await postThreadAction(item.thread_key, 'dismiss', '');
        } catch (_) {
          window.loadMirchiRadar(false);
        }
      };
    });

    el.querySelectorAll('[data-sr-qignore]').forEach((btn) => {
      btn.onclick = async () => {
        const item = filtered[Number(btn.getAttribute('data-sr-qignore'))];
        if (!item) return;
        applyOptimisticTransition(item, 'IGNORED', filtered);
        try {
          await postThreadAction(item.thread_key, 'ignore', '');
        } catch (_) {
          window.loadMirchiRadar(false);
        }
      };
    });

    el.querySelectorAll('[data-sr-qunignore]').forEach((btn) => {
      btn.onclick = async () => {
        const item = filtered[Number(btn.getAttribute('data-sr-qunignore'))];
        if (!item) return;
        applyOptimisticTransition(item, 'UNRESOLVED_DIRECT', filtered);
        try {
          await postThreadAction(item.thread_key, 'unignore', '');
        } catch (_) {
          window.loadMirchiRadar(false);
        }
      };
    });

    if (selectedItem && _detailFlapOpen) {
      el.querySelectorAll('[data-sr-preset]').forEach((btn) => {
        btn.onclick = () => {
          const ta = el.querySelector('#sr-insp-reply-text');
          if (ta) {
            ta.value = btn.getAttribute('data-sr-preset') || '';
            ta.focus();
          }
        };
      });

      const statusEl = el.querySelector('#sr-insp-status');
      const pinSmBtn = el.querySelector('#sr-insp-pin-smriti');
      if (pinSmBtn) {
        pinSmBtn.onclick = async () => {
          const already = getSmritiPinMeta(selectedItem.thread_key);
          if (already && window.applyMirchiLayout && window.MirchiAppState && window.MirchiAppState.appMode === 'mirchi_only') {
            window.applyMirchiLayout('mirchi_smriti', null, true);
            return;
          }
          try {
            await pinItemToSmriti(selectedItem, 0);
          } catch (_) {}
        };
      }
      const disBtn = el.querySelector('#sr-insp-dismiss');
      if (disBtn) {
        disBtn.onclick = async () => {
          applyOptimisticTransition(selectedItem, 'CLOSED', filtered);
          try {
            await postThreadAction(selectedItem.thread_key, 'dismiss', '');
          } catch (_) {
            window.loadMirchiRadar(false);
          }
        };
      }

      const ignBtn = el.querySelector('#sr-insp-ignore');
      if (ignBtn) {
        ignBtn.onclick = async () => {
          applyOptimisticTransition(selectedItem, 'IGNORED', filtered);
          try {
            await postThreadAction(selectedItem.thread_key, 'ignore', '');
          } catch (_) {
            window.loadMirchiRadar(false);
          }
        };
      }

      const reopBtn = el.querySelector('#sr-insp-reopen');
      if (reopBtn) {
        reopBtn.onclick = async () => {
          const act = selectedItem.ignored ? 'unignore' : 'reopen';
          applyOptimisticTransition(selectedItem, 'UNRESOLVED_DIRECT', filtered);
          try {
            await postThreadAction(selectedItem.thread_key, act, '');
          } catch (_) {
            window.loadMirchiRadar(false);
          }
        };
      }

      const sendBtn = el.querySelector('#sr-insp-send-ack');
      if (sendBtn) {
        sendBtn.onclick = async () => {
          const ta = el.querySelector('#sr-insp-reply-text');
          const msg = ta ? ta.value.trim() : '';
          if (!msg) return;
          sendBtn.disabled = true;
          if (statusEl) { statusEl.style.display = 'block'; statusEl.textContent = 'Posting to Slack thread…'; }
          try {
            await postThreadAction(selectedItem.thread_key, 'ack', msg);
            applyOptimisticTransition(selectedItem, 'CLOSED', filtered);
          } catch (err) {
            if (statusEl) { statusEl.style.display = 'block'; statusEl.textContent = 'Slack error: ' + err.message; }
            sendBtn.disabled = false;
          }
        };
      }
    }

    if (_pollTimer) clearTimeout(_pollTimer);
    if (_payload && _payload.scan_state && _payload.scan_state.running) {
      _pollTimer = setTimeout(() => {
        if (window.currentPage === 'mirchi') {
          window.loadMirchiRadar(false);
        }
      }, 4500);
    }
  }

  function ensureGlobalHotkeys() {
    if (_hotkeysBound) return;
    _hotkeysBound = true;

    document.addEventListener('keydown', (ev) => {
      if (window.currentPage !== 'mirchi') return;
      const el = document.getElementById('page-mirchi-radar');
      if (!el || !_payload) return;

      const tag = (ev.target && ev.target.tagName ? ev.target.tagName : '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || ev.target.isContentEditable || ev.metaKey || ev.ctrlKey || ev.altKey) {
        if (ev.key === 'Escape' && ev.target && typeof ev.target.blur === 'function') ev.target.blur();
        return;
      }

      if (ev.key === 'Escape' && _detailFlapOpen) {
        ev.preventDefault();
        setDetailFlap(false);
        renderWorkbench(el, _payload);
        return;
      }

      const filtered = filterPool(getRawPoolForSubtab(_payload));
      const curIdx = Math.max(0, filtered.findIndex((x) => x.thread_key === _selectedKey));
      const curItem = filtered[curIdx] || null;

      if (ev.key === 'j' || ev.key === 'ArrowDown') {
        ev.preventDefault();
        const next = filtered[Math.min(filtered.length - 1, curIdx + 1)];
        if (next) {
          _selectedKey = next.thread_key;
          renderWorkbench(el, _payload);
          const selDom = el.querySelector('.sr-qitem.is-selected');
          if (selDom && selDom.scrollIntoView) selDom.scrollIntoView({ block: 'nearest' });
        }
      } else if (ev.key === 'k' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        const prev = filtered[Math.max(0, curIdx - 1)];
        if (prev) {
          _selectedKey = prev.thread_key;
          renderWorkbench(el, _payload);
          const selDom = el.querySelector('.sr-qitem.is-selected');
          if (selDom && selDom.scrollIntoView) selDom.scrollIntoView({ block: 'nearest' });
        }
      } else if ((ev.key === 'Enter' || ev.key === 'd') && curItem) {
        ev.preventDefault();
        setDetailFlap(!_detailFlapOpen);
        renderWorkbench(el, _payload);
      } else if (ev.key === '/') {
        ev.preventDefault();
        const inp = el.querySelector('#sr-search-input');
        if (inp) inp.focus();
      } else if (ev.key === 's' && curItem) {
        ev.preventDefault();
        pinItemToSmriti(curItem, 0).catch(() => {});
      } else if (ev.key === 'o' && curItem && curItem.permalink) {
        ev.preventDefault();
        window.open(curItem.permalink, '_blank', 'noopener');
      } else if (ev.key === 'e' && curItem && curItem.state !== 'CLOSED' && !curItem.ignored) {
        ev.preventDefault();
        applyOptimisticTransition(curItem, 'CLOSED', filtered);
        postThreadAction(curItem.thread_key, 'dismiss', '').catch(() => window.loadMirchiRadar(false));
      } else if (ev.key === 'x' && curItem && !curItem.ignored) {
        ev.preventDefault();
        applyOptimisticTransition(curItem, 'IGNORED', filtered);
        postThreadAction(curItem.thread_key, 'ignore', '').catch(() => window.loadMirchiRadar(false));
      } else if (ev.key === 'a' && curItem && curItem.source !== 'email' && curItem.state !== 'CLOSED' && !curItem.ignored) {
        ev.preventDefault();
        const first = curItem.latest_responder_name ? curItem.latest_responder_name.split(' ')[0] : '';
        const msg = first ? `👍 Confirmed — thanks ${first}!` : '👍 Confirmed — thanks!';
        applyOptimisticTransition(curItem, 'CLOSED', filtered);
        postThreadAction(curItem.thread_key, 'ack', msg).catch(() => window.loadMirchiRadar(false));
      }
    });
  }

  window.resetMirchiToOpenView = function () {
    if (_colorFilter === 'IGNORED' || _colorFilter === 'CLOSED') {
      _colorFilter = 'OPEN';
      _personaFilter = 'ALL';
      _commitOnly = false;
      _channelFilter = '';
    }
  };

  window.loadMirchiRadar = async function (forceRefresh) {
    const el = document.getElementById('page-mirchi-radar');
    if (!el) return;

    if (!window.RubyAuth || (typeof window.RubyAuth.isOwner === 'function' && !window.RubyAuth.isOwner())) {
      el.innerHTML = '';
      return;
    }

    if (!isOwnerAndUnlocked()) {
      el.innerHTML = '';
      if (window.RubyAuth && typeof window.RubyAuth.promptUnlock === 'function') {
        const tok = await window.RubyAuth.promptUnlock();
        if (!tok) return;
      } else {
        return;
      }
    }

    if (!_payload) {
      el.innerHTML = `
        <div class="sr-root" data-theme="${esc(resolveTheme())}">
          <div style="flex:1;display:flex;align-items:center;justify-content:center;">
            <div class="sr-scan-hud">
              <div class="sr-radar-orb">
                <div class="sr-radar-sweep"></div>
                <svg class="sr-radar-ring-svg" viewBox="0 0 40 40" aria-hidden="true">
                  <circle cx="20" cy="20" r="16" fill="none" stroke="rgba(148,163,184,0.22)" stroke-width="3"></circle>
                  <circle cx="20" cy="20" r="16" fill="none" stroke="var(--c-red-fill)" stroke-width="3" stroke-linecap="round" stroke-dasharray="100.53" stroke-dashoffset="35"></circle>
                </svg>
                <span class="sr-radar-chili">🌶️</span>
              </div>
              <div class="sr-scan-meta">
                <div class="sr-scan-title">Loading Mirchi Radar…</div>
                <div class="sr-scan-sub"><span>Reading local SQLite WAL &amp; Keychain state</span></div>
              </div>
            </div>
          </div>
        </div>
      `;
    }

    try {
      const resp = await fetch(
        `/api/mirchi/overview?lookback_days=${encodeURIComponent(_lookbackDays)}&include_closed=true`,
        { credentials: 'same-origin', headers: authHeaders() }
      );
      if (resp.status === 401 || resp.status === 403) {
        if (window.RubyAuth && typeof window.RubyAuth.clearToken === 'function') {
          window.RubyAuth.clearToken(resp.status === 403);
        }
        el.innerHTML = '';
        return;
      }
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      renderWorkbench(el, data);
    } catch (err) {
      el.innerHTML = `
        <div class="sr-root" data-theme="${esc(resolveTheme())}">
          <div style="text-align:center;padding:28px;">
            <div style="font-weight:700;margin-bottom:8px;">Unable to load Mirchi</div>
            <div style="color:var(--sr-muted);margin-bottom:12px;">${esc(err.message)}</div>
            <button type="button" class="sr-btn sr-btn-primary" onclick="window.loadMirchiRadar(true)">Retry</button>
          </div>
        </div>
      `;
    }
  };
})();
