"""Tests for OpenCode integration: wiring, backups, probes, resume/fork, DB helpers."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from couchhop import opencode as opencode_mod
from couchhop.opencode import OpenCodeClient, continuation_title, model_to_string, PROBE_MESSAGE
from couchhop.util import now_ms
from tests.support import (
    TempEnvTestCase,
    add_message,
    add_session,
    assistant_ok,
    create_opencode_db,
    free_limit_error,
    model_json,
)


class FakeProc:
    def __init__(self, code: int | None = 0) -> None:
        self.code = code
        self.terminated = False

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return self.code

    def kill(self) -> None:
        self.terminated = True


class ModelStringTests(unittest.TestCase):
    def test_model_to_string_formats(self) -> None:
        self.assertEqual(model_to_string(""), "")
        self.assertEqual(model_to_string("opencode/foo#max"), "opencode/foo#max")
        self.assertEqual(
            model_to_string({"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"}),
            "opencode/deepseek-v4.1-flash-free#max",
        )
        self.assertEqual(model_to_string({"modelID": "m", "provider": "p"}), "p/m")
        self.assertEqual(model_to_string({"id": "m"}), "m")
        self.assertEqual(
            model_to_string(json.dumps({"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"})),
            "opencode/deepseek-v4.1-flash-free#max",
        )
        self.assertEqual(model_to_string(None), "")


class WiringTests(TempEnvTestCase):
    def _client(self) -> OpenCodeClient:
        app = self.make_app()
        return app.opencode

    def test_wire_preserves_secrets_and_restores_cleanly(self) -> None:
        original = {
            "password": "super-secret-password",
            "port": 28894,
            "custom": {"nested": True},
            "env": {
                "HTTPS_PROXY": "http://127.0.0.1:41987",
                "HTTP_PROXY": "http://127.0.0.1:41987",
                "https_proxy": "http://127.0.0.1:41987",
                "http_proxy": "http://127.0.0.1:41987",
                "NO_PROXY": "localhost",
                "UNRELATED": "keep-me",
            },
        }
        self.write_service(original)
        client = self._client()
        before = client.wiring_status()
        self.assertTrue(before["exists"])
        self.assertFalse(before["wired_to_couchhop"])
        self.assertTrue(before["foreign_proxy"])
        self.assertEqual(before["backups"]["count"], 0)

        with mock.patch.object(client, "restart_service", return_value=(True, "service restarted")) as restart:
            res = client.wire_to_couchhop(client.settings.get("proxy_port"))
        self.assertTrue(res["ok"])
        self.assertTrue(res["restarted"])
        self.assertTrue(res["backup"])
        restart.assert_called_once()
        cfg = self.read_service()
        self.assertEqual(cfg["password"], "super-secret-password")
        self.assertEqual(cfg["port"], 28894)
        self.assertEqual(cfg["custom"], {"nested": True})
        self.assertEqual(cfg["env"]["UNRELATED"], "keep-me")
        proxy_url = f"http://127.0.0.1:{client.settings.get('proxy_port')}"
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            self.assertEqual(cfg["env"][key], proxy_url)
        for key in ("NO_PROXY", "no_proxy"):
            self.assertEqual(cfg["env"][key], "127.0.0.1,localhost,::1")

        status = client.wiring_status()
        self.assertTrue(status["wired_to_couchhop"])
        self.assertFalse(status["foreign_proxy"])
        self.assertEqual(status["proxy_url"], proxy_url)
        self.assertEqual(status["backups"]["count"], 1)
        self.assertNotIn("super-secret-password", json.dumps(status))
        backup_files = sorted((self.tmp / "couchhop-home" / "backups").glob("service-*.json"))
        self.assertEqual(len(backup_files), 1)
        backup_text = backup_files[0].read_text(encoding="utf-8")
        self.assertIn("super-secret-password", backup_text)
        self.assertEqual(json.loads(backup_text), original)

        time.sleep(0.02)
        with mock.patch.object(client, "restart_service", return_value=(True, "ok")):
            res = client.unwire_direct()
        self.assertTrue(res["ok"])
        cfg = self.read_service()
        self.assertEqual(cfg["password"], "super-secret-password")
        self.assertEqual(cfg["env"], {"UNRELATED": "keep-me"})
        self.assertFalse(client.wiring_status()["wired_to_couchhop"])
        self.assertFalse(client.wiring_status()["foreign_proxy"])
        self.assertEqual(client.wiring_status()["backups"]["count"], 2)

        # Restore newest backup: the wired config, backed up right before unwiring.
        time.sleep(0.02)
        with mock.patch.object(client, "restart_service", return_value=(True, "ok")):
            res = client.restore_backup()
        self.assertTrue(res["ok"])
        cfg = self.read_service()
        self.assertEqual(cfg["env"]["HTTPS_PROXY"], proxy_url)
        self.assertEqual(cfg["password"], "super-secret-password")
        self.assertTrue(client.wiring_status()["wired_to_couchhop"])
        self.assertEqual(client.wiring_status()["backups"]["count"], 3)

    def test_wire_creates_missing_service_json_and_backup_is_absent(self) -> None:
        self.assertFalse(self.service_json.exists())
        client = self._client()
        self.assertFalse(client.wiring_status()["exists"])
        with mock.patch.object(client, "restart_service", return_value=(False, "not running")):
            res = client.wire_to_couchhop(client.settings.get("proxy_port"))
        self.assertTrue(res["ok"])
        self.assertFalse(res["restarted"])
        self.assertFalse(res["backup"])
        self.assertIn("restart failed", res["message"].lower())
        cfg = self.read_service()
        self.assertIn("env", cfg)
        self.assertTrue(client.wiring_status()["wired_to_couchhop"])

    def test_foreign_proxy_credentials_are_redacted(self) -> None:
        self.write_service(
            {
                "password": "service-secret",
                "env": {"HTTPS_PROXY": "http://alice:hunter2@proxy.example:8080", "HTTP_PROXY": "http://alice:hunter2@proxy.example:8080"},
            }
        )
        client = self._client()
        status = client.wiring_status()
        self.assertTrue(status["foreign_proxy"])
        self.assertFalse(status["wired_to_couchhop"])
        blob = json.dumps(status)
        self.assertNotIn("hunter2", blob)
        self.assertNotIn("alice", blob)
        self.assertIn("***@proxy.example", status["proxy_url"])
        self.assertFalse(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], 0)
        self.assertFalse(status["stale_couchhop"])

    def test_wiring_status_identifies_stale_loopback_proxy_port(self) -> None:
        self.write_service(
            {
                "env": {
                    "HTTPS_PROXY": "http://127.0.0.1:49999",
                    "HTTP_PROXY": "http://127.0.0.1:49999",
                }
            }
        )
        status = self._client().wiring_status()
        self.assertTrue(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], 49999)
        self.assertTrue(status["stale_couchhop"])
        self.assertTrue(status["foreign_proxy"])
        self.assertFalse(status["wired_to_couchhop"])

    def test_wiring_status_marks_active_couchhop_loopback_wiring(self) -> None:
        client = self._client()
        port = int(client.settings.get("proxy_port"))
        self.write_service({"env": {"HTTP_PROXY": f"http://127.0.0.1:{port}", "HTTPS_PROXY": f"http://127.0.0.1:{port}"}})
        status = client.wiring_status()
        self.assertTrue(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], port)
        self.assertTrue(status["wired_to_couchhop"])
        self.assertFalse(status["stale_couchhop"])
        self.assertFalse(status["foreign_proxy"])

        # Scheme-less localhost and IPv6 loopback addresses are recognized too.
        self.write_service({"env": {"HTTPS_PROXY": f"localhost:{port}"}})
        status = client.wiring_status()
        self.assertTrue(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], port)
        self.assertTrue(status["wired_to_couchhop"])
        self.assertFalse(status["stale_couchhop"])

        self.write_service({"env": {"HTTPS_PROXY": f"http://[::1]:{port}"}})
        status = client.wiring_status()
        self.assertTrue(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], port)
        self.assertFalse(status["wired_to_couchhop"])
        self.assertTrue(status["stale_couchhop"])

    def test_wiring_status_tolerates_malformed_proxy_urls(self) -> None:
        self.write_service({"env": {"HTTPS_PROXY": "http://[::1"}})
        status = self._client().wiring_status()
        self.assertTrue(status["foreign_proxy"])
        self.assertFalse(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], 0)
        self.assertFalse(status["stale_couchhop"])

        self.write_service({"env": {"HTTPS_PROXY": "http://127.0.0.1:notaport"}})
        status = self._client().wiring_status()
        self.assertFalse(status["loopback_proxy"])
        self.assertEqual(status["wired_port"], 0)
        self.assertEqual(status["error"], "")

    def test_restart_service_is_disabled_for_isolated_tests(self) -> None:
        client = self._client()
        with mock.patch.dict(os.environ, {"COUCHHOP_DISABLE_SERVICE_RESTART": "1"}, clear=False):
            ok, detail = client.restart_service()
        self.assertFalse(ok)
        self.assertEqual(detail, "OpenCode service restart is disabled.")

    def test_corrupt_service_json_is_reported_without_overwriting(self) -> None:
        self.service_json.parent.mkdir(parents=True, exist_ok=True)
        self.service_json.write_text("{ not valid json", encoding="utf-8")
        client = self._client()
        status = client.wiring_status()
        self.assertTrue(status["error"])
        self.assertFalse(status["wired_to_couchhop"])
        res = client.wire_to_couchhop(42828)
        self.assertFalse(res["ok"])
        self.assertEqual(self.service_json.read_text(encoding="utf-8"), "{ not valid json")

    def test_restore_backup_without_backups_fails(self) -> None:
        client = self._client()
        res = client.restore_backup()
        self.assertFalse(res["ok"])
        self.assertIn("No service.json backup", res["message"])

    def test_backup_rotation_keeps_twelve_newest(self) -> None:
        self.write_service({"password": "secret", "env": {}})
        client = self._client()
        for i in range(14):
            made = client._backup_service_json()
            self.assertIsNotNone(made)
            time.sleep(0.005)
        files = sorted((self.tmp / "couchhop-home" / "backups").glob("service-*.json"))
        self.assertEqual(len(files), 12)
        self.assertEqual(client.wiring_status()["backups"]["count"], 12)

    def test_proxy_env_sets_and_clears_keys(self) -> None:
        client = self._client()
        with mock.patch.dict(os.environ, {"ALL_PROXY": "socks5://bad:1", "all_proxy": "socks5://bad:1"}, clear=False):
            env = client.proxy_env(42828)
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            self.assertEqual(env[key], "http://127.0.0.1:42828")
        self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost,::1")
        self.assertEqual(env["no_proxy"], "127.0.0.1,localhost,::1")
        self.assertNotIn("ALL_PROXY", env)
        self.assertNotIn("all_proxy", env)


class DatabaseAndLogTests(TempEnvTestCase):
    def test_session_info_model_and_fork_lookup(self) -> None:
        con = create_opencode_db(self.db_path)
        self.addCleanup(con.close)
        add_session(con, "ses_parent1", "Parent chat", "C:/work", model_json("opencode", "model-a", "max"), time_created=1000)
        add_session(con, "ses_empty1", "No model column", "C:/work", "", time_created=2000)
        add_session(con, "ses_fork1", "Forked", "C:/work", model_json(), time_created=3000, fork_session_id="ses_parent1")
        add_session(con, "ses_arch1", "Archived", "C:/work", model_json(), time_created=4000, time_archived=5000)
        add_message(con, "ses_empty1", "assistant", {"model": {"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"}}, time_created=2500)

        client = self.make_app().opencode
        info = client.session_info("ses_parent1")
        self.assertEqual(info["title"], "Parent chat")
        self.assertEqual(info["model"], "opencode/model-a#max")
        self.assertEqual(client.session_info("ses_missing"), None)
        self.assertEqual(client.model_for_session("ses_parent1"), "opencode/model-a#max")
        self.assertEqual(client.model_for_session("ses_empty1"), "opencode/deepseek-v4.1-flash-free#max")
        self.assertEqual(client._fork_session_id("ses_parent1", 0), "ses_fork1")
        self.assertEqual(client._fork_session_id("ses_none", 0), "")
        self.assertTrue(client.session_info("ses_arch1")["time_archived"])

    def test_detect_model_from_cli_log_args(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = (
            'INFO cli starting args="[\\"--model\\",\\"opencode/deepseek-v4.1-flash-free#max\\",\\"hello\\"]" '
            "sessionID=ses_abc123\n"
        )
        self.log_path.write_text(line, encoding="utf-8")
        client = self.make_app().opencode
        self.assertEqual(client.detect_model_from_log(), "opencode/deepseek-v4.1-flash-free#max")
        # Cached result stays stable within the cache window.
        self.log_path.write_text("", encoding="utf-8")
        self.assertEqual(client.detect_model_from_log(), "opencode/deepseek-v4.1-flash-free#max")

    def test_detect_model_from_log_missing_or_garbage(self) -> None:
        self.log_path.write_text("INFO no model here\nINFO --model\\\":\\\"broken\n", encoding="utf-8")
        client = self.make_app().opencode
        self.assertEqual(client.detect_model_from_log(), "")


class ProbeAndResumeTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.con = create_opencode_db(self.db_path)
        self.addCleanup(self.con.close)
        self.app = self.make_app()
        self.client = self.app.opencode
        fake_cli = self.tmp / "fake-opencode.exe"
        fake_cli.write_bytes(b"fake")
        self.fake_cli = fake_cli
        self.client.cli_path = lambda: fake_cli  # type: ignore[method-assign]

    def _run_with_fake_cli(self, callback):
        """Patch subprocess.Popen; callback(args, kwargs) runs on launch."""
        captured = {"args": [], "kwargs": []}

        def fake_popen(args, **kwargs):
            captured["args"].append(list(args))
            captured["kwargs"].append(kwargs)
            callback(list(args), kwargs)
            return FakeProc(0)

        return captured, mock.patch.object(opencode_mod.subprocess, "Popen", side_effect=fake_popen)

    def test_probe_works_uses_fresh_archived_chat_and_cleans_up(self) -> None:
        created: list[str] = []
        counter = {"n": 0}

        def callback(args, kwargs):
            counter["n"] += 1
            sid = f"ses_probe{counter['n']:04d}"
            created.append(sid)
            add_session(self.con, sid, "CouchHop probe", str(self.tmp), model_json(), time_created=now_ms(), time_archived=now_ms())
            add_message(self.con, sid, "assistant", assistant_ok("OK"), time_created=now_ms())
            kwargs["stdout"].write(json.dumps({"sessionID": sid}).encode("utf-8"))
            kwargs["stdout"].flush()

        cleaned: list[str] = []
        self.client.cleanup_probe = lambda sid: cleaned.append(sid)  # type: ignore[method-assign]
        captured, patcher = self._run_with_fake_cli(callback)
        with patcher:
            first = self.client.probe_quota("opencode/demo#max", 42828, timeout=10.0)
            second = self.client.probe_quota("opencode/demo#max", 42828, timeout=10.0)
        self.assertEqual(first["verdict"], "works")
        self.assertEqual(second["verdict"], "works")
        self.assertEqual(len(set(created)), 2, "probe must create a new chat per call, never reuse one")
        self.assertEqual(cleaned, ["ses_probe0001", "ses_probe0002"])
        self.assertTrue(self.app._is_probe_id("ses_probe0001"))
        first_args = captured["args"][0]
        self.assertIn("run", first_args)
        self.assertIn("--archived", first_args)
        self.assertIn("--title", first_args)
        self.assertEqual(first_args[first_args.index("--title") + 1], "CouchHop probe")
        self.assertEqual(first_args[first_args.index("--model") + 1], "opencode/demo#max")
        self.assertEqual(first_args[-1], PROBE_MESSAGE)
        self.assertEqual(captured["kwargs"][0]["env"]["HTTPS_PROXY"], "http://127.0.0.1:42828")

    def test_probe_spent_uses_retry_after_ms(self) -> None:
        created_ms = now_ms()

        def callback(args, kwargs):
            sid = "ses_probespent1"
            add_session(self.con, sid, "CouchHop probe", str(self.tmp), model_json(), time_created=created_ms, time_archived=created_ms)
            add_message(self.con, sid, "assistant", free_limit_error(120000), time_created=created_ms + 50)
            kwargs["stdout"].write(json.dumps({"sessionID": sid}).encode("utf-8"))
            kwargs["stdout"].flush()

        self.client.cleanup_probe = lambda sid: None  # type: ignore[method-assign]
        _, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.probe_quota("opencode/demo#max", 42828, timeout=10.0)
        self.assertEqual(res["verdict"], "spent")
        self.assertEqual(res["retry_after_ms"], 120000)
        self.assertAlmostEqual(res["back_at"], (created_ms + 50 + 120000) / 1000.0, delta=0.25)

    def test_resume_delivers_continue_and_verifies_user_row(self) -> None:
        add_session(self.con, "ses_old00001", "Old chat", str(self.tmp), model_json(), time_created=now_ms() - 10000)

        def callback(args, kwargs):
            add_message(self.con, "ses_old00001", "user", {"text": "continue"}, time_created=now_ms())
            add_message(self.con, "ses_old00001", "assistant", assistant_ok("continued"), time_created=now_ms())

        captured, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.resume_session("ses_old00001", "opencode/demo#max", 42828, fork=False, timeout=15.0)
        self.assertTrue(res["ok"])
        self.assertFalse(res["forked"])
        self.assertEqual(res["session_id"], "ses_old00001")
        args = captured["args"][0]
        self.assertIn("--session", args)
        self.assertEqual(args[args.index("--session") + 1], "ses_old00001")
        self.assertNotIn("--fork", args)
        self.assertEqual(args[-1], "continue")

    def test_fork_resume_detects_new_session(self) -> None:
        add_session(self.con, "ses_old00002", "Old chat", str(self.tmp), model_json(), time_created=now_ms() - 10000)

        def callback(args, kwargs):
            self.assertIn("--fork", args)
            add_session(self.con, "ses_newfork2", "Old chat", str(self.tmp), model_json(), time_created=now_ms(), fork_session_id="ses_old00002")
            add_message(self.con, "ses_newfork2", "user", {"text": "continue"}, time_created=now_ms())
            add_message(self.con, "ses_newfork2", "assistant", assistant_ok("continued"), time_created=now_ms())
            kwargs["stdout"].write(json.dumps({"sessionID": "ses_newfork2"}).encode("utf-8"))
            kwargs["stdout"].flush()

        _, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.resume_session("ses_old00002", "opencode/demo#max", 42828, fork=True, timeout=15.0)
        self.assertTrue(res["ok"])
        self.assertTrue(res["forked"])
        self.assertEqual(res["session_id"], "ses_newfork2")

    def test_resume_free_limit_is_reported(self) -> None:
        add_session(self.con, "ses_old00003", "Blocked chat", str(self.tmp), model_json(), time_created=now_ms() - 10000)
        created_ms = now_ms()

        def callback(args, kwargs):
            add_message(self.con, "ses_old00003", "user", {"text": "continue"}, time_created=created_ms)
            add_message(self.con, "ses_old00003", "assistant", free_limit_error(600000), time_created=created_ms + 10)

        _, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.resume_session("ses_old00003", "opencode/demo#max", 42828, fork=False, timeout=15.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "free-limit")
        self.assertFalse(res["forked"])
        self.assertEqual(res["retry_after_ms"], 600000)
        self.assertAlmostEqual(res["back_at"], (created_ms + 10 + 600000) / 1000.0, delta=0.25)

    def test_resume_leaves_live_cli_running_after_delivery(self) -> None:
        add_session(self.con, "ses_old00004", "Old chat", str(self.tmp), model_json(), time_created=now_ms() - 10000)
        procs: list[FakeProc] = []

        def fake_popen(args, **kwargs):
            proc = FakeProc(code=None)
            procs.append(proc)
            add_message(self.con, "ses_old00004", "user", {"text": "continue"}, time_created=now_ms())
            add_message(self.con, "ses_old00004", "assistant", assistant_ok("continued"), time_created=now_ms())
            return proc

        with mock.patch.object(opencode_mod.subprocess, "Popen", side_effect=fake_popen):
            res = self.client.resume_session("ses_old00004", "opencode/demo#max", 42828, fork=False, timeout=15.0)
        self.assertTrue(res["ok"])
        self.assertEqual(len(procs), 1)
        self.assertFalse(procs[0].terminated, "a still-running CLI must be allowed to finish generating")

    def test_resume_kills_live_cli_when_free_limit_is_reported(self) -> None:
        add_session(self.con, "ses_old00005", "Blocked chat", str(self.tmp), model_json(), time_created=now_ms() - 10000)
        procs: list[FakeProc] = []

        def fake_popen(args, **kwargs):
            proc = FakeProc(code=None)
            procs.append(proc)
            add_message(self.con, "ses_old00005", "user", {"text": "continue"}, time_created=now_ms())
            add_message(self.con, "ses_old00005", "assistant", free_limit_error(600000), time_created=now_ms())
            return proc

        with mock.patch.object(opencode_mod.subprocess, "Popen", side_effect=fake_popen):
            res = self.client.resume_session("ses_old00005", "opencode/demo#max", 42828, fork=False, timeout=15.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "free-limit")
        self.assertEqual(len(procs), 1)
        self.assertTrue(procs[0].terminated, "a free-limit run must be stopped")


class ContinuationTests(TempEnvTestCase):
    PENDING = "okay lets try and implement the same thing but with LEAGUES and add separate sections for leagues"

    def setUp(self) -> None:
        super().setUp()
        self.con = create_opencode_db(self.db_path)
        self.addCleanup(self.con.close)
        self.app = self.make_app()
        self.client = self.app.opencode
        fake_cli = self.tmp / "fake-opencode.exe"
        fake_cli.write_bytes(b"fake")
        self.client.cli_path = lambda: fake_cli  # type: ignore[method-assign]

    def _seed_blocked_chat(self, sid: str = "ses_ctx00001", title: str = "ps99 clan tracker") -> None:
        add_session(self.con, sid, title, str(self.tmp), model_json(), time_created=now_ms() - 100000)
        base = now_ms() - 90000
        add_message(self.con, sid, "user", {"text": "pre-compaction request"}, seq=10, time_created=base)
        add_message(self.con, sid, "assistant", assistant_ok("pre-compaction answer"), seq=11, time_created=base + 1)
        add_message(self.con, sid, "compaction", {"status": "completed", "summary": "SUMMARY: built the clan tracker; next up leagues"}, seq=20, time_created=base + 2)
        add_message(self.con, sid, "compaction", {"status": "failed", "summary": "FAILED older attempt"}, seq=25, time_created=base + 3)
        add_message(self.con, sid, "compaction", {"status": "failed", "summary": "FAILED newest attempt"}, seq=30, time_created=base + 4)
        add_message(self.con, sid, "user", {"text": "continue"}, seq=31, time_created=base + 5)
        add_message(self.con, sid, "assistant", free_limit_error(3600000), seq=32, time_created=base + 6)
        add_message(self.con, sid, "user", {"text": self.PENDING}, seq=33, time_created=base + 7)
        add_message(self.con, sid, "assistant", free_limit_error(3600000), seq=34, time_created=base + 8)
        add_message(self.con, sid, "user", {"text": "continue"}, seq=35, time_created=base + 9)
        add_message(self.con, sid, "assistant", free_limit_error(3600000), seq=36, time_created=base + 10)

    def _run_with_fake_cli(self, callback):
        captured = {"args": [], "kwargs": []}

        def fake_popen(args, **kwargs):
            captured["args"].append(list(args))
            captured["kwargs"].append(kwargs)
            callback(list(args), kwargs)
            return FakeProc(0)

        return captured, mock.patch.object(opencode_mod.subprocess, "Popen", side_effect=fake_popen)

    def test_continuation_title_cleans_old_suffixes_and_truncates(self) -> None:
        self.assertEqual(continuation_title("ps99 clan tracker"), "ps99 clan tracker · continued")
        self.assertEqual(continuation_title("ps99 clan tracker (fork #2)"), "ps99 clan tracker · continued")
        self.assertEqual(continuation_title("ps99 clan tracker · continued (fork #1)"), "ps99 clan tracker · continued")
        self.assertEqual(continuation_title(""), "OpenCode chat · continued")
        long_title = continuation_title("x" * 200)
        self.assertLessEqual(len(long_title), 90)
        self.assertTrue(long_title.endswith(" · continued"))

    def test_build_continuation_context_uses_latest_completed_compaction_and_pending_request(self) -> None:
        self._seed_blocked_chat()
        ctx = self.client.build_continuation_context("ses_ctx00001")
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["title"], "ps99 clan tracker")
        self.assertEqual(ctx["directory"], str(self.tmp))
        self.assertTrue(ctx["used_compaction"])
        self.assertEqual(ctx["compaction_seq"], 20)
        self.assertEqual(ctx["summary"], "SUMMARY: built the clan tracker; next up leagues")
        self.assertEqual(ctx["summary_chars"], len("SUMMARY: built the clan tracker; next up leagues"))
        self.assertFalse(ctx["summary_truncated"])
        self.assertEqual(ctx["latest_request"], self.PENDING)
        self.assertEqual(ctx["latest_request_chars"], len(self.PENDING))
        self.assertIn("LEAGUES", ctx["latest_request_excerpt"])
        self.assertEqual(ctx["message_count"], 1)
        self.assertEqual(ctx["messages"], [{"role": "user", "text": self.PENDING}])
        self.assertEqual(ctx["prompt_chars"], len(ctx["prompt"]))
        prompt = ctx["prompt"]
        self.assertIn("SUMMARY: built the clan tracker", prompt)
        self.assertIn(self.PENDING, prompt)
        self.assertIn("ps99 clan tracker", prompt)
        self.assertIn("Do not use tools", prompt)
        self.assertNotIn("pre-compaction request", prompt)
        self.assertNotIn("FAILED newest attempt", prompt)

    def test_build_continuation_context_falls_back_without_compaction(self) -> None:
        add_session(self.con, "ses_ctx00002", "Fresh chat", str(self.tmp), model_json(), time_created=now_ms() - 5000)
        add_message(self.con, "ses_ctx00002", "user", {"text": "please build the clan tracker"}, seq=1)
        add_message(self.con, "ses_ctx00002", "assistant", assistant_ok("Built the clan tracker."), seq=2)
        add_message(self.con, "ses_ctx00002", "user", {"text": "continue"}, seq=3)
        add_message(self.con, "ses_ctx00002", "assistant", free_limit_error(1000), seq=4)

        ctx = self.client.build_continuation_context("ses_ctx00002")
        self.assertIsNotNone(ctx)
        self.assertFalse(ctx["used_compaction"])
        self.assertEqual(ctx["compaction_seq"], 0)
        self.assertEqual(ctx["summary"], "")
        self.assertEqual(ctx["latest_request"], "please build the clan tracker")
        self.assertEqual(ctx["message_count"], 2)
        self.assertEqual([m["role"] for m in ctx["messages"]], ["user", "assistant"])
        self.assertIn("Built the clan tracker.", ctx["prompt"])
        self.assertIn("(no compaction summary available)", ctx["prompt"])
        self.assertIsNone(self.client.build_continuation_context("ses_missing"))

    def test_handoff_creates_fresh_top_level_chat_with_compact_prompt(self) -> None:
        self._seed_blocked_chat(title="ps99 clan tracker (fork #2)")
        created: list[str] = []

        def callback(args, kwargs):
            sid = "ses_freshok01"
            created.append(sid)
            add_session(self.con, sid, "ps99 clan tracker · continued", str(self.tmp), model_json(), time_created=now_ms())
            add_message(self.con, sid, "user", {"text": args[-1]}, time_created=now_ms())
            add_message(self.con, sid, "assistant", assistant_ok("Context received. ps99 clan tracker. Ready."), time_created=now_ms())
            kwargs["stdout"].write(json.dumps({"sessionID": sid}).encode("utf-8"))
            kwargs["stdout"].flush()

        cleaned: list[str] = []
        self.client.cleanup_probe = lambda sid: cleaned.append(sid)  # type: ignore[method-assign]
        captured, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.handoff_session("ses_ctx00001", "opencode/demo#max", 42828, timeout=10.0)

        self.assertTrue(res["ok"])
        self.assertEqual(res["reason"], "ok")
        self.assertTrue(res["handoff"])
        self.assertEqual(res["session_id"], "ses_freshok01")
        self.assertEqual(res["old_session_id"], "ses_ctx00001")
        self.assertEqual(res["title"], "ps99 clan tracker · continued")
        self.assertEqual(res["context"]["latest_request_excerpt"], self.PENDING[:220] if len(self.PENDING) <= 220 else self.PENDING[:219] + "…")
        self.assertTrue(res["context"]["used_compaction"])
        self.assertGreater(res["context"]["prompt_chars"], 0)
        self.assertEqual(cleaned, [], "a successful continuation chat must never be deleted")
        self.assertFalse(self.app._is_transient_session("ses_freshok01"))
        self.assertFalse(self.app.is_ignored_session("ses_freshok01"))

        args = captured["args"][0]
        self.assertEqual(args[1], "run")
        self.assertIn("--format", args)
        self.assertIn("--title", args)
        self.assertEqual(args[args.index("--title") + 1], "ps99 clan tracker · continued")
        self.assertEqual(args[args.index("--model") + 1], "opencode/demo#max")
        self.assertNotIn("--fork", args)
        self.assertNotIn("--session", args)
        self.assertNotIn("--archived", args)
        prompt = args[-1]
        self.assertIn("SUMMARY: built the clan tracker", prompt)
        self.assertIn(self.PENDING, prompt)
        self.assertEqual(captured["kwargs"][0]["env"]["HTTPS_PROXY"], "http://127.0.0.1:42828")
        self.assertEqual(captured["kwargs"][0]["cwd"], str(self.tmp))

    def test_handoff_free_limit_reports_and_cleans_up_target(self) -> None:
        self._seed_blocked_chat()
        created_ms = now_ms()

        def callback(args, kwargs):
            sid = "ses_freshlim1"
            add_session(self.con, sid, "ps99 clan tracker · continued", str(self.tmp), model_json(), time_created=created_ms)
            add_message(self.con, sid, "user", {"text": args[-1]}, time_created=created_ms)
            add_message(self.con, sid, "assistant", free_limit_error(600000), time_created=created_ms + 50)
            kwargs["stdout"].write(json.dumps({"sessionID": sid}).encode("utf-8"))
            kwargs["stdout"].flush()

        cleaned: list[str] = []
        self.client.cleanup_probe = lambda sid: cleaned.append(sid)  # type: ignore[method-assign]
        _, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.handoff_session("ses_ctx00001", "opencode/demo#max", 42828, timeout=10.0)

        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "free-limit")
        self.assertEqual(res["session_id"], "ses_freshlim1")
        self.assertEqual(res["title"], "ps99 clan tracker · continued")
        self.assertAlmostEqual(res["back_at"], (created_ms + 50 + 600000) / 1000.0, delta=0.25)
        self.assertEqual(cleaned, ["ses_freshlim1"])
        self.assertTrue(self.app._is_transient_session("ses_freshlim1"))
        self.assertTrue(self.app.is_ignored_session("ses_freshlim1"))

    def test_handoff_model_error_cleans_up_target_and_returns_error(self) -> None:
        self._seed_blocked_chat()
        created_ms = now_ms()

        def callback(args, kwargs):
            sid = "ses_freshbad1"
            add_session(self.con, sid, "ps99 clan tracker · continued", str(self.tmp), model_json(), time_created=created_ms)
            add_message(self.con, sid, "user", {"text": args[-1]}, time_created=created_ms)
            add_message(self.con, sid, "assistant", {"error": {"type": "provider.error", "message": "model exploded"}}, time_created=created_ms + 10)
            kwargs["stdout"].write(json.dumps({"sessionID": sid}).encode("utf-8"))
            kwargs["stdout"].flush()

        cleaned: list[str] = []
        self.client.cleanup_probe = lambda sid: cleaned.append(sid)  # type: ignore[method-assign]
        _, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.handoff_session("ses_ctx00001", "opencode/demo#max", 42828, timeout=10.0)

        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "error")
        self.assertIn("model exploded", res["note"])
        self.assertEqual(res["session_id"], "ses_freshbad1")
        self.assertEqual(res["title"], "ps99 clan tracker · continued")
        self.assertTrue(res["context"]["used_compaction"])
        self.assertEqual(cleaned, ["ses_freshbad1"])
        self.assertTrue(self.app._is_transient_session("ses_freshbad1"))

    def test_handoff_without_readable_context_fails_before_launching_cli(self) -> None:
        launched: list[list[str]] = []
        with mock.patch.object(opencode_mod.subprocess, "Popen", side_effect=lambda *a, **k: launched.append(list(a))):
            res = self.client.handoff_session("ses_missing", "opencode/demo#max", 42828, timeout=5.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "error")
        self.assertIn("context", res["note"].lower())
        self.assertEqual(launched, [])

    def test_handoff_ignores_stdout_session_id_equal_to_old_session(self) -> None:
        self._seed_blocked_chat()
        created_ms = now_ms()

        def callback(args, kwargs):
            # stdout must never make the old chat look like the new target.
            kwargs["stdout"].write(json.dumps({"sessionID": "ses_ctx00001"}).encode("utf-8"))
            kwargs["stdout"].flush()
            sid = "ses_freshdb01"
            add_session(self.con, sid, "ps99 clan tracker · continued", str(self.tmp), model_json(), time_created=created_ms + 5)
            add_message(self.con, sid, "user", {"text": args[-1]}, time_created=created_ms + 6)
            add_message(self.con, sid, "assistant", assistant_ok("Context received."), time_created=created_ms + 7)

        self.client.cleanup_probe = lambda sid: None  # type: ignore[method-assign]
        _, patcher = self._run_with_fake_cli(callback)
        with patcher:
            res = self.client.handoff_session("ses_ctx00001", "opencode/demo#max", 42828, timeout=10.0)

        self.assertTrue(res["ok"])
        self.assertEqual(res["session_id"], "ses_freshdb01")
        self.assertFalse(self.app._is_transient_session("ses_freshdb01"))


if __name__ == "__main__":
    unittest.main()
