"""Tests for Windows startup registration, launch command building, and settings sync."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from couchhop import startup
from tests.support import FakeStartupRegistry, TempEnvTestCase


class _FakeKey:
    def __init__(self, owner: "FakeWinreg") -> None:
        self.owner = owner


class FakeWinreg:
    """Small winreg lookalike that records calls instead of touching the registry."""

    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(
        self,
        *,
        value: str | None = None,
        missing_run_key: bool = False,
        fail_open_read: bool = False,
        fail_open_write: bool = False,
        fail_create: bool = False,
        fail_query: bool = False,
        fail_set: bool = False,
        fail_delete: bool = False,
    ) -> None:
        self.value = value
        self.missing_run_key = missing_run_key
        self.fail_open_read = fail_open_read
        self.fail_open_write = fail_open_write
        self.fail_create = fail_create
        self.fail_query = fail_query
        self.fail_set = fail_set
        self.fail_delete = fail_delete
        self.calls: list[tuple[str, ...]] = []
        self.closed = 0

    def OpenKey(self, root, path, reserved, access):  # noqa: N802
        self.calls.append(("OpenKey", root, path, access))
        if self.missing_run_key:
            raise FileNotFoundError(path)
        if access == self.KEY_READ and self.fail_open_read:
            raise OSError("read denied")
        if access == self.KEY_SET_VALUE and self.fail_open_write:
            raise OSError("write denied")
        return _FakeKey(self)

    def CreateKeyEx(self, root, path, reserved, access):  # noqa: N802
        self.calls.append(("CreateKeyEx", root, path, access))
        if self.fail_create:
            raise OSError("create denied")
        return _FakeKey(self)

    def QueryValueEx(self, key, name):  # noqa: N802
        self.calls.append(("QueryValueEx", name))
        if self.fail_query:
            raise OSError("query denied")
        if self.value is None:
            raise FileNotFoundError(name)
        return self.value, self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        self.calls.append(("SetValueEx", name, str(kind), str(value)))
        if self.fail_set:
            raise OSError("set denied")
        self.value = str(value)

    def DeleteValue(self, key, name):  # noqa: N802
        self.calls.append(("DeleteValue", name))
        if self.fail_delete:
            raise OSError("delete denied")
        if self.value is None:
            raise FileNotFoundError(name)
        self.value = None

    def CloseKey(self, key):  # noqa: N802
        self.closed += 1


class RunRegistryTests(unittest.TestCase):
    def test_unsupported_platform_returns_generic_failures(self) -> None:
        reg = startup.RunRegistry(platform="linux")
        self.assertFalse(reg.supported)
        self.assertEqual(reg.read(), (False, startup.READ_FAILED))
        self.assertEqual(reg.write("CouchHop.exe --background"), (False, startup.UPDATE_FAILED))
        self.assertEqual(reg.delete(), (False, startup.UPDATE_FAILED))

    def test_read_returns_value_or_empty_when_missing(self) -> None:
        wr = FakeWinreg(value='C:\\Apps\\CouchHop.exe --background')
        reg = startup.RunRegistry(platform="win32", winreg_module=wr)
        self.assertTrue(reg.supported)
        ok, value = reg.read()
        self.assertTrue(ok)
        self.assertEqual(value, 'C:\\Apps\\CouchHop.exe --background')
        self.assertGreaterEqual(wr.closed, 1)

        wr = FakeWinreg(missing_run_key=True)
        reg = startup.RunRegistry(platform="win32", winreg_module=wr)
        self.assertEqual(reg.read(), (False, startup.READ_FAILED))

        wr = FakeWinreg(value=None)
        reg = startup.RunRegistry(platform="win32", winreg_module=wr)
        self.assertEqual(reg.read(), (True, ""))

        for flag in ("fail_open_read", "fail_query"):
            wr = FakeWinreg(value="x", **{flag: True})
            reg = startup.RunRegistry(platform="win32", winreg_module=wr)
            with self.subTest(flag=flag):
                self.assertEqual(reg.read(), (False, startup.READ_FAILED))

    def test_write_sets_value_and_closes_key(self) -> None:
        wr = FakeWinreg()
        reg = startup.RunRegistry(platform="win32", winreg_module=wr)
        ok, msg = reg.write('"C:\\Program Files\\CouchHop\\CouchHop.exe" --background')
        self.assertEqual((ok, msg), (True, ""))
        self.assertEqual(wr.value, '"C:\\Program Files\\CouchHop\\CouchHop.exe" --background')
        self.assertEqual(wr.closed, 1)
        for flag in ("fail_create", "fail_set"):
            wr = FakeWinreg(**{flag: True})
            reg = startup.RunRegistry(platform="win32", winreg_module=wr)
            with self.subTest(flag=flag):
                self.assertEqual(reg.write("x"), (False, startup.UPDATE_FAILED))

    def test_delete_handles_present_missing_and_failures(self) -> None:
        wr = FakeWinreg(value="x")
        reg = startup.RunRegistry(platform="win32", winreg_module=wr)
        self.assertEqual(reg.delete(), (True, ""))
        self.assertIsNone(wr.value)

        # Already absent: missing Run key and missing value are both fine.
        self.assertEqual(startup.RunRegistry(platform="win32", winreg_module=FakeWinreg(missing_run_key=True)).delete(), (True, ""))
        self.assertEqual(startup.RunRegistry(platform="win32", winreg_module=FakeWinreg(value=None)).delete(), (True, ""))

        for flag in ("fail_open_write", "fail_delete"):
            wr = FakeWinreg(value="x", **{flag: True})
            reg = startup.RunRegistry(platform="win32", winreg_module=wr)
            with self.subTest(flag=flag):
                self.assertEqual(reg.delete(), (False, startup.UPDATE_FAILED))

    def test_supported_reads_platform_module_lazily(self) -> None:
        reg = startup.RunRegistry(platform="win32", winreg_module=None)
        with mock.patch.object(startup, "_load_winreg", return_value=FakeWinreg()) as loader:
            self.assertTrue(reg.supported)
            self.assertTrue(reg.supported)
        loader.assert_called_once()


class LaunchCommandTests(unittest.TestCase):
    def test_frozen_command_quotes_executable_with_background_flag(self) -> None:
        cmd = startup.build_launch_command(frozen=True, executable=r"C:\Program Files\CouchHop\CouchHop.exe")
        self.assertEqual(cmd, r'"C:\Program Files\CouchHop\CouchHop.exe" --background')
        self.assertIn("--background", startup.build_launch_command(frozen=True, executable="CouchHop.exe"))

    def test_source_command_prefers_pythonw_and_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            python = root / "python.exe"
            pythonw = root / "pythonw.exe"
            script = root / "launch.pyw"
            python.write_text("", encoding="utf-8")
            pythonw.write_text("", encoding="utf-8")
            script.write_text("", encoding="utf-8")
            cmd = startup.build_launch_command(frozen=False, python=python, script=script)
            self.assertIn("pythonw.exe", cmd)
            self.assertIn("launch.pyw", cmd)
            self.assertTrue(cmd.endswith("--background"))

            only_python = root / "bin" / "python.exe"
            only_python.parent.mkdir()
            only_python.write_text("", encoding="utf-8")
            cmd = startup.build_launch_command(frozen=False, python=only_python, script=script)
            self.assertIn("python.exe", cmd)
            self.assertNotIn("pythonw.exe", cmd)
            self.assertTrue(cmd.endswith("--background"))

    def test_source_command_falls_back_to_module_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.pyw"
            cmd = startup.build_launch_command(frozen=False, python=sys_executable(), script=missing)
        self.assertIn("-m couchhop --background", cmd)


def sys_executable() -> str:
    import sys

    return sys.executable


class SyncAndStatusTests(unittest.TestCase):
    def test_sync_unsupported_is_a_noop(self) -> None:
        reg = FakeStartupRegistry(supported=False)
        self.assertEqual(startup.sync(True, registry=reg), (True, ""))
        self.assertEqual(startup.sync(False, registry=reg), (True, ""))
        self.assertEqual(reg.calls, [])

    def test_sync_writes_and_deletes(self) -> None:
        reg = FakeStartupRegistry()
        self.assertEqual(startup.sync(True, registry=reg, command="app --background"), (True, ""))
        self.assertEqual(reg.value, "app --background")
        self.assertEqual(startup.sync(False, registry=reg), (True, ""))
        self.assertEqual(reg.value, "")
        self.assertEqual([c[0] for c in reg.calls], ["write", "delete"])

    def test_sync_uses_built_command_when_none_given(self) -> None:
        reg = FakeStartupRegistry()
        ok, msg = startup.sync(True, registry=reg)
        self.assertEqual((ok, msg), (True, ""))
        self.assertIn("--background", reg.value)

    def test_sync_generic_error_on_failure_or_exception(self) -> None:
        reg = FakeStartupRegistry(fail=True)
        self.assertEqual(startup.sync(True, registry=reg, command="x"), (False, startup.UPDATE_FAILED))
        self.assertEqual(startup.sync(False, registry=reg), (False, startup.UPDATE_FAILED))
        self.assertEqual(startup.status(True, registry=reg), {"supported": True, "registered": False, "enabled": True})

        class BoomRegistry:
            supported = True

            def write(self, command: str):
                raise RuntimeError("C:\\secret\\path")

        ok, msg = startup.sync(True, registry=BoomRegistry(), command="x")
        self.assertFalse(ok)
        self.assertEqual(msg, startup.UPDATE_FAILED)
        self.assertNotIn("secret", msg)

    def test_status_reports_supported_registered_and_enabled(self) -> None:
        self.assertEqual(
            startup.status(True, registry=FakeStartupRegistry(supported=False)),
            {"supported": False, "registered": False, "enabled": False},
        )
        self.assertEqual(
            startup.status(True, registry=FakeStartupRegistry()),
            {"supported": True, "registered": False, "enabled": True},
        )
        self.assertEqual(
            startup.status(False, registry=FakeStartupRegistry(value="CouchHop.exe --background")),
            {"supported": True, "registered": True, "enabled": False},
        )

        class ReadBoom:
            supported = True

            def read(self):
                raise OSError("no access")

        self.assertEqual(
            startup.status(True, registry=ReadBoom()),
            {"supported": True, "registered": False, "enabled": True},
        )


class SettingsSyncTests(TempEnvTestCase):
    def test_new_settings_defaults(self) -> None:
        app = self.make_app()
        settings = app.settings.all()
        self.assertIs(settings["start_on_login"], False)
        self.assertIs(settings["run_in_background"], True)
        self.assertIs(settings["sound_enabled"], True)
        self.assertNotIn("notifications_enabled", settings)

    def test_update_settings_syncs_startup_entry_both_ways(self) -> None:
        reg = FakeStartupRegistry()
        app = self.make_app(startup_registry=reg)
        reg.calls.clear()

        res = app.update_settings({"start_on_login": True})
        self.assertTrue(res["ok"])
        self.assertIs(res["settings"]["start_on_login"], True)
        self.assertIs(app.settings.get("start_on_login"), True)
        self.assertIn("--background", reg.value)
        self.assertEqual([c[0] for c in reg.calls], ["write"])

        reg.calls.clear()
        res = app.update_settings({"start_on_login": False})
        self.assertTrue(res["ok"])
        self.assertIs(res["settings"]["start_on_login"], False)
        self.assertIs(app.settings.get("start_on_login"), False)
        self.assertEqual(reg.value, "")
        self.assertEqual([c[0] for c in reg.calls], ["delete"])

    def test_update_settings_skips_sync_when_unchanged(self) -> None:
        reg = FakeStartupRegistry()
        app = self.make_app(startup_registry=reg)
        reg.calls.clear()
        res = app.update_settings({"start_on_login": False, "run_in_background": False})
        self.assertTrue(res["ok"])
        self.assertEqual(reg.calls, [])
        self.assertIs(app.settings.get("run_in_background"), False)

    def test_update_settings_rolls_back_when_startup_sync_fails(self) -> None:
        reg = FakeStartupRegistry(fail=True, value="existing --background")
        app = self.make_app(startup_registry=reg)
        original = app.settings.all()

        res = app.update_settings({"start_on_login": True})
        self.assertFalse(res["ok"])
        self.assertIn("startup", res["message"].lower())
        self.assertIs(app.settings.get("start_on_login"), False)
        self.assertEqual(res["settings"]["start_on_login"], False)
        self.assertEqual(original["start_on_login"], False)
        # Tried to write, then tried to restore the absent entry; setting stays off.
        self.assertEqual([c[0] for c in reg.calls], ["write", "delete"])

    def test_snapshot_exposes_desktop_and_startup_status(self) -> None:
        reg = FakeStartupRegistry(value='C:\\CouchHop\\CouchHop.exe --background')
        app = self.make_app(startup_registry=reg)
        snap = app.snapshot()
        self.assertEqual(
            snap["app"]["startup"],
            {"supported": True, "registered": True, "enabled": False},
        )
        self.assertEqual(
            snap["app"]["desktop"],
            {"mode": "headless", "tray": False, "window": False, "background": False, "quitting": False},
        )
        self.assertNotIn("notifications", snap)
        self.assertTrue(app.update_settings({"start_on_login": True})["ok"])
        self.assertEqual(
            app.snapshot()["app"]["startup"],
            {"supported": True, "registered": True, "enabled": True},
        )

        reg2 = FakeStartupRegistry(supported=False)
        app2 = self.make_app(startup_registry=reg2)
        self.assertEqual(
            app2.snapshot()["app"]["startup"],
            {"supported": False, "registered": False, "enabled": False},
        )

    def test_snapshot_startup_survives_registry_errors(self) -> None:
        class Boom:
            supported = True

            def read(self):
                raise RuntimeError("boom")

        app = self.make_app(startup_registry=Boom())
        self.assertEqual(
            app.snapshot()["app"]["startup"],
            {"supported": True, "registered": False, "enabled": False},
        )


if __name__ == "__main__":
    unittest.main()
