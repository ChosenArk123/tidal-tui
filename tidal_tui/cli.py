"""Command-line interface for tidal-tui and batch FLAC downloads."""
import argparse
import re
import signal
import sys
import threading
from urllib.parse import urlsplit

from .downloads import (
    BatchResult,
    DownloadContext,
    DownloadResult,
    Downloader,
    VALID_LAYOUTS,
    VALID_QUALITIES,
    config_path,
    load_download_config,
    save_download_config,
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
    return parser


def _print_result(result: DownloadResult, out, prefix: str = "") -> None:
    label = f"{result.item.artist} - {result.item.title}" if result.item.artist else result.item.title
    tag = f"{prefix} " if prefix else ""
    if result.status == "downloaded":
        print(f"{tag}[downloaded] {label} -> {result.path}", file=out)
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


def run_config_cli(args, config_file=None, stream=None) -> int:
    out = stream or sys.stdout
    target_path = config_file if config_file is not None else config_path()
    current = load_download_config(path=target_path)
    download_dir = getattr(args, "download_dir", None)
    layout = getattr(args, "layout", None)
    quality = getattr(args, "quality", None)
    embed_cover = getattr(args, "embed_cover", None)

    changed = any(value is not None for value in (download_dir, layout, quality, embed_cover))
    if changed:
        current = load_download_config(
            path=target_path,
            download_dir=download_dir,
            layout=layout,
            quality=quality,
            embed_cover=embed_cover,
        )
        save_download_config(current, path=target_path)
        print(f"Saved config to {target_path}", file=out)

    print(f"download_dir: {current.download_dir}", file=out)
    print(f"layout:       {current.layout}", file=out)
    print(f"quality:      {current.quality}", file=out)
    print(f"embed_cover:  {current.embed_cover}", file=out)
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
        total_failed += batch.failed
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
    finally:
        if install_signal and prev_handler is not None:
            signal.signal(signal.SIGINT, prev_handler)

    if cancel_event.is_set() and total_cancelled == 0:
        total_cancelled = 1
    return 0 if total_failed == 0 and total_cancelled == 0 else 1


def main(argv=None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "download":
        sys.exit(run_download_cli(args))
    if args.command == "config":
        sys.exit(run_config_cli(args))

    from .app import TidalApp

    cfg = load_download_config(
        download_dir=args.download_dir,
        layout=args.layout,
        quality=args.quality,
    )
    TidalApp(demo=args.demo, download_config=cfg).run()
