"""Unit & loopback HTTP contract tests for standalone macOS Mirchi (`mirchi-bar/`)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mirchi_engine as eng
import mirchi_server as srv


class TestMirchiLocalApp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        os.environ["MIRCHI_HOME"] = str(self.home)
        os.environ["MIRCHI_DB_PATH"] = str(self.home / "radar.sqlite")
        os.environ["MIRCHI_TEST_SLACK_TOKEN"] = "fixture_slack_token_value"
        os.environ["MIRCHI_TEST_SLACK_RND_TOKEN"] = ""
        eng._user_profile_mem.clear()

    def tearDown(self) -> None:
        for k in ("MIRCHI_HOME", "MIRCHI_DB_PATH", "MIRCHI_TEST_SLACK_TOKEN", "MIRCHI_TEST_SLACK_RND_TOKEN"):
            os.environ.pop(k, None)
        self._tmp.cleanup()

    def test_1_any_manager_custom_team_roster_delegated_resolution(self) -> None:
        now = time.time()
        eng.save_user_config({
            "owner_slack_uid": "U_MGR_ALEX",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
            "team_handles": ["priya_dev", "sam_sre"],
            "team_group_keywords": ["@platform-eng"],
        })

        def fake_get(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                if params.get("types") == "public_channel":
                    return {"ok": True, "channels": [{"id": "C_WAR", "name": "inc-99001-outage", "updated": int(now * 1000)}]}
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                return {
                    "ok": True,
                    "messages": [
                        # Unthreaded war-room ask + subsequent team DRI fix!
                        {"ts": f"{now - 7200:.6f}", "user": "U_PM", "text": "<@U_MGR_ALEX> do we have a fix for INC-99001?", "reply_count": 0},
                        {"ts": f"{now - 3600:.6f}", "user": "U_PRIYA", "text": "Merged hotfix MR !4412 and verified green on prod.", "reply_count": 0},
                    ],
                }
            if method == "users.info":
                uid = params.get("user", "")
                table = {
                    "U_MGR_ALEX": {"name": "arivera", "real_name": "Alex Rivera", "profile": {"real_name": "Alex Rivera"}},
                    "U_PM": {"name": "pm_lead", "real_name": "Jordan PM", "profile": {"real_name": "Jordan PM"}},
                    "U_PRIYA": {"name": "priya_dev", "real_name": "Priya Nair", "profile": {"real_name": "Priya Nair"}},
                }
                return {"ok": True, "user": table.get(uid, {"name": uid, "real_name": uid, "profile": {}})}
            return {"ok": False}

        sw = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_get)
        self.assertEqual(sw["status"], "ok")
        ov = eng.read_overview(lookback_days=14)
        self.assertEqual(ov["counts"][eng.STATE_NEEDS_ACK], 1)
        self.assertEqual(ov["threads"][0]["latest_responder_name"], "Priya Nair")
        self.assertTrue(ov["threads"][0]["latest_responder_team"])

    def test_2_loopback_http_server_and_dns_rebinding_guard(self) -> None:
        eng.ensure_radar_db()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # Valid loopback health & static UI check
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                self.assertEqual(r.status, 200)
                body = json.loads(r.read().decode())
                self.assertTrue(body["onboarded"])

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r2:
                self.assertEqual(r2.status, 200)
                self.assertIn("Mirchi", r2.read().decode())

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/mirchi-radar.js", timeout=5) as r3:
                self.assertEqual(r3.status, 200)
                js_code = r3.read().decode()
                self.assertIn("gitlab-split", js_code)
                self.assertIn("Side-by-Side Slack + Email GitLab Heatmap", js_code)
                self.assertIn("_detailFlapOpen", js_code)
                self.assertNotIn("renderBeehiveHtml", js_code)
                self.assertNotIn("mountSankeyFlow", js_code)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/deck", timeout=5) as r4:
                self.assertEqual(r4.status, 200)
                self.assertIn("Mirchi", r4.read().decode())

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/mirchi-radar.css", timeout=5) as rc:
                self.assertEqual(rc.status, 200)
                css_txt = rc.read().decode()
                self.assertIn("SF Pro Text", css_txt)
                self.assertIn("IBM Plex Sans", css_txt)

            # Spoofed Host header (DNS rebinding attack simulation) MUST return 403
            evil_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mirchi/overview",
                headers={"Host": "evil-attacker.com"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(evil_req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_3_primary_notify_ask_vs_secondary_cc_and_email_triage_and_2p_council(self) -> None:
        now = time.time()
        ulookup = {
            "U_OWNER": {"real_name": "Alex Rivera", "persona": eng.PERSONA_LEADERSHIP, "is_team": False},
            "U_DIR": {"real_name": "Morgan Lee", "title": "Senior Director, Product", "persona": eng.PERSONA_LEADERSHIP, "is_team": False},
            "U_SWE": {"real_name": "Devon Kim", "title": "Staff Software Engineer", "persona": eng.PERSONA_ENGINEER, "is_team": False},
        }

        # 3a) Direct tag asking to notify from Leadership -> Primary Ask + ◆ Leadership + Council HIGH / immediate
        lead_notify = eng.classify_thread_attention(
            owner_uid="U_OWNER",
            owner_name="Alex Rivera",
            owner_handle="arivera",
            channel_name="release-war-room",
            channel_type="public_channel",
            root_msg={"ts": f"{now - 1800:.6f}", "user": "U_DIR", "text": "<@U_OWNER> please let us know once canary soak finishes."},
            replies=[],
            user_lookup=ulookup,
            now_ts=now,
        )
        self.assertIsNotNone(lead_notify)
        assert lead_notify is not None
        self.assertEqual(lead_notify["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(lead_notify["sender_persona"], eng.PERSONA_LEADERSHIP)
        self.assertEqual(lead_notify["ask_tier"], "primary_ask")
        self.assertEqual(lead_notify["council_priority"], "HIGH")
        self.assertEqual(lead_notify["council_bucket"], "immediate")

        # 3b) CC clause mention -> Secondary FYI (WAITING_ON_TEAM, never Primary Red) + Council misc
        cc_item = eng.classify_thread_attention(
            owner_uid="U_OWNER",
            owner_name="Alex Rivera",
            owner_handle="arivera",
            channel_name="eng-updates",
            channel_type="public_channel",
            root_msg={"ts": f"{now - 2400:.6f}", "user": "U_SWE", "text": "Rolled out v2.4 config flag to staging. cc: <@U_OWNER>"},
            replies=[],
            user_lookup=ulookup,
            now_ts=now,
        )
        self.assertIsNotNone(cc_item)
        assert cc_item is not None
        self.assertEqual(cc_item["state"], eng.STATE_WAITING_TEAM)
        self.assertEqual(cc_item["ask_tier"], "secondary_fyi")
        self.assertEqual(cc_item["council_bucket"], "misc")

        # 3c) Email To: specific ask vs Cc: FYI classification
        to_email = eng.classify_email_thread(
            owner_email="arivera@example.com",
            owner_handle="arivera",
            team_handles=set(),
            leadership_handles={"vp_patel"},
            thread_id="th_to_1",
            messages=[
                {
                    "id": "m1",
                    "internalDate": str(int((now - 3600) * 1000)),
                    "snippet": "Can you confirm QA sign-off for PROJ-881 before 5pm?",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "VP Patel <vp_patel@example.com>"},
                            {"name": "To", "value": "Alex Rivera <arivera@example.com>"},
                            {"name": "Subject", "value": "Action Required: PROJ-881 Sign-Off?"},
                        ]
                    },
                }
            ],
            now_ts=now,
        )
        self.assertIsNotNone(to_email)
        assert to_email is not None
        self.assertEqual(to_email["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(to_email["recipient_role"], "to")
        self.assertEqual(to_email["sender_persona"], eng.PERSONA_LEADERSHIP)
        self.assertEqual(to_email["council_priority"], "HIGH")

        cc_email = eng.classify_email_thread(
            owner_email="arivera@example.com",
            owner_handle="arivera",
            team_handles=set(),
            leadership_handles=set(),
            thread_id="th_cc_1",
            messages=[
                {
                    "id": "m2",
                    "internalDate": str(int((now - 3600) * 1000)),
                    "snippet": "Sharing weekly telemetry digest for awareness.",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "Devon Kim <dkim@example.com>"},
                            {"name": "To", "value": "eng-leads@example.com"},
                            {"name": "Cc", "value": "arivera@example.com"},
                            {"name": "Subject", "value": "Weekly Telemetry Digest"},
                        ]
                    },
                }
            ],
            now_ts=now,
        )
        self.assertIsNotNone(cc_email)
        assert cc_email is not None
        self.assertEqual(cc_email["state"], eng.STATE_WAITING_TEAM)
        self.assertEqual(cc_email["recipient_role"], "cc")
        self.assertEqual(cc_email["ask_tier"], "secondary_fyi")
        self.assertEqual(cc_email["council_color"], "BLUE")
        self.assertEqual(cc_email["council_bucket"], "misc")

        # 3d) IT / ServiceNow broadcast sent to `To:` with "Action Required" -> BLUE (never RED!)
        it_blast = eng.classify_email_thread(
            owner_email="arivera@example.com",
            owner_handle="arivera",
            team_handles=set(),
            leadership_handles=set(),
            thread_id="th_it_blast",
            messages=[
                {
                    "id": "m_it_1",
                    "internalDate": str(int((now - 1800) * 1000)),
                    "snippet": "Hi Team, Thank you for partnering with us on the pilot.",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "IT Communication <itcommunication@example.com>"},
                            {"name": "To", "value": "arivera@example.com"},
                            {"name": "Subject", "value": "Action Required: Concluding Enterprise Pilot"},
                        ]
                    },
                }
            ],
            now_ts=now,
        )
        self.assertIsNotNone(it_blast)
        assert it_blast is not None
        self.assertNotEqual(it_blast["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(it_blast["council_color"], "BLUE")

        # 3e) Multi-message back-and-forth thread where user is on `Cc:`, hasn't replied, and input can unblock -> RED!
        back_forth = eng.classify_email_thread(
            owner_email="arivera@example.com",
            owner_handle="arivera",
            team_handles=set(),
            leadership_handles={"vp_patel"},
            thread_id="th_back_forth",
            messages=[
                {
                    "id": "m_bf_1",
                    "internalDate": str(int((now - 7200) * 1000)),
                    "snippet": "Seeing unexpected match spikes on PROJ-992 after rollout.",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "VP Patel <vp_patel@example.com>"},
                            {"name": "To", "value": "oncall@example.com"},
                            {"name": "Cc", "value": "arivera@example.com"},
                            {"name": "Subject", "value": "PROJ-992 Escalation"},
                        ]
                    },
                },
                {
                    "id": "m_bf_2",
                    "internalDate": str(int((now - 5400) * 1000)),
                    "snippet": "Not sure if staging regression covered this custom regex edge case?",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "Devon Kim <dkim@example.com>"},
                            {"name": "To", "value": "VP Patel <vp_patel@example.com>"},
                            {"name": "Cc", "value": "arivera@example.com"},
                            {"name": "Subject", "value": "Re: PROJ-992 Escalation"},
                        ]
                    },
                },
                {
                    "id": "m_bf_3",
                    "internalDate": str(int((now - 3600) * 1000)),
                    "snippet": "Need QA confirmation before we decide on hotfix vs config toggle.",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "VP Patel <vp_patel@example.com>"},
                            {"name": "To", "value": "Devon Kim <dkim@example.com>"},
                            {"name": "Cc", "value": "arivera@example.com"},
                            {"name": "Subject", "value": "Re: PROJ-992 Escalation"},
                        ]
                    },
                },
            ],
            now_ts=now,
        )
        self.assertIsNotNone(back_forth)
        assert back_forth is not None
        self.assertEqual(back_forth["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(back_forth["council_color"], "RED")
        self.assertEqual(back_forth["council_bucket"], "immediate")

    def test_4_ignore_dismiss_downgrades_score_removes_from_warning_graph_and_survives_sweeps(self) -> None:
        now = time.time()
        eng.save_user_config({
            "owner_slack_uid": "U_MGR_ALEX",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
        })

        replies_stage = {"extra": False}

        def fake_get(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                if params.get("types") == "public_channel":
                    return {"ok": True, "channels": [{"id": "C_HOT", "name": "release-signoff", "updated": int(now * 1000)}]}
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                return {
                    "ok": True,
                    "messages": [
                        {"ts": f"{now - 3600:.6f}", "thread_ts": f"{now - 3600:.6f}", "user": "U_VP", "text": "<@U_MGR_ALEX> urgent: can you approve hotfix cut?", "reply_count": 1 if replies_stage["extra"] else 0},
                    ],
                }
            if method == "conversations.replies":
                msgs = [{"ts": f"{now - 3600:.6f}", "thread_ts": f"{now - 3600:.6f}", "user": "U_VP", "text": "<@U_MGR_ALEX> urgent: can you approve hotfix cut?"}]
                if replies_stage["extra"]:
                    msgs.append({"ts": f"{now - 600:.6f}", "thread_ts": f"{now - 3600:.6f}", "user": "U_VP", "text": "Bumping thread — any update?"})
                return {"ok": True, "messages": msgs}
            if method == "users.info":
                uid = params.get("user", "")
                if uid == "U_VP":
                    return {"ok": True, "user": {"name": "vp_lee", "real_name": "Morgan Lee", "profile": {"real_name": "Morgan Lee", "title": "VP, Product"}}}
                return {"ok": True, "user": {"name": "arivera", "real_name": "Alex Rivera", "profile": {"real_name": "Alex Rivera"}}}
            return {"ok": False}

        eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_get)
        ov1 = eng.read_overview(lookback_days=14)
        self.assertEqual(ov1["counts"][eng.STATE_UNRESOLVED], 1)
        self.assertEqual(ov1["council_summary"]["colors"]["RED"], 1)
        tkey = ov1["threads"][0]["thread_key"]
        self.assertFalse(ov1["threads"][0]["ignored"])

        # Trigger HTTP `action: "ignore"` via loopback server
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mirchi/ack",
                data=json.dumps({"thread_key": tkey, "action": "ignore"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                res_body = json.loads(resp.read().decode())
                self.assertEqual(res_body["status"], "ok")
                self.assertTrue(res_body["ignored"])
                self.assertEqual(res_body["urgency_score"], 5)

            # Even when a new bump reply arrives on a subsequent sweep, sticky ignore keeps it muted & off RED!
            replies_stage["extra"] = True
            eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_get)
            ov2 = eng.read_overview(lookback_days=14)
            self.assertEqual(ov2["counts"][eng.STATE_UNRESOLVED], 0)
            self.assertEqual(ov2["total_open"], 0)
            self.assertEqual(ov2["council_summary"]["colors"]["RED"], 0)
            self.assertEqual(len(ov2["channel_heatmap"]), 0)
            self.assertTrue(ov2["threads"][0]["ignored"])
            self.assertEqual(ov2["threads"][0]["urgency_score"], 5)
            self.assertEqual(ov2["threads"][0]["council_priority"], "LOW")

            # Unignore restores it cleanly back to RED
            un_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mirchi/ack",
                data=json.dumps({"thread_key": tkey, "action": "unignore"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(un_req, timeout=5) as resp2:
                self.assertFalse(json.loads(resp2.read().decode())["ignored"])
            ov3 = eng.read_overview(lookback_days=14)
            self.assertEqual(ov3["counts"][eng.STATE_UNRESOLVED], 1)
            self.assertFalse(ov3["threads"][0]["ignored"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_5_smriti_marriage_state_sync_pin_and_mode_toggle(self) -> None:
        eng.ensure_radar_db()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # 5a) GET / and /static/smriti-native.js serve the 3-mode switcher & native Mirchi-styled Smriti deck
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as ri:
                idx_html = ri.read().decode()
                self.assertIn("mirchi_only", idx_html)
                self.assertIn("mirchi_smriti", idx_html)
                self.assertIn("smriti_only", idx_html)
                self.assertIn("smriti-native.js", idx_html)
                self.assertIn("mir-setup-x", idx_html)
                self.assertIn("mir-size-btn", idx_html)
                self.assertIn("mir-window-btn", idx_html)
                self.assertIn("mir-resize-grip", idx_html)
                self.assertIn("Scoville-graded Slack", idx_html)
                self.assertNotIn("Ping-Pong", idx_html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/smriti-native.js", timeout=5) as rsn:
                self.assertEqual(rsn.status, 200)
                self.assertIn("loadNativeSmriti", rsn.read().decode())

            # 5b) GET /api/smriti/state initializes disk-backed state cleanly
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/smriti/state", timeout=5) as r1:
                st1 = json.loads(r1.read().decode())
                self.assertEqual(st1["status"], "ok")
                self.assertIn("tabs", st1["state"])
                self.assertGreaterEqual(st1["summary"]["open_tasks"], 1)

            # 5c) POST /api/smriti/pin pins a Mirchi Slack request into the Smriti scratchpad with idempotent dedupe
            pin_payload = {
                "thread_key": "C_WAR:1700000.123",
                "source": "slack",
                "channel_or_subject": "release-signoff",
                "asker_name": "VP Patel",
                "summary_text": "Need QA go/no-go confirmation before 4pm cut.",
                "permalink": "https://slack.com/archives/C_WAR/p1700000123",
                "council_color": "RED",
                "sender_persona": "leadership",
                "countdown_minutes": 45,
            }
            pin_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/smriti/pin",
                data=json.dumps(pin_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(pin_req, timeout=5) as rp1:
                p_res1 = json.loads(rp1.read().decode())
                self.assertTrue(p_res1["ok"])
                self.assertEqual(p_res1["status"], "pinned")
                self.assertEqual(p_res1["task"]["priority"], 1)
                self.assertEqual(p_res1["task"]["timerMode"], "countdown")
                self.assertEqual(p_res1["task"]["mirchiRef"]["thread_key"], "C_WAR:1700000.123")
                self.assertIn("C_WAR:1700000.123", p_res1["summary"]["pinned_threads"])

            # Second pin of same thread_key is idempotently deduplicated
            pin_req2 = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/smriti/pin",
                data=json.dumps(pin_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(pin_req2, timeout=5) as rp2:
                p_res2 = json.loads(rp2.read().decode())
                self.assertEqual(p_res2["status"], "already_pinned")

            # 5d) POST /api/mode toggles cleanly across ALL THREE modes (`mirchi_only`, `mirchi_smriti`, `smriti_only`)
            for target_mode in ("smriti_only", "mirchi_only", "mirchi_smriti"):
                mode_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/mode",
                    data=json.dumps({"app_mode": target_mode}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(mode_req, timeout=5) as rm:
                    m_res = json.loads(rm.read().decode())
                    self.assertTrue(m_res["ok"])
                    self.assertEqual(m_res["app_mode"], target_mode)

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as rh:
                    h_res = json.loads(rh.read().decode())
                    self.assertEqual(h_res["app_mode"], target_mode)
                    self.assertIn("C_WAR:1700000.123", h_res["smriti"]["pinned_threads"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_6_passive_commitment_radar_silent_dm_and_email_promises(self) -> None:
        now = time.time()
        eng.save_user_config({
            "owner_slack_uid": "U_MGR_ALEX",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
            "owner_email": "arivera@example.com",
        })

        def fake_get(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                if params.get("types") == "im":
                    return {"ok": True, "channels": [{"id": "D_EXEC_1", "user": "U_SVP", "updated": int(now * 1000)}]}
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                return {
                    "ok": True,
                    "messages": [
                        {"ts": f"{now - 1800:.6f}", "user": "U_SVP", "text": "Great 1:1 sync today on FY27 QA roadmap.", "reply_count": 0},
                        {"ts": f"{now - 1200:.6f}", "user": "U_MGR_ALEX", "text": "Thanks! I'll send the updated capacity matrix early next week.", "reply_count": 0},
                    ],
                }
            if method == "users.info":
                uid = params.get("user", "")
                if uid == "U_SVP":
                    return {"ok": True, "user": {"name": "svp_chen", "real_name": "Dana Chen", "profile": {"real_name": "Dana Chen", "title": "SVP, Engineering"}}}
                return {"ok": True, "user": {"name": "arivera", "real_name": "Alex Rivera", "profile": {"real_name": "Alex Rivera"}}}
            return {"ok": False}

        sw = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_get)
        self.assertEqual(sw["status"], "ok")
        ov = eng.read_overview(lookback_days=14)
        self.assertEqual(len(ov["threads"]), 1)
        dm_item = ov["threads"][0]
        self.assertEqual(dm_item["commitment_kind"], "owed_by_me")
        self.assertIn("Mon", dm_item["commitment_due_label"])
        self.assertEqual(dm_item["state"], eng.STATE_WAITING_TEAM)
        self.assertEqual(dm_item["council_color"], "YELLOW")
        self.assertEqual(dm_item["asker_name"], "Dana Chen")

        # Verify Gmail soft promise ("let's add this to the list") also extracts commitment metadata cleanly
        em_res = eng.classify_email_thread(
            owner_email="arivera@example.com",
            owner_handle="arivera",
            team_handles=set(),
            leadership_handles={"vp_lee"},
            thread_id="th_commit_99",
            messages=[
                {
                    "id": "m1",
                    "internalDate": str(int((now - 3600) * 1000)),
                    "snippet": "Can we track the batch export latency item?",
                    "payload": {"headers": [{"name": "From", "value": "Morgan Lee <vp_lee@example.com>"}, {"name": "To", "value": "arivera@example.com"}, {"name": "Subject", "value": "Batch Export Follow-Up"}]},
                },
                {
                    "id": "m2",
                    "internalDate": str(int((now - 1800) * 1000)),
                    "snippet": "Let's add this to the list and I'll share the benchmark early next month.",
                    "payload": {"headers": [{"name": "From", "value": "Alex Rivera <arivera@example.com>"}, {"name": "To", "value": "vp_lee@example.com"}, {"name": "Subject", "value": "Re: Batch Export Follow-Up"}]},
                },
            ],
            now_ts=now,
        )
        self.assertIsNotNone(em_res)
        assert em_res is not None
        self.assertEqual(em_res["commitment_kind"], "owed_by_me")
        self.assertEqual(em_res["state"], eng.STATE_WAITING_TEAM)
        self.assertEqual(em_res["council_color"], "YELLOW")

    def test_7_single_list_smriti_consolidation_thermal_health_and_schedule_settings(self) -> None:
        # 7a) Multi-tab legacy Smriti payload consolidates cleanly into a single `"main"` Action Scratchpad with zero task loss
        legacy_multi = {
            "activeTab": "personal",
            "tabOrder": ["work", "personal", "ops"],
            "tabs": {
                "work": {"label": "WORK", "tasks": [{"id": "t_w1", "text": "Review https://example.com/pr/42", "done": False, "priority": 1}]},
                "personal": {"label": "PERSONAL", "tasks": [{"id": "t_p1", "text": "Book dentist", "done": False, "priority": 2}]},
                "ops": {"label": "OPS", "tasks": [{"id": "t_o1", "text": "Check canary", "done": True, "priority": 3}]},
            },
        }
        eng.smriti_state_path().write_text(json.dumps(legacy_multi), encoding="utf-8")
        st = eng.load_smriti_state()
        self.assertEqual(list(st["tabs"].keys()), ["main"])
        self.assertEqual(st["tabOrder"], ["main"])
        self.assertEqual(len(st["tabs"]["main"]["tasks"]), 3)

        # 7b) Thermal ball metrics (`red_count`, `lead_red_count`, `oldest_red_hours`) + `schedule` contract + POST `/api/settings`
        now = time.time()
        eng.save_user_config({
            "owner_slack_uid": "U_MGR_ALEX",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
        })

        def fake_get(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                if params.get("types") == "public_channel":
                    return {"ok": True, "channels": [{"id": "C_EXEC", "name": "exec-escalations", "updated": int(now * 1000)}]}
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                return {
                    "ok": True,
                    "messages": [
                        {"ts": f"{now - 18000:.6f}", "user": "U_VP", "text": "<@U_MGR_ALEX> need go/no-go decision on hotfix rollout?", "reply_count": 0},
                    ],
                }
            if method == "users.info":
                uid = params.get("user", "")
                if uid == "U_VP":
                    return {"ok": True, "user": {"name": "vp_morgan", "real_name": "Morgan VP", "profile": {"real_name": "Morgan VP", "title": "VP, Engineering"}}}
                return {"ok": True, "user": {"name": "arivera", "real_name": "Alex Rivera", "profile": {"real_name": "Alex Rivera"}}}
            return {"ok": False}

        eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_get)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as rh:
                hb = json.loads(rh.read().decode())
                self.assertEqual(hb["thermal"]["red_count"], 1)
                self.assertEqual(hb["thermal"]["lead_red_count"], 1)
                self.assertGreaterEqual(hb["thermal"]["oldest_red_hours"], 4.5)
                self.assertEqual(hb["schedule"]["active_windows"], "10:00-16:00,19:00-22:00")
                self.assertTrue(hb["schedule"]["weekdays_only"])
                self.assertTrue(hb["schedule"]["defer_on_zoom_or_mic"])

            # Patch schedule via `/api/settings` without re-sending Slack token
            sched_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/settings",
                data=json.dumps({
                    "active_windows": "09:30-16:00,19:00-21:30",
                    "auto_popup_interval_minutes": 45,
                    "defer_on_zoom_or_mic": False,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(sched_req, timeout=5) as rs:
                s_res = json.loads(rs.read().decode())
                self.assertTrue(s_res["ok"])
                self.assertEqual(s_res["config"]["active_windows"], "09:30-16:00,19:00-21:30")
                self.assertEqual(s_res["config"]["auto_popup_interval_minutes"], 45)
                self.assertFalse(s_res["config"]["defer_on_zoom_or_mic"])

            # Verify UI assets expose `? Colors` legend and `Open Slack` / `Open Gmail` links
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/mirchi-radar.js", timeout=5) as rjs:
                rjs_txt = rjs.read().decode()
                self.assertIn("sr-defs-card", rjs_txt)
                self.assertIn("Open Slack ↗", rjs_txt)
                self.assertIn("Open Gmail ↗", rjs_txt)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_8_enterprise_grid_stale_updated_dm_and_leads_peers_only_red_gate(self) -> None:
        now = time.time()
        eng.save_user_config({
            "owner_slack_uid": "U_MGR_ALEX",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
            "leadership_handles": ["boss_dir"],
            "peer_handles": ["peer_staff"],
            "leads_and_peers_only": True,
        })

        # Simulate Slack Enterprise Grid:
        #   - Boss's 1:1 DM lives on pagination page 9 with a frozen 6-month-old `updated` timestamp (`priority=0.82`),
        #     AND owner clicked 👍 reaction without replying to "can you share the actual slide vs a screenshot" -> MUST still be RED!
        #   - Peer tags owner in a group chat (`mpim`) with a request -> MUST be RED!
        #   - Junior IC tags owner in a public channel -> filtered out because `leads_and_peers_only=True`!
        stale_upd_ms = int((now - 180 * 86400) * 1000)

        def fake_get(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                ct = params.get("types")
                cur = params.get("cursor", "")
                if ct == "im":
                    page = int(cur.replace("p", "")) if cur.startswith("p") else 1
                    if page < 9:
                        return {
                            "ok": True,
                            "channels": [{"id": f"D_IDLE_{page}", "user": f"U_IDLE_{page}", "updated": stale_upd_ms, "priority": 0.0}],
                            "response_metadata": {"next_cursor": f"p{page + 1}"},
                        }
                    return {
                        "ok": True,
                        "channels": [{"id": "D_BOSS", "user": "U_BOSS", "updated": stale_upd_ms, "priority": 0.82}],
                        "response_metadata": {"next_cursor": ""},
                    }
                if ct == "mpim":
                    return {
                        "ok": True,
                        "channels": [{"id": "G_MPIM_1", "name": "mpdm-arivera--peer_staff--boss_dir-1", "updated": stale_upd_ms}],
                    }
                if ct == "public_channel":
                    return {
                        "ok": True,
                        "channels": [{"id": "C_GEN", "name": "eng-general", "updated": stale_upd_ms}],
                    }
                return {"ok": True, "channels": []}

            if method == "conversations.history":
                cid = params.get("channel")
                if cid == "D_BOSS":
                    return {
                        "ok": True,
                        "messages": [
                            {
                                "ts": f"{now - 3600:.6f}",
                                "user": "U_BOSS",
                                "text": "<@U_MGR_ALEX>. can you share the actual slide vs a screenshot",
                                "reactions": [{"name": "+1", "users": ["U_MGR_ALEX"], "count": 1}],
                            }
                        ],
                    }
                if cid == "G_MPIM_1":
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": f"{now - 1800:.6f}", "user": "U_PEER", "text": "<@U_MGR_ALEX> can you review the release readiness doc?", "reply_count": 0}
                        ],
                    }
                if cid == "C_GEN":
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": f"{now - 1200:.6f}", "user": "U_JR", "text": "<@U_MGR_ALEX> quick question on staging env?", "reply_count": 0}
                        ],
                    }
                return {"ok": True, "messages": []}

            if method == "users.info":
                uid = params.get("user", "")
                table = {
                    "U_MGR_ALEX": {"name": "arivera", "real_name": "Alex Rivera", "profile": {"real_name": "Alex Rivera", "title": "Sr Mgr, Engineering"}},
                    "U_BOSS": {"name": "boss_dir", "real_name": "Dana Boss", "profile": {"real_name": "Dana Boss", "title": "Director, Software Engineering"}},
                    "U_PEER": {"name": "peer_staff", "real_name": "Chris Peer", "profile": {"real_name": "Chris Peer", "title": "Principal Software Engineer"}},
                    "U_JR": {"name": "jr_dev", "real_name": "Sam Junior", "profile": {"real_name": "Sam Junior", "title": "Software Engineer"}},
                }
                return {"ok": True, "user": table.get(uid, {"name": uid, "real_name": uid, "profile": {}})}
            return {"ok": False}

        sw = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_get)
        self.assertEqual(sw["status"], "ok")
        ov = eng.read_overview(lookback_days=14)
        # Only Boss DM + Peer MPIM survive `leads_and_peers_only`, and BOTH are marked RED!
        self.assertEqual(len(ov["threads"]), 2)
        by_asker = {t["asker_name"]: t for t in ov["threads"]}
        self.assertIn("Dana Boss", by_asker)
        self.assertIn("Chris Peer", by_asker)
        self.assertNotIn("Sam Junior", by_asker)
        self.assertEqual(by_asker["Dana Boss"]["council_color"], "RED")
        self.assertEqual(by_asker["Dana Boss"]["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(by_asker["Chris Peer"]["council_color"], "RED")
        self.assertEqual(by_asker["Chris Peer"]["sender_persona"], eng.PERSONA_PEER)

    def test_9_flexible_email_slack_id_parser_org_depth_discovery_and_ignored_people(self) -> None:
        # Seed a mock org_structure.yaml inside isolated MIRCHI_HOME
        org_yaml = """
