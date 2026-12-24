"""Fresh-IP chime for CouchHop.

One short two-note ding plays when a hop verifies a new, unburned egress IP
and resets the free limit. There are no desktop popups, toasts, or tray
balloons: this module is the only notification path left.

On non-Windows platforms everything degrades to a quiet no-op so imports and
tests keep working.
"""
from __future__ import annotations

import io
import math
import struct
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Callable


def build_ding_wav() -> bytes:
    """Return a short, warm two-note chime as a mono 16-bit WAV."""
    rate = 44100
    duration = 0.52
    notes = (
        (1318.51, 0.000, 0.78),  # E6
        (1760.00, 0.085, 0.72),  # A6
        (2637.02, 0.000, 0.10),  # shimmer
    )
    frames = bytearray()
    total = int(rate * duration)
    for i in range(total):
        t = i / rate
        value = 0.0
        for freq, start, gain in notes:
            if t < start:
                continue
            lt = t - start
            env = math.exp(-lt * 9.5) * min(1.0, lt / 0.004)
            value += gain * env * (
                math.sin(2.0 * math.pi * freq * lt)
                + 0.32 * math.sin(2.0 * math.pi * freq * 2.0 * lt) * math.exp(-lt * 16.0)
                + 0.10 * math.sin(2.0 * math.pi * freq * 3.0 * lt) * math.exp(-lt * 22.0)
            )
        # Fade the tail so PlaySound never clicks at the end of the buffer.
        fade = min(1.0, (duration - t) / 0.02)
        value = max(-1.0, min(1.0, value * 0.36 * max(0.0, fade)))
        frames += struct.pack("<h", int(value * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(frames))
    return buf.getvalue()


def ding_path() -> Path:
    return Path(tempfile.gettempdir()) / "couchhop" / "chime.wav"


def play_ding(custom: Callable[[], Any] | None = None) -> bool:
    """Play the CouchHop ding asynchronously.  Never raises."""
    if callable(custom):
        try:
            return bool(custom())
        except Exception:
            return False
    if sys.platform != "win32":
        return False
    try:
        import winsound
    except Exception:
        return False
    path = ding_path()
    try:
        if not path.is_file() or path.stat().st_size < 1024:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(build_ding_wav())
            tmp.replace(path)
        winsound.PlaySound(
            str(path),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:
        pass
    try:
        winsound.PlaySound(
            "SystemNotification",
            winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:
        return False


__all__ = ["build_ding_wav", "ding_path", "play_ding"]
