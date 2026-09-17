"""One owned mpv process, controlled over a private Unix socket."""
import asyncio
import json
from pathlib import Path
import shutil
import tempfile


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
        """Replace mpv's audio filter chain with a named listening preset."""
        if mode not in self.AUDIO_MODES:
            raise ValueError(f"Unknown audio mode: {mode}")
        await self.start()
        if self.AUDIO_MODES[mode] is None:
            # Current mpv releases reject `af clr` over JSON IPC. An empty
            # filter list is the supported way to restore unprocessed audio.
            await self.command("af", "set", "")
        else:
            await self.command("af", "set", self.AUDIO_MODES[mode])

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.directory:
            self.directory.cleanup()
