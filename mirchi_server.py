#!/usr/bin/env python3
"""mirchi_server.py — Zero-Trust Loopback Server (`127.0.0.1:19477`) for Mirchi Menu-Bar App.

Security model:
  - Binds EXCLUSIVELY to `127.0.0.1` (never `0.0.0.0` — unreachable from the network).
  - Enforces strict `Host` & `Origin` loopback checks against DNS-rebinding / cross-site POSTs.
  - Slack user token is stored ONLY in macOS Keychain via `/usr/bin/security`.
  - Runs an internal 3-hour scheduler thread that automatically detects macOS sleep/wake gaps
    and refreshes stale sweeps upon lid wake.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sqlite3
import threading
import time
import urllib.parse
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import mirchi_engine as eng

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_PORT = int(os.environ.get("MIRCHI_PORT") or 19477)
ALLOWED_HOSTS = {f"127.0.0.1:{DEFAULT_PORT}", f"localhost:{DEFAULT_PORT}", "127.0.0.1", "localhost"}


def _start_source_mtime_hot_reloader() -> None:
    watched = [
        Path(__file__).resolve(),
        Path(__file__).resolve().parent / "mirchi_engine.py",
    ]
    initial_mtimes: dict[Path, float] = {}
    for wp in watched:
        try:
            initial_mtimes[wp] = wp.stat().st_mtime
        except OSError:
            initial_mtimes[wp] = 0.0

    def _watch_loop() -> None:
        while True:
            time.sleep(3.0)
            for wp, orig_mt in initial_mtimes.items():
                try:
                    cur_mt = wp.stat().st_mtime
                except OSError:
                    continue
                if orig_mt > 0 and abs(cur_mt - orig_mt) > 0.01:
                    if not eng._scan_state.get("running"):
                        os._exit(0)

    threading.Thread(target=_watch_loop, name="mirchi-hot-reload", daemon=True).start()


def _start_lid_aware_6h_scheduler() -> None:
    def _loop() -> None:
        time.sleep(5)
        while True:
            try:
                cfg_u = eng.load_user_config()
                upd_snap = eng.check_for_software_update(force=False)
                if upd_snap.get("update_available") and cfg_u.get("auto_install_updates") and not eng._scan_state.get("running"):
                    res_au = eng.perform_software_update()
                    if res_au.get("ok") and res_au.get("updated"):
                        try:
                            relaunch_f = eng.config_path().parent / "relaunch-bar.stamp"
                            relaunch_f.write_text(str(int(time.time())), encoding="utf-8")
                        except OSError:
                            pass
                        threading.Timer(0.5, lambda: os._exit(0)).start()
                        return
            except Exception:
                pass
            try:
                if eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK):
                    cfg = eng.load_user_config()
                    interval_s = max(900, float(cfg.get("scan_interval_hours") or 3) * 3600.0)
                    db_p = eng.ensure_radar_db()
                    should_run = True
                    with closing(sqlite3.connect(str(db_p), timeout=5.0)) as conn:
                        row = conn.execute("SELECT completed_at FROM radar_sweeps ORDER BY id DESC LIMIT 1").fetchone()
                        if row and row[0]:
                            last_dt = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
                            elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
                            if elapsed < interval_s:
                                should_run = False
                    if should_run:
                        eng.run_sweep(trigger_source="scheduled_6h_or_wake")
            except Exception:
                pass
            time.sleep(120)  # lightweight 2m wake/timer check

    threading.Thread(target=_loop, name="mirchi-scheduler", daemon=True).start()


class MirchiRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet local menu-bar server logs unless MIRCHI_DEBUG=1
        if os.environ.get("MIRCHI_DEBUG") == "1":
            super().log_message(fmt, *args)

    def _is_loopback_safe(self) -> bool:
        client_ip = self.client_address[0] if self.client_address else ""
        if client_ip not in ("127.0.0.1", "::1"):
            return False
        host = (self.headers.get("Host") or "").strip().lower()
        if host and not (host.startswith("127.0.0.1:") or host.startswith("localhost:") or host in ("127.0.0.1", "localhost")):
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and not (origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:")):
            return False
        return True

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json_body(self, max_bytes: int = 256_000) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > max_bytes:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def do_GET(self) -> None:
        if not self._is_loopback_safe():
            self._send_json({"error": "Loopback access only"}, status=403)
            return

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            ov = eng.read_overview(lookback_days=14)
            self._send_json({
                "status": "ok",
                "onboarded": ov["onboarded"],
                "app_mode": ov.get("app_mode", "mirchi_only"),
                "workspace_view": ov.get("workspace_view", "radar"),
                "schedule": ov.get("schedule", {}),
                "thermal": ov.get("thermal", {}),
                "smriti": ov.get("smriti_summary", {}),
                "counts": ov["counts"],
                "council_colors": ov.get("council_summary", {}).get("colors", {}),
                "running": ov["scan_state"].get("running", False),
                "scan_state": ov["scan_state"],
                "owner": ov["owner"],
                "update": eng.get_cached_update_status(),
            })
            return

        if path == "/api/update/status":
            force_chk = ((qs.get("force") or ["0"])[0]).lower() in ("1", "true", "yes")
            self._send_json(eng.check_for_software_update(force=force_chk))
            return

        if path == "/api/smriti/state":
            st = eng.load_smriti_state()
            self._send_json({
                "status": "ok",
                "state": st,
                "summary": eng.smriti_summary_counts(st),
                "app_mode": eng.load_user_config().get("app_mode", "mirchi_smriti"),
            })
            return

        if path in ("/api/mirchi/overview", "/api/slack-radar/overview"):
            days = max(1, min(45, int((qs.get("lookback_days") or ["14"])[0])))
            ov = eng.read_overview(lookback_days=days)
            self._send_json(ov)
            return

        if path == "/api/settings":
            cfg = eng.load_user_config()
            gm_creds = Path.home() / ".gmail-mcp" / "credentials.json"
            gm_keys = Path.home() / ".gmail-mcp" / "gcp-oauth.keys.json"
            local_toks = eng.discover_local_slack_tokens()
            self._send_json({
                "onboarded": bool(eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK)),
                "rnd_connected": bool(eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK_RND)),
                "gmail_connected": bool(gm_creds.exists() and gm_keys.exists()),
                "local_token_available": bool(local_toks["primary"]),
                "local_token_source": local_toks["primary_source"],
                "local_rnd_token_available": bool(local_toks["rnd"]),
                "local_rnd_token_source": local_toks["rnd_source"],
                "repo_dir": str(Path(__file__).resolve().parent),
                "port": int(os.environ.get("MIRCHI_PORT", "19477")),
                "update": eng.get_cached_update_status(),
                "config": cfg,
            })
            return

        # Serve standalone UI shell, Smriti scratchpad, interactive deck & static assets
        if path in ("/", "/index.html"):
            target = STATIC_DIR / "index.html"
        elif path in ("/smriti", "/smriti.html"):
            self.send_response(302)
            self.send_header("Location", "/?mode=smriti_only")
            self.end_headers()
            return
        elif path in ("/deck", "/Mirchi_Interactive_Deck.html"):
            target = Path(__file__).resolve().parent / "Mirchi_Interactive_Deck.html"
        elif path in ("/guide", "/Mirchi_User_Guide.html", "/Mirchi_Peer_Manager_Guide.html"):
            target = Path(__file__).resolve().parent / "Mirchi_User_Guide.html"
        elif path in ("/guide.pdf", "/Mirchi_User_Guide.pdf", "/Mirchi_Peer_Manager_Guide.pdf"):
            target = Path(__file__).resolve().parent / "Mirchi_User_Guide.pdf"
        elif path in ("/manifest.yaml", "/slack-app-manifest.yaml"):
            target = Path(__file__).resolve().parent / "slack-app-manifest.yaml"
        elif path.startswith("/screenshots/"):
            sdir = (Path(__file__).resolve().parent / "screenshots").resolve()
            rel_s = path[len("/screenshots/") :]
            target = (sdir / rel_s).resolve()
            if not str(target).startswith(str(sdir)):
                self._send_json({"error": "Forbidden"}, status=403)
                return
        elif path.startswith("/static/"):
            rel = path[len("/static/") :]
            target = (STATIC_DIR / rel).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())):
                self._send_json({"error": "Forbidden"}, status=403)
                return
        else:
            self._send_json({"error": "Not found"}, status=404)
            return

        if not target.exists() or not target.is_file():
            self._send_json({"error": "Asset not found"}, status=404)
            return

        ctype, _ = mimetypes.guess_type(str(target))
        raw = target.read_bytes()
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        if not self._is_loopback_safe():
            self._send_json({"error": "Loopback access only"}, status=403)
            return

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        max_len = 25_000_000 if path == "/api/smriti/state" else 256_000
        body = self._read_json_body(max_bytes=max_len)

        if path == "/api/mode":
            updates_m: dict[str, Any] = {}
            if "app_mode" in body:
                mval = str(body.get("app_mode") or "").strip()
                if mval in ("mirchi_only", "mirchi_smriti", "smriti_only"):
                    updates_m["app_mode"] = mval
            if "workspace_view" in body:
                vval = str(body.get("workspace_view") or "").strip()
                if vval in ("radar", "split", "smriti"):
                    updates_m["workspace_view"] = vval
            cfg_m = eng.save_user_config(updates_m) if updates_m else eng.load_user_config()
            self._send_json({
                "ok": True,
                "app_mode": cfg_m.get("app_mode", "mirchi_smriti"),
                "workspace_view": cfg_m.get("workspace_view", "split"),
            })
            return

        if path == "/api/smriti/state":
            state_payload = body.get("state") if isinstance(body.get("state"), dict) else body
            try:
                saved = eng.save_smriti_state(state_payload)
                self._send_json({"ok": True, "summary": eng.smriti_summary_counts(saved)})
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        if path == "/api/smriti/pin":
            tkey = str(body.get("thread_key") or "").strip()
            if not tkey:
                self._send_json({"ok": False, "error": "thread_key required"}, status=400)
                return
            res_pin = eng.pin_mirchi_item_to_smriti(
                thread_key=tkey,
                source=str(body.get("source") or "slack"),
                channel_or_subject=str(body.get("channel_or_subject") or body.get("channel_name") or ""),
                asker_name=str(body.get("asker_name") or "Colleague"),
                summary_text=str(body.get("summary_text") or ""),
                permalink=str(body.get("permalink") or ""),
                council_color=str(body.get("council_color") or "RED"),
                sender_persona=str(body.get("sender_persona") or "engineer"),
                target_tab=str(body.get("target_tab") or ""),
                countdown_minutes=max(0, min(10080, int(body.get("countdown_minutes") or 0))),
            )
            self._send_json({"ok": True, **res_pin})
            return

        if path == "/api/settings":
            updates_s: dict[str, Any] = {}
            tok_s = eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK)
            db_s = eng.ensure_radar_db()
            with closing(sqlite3.connect(str(db_s), timeout=10.0)) as conn_s:
                if "auto_popup_enabled" in body:
                    updates_s["auto_popup_enabled"] = bool(body["auto_popup_enabled"])
                if "auto_popup_interval_minutes" in body:
                    updates_s["auto_popup_interval_minutes"] = max(10, min(360, int(body["auto_popup_interval_minutes"])))
                if "active_windows" in body:
                    aw_s = str(body.get("active_windows") or "").strip()
                    if aw_s:
                        updates_s["active_windows"] = aw_s
                if "weekdays_only" in body:
                    updates_s["weekdays_only"] = bool(body["weekdays_only"])
                if "defer_on_zoom_or_mic" in body:
                    updates_s["defer_on_zoom_or_mic"] = bool(body["defer_on_zoom_or_mic"])
                if "auto_install_updates" in body:
                    updates_s["auto_install_updates"] = bool(body["auto_install_updates"])
                if "scan_interval_hours" in body:
                    updates_s["scan_interval_hours"] = max(1, min(24, int(body["scan_interval_hours"])))
                if "jira_base_url" in body:
                    updates_s["jira_base_url"] = str(body.get("jira_base_url") or "").strip().rstrip("/")
                if "leads_and_peers_only" in body:
                    updates_s["leads_and_peers_only"] = bool(body["leads_and_peers_only"])
                if "org_discovery_depth" in body:
                    updates_s["org_discovery_depth"] = 2 if int(body.get("org_discovery_depth") or 1) >= 2 else 1
                if "team_handles" in body:
                    updates_s["team_handles"] = eng.resolve_flexible_person_identifiers(body["team_handles"], token=tok_s, conn=conn_s)["handles"]
                if "leadership_handles" in body:
                    updates_s["leadership_handles"] = eng.resolve_flexible_person_identifiers(body["leadership_handles"], token=tok_s, conn=conn_s)["handles"]
                if "peer_handles" in body:
                    updates_s["peer_handles"] = eng.resolve_flexible_person_identifiers(body["peer_handles"], token=tok_s, conn=conn_s)["handles"]
                if "ignored_people_handles" in body:
                    updates_s["ignored_people_handles"] = eng.resolve_flexible_person_identifiers(body["ignored_people_handles"], token=tok_s, conn=conn_s)["handles"]
                if "monitored_channels" in body:
                    updates_s["monitored_channels"] = eng.parse_monitored_channels(body["monitored_channels"])
                if "high_prio_watchlist" in body:
                    updates_s["high_prio_watchlist"] = eng.parse_watchlist_channels(body["high_prio_watchlist"])
                if "ambient_watchlist_fires" in body:
                    updates_s["ambient_watchlist_fires"] = bool(body["ambient_watchlist_fires"])
                conn_s.commit()
            cfg_s = eng.save_user_config(updates_s) if updates_s else eng.load_user_config()
            self._send_json({"ok": True, "config": cfg_s})
            return

        if path == "/api/org/discover":
            depth_val = 2 if int(body.get("depth") or 1) >= 2 else 1
            seed_val = str(body.get("seed_identity") or "").strip()
            tok_override = str(body.get("slack_token") or "").strip() or None
            discovered = eng.discover_org_and_team(depth=depth_val, seed_identity=seed_val, slack_token=tok_override)
            self._send_json(discovered)
            return

        if path == "/api/people/resolve":
            raw_people = body.get("identifiers") if "identifiers" in body else body.get("query", "")
            tok_r = str(body.get("slack_token") or "").strip() or eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK)
            db_r = eng.ensure_radar_db()
            with closing(sqlite3.connect(str(db_r), timeout=10.0)) as conn_r:
                resolved = eng.resolve_flexible_person_identifiers(raw_people, token=tok_r, conn=conn_r)
                conn_r.commit()
            self._send_json({"ok": True, **resolved})
            return

        if path == "/api/onboarding/connect":
            tok = str(body.get("slack_token") or "").strip()
            rnd_tok_in = str(body.get("slack_rnd_token") or "").strip()
            team_raw = body.get("team_handles")
            if tok:
                ident = eng.verify_slack_token(tok)
                if not ident.get("ok"):
                    self._send_json({"ok": False, "error": f"Slack rejected token: {ident.get('error')}"}, status=400)
                    return
                if not eng.keychain_set(eng.KEYCHAIN_SERVICE_SLACK, tok):
                    self._send_json({"ok": False, "error": "Failed to write to macOS Keychain"}, status=500)
                    return
                updates: dict[str, Any] = {
                    "owner_slack_uid": ident["user_id"],
                    "owner_name": ident["real_name"],
                    "owner_handle": ident["username"],
                    "owner_email": ident.get("email") or "",
                    "workspace_url": ident["workspace_url"],
                }
            else:
                has_schedule_only = any(
                    k in body
                    for k in (
                        "auto_popup_enabled",
                        "auto_popup_interval_minutes",
                        "active_windows",
                        "weekdays_only",
                        "defer_on_zoom_or_mic",
                    )
                )
                tok = eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK)
                if not tok and not has_schedule_only:
                    self._send_json({"ok": False, "error": "Provide a Slack xoxp- token first"}, status=400)
                    return
                updates = {}

            if rnd_tok_in:
                rnd_ident = eng.verify_slack_token(rnd_tok_in)
                if not rnd_ident.get("ok"):
                    self._send_json({"ok": False, "error": f"Slack rejected RND token: {rnd_ident.get('error')}"}, status=400)
                    return
                if not eng.keychain_set(eng.KEYCHAIN_SERVICE_SLACK_RND, rnd_tok_in):
                    self._send_json({"ok": False, "error": "Failed to write RND token to macOS Keychain"}, status=500)
                    return
                if rnd_ident.get("workspace_url"):
                    updates["rnd_workspace_url"] = rnd_ident["workspace_url"]

            db_c = eng.ensure_radar_db()
            with closing(sqlite3.connect(str(db_c), timeout=10.0)) as conn_c:
                if team_raw is not None:
                    updates["team_handles"] = eng.resolve_flexible_person_identifiers(team_raw, token=tok, conn=conn_c)["handles"]
                if "team_group_keywords" in body:
                    tg_raw = body["team_group_keywords"]
                    if isinstance(tg_raw, list):
                        updates["team_group_keywords"] = [str(x).strip() for x in tg_raw if str(x).strip()]
                    elif isinstance(tg_raw, str):
                        updates["team_group_keywords"] = [x.strip() for x in tg_raw.split(",") if x.strip()]
                if "leadership_handles" in body:
                    updates["leadership_handles"] = eng.resolve_flexible_person_identifiers(body["leadership_handles"], token=tok, conn=conn_c)["handles"]
                if "peer_handles" in body:
                    updates["peer_handles"] = eng.resolve_flexible_person_identifiers(body["peer_handles"], token=tok, conn=conn_c)["handles"]
                if "ignored_people_handles" in body:
                    updates["ignored_people_handles"] = eng.resolve_flexible_person_identifiers(body["ignored_people_handles"], token=tok, conn=conn_c)["handles"]
                if "monitored_channels" in body:
                    updates["monitored_channels"] = eng.parse_monitored_channels(body["monitored_channels"])
                if "high_prio_watchlist" in body:
                    updates["high_prio_watchlist"] = eng.parse_watchlist_channels(body["high_prio_watchlist"])
                if "ambient_watchlist_fires" in body:
                    updates["ambient_watchlist_fires"] = bool(body["ambient_watchlist_fires"])
                conn_c.commit()
            if "org_discovery_depth" in body:
                updates["org_discovery_depth"] = 2 if int(body.get("org_discovery_depth") or 1) >= 2 else 1
            if "leads_and_peers_only" in body:
                updates["leads_and_peers_only"] = bool(body["leads_and_peers_only"])
            if "jira_base_url" in body:
                updates["jira_base_url"] = str(body.get("jira_base_url") or "").strip().rstrip("/")
            if "scan_interval_hours" in body:
                updates["scan_interval_hours"] = max(1, min(24, int(body["scan_interval_hours"])))
            if "auto_popup_enabled" in body:
                updates["auto_popup_enabled"] = bool(body["auto_popup_enabled"])
            if "auto_popup_interval_minutes" in body:
                updates["auto_popup_interval_minutes"] = max(10, min(360, int(body["auto_popup_interval_minutes"])))
            if "active_windows" in body:
                aw = str(body.get("active_windows") or "").strip()
                if aw:
                    updates["active_windows"] = aw
            if "weekdays_only" in body:
                updates["weekdays_only"] = bool(body["weekdays_only"])
            if "defer_on_zoom_or_mic" in body:
                updates["defer_on_zoom_or_mic"] = bool(body["defer_on_zoom_or_mic"])
            if "auto_install_updates" in body:
                updates["auto_install_updates"] = bool(body["auto_install_updates"])

            cfg = eng.save_user_config(updates)
            # Kick off initial background sweep immediately
            threading.Thread(target=eng.run_sweep, kwargs={"force_full": True, "trigger_source": "onboarding"}, daemon=True).start()
            self._send_json({"ok": True, "config": cfg})
            return

        if path == "/api/onboarding/auto-import":
            local_toks = eng.discover_local_slack_tokens()
            prim_tok = local_toks["primary"]
            rnd_tok = local_toks["rnd"]
            if not prim_tok and not rnd_tok:
                self._send_json({
                    "ok": False,
                    "error": "No existing xoxp- user token found in ~/.mcp/slack-credentials.env, ~/.credentials/dlp-platform.env, ~/.claude.json, or shell env.",
                }, status=404)
                return
            updates_imp: dict[str, Any] = {}
            imported_sources: list[str] = []
            if prim_tok:
                ident_p = eng.verify_slack_token(prim_tok)
                if not ident_p.get("ok"):
                    self._send_json({"ok": False, "error": f"Slack rejected discovered token ({local_toks['primary_source']}): {ident_p.get('error')}"}, status=400)
                    return
                if not eng.keychain_set(eng.KEYCHAIN_SERVICE_SLACK, prim_tok):
                    self._send_json({"ok": False, "error": "Failed to write primary token to macOS Keychain"}, status=500)
                    return
                updates_imp.update({
                    "owner_slack_uid": ident_p["user_id"],
                    "owner_name": ident_p["real_name"],
                    "owner_handle": ident_p["username"],
                    "owner_email": ident_p.get("email") or "",
                    "workspace_url": ident_p["workspace_url"],
                })
                imported_sources.append(local_toks["primary_source"])
            if rnd_tok:
                ident_r = eng.verify_slack_token(rnd_tok)
                if ident_r.get("ok") and eng.keychain_set(eng.KEYCHAIN_SERVICE_SLACK_RND, rnd_tok):
                    if ident_r.get("workspace_url"):
                        updates_imp["rnd_workspace_url"] = ident_r["workspace_url"]
                    imported_sources.append(local_toks["rnd_source"])
            cfg_imp = eng.save_user_config(updates_imp) if updates_imp else eng.load_user_config()
            threading.Thread(target=eng.run_sweep, kwargs={"force_full": True, "trigger_source": "auto_import"}, daemon=True).start()
            self._send_json({
                "ok": True,
                "imported_sources": imported_sources,
                "owner_handle": cfg_imp.get("owner_handle", ""),
                "rnd_imported": bool(rnd_tok and eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK_RND)),
                "config": cfg_imp,
            })
            return

        if path == "/api/onboarding/disconnect":
            eng.keychain_delete(eng.KEYCHAIN_SERVICE_SLACK)
            eng.keychain_delete(eng.KEYCHAIN_SERVICE_SLACK_RND)
            self._send_json({"ok": True})
            return

        if path in ("/api/mirchi/scan", "/api/slack-radar/scan"):
            days = max(1, min(45, int(body.get("lookback_days") or 14)))
            force = bool(body.get("force_full", True))
            if bool(body.get("async", False)):
                if not eng._scan_state.get("running", False):
                    threading.Thread(
                        target=eng.run_sweep,
                        kwargs={"lookback_days": days, "force_full": force, "trigger_source": "manual_ui"},
                        daemon=True,
                    ).start()
                    time.sleep(0.04)
                self._send_json({"started": True, "scan_state": dict(eng._scan_state)})
                return
            sw = eng.run_sweep(lookback_days=days, force_full=force, trigger_source="manual_ui")
            ov = eng.read_overview(lookback_days=days)
            self._send_json({"sweep": sw, "overview": ov})
            return

        if path in ("/api/mirchi/ack", "/api/slack-radar/ack"):
            tkey = str(body.get("thread_key") or "").strip()
            action = str(body.get("action") or "ack").strip().lower()
            msg_text = str(body.get("message") or "👍 Confirmed — thanks!").strip()
            db_p = eng.ensure_radar_db()
            with closing(sqlite3.connect(str(db_p), timeout=10.0)) as conn:
                conn.row_factory = sqlite3.Row
                if tkey.startswith("gmail:"):
                    erow = conn.execute("SELECT * FROM radar_email_threads WHERE email_key = ?", (tkey,)).fetchone()
                    if not erow:
                        self._send_json({"detail": "Email thread not found"}, status=404)
                        return
                    if action == "ignore":
                        conn.execute(
                            "UPDATE radar_email_threads SET state=?, urgency_score=5, council_priority='LOW', council_color='BLUE', council_bucket='misc', council_consensus='Ignored by Owner · Muted from Warning Graph', manually_closed=1, ignored=1, updated_at=? WHERE email_key=?",
                            (eng.STATE_CLOSED, time.time(), tkey),
                        )
                        conn.commit()
                        self._send_json({"status": "ok", "new_state": eng.STATE_CLOSED, "ignored": True, "urgency_score": 5})
                        return
                    if action in ("dismiss", "ack"):
                        conn.execute("UPDATE radar_email_threads SET state=?, urgency_score=8, council_priority='LOW', council_color='GREEN', council_bucket='misc', manually_closed=1, ignored=0, updated_at=? WHERE email_key=?", (eng.STATE_CLOSED, time.time(), tkey))
                        conn.commit()
                        self._send_json({"status": "ok", "new_state": eng.STATE_CLOSED, "ignored": False})
                        return
                    if action in ("reopen", "unignore"):
                        conn.execute("UPDATE radar_email_threads SET state=?, urgency_score=74, council_priority='HIGH', council_color='RED', council_bucket='immediate', manually_closed=0, ignored=0, updated_at=? WHERE email_key=?", (eng.STATE_UNRESOLVED, time.time(), tkey))
                        conn.commit()
                        self._send_json({"status": "ok", "new_state": eng.STATE_UNRESOLVED, "ignored": False})
                        return

                row = conn.execute("SELECT * FROM radar_threads WHERE thread_key = ?", (tkey,)).fetchone()
                if not row:
                    self._send_json({"detail": "Thread not found"}, status=404)
                    return
                if action == "ignore":
                    conn.execute(
                        "UPDATE radar_threads SET state=?, urgency_score=5, council_priority='LOW', council_color='BLUE', council_bucket='misc', council_consensus='Ignored by Owner · Muted from Warning Graph', manually_closed=1, ignored=1, updated_at=? WHERE thread_key=?",
                        (eng.STATE_CLOSED, time.time(), tkey),
                    )
                    conn.commit()
                    self._send_json({"status": "ok", "new_state": eng.STATE_CLOSED, "ignored": True, "urgency_score": 5})
                    return
                if action == "dismiss":
                    conn.execute("UPDATE radar_threads SET state=?, urgency_score=8, council_priority='LOW', council_color='GREEN', council_bucket='misc', manually_closed=1, ignored=0, updated_at=? WHERE thread_key=?", (eng.STATE_CLOSED, time.time(), tkey))
                    conn.commit()
                    self._send_json({"status": "ok", "new_state": eng.STATE_CLOSED, "ignored": False})
                    return
                if action in ("reopen", "unignore"):
                    conn.execute("UPDATE radar_threads SET state=?, urgency_score=72, council_priority='HIGH', council_color='RED', council_bucket='immediate', manually_closed=0, ignored=0, updated_at=? WHERE thread_key=?", (eng.STATE_UNRESOLVED, time.time(), tkey))
                    conn.commit()
                    self._send_json({"status": "ok", "new_state": eng.STATE_UNRESOLVED, "ignored": False})
                    return

                row_ws = str(row["workspace_key"] or "global") if "workspace_key" in row.keys() else "global"
                tok = (
                    eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK_RND)
                    if row_ws == "rnd"
                    else eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK)
                ) or eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK)
                if not tok:
                    self._send_json({"detail": "Slack token missing in Keychain"}, status=400)
                    return
                presp = eng.slack_api_post(tok, "chat.postMessage", {
                    "channel": str(row["channel_id"]),
                    "thread_ts": str(row["thread_ts"]),
                    "text": msg_text,
                    "unfurl_links": False,
                    "unfurl_media": False,
                })
                if not presp.get("ok"):
                    self._send_json({"detail": f"Slack error: {presp.get('error')}"}, status=502)
                    return
                conn.execute(
                    "UPDATE radar_threads SET state=?, urgency_score=8, owner_replied_after=1, manually_closed=1, ack_reply_ts=?, updated_at=? WHERE thread_key=?",
                    (eng.STATE_CLOSED, str(presp.get("ts") or ""), time.time(), tkey),
                )
                conn.commit()
            self._send_json({"status": "ok", "new_state": eng.STATE_CLOSED})
            return

        if path in ("/api/mirchi/bulk-ack", "/api/slack-radar/bulk-ack"):
            raw_keys = body.get("thread_keys") if isinstance(body.get("thread_keys"), list) else []
            action = str(body.get("action") or "dismiss").strip().lower()
            if action not in ("dismiss", "ack", "ignore"):
                self._send_json({"ok": False, "detail": f"Unsupported bulk action: {action}"}, status=400)
                return
            tkeys = [str(k or "").strip() for k in raw_keys if str(k or "").strip()]
            if not tkeys:
                self._send_json({"ok": False, "detail": "No items selected"}, status=400)
                return

            db_p = eng.ensure_radar_db()
            tok = eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK) if action == "ack" else None
            rnd_tok_b = eng.keychain_get(eng.KEYCHAIN_SERVICE_SLACK_RND) if action == "ack" else None
            if action == "ack" and any(not k.startswith("gmail:") for k in tkeys) and not tok:
                self._send_json({"ok": False, "detail": "Slack token missing in Keychain"}, status=400)
                return

            processed: list[str] = []
            skipped_protected: list[str] = []
            errors: list[str] = []
            now_b = time.time()

            def _is_bulk_eligible_row(r_obj: sqlite3.Row) -> bool:
                # Strict safety invariant: ONLY GREEN (`DELEGATED_NEEDS_ACK`) and BLUE (`council_color == 'BLUE'`)
                # open items are eligible for bulk actions — NEVER RED (`UNRESOLVED_DIRECT`) or YELLOW!
                st_v = str(r_obj["state"] or "")
                col_v = str(r_obj["council_color"] or "").upper()
                if st_v == eng.STATE_UNRESOLVED or col_v in ("RED", "YELLOW"):
                    return False
                if st_v == eng.STATE_NEEDS_ACK or col_v in ("GREEN", "BLUE"):
                    return True
                return False

            with closing(sqlite3.connect(str(db_p), timeout=15.0)) as conn:
                conn.row_factory = sqlite3.Row
                for tkey in tkeys[:200]:
                    if tkey.startswith("gmail:"):
                        erow = conn.execute("SELECT * FROM radar_email_threads WHERE email_key = ?", (tkey,)).fetchone()
                        if not erow:
                            continue
                        if not _is_bulk_eligible_row(erow):
                            skipped_protected.append(tkey)
                            continue
                        if action == "ignore":
                            conn.execute(
                                "UPDATE radar_email_threads SET state=?, urgency_score=5, council_priority='LOW', council_color='BLUE', council_bucket='misc', council_consensus='Ignored by Owner · Muted from Warning Graph', manually_closed=1, ignored=1, updated_at=? WHERE email_key=?",
                                (eng.STATE_CLOSED, now_b, tkey),
                            )
                        else:
                            conn.execute(
                                "UPDATE radar_email_threads SET state=?, urgency_score=8, council_priority='LOW', council_color='GREEN', council_bucket='misc', manually_closed=1, ignored=0, updated_at=? WHERE email_key=?",
                                (eng.STATE_CLOSED, now_b, tkey),
                            )
                        processed.append(tkey)
                        continue

                    row = conn.execute("SELECT * FROM radar_threads WHERE thread_key = ?", (tkey,)).fetchone()
                    if not row:
                        continue
                    if not _is_bulk_eligible_row(row):
                        skipped_protected.append(tkey)
                        continue

                    if action == "ignore":
                        conn.execute(
                            "UPDATE radar_threads SET state=?, urgency_score=5, council_priority='LOW', council_color='BLUE', council_bucket='misc', council_consensus='Ignored by Owner · Muted from Warning Graph', manually_closed=1, ignored=1, updated_at=? WHERE thread_key=?",
                            (eng.STATE_CLOSED, now_b, tkey),
                        )
                        processed.append(tkey)
                    elif action == "dismiss":
                        conn.execute(
                            "UPDATE radar_threads SET state=?, urgency_score=8, council_priority='LOW', council_color='GREEN', council_bucket='misc', manually_closed=1, ignored=0, updated_at=? WHERE thread_key=?",
                            (eng.STATE_CLOSED, now_b, tkey),
                        )
                        processed.append(tkey)
                    elif action == "ack":
                        # Only post public `+1` Slack messages on GREEN (`DELEGATED_NEEDS_ACK`) items; mark BLUE FYI items Done locally without spamming channels!
                        is_green = str(row["state"] or "") == eng.STATE_NEEDS_ACK or str(row["council_color"] or "").upper() == "GREEN"
                        if not is_green:
                            conn.execute(
                                "UPDATE radar_threads SET state=?, urgency_score=8, council_priority='LOW', council_color='GREEN', council_bucket='misc', manually_closed=1, ignored=0, updated_at=? WHERE thread_key=?",
                                (eng.STATE_CLOSED, now_b, tkey),
                            )
                            processed.append(tkey)
                            continue
                        resp_first = str(row["latest_responder_name"] or "").strip().split(" ")[0]
                        ack_msg = str(body.get("message") or "").strip() or (
                            f"👍 Confirmed — thanks {resp_first}!" if resp_first else "👍 Confirmed — thanks!"
                        )
                        row_ws_b = str(row["workspace_key"] or "global") if "workspace_key" in row.keys() else "global"
                        post_tok = (rnd_tok_b if (row_ws_b == "rnd" and rnd_tok_b) else tok) or tok
                        presp = eng.slack_api_post(str(post_tok), "chat.postMessage", {
                            "channel": str(row["channel_id"]),
                            "thread_ts": str(row["thread_ts"]),
                            "text": ack_msg,
                            "unfurl_links": False,
                            "unfurl_media": False,
                        })
                        if not presp.get("ok"):
                            errors.append(f"{tkey}:{presp.get('error')}")
                            continue
                        conn.execute(
                            "UPDATE radar_threads SET state=?, urgency_score=8, council_color='GREEN', owner_replied_after=1, manually_closed=1, ack_reply_ts=?, updated_at=? WHERE thread_key=?",
                            (eng.STATE_CLOSED, str(presp.get("ts") or ""), now_b, tkey),
                        )
                        processed.append(tkey)
                conn.commit()

            self._send_json({
                "ok": True,
                "status": "ok",
                "action": action,
                "processed_count": len(processed),
                "processed_keys": processed,
                "skipped_protected": skipped_protected,
                "errors": errors,
            })
            return

        if path == "/api/update/apply":
            res_upd = eng.perform_software_update()
            status_code = 200 if res_upd.get("ok") else 400
            self._send_json(res_upd, status=status_code)
            if res_upd.get("ok") and res_upd.get("updated"):
                try:
                    relaunch_f = eng._ensure_home() / "relaunch-bar.stamp"
                    relaunch_f.write_text(str(int(time.time())), encoding="utf-8")
                except OSError:
                    pass
                threading.Timer(0.45, lambda: os._exit(0)).start()
            return

        if path == "/api/admin/reload":
            stamp = str(int(time.time()))
            try:
                relaunch_f = eng._ensure_home() / "relaunch-bar.stamp"
                relaunch_f.write_text(stamp, encoding="utf-8")
            except OSError:
                pass
            self._send_json({"ok": True, "reloading": True, "stamp": stamp})
            threading.Timer(0.25, lambda: os._exit(0)).start()
            return

        self._send_json({"error": "Unknown endpoint"}, status=404)


def main() -> None:
    ap = argparse.ArgumentParser(description="Mirchi Local Loopback Server (127.0.0.1)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--sweep-once", action="store_true", help="Run one sweep and exit (for CLI/cron testing)")
    args = ap.parse_args()

    eng.ensure_radar_db()
    if args.sweep_once:
        res = eng.run_sweep(trigger_source="cli_once")
        print(json.dumps(res, indent=2))
        return

    _start_source_mtime_hot_reloader()
    _start_lid_aware_6h_scheduler()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), MirchiRequestHandler)
    print(f"[mirchi] Local Zero-Trust Server listening on http://127.0.0.1:{args.port} (Keychain-backed)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


if __name__ == "__main__":
    main()
