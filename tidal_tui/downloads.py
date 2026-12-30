"""Lossless FLAC downloading, organization, tagging, and playlist export."""
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading

from mutagen.flac import FLAC, Picture
from PIL import Image
import requests

from .artwork import fetch_cover_data
from .service import FlacStream, Item

VALID_LAYOUTS = ("folders", "library")
VALID_QUALITIES = ("hi_res", "lossless")
_FLAC_MAGIC = b"fLaC"
_CHUNK_SIZE = 65536
_MAX_COMPONENT_BYTES = 180
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_FORBIDDEN_CHARS_RE = re.compile(r'[<>:"|?*]')
_WHITESPACE_RE = re.compile(r"\s+")


class _Cancelled(Exception):
    """Internal signal raised when a download is cancelled mid-transfer."""


def default_download_dir() -> Path:
    music_dir = os.environ.get("XDG_MUSIC_DIR")
    if music_dir:
        return Path(music_dir).expanduser() / "TIDAL"
    return Path.home() / "Music" / "TIDAL"


def config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "tidal-tui" / "config.json"


@dataclass
class DownloadConfig:
    download_dir: Path
    layout: str = "folders"
    quality: str = "hi_res"
    embed_cover: bool = True
    overwrite: bool = False

    def __post_init__(self):
        self.download_dir = Path(self.download_dir).expanduser()
        if self.layout not in VALID_LAYOUTS:
            raise ValueError(f"Invalid layout {self.layout!r}. Expected one of: {', '.join(VALID_LAYOUTS)}.")
        if self.quality not in VALID_QUALITIES:
            raise ValueError(f"Invalid quality {self.quality!r}. Expected one of: {', '.join(VALID_QUALITIES)}.")


def load_download_config(
    path: Path | str | None = None,
    download_dir: Path | str | None = None,
    layout: str | None = None,
    quality: str | None = None,
    embed_cover: bool | None = None,
    overwrite: bool | None = None,
) -> DownloadConfig:
    target = Path(path).expanduser() if path is not None else config_path()
    saved = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                saved = loaded
        except (OSError, json.JSONDecodeError):
            saved = {}

    resolved_dir = (
        download_dir
        if download_dir is not None
        else os.environ.get("TIDAL_TUI_DOWNLOAD_DIR")
        or saved.get("download_dir")
        or default_download_dir()
    )
    resolved_layout = (
        layout
        if layout is not None
        else os.environ.get("TIDAL_TUI_DOWNLOAD_LAYOUT")
        or saved.get("layout")
        or "folders"
    )
    resolved_quality = (
        quality
        if quality is not None
        else os.environ.get("TIDAL_TUI_DOWNLOAD_QUALITY")
        or saved.get("quality")
        or "hi_res"
    )
    resolved_cover = bool(embed_cover) if embed_cover is not None else bool(saved.get("embed_cover", True))
    resolved_overwrite = bool(overwrite) if overwrite is not None else False

    return DownloadConfig(
        download_dir=Path(resolved_dir).expanduser(),
        layout=str(resolved_layout),
        quality=str(resolved_quality),
        embed_cover=resolved_cover,
        overwrite=resolved_overwrite,
    )


def save_download_config(config: DownloadConfig, path: Path | str | None = None) -> Path:
    target = Path(path).expanduser() if path is not None else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "download_dir": str(config.download_dir),
        "layout": config.layout,
        "quality": config.quality,
        "embed_cover": config.embed_cover,
    }
    fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".config-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(temp_name, target)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return target


@dataclass
class DownloadContext:
    kind: str = "track"
    name: str = ""
    artist: str = ""
    index: int | None = None
    total: int | None = None


@dataclass
class DownloadResult:
    item: Item
    path: Path | None
    status: str
    error: str = ""
    audio_quality: str = ""
    bit_depth: int = 0
    sample_rate: int = 0


@dataclass
class BatchResult:
    context: DownloadContext
    results: list[DownloadResult]
    playlist_path: Path | None = None

    @property
    def downloaded(self) -> int:
        return sum(1 for r in self.results if r.status == "downloaded")

    @property
    def skipped(self) -> int:
        return sum(1 for r in self.results if r.status == "skipped")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "failed")

    @property
    def cancelled(self) -> int:
        return sum(1 for r in self.results if r.status == "cancelled")


