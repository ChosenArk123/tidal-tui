from io import StringIO
from pathlib import Path

import pytest

from tests.test_downloads import FakeSession, make_minimal_flac
from tidal_tui.cli import (
    build_parser,
    parse_tidal_url,
    run_config_cli,
    run_download_cli,
)
from tidal_tui.downloads import load_download_config
from tidal_tui.service import FlacStream, Item


class FakeCliService:
    def __init__(self, ready=True):
        self.ready = ready
        self.demo = False
        self.tracks = [
            Item("1", "Weightless", "Marconi Union", "Ambient Transmissions", 489, track_number=1),
            Item("2", "Open Eye Signal", "Jon Hopkins", "Immunity", 473, track_number=1),
        ]
        self.playlists = [
            Item("p1-uuid", "Focus Mix", kind="playlist"),
            Item("p2-uuid", "Focus Chill", kind="playlist"),
            Item("p3-uuid", "Night Drive", kind="playlist"),
        ]
        self.album = Item("900", "Immunity", "Jon Hopkins", kind="album")
        self.artist = Item("800", "Jon Hopkins", kind="artist")

    def restore(self):
        return self.ready

    def login(self, display):
        display("https://link.tidal.com/EXAMPLE")
        self.ready = True

    def browse(self, view, query="", item=None):
        if view == "favorites":
            return list(self.tracks)
        if view == "playlists":
            return list(self.playlists)
        if view == "playlist":
            return [self.tracks[0]] if item.id != "p3-uuid" else [self.tracks[1]]
        if view == "album":
            return [self.tracks[1]]
        if view == "artist":
            return [self.tracks[1]]
        if view == "search":
            if query.startswith("@al "):
                return [self.album]
            if query.startswith("@a "):
                return [self.artist]
            return [self.tracks[0]]
        return []

    def get_playlist(self, pid):
        return next(p for p in self.playlists if p.id == pid)

    def get_album(self, aid):
        return self.album

    def get_artist(self, aid):
        return self.artist

    def get_track(self, tid):
        return self.tracks[0]

    def flac_stream(self, item, quality="hi_res", allow_mpd=True):
        return FlacStream(
            kind="bts",
            urls=[f"https://cdn.example.test/{item.id}.flac"],
            codec="FLAC",
            audio_quality="LOSSLESS",
        )


@pytest.mark.parametrize("url,expected", [
    ("https://tidal.com/browse/track/12345", ("track", "12345")),
    ("https://listen.tidal.com/album/67890?u", ("album", "67890")),
    ("https://www.tidal.com/playlist/12345678-1234-1234-1234-123456789abc/", ("playlist", "12345678-1234-1234-1234-123456789abc")),
    ("https://tidal.com/artist/42", ("artist", "42")),
    ("https://example.com/track/123", None),
    ("not-a-url", None),
])
def test_parse_tidal_url(url, expected):
    assert parse_tidal_url(url) == expected


def test_config_cli_saves_and_prints(tmp_path):
    cfg_file = tmp_path / "config.json"
    parser = build_parser()
    out = StringIO()
    args = parser.parse_args([
        "config",
        "--download-dir", str(tmp_path / "FLACs"),
        "--layout", "library",
        "--quality", "lossless",
        "--no-cover",
    ])
    assert run_config_cli(args, config_file=cfg_file, stream=out) == 0
    saved = load_download_config(path=cfg_file)
    assert saved.download_dir == tmp_path / "FLACs"
    assert saved.layout == "library"
    assert saved.quality == "lossless"
    assert saved.embed_cover is False
    assert "layout:       library" in out.getvalue()

    show_out = StringIO()
    assert run_config_cli(parser.parse_args(["config"]), config_file=cfg_file, stream=show_out) == 0
    assert str(tmp_path / "FLACs") in show_out.getvalue()


def test_download_cli_targets_and_errors(tmp_path, monkeypatch):
    flac_bytes = make_minimal_flac()
    fake_session = FakeSession({
        "https://cdn.example.test/1.flac": flac_bytes,
        "https://cdn.example.test/2.flac": flac_bytes,
    })
    monkeypatch.setattr("tidal_tui.downloads.requests.Session", lambda: fake_session)

    parser = build_parser()
    cfg_file = tmp_path / "config.json"
    dl_dir = tmp_path / "Music"
    svc = FakeCliService()

    # Favorites
    out = StringIO()
    args = parser.parse_args(["download", "favorites", "-o", str(dl_dir), "--layout", "library", "--no-cover"])
    assert run_download_cli(args, service=svc, config_file=cfg_file, stream=out) == 0
    assert (dl_dir / "Playlists" / "Favorites.m3u8").exists()
    assert (dl_dir / "Library" / "Marconi Union" / "Ambient Transmissions" / "01 - Weightless.flac").exists()

    # Single playlist by exact name
    out = StringIO()
    args = parser.parse_args(["download", "playlist", "Night Drive", "-o", str(dl_dir / "pl"), "--layout", "folders", "--no-cover"])
    assert run_download_cli(args, service=svc, config_file=cfg_file, stream=out) == 0
    assert (dl_dir / "pl" / "Playlists" / "Night Drive" / "01 - Jon Hopkins - Open Eye Signal.flac").exists()

    # Ambiguous playlist error
    out = StringIO()
    args = parser.parse_args(["download", "playlist", "Focus", "-o", str(dl_dir)])
    assert run_download_cli(args, service=svc, config_file=cfg_file, stream=out) == 1
    assert "Multiple playlists match" in out.getvalue()

    # All playlists via playlist --all and playlists
    for argv in (
        ["download", "playlist", "--all", "-o", str(dl_dir / "all1"), "--no-cover"],
        ["download", "playlists", "-o", str(dl_dir / "all2"), "--no-cover"],
    ):
        out = StringIO()
        assert run_download_cli(parser.parse_args(argv), service=svc, config_file=cfg_file, stream=out) == 0
        target_root = Path(argv[argv.index("-o") + 1])
        assert (target_root / "Playlists" / "Focus Mix" / "Focus Mix.m3u8").exists()
        assert (target_root / "Playlists" / "Night Drive" / "Night Drive.m3u8").exists()

    # Album, artist, track, and url
    for argv, expected_rel in [
        (["download", "album", "Immunity", "-o", str(dl_dir / "alb"), "--no-cover"], "Albums/Jon Hopkins/Immunity/01 - Open Eye Signal.flac"),
        (["download", "artist", "Jon Hopkins", "-o", str(dl_dir / "art"), "--no-cover"], "Artists/Jon Hopkins/Immunity/01 - Open Eye Signal.flac"),
        (["download", "track", "Weightless", "-o", str(dl_dir / "trk"), "--no-cover"], "Tracks/Marconi Union - Weightless.flac"),
        (["download", "url", "https://tidal.com/browse/album/900", "-o", str(dl_dir / "url"), "--no-cover"], "Albums/Jon Hopkins/Immunity/01 - Open Eye Signal.flac"),
    ]:
        out = StringIO()
        assert run_download_cli(parser.parse_args(argv), service=svc, config_file=cfg_file, stream=out) == 0
        root = Path(argv[argv.index("-o") + 1])
        assert (root / expected_rel).exists()

    # Unauthenticated error
    out = StringIO()
    args = parser.parse_args(["download", "favorites", "-o", str(dl_dir)])
    assert run_download_cli(args, service=FakeCliService(ready=False), config_file=cfg_file, stream=out) == 1
    assert "Not signed in" in out.getvalue()
