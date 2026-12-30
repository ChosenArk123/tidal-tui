"""Command-line interface for tidal-tui and batch FLAC downloads."""
import argparse
import re
import signal
import sys
import threading
from urllib.parse import urlsplit

from .downloads import (
    VALID_LAYOUTS,
    VALID_QUALITIES,
    BatchResult,
    DownloadContext,
    Downloader,
    DownloadResult,
    config_path,
    load_download_config,
    save_download_config,
)
from .echo_sync import (
    EchoSynchronizer,
    detect_echo_nano,
    discover_device_playlists,
    install_systemd_service,
    load_echo_sync_config,
    save_echo_sync_config,
    uninstall_systemd_service,
    watch_echo_nano,
)
from .service import Service

_TIDAL_HOSTS = {"tidal.com", "www.tidal.com", "listen.tidal.com"}
_URL_PATH_RE = re.compile(r"^/(?:browse/)?(track|album|playlist|artist)/([^/]+)$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def parse_tidal_url(text: str) -> tuple[str, str] | None:
    if not text:
        return None
    parts = urlsplit(text.strip())
    if parts.scheme not in ("http", "https") or parts.netloc.lower() not in _TIDAL_HOSTS:
        return None
    match = _URL_PATH_RE.match(parts.path.rstrip("/"))
    if not match:
        return None
    return match.group(1), match.group(2)


def _add_shared_config_args(parser: argparse.ArgumentParser, use_suppress: bool = False) -> None:
    default = argparse.SUPPRESS if use_suppress else None
    parser.add_argument(
        "-o",
        "--download-dir",
        default=default,
        help="Directory where FLAC files and playlists are saved",
    )
    parser.add_argument(
        "--layout",
        choices=VALID_LAYOUTS,
        default=default,
        help="Organization layout: 'folders' (by playlist/album/favorites) or 'library' (Artist/Album + .m3u8)",
    )
    parser.add_argument(
        "--quality",
        choices=VALID_QUALITIES,
        default=default,
        help="Preferred FLAC quality: 'hi_res' (with lossless fallback) or 'lossless'",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tidal-tui",
        description="TIDAL terminal player and lossless FLAC downloader for Linux",
    )
    parser.add_argument("--demo", action="store_true", help="Explore offline with simulated playback")
    _add_shared_config_args(parser, use_suppress=False)

    subparsers = parser.add_subparsers(dest="command")

    dl = subparsers.add_parser("download", help="Download tracks, albums, artists, playlists, or favorites as FLAC")
    dl.add_argument(
        "target",
        choices=("track", "album", "artist", "playlist", "playlists", "favorites", "url"),
        help="What to download",
    )
    dl.add_argument("query", nargs="?", default="", help="Name, ID, or TIDAL URL for the target")
    _add_shared_config_args(dl, use_suppress=True)
    dl.add_argument("--all", action="store_true", help="Download all playlists (with target 'playlist')")
    dl.add_argument("--no-cover", action="store_true", help="Do not embed album cover art in FLAC tags")
    dl.add_argument("--overwrite", action="store_true", help="Re-download and overwrite existing FLAC files")
    dl.add_argument("--login", action="store_true", help="Run browser OAuth login if no saved session is found")

    cfg = subparsers.add_parser("config", help="View or save default download settings")
    _add_shared_config_args(cfg, use_suppress=True)
    cover_group = cfg.add_mutually_exclusive_group()
    cover_group.add_argument(
        "--embed-cover",
        dest="embed_cover",
        action="store_true",
        default=None,
        help="Embed album artwork in downloaded FLAC files",
    )
    cover_group.add_argument(
        "--no-cover",
        "--no-embed-cover",
        dest="embed_cover",
        action="store_false",
        default=None,
        help="Disable embedding album artwork in downloaded FLAC files",
    )
    cfg.add_argument("--echo-sd-label", default=None, help="SD card volume label for Echo Nano sync")
    cfg.add_argument("--echo-internal-label", default=None, help="Internal storage volume label for Echo Nano sync")
    auto_group = cfg.add_mutually_exclusive_group()
    auto_group.add_argument(
        "--echo-auto-sync",
        dest="echo_auto_sync",
        action="store_true",
        default=None,
        help="Automatically sync playlists on Echo Nano plug-in without prompting",
    )
    auto_group.add_argument(
        "--no-echo-auto-sync",
        dest="echo_auto_sync",
        action="store_false",
        default=None,
        help="Prompt with a desktop notification before syncing on plug-in",
    )
    fav_group = cfg.add_mutually_exclusive_group()
    fav_group.add_argument(
        "--echo-include-favorites",
        dest="echo_include_favorites",
        action="store_true",
        default=None,
        help="Include TIDAL Favorites as Favorites.m3u when syncing Echo Nano",
    )
    fav_group.add_argument(
        "--no-echo-include-favorites",
        dest="echo_include_favorites",
        action="store_false",
        default=None,
        help="Exclude TIDAL Favorites when syncing Echo Nano",
    )
    existing_group = cfg.add_mutually_exclusive_group()
    existing_group.add_argument(
        "--echo-existing-only",
        dest="echo_existing_only",
        action="store_true",
        default=None,
        help="Sync only playlists that already have a .m3u file on the Echo Nano (default)",
    )
    existing_group.add_argument(
        "--no-echo-existing-only",
        dest="echo_existing_only",
        action="store_false",
        default=None,
        help="Sync all TIDAL playlists to the Echo Nano by default",
    )

    sync = subparsers.add_parser("sync", help="Sync TIDAL playlists to Echo Nano and its SD card")
    sync.add_argument(
        "sync_action",
        choices=("run", "status", "watch", "install-service", "uninstall-service", "guide"),
        nargs="?",
        default="run",
        help="Action to perform (default: run; use 'guide' for a quick command cheat sheet)",
    )
    sync.add_argument("--dry-run", action="store_true", help="Show planned changes without writing to the device")
    sync.add_argument(
        "--all",
        action="store_true",
        help="Sync all TIDAL playlists instead of only playlists already on the Echo Nano",
    )
    sync.add_argument("--playlist", action="append", default=None, help="Specific playlist name or UUID to sync (repeatable)")
    sync.add_argument(
        "--include-favorites",
        action="store_true",
        default=None,
        help="Also sync TIDAL Favorites as Favorites.m3u",
    )
    sync.add_argument("--sd-mount", default=None, help="Override path to the Echo Nano SD card mount")
    sync.add_argument("--internal-mount", default=None, help="Override path to the Echo Nano internal storage mount")
    sync.add_argument("--sd-label", default=None, help="Override expected SD card filesystem label (default: MUSIC)")
    sync.add_argument("--internal-label", default=None, help="Override expected internal filesystem label (default: ECHO NANO)")
    sync.add_argument("--quality", choices=VALID_QUALITIES, default=None, help="Preferred FLAC quality")
    sync.add_argument("--no-cover", action="store_true", help="Do not embed album cover art in synced FLAC files")
    sync.add_argument("--login", action="store_true", help="Run browser OAuth login if no saved session is found")
    sync.add_argument("--auto", action="store_true", help="Auto-sync on plug-in without prompting (watch / install-service)")
    sync.add_argument("--interval", type=float, default=3.0, help="Fallback polling interval in seconds for watch")
    sync.add_argument("--once", action="store_true", help="Run a single detection/prompt cycle in watch mode")
    return parser


def _print_result(result: DownloadResult, out, prefix: str = "") -> None:
    label = f"{result.item.artist} - {result.item.title}" if result.item.artist else result.item.title
    tag = f"{prefix} " if prefix else ""
    if result.status == "downloaded":
        resolution = f"{result.bit_depth}-bit / {result.sample_rate / 1000:g} kHz"
        print(f"{tag}[downloaded] {label} ({resolution}) -> {result.path}", file=out)
    elif result.status == "skipped":
        print(f"{tag}[skipped]    {label} (already exists: {result.path})", file=out)
    elif result.status == "cancelled":
        print(f"{tag}[cancelled]  {label}", file=out)
    else:
        print(f"{tag}[failed]     {label}: {result.error}", file=out)


def _print_batch_summary(batch: BatchResult, out) -> None:
    heading = batch.context.name or batch.context.kind.title()
    print(
        f"Summary ({heading}): {batch.downloaded} downloaded, "
        f"{batch.skipped} skipped, {batch.failed} failed"
        + (f", {batch.cancelled} cancelled" if batch.cancelled else ""),
        file=out,
    )
    if batch.playlist_path is not None:
        print(f"Playlist file: {batch.playlist_path}", file=out)
    if batch.playlist_error:
        print(batch.playlist_error, file=out)


def run_config_cli(args, config_file=None, stream=None) -> int:
    out = stream or sys.stdout
    target_path = config_file if config_file is not None else config_path()
    current = load_download_config(path=target_path)
    echo_current = load_echo_sync_config(path=target_path)
    download_dir = getattr(args, "download_dir", None)
    layout = getattr(args, "layout", None)
    quality = getattr(args, "quality", None)
    embed_cover = getattr(args, "embed_cover", None)

    echo_sd_label = getattr(args, "echo_sd_label", None)
    echo_internal_label = getattr(args, "echo_internal_label", None)
    echo_auto_sync = getattr(args, "echo_auto_sync", None)
    echo_include_favorites = getattr(args, "echo_include_favorites", None)
    echo_existing_only = getattr(args, "echo_existing_only", None)

    dl_changed = any(value is not None for value in (download_dir, layout, quality, embed_cover))
    echo_changed = any(
        value is not None
        for value in (echo_sd_label, echo_internal_label, echo_auto_sync, echo_include_favorites, echo_existing_only)
    )
    if dl_changed:
        current = load_download_config(
            path=target_path,
            download_dir=download_dir,
            layout=layout,
            quality=quality,
            embed_cover=embed_cover,
        )
        save_download_config(current, path=target_path)
    if echo_changed:
        echo_current = load_echo_sync_config(
            path=target_path,
            sd_label=echo_sd_label,
            internal_label=echo_internal_label,
            auto_sync=echo_auto_sync,
            include_favorites=echo_include_favorites,
            existing_only=echo_existing_only,
        )
        save_echo_sync_config(echo_current, path=target_path)
    if dl_changed or echo_changed:
        print(f"Saved config to {target_path}", file=out)

    print(f"download_dir: {current.download_dir}", file=out)
    print(f"layout:       {current.layout}", file=out)
    print(f"quality:      {current.quality}", file=out)
    print(f"embed_cover:  {current.embed_cover}", file=out)
    print(f"echo_sd_label:          {echo_current.sd_label}", file=out)
    print(f"echo_internal_label:    {echo_current.internal_label}", file=out)
    print(f"echo_existing_only:     {echo_current.existing_only}", file=out)
    print(f"echo_auto_sync:         {echo_current.auto_sync}", file=out)
    print(f"echo_include_favorites: {echo_current.include_favorites}", file=out)
    print(f"config_file:  {target_path}", file=out)
    return 0


def _ensure_authenticated(service, allow_login: bool, out) -> bool:
    try:
        if service.restore():
            return True
    except Exception as error:
        print(f"Could not restore saved TIDAL session: {error}", file=out)
    if allow_login:
        try:
            service.login(lambda url: print(f"Open in browser to sign in:\n{url}", file=out))
            return bool(getattr(service, "ready", False))
        except Exception as error:
            print(f"Login failed: {error}", file=out)
            return False
    print("Not signed in to TIDAL. Run `tidal-tui` and press L to connect, or pass --login.", file=out)
    return False


def _resolve_playlist(service, query: str, out):
    parsed = parse_tidal_url(query)
    if parsed and parsed[0] == "playlist":
        return service.get_playlist(parsed[1])
    if _UUID_RE.match(query.strip()):
        return service.get_playlist(query.strip())
    playlists = service.browse("playlists")
    needle = query.strip().casefold()
    exact = [p for p in playlists if p.title.casefold() == needle]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        print(f"Multiple playlists match '{query}':", file=out)
        for p in exact:
            print(f"  - {p.title} ({p.id})", file=out)
        return None
    partial = [p for p in playlists if needle in p.title.casefold()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        print(f"Multiple playlists match '{query}':", file=out)
        for p in partial:
            print(f"  - {p.title} ({p.id})", file=out)
        return None
    print(f"No playlist found matching '{query}'.", file=out)
    return None


def _resolve_album(service, query: str, out):
    parsed = parse_tidal_url(query)
    if parsed and parsed[0] == "album":
        return service.get_album(parsed[1])
    if query.strip().isdigit():
        return service.get_album(query.strip())
    results = service.browse("search", f"@al {query.strip()}")
    if not results:
        print(f"No album found matching '{query}'.", file=out)
        return None
    return results[0]


def _resolve_artist(service, query: str, out):
    parsed = parse_tidal_url(query)
    if parsed and parsed[0] == "artist":
        return service.get_artist(parsed[1])
    if query.strip().isdigit():
        return service.get_artist(query.strip())
    results = service.browse("search", f"@a {query.strip()}")
    if not results:
        print(f"No artist found matching '{query}'.", file=out)
        return None
    return results[0]


def _resolve_track(service, query: str, out):
    parsed = parse_tidal_url(query)
    if parsed and parsed[0] == "track":
        return service.get_track(parsed[1])
    if query.strip().isdigit():
        return service.get_track(query.strip())
    results = [item for item in service.browse("search", query.strip()) if item.kind == "track"]
    if not results:
        print(f"No track found matching '{query}'.", file=out)
        return None
    return results[0]


def run_download_cli(args, service=None, config_file=None, stream=None) -> int:
    out = stream or sys.stdout
    cfg = load_download_config(
        path=config_file,
        download_dir=getattr(args, "download_dir", None),
        layout=getattr(args, "layout", None),
        quality=getattr(args, "quality", None),
        embed_cover=False if getattr(args, "no_cover", False) else None,
        overwrite=True if getattr(args, "overwrite", False) else None,
    )
    svc = service or Service()
    if not _ensure_authenticated(svc, bool(getattr(args, "login", False)), out):
        return 1

    downloader = Downloader(svc, cfg)
    cancel_event = threading.Event()
    target = args.target
    query = (getattr(args, "query", "") or "").strip()

    prev_handler = None
    install_signal = threading.current_thread() is threading.main_thread()
    if install_signal:
        prev_handler = signal.getsignal(signal.SIGINT)

        def _handle_sigint(signum, frame):
            cancel_event.set()
            print("\nCancelling downloads and cleaning up temporary files…", file=out)

        signal.signal(signal.SIGINT, _handle_sigint)

    total_failed = 0
    total_cancelled = 0

    def _run_batch(tracks, context: DownloadContext):
        nonlocal total_failed, total_cancelled
        if not tracks:
            print(f"No tracks found for {context.name or context.kind}.", file=out)
            return
        print(f"Downloading {len(tracks)} track(s) for '{context.name or context.kind}' ({cfg.layout} layout) -> {cfg.download_dir}", file=out)
        batch = downloader.download_collection(
            tracks,
            context,
            on_item_done=lambda idx, total, res: _print_result(res, out, prefix=f"[{idx}/{total}]"),
            cancel_event=cancel_event,
        )
        _print_batch_summary(batch, out)
        total_failed += batch.failed + bool(batch.playlist_error)
        total_cancelled += batch.cancelled

    def _run_single(track):
        nonlocal total_failed, total_cancelled
        result = downloader.download_track(track, context=DownloadContext(kind="track", name=""), cancel_event=cancel_event)
        _print_result(result, out)
        if result.status == "failed":
            total_failed += 1
        elif result.status == "cancelled":
            total_cancelled += 1

    try:
        if target == "url":
            parsed = parse_tidal_url(query)
            if not parsed:
                print(f"Invalid or unsupported TIDAL URL: {query!r}", file=out)
                return 1
            target, query = parsed[0], query

        if target == "favorites":
            _run_batch(svc.browse("favorites"), DownloadContext(kind="favorites", name="Favorites"))
        elif target == "playlists" or (target == "playlist" and getattr(args, "all", False)):
            playlists = svc.browse("playlists")
            if not playlists:
                print("No playlists found.", file=out)
                return 0
            for playlist in playlists:
                if cancel_event.is_set():
                    total_cancelled += 1
                    break
                tracks = svc.browse("playlist", item=playlist)
                _run_batch(tracks, DownloadContext(kind="playlist", name=playlist.title))
        elif target == "playlist":
            if not query:
                print("Please specify a playlist name, UUID, or URL (or use --all).", file=out)
                return 1
            playlist = _resolve_playlist(svc, query, out)
            if playlist is None:
                return 1
            _run_batch(svc.browse("playlist", item=playlist), DownloadContext(kind="playlist", name=playlist.title))
        elif target == "album":
            if not query:
                print("Please specify an album name, ID, or URL.", file=out)
                return 1
            album = _resolve_album(svc, query, out)
            if album is None:
                return 1
            _run_batch(
                svc.browse("album", item=album),
                DownloadContext(kind="album", name=album.title, artist=album.artist),
            )
        elif target == "artist":
            if not query:
                print("Please specify an artist name, ID, or URL.", file=out)
                return 1
            artist = _resolve_artist(svc, query, out)
            if artist is None:
                return 1
            _run_batch(svc.browse("artist", item=artist), DownloadContext(kind="artist", name=artist.title))
        elif target == "track":
            if not query:
                print("Please specify a track name, ID, or URL.", file=out)
                return 1
            track = _resolve_track(svc, query, out)
            if track is None:
                return 1
            _run_single(track)
    except KeyboardInterrupt:
        cancel_event.set()
        total_cancelled += 1
        print("\nDownload cancelled.", file=out)
    except Exception as error:
        # Keep transport details and signed URLs out of the CLI.
        detail = str(error) if isinstance(error, RuntimeError) else "Check the target, connection, and TIDAL login."
        print(f"Download failed. {detail}", file=out)
        return 1
    finally:
        if install_signal and prev_handler is not None:
            signal.signal(signal.SIGINT, prev_handler)

    if cancel_event.is_set() and total_cancelled == 0:
        total_cancelled = 1
    return 0 if total_failed == 0 and total_cancelled == 0 else 1


def format_sync_guide() -> str:
    return (
        "Echo Nano & SD Card (MUSIC) Sync Guide\n"
        "======================================\n\n"
        "Check what's connected & what playlists are on the Nano:\n"
        "  tidal-tui sync status\n\n"
        "Preview changes without writing to the SD card:\n"
        "  tidal-tui sync --dry-run\n\n"
        "Sync playlists already on the Echo Nano (default):\n"
        "  tidal-tui sync\n\n"
        "Sync specific playlist(s) (even if not on the Nano yet):\n"
        '  tidal-tui sync --playlist "80s radio" --playlist "her"\n\n'
        "Sync every TIDAL playlist (or include Favorites):\n"
        "  tidal-tui sync --all\n"
        "  tidal-tui sync --include-favorites\n\n"
        "Use standard 16-bit lossless instead of Hi-Res to save space:\n"
        "  tidal-tui sync --quality lossless\n\n"
        "Auto-detect when plugged in (desktop notification prompt or auto):\n"
        "  tidal-tui sync watch\n"
        "  tidal-tui sync watch --auto\n\n"
        "Run the plug-in watcher automatically in the background:\n"
        "  tidal-tui sync install-service          # prompt via notification\n"
        "  tidal-tui sync install-service --auto   # sync immediately on plug-in\n"
        "  tidal-tui sync uninstall-service\n\n"
        "View or change saved defaults:\n"
        "  tidal-tui config\n"
        "  tidal-tui config --quality lossless --no-echo-auto-sync\n"
        "  tidal-tui config --echo-existing-only   # or --no-echo-existing-only\n\n"
        "In the TUI:\n"
        "  Y       Review & sync playlists to the connected Echo Nano\n"
        "  Ctrl+X  Cancel an active sync or download\n"
        "  O       Toggle local download layout (folders / library)\n"
    )


def run_sync_cli(args, service=None, config_file=None, stream=None) -> int:
    out = stream or sys.stdout
    action = getattr(args, "sync_action", "run") or "run"
    if action == "guide":
        print(format_sync_guide(), file=out, end="")
        return 0
    echo_cfg = load_echo_sync_config(
        path=config_file,
        sd_mount=getattr(args, "sd_mount", None),
        internal_mount=getattr(args, "internal_mount", None),
        sd_label=getattr(args, "sd_label", None),
        internal_label=getattr(args, "internal_label", None),
        quality=getattr(args, "quality", None),
        embed_cover=False if getattr(args, "no_cover", False) else None,
        include_favorites=getattr(args, "include_favorites", None),
    )

    if action == "status":
        device = detect_echo_nano(echo_cfg)
        if not device.connected:
            print("No Echo Nano detected.", file=out)
            return 1
        print("Echo Nano detected:", file=out)
        for vol in device.volumes:
            target_tag = " [sync target]" if vol == device.target_volume else " [scan only]"
            print(f"  - {vol.role}: {vol.display_name} -> {vol.mount_point}{target_tag}", file=out)
        on_device = discover_device_playlists(device, echo_cfg)
        if on_device:
            names = ", ".join(p.stem for p in on_device.values())
            print(f"Playlists on device ({len(on_device)}): {names}", file=out)
        else:
            print("Playlists on device (0): none found (use --playlist or --all to sync)", file=out)
        return 0

    if action == "install-service":
        unit = install_systemd_service(auto_sync=bool(getattr(args, "auto", False)))
        mode = "auto-sync" if getattr(args, "auto", False) else "prompt on plug-in"
        print(f"Installed systemd user service ({mode}): {unit}", file=out)
        return 0

    if action == "uninstall-service":
        removed = uninstall_systemd_service()
        print("Removed systemd user service." if removed else "Systemd user service was not installed.", file=out)
        return 0

    if action == "watch":
        stop_event = threading.Event()
        prev_handler = None
        install_signal = threading.current_thread() is threading.main_thread()
        if install_signal:
            prev_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, lambda *_: stop_event.set())
        try:
            use_auto = True if getattr(args, "auto", False) else None
            mode_label = "auto-sync" if (echo_cfg.auto_sync if use_auto is None else use_auto) else "notify prompt"
            print(f"Watching for Echo Nano ({mode_label})… Press Ctrl+C to stop.", file=out)
            return watch_echo_nano(
                echo_cfg,
                auto_sync=use_auto,
                interval=float(getattr(args, "interval", 3.0)),
                once=bool(getattr(args, "once", False)),
                stop_event=stop_event,
            )
        finally:
            if install_signal and prev_handler is not None:
                signal.signal(signal.SIGINT, prev_handler)

    device = detect_echo_nano(echo_cfg)
    if not device.connected:
        print(
            f"No Echo Nano detected (looking for SD label '{echo_cfg.sd_label}' "
            f"or internal label '{echo_cfg.internal_label}').",
            file=out,
        )
        return 1

    svc = service or Service()
    if not _ensure_authenticated(svc, bool(getattr(args, "login", False)), out):
        return 1

    cancel_event = threading.Event()
    prev_handler = None
    install_signal = threading.current_thread() is threading.main_thread()
    if install_signal:
        prev_handler = signal.getsignal(signal.SIGINT)

        def _handle_sigint(signum, frame):
            cancel_event.set()
            print("\nCancelling Echo Nano sync and cleaning up temporary files…", file=out)

        signal.signal(signal.SIGINT, _handle_sigint)

    try:
        synchronizer = EchoSynchronizer(svc, echo_cfg)
        report = synchronizer.sync(
            device,
            dry_run=bool(getattr(args, "dry_run", False)),
            playlist_names=getattr(args, "playlist", None),
            include_favorites=getattr(args, "include_favorites", None),
            existing_only=False if getattr(args, "all", False) else None,
            on_progress=lambda msg: print(msg, file=out),
            cancel_event=cancel_event,
        )
    except Exception as error:
        detail = str(error) if isinstance(error, RuntimeError) else "Check the device mount, connection, and TIDAL login."
        print(f"Sync failed. {detail}", file=out)
        return 1
    finally:
        if install_signal and prev_handler is not None:
            signal.signal(signal.SIGINT, prev_handler)

    for pl in report.playlists:
        count_label = f"{pl.would_download} to download" if report.dry_run else f"{pl.downloaded} downloaded"
        line = f"  [{pl.name}] {count_label}, {pl.reused} reused"
        if pl.failed:
            line += f", {pl.failed} failed"
        if pl.cancelled:
            line += f", {pl.cancelled} cancelled"
        if pl.m3u_path is not None:
            line += f" -> {pl.m3u_path}"
        print(line, file=out)
        if pl.warning:
            print(f"    warning: {pl.warning}", file=out)
        for err in pl.errors:
            print(f"    error: {err}", file=out)

    print(report.summary_line, file=out)
    return 0 if report.failed == 0 and not report.cancelled else 1


def main(argv=None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "download":
        sys.exit(run_download_cli(args))
    if args.command == "config":
        sys.exit(run_config_cli(args))
    if args.command == "sync":
        sys.exit(run_sync_cli(args))

    from .app import TidalApp

    cfg = load_download_config(
        download_dir=args.download_dir,
        layout=args.layout,
        quality=args.quality,
    )
    TidalApp(demo=args.demo, download_config=cfg).run()
