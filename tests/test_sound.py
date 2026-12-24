"""Tests for the fresh-IP chime and its settings migration."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from tests.support import TempEnvTestCase

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from couchhop import sound  # noqa: E402
from couchhop.settings import SettingsStore  # noqa: E402


def _wav_info(data: bytes):
    with wave.open(io.BytesIO(data), "rb") as wav:
        params = wav.getparams()
        frames = wav.readframes(params.nframes)
    return params, frames


class DingSoundTests(unittest.TestCase):
    def test_build_ding_wav_is_a_valid_short_mono_chime(self) -> None:
        data = sound.build_ding_wav()
        self.assertTrue(data.startswith(b"RIFF"))
        self.assertEqual(data[8:12], b"WAVE")
        params, frames = _wav_info(data)
        self.assertEqual(params.nchannels, 1)
        self.assertEqual(params.sampwidth, 2)
        self.assertEqual(params.framerate, 44100)
        self.assertEqual(params.nframes, int(44100 * 0.52))
        self.assertEqual(len(frames), params.nframes * 2)

        samples = [int.from_bytes(frames[i : i + 2], "little", signed=True) for i in range(0, len(frames), 2)]
        self.assertGreater(max(abs(s) for s in samples), 2000)
        # Fade-in and fade-out keep the buffer click-free.
        self.assertLess(abs(samples[0]), 400)
        self.assertLess(abs(samples[-1]), 400)

    def test_ding_wav_is_deterministic(self) -> None:
        self.assertEqual(sound.build_ding_wav(), sound.build_ding_wav())

    def test_ding_path_lives_under_the_couchhop_temp_folder(self) -> None:
        path = sound.ding_path()
        self.assertEqual(path.name, "chime.wav")
        self.assertEqual(path.parent.name, "couchhop")

    def test_play_ding_uses_custom_callback_when_given(self) -> None:
        calls: list[int] = []

        def custom() -> bool:
            calls.append(1)
            return True

        self.assertTrue(sound.play_ding(custom))
        self.assertEqual(calls, [1])
        self.assertFalse(sound.play_ding(lambda: False))

        def boom() -> bool:
            raise RuntimeError("no audio device")

        self.assertFalse(sound.play_ding(boom))

    def test_play_ding_is_quiet_noop_off_windows(self) -> None:
        with mock.patch.object(sound.sys, "platform", "linux"):
            self.assertFalse(sound.play_ding())

    def test_play_ding_writes_chime_and_plays_async(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "couchhop" / "chime.wav"
            played: list[tuple[str, int]] = []
            fake_winsound = mock.Mock()
            fake_winsound.PlaySound.side_effect = lambda snd, flags: played.append((snd, flags))
            fake_winsound.SND_FILENAME = 0x00020000
            fake_winsound.SND_ALIAS = 0x00010000
            fake_winsound.SND_ASYNC = 0x0001
            fake_winsound.SND_NODEFAULT = 0x0002
            with mock.patch.object(sound, "ding_path", return_value=target), mock.patch.dict(
                sys.modules, {"winsound": fake_winsound}
            ):
                self.assertTrue(sound.play_ding())
            self.assertTrue(target.is_file())
            self.assertTrue(target.read_bytes().startswith(b"RIFF"))
            self.assertEqual(len(played), 1)
            self.assertEqual(played[0][0], str(target))
            self.assertTrue(played[0][1] & fake_winsound.SND_ASYNC)
            self.assertTrue(played[0][1] & fake_winsound.SND_FILENAME)

    def test_play_ding_falls_back_to_system_alias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "couchhop" / "chime.wav"
            played: list[tuple[str, int]] = []
            fake_winsound = mock.Mock()
            fake_winsound.SND_FILENAME = 0x00020000
            fake_winsound.SND_ALIAS = 0x00010000
            fake_winsound.SND_ASYNC = 0x0001
            fake_winsound.SND_NODEFAULT = 0x0002

            def play(snd, flags):
                played.append((snd, flags))
                if len(played) == 1:
                    raise RuntimeError("file playback failed")

            fake_winsound.PlaySound.side_effect = play
            with mock.patch.object(sound, "ding_path", return_value=target), mock.patch.dict(
                sys.modules, {"winsound": fake_winsound}
            ):
                self.assertTrue(sound.play_ding())
            self.assertEqual(played[1][0], "SystemNotification")
            self.assertTrue(played[1][1] & fake_winsound.SND_ALIAS)


class SoundSettingsTests(TempEnvTestCase):
    def test_sound_is_on_by_default(self) -> None:
        app = self.make_app()
        self.assertIs(app.settings.get("sound_enabled"), True)
        self.assertNotIn("notifications_enabled", app.settings.all())

    def test_legacy_popup_choice_migrates_to_the_chime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "settings.json"
            path.write_text('{"notifications_enabled": false, "lane": "tor"}', encoding="utf-8")
            store = SettingsStore(path)
            self.assertIs(store.get("sound_enabled"), False)
            self.assertEqual(store.get("lane"), "tor")
            self.assertNotIn("notifications_enabled", store.all())

            path2 = Path(td) / "settings2.json"
            path2.write_text('{"sound_enabled": true, "notifications_enabled": false}', encoding="utf-8")
            store2 = SettingsStore(path2)
            self.assertIs(store2.get("sound_enabled"), True)

    def test_chime_enabled_honours_the_toggle(self) -> None:
        app = self.make_app()
        self.assertTrue(app.chime_enabled())
        app.settings.update({"sound_enabled": False})
        with mock.patch("couchhop.app.play_ding") as ding:
            app._chime_fresh_ip()
        ding.assert_not_called()
        self.assertFalse(app.chime_enabled())


if __name__ == "__main__":
    unittest.main()
