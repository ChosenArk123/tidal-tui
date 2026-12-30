"""Read timestamped audio levels from a non-audible branch of mpv's filter graph."""
import subprocess
from collections import deque
from functools import lru_cache
from math import isfinite

# Log-spaced crossover points in Hz. Only the analysis branch is converted to
# mono / 32 kHz, so its filters work even for low-rate or multichannel input.
CROSSOVERS = (50, 75, 110, 165, 245, 365, 540, 800, 1180, 1750, 2600, 3850, 5700, 8500, 12600)
BANDS = len(CROSSOVERS) + 1
SILENCE = (0.0,) * BANDS


def _meter_filter():
    # Give each mono band a dedicated channel in the temporary 16-channel
    # stream. An implicit mapping would put band 1 on FC, out of order.
    channels = ["FL", "FR", "FC", "BL", "BR", "BC", "SL", "SR", "TFL", "TFC", "TFR", "TBL", "TBC", "TBR", "WL", "WR"]
    mapping = "|".join(f"{i}.0-{channel}" for i, channel in enumerate(channels))
    labels = "".join(f"[b{i}]" for i in range(BANDS))
    splits = " ".join(map(str, CROSSOVERS))
    return (
        "@meter:lavfi=[asplit[main][analysis];"
        "[analysis]aformat=channel_layouts=mono,aresample=32000,asetnsamples=n=1600:p=0,"
        f"acrossover=split={splits}{labels};"
        f"{labels}join=inputs={BANDS}:channel_layout=hexadecagonal:map={mapping},"
        "astats=metadata=1:reset=1:measure_perchannel=RMS_level:measure_overall=none,"
        "ametadata=mode=print:file=-:direct=1,anullsink;[main]anull]"
    )


METER_FILTER = _meter_filter()


@lru_cache(maxsize=1)
def meter_supported() -> bool:
    """Probe once with silence. A missing optional filter can disable mpv audio."""
    try:
        probe = subprocess.run(
            ["mpv", "--no-config", "--terminal=no", "--no-video", "--ao=null", "--untimed",
             f"--af={METER_FILTER}", "av://lavfi:anullsrc=r=44100:cl=stereo:d=0.2"],
            capture_output=True, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and f"lavfi.astats.{BANDS}.RMS_level=".encode() in probe.stdout


class Meter:
    """Buffer only levels, never audio. mpv decodes ahead of the sound device."""

    def __init__(self):
        self.frames = deque(maxlen=80)

    def clear(self):
        self.frames.clear()

    def at(self, position: float) -> tuple[float, ...]:
        if not self.frames:
            return SILENCE
        timestamp, levels = min(self.frames, key=lambda frame: abs(frame[0] - position))
        return levels if abs(position - timestamp) < 0.5 else SILENCE

    async def read(self, reader):
        timestamp = None
        levels = []
        async for line in reader:
            try:
                if line.startswith(b"frame:"):
                    levels = []
                    timestamp = float(line.partition(b"pts_time:")[2])
                elif timestamp is not None and line.startswith(b"lavfi.astats."):
                    key, _, value = line.partition(b"=")
                    if key != f"lavfi.astats.{len(levels) + 1}.RMS_level".encode():
                        continue
                    db = float(value)
                    # A fixed noise floor keeps silence flat. Add a small treble
                    # tilt to compensate for the natural rolloff of most tracks.
                    level = (db + 60 + len(levels) * 0.4) / 46 if isfinite(db) else 0
                    levels.append(max(0.0, min(1.0, level)))
                    if len(levels) == BANDS and isfinite(timestamp):
                        if self.frames and timestamp < self.frames[-1][0]:
                            self.clear()
                        self.frames.append((timestamp, tuple(levels)))
                        timestamp = None
            except ValueError:
                # Drop malformed frames without ever stopping the pipe drain.
                timestamp = None
