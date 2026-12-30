"""One owned mpv process, controlled over a private Unix socket."""
import asyncio
import json
import shutil
import tempfile
from pathlib import Path

from .meter import METER_FILTER, Meter, meter_supported


class Player:
    AUDIO_MODES = {
        "standard": None,
        "background_noise": "lavfi=[highpass=f=120,lowpass=f=9000]",
        "cinematic": "lavfi=[bass=g=5,equalizer=f=3000:g=2,equalizer=f=10000:g=3]",
    }

    def __init__(self):
        self.process = None
        self.directory = None
        self.request_id = 0
        self.audio_mode = "standard"
        self.meter = Meter()
        self.meter_enabled = True
        self.meter_available = None
        self._reader = None

    def _filters(self):
        preset = self.AUDIO_MODES[self.audio_mode]
        meter = METER_FILTER if self.meter_enabled and self.meter_available else None
        return ",".join(filter(None, (preset, meter)))

    async def start(self):
        if self.process and self.process.returncode is None:
            return
        if not shutil.which("mpv"):
            raise RuntimeError("mpv is missing. Install it with: sudo pacman -S mpv")
        if self._reader:
            await self._reader
        if self.meter_enabled:
            self.meter_available = await asyncio.to_thread(meter_supported)
        if self.directory:
            self.directory.cleanup()
        self.directory = tempfile.TemporaryDirectory(prefix="tidal-tui-")
        self.socket = Path(self.directory.name) / "mpv.sock"
        self.process = await asyncio.create_subprocess_exec(
            "mpv", "--no-config", "--idle=yes", "--keep-open=yes", "--no-video", "--terminal=no",
            "--volume=60", f"--input-ipc-server={self.socket}", f"--af={self._filters()}",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        self._reader = asyncio.create_task(self.meter.read(self.process.stdout))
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
        self.meter.clear()
        await self.command("loadfile", url, "replace")
        await self.command("set_property", "pause", False)

    async def set_audio_mode(self, mode):
        """Change the listening preset without detaching the level meter."""
        if mode not in self.AUDIO_MODES:
            raise ValueError(f"Unknown audio mode: {mode}")
        await self.start()
        if mode != self.audio_mode:
            self.audio_mode = mode
            await self.command("af", "set", self._filters())

    async def set_meter(self, enabled):
        if enabled == self.meter_enabled:
            return
        self.meter_enabled = enabled
        self.meter.clear()
        if self.process and self.process.returncode is None:
            if enabled and self.meter_available is None:
                self.meter_available = await asyncio.to_thread(meter_supported)
            await self.command("af", "set", self._filters())

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self._reader:
            await self._reader
            self._reader = None
        self.meter.clear()
        if self.directory:
            self.directory.cleanup()
