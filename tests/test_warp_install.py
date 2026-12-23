"""Tests for Cloudflare WARP download/install and app auto-install wiring."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from couchhop import warp_install
from tests.support import TempEnvTestCase


class _FakeResponse:
    def __init__(self, chunks=(), *, status=200, headers=None):
        self._chunks = list(chunks)
        self.status = status
        self.headers = dict(headers or {})

    def read(self, size=-1):
        return self._chunks.pop(0) if self._chunks else b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _SlowProc:
    def __init__(self) -> None:
        self.killed = False

    def wait(self, timeout=None):
        raise warp_install.subprocess.TimeoutExpired("msiexec", timeout)

    def kill(self) -> None:
        self.killed = True


class DownloadMsiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="couchhop-warp-dl-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.target = self.tmp / "cache" / "Cloudflare_WARP_Setup.msi"
        self.part = self.target.with_name(self.target.name + ".part")

    def test_streams_to_target_with_progress_and_removes_part(self) -> None:
        seen: list[int] = []
        chunks = [b"a" * 700, b"b" * 700]
        response = _FakeResponse(chunks, headers={"Content-Length": "1400"})
        with mock.patch.object(warp_install.urllib.request, "urlopen", return_value=response) as opened:
            ok, detail = warp_install.download_msi(self.target, progress=seen.append)
        self.assertTrue(ok)
        self.assertIn("1400", detail)
        self.assertEqual(self.target.read_bytes(), b"a" * 700 + b"b" * 700)
        self.assertFalse(self.part.exists())
        self.assertEqual(seen, [700, 1400])
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, warp_install.WARP_MSI_URL)
        self.assertIn("CouchHop-WARP-Installer", request.get_header("User-agent"))

    def test_rejects_declared_oversize_without_writing(self) -> None:
        response = _FakeResponse([b"a" * 1024], headers={"Content-Length": str(warp_install.MAX_MSI_BYTES + 1)})
        with mock.patch.object(warp_install.urllib.request, "urlopen", return_value=response):
            ok, detail = warp_install.download_msi(self.target)
        self.assertFalse(ok)
        self.assertIn("larger than", detail)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.part.exists())

    def test_rejects_stream_that_exceeds_cap_and_cleans_part(self) -> None:
        response = _FakeResponse([b"x" * 1024, b"y" * 1024, b"z" * 1024])
        with mock.patch.object(warp_install.urllib.request, "urlopen", return_value=response):
            ok, detail = warp_install.download_msi(self.target, max_bytes=2048)
        self.assertFalse(ok)
        self.assertIn("exceeded", detail)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.part.exists())

    def test_rejects_non_200_and_empty_downloads(self) -> None:
        with mock.patch.object(
            warp_install.urllib.request, "urlopen", return_value=_FakeResponse([b"x" * 1024], status=404)
        ):
            ok, detail = warp_install.download_msi(self.target)
        self.assertFalse(ok)
        self.assertIn("HTTP 404", detail)
        self.assertFalse(self.target.exists())

        with mock.patch.object(warp_install.urllib.request, "urlopen", return_value=_FakeResponse([b"tiny"])):
            ok, detail = warp_install.download_msi(self.target)
        self.assertFalse(ok)
        self.assertIn("empty", detail)
        self.assertFalse(self.target.exists())

    def test_cleans_part_when_request_raises_or_deadline_passes(self) -> None:
        with mock.patch.object(warp_install.urllib.request, "urlopen", side_effect=OSError("offline")):
            ok, detail = warp_install.download_msi(self.target)
        self.assertFalse(ok)
        self.assertIn("offline", detail)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.part.exists())

        response = _FakeResponse([b"x" * 1024, b"y" * 1024])
        with mock.patch.object(warp_install.urllib.request, "urlopen", return_value=response):
            ok, detail = warp_install.download_msi(self.target, deadline=-1.0)
        self.assertFalse(ok)
        self.assertIn("exceeded", detail)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.part.exists())

    def test_progress_callback_errors_do_not_abort_download(self) -> None:
        def boom(_total: int) -> None:
            raise RuntimeError("ui went away")

        with mock.patch.object(
            warp_install.urllib.request, "urlopen", return_value=_FakeResponse([b"a" * 1024, b"b" * 512])
        ):
            ok, _detail = warp_install.download_msi(self.target, progress=boom)
        self.assertTrue(ok)
        self.assertEqual(self.target.stat().st_size, 1536)


class VerifyMsiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="couchhop-warp-verify-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.msi = self.tmp / "setup.msi"
        self.msi.write_bytes(b"M" * 2048)

    def test_requires_windows_and_existing_nonempty_file(self) -> None:
        with mock.patch.object(warp_install, "_is_windows", return_value=False):
            ok, detail = warp_install.verify_msi(self.msi)
        self.assertFalse(ok)
        self.assertIn("Windows", detail)
        ok, detail = warp_install.verify_msi(self.tmp / "missing.msi")
        self.assertFalse(ok)
        self.assertIn("missing or empty", detail)
        tiny = self.tmp / "tiny.msi"
        tiny.write_bytes(b"x")
        with mock.patch.object(warp_install, "_is_windows", return_value=True):
            ok, detail = warp_install.verify_msi(tiny)
        self.assertFalse(ok)
        self.assertIn("missing or empty", detail)

    def test_rejects_untrusted_signature_before_checking_signer(self) -> None:
        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_win_verify_trust", return_value=0x800B0100
        ), mock.patch.object(warp_install, "_win_signer_name") as signer:
            ok, detail = warp_install.verify_msi(self.msi)
        self.assertFalse(ok)
        self.assertIn("0x800B0100", detail)
        signer.assert_not_called()

    def test_rejects_trusted_file_from_other_publisher(self) -> None:
        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_win_verify_trust", return_value=0
        ), mock.patch.object(warp_install, "_win_signer_name", return_value="Evil Corp"):
            ok, detail = warp_install.verify_msi(self.msi)
        self.assertFalse(ok)
        self.assertIn(warp_install.WARP_PUBLISHER, detail)

    def test_accepts_trusted_cloudflare_signer(self) -> None:
        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_win_verify_trust", return_value=0
        ), mock.patch.object(warp_install, "_win_signer_name", return_value=" Cloudflare, Inc. "):
            ok, detail = warp_install.verify_msi(self.msi)
        self.assertTrue(ok)
        self.assertIn("Cloudflare signature verified", detail)


class RunMsiInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="couchhop-warp-run-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.msi = self.tmp / "setup.msi"
        self.msi.write_bytes(b"M" * 2048)

    def test_non_windows_and_missing_file(self) -> None:
        with mock.patch.object(warp_install, "_is_windows", return_value=False):
            ok, detail = warp_install.run_msi_install(self.msi)
        self.assertFalse(ok)
        self.assertIn("only supported on Windows", detail)
        with mock.patch.object(warp_install, "_is_windows", return_value=True):
            ok, detail = warp_install.run_msi_install(self.tmp / "absent.msi")
        self.assertFalse(ok)
        self.assertIn("installer file is missing", detail)

    def test_admin_success_codes_and_failure_messages(self) -> None:
        for code in (0, 3010, 1641):
            with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
                warp_install, "_is_admin", return_value=True
            ), mock.patch.object(
                warp_install, "_run_msiexec_direct", return_value=(code, "")
            ) as direct, mock.patch.object(warp_install, "_run_msiexec_elevated") as elevated:
                ok, detail = warp_install.run_msi_install(self.msi, timeout=5.0)
            self.assertTrue(ok, detail)
            direct.assert_called_once_with(self.msi, 5.0)
            elevated.assert_not_called()

        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_is_admin", return_value=True
        ), mock.patch.object(warp_install, "_run_msiexec_direct", return_value=(1603, "")):
            ok, detail = warp_install.run_msi_install(self.msi)
        self.assertFalse(ok)
        self.assertIn("fatal error 1603", detail)

        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_is_admin", return_value=True
        ), mock.patch.object(warp_install, "_run_msiexec_direct", return_value=(42, "")):
            ok, detail = warp_install.run_msi_install(self.msi)
        self.assertFalse(ok)
        self.assertIn("exit code 42", detail)

    def test_non_admin_uses_elevation_and_handles_cancel_or_success(self) -> None:
        cancelled = (None, "The elevated WARP installer was cancelled or timed out.")
        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_is_admin", return_value=False
        ), mock.patch.object(warp_install, "_run_msiexec_direct") as direct, mock.patch.object(
            warp_install, "_run_msiexec_elevated", return_value=cancelled
        ):
            ok, detail = warp_install.run_msi_install(self.msi)
        self.assertFalse(ok)
        self.assertIn("cancelled or timed out", detail)
        direct.assert_not_called()

        with mock.patch.object(warp_install, "_is_windows", return_value=True), mock.patch.object(
            warp_install, "_is_admin", return_value=False
        ), mock.patch.object(warp_install, "_run_msiexec_elevated", return_value=(0, "")) as elevated:
            ok, detail = warp_install.run_msi_install(self.msi, timeout=7.0)
        self.assertTrue(ok)
        elevated.assert_called_once_with(self.msi, 7.0)

    def test_direct_runner_builds_silent_command_and_reports_launch_error(self) -> None:
        with mock.patch.object(warp_install.subprocess, "Popen", side_effect=OSError("no msiexec")) as popen:
            code, detail = warp_install._run_msiexec_direct(self.msi, 1.0)
        self.assertIsNone(code)
        self.assertIn("no msiexec", detail)
        self.assertEqual(
            popen.call_args.args[0],
            ["msiexec.exe", "/i", str(self.msi), "/qn", "/norestart", "REBOOT=ReallySuppress"],
        )

    def test_direct_runner_times_out_and_kills_process(self) -> None:
        proc = _SlowProc()
        with mock.patch.object(warp_install.subprocess, "Popen", return_value=proc):
            code, detail = warp_install._run_msiexec_direct(self.msi, 0.01)
        self.assertIsNone(code)
        self.assertTrue(proc.killed)
        self.assertIn("timed out", detail)


class InstallWarpTests(TempEnvTestCase):
    def _msi(self) -> Path:
        msi = self.paths.warp_cache_dir() / warp_install.MSI_FILENAME
        msi.parent.mkdir(parents=True, exist_ok=True)
        msi.write_bytes(b"M" * 2048)
        return msi

    def test_already_installed_skips_download(self) -> None:
        self.paths.warp_cli = lambda: Path("warp-cli.exe")  # type: ignore[method-assign]
        with mock.patch.object(warp_install, "download_msi") as download, mock.patch.object(
            warp_install, "run_msi_install"
        ) as run:
            ok, detail = warp_install.install_warp(self.paths)
        self.assertTrue(ok)
        self.assertIn("already installed", detail)
        download.assert_not_called()
        run.assert_not_called()

    def test_busy_lock_returns_without_work(self) -> None:
        self.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        self.assertTrue(warp_install._LOCK.acquire(blocking=False))
        try:
            with mock.patch.object(warp_install, "download_msi") as download:
                ok, detail = warp_install.install_warp(self.paths)
        finally:
            warp_install._LOCK.release()
        self.assertFalse(ok)
        self.assertIn("already running", detail)
        download.assert_not_called()

    def test_non_windows_returns_unsupported(self) -> None:
        self.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        with mock.patch.object(warp_install, "_is_windows", return_value=False):
            ok, detail = warp_install.install_warp(self.paths)
        self.assertFalse(ok)
        self.assertIn("only supported on Windows", detail)

    def test_reuses_verified_cached_msi_and_removes_it_after_install(self) -> None:
        msi = self._msi()
        calls = iter([None, Path("C:/warp-cli.exe")])
        self.paths.warp_cli = lambda: next(calls)  # type: ignore[method-assign]
        with mock.patch.object(warp_install, "verify_msi", return_value=(True, "verified")) as verify, mock.patch.object(
            warp_install, "download_msi"
        ) as download, mock.patch.object(warp_install, "run_msi_install", return_value=(True, "done")) as run:
            ok, detail = warp_install.install_warp(self.paths)
        self.assertTrue(ok)
        self.assertIn("installed", detail)
        verify.assert_called_once_with(msi)
        download.assert_not_called()
        run.assert_called_once_with(msi)
        self.assertFalse(msi.exists())

    def test_invalid_cache_is_replaced_by_fresh_download(self) -> None:
        msi = self._msi()
        self.paths.warp_cli = lambda: next(calls)  # type: ignore[method-assign]

        def fake_download(dest, **kwargs):
            target = Path(dest)
            self.assertEqual(target, msi)
            self.assertFalse(target.exists(), "invalid cached MSI should be removed before download")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"N" * 2048)
            return True, "downloaded"

        calls = iter([None, Path("C:/warp-cli.exe")])
        verifies = iter([(False, "bad signature"), (True, "verified")])
        with mock.patch.object(warp_install, "verify_msi", side_effect=lambda _p: next(verifies)) as verify, mock.patch.object(
            warp_install, "download_msi", side_effect=fake_download
        ) as download, mock.patch.object(warp_install, "run_msi_install", return_value=(True, "done")):
            ok, detail = warp_install.install_warp(self.paths)
        self.assertTrue(ok)
        self.assertEqual(verify.call_count, 2)
        download.assert_called_once()
        self.assertFalse(msi.exists())

    def test_download_failure_aborts_before_install(self) -> None:
        self.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        with mock.patch.object(warp_install, "download_msi", return_value=(False, "offline")), mock.patch.object(
            warp_install, "run_msi_install"
        ) as run, mock.patch.object(warp_install, "verify_msi") as verify:
            ok, detail = warp_install.install_warp(self.paths)
        self.assertFalse(ok)
        self.assertEqual(detail, "offline")
        verify.assert_not_called()
        run.assert_not_called()

    def test_signature_failure_deletes_downloaded_msi(self) -> None:
        self.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        msi = self.paths.warp_cache_dir() / warp_install.MSI_FILENAME

        def fake_download(dest, **kwargs):
            target = Path(dest)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x" * 2048)
            return True, "downloaded"

        with mock.patch.object(warp_install, "download_msi", side_effect=fake_download), mock.patch.object(
            warp_install, "verify_msi", return_value=(False, "signer is not Cloudflare, Inc.")
        ), mock.patch.object(warp_install, "run_msi_install") as run:
            ok, detail = warp_install.install_warp(self.paths)
        self.assertFalse(ok)
        self.assertIn(warp_install.WARP_PUBLISHER, detail)
        run.assert_not_called()
        self.assertFalse(msi.exists())

    def test_installer_failure_keeps_verified_cache(self) -> None:
        msi = self._msi()
        self.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        with mock.patch.object(warp_install, "verify_msi", return_value=(True, "ok")), mock.patch.object(
            warp_install, "run_msi_install", return_value=(False, "The Cloudflare WARP installer failed (fatal error 1603).")
        ):
            ok, detail = warp_install.install_warp(self.paths)
        self.assertFalse(ok)
        self.assertIn("1603", detail)
        self.assertTrue(msi.exists())

    def test_missing_warp_cli_after_install_fails(self) -> None:
        msi = self._msi()
        self.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        with mock.patch.object(warp_install, "verify_msi", return_value=(True, "ok")), mock.patch.object(
            warp_install, "run_msi_install", return_value=(True, "done")
        ), mock.patch.object(warp_install, "INSTALL_VERIFY_SECONDS", 0.0), mock.patch.object(warp_install.time, "sleep"):
            ok, detail = warp_install.install_warp(self.paths)
        self.assertFalse(ok)
        self.assertIn("warp-cli.exe was not found", detail)
        self.assertTrue(msi.exists())


class InstallStateTests(TempEnvTestCase):
    def test_note_attempt_persists_truncated_state_and_enforces_cooldown(self) -> None:
        self.assertTrue(warp_install.auto_install_due(self.paths))
        state = warp_install.note_attempt(self.paths, False, "x" * 400, manual=True, now=1000.0)
        self.assertEqual(len(state["message"]), 300)
        self.assertTrue(state["manual"])
        self.assertFalse(state["ok"])
        self.assertEqual(state["installed_at"] if "installed_at" in state else None, None)
        self.assertFalse(warp_install.auto_install_due(self.paths, now=1000.0 + warp_install.RETRY_SECONDS - 1))
        self.assertTrue(warp_install.auto_install_due(self.paths, now=1000.0 + warp_install.RETRY_SECONDS))
        saved = json.loads(self.paths.warp_install_state_file().read_text(encoding="utf-8"))
        self.assertEqual(saved["attempted_at"], 1000.0)
        self.assertTrue(saved["manual"])

    def test_success_clears_cooldown_and_corrupt_state_is_tolerated(self) -> None:
        warp_install.note_attempt(self.paths, False, "failed", now=1000.0)
        state = warp_install.note_attempt(self.paths, True, "ok", now=1100.0)
        self.assertEqual(state["installed_at"], 1100.0)
        self.assertTrue(warp_install.auto_install_due(self.paths, now=1101.0))
        self.paths.warp_install_state_file().write_text("{bad json", encoding="utf-8")
        self.assertEqual(warp_install.load_state(self.paths), {})
        self.assertTrue(warp_install.auto_install_due(self.paths, now=1101.0))

    def test_non_dict_state_is_ignored(self) -> None:
        state_file = self.paths.warp_install_state_file()
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text('["x"]', encoding="utf-8")
        self.assertEqual(warp_install.load_state(self.paths), {})
        self.assertTrue(warp_install.auto_install_due(self.paths))


class WarpAutoInstallAppTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app()
        self.app.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        env = mock.patch.dict(os.environ, {"COUCHHOP_SKIP_WARP_INSTALL": "0"})
        env.start()
        self.addCleanup(env.stop)

    def test_auto_install_skipped_when_env_disables_or_lane_is_not_warp(self) -> None:
        with mock.patch.dict(os.environ, {"COUCHHOP_SKIP_WARP_INSTALL": "1"}):
            res = self.app.auto_install_warp()
        self.assertTrue(res["skipped"])
        self.assertIn("not enabled", res["message"])
        with mock.patch.object(self.app, "install_warp") as install:
            self.app.settings.update({"lane": "direct"})
            res = self.app.auto_install_warp()
        self.assertTrue(res["skipped"])
        install.assert_not_called()

    def test_auto_install_skipped_when_warp_already_installed(self) -> None:
        self.app.paths.warp_cli = lambda: Path("warp-cli.exe")  # type: ignore[method-assign]
        with mock.patch.object(self.app, "install_warp") as install:
            res = self.app.auto_install_warp()
        self.assertTrue(res["skipped"])
        self.assertIn("already installed", res["message"])
        install.assert_not_called()

    def test_auto_install_skipped_during_failed_attempt_cooldown(self) -> None:
        warp_install.note_attempt(self.app.paths, False, "offline")
        with mock.patch.object(self.app, "install_warp") as install:
            res = self.app.auto_install_warp()
        self.assertTrue(res["skipped"])
        self.assertIn("failed recently", res["message"])
        install.assert_not_called()

    def test_auto_install_success_prepares_warp_and_invalidates_cache(self) -> None:
        calls: list[str] = []
        self.app.egress.invalidate = lambda: calls.append("invalidate")  # type: ignore[method-assign]
        self.app.egress.prepare_warp = lambda: (calls.append("prepare"), (True, "Connected · WarpProxy on :40000"))[1]  # type: ignore[method-assign]

        def fake_install(**kwargs):
            calls.append("install")
            self.app.paths.warp_cli = lambda: Path("warp-cli.exe")  # type: ignore[method-assign]
            return {"ok": True, "message": "Cloudflare WARP installed."}

        with mock.patch.object(self.app, "install_warp", side_effect=fake_install) as install:
            res = self.app.auto_install_warp()
        self.assertTrue(res["ok"])
        self.assertTrue(res["ready"])
        self.assertEqual(res["detail"], "Connected · WarpProxy on :40000")
        install.assert_called_once_with(manual=False)
        self.assertEqual(calls, ["install", "invalidate", "prepare"])
        self.assertTrue(
            any(e["level"] == "ok" and e["kind"] == "warp" and "WARP is ready" in e["message"] for e in self.app.events.recent(50))
        )

    def test_auto_install_reports_not_ready_after_successful_install(self) -> None:
        self.app.egress.invalidate = lambda: None  # type: ignore[method-assign]
        self.app.egress.prepare_warp = lambda: (False, "WARP did not connect")  # type: ignore[method-assign]
        with mock.patch.object(self.app, "install_warp", return_value={"ok": True, "message": "Cloudflare WARP installed."}):
            res = self.app.auto_install_warp()
        self.assertTrue(res["ok"])
        self.assertFalse(res["ready"])
        self.assertEqual(res["detail"], "WARP did not connect")
        events = [e for e in self.app.events.recent(50) if e["kind"] == "warp"]
        self.assertTrue(any(e["level"] == "warn" and "not ready yet" in e["message"] for e in events))

    def test_auto_install_does_not_prepare_when_install_skipped_or_failed(self) -> None:
        prepare = mock.Mock(return_value=(True, "ready"))
        self.app.egress.prepare_warp = prepare  # type: ignore[method-assign]
        with mock.patch.object(self.app, "install_warp", return_value={"ok": False, "message": "offline"}):
            res = self.app.auto_install_warp()
        self.assertFalse(res["ok"])
        prepare.assert_not_called()
        with mock.patch.object(
            self.app, "install_warp", return_value={"ok": False, "skipped": True, "message": "A WARP installation is already running."}
        ):
            res = self.app.auto_install_warp()
        self.assertTrue(res["skipped"])
        prepare.assert_not_called()

    def test_auto_install_worker_gates_on_env_lane_install_and_cooldown(self) -> None:
        with mock.patch.object(self.app, "auto_install_warp", return_value={"ok": True}) as auto:
            self.app._warp_auto_worker()
        auto.assert_called_once()
        self.app.paths.warp_cli = lambda: Path("warp-cli.exe")  # type: ignore[method-assign]
        with mock.patch.object(self.app, "auto_install_warp") as auto:
            self.app._warp_auto_worker()
        auto.assert_not_called()
        self.app.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        warp_install.note_attempt(self.app.paths, False, "failed")
        with mock.patch.object(self.app, "auto_install_warp") as auto:
            self.app._warp_auto_worker()
        auto.assert_not_called()

    def test_install_warp_tracks_busy_state_and_notes_attempts(self) -> None:
        seen_busy: list[bool] = []

        def fake_install(paths):
            seen_busy.append(self.app._warp_install_busy)
            return True, "Cloudflare WARP installed."

        with mock.patch.object(warp_install, "install_warp", side_effect=fake_install):
            res = self.app.install_warp(manual=True)
        self.assertTrue(res["ok"])
        self.assertEqual(seen_busy, [True])
        self.assertFalse(self.app._warp_install_busy)
        status = self.app.warp_install_status()
        self.assertFalse(status["installed"])
        self.assertFalse(status["busy"])
        self.assertTrue(status["ok"])
        self.assertTrue(status["manual"])
        self.assertIn("installed", status["message"])
        self.assertGreater(status["attempted_at"], 0.0)

        with mock.patch.object(warp_install, "install_warp", return_value=(False, "offline")):
            res = self.app.install_warp(manual=False)
        self.assertFalse(res["ok"])
        self.assertFalse(self.app._warp_install_busy)
        status = self.app.warp_install_status()
        self.assertFalse(status["ok"])
        self.assertFalse(status["manual"])
        self.assertEqual(status["message"], "offline")
        self.assertTrue(any(e["level"] == "warn" and e["kind"] == "warp" and "offline" in e["message"] for e in self.app.events.recent(50)))

    def test_install_warp_nonblocking_lock_returns_skipped_when_busy(self) -> None:
        self.assertTrue(self.app._warp_install_lock.acquire(blocking=False))
        try:
            res = self.app.install_warp(manual=False)
        finally:
            self.app._warp_install_lock.release()
        self.assertFalse(res["ok"])
        self.assertTrue(res["skipped"])
        self.assertIn("already running", res["message"])

    def test_repair_warp_installs_when_missing_then_prepares(self) -> None:
        calls: list[tuple[str, object]] = []

        def fake_install(**kwargs):
            calls.append(("install", kwargs))
            self.app.paths.warp_cli = lambda: Path("warp-cli.exe")  # type: ignore[method-assign]
            return {"ok": True, "message": "Cloudflare WARP installed."}

        self.app.egress.invalidate = lambda: calls.append(("invalidate", None))  # type: ignore[method-assign]
        self.app.egress.prepare_warp = lambda: (calls.append(("prepare", None)), (True, "Connected · WarpProxy on :40000"))[1]  # type: ignore[method-assign]
        self.app.refresh_ip = lambda force=False: {"ok": True, "ip": "203.0.113.5"}  # type: ignore[method-assign]
        with mock.patch.object(self.app, "install_warp", side_effect=fake_install):
            res = self.app.repair_warp()
        self.assertTrue(res["ok"])
        self.assertIn("Cloudflare WARP installed.", res["message"])
        self.assertIn("WARP is ready", res["message"])
        self.assertEqual(res["ip"], "203.0.113.5")
        self.assertEqual(calls, [("install", {"manual": True}), ("invalidate", None), ("prepare", None)])

    def test_repair_warp_reports_install_failure_and_not_ready(self) -> None:
        prepare = mock.Mock(return_value=(True, "ready"))
        self.app.egress.prepare_warp = prepare  # type: ignore[method-assign]
        with mock.patch.object(self.app, "install_warp", return_value={"ok": False, "message": "offline"}):
            res = self.app.repair_warp()
        self.assertFalse(res["ok"])
        self.assertEqual(res["message"], "offline")
        prepare.assert_not_called()

        def fake_install(**kwargs):
            self.app.paths.warp_cli = lambda: Path("warp-cli.exe")  # type: ignore[method-assign]
            return {"ok": True, "message": "installed"}

        self.app.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        self.app.egress.prepare_warp = lambda: (False, "WARP did not connect")  # type: ignore[method-assign]
        with mock.patch.object(self.app, "install_warp", side_effect=fake_install):
            res = self.app.repair_warp()
        self.assertFalse(res["ok"])
        self.assertIn("installed, but not ready", res["message"])
        self.assertIn("WARP did not connect", res["message"])

        self.app.egress.prepare_warp = lambda: (False, "still down")  # type: ignore[method-assign]
        res = self.app.repair_warp()
        self.assertFalse(res["ok"])
        self.assertEqual(res["message"], "still down")
        self.assertTrue(any(e["kind"] == "warp" and e["level"] == "error" for e in self.app.events.recent(50)))

    def test_snapshot_includes_warp_install_status(self) -> None:
        self.app.egress.status = lambda force=False: {"active": "warp", "label": "Cloudflare WARP", "lanes": {}, "warp": {}, "tor": {}, "custom": {}}  # type: ignore[method-assign]
        self.app.opencode.info = lambda force=False: {}  # type: ignore[method-assign]
        self.app.opencode.wiring_status = lambda: {"wired_to_couchhop": True, "foreign_proxy": False, "exists": True, "backups": {"count": 0}}  # type: ignore[method-assign]
        self.app.proxy.stats = lambda: {"running": True, "port": self.app.proxy.port, "total": 0, "errors": 0}  # type: ignore[method-assign]
        snap = self.app.snapshot()
        status = snap["egress"]["warp_install"]
        for key in ("installed", "busy", "attempted_at", "ok", "manual", "message"):
            self.assertIn(key, status)
        self.assertFalse(status["installed"])
        self.assertFalse(status["busy"])


if __name__ == "__main__":
    unittest.main()
