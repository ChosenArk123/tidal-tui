"""One owned mpv process, controlled over a private Unix socket."""
import asyncio
import json
import shutil
import tempfile
from pathlib import Path


class Player:
    AUDIO_MODES = {
        "standard": None,
        "background_noise": "lavfi=[highpass=f=120,lowpass=f=9000]",
        "cinematic": "lavfi=[bass=g=5,equalizer=f=3000:g=2,equalizer=f=10000:g=3]",
        "slowed_reverb": "lavfi=[aecho=0.8:0.9:75|125|190:0.5|0.4|0.28,lowpass=f=10000]",
        "nightcore": "lavfi=[equalizer=f=4000:g=2.5,equalizer=f=10000:g=2]",
        "spatial_8d": "lavfi=[apulsator=hz=0.125:amount=0.85,extrastereo=m=1.8]",
    }
    AUDIO_MODE_PRESETS: dict[str, tuple[float, bool]] = {
        "standard": (1.0, True),
        "background_noise": (1.0, True),
        "cinematic": (1.0, True),
        "slowed_reverb": (0.9, False),
        "nightcore": (1.25, False),
        "spatial_8d": (1.0, True),
    }

    def __init__(self):
        self.process = None
        self.directory = None
        self.request_id = 0
        self.audio_mode = "standard"
        self.speed = 1.0
        self.pitch_correction = True

    async def start(self):
        if self.process and self.process.returncode is None:
            return
        if not shutil.which("mpv"):
            raise RuntimeError("mpv is missing. Install it with: sudo pacman -S mpv")
        if self.directory:
            self.directory.cleanup()
        self.directory = tempfile.TemporaryDirectory(prefix="tidal-tui-")
        self.socket = Path(self.directory.name) / "mpv.sock"
        self.process = await asyncio.create_subprocess_exec(
            "mpv", "--no-config", "--idle=yes", "--keep-open=yes", "--no-video", "--terminal=no",
            "--volume=60", f"--input-ipc-server={self.socket}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        for _ in range(100):
            if self.socket.exists():
                return
            if self.process.returncode is not None:
                break
            await asyncio.sleep(.02)
        await self.close()
        raise RuntimeError("mpv could not start.")

    async def command(self, *args):
        if not self.process or self.process.returncode is not None:
            return None
        writer = None
        try:
            async with asyncio.timeout(3):
                reader, writer = await asyncio.open_unix_connection(self.socket)
                self.request_id += 1
                request_id = self.request_id
                writer.write((json.dumps({"command": args, "request_id": request_id}) + "\n").encode())
                await writer.drain()
                while line := await reader.readline():
                    result = json.loads(line)
                    if result.get("request_id") == request_id:
                        if result.get("error", "success") != "success":
                            if args[0] == "get_property" and result["error"] == "property unavailable":
                                return None
                            raise RuntimeError("mpv could not complete the playback command.")
                        return result.get("data")
                raise RuntimeError("mpv closed its control connection.")
        finally:
            if writer is not None:
                writer.close()

    async def play(self, url):
        await self.start()
        await self.command("loadfile", url, "replace")
        await self.command("set_property", "pause", False)

    async def set_audio_mode(self, mode):
        if mode not in self.AUDIO_MODES:
            raise ValueError(f"Unknown audio mode: {mode}")
        await self.start()
        default_speed, pitch_correction = self.AUDIO_MODE_PRESETS[mode]
        await self.command("af", "set", self.AUDIO_MODES[mode] or "")
        await self.command("set_property", "audio-pitch-correction", pitch_correction)
        await self.command("set_property", "speed", default_speed)
        self.audio_mode = mode
        self.speed = default_speed
        self.pitch_correction = pitch_correction

    async def set_speed(self, speed: float, *, pitch_correction: bool | None = None):
        clamped = round(max(0.5, min(2.0, float(speed))), 2)
        await self.start()
        await self.command("set_property", "speed", clamped)
        if pitch_correction is not None:
            await self.command("set_property", "audio-pitch-correction", bool(pitch_correction))
            self.pitch_correction = bool(pitch_correction)
        self.speed = clamped

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.directory:
            self.directory.cleanup()
