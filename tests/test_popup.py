"""Tests for the native bottom-right popup notifier, its queue, and the ding."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from couchhop import popup  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _wav_info(data: bytes):
    with wave.open(io.BytesIO(data), "rb") as wav:
        params = wav.getparams()
        frames = wav.readframes(params.nframes)
    return params, frames


def _notifier(clock: FakeClock | None = None, sound=None):
    clock = clock or FakeClock()
    sounds: list[int] = []

    def default_sound() -> bool:
        sounds.append(1)
        return True

    notifier = popup.PopupNotifier(
        on_click=lambda: None,
        sound=sound or default_sound,
        clock=clock,
    )
    # Drive the state machine without creating a native Win32 window.
    notifier._alive = True
    notifier._post_wake = lambda: None  # type: ignore[method-assign]
    renders: list[tuple[str, float, float, float]] = []

    def fake_render(item, now, alpha, offset):
        renders.append((str(item.get("kind")), float(now), float(alpha), float(offset)))

    notifier._render = fake_render  # type: ignore[method-assign]
    return notifier, clock, sounds, renders


class DingSoundTests(unittest.TestCase):
    def test_build_ding_wav_is_a_valid_short_mono_chime(self) -> None:
        data = popup.build_ding_wav()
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
        self.assertEqual(popup.build_ding_wav(), popup.build_ding_wav())

    def test_ding_path_lives_under_the_couchhop_temp_folder(self) -> None:
        path = popup.ding_path()
        self.assertEqual(path.name, "chime.wav")
        self.assertEqual(path.parent.name, "couchhop")

    def test_play_ding_uses_custom_callback_when_given(self) -> None:
        calls: list[int] = []

        def custom() -> bool:
            calls.append(1)
            return True

        self.assertTrue(popup.play_ding(custom))
        self.assertEqual(calls, [1])
        self.assertFalse(popup.play_ding(lambda: False))

        def boom() -> bool:
            raise RuntimeError("no audio device")

        self.assertFalse(popup.play_ding(boom))

    def test_play_ding_is_quiet_noop_off_windows(self) -> None:
        with mock.patch.object(popup.sys, "platform", "linux"):
            self.assertFalse(popup.play_ding())

    def test_play_ding_writes_chime_and_plays_async(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "couchhop" / "chime.wav"
            played: list[tuple[str, int]] = []
            fake_winsound = mock.Mock()
            fake_winsound.PlaySound.side_effect = lambda sound, flags: played.append((sound, flags))
            fake_winsound.SND_FILENAME = 0x00020000
            fake_winsound.SND_ALIAS = 0x00010000
            fake_winsound.SND_ASYNC = 0x0001
            fake_winsound.SND_NODEFAULT = 0x0002
            with mock.patch.object(popup, "ding_path", return_value=target), mock.patch.dict(
                sys.modules, {"winsound": fake_winsound}
            ):
                self.assertTrue(popup.play_ding())
            self.assertTrue(target.is_file())
            self.assertTrue(target.read_bytes().startswith(b"RIFF"))
            self.assertEqual(len(played), 1)
            self.assertEqual(played[0][0], str(target))
            self.assertTrue(played[0][1] & fake_winsound.SND_ASYNC)
            self.assertTrue(played[0][1] & fake_winsound.SND_FILENAME)

    def test_tone_colors_cover_all_tones_and_fall_back(self) -> None:
        for tone in ("info", "ok", "warn", "error"):
            self.assertEqual(popup.tone_color(tone), popup.TONES[tone])
        self.assertEqual(popup.tone_color("unknown"), popup.TONES["info"])
        self.assertEqual(popup.tone_color(None), popup.TONES["info"])

    def test_ease_out_is_bounded(self) -> None:
        self.assertEqual(popup._ease_out(-1.0), 0.0)
        self.assertEqual(popup._ease_out(0.0), 0.0)
        self.assertEqual(popup._ease_out(1.0), 1.0)
        self.assertEqual(popup._ease_out(2.0), 1.0)
        self.assertGreater(popup._ease_out(0.5), 0.5)


class PopupNotifierStateTests(unittest.TestCase):
    def test_inactive_notifier_refuses_work(self) -> None:
        notifier = popup.PopupNotifier(clock=FakeClock())
        self.assertFalse(notifier.alive)
        self.assertFalse(notifier.notify("Title", "Message"))
        self.assertFalse(notifier.hop_begin("warp"))
        self.assertFalse(notifier.hop_progress(0.5))
        self.assertFalse(notifier.hop_finish(True, "warp", "203.0.113.9"))
        notifier._alive = True
        self.assertFalse(notifier.hop_progress(0.2))  # no hop in flight
        notifier.stop()
        self.assertFalse(notifier.alive)

    def test_start_is_unavailable_off_windows(self) -> None:
        with mock.patch.object(popup.sys, "platform", "linux"):
            notifier = popup.PopupNotifier()
            self.assertFalse(notifier.start(timeout=0.2))
            self.assertFalse(notifier.alive)

    def test_notify_normalizes_input_and_caps_queue(self) -> None:
        notifier, _clock, _sounds, _renders = _notifier()
        for i in range(popup.QUEUE_LIMIT + 3):
            self.assertTrue(notifier.notify(f"Title {i}", f"Message {i}", "bogus" if i % 2 else "ok"))
        self.assertEqual(len(notifier._queue), popup.QUEUE_LIMIT)
        first = notifier._queue[0]
        self.assertEqual(first["title"], "Title 3")  # oldest three were dropped
        self.assertEqual(first["tone"], "info")  # unknown tones become info
        self.assertEqual(notifier._queue[1]["tone"], "ok")
        self.assertTrue(notifier.notify("", "  padded  ", "ERROR"))
        last = notifier._queue[-1]
        self.assertEqual(last["title"], popup.APP_NAME)
        self.assertEqual(last["message"], "padded")
        self.assertEqual(last["tone"], "error")
        self.assertEqual(last["kind"], "notice")
        self.assertEqual(last["dwell"], popup.NOTICE_SECONDS)
        self.assertFalse(last["ding"])

    def test_notice_enters_dwells_leaves_and_hides(self) -> None:
        notifier, clock, sounds, renders = _notifier()
        self.assertTrue(notifier.notify("Heads up", "Something happened", "warn"))
        notifier._tick()
        self.assertEqual(notifier._phase, "entering")
        self.assertEqual(notifier._active["title"], "Heads up")
        self.assertEqual(len(renders), 1)
        kind, now, alpha, offset = renders[-1]
        self.assertEqual(kind, "notice")
        self.assertLess(alpha, 0.2)
        self.assertGreater(offset, 10.0)

        clock.advance(0.30)
        notifier._tick()
        self.assertEqual(notifier._phase, "visible")
        _kind, _now, alpha, offset = renders[-1]
        self.assertAlmostEqual(alpha, 1.0)
        self.assertAlmostEqual(offset, 0.0)
        # _dismiss_at is anchored to the activation time, not the visible phase.
        self.assertAlmostEqual(notifier._dismiss_at, 100.0 + popup.NOTICE_SECONDS)

        clock.advance(popup.NOTICE_SECONDS)
        notifier._tick()
        self.assertEqual(notifier._phase, "leaving")

        clock.advance(popup.LEAVE_SECONDS + 0.02)
        notifier._tick()
        self.assertEqual(notifier._phase, "hidden")
        self.assertIsNone(notifier._active)
        self.assertEqual(sounds, [])

    def test_queue_drains_after_current_notice_leaves(self) -> None:
        notifier, clock, _sounds, renders = _notifier()
        notifier.notify("One", "First")
        notifier.notify("Two", "Second")
        notifier._tick()
        clock.advance(0.3)
        notifier._tick()
        self.assertEqual(notifier._active["title"], "One")
        clock.advance(popup.NOTICE_SECONDS + 0.1)
        notifier._tick()
        self.assertEqual(notifier._phase, "leaving")
        clock.advance(popup.LEAVE_SECONDS + 0.02)
        notifier._tick()
        self.assertEqual(notifier._phase, "hidden")
        clock.advance(0.02)
        notifier._tick()
        self.assertEqual(notifier._active["title"], "Two")
        self.assertEqual(notifier._phase, "entering")
        self.assertGreaterEqual(len(renders), 3)

    def test_hop_card_is_sticky_and_progresses(self) -> None:
        notifier, clock, sounds, _renders = _notifier()
        self.assertTrue(notifier.hop_begin("warp"))
        self.assertEqual(notifier._urgent["kind"], "hop")
        self.assertEqual(notifier._urgent["title"], "Rotating WARP\u2026")
        notifier._tick()
        self.assertEqual(notifier._active["kind"], "hop")
        clock.advance(0.3)
        notifier._tick()
        clock.advance(30.0)
        notifier._tick()
        self.assertEqual(notifier._phase, "visible")
        self.assertIsNone(notifier._dismiss_at)

        self.assertTrue(notifier.hop_progress(0.55))
        self.assertAlmostEqual(notifier._hop["progress"], 0.55)
        self.assertTrue(notifier.hop_progress(2.5))
        self.assertEqual(notifier._hop["progress"], 1.0)
        self.assertTrue(notifier.hop_progress(-1.0))
        self.assertEqual(notifier._hop["progress"], 0.0)
        self.assertFalse(notifier.hop_progress("nope"))  # type: ignore[arg-type]
        self.assertEqual(notifier._hop["progress"], 0.0)
        self.assertEqual(sounds, [])

    def test_hop_finish_success_shows_completion_and_dings_once(self) -> None:
        notifier, clock, sounds, renders = _notifier()
        notifier.hop_begin("warp")
        notifier._tick()
        clock.advance(0.3)
        notifier._tick()
        self.assertTrue(notifier.hop_finish(True, "warp", "203.0.113.9"))
        self.assertIsNone(notifier._hop)
        self.assertEqual(notifier._urgent["kind"], "done")
        self.assertEqual(notifier._urgent["tone"], "ok")
        self.assertEqual(notifier._urgent["title"], "New IP live")
        self.assertIn("203.0.113.9", notifier._urgent["message"])
        self.assertIn("check your chat", notifier._urgent["message"])
        self.assertTrue(notifier._urgent["ding"])

        clock.advance(0.02)
        notifier._tick()
        self.assertEqual(notifier._active["kind"], "done")
        self.assertEqual(sounds, [1])
        self.assertFalse(notifier._active["ding"])  # ding is consumed once
        self.assertAlmostEqual(notifier._dismiss_at, clock.now + popup.RESULT_SECONDS)
        self.assertEqual(renders[-1][0], "done")

        # Re-activating the same item does not replay the sound.
        notifier._activate(notifier._active, clock.now)
        self.assertEqual(sounds, [1])

    def test_hop_finish_without_ip_and_for_tor_never_dings(self) -> None:
        notifier, _clock, sounds, _renders = _notifier()
        notifier.hop_begin("tor")
        self.assertIn("Tor", notifier._hop["title"])
        notifier._tick()
        self.assertTrue(notifier.hop_finish(True, "tor"))
        done = notifier._urgent
        self.assertEqual(done["title"], "New Tor exit live")
        self.assertEqual(done["message"], "OpenCode is unblocked \u2014 check your chat.")
        self.assertFalse(done["ding"])
        notifier._tick()
        self.assertEqual(sounds, [])

    def test_hop_finish_failure_is_an_error_without_ding(self) -> None:
        notifier, _clock, sounds, _renders = _notifier()
        notifier.hop_begin("warp")
        notifier._tick()
        self.assertTrue(notifier.hop_finish(False, "warp", detail="WARP did not reconnect."))
        failed = notifier._urgent
        self.assertEqual(failed["kind"], "failed")
        self.assertEqual(failed["tone"], "error")
        self.assertEqual(failed["title"], "Couldn't rotate WARP")
        self.assertEqual(failed["message"], "WARP did not reconnect.")
        self.assertFalse(failed["ding"])
        self.assertEqual(failed["dwell"], popup.FAILED_SECONDS)
        notifier._tick()
        self.assertEqual(sounds, [])

        notifier.hop_begin("tor")
        notifier._tick()
        notifier.hop_finish(False, "tor", detail="")
        self.assertEqual(notifier._urgent["title"], "Couldn't rotate Tor")
        self.assertIn("could not be verified", notifier._urgent["message"])

    def test_urgent_hop_preempts_a_visible_notice(self) -> None:
        notifier, clock, _sounds, renders = _notifier()
        notifier.notify("Notice", "Normal message")
        notifier._tick()
        clock.advance(0.3)
        notifier._tick()
        self.assertEqual(notifier._active["kind"], "notice")
        notifier.hop_begin("warp")
        clock.advance(0.02)
        notifier._tick()
        self.assertEqual(notifier._active["kind"], "hop")
        self.assertEqual(notifier._phase, "visible")
        self.assertEqual(renders[-1][0], "hop")

    def test_tick_is_throttled_to_frame_cadence(self) -> None:
        notifier, _clock, _sounds, renders = _notifier()
        notifier.notify("Once", "Only render once per frame")
        notifier._tick()
        first = len(renders)
        notifier._tick()  # same clock instant: skipped
        self.assertEqual(len(renders), first)


if __name__ == "__main__":
    unittest.main()