def _truncate_utf8(text: str, max_bytes: int = _MAX_COMPONENT_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(". ")


def sanitize_name(value: str, fallback: str = "Unknown") -> str:
    text = str(value or "")
    text = _CONTROL_CHARS_RE.sub("", text)
    text = text.replace("/", " - ").replace("\\", " - ")
    text = _FORBIDDEN_CHARS_RE.sub("_", text)
    text = _WHITESPACE_RE.sub(" ", text).strip().strip(". ")
    if not text or text in (".", ".."):
        return fallback
    truncated = _truncate_utf8(text)
    if not truncated or truncated in (".", ".."):
        return fallback
    return truncated


def format_track_stem(
    item: Item,
    context: DownloadContext,
    include_artist: bool = False,
    use_context_index: bool = False,
) -> str:
    title = sanitize_name(item.title, "Untitled")
    artist = sanitize_name(item.artist, "") if item.artist else ""

    if use_context_index and context.index:
        width = max(2, len(str(context.total or 0)))
        prefix = f"{context.index:0{width}d}"
        stem = f"{prefix} - {artist} - {title}" if artist else f"{prefix} - {title}"
    elif not include_artist:
        if (item.disc_number > 1 or item.total_discs > 1) and item.track_number > 0:
            stem = f"{item.disc_number}-{item.track_number:02d} - {title}"
        elif item.track_number > 0:
            stem = f"{item.track_number:02d} - {title}"
        elif context.index and context.kind == "album":
            stem = f"{context.index:02d} - {title}"
        else:
            stem = title
    else:
        stem = f"{artist} - {title}" if artist else title

    return _truncate_utf8(stem) or "Untitled"


def resolve_track_path(item: Item, config: DownloadConfig, context: DownloadContext) -> Path:
    root = config.download_dir
    if config.layout == "library":
        artist_dir = sanitize_name(item.album_artist or item.artist, "Unknown Artist")
        album_dir = sanitize_name(item.album, "Singles")
        filename = f"{format_track_stem(item, context, include_artist=False, use_context_index=False)}.flac"
        target = root / "Library" / artist_dir / album_dir / filename
    else:
        if context.kind == "playlist":
            playlist_dir = sanitize_name(context.name, "Playlist")
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=True)}.flac"
            target = root / "Playlists" / playlist_dir / filename
        elif context.kind == "album":
            artist_dir = sanitize_name(context.artist or item.album_artist or item.artist, "Unknown Artist")
            album_dir = sanitize_name(context.name or item.album, "Unknown Album")
            filename = f"{format_track_stem(item, context, include_artist=False, use_context_index=False)}.flac"
            target = root / "Albums" / artist_dir / album_dir / filename
        elif context.kind == "artist":
            artist_dir = sanitize_name(context.name or item.artist, "Unknown Artist")
            album_dir = sanitize_name(item.album) if item.album else "Singles"
            filename = f"{format_track_stem(item, context, include_artist=False, use_context_index=False)}.flac"
            target = root / "Artists" / artist_dir / album_dir / filename
        elif context.kind == "favorites":
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=False)}.flac"
            target = root / "Favorites" / filename
        elif context.kind == "queue":
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=True)}.flac"
            target = root / "Queue" / filename
        else:
            filename = f"{format_track_stem(item, context, include_artist=True, use_context_index=False)}.flac"
            target = root / "Tracks" / filename

    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Resolved track path escapes download directory: {target}")
    return target


def resolve_m3u_path(config: DownloadConfig, context: DownloadContext) -> Path | None:
    if context.kind not in ("playlist", "favorites", "queue"):
        return None
    name = sanitize_name(context.name or context.kind.title(), context.kind.title())
    if config.layout == "library":
        return config.download_dir / "Playlists" / f"{name}.m3u8"
    if context.kind == "playlist":
        return config.download_dir / "Playlists" / name / f"{name}.m3u8"
    if context.kind == "favorites":
        return config.download_dir / "Favorites" / "Favorites.m3u8"
    return config.download_dir / "Queue" / "Queue.m3u8"