qa_management:
- username: vp_root
  full_name: Taylor VP
  email: vp_root@example.com
  role: VP, Engineering
- username: mgr_one
  full_name: Riley LineMgr
  email: mgr_one@example.com
  role: Director, QA
  manager: vp_root
- username: boss_peer_dir
  full_name: Casey BossPeer
  email: boss_peer_dir@example.com
  role: Director, Platform
  manager: vp_root
qa_engineers:
- username: arivera
  full_name: Alex Rivera
  email: arivera@example.com
  role: Sr Manager, QA
  manager: mgr_one
- username: peer_mgr
  full_name: Jamie PeerMgr
  email: peer_mgr@example.com
  role: Sr Manager, Automation
  manager: mgr_one
- username: ic_alpha
  full_name: Sam Alpha
  email: ic_alpha@example.com
  role: Staff QA Engineer
  manager: arivera
- username: ic_beta
  full_name: Pat Beta
  email: ic_beta@example.com
  role: QA Engineer
  manager: arivera
"""
        (self.home / "org_structure.yaml").write_text(org_yaml, encoding="utf-8")
        eng.save_user_config({
            "owner_slack_uid": "U01OWNER99",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
            "owner_email": "arivera@example.com",
            "ignored_people_handles": ["ic_beta"],
        })

        def fake_api(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.lookupByEmail":
                em = params.get("email", "")
                if em == "dana.exec@example.com":
                    return {"ok": True, "user": {"id": "U09EXEC88", "name": "dexec", "profile": {"real_name": "Dana Exec", "email": em, "title": "SVP"}}}
            if method == "users.info":
                uid = params.get("user", "")
                if uid == "W07PEER77":
                    return {"ok": True, "user": {"id": "W07PEER77", "name": "wpeer", "profile": {"real_name": "Weston Peer", "email": "wpeer@example.com", "title": "Principal Eng"}}}
                if uid == "U_MUTED":
                    return {"ok": True, "user": {"id": "U_MUTED", "name": "ic_beta", "profile": {"real_name": "Pat Beta", "email": "ic_beta@example.com"}}}
                if uid == "U01OWNER99":
                    return {"ok": True, "user": {"id": "U01OWNER99", "name": "arivera", "profile": {"real_name": "Alex Rivera", "email": "arivera@example.com"}}}
            if method == "users.conversations":
                if params.get("types") == "im":
                    return {"ok": True, "channels": [{"id": "D_MUTED", "user": "U_MUTED", "updated": int(time.time() * 1000), "priority": 0.9}]}
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                return {"ok": True, "messages": [{"ts": f"{time.time() - 600:.6f}", "user": "U_MUTED", "text": "<@U01OWNER99> can you approve this?"}]}
            return {"ok": False}

        # 9a) Mixed email + Slack ID + <@UID|name> + @handle resolution
        res = eng.resolve_flexible_person_identifiers(
            "Dana Exec <dana.exec@example.com>, W07PEER77; @mgr_one\n<@W07PEER77|wpeer>",
            token="fixture_tok",
            api_get=fake_api,
        )
        self.assertEqual(res["handles"], ["dexec", "wpeer", "mgr_one"])

        # 9b) Depth 1 vs Depth 2 Org Discovery
        d1 = eng.discover_org_and_team(depth=1, slack_token="fixture_tok", api_get=fake_api)
        d1_leads = {x["handle"]: x for x in d1["leadership"]}
        d1_peers = {x["handle"]: x for x in d1["peers"]}
        d1_team = {x["handle"]: x for x in d1["team"]}
        self.assertIn("mgr_one", d1_leads)
        self.assertNotIn("vp_root", d1_leads)
        self.assertNotIn("boss_peer_dir", d1_leads)
        self.assertIn("peer_mgr", d1_peers)
        self.assertIn("ic_alpha", d1_team)
        self.assertNotIn("ic_beta", d1_team)
        self.assertIn("ic_beta", d1["ignored_handles"])

        d2 = eng.discover_org_and_team(depth=2, slack_token="fixture_tok", api_get=fake_api)
        d2_leads = {x["handle"]: x for x in d2["leadership"]}
        self.assertIn("mgr_one", d2_leads)
        self.assertIn("vp_root", d2_leads)
        self.assertIn("boss_peer_dir", d2_leads)

        # 9c) Muted/ignored person is suppressed from sweep & overview
        sw = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_api)
        self.assertEqual(sw["status"], "ok")
        ov = eng.read_overview(lookback_days=14)
        self.assertEqual(len(ov["threads"]), 0)

    def test_10_monitored_channels_all_search_discovery_vs_explicit_hashtag_filter(self) -> None:
        now = time.time()
        # Verify parser: comma-separated #channels, bare names auto-prefixed with #, and "ALL" override
        self.assertEqual(eng.parse_monitored_channels("#core-qa, release-war-room, #CORE-QA"), ["#core-qa", "#release-war-room"])
        self.assertEqual(eng.parse_monitored_channels("all"), ["ALL"])
        self.assertEqual(eng.parse_monitored_channels("#core-qa, ALL"), ["ALL"])

        # Saving legacy `"all"` inside `team_group_keywords` migrates cleanly to `monitored_channels=["ALL"]`
        # and strips `"all"` so words like "overall" / "call" never false-match!
        cfg_mig = eng.save_user_config({
            "owner_slack_uid": "U_OWNER",
            "owner_name": "Alex Rivera",
            "owner_handle": "arivera",
            "team_group_keywords": ["all", "@core-qa"],
        })
        self.assertEqual(cfg_mig["monitored_channels"], ["ALL"])
        self.assertEqual(cfg_mig["team_group_keywords"], ["@core-qa"])

        def fake_ch_api(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "search.messages":
                # Simulate owner being @pinged in an unjoined/distant channel `#exec-ask-room` (`C_DISTANT`)
                return {
                    "ok": True,
                    "messages": {
                        "matches": [
                            {
                                "ts": f"{now - 900:.6f}",
                                "channel": {"id": "C_DISTANT", "name": "exec-ask-room", "is_im": False, "is_mpim": False, "is_private": False},
                            }
                        ]
                    },
                }
            if method == "users.conversations":
                if params.get("types") == "public_channel":
                    return {
                        "ok": True,
                        "channels": [
                            {"id": "C_DLP", "name": "core-qa", "updated": int(now * 1000)},
                            {"id": "C_NOISE", "name": "random-chat", "updated": int(now * 1000)},
                        ],
                    }
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                cid = params.get("channel")
                if cid == "C_DISTANT":
                    return {"ok": True, "messages": [{"ts": f"{now - 900:.6f}", "user": "U_DIR", "text": "<@U_OWNER> can you confirm go/no-go?"}]}
                if cid == "C_DLP":
                    return {"ok": True, "messages": [{"ts": f"{now - 800:.6f}", "user": "U_DIR", "text": "<@U_OWNER> please review #core-qa sign-off?"}]}
                if cid == "C_NOISE":
                    # Contains "overall" — must NOT false-trigger from old "all" keyword!
                    return {"ok": True, "messages": [{"ts": f"{now - 700:.6f}", "user": "U_DIR", "text": "Overall status looks fine today."}]}
                return {"ok": True, "messages": []}
            if method == "users.info":
                uid = params.get("user", "")
                if uid == "U_DIR":
                    return {"ok": True, "user": {"name": "dir_pm", "real_name": "Pat Director", "profile": {"real_name": "Pat Director", "title": "Director, PM"}}}
                return {"ok": True, "user": {"name": "arivera", "real_name": "Alex Rivera", "profile": {"real_name": "Alex Rivera"}}}
            return {"ok": False}

        # 10a) "ALL" mode captures BOTH `#core-qa` AND `search.messages`-discovered `#exec-ask-room`, while ignoring untagged "Overall..."
        sw_all = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_ch_api)
        self.assertEqual(sw_all["status"], "ok")
        ov_all = eng.read_overview(lookback_days=14)
        ch_names_all = {t["channel_name"] for t in ov_all["threads"]}
        self.assertEqual(ch_names_all, {"core-qa", "exec-ask-room"})

        # 10b) Explicit `#core-qa` mode restricts channel scanning/display strictly to `#core-qa` (plus DMs/MPIMs)
        eng.save_user_config({"monitored_channels": "#core-qa"})
        sw_sub = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_ch_api)
        self.assertEqual(sw_sub["status"], "ok")
        ov_sub = eng.read_overview(lookback_days=14)
        ch_names_sub = {t["channel_name"] for t in ov_sub["threads"]}
        self.assertEqual(ch_names_sub, {"core-qa"})

    def test_11_big_splash_deck_and_uninstall_instructions_contract(self) -> None:
        eng.ensure_radar_db()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/settings", timeout=5) as rs:
                sj = json.loads(rs.read().decode())
                self.assertIn("repo_dir", sj)
                self.assertTrue(os.path.isdir(sj["repo_dir"]))
                self.assertIn("port", sj)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as ri:
                idx_html = ri.read().decode()
                self.assertIn("mir-uninstall-details", idx_html)
                self.assertIn("--uninstall --purge", idx_html)
                self.assertIn("--verify", idx_html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/deck", timeout=5) as rd:
                self.assertEqual(rd.status, 200)
                deck_html = rd.read().decode()
                self.assertIn('data-theme="light"', deck_html)
                self.assertIn("Act 1 · Big Splash Pitch", deck_html)
                self.assertIn("5-Minute Live Demo Choreography", deck_html)
                self.assertIn("--uninstall --purge", deck_html)
                self.assertIn("Interactive Org-Discovery Sandbox", deck_html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/guide", timeout=5) as rg:
                self.assertEqual(rg.status, 200)
                guide_html = rg.read().decode()
                self.assertIn("User Guide", guide_html)
                self.assertIn("v10-menubar-popover-radar.png", guide_html)
                self.assertIn("v10-split-mirchi-smriti.png", guide_html)
                self.assertIn("slack-setup-6step-strip.png", guide_html)
                self.assertIn("slack-setup-walkthrough.mp4", guide_html)
                self.assertIn("Zero External LLMs", guide_html)
                self.assertIn("display_information:", guide_html)
                self.assertIn(".gmail-mcp", guide_html)
                self.assertNotIn("Plot Twist", guide_html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/slack-setup-walkthrough.mp4", timeout=5) as rvid:
                self.assertEqual(rvid.status, 200)
                self.assertGreater(len(rvid.read()), 100_000)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/slack-app-manifest.yaml", timeout=5) as rman:
                self.assertEqual(rman.status, 200)
                man_txt = rman.read().decode()
                self.assertIn("display_information:", man_txt)
                self.assertIn("channels:history", man_txt)
                self.assertIn("users:read.email", man_txt)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/guide.pdf", timeout=5) as rpdf:
                self.assertEqual(rpdf.status, 200)
                pdf_bytes = rpdf.read()
                self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
                self.assertGreater(len(pdf_bytes), 500_000)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_12_green_checkmark_reaction_closes_peer_and_lead_asks(self) -> None:
        now = 1_785_000_000.0
        user_lookup = {
            "U_OWNER": {"real_name": "Rithvik Javgal", "username": "rjavgal", "persona": eng.PERSONA_LEADERSHIP},
            "U_PATRICK": {
                "real_name": "Jordan Taylor",
                "username": "jtaylor",
                "title": "Principal Software Automation/Test Engineer",
                "persona": eng.PERSONA_PEER,
            },
            "U_GARY": {
                "real_name": "Casey Kim",
                "username": "ckim",
                "title": "Sr Principal Software Automation/Test Engineer",
                "persona": eng.PERSONA_PEER,
                "is_team": True,
            },
            "U_VP": {
                "real_name": "Dana VP",
                "username": "dvp",
                "title": "VP, Engineering",
                "persona": eng.PERSONA_LEADERSHIP,
            },
        }

        # 12a) Exact reproduction of Jordan's MR approval ping with owner's green checkmark (`white_check_mark`) -> CLOSED (NOT RED!)
        patrick_msg = {
            "ts": f"{now - 7200:.6f}",
            "user": "U_PATRICK",
            "text": (
                "<!here> <@U_OWNER> <@U_GARY> please approve, I added a skill to stabilize failing tests\n"
                "<https://git.example.com/core/test-suite/-/merge_requests/1829>\n"
                "I used it to file property failed tests\n"
                "<https://git.example.com/core/test-suite/-/merge_requests/1828>\n"
                "Please approve both MRs"
            ),
            "reactions": [{"name": "white_check_mark", "users": ["U_OWNER"], "count": 1}],
        }
        cl_checked = eng.classify_thread_attention(
            owner_uid="U_OWNER",
            owner_name="Rithvik Javgal",
            owner_handle="rjavgal",
            channel_name="qa-leads-only",
            channel_type="private_channel",
            root_msg=patrick_msg,
            replies=[],
            user_lookup=user_lookup,
            now_ts=now,
        )
        self.assertIsNotNone(cl_checked)
        assert cl_checked is not None
        self.assertEqual(cl_checked["state"], eng.STATE_CLOSED)
        self.assertEqual(cl_checked["council_color"], "GREEN")
        self.assertTrue(cl_checked["owner_replied_after"])

        # 12b) Even an explicit `?` or deliverable ask from a VP closes when marked with `white_check_mark` (`✅`)
        vp_done_msg = {
            "ts": f"{now - 3600:.6f}",
            "user": "U_VP",
            "text": "<@U_OWNER> can you share the Q1 readiness deck?",
            "reactions": [{"name": "white_check_mark::skin-tone-4", "users": ["U_OWNER"], "count": 1}],
        }
        cl_vp_done = eng.classify_thread_attention(
            owner_uid="U_OWNER",
            owner_name="Rithvik Javgal",
            owner_handle="rjavgal",
            channel_name="exec-sync",
            channel_type="private_channel",
            root_msg=vp_done_msg,
            replies=[],
            user_lookup=user_lookup,
            now_ts=now,
        )
        assert cl_vp_done is not None
        self.assertEqual(cl_vp_done["state"], eng.STATE_CLOSED)
        self.assertEqual(cl_vp_done["council_color"], "GREEN")

        # 12c) Without any reaction or reply, Jordan's approval ask remains RED (`STATE_UNRESOLVED`)
        patrick_unacted = dict(patrick_msg, reactions=[])
        cl_open = eng.classify_thread_attention(
            owner_uid="U_OWNER",
            owner_name="Rithvik Javgal",
            owner_handle="rjavgal",
            channel_name="qa-leads-only",
            channel_type="private_channel",
            root_msg=patrick_unacted,
            replies=[],
            user_lookup=user_lookup,
            now_ts=now,
        )
        assert cl_open is not None
        self.assertEqual(cl_open["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(cl_open["council_color"], "RED")

    def test_13_dm_8hr_cross_stream_reply_closes_threaded_and_inline_asks(self) -> None:
        now = time.time()
        eng.save_user_config({
            "owner_slack_uid": "U_OWNER",
            "owner_name": "Rithvik Javgal",
            "owner_handle": "rjavgal",
            "peer_handles": ["ckim", "jtaylor"],
            "workspace_url": "https://acme-global.slack.com",
        })

        root_ts = f"{now - 90000:.6f}"          # ~25h ago root DM thread (`reply_count=7` like Casey's D0EXAMPLE1:1797036300)
        gary_ask_ts = f"{now - 87800:.6f}"      # 17:21 Casey asks inside that thread (`thread_broadcast`)
        owner_ack_ts = f"{now - 87740:.6f}"     # 17:22 (60s later!) owner replies "sure, 1 sec" in main DM stream (unthreaded!)
        owner_link_ts = f"{now - 80000:.6f}"    # ~2.1h later owner posts JIRA filter URL in main DM stream (within 8h window)
        unanswered_dm_ts = f"{now - 7200:.6f}"  # Separate DM from Jordan 2h ago with NO reply yet -> must stay RED

        def fake_dm_api(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                if params.get("types") == "im":
                    return {
                        "ok": True,
                        "channels": [
                            {"id": "D_GARY", "user": "U_GARY", "updated": 1700000000000, "priority": 0.9},
                            {"id": "D_PAT", "user": "U_PAT", "updated": 1700000000000, "priority": 0.85},
                        ],
                    }
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                cid = params.get("channel")
                if cid == "D_GARY":
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": owner_link_ts, "user": "U_OWNER", "text": "shared the eusc JIRA filter permissions now: https://jira.example.com/issues/?filter=9911"},
                            {"ts": owner_ack_ts, "user": "U_OWNER", "text": "sure, 1 sec"},
                            {
                                "ts": gary_ask_ts,
                                "thread_ts": root_ts,
                                "subtype": "thread_broadcast",
                                "user": "U_GARY",
                                "text": "<@U_OWNER> also, can you share JIRA filter for the eusc? I could not share for some reason... ```labels = eusc AND status not in (closed, merged, released) ORDER BY created```",
                            },
                            {
                                "ts": root_ts,
                                "thread_ts": root_ts,
                                "user": "U_GARY",
                                "text": "PROJ-3364 onboarding sync notes",
                                "reply_count": 2,
                                "reply_users": ["U_GARY"],
                            },
                        ],
                    }
                if cid == "D_PAT":
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": unanswered_dm_ts, "user": "U_PAT", "text": "<@U_OWNER> can you approve hotfix cut for 26.17?"},
                        ],
                    }
                return {"ok": True, "messages": []}
            if method == "conversations.replies":
                if params.get("channel") == "D_GARY" and params.get("ts") == root_ts:
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": root_ts, "thread_ts": root_ts, "user": "U_GARY", "text": "PROJ-3364 onboarding sync notes"},
                            {"ts": f"{now - 88000:.6f}", "thread_ts": root_ts, "user": "U_GARY", "text": "we had multiple sessions and she is fully onboard."},
                            {
                                "ts": gary_ask_ts,
                                "thread_ts": root_ts,
                                "user": "U_GARY",
                                "text": "<@U_OWNER> also, can you share JIRA filter for the eusc? I could not share for some reason... ```labels = eusc AND status not in (closed, merged, released) ORDER BY created```",
                            },
                        ],
                    }
                return {"ok": True, "messages": []}
            if method == "users.info":
                uid = params.get("user", "")
                table = {
                    "U_OWNER": {"name": "rjavgal", "real_name": "Rithvik Javgal", "profile": {"real_name": "Rithvik Javgal", "title": "Sr Mgr, QA"}},
                    "U_GARY": {"name": "ckim", "real_name": "Casey Kim", "profile": {"real_name": "Casey Kim", "title": "Sr Principal Software Automation/Test Engineer"}},
                    "U_PAT": {"name": "jtaylor", "real_name": "Jordan Taylor", "profile": {"real_name": "Jordan Taylor", "title": "Principal Software Automation/Test Engineer"}},
                }
                return {"ok": True, "user": table.get(uid, {"name": uid, "real_name": uid, "profile": {}})}
            return {"ok": False}

        sw = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_dm_api)
        self.assertEqual(sw["status"], "ok")
        ov = eng.read_overview(lookback_days=14)
        gary_rows = [t for t in ov["threads"] if t["channel_id"] == "D_GARY"]
        self.assertEqual(len(gary_rows), 1)
        self.assertEqual(gary_rows[0]["state"], eng.STATE_CLOSED)
        self.assertEqual(gary_rows[0]["council_color"], "GREEN")

        pat_rows = [t for t in ov["threads"] if t["channel_id"] == "D_PAT"]
        self.assertEqual(len(pat_rows), 1)
        self.assertEqual(pat_rows[0]["state"], eng.STATE_UNRESOLVED)
        self.assertEqual(pat_rows[0]["council_color"], "RED")

    def test_14_circular_scan_progress_telemetry_and_grid_color_definitions(self) -> None:
        eng.ensure_radar_db()
        os.environ["MIRCHI_TEST_SLACK_TOKEN"] = ""
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as rh:
                hb = json.loads(rh.read().decode())
                self.assertIn("scan_state", hb)
                self.assertIn("phase", hb["scan_state"])
                self.assertIn("progress_pct", hb["scan_state"])
                self.assertIn("phase_label", hb["scan_state"])

            async_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mirchi/scan",
                data=json.dumps({"lookback_days": 7, "force_full": True, "async": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(async_req, timeout=5) as ra:
                aj = json.loads(ra.read().decode())
                self.assertTrue(aj.get("started"))
                self.assertIn("scan_state", aj)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/mirchi-radar.js", timeout=5) as rjs:
                js_txt = rjs.read().decode()
                self.assertIn("sr-scan-overlay", js_txt)
                self.assertIn("sr-radar-orb", js_txt)
                self.assertIn("watchActiveScanAndPopulate", js_txt)
                self.assertIn("sr-grid-keybar", js_txt)
                self.assertIn("Needs Your Reply / Decision", js_txt)
                self.assertIn("Answered (+1 ACK Ready)", js_txt)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_15_bulk_select_and_ack_strictly_green_and_blue_only(self) -> None:
        db_p = eng.ensure_radar_db()
        now = time.time()
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(str(db_p))) as conn:
            sample_rows = [
                ("C1:red1", "C1", "war-room", f"{now - 600:.2f}", "VP Dana", eng.STATE_UNRESOLVED, 90, "RED"),
                ("C1:yel1", "C1", "qa-sync", f"{now - 500:.2f}", "Lead Sam", eng.STATE_WAITING_TEAM, 55, "YELLOW"),
                ("C1:grn1", "C1", "customer-esc", f"{now - 400:.2f}", "PM Pat", eng.STATE_NEEDS_ACK, 30, "GREEN"),
                ("C1:blu1", "C1", "announcements", f"{now - 300:.2f}", "Release Bot", eng.STATE_WAITING_TEAM, 42, "BLUE"),
            ]
            for tkey, cid, cname, tts, asker, st, urg, col in sample_rows:
                conn.execute(
                    """
                    INSERT INTO radar_threads (
                        thread_key, source, channel_id, channel_name, channel_type, thread_ts, mention_ts,
                        asker_id, asker_name, asker_title, sender_persona, ask_tier,
                        question_excerpt, latest_reply_ts, latest_responder_id, latest_responder_name,
                        latest_responder_team, latest_reply_excerpt, reply_count, participant_count,
                        owner_replied_after, team_replied_after, state, urgency_score,
                        council_priority, council_color, council_bucket, council_advocate, council_skeptic,
                        council_consensus, ai_summary, ai_suggested_action, analysis_source,
                        content_hash, ticket_refs_json, permalink, manually_closed, ignored, ack_reply_ts, updated_at
                    ) VALUES (?, 'slack', ?, ?, 'public_channel', ?, ?, 'U1', ?, '', 'peer', 'primary_ask',
                              'sample text', ?, 'U2', 'Alice Dev', 1, 'resolved', 1, 2,
                              0, 1, ?, ?, 'MED', ?, 'misc', '', '', '', '', '', 'council_2p',
                              'h1', '[]', '', 0, 0, '', ?)
                    """,
                    (tkey, cid, cname, tts, tts, asker, tts, st, urg, col, now),
                )
            conn.commit()

        posted_slack_calls: list[dict] = []
        orig_post = eng.slack_api_post
        eng.slack_api_post = lambda tok, method, payload, timeout=12.0: (
            posted_slack_calls.append({"method": method, "payload": payload}) or {"ok": True, "ts": "999.1"}
        )

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.MirchiRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # Attempt bulk `ack` across ALL 4 colors -> ONLY `C1:grn1` & `C1:blu1` may process; `RED` & `YELLOW` MUST be protected!
            bulk_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/mirchi/bulk-ack",
                data=json.dumps({
                    "thread_keys": ["C1:red1", "C1:yel1", "C1:grn1", "C1:blu1"],
                    "action": "ack",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(bulk_req, timeout=5) as rb:
                res = json.loads(rb.read().decode())
                self.assertTrue(res["ok"])
                self.assertEqual(set(res["processed_keys"]), {"C1:grn1", "C1:blu1"})
                self.assertEqual(set(res["skipped_protected"]), {"C1:red1", "C1:yel1"})

            # Public Slack `+1` reply was posted ONLY on `C1:grn1` (NOT on `BLUE` broadcast `C1:blu1`, and never on `RED`/`YELLOW`)!
            self.assertEqual(len(posted_slack_calls), 1)
            self.assertEqual(posted_slack_calls[0]["payload"]["thread_ts"], f"{now - 400:.2f}")
            self.assertIn("Alice", posted_slack_calls[0]["payload"]["text"])

            ov = eng.read_overview(lookback_days=14)
            by_key = {row["thread_key"]: row for row in ov["threads"]}
            self.assertEqual(by_key["C1:red1"]["state"], eng.STATE_UNRESOLVED)
            self.assertEqual(by_key["C1:yel1"]["state"], eng.STATE_WAITING_TEAM)
            self.assertEqual(by_key["C1:grn1"]["state"], eng.STATE_CLOSED)
            self.assertEqual(by_key["C1:blu1"]["state"], eng.STATE_CLOSED)
        finally:
            eng.slack_api_post = orig_post
            httpd.shutdown()
            httpd.server_close()

    def test_16_multi_workspace_rnd_token_and_high_prio_watchlist_fires(self) -> None:
        now = time.time()
        os.environ["MIRCHI_TEST_SLACK_TOKEN"] = "tok_global_ws"
        os.environ["MIRCHI_TEST_SLACK_RND_TOKEN"] = "tok_rnd_ws"
        eng.save_user_config({
            "owner_slack_uid": "W_OWNER",
            "owner_name": "Rithvik Javgal",
            "owner_handle": "rjavgal",
            "workspace_url": "https://acme-global.slack.com",
            "rnd_workspace_url": "https://acme-rnd.slack.com",
            "leads_and_peers_only": True,
            "high_prio_watchlist": [
                {"id": "C_RND_LAB", "name": "rnd-release-qa", "workspace": "rnd"},
                {"id": "C_GLB_AUTO", "name": "qa-automation-results", "workspace": "global"},
            ],
            "ambient_watchlist_fires": True,
        })

        def fake_multi_ws(tok: str, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
            params = params or {}
            if method == "users.conversations":
                if tok == "tok_rnd_ws" and params.get("types") == "private_channel":
                    return {"ok": True, "channels": [{"id": "C_RND_LAB", "name": "rnd-release-qa", "updated": int(now * 1000)}]}
                if tok == "tok_global_ws" and params.get("types") == "private_channel":
                    return {"ok": True, "channels": [{"id": "C_GLB_AUTO", "name": "qa-automation-results", "updated": int(now * 1000)}]}
                return {"ok": True, "channels": []}
            if method == "conversations.history":
                cid = params.get("channel")
                if cid == "C_RND_LAB" and tok == "tok_rnd_ws":
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": f"{now - 1200:.6f}", "user": "U_LEAD", "text": "<@W_OWNER> can you approve Core MR !1836 for RND staging?"},
                        ],
                    }
                if cid == "C_GLB_AUTO" and tok == "tok_global_ws":
                    return {
                        "ok": True,
                        "messages": [
                            {"ts": f"{now - 900:.6f}", "user": "U_CI", "text": "3 Nightly pipeline failures on ap_stg3_ocr_tests (PROJ-3158) — release sign-off blocked"},
                            {"ts": f"{now - 600:.6f}", "user": "U_CI", "text": "Routine build started for branch dev"},
                        ],
                    }
                return {"ok": False, "error": "channel_not_found"}
            if method == "users.info":
                uid = params.get("user", "")
                if uid == "U_LEAD":
                    return {"ok": True, "user": {"name": "amorgan", "real_name": "A. Morgan", "profile": {"real_name": "A. Morgan", "title": "Director, Engineering"}}}
                return {"ok": True, "user": {"name": "ci_runner", "real_name": "CI Runner", "profile": {"real_name": "CI Runner", "title": "Software Engineer"}}}
            return {"ok": False}

        sw = eng.run_sweep(lookback_days=14, force_full=True, trigger_source="unit_test", api_get=fake_multi_ws)
        self.assertEqual(sw["status"], "ok")
        ov = eng.read_overview(lookback_days=14)
        self.assertTrue(ov["rnd_connected"])
        self.assertEqual(ov["watchlist_count"], 2)
        by_ch = {t["channel_id"]: t for t in ov["threads"]}
        # 1) RND workspace direct ask fetched with tok_rnd_ws & linked to acme-rnd.slack.com
        self.assertIn("C_RND_LAB", by_ch)
        self.assertEqual(by_ch["C_RND_LAB"]["council_color"], "RED")
        self.assertTrue(by_ch["C_RND_LAB"]["permalink"].startswith("https://acme-rnd.slack.com/archives/C_RND_LAB/"))
        # 2) Global watchlist ambient fire surfaces as YELLOW even under leads_and_peers_only=True, while routine message is ignored!
        self.assertIn("C_GLB_AUTO", by_ch)
        self.assertEqual(by_ch["C_GLB_AUTO"]["ask_tier"], "watchlist_fire")
        self.assertEqual(by_ch["C_GLB_AUTO"]["council_color"], "YELLOW")
        self.assertEqual(len(ov["threads"]), 2)

    def test_17_discover_local_slack_tokens_auto_import_fast_path(self) -> None:
        fake_home = self.home / "fake_user_home"
        mcp_dir = fake_home / ".mcp"
        mcp_dir.mkdir(parents=True)
        # Note: construct prefixes dynamically so static scanners (ggshield) never mistake synthetic test strings for Slack tokens
        p_pfx = "xox" + "p-"
        b_pfx = "xox" + "b-"
        e_pfx = "xox" + "e-"
        (mcp_dir / "slack-credentials.env").write_text(
            "# comment\n"
            f'export SLACK_BOT_TOKEN="{b_pfx}ignore-bot"\n'
            f'export SLACK_CONFIG_TOKEN="{e_pfx}ignore-expiring-config"\n'
            f'export SLACK_GLOBAL_TOKEN="{p_pfx}fixture-primary-99"\n'
            f"export SLACK_RND_TOKEN='{p_pfx}fixture-rnd-88'\n",
            encoding="utf-8",
        )
        old_env = {k: os.environ.pop(k, None) for k in ("SLACK_GLOBAL_TOKEN", "SLACK_USER_TOKEN", "SLACK_TOKEN", "SLACK_RND_TOKEN")}
        try:
            found = eng.discover_local_slack_tokens(home_dir=fake_home)
            self.assertEqual(found["primary"], f"{p_pfx}fixture-primary-99")
            self.assertIn("~/.mcp/slack-credentials.env", found["primary_source"])
            self.assertEqual(found["rnd"], f"{p_pfx}fixture-rnd-88")
            self.assertIn("~/.mcp/slack-credentials.env", found["rnd_source"])
        finally:
            for k, v in old_env.items():
                if v is not None:
                    os.environ[k] = v

    def test_18_software_update_check_and_zero_prompt_apply(self) -> None:
        import subprocess
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Mirchi Test",
            "GIT_AUTHOR_EMAIL": "mirchi@example.com",
            "GIT_COMMITTER_NAME": "Mirchi Test",
            "GIT_COMMITTER_EMAIL": "mirchi@example.com",
        }
        bare_remote = self.home / "remote_origin.git"
        upstream_work = self.home / "upstream_work"
        local_clone = self.home / "local_clone"
        subprocess.run(["git", "init", "--template=", "--bare", "-b", "main", str(bare_remote)], check=True, env=git_env, capture_output=True)
        subprocess.run(["git", "clone", "--template=", str(bare_remote), str(upstream_work)], check=True, env=git_env, capture_output=True)
        subprocess.run(["git", "-C", str(upstream_work), "checkout", "-b", "main"], check=False, env=git_env, capture_output=True)
        (upstream_work / "VERSION.txt").write_text("v10.3.0\n", encoding="utf-8")
        (upstream_work / "notes.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(upstream_work), "add", "."], check=True, env=git_env, capture_output=True)
        subprocess.run(["git", "-C", str(upstream_work), "commit", "-m", "chore: initial release"], check=True, env=git_env, capture_output=True)
        subprocess.run(["git", "-C", str(upstream_work), "push", "-u", "origin", "main"], check=True, env=git_env, capture_output=True)

        subprocess.run(["git", "clone", "--template=", str(bare_remote), str(local_clone)], check=True, env=git_env, capture_output=True)

        # 1) Up-to-date check
        st0 = eng.check_for_software_update(force=True, repo_dir=local_clone)
        self.assertTrue(st0["ok"])
        self.assertFalse(st0["update_available"])
        self.assertEqual(st0["behind_count"], 0)

        # 2) Publish 2 new commits to origin/main
        (upstream_work / "VERSION.txt").write_text("v10.3.1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(upstream_work), "commit", "-am", "feat: add Scoville turbo mode"], check=True, env=git_env, capture_output=True)
        (upstream_work / "VERSION.txt").write_text("v10.4.0\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(upstream_work), "commit", "-am", "feat: zero-prompt 1-click updater"], check=True, env=git_env, capture_output=True)
        subprocess.run(["git", "-C", str(upstream_work), "push", "origin", "main"], check=True, env=git_env, capture_output=True)

        st1 = eng.check_for_software_update(force=True, repo_dir=local_clone)
        self.assertTrue(st1["ok"])
        self.assertTrue(st1["update_available"])
        self.assertEqual(st1["behind_count"], 2)
        self.assertIn("zero-prompt 1-click updater", st1["latest_subject"])

        # 3) Dirty tracked file in local_clone is preserved via auto-stash during 1-click update!
        (local_clone / "notes.txt").write_text("local user tweak\n", encoding="utf-8")
        applied = eng.perform_software_update(repo_dir=local_clone, skip_installer=True)
        self.assertTrue(applied["ok"], msg=str(applied))
        self.assertTrue(applied["updated"])
        self.assertEqual(applied["commits_pulled"], 2)
        self.assertEqual((local_clone / "VERSION.txt").read_text(encoding="utf-8").strip(), "v10.4.0")
        self.assertEqual((local_clone / "notes.txt").read_text(encoding="utf-8").strip(), "local user tweak")

        st2 = eng.check_for_software_update(force=True, repo_dir=local_clone)
        self.assertFalse(st2["update_available"])
        self.assertEqual(st2["behind_count"], 0)

        # 4) Contract check: UI shell & HTTP endpoint expose the update button and status
        idx_html = (Path(__file__).resolve().parent.parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("mir-update-btn", idx_html)
        self.assertIn("/api/update/apply", idx_html)
        self.assertIn("Update Available", idx_html)


if __name__ == "__main__":
    unittest.main()
