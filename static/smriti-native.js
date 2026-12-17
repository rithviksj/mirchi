/* static/smriti-native.js — Minimal Single-List Smriti (`स्मृति`) Action Scratchpad
 *
 * Stripped-down, high-signal companion baked into Mirchi:
 *   - ONE clean scrollable list (zero multi-tab clutter, zero Grid/Single toggle, zero mic/camera/snooze chrome)
 *   - Crisp `SF Pro Text` + `IBM Plex Sans` readable typography (`JetBrains Mono` for badges/timers)
 *   - P1 / P2 / P3 priority cycling + drag-to-reorder + inline edit + quick SLA timer (`+ timer`)
 *   - Auto-linkifies `https://...` URLs inside tasks (e.g. Google Sheets / Jira / Docs open in 1 click)
 *   - Two-way Mirchi Radar link (`💬 #channel ↗` / `✉️ Email ↗` + 1-click `↩ ACK & Close`)
 */
(function () {
  'use strict';

  const PRIO_LABELS = ['·', 'P1', 'P2', 'P3'];
  let _smData = null;
  let _loading = false;
  let _saveTimer = null;
  let _searchQ = '';
  let _doneExpanded = false;
  let _editingId = '';
  let _globalTickBound = false;

  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function linkifyEscapedText(raw) {
    const safe = esc(raw || '');
    return safe.replace(/(https?:\/\/[^\s<]+)/g, function (url) {
      const shortLbl = url.length > 54 ? url.slice(0, 51) + '…' : url;
      return `<a href="${url}" target="_blank" rel="noopener" class="smn-inline-link" onclick="event.stopPropagation();" title="${url}">${shortLbl} ↗</a>`;
    });
  }

  function resolveTheme() {
    return document.documentElement.getAttribute('data-ruby-theme') === 'dark' ? 'dark' : 'light';
  }

  function fmtDate(iso) {
    if (!iso) return '';
    try {
      return new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
    } catch (_) {
      return '';
    }
  }

  function fmtMs(ms) {
    if (ms <= 0) return '0s';
    const s = Math.floor(ms / 1000);
    const m = Math.floor(s / 60);
    const h = Math.floor(m / 60);
    const d = Math.floor(h / 24);
    if (d > 0) return `${d}d ${h % 24}h`;
    if (h > 0) return `${h}h ${m % 60}m`;
    if (m > 0) return `${m}m ${String(s % 60).padStart(2, '0')}s`;
    return `${s}s`;
  }

  function getMainList() {
    if (!_smData || !_smData.tabs) {
      _smData = { activeTab: 'main', tabOrder: ['main'], tabs: { main: { label: 'Action Scratchpad', accent: '#ff6a00', tasks: [] } } };
    }
    const keys = Object.keys(_smData.tabs);
    if (!keys.length) {
      _smData.tabs.main = { label: 'Action Scratchpad', accent: '#ff6a00', tasks: [] };
      _smData.activeTab = 'main';
      _smData.tabOrder = ['main'];
    } else if (!_smData.tabs.main) {
      // Consolidate client-side if multiple keys ever arrive
      const merged = [];
      const seen = new Set();
      keys.forEach((k) => {
        ((_smData.tabs[k] && _smData.tabs[k].tasks) || []).forEach((t) => {
          if (t && !seen.has(t.id)) {
            seen.add(t.id);
            merged.push(t);
          }
        });
      });
      _smData.tabs = { main: { label: 'Action Scratchpad', accent: '#ff6a00', tasks: merged } };
      _smData.activeTab = 'main';
      _smData.tabOrder = ['main'];
    }
    return _smData.tabs.main;
  }

  function getRemainingMs(task) {
    if (!task || !task.timerMode || task.timerMode === 'none') return null;
    if (task.timerMode === 'countdown' && task.timerStartedAt) {
      return Math.max(0, Number(task.timerDurationMs || 0) - (Date.now() - new Date(task.timerStartedAt).getTime()));
    }
    if (task.timerMode === 'deadline' && task.dueAt) {
      return Math.max(0, new Date(task.dueAt).getTime() - Date.now());
    }
    return null;
  }

  function timerBadgeInfo(task) {
    if (!task || !task.timerMode || task.timerMode === 'none') {
      return { label: '+ timer', cls: 'is-idle' };
    }
    if (task.done) {
      const frozen = task.timerRemainingAtDone;
      if (frozen == null) return { label: '+ timer', cls: 'is-idle' };
      if (frozen <= 0) return { label: 'expired', cls: 'is-red' };
      return { label: `${fmtMs(frozen)} ✓`, cls: 'is-green' };
    }
    const rem = getRemainingMs(task);
    if (rem === null) return { label: '+ timer', cls: 'is-idle' };
    if (rem <= 0) return { label: '⏰ expired', cls: 'is-red' };
    const total = task.timerMode === 'countdown'
      ? Number(task.timerDurationMs || 1)
      : Math.max(1, new Date(task.dueAt).getTime() - new Date(task.timerStartedAt || task.createdAt || Date.now()).getTime());
    const pct = rem / total;
    const cls = pct > 0.5 ? 'is-green' : (pct > 0.2 ? 'is-yellow' : 'is-red');
    return { label: `◷ ${fmtMs(rem)}`, cls };
  }

  function sortedTasks(tasks) {
    return (tasks || []).slice().sort((a, b) => {
      if (Boolean(a.done) !== Boolean(b.done)) return a.done ? 1 : -1;
      const ra = (a.priority || 0) === 0 ? 4 : a.priority;
      const rb = (b.priority || 0) === 0 ? 4 : b.priority;
      if (ra !== rb) return ra - rb;
      return (a.sortIndex ?? 0) - (b.sortIndex ?? 0);
    });
  }

  function computeLocalSummary() {
    const main = getMainList();
    let open_tasks = 0, done_tasks = 0, p1_open = 0;
    const pinned_threads = {};
    (main.tasks || []).forEach((task) => {
      if (task.done) done_tasks += 1;
      else {
        open_tasks += 1;
        if (task.priority === 1) p1_open += 1;
      }
      if (task.mirchiRef && task.mirchiRef.thread_key) {
        pinned_threads[task.mirchiRef.thread_key] = {
          task_id: task.id,
          tab_key: 'main',
          tab_label: 'Scratchpad',
          done: Boolean(task.done),
        };
      }
    });
    return { open_tasks, done_tasks, p1_open, pinned_threads };
  }

  function persistSmritiState() {
    if (!_smData) return;
    const summary = computeLocalSummary();
    if (window.updateSmritiBadgeFromSummary) window.updateSmritiBadgeFromSummary(summary);
    const syncEl = document.getElementById('smn-sync-pill');
    if (syncEl) syncEl.textContent = 'saving…';
    if (_saveTimer) clearTimeout(_saveTimer);
    _saveTimer = setTimeout(async () => {
      try {
        const r = await fetch('/api/smriti/state', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ state: _smData }),
        });
        if (r.ok) {
          const j = await r.json();
          if (j && j.summary && window.updateSmritiBadgeFromSummary) {
            window.updateSmritiBadgeFromSummary(j.summary);
          }
          const s2 = document.getElementById('smn-sync-pill');
          if (s2) s2.textContent = '✓ synced';
        }
      } catch (_) {}
    }, 150);
  }

  function makeNewTask(text) {
    return {
      id: 'sm_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6),
      taskType: 'text',
      text: text || '',
      done: false,
      priority: 1,
      sortIndex: 0,
      createdAt: new Date().toISOString(),
      timerMode: 'none',
      timerDurationMs: 0,
      timerStartedAt: null,
      dueAt: null,
      timerRemainingAtDone: null,
    };
  }

  async function closeLinkedMirchiThread(task, sendSlackAck) {
    if (!task || !task.mirchiRef || !task.mirchiRef.thread_key) return;
    const ref = task.mirchiRef;
    const first = (ref.asker_name || '').split(' ')[0] || '';
    const msg = first ? `👍 Handled — thanks ${first}!` : '👍 Handled — thanks!';
    const action = (sendSlackAck && ref.source !== 'email') ? 'ack' : 'dismiss';
    try {
      const resp = await fetch('/api/mirchi/ack', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ thread_key: ref.thread_key, action, message: msg }),
      });
      if (resp.ok) {
        ref.closedInMirchi = true;
        persistSmritiState();
        renderNativeSmriti();
        if (window.loadMirchiRadar && window.MirchiAppState && window.MirchiAppState.appMode !== 'smriti_only') {
          window.loadMirchiRadar(false);
        }
        if (window.showMirchiBannerToast) {
          window.showMirchiBannerToast(action === 'ack' ? '🌶️ Posted Slack ACK & closed in Mirchi!' : '🌶️ Closed in Mirchi Radar!');
        }
      }
    } catch (_) {}
  }

  function renderTaskRowHtml(task) {
    const p = Number(task.priority || 0);
    const pLbl = PRIO_LABELS[p] || '·';
    const bi = timerBadgeInfo(task);
    const ref = task.mirchiRef || null;
    const isEditing = _editingId === task.id;

    let bodyHtml = '';
    if (task.taskType === 'image' && task.imageData) {
      bodyHtml = `<div class="smn-media-row"><img src="${esc(task.imageData)}" alt="Note" class="smn-thumb" data-smn-zoom="${esc(task.id)}" /><span>📷 ${esc(task.imageCaption || 'Screenshot')}</span></div>`;
    } else if (isEditing && !task.done) {
      bodyHtml = `<input type="text" class="sr-input smn-edit-input" data-smn-editinput="${esc(task.id)}" value="${esc(task.text || '')}" />`;
    } else {
      bodyHtml = `<div class="smn-task-text ${task.done ? 'is-done' : ''}" data-smn-startedit="${esc(task.id)}" title="Click to edit text">${linkifyEscapedText(task.text || '(empty task)')}</div>`;
    }

    const mirchiBarHtml = (ref && ref.thread_key) ? `
      <div class="smn-ref-row">
        ${ref.permalink
          ? `<a class="smn-ref-pill" href="${esc(ref.permalink)}" target="_blank" rel="noopener" title="Open original conversation in ${ref.source === 'email' ? 'Gmail' : 'Slack'}">${ref.source === 'email' ? '✉️ Open Email' : '💬 Open Slack'} · ${esc(ref.where || ref.source)} ↗</a>`
          : `<span class="smn-ref-pill">🌶️ ${esc(ref.where || ref.source)}</span>`}
        ${ref.closedInMirchi
          ? `<span class="smn-ref-done">✓ Closed in Mirchi</span>`
          : `<button type="button" class="smn-ref-act" data-smn-closemirchi="${esc(task.id)}">${ref.source !== 'email' ? '↩ ACK & Close' : '✓ Close Radar'}</button>`}
      </div>
    ` : '';

    return `
      <div class="smn-task ${task.done ? 'is-done' : ''}" data-smn-id="${esc(task.id)}" draggable="${task.done || isEditing ? 'false' : 'true'}">
        <div class="smn-task-main">
          ${!task.done ? `<button type="button" class="smn-prio p-${p}" data-smn-prio="${esc(task.id)}" title="Click to cycle P1 / P2 / P3">${esc(pLbl)}</button>` : ''}
          <input type="checkbox" class="smn-chk" data-smn-chk="${esc(task.id)}" ${task.done ? 'checked' : ''} />
          <div class="smn-task-body">
            ${bodyHtml}
            ${mirchiBarHtml}
          </div>
          <div class="smn-task-right">
            <span class="smn-age">${esc(fmtDate(task.createdAt))}</span>
            <button type="button" class="smn-timer-pill ${esc(bi.cls)}" data-smn-timer="${esc(task.id)}" data-timer-for="${esc(task.id)}" title="Set countdown timer">${esc(bi.label)}</button>
            <button type="button" class="smn-icon-btn is-del" data-smn-del="${esc(task.id)}" title="Delete task">×</button>
          </div>
        </div>
      </div>
    `;
  }

  function renderNativeSmriti() {
    const root = document.getElementById('mir-smriti-pane');
    if (!root) return;
    if (!_smData) {
      root.innerHTML = `<div class="sr-root" data-theme="${esc(resolveTheme())}" style="align-items:center;justify-content:center;color:var(--sr-muted);">Loading स्मृति…</div>`;
      return;
    }

    const main = getMainList();
    const q = _searchQ.trim().toLowerCase();
    const allSorted = sortedTasks(main.tasks || []);
    const filtered = q
      ? allSorted.filter((t) => String(t.text || '').toLowerCase().includes(q) || String((t.mirchiRef && t.mirchiRef.where) || '').toLowerCase().includes(q))
      : allSorted;
    const openList = filtered.filter((t) => !t.done);
    const doneList = filtered.filter((t) => t.done);
    const sum = computeLocalSummary();

    root.innerHTML = `
      <div class="sr-root smn-root" data-theme="${esc(resolveTheme())}">
        <!-- Clean 1-Row Quick Add + Search Header (Zero Multi-Tab Clutter) -->
        <div class="smn-clean-head">
          <input type="text" class="sr-input smn-add-input" id="smn-new-input" placeholder="+ Add task or paste link… (Enter)" autocomplete="off" />
          <button type="button" class="sr-btn sr-btn-primary" id="smn-add-btn">Add</button>
          <input type="search" class="sr-input" id="smn-search" placeholder="Filter…" value="${esc(_searchQ)}" style="width:105px;" />
          <span class="sr-mono" id="smn-sync-pill" style="font-size:9.5px;color:var(--sr-muted);">✓</span>
        </div>

        <!-- Single Unified Scrollable List -->
        <div class="smn-list-card">
          <div class="smn-tasks-scroll" id="smn-scroll">
            ${openList.length
              ? openList.map((t) => renderTaskRowHtml(t)).join('')
              : `<div class="smn-empty">Scratchpad clear — type above or hit <span class="sr-kbd">S</span> on any Mirchi item to pin it here.</div>`}

            ${doneList.length ? `
              <div class="smn-done-wrap">
                <div class="smn-done-bar">
                  <button type="button" class="smn-done-toggle" id="smn-toggle-done">
                    ${_doneExpanded ? '▾' : '▸'} Completed (${doneList.length})
                  </button>
                  ${_doneExpanded ? `<button type="button" class="smn-clear-done" id="smn-clear-done">Clear all</button>` : ''}
                </div>
                ${_doneExpanded ? `<div class="smn-done-list">${doneList.map((t) => renderTaskRowHtml(t)).join('')}</div>` : ''}
              </div>
            ` : ''}
          </div>
        </div>

        <div class="sr-kbd-bar">
          <div><span class="sr-kbd">Enter</span> Add · Click text to edit · Click <span class="sr-kbd">P1</span> for priority</div>
          <div class="sr-mono">${sum.open_tasks} Open (${sum.p1_open} P1) · ${sum.done_tasks} Done</div>
        </div>
      </div>
    `;

    bindEvents(root, main);
    ensureGlobalTimerTick();
  }

  function openQuickTimerModal(task) {
    const existing = document.getElementById('smn-timer-backdrop');
    if (existing) existing.remove();
    const curMins = task.timerDurationMs ? Math.max(1, Math.round(task.timerDurationMs / 60000)) : 30;
    const bd = document.createElement('div');
    bd.id = 'smn-timer-backdrop';
    bd.className = 'mir-modal-backdrop';
    bd.innerHTML = `
      <div class="mir-modal" style="width:min(330px,92vw);padding:14px 16px;">
        <div style="font-weight:700;font-size:12.5px;margin-bottom:8px;">◷ Quick Task Timer</div>
        <div style="display:flex;gap:5px;flex-wrap:wrap;margin-bottom:10px;">
          <button type="button" class="sr-btn" data-qmin="15">15m</button>
          <button type="button" class="sr-btn" data-qmin="30">30m</button>
          <button type="button" class="sr-btn" data-qmin="60">1h</button>
          <button type="button" class="sr-btn" data-qmin="180">3h</button>
          <button type="button" class="sr-btn" data-qmin="1440">1d</button>
        </div>
        <div style="display:flex;gap:6px;margin-bottom:10px;">
          <input type="number" class="sr-input" id="smn-tm-mins" min="1" max="9999" value="${curMins}" style="flex:1;" />
          <button type="button" class="sr-btn sr-btn-primary" id="smn-tm-set">Start (min)</button>
        </div>
        <div style="display:flex;justify-content:space-between;">
          <button type="button" class="sr-btn" id="smn-tm-clear">Clear</button>
          <button type="button" class="sr-btn" id="smn-tm-cancel">Close</button>
        </div>
      </div>
    `;
    document.body.appendChild(bd);

    const applyMins = (m) => {
      task.timerMode = 'countdown';
      task.timerDurationMs = Math.max(1, m) * 60000;
      task.timerStartedAt = new Date().toISOString();
      task.dueAt = null;
      task.timerRemainingAtDone = null;
      bd.remove();
      persistSmritiState();
      renderNativeSmriti();
    };
    bd.querySelectorAll('[data-qmin]').forEach((b) => {
      b.onclick = () => applyMins(Number(b.getAttribute('data-qmin')));
    });
    bd.querySelector('#smn-tm-set').onclick = () => applyMins(Number(bd.querySelector('#smn-tm-mins').value || 30));
    bd.querySelector('#smn-tm-clear').onclick = () => {
      task.timerMode = 'none';
      task.timerDurationMs = 0;
      task.timerStartedAt = null;
      task.dueAt = null;
      task.timerRemainingAtDone = null;
      bd.remove();
      persistSmritiState();
      renderNativeSmriti();
    };
    bd.querySelector('#smn-tm-cancel').onclick = () => bd.remove();
    bd.onclick = (e) => { if (e.target === bd) bd.remove(); };
  }

  function bindEvents(root, main) {
    const newInp = root.querySelector('#smn-new-input');
    const submitNew = () => {
      if (!newInp) return;
      const val = newInp.value.trim();
      if (!val) return;
      const nt = makeNewTask(val);
      (main.tasks || []).forEach((x) => { x.sortIndex = Number(x.sortIndex || 0) + 1; });
      main.tasks.unshift(nt);
      persistSmritiState();
      renderNativeSmriti();
      const next = root.querySelector('#smn-new-input');
      if (next) next.focus();
    };
    if (newInp) {
      newInp.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); submitNew(); } };
    }
    const addBtn = root.querySelector('#smn-add-btn');
    if (addBtn) addBtn.onclick = submitNew;

    const searchInp = root.querySelector('#smn-search');
    if (searchInp) {
      searchInp.oninput = () => {
        _searchQ = searchInp.value || '';
        const pos = searchInp.selectionStart || _searchQ.length;
        renderNativeSmriti();
        const r = root.querySelector('#smn-search');
        if (r) { r.focus(); r.setSelectionRange(pos, pos); }
      };
    }

    root.querySelectorAll('[data-smn-chk]').forEach((chk) => {
      chk.onchange = () => {
        const t = (main.tasks || []).find((x) => x.id === chk.getAttribute('data-smn-chk'));
        if (!t) return;
        const wasDone = Boolean(t.done);
        t.done = chk.checked;
        t.timerRemainingAtDone = (t.done && !wasDone) ? getRemainingMs(t) : null;
        persistSmritiState();
        renderNativeSmriti();
      };
    });

    root.querySelectorAll('[data-smn-prio]').forEach((btn) => {
      btn.onclick = () => {
        const t = (main.tasks || []).find((x) => x.id === btn.getAttribute('data-smn-prio'));
        if (!t) return;
        t.priority = ((Number(t.priority) || 0) + 1) % 4;
        persistSmritiState();
        renderNativeSmriti();
      };
    });

    root.querySelectorAll('[data-smn-startedit]').forEach((div) => {
      div.onclick = (e) => {
        if (e.target && e.target.tagName === 'A') return;
        const tid = div.getAttribute('data-smn-startedit');
        const t = (main.tasks || []).find((x) => x.id === tid);
        if (!t || t.done) return;
        _editingId = tid;
        renderNativeSmriti();
        const inp = root.querySelector(`[data-smn-editinput="${tid}"]`);
        if (inp) { inp.focus(); inp.select(); }
      };
    });

    root.querySelectorAll('[data-smn-editinput]').forEach((inp) => {
      const tid = inp.getAttribute('data-smn-editinput');
      const commitEdit = () => {
        const t = (main.tasks || []).find((x) => x.id === tid);
        if (t) t.text = inp.value.trim() || t.text;
        _editingId = '';
        persistSmritiState();
        renderNativeSmriti();
      };
      inp.onblur = commitEdit;
      inp.onkeydown = (e) => {
        if (e.key === 'Enter') { e.preventDefault(); commitEdit(); }
        else if (e.key === 'Escape') { _editingId = ''; renderNativeSmriti(); }
      };
    });

    root.querySelectorAll('[data-smn-timer]').forEach((btn) => {
      btn.onclick = () => {
        const t = (main.tasks || []).find((x) => x.id === btn.getAttribute('data-smn-timer'));
        if (t) openQuickTimerModal(t);
      };
    });

    root.querySelectorAll('[data-smn-del]').forEach((btn) => {
      btn.onclick = () => {
        const tid = btn.getAttribute('data-smn-del');
        main.tasks = (main.tasks || []).filter((x) => x.id !== tid);
        persistSmritiState();
        renderNativeSmriti();
      };
    });

    root.querySelectorAll('[data-smn-closemirchi]').forEach((btn) => {
      btn.onclick = () => {
        const t = (main.tasks || []).find((x) => x.id === btn.getAttribute('data-smn-closemirchi'));
        if (!t) return;
        if (!t.done) {
          t.done = true;
          t.timerRemainingAtDone = getRemainingMs(t);
        }
        closeLinkedMirchiThread(t, t.mirchiRef && t.mirchiRef.source !== 'email');
      };
    });

    const tdBtn = root.querySelector('#smn-toggle-done');
    if (tdBtn) tdBtn.onclick = () => { _doneExpanded = !_doneExpanded; renderNativeSmriti(); };

    const cdBtn = root.querySelector('#smn-clear-done');
    if (cdBtn) {
      cdBtn.onclick = () => {
        main.tasks = (main.tasks || []).filter((x) => !x.done);
        persistSmritiState();
        renderNativeSmriti();
      };
    }

    let dragId = '';
    root.querySelectorAll('.smn-task[draggable="true"]').forEach((el) => {
      el.ondragstart = (e) => { dragId = el.getAttribute('data-smn-id') || ''; e.dataTransfer.effectAllowed = 'move'; };
      el.ondragover = (e) => { if (dragId && dragId !== el.getAttribute('data-smn-id')) e.preventDefault(); };
      el.ondrop = (e) => {
        e.preventDefault();
        const dstId = el.getAttribute('data-smn-id') || '';
        if (!dragId || !dstId || dragId === dstId) return;
        const si = main.tasks.findIndex((x) => x.id === dragId);
        const di = main.tasks.findIndex((x) => x.id === dstId);
        if (si < 0 || di < 0) return;
        const [moved] = main.tasks.splice(si, 1);
        main.tasks.splice(di, 0, moved);
        main.tasks.forEach((x, idx) => { x.sortIndex = idx; });
        dragId = '';
        persistSmritiState();
        renderNativeSmriti();
      };
    });
  }

  function ensureGlobalTimerTick() {
    if (_globalTickBound) return;
    _globalTickBound = true;
    setInterval(() => {
      if (document.visibilityState === 'hidden' || !_smData) return;
      const main = getMainList();
      (main.tasks || []).forEach((task) => {
        if (task.timerMode && task.timerMode !== 'none' && !task.done) {
          const dom = document.querySelector(`[data-timer-for="${task.id}"]`);
          if (dom) {
            const bi = timerBadgeInfo(task);
            dom.textContent = bi.label;
            dom.className = `smn-timer-pill ${bi.cls}`;
          }
        }
      });
    }, 1000);
  }

  window.loadNativeSmriti = async function (forceReload) {
    if (_loading) return;
    if (_smData && !forceReload) {
      renderNativeSmriti();
      return;
    }
    _loading = true;
    try {
      const r = await fetch('/api/smriti/state', { cache: 'no-store' });
      if (r.ok) {
        const j = await r.json();
        if (j && j.state && j.state.tabs) {
          _smData = j.state;
          if (j.summary && window.updateSmritiBadgeFromSummary) {
            window.updateSmritiBadgeFromSummary(j.summary);
          }
        }
      }
    } catch (_) {}
    _loading = false;
    renderNativeSmriti();
  };

  window.notifySmritiIframeRefresh = function () {
    window.loadNativeSmriti(true);
  };
})();