def _is_flac_file(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == _FLAC_MAGIC
    except OSError:
        return False


def inspect_existing_flac(path: Path) -> tuple[bool, str | None]:
    if not path.is_file() or not _is_flac_file(path):
        return False, None
    try:
        audio = FLAC(path)
        values = audio.get("tidal_track_id")
        track_id = str(values[0]) if values else None
        return True, track_id
    except Exception:
        return False, None


def pick_target_path(item: Item, config: DownloadConfig, context: DownloadContext) -> tuple[Path, bool]:
    base_target = resolve_track_path(item, config, context)
    is_valid, existing_id = inspect_existing_flac(base_target)
    if is_valid and (existing_id is None or existing_id == str(item.id)):
        return base_target, True
    if is_valid and existing_id != str(item.id):
        suffix = f" [{sanitize_name(item.id, 'track')}]"
        max_stem = max(1, _MAX_COMPONENT_BYTES - len(suffix.encode("utf-8")))
        alt_stem = _truncate_utf8(base_target.stem, max_stem) + suffix
        alt_target = base_target.with_name(f"{alt_stem}.flac")
        alt_valid, _ = inspect_existing_flac(alt_target)
        return alt_target, alt_valid
    return base_target, False


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".playlist-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return path


def _m3u_label(item: Item) -> str:
    return f"{item.artist} - {item.title}" if item.artist else item.title


def write_m3u8(m3u_path: Path, entries: list[tuple[Item, Path]], title: str = "") -> Path:
    lines = ["#EXTM3U"]
    if title:
        lines.append(f"#PLAYLIST:{title}")
    for item, track_path in entries:
        rel_path = Path(os.path.relpath(track_path, m3u_path.parent)).as_posix()
        lines.append(f"#EXTINF:{int(item.duration or 0)},{_m3u_label(item)}")
        lines.append(rel_path)
    return _atomic_write_text(m3u_path, "\n".join(lines) + "\n")


def append_to_m3u8(m3u_path: Path, item: Item, track_path: Path, title: str = "") -> Path:
    if not m3u_path.exists():
        return write_m3u8(m3u_path, [(item, track_path)], title=title)
    rel_path = Path(os.path.relpath(track_path, m3u_path.parent)).as_posix()
    existing = m3u_path.read_text(encoding="utf-8")
    existing_lines = existing.splitlines()
    if rel_path in existing_lines:
        return m3u_path
    if existing and not existing.endswith("\n"):
        existing += "\n"
    updated = f"{existing}#EXTINF:{int(item.duration or 0)},{_m3u_label(item)}\n{rel_path}\n"
    return _atomic_write_text(m3u_path, updated)


@lru_cache(maxsize=64)
def fetch_album_art(cover_url: str) -> bytes | None:
    if not cover_url:
        return None
    if cover_url.endswith("/640x640.jpg") and "resources.tidal.com" in cover_url:
        hi_res_url = cover_url.replace("/640x640.jpg", "/1280x1280.jpg")
        try:
            return fetch_cover_data(hi_res_url)
        except Exception:
            pass
    try:
        return fetch_cover_data(cover_url)
    except Exception:
        return None


def tag_flac(
    flac_path: Path,
    item: Item,
    stream: FlacStream | None = None,
    embed_cover: bool = True,
) -> None:
    audio = FLAC(flac_path)
    if item.title:
        audio["title"] = item.title
    artists = list(item.artists) if item.artists else ([item.artist] if item.artist else [])
    if artists:
        audio["artist"] = artists
    if item.album:
        audio["album"] = item.album
    if item.album_artist or item.artist:
        audio["albumartist"] = item.album_artist or item.artist
    if item.track_number > 0:
        audio["tracknumber"] = str(item.track_number)
    if item.total_tracks > 0:
        audio["tracktotal"] = str(item.total_tracks)
        audio["totaltracks"] = str(item.total_tracks)
    if item.disc_number > 0:
        audio["discnumber"] = str(item.disc_number)
    if item.total_discs > 0:
        audio["disctotal"] = str(item.total_discs)
        audio["totaldiscs"] = str(item.total_discs)
    if item.release_date:
        audio["date"] = item.release_date
    if item.isrc:
        audio["isrc"] = item.isrc
    if item.copyright:
        audio["copyright"] = item.copyright
    audio["tidal_track_id"] = str(item.id)

    if stream is not None:
        if stream.track_replay_gain is not None:
            audio["replaygain_track_gain"] = f"{stream.track_replay_gain:+.2f} dB"
        if stream.track_peak_amplitude is not None:
            audio["replaygain_track_peak"] = f"{stream.track_peak_amplitude:.6f}"
        if stream.album_replay_gain is not None:
            audio["replaygain_album_gain"] = f"{stream.album_replay_gain:+.2f} dB"
        if stream.album_peak_amplitude is not None:
            audio["replaygain_album_peak"] = f"{stream.album_peak_amplitude:.6f}"

    if embed_cover and item.cover_url:
        art = fetch_album_art(item.cover_url)
        if art:
            try:
                with Image.open(BytesIO(art)) as img:
                    width, height = img.size
                    fmt = (img.format or "JPEG").upper()
                picture = Picture()
                picture.type = 3
                picture.desc = "Front Cover"
                picture.mime = "image/png" if fmt == "PNG" else "image/jpeg"
                picture.width = width
                picture.height = height
                picture.depth = 24
                picture.data = art
                audio.clear_pictures()
                audio.add_picture(picture)
            except Exception:
                pass

    audio.save()


def _create_temp_file(directory: Path, prefix: str, suffix: str) -> Path:
    fd, name = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
    os.close(fd)
    return Path(name)


class Downloader:
    def __init__(self, service, config: DownloadConfig, session: requests.Session | None = None):
        self.service = service
        self.config = config
        self.session = session or requests.Session()

    @staticmethod
    def has_ffmpeg() -> bool:
        return shutil.which("ffmpeg") is not None

    @staticmethod
    def _remux_to_flac(raw_path: Path, flac_path: Path) -> None:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(raw_path),
                "-vn",
                "-map",
                "0:a:0",
                "-c:a",
                "flac",
                str(flac_path),
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            summary = detail[-1] if detail else f"exit code {proc.returncode}"
            raise RuntimeError(f"ffmpeg failed to remux stream to FLAC: {summary}")

    def _download_bts(
        self,
        url: str,
        dest: Path,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if not url.startswith("https://"):
            raise RuntimeError("TIDAL returned a non-HTTPS download URL.")
        downloaded = 0
        with self.session.get(url, stream=True, timeout=(5, 60)) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length", 0) or 0)
            with dest.open("wb") as handle:
                for chunk in response.iter_content(_CHUNK_SIZE):
                    if cancel_event is not None and cancel_event.is_set():
                        raise _Cancelled()
                    if not chunk:
                        continue
                    handle.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)

    def _download_mpd(
        self,
        urls: list[str],
        dest: Path,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        total_segments = len(urls)
        with dest.open("wb") as handle:
            for index, url in enumerate(urls, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    raise _Cancelled()
                if not url.startswith("https://"):
                    raise RuntimeError("TIDAL returned a non-HTTPS segment URL.")
                with self.session.get(url, stream=True, timeout=(5, 60)) as response:
                    response.raise_for_status()
                    for chunk in response.iter_content(_CHUNK_SIZE):
                        if cancel_event is not None and cancel_event.is_set():
                            raise _Cancelled()
                        if chunk:
                            handle.write(chunk)
                if on_progress is not None:
                    on_progress(index, total_segments)

    def download_track(
        self,
        item: Item,
        context: DownloadContext | None = None,
        stream: FlacStream | None = None,
        on_progress=None,
        cancel_event: threading.Event | None = None,
        update_playlist: bool = False,
    ) -> DownloadResult:
        ctx = context or DownloadContext()
        if cancel_event is not None and cancel_event.is_set():
            return DownloadResult(item, None, "cancelled")

        try:
            target_path, already_exists = pick_target_path(item, self.config, ctx)
            if already_exists and not self.config.overwrite:
                if update_playlist and self.config.layout == "library" and ctx.kind == "playlist":
                    m3u_path = resolve_m3u_path(self.config, ctx)
                    if m3u_path is not None:
                        append_to_m3u8(m3u_path, item, target_path, title=ctx.name)
                return DownloadResult(item, target_path, "skipped")

            resolved_stream = stream or self.service.flac_stream(
                item,
                quality=self.config.quality,
                allow_mpd=self.has_ffmpeg(),
            )
            if cancel_event is not None and cancel_event.is_set():
                return DownloadResult(item, None, "cancelled")

            target_path.parent.mkdir(parents=True, exist_ok=True)
            temp_files: list[Path] = []
            try:
                if resolved_stream.kind == "bts":
                    raw_path = _create_temp_file(target_path.parent, ".tidal-", ".part")
                    temp_files.append(raw_path)
                    self._download_bts(
                        resolved_stream.urls[0],
                        raw_path,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                    )
                    if _is_flac_file(raw_path):
                        temp_flac = raw_path
                    else:
                        if not self.has_ffmpeg():
                            raise RuntimeError(
                                "Downloaded stream is wrapped in a container that requires ffmpeg to save as .flac."
                            )
                        temp_flac = _create_temp_file(target_path.parent, ".tidal-", ".flac.part")
                        temp_files.append(temp_flac)
                        self._remux_to_flac(raw_path, temp_flac)
                elif resolved_stream.kind == "mpd":
                    if not self.has_ffmpeg():
                        raise RuntimeError(
                            "This track uses a DASH FLAC stream, which requires ffmpeg to save as .flac. "
                            "Install ffmpeg and retry."
                        )
                    raw_path = _create_temp_file(target_path.parent, ".tidal-", ".mp4.part")
                    temp_files.append(raw_path)
                    self._download_mpd(
                        resolved_stream.urls,
                        raw_path,
                        on_progress=on_progress,
                        cancel_event=cancel_event,
                    )
                    temp_flac = _create_temp_file(target_path.parent, ".tidal-", ".flac.part")
                    temp_files.append(temp_flac)
                    self._remux_to_flac(raw_path, temp_flac)
                else:
                    raise RuntimeError(f"Unsupported stream kind: {resolved_stream.kind}")

                if cancel_event is not None and cancel_event.is_set():
                    raise _Cancelled()

                if not _is_flac_file(temp_flac):
                    raise RuntimeError("Downloaded file is not a valid FLAC stream.")

                tag_flac(temp_flac, item, stream=resolved_stream, embed_cover=self.config.embed_cover)
                os.replace(temp_flac, target_path)
            finally:
                for path in temp_files:
                    path.unlink(missing_ok=True)

            if update_playlist and self.config.layout == "library" and ctx.kind == "playlist":
                m3u_path = resolve_m3u_path(self.config, ctx)
                if m3u_path is not None:
                    append_to_m3u8(m3u_path, item, target_path, title=ctx.name)

            return DownloadResult(
                item,
                target_path,
                "downloaded",
                audio_quality=resolved_stream.audio_quality,
                bit_depth=resolved_stream.bit_depth,
                sample_rate=resolved_stream.sample_rate,
            )
        except _Cancelled:
            return DownloadResult(item, None, "cancelled")
        except Exception as error:
            return DownloadResult(item, None, "failed", error=str(error))

    def download_collection(
        self,
        tracks: list[Item],
        context: DownloadContext,
        on_item_start=None,
        on_progress=None,
        on_item_done=None,
        cancel_event: threading.Event | None = None,
    ) -> BatchResult:
        results: list[DownloadResult] = []
        total = len(tracks)
        for index, track in enumerate(tracks, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break
            track_ctx = DownloadContext(
                kind=context.kind,
                name=context.name,
                artist=context.artist,
                index=index,
                total=total,
            )
            if on_item_start is not None:
                on_item_start(index, total, track)
            progress_cb = (
                (lambda done, size, i=index, t=total, tr=track: on_progress(i, t, tr, done, size))
                if on_progress is not None
                else None
            )
            result = self.download_track(
                track,
                context=track_ctx,
                on_progress=progress_cb,
                cancel_event=cancel_event,
                update_playlist=False,
            )
            results.append(result)
            if on_item_done is not None:
                on_item_done(index, total, result)

        playlist_path = None
        entries = [(r.item, r.path) for r in results if r.status in ("downloaded", "skipped") and r.path is not None]
        if entries:
            m3u_path = resolve_m3u_path(self.config, context)
            if m3u_path is not None:
                playlist_path = write_m3u8(m3u_path, entries, title=context.name)

        return BatchResult(context=context, results=results, playlist_path=playlist_path)
