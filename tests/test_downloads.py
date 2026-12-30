import json
import threading
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import tidalapi
from mutagen.flac import FLAC
from PIL import Image

from tidal_tui.downloads import (
    DownloadConfig,
    DownloadContext,
    Downloader,
    append_to_m3u8,
    load_download_config,
    pick_target_path,
    resolve_m3u_path,
    resolve_track_path,
    sanitize_name,
    save_download_config,
    write_m3u8,
)
from tidal_tui.service import (
    FlacStream,
    Item,
    RateLimitError,
    Service,
    all_track_pages,
    parse_mpd_manifest,
)


def make_minimal_flac() -> bytes:
    # Four genuine FLAC frames of stereo 44.1 kHz silence, encoded locally.
    # No padding or tags. Header-only files should never pass as audio.
    return bytes.fromhex(
        "664c6143800000220400040000000e00000e0ac442f000001000ce338fe6899778aacfc28414f2d9498b"
        "fff8a91800070000000000007646fff8a9180100000000000000e133"
        "fff8a9180209000000000000d8a9fff8a918030e0000000000004fdc"
    )


def make_cover_jpeg() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (16, 16), "teal").save(buf, format="JPEG")
    return buf.getvalue()


class FakeResponse:
    def __init__(self, body: bytes, status_code: int = 200, headers: dict | None = None):
        self._body = body
        self.status_code = status_code
        self.headers = headers if headers is not None else {"Content-Length": str(len(body))}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=65536):
        for offset in range(0, len(self._body), chunk_size):
            yield self._body[offset:offset + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeSession:
    def __init__(self, responses: dict[str, bytes], on_get=None):
        self.responses = responses
        self.on_get = on_get
        self.requested = []

    def get(self, url, stream=True, timeout=None):
        self.requested.append(url)
        if self.on_get is not None:
            self.on_get(url)
        if url not in self.responses:
            return FakeResponse(b"", status_code=404)
        return FakeResponse(self.responses[url])


def make_item(**overrides) -> Item:
    base = {
        "id": "101",
        "title": "Weightless",
        "artist": "Marconi Union",
        "album": "Ambient Transmissions",
        "duration": 489,
        "cover_url": "https://resources.tidal.com/images/abc/640x640.jpg",
        "artists": ("Marconi Union", "Guest Artist"),
        "album_artist": "Marconi Union",
        "track_number": 1,
        "total_tracks": 8,
        "disc_number": 1,
        "total_discs": 1,
        "release_date": "2011-10-16",
        "isrc": "GBABC1100001",
        "copyright": "2011 Just Music",
    }
    base.update(overrides)
    return Item(**base)


@pytest.mark.parametrize("raw,expected", [
    ("Late night / deep focus", "Late night - deep focus"),
    ("AC\\DC: Live?", "AC - DC_ Live_"),
    ("  ..hidden..  ", "hidden"),
    ("...", "Unknown"),
    ("", "Unknown"),
    ("bad\x00name\n<>\"|*", "badname_____"),
])
def test_sanitize_name(raw, expected):
    assert sanitize_name(raw) == expected


def test_sanitize_name_truncates_utf8_cleanly():
    long_name = "é" * 150
    result = sanitize_name(long_name)
    assert len(result.encode("utf-8")) <= 180
    result.encode("utf-8").decode("utf-8")


def test_config_save_load_precedence_and_validation(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    saved = DownloadConfig(download_dir=tmp_path / "Saved", layout="library", quality="lossless", embed_cover=False)
    save_download_config(saved, path=cfg_file)

    monkeypatch.delenv("TIDAL_TUI_DOWNLOAD_DIR", raising=False)
    monkeypatch.delenv("TIDAL_TUI_DOWNLOAD_LAYOUT", raising=False)
    monkeypatch.delenv("TIDAL_TUI_DOWNLOAD_QUALITY", raising=False)

    loaded = load_download_config(path=cfg_file)
    assert loaded.download_dir == tmp_path / "Saved"
    assert loaded.layout == "library"
    assert loaded.quality == "lossless"
    assert loaded.embed_cover is False

    monkeypatch.setenv("TIDAL_TUI_DOWNLOAD_DIR", str(tmp_path / "EnvDir"))
    monkeypatch.setenv("TIDAL_TUI_DOWNLOAD_LAYOUT", "folders")
    monkeypatch.setenv("TIDAL_TUI_DOWNLOAD_QUALITY", "hi_res")
    from_env = load_download_config(path=cfg_file)
    assert from_env.download_dir == tmp_path / "EnvDir"
    assert from_env.layout == "folders"
    assert from_env.quality == "hi_res"

    explicit = load_download_config(
        path=cfg_file,
        download_dir=tmp_path / "Explicit",
        layout="library",
        quality="lossless",
        embed_cover=True,
        overwrite=True,
    )
    assert explicit.download_dir == tmp_path / "Explicit"
    assert explicit.layout == "library"
    assert explicit.quality == "lossless"
    assert explicit.embed_cover is True
    assert explicit.overwrite is True

    with pytest.raises(ValueError, match="layout"):
        DownloadConfig(download_dir=tmp_path, layout="bogus")
    with pytest.raises(ValueError, match="quality"):
        DownloadConfig(download_dir=tmp_path, quality="mp3")


def test_resolve_paths_and_m3u_both_layouts(tmp_path):
    item = make_item(disc_number=2, total_discs=2, track_number=3)
    folders_cfg = DownloadConfig(tmp_path, layout="folders")
    library_cfg = DownloadConfig(tmp_path, layout="library")

    pl_ctx = DownloadContext("playlist", "Late night / focus", index=4, total=12)
    assert resolve_track_path(item, folders_cfg, pl_ctx) == (
        tmp_path / "Playlists" / "Late night - focus" / "04 - Marconi Union - Weightless.flac"
    )
    assert resolve_m3u_path(folders_cfg, pl_ctx) == (
        tmp_path / "Playlists" / "Late night - focus" / "Late night - focus.m3u8"
    )

    assert resolve_track_path(item, library_cfg, pl_ctx) == (
        tmp_path / "Library" / "Marconi Union" / "Ambient Transmissions" / "2-03 - Weightless.flac"
    )
    assert resolve_m3u_path(library_cfg, pl_ctx) == (
        tmp_path / "Playlists" / "Late night - focus.m3u8"
    )

    album_ctx = DownloadContext("album", "Ambient Transmissions", artist="Marconi Union", index=1, total=8)
    assert resolve_track_path(make_item(track_number=1, disc_number=1, total_discs=1), folders_cfg, album_ctx) == (
        tmp_path / "Albums" / "Marconi Union" / "Ambient Transmissions" / "01 - Weightless.flac"
    )
    assert resolve_m3u_path(folders_cfg, album_ctx) is None

    artist_ctx = DownloadContext("artist", "Marconi Union")
    assert resolve_track_path(make_item(album="", track_number=0), folders_cfg, artist_ctx) == (
        tmp_path / "Artists" / "Marconi Union" / "Singles" / "Weightless.flac"
    )

    fav_ctx = DownloadContext("favorites", "Favorites")
    assert resolve_track_path(item, folders_cfg, fav_ctx) == (
        tmp_path / "Favorites" / "Marconi Union - Weightless.flac"
    )
    assert resolve_m3u_path(folders_cfg, fav_ctx) == tmp_path / "Favorites" / "Favorites.m3u8"

    queue_ctx = DownloadContext("queue", "Queue", index=1, total=5)
    assert resolve_track_path(item, folders_cfg, queue_ctx) == (
        tmp_path / "Queue" / "01 - Marconi Union - Weightless.flac"
    )
    assert resolve_m3u_path(folders_cfg, queue_ctx) == tmp_path / "Queue" / "Queue.m3u8"

    track_ctx = DownloadContext("track")
    assert resolve_track_path(item, folders_cfg, track_ctx) == (
        tmp_path / "Tracks" / "Marconi Union - Weightless.flac"
    )


def test_parse_mpd_manifest_valid_and_rejections():
    valid_mpd = """<?xml version="1.0" encoding="UTF-8"?>
    <MPD xmlns="urn:mpeg:dash:schema:mpd:2011">
      <Period>
        <BaseURL>https://cdn.example.test/audio/</BaseURL>
        <AdaptationSet contentType="audio">
          <Representation codecs="flac" audioSamplingRate="96000">
            <SegmentTemplate initialization="init.mp4" media="seg_$Number$.mp4" startNumber="1">
              <SegmentTimeline>
                <S d="100" r="2"/>
                <S d="50"/>
              </SegmentTimeline>
            </SegmentTemplate>
          </Representation>
        </AdaptationSet>
      </Period>
    </MPD>"""
    urls, codec, rate = parse_mpd_manifest(valid_mpd)
    assert codec == "FLAC"
    assert rate == 96000
    assert urls == [
        "https://cdn.example.test/audio/init.mp4",
        "https://cdn.example.test/audio/seg_1.mp4",
        "https://cdn.example.test/audio/seg_2.mp4",
        "https://cdn.example.test/audio/seg_3.mp4",
        "https://cdn.example.test/audio/seg_4.mp4",
    ]

    drm_mpd = valid_mpd.replace('<AdaptationSet contentType="audio">', '<AdaptationSet contentType="audio"><ContentProtection schemeIdUri="urn:uuid:edef8ba9"/>')
    with pytest.raises(RuntimeError, match="encrypted"):
        parse_mpd_manifest(drm_mpd)

    aac_mpd = valid_mpd.replace('codecs="flac"', 'codecs="mp4a.40.2"')
    with pytest.raises(RuntimeError, match="mp4a.40.2"):
        parse_mpd_manifest(aac_mpd)

    http_mpd = valid_mpd.replace("https://", "http://")
    with pytest.raises(RuntimeError, match="non-HTTPS"):
        parse_mpd_manifest(http_mpd)


def test_all_track_pages_preserves_duplicates_and_supports_zero_arg_mocks():
    items = [SimpleNamespace(id=str(i % 50)) for i in range(125)]
    offsets = []

    def fetch(limit, offset):
        offsets.append(offset)
        return items[offset:offset + limit]

    result = all_track_pages(fetch, size=100)
    assert len(result) == 125
    assert offsets == [0, 100]

    assert len(all_track_pages(lambda: [SimpleNamespace(id="1")])) == 1


def test_service_flac_stream_bts_mpd_fallback_and_restoration():
    service = Service()
    service.ready = True
    config = SimpleNamespace(quality=tidalapi.Quality.low_320k)
    seen_qualities = []

    def get_stream():
        q = config.quality
        seen_qualities.append(q)
        if q == tidalapi.Quality.hi_res_lossless:
            return SimpleNamespace(
                is_bts=False,
                is_mpd=True,
                audio_quality="HI_RES_LOSSLESS",
                bit_depth=24,
                sample_rate=96000,
                track_replay_gain=-4.2,
                track_peak_amplitude=0.95,
                album_replay_gain=1.0,
                album_peak_amplitude=1.0,
                get_manifest_data=lambda: """<MPD><Period><AdaptationSet contentType="audio">
                <Representation codecs="flac" audioSamplingRate="96000">
                <SegmentTemplate initialization="https://cdn.example.test/i.mp4"
                media="https://cdn.example.test/s$Number$.mp4" startNumber="1">
                <SegmentTimeline><S d="10"/></SegmentTimeline></SegmentTemplate>
                </Representation></AdaptationSet></Period></MPD>""",
            )
        return SimpleNamespace(
            is_bts=True,
            is_mpd=False,
            audio_quality="LOSSLESS",
            bit_depth=16,
            sample_rate=44100,
            track_replay_gain=-3.5,
            track_peak_amplitude=0.9,
            album_replay_gain=1.0,
            album_peak_amplitude=1.0,
            get_manifest_data=lambda: json.dumps({
                "codecs": "flac",
                "encryptionType": "NONE",
                "urls": ["https://cdn.example.test/track.flac"],
            }),
        )

    service.session = SimpleNamespace(
        config=config,
        track=lambda _: SimpleNamespace(get_stream=get_stream),
    )

    mpd = service.flac_stream(make_item(), quality="hi_res", allow_mpd=True)
    assert mpd.kind == "mpd"
    assert mpd.sample_rate == 96000
    assert mpd.track_replay_gain == -4.2
    assert mpd.album_replay_gain is None
    assert config.quality == tidalapi.Quality.low_320k

    # With allow_mpd=False, requests LOSSLESS directly.
    seen_qualities.clear()
    bts = service.flac_stream(make_item(), quality="hi_res", allow_mpd=False)
    assert bts.kind == "bts"
    assert seen_qualities == [tidalapi.Quality.high_lossless]
    assert config.quality == tidalapi.Quality.low_320k

    # Fallback from failed hi_res to lossless.
    def fail_hires():
        if config.quality == tidalapi.Quality.hi_res_lossless:
            raise RuntimeError("no hi-res")
        return SimpleNamespace(
            is_bts=True,
            is_mpd=False,
            audio_quality="LOSSLESS",
            bit_depth=16,
            sample_rate=44100,
            get_manifest_data=lambda: json.dumps({
                "codecs": "flac",
                "encryptionType": "NONE",
                "urls": ["https://cdn.example.test/fallback.flac"],
            }),
        )

    service.session.track = lambda _: SimpleNamespace(get_stream=fail_hires)
    fb = service.flac_stream(make_item(), quality="hi_res", allow_mpd=True)
    assert fb.urls == ["https://cdn.example.test/fallback.flac"]
    assert config.quality == tidalapi.Quality.low_320k

    # Reject non-FLAC and encrypted BTS streams.
    for manifest, match in [
        ({"codecs": "mp4a.40.2", "encryptionType": "NONE", "urls": ["https://cdn.example.test/a.m4a"]}, "non-FLAC"),
        ({"codecs": "flac", "encryptionType": "AES", "urls": ["https://cdn.example.test/a.flac"]}, "encrypted"),
    ]:
        service.session.track = lambda _, m=manifest: SimpleNamespace(
            get_stream=lambda: SimpleNamespace(is_bts=True, is_mpd=False, get_manifest_data=lambda: json.dumps(m))
        )
        with pytest.raises(RuntimeError, match=match):
            service.flac_stream(make_item(), quality="lossless", allow_mpd=False)


def test_service_aac_stream_quality_fallback_and_restoration():
    service = Service()
    service.ready = True
    config = SimpleNamespace(quality=tidalapi.Quality.hi_res_lossless)
    seen_qualities = []

    def get_stream():
        q = config.quality
        seen_qualities.append(q)
        return SimpleNamespace(
            is_bts=True,
            is_mpd=False,
            audio_quality="HIGH",
            sample_rate=44100,
            get_manifest_data=lambda: json.dumps({
                "codecs": "mp4a.40.2",
                "encryptionType": "NONE",
                "urls": ["https://cdn.example.test/track.m4a"],
            }),
        )

    service.session = SimpleNamespace(
        config=config,
        track=lambda _: SimpleNamespace(get_stream=get_stream),
    )

    aac = service.aac_stream(make_item())
    assert aac.kind == "bts"
    assert aac.urls == ["https://cdn.example.test/track.m4a"]
    assert aac.codec == "MP4A.40.2"
    assert aac.bit_depth == 0
    assert seen_qualities == [tidalapi.Quality.low_320k]
    assert config.quality == tidalapi.Quality.hi_res_lossless

    # Fallback from failed low_320k to low_96k.
    seen_qualities.clear()

    def fail_320k():
        q = config.quality
        seen_qualities.append(q)
        if q == tidalapi.Quality.low_320k:
            raise RuntimeError("no 320k")
        return SimpleNamespace(
            is_bts=True,
            is_mpd=False,
            audio_quality="LOW",
            sample_rate=44100,
            get_manifest_data=lambda: json.dumps({
                "codecs": "mp4a.40.5",
                "encryptionType": "NONE",
                "urls": ["https://cdn.example.test/fallback.m4a"],
            }),
        )

    service.session.track = lambda _: SimpleNamespace(get_stream=fail_320k)
    fb = service.aac_stream(make_item())
    assert fb.urls == ["https://cdn.example.test/fallback.m4a"]
    assert seen_qualities == [tidalapi.Quality.low_320k, tidalapi.Quality.low_96k]
    assert config.quality == tidalapi.Quality.hi_res_lossless

    # Encrypted BTS streams fail immediately without falling back to low_96k.
    seen_qualities.clear()

    def encrypted_stream():
        seen_qualities.append(config.quality)
        return SimpleNamespace(
            is_bts=True,
            is_mpd=False,
            get_manifest_data=lambda: json.dumps({
                "codecs": "mp4a.40.2",
                "encryptionType": "AES",
                "urls": ["https://cdn.example.test/enc.m4a"],
            }),
        )

    service.session.track = lambda _: SimpleNamespace(get_stream=encrypted_stream)
    with pytest.raises(RuntimeError, match="encrypted"):
        service.aac_stream(make_item())
    assert seen_qualities == [tidalapi.Quality.low_320k]
    assert config.quality == tidalapi.Quality.hi_res_lossless

    # Non-BTS streams raise an unsupported error.
    service.session.track = lambda _: SimpleNamespace(
        get_stream=lambda: SimpleNamespace(is_bts=False, is_mpd=True)
    )
    with pytest.raises(RuntimeError, match="unsupported"):
        service.aac_stream(make_item())
    assert config.quality == tidalapi.Quality.hi_res_lossless


def test_service_rate_limit_raises_immediately_without_fallback():
    service = Service()
    service.ready = True
    config = SimpleNamespace(quality=tidalapi.Quality.hi_res_lossless)
    calls = []

    def rate_limited_stream():
        calls.append(config.quality)
        raise tidalapi.exceptions.TooManyRequests("Stream unavailable")

    err_response = SimpleNamespace(headers={"Retry-After": "1200"})
    service.session = SimpleNamespace(
        config=config,
        request=SimpleNamespace(latest_err_response=err_response),
        track=lambda _: SimpleNamespace(get_stream=rate_limited_stream),
    )

    with pytest.raises(RateLimitError) as flac_exc:
        service.flac_stream(make_item(), quality="hi_res", allow_mpd=True)
    assert flac_exc.value.retry_after == 1200.0
    assert "20 min" in str(flac_exc.value)
    assert calls == [tidalapi.Quality.hi_res_lossless]
    assert config.quality == tidalapi.Quality.hi_res_lossless

    calls.clear()
    with pytest.raises(RateLimitError) as aac_exc:
        service.aac_stream(make_item())
    assert aac_exc.value.retry_after == 1200.0
    assert calls == [tidalapi.Quality.low_320k]
    assert config.quality == tidalapi.Quality.hi_res_lossless


def test_download_track_tags_cover_skip_overwrite_and_collision(tmp_path, monkeypatch):
    flac_bytes = make_minimal_flac()
    cover_bytes = make_cover_jpeg()
    monkeypatch.setattr("tidal_tui.downloads.fetch_cover_data", lambda url: cover_bytes)

    url = "https://cdn.example.test/song.flac"
    item = make_item()
    stream = FlacStream(
        kind="bts",
        urls=[url],
        codec="FLAC",
        audio_quality="LOSSLESS",
        bit_depth=16,
        sample_rate=44100,
        track_replay_gain=-5.123,
        track_peak_amplitude=0.876543,
    )
    service = SimpleNamespace(flac_stream=lambda *args, **kwargs: stream)
    session = FakeSession({url: flac_bytes})
    cfg = DownloadConfig(tmp_path, layout="folders", embed_cover=True)
    downloader = Downloader(service, cfg, session=session)

    res = downloader.download_track(item, context=DownloadContext("track"))
    assert res.status == "downloaded"
    assert res.path.exists()

    audio = FLAC(res.path)
    assert audio["title"] == ["Weightless"]
    assert audio["artist"] == ["Marconi Union", "Guest Artist"]
    assert audio["album"] == ["Ambient Transmissions"]
    assert audio["albumartist"] == ["Marconi Union"]
    assert audio["tracknumber"] == ["1"]
    assert audio["tracktotal"] == ["8"]
    assert audio["date"] == ["2011-10-16"]
    assert audio["isrc"] == ["GBABC1100001"]
    assert audio["copyright"] == ["2011 Just Music"]
    assert audio["tidal_track_id"] == ["101"]
    assert audio["replaygain_track_gain"] == ["-5.12 dB"]
    assert audio["replaygain_track_peak"] == ["0.876543"]
    assert len(audio.pictures) == 1
    assert audio.pictures[0].mime == "image/jpeg"

    # Skip existing track without re-fetching.
    before = len(session.requested)
    skipped = downloader.download_track(item, context=DownloadContext("track"))
    assert skipped.status == "skipped"
    assert skipped.path == res.path
    assert len(session.requested) == before

    # Collision with a different track ID disambiguates filename.
    other = make_item(id="202")
    alt_path, exists = pick_target_path(other, cfg, DownloadContext("track"))
    assert not exists
    assert alt_path.name == "Marconi Union - Weightless [202].flac"

    # Overwrite re-downloads into the same target path.
    cfg_overwrite = DownloadConfig(tmp_path, layout="folders", embed_cover=False, overwrite=True)
    over = Downloader(service, cfg_overwrite, session=session).download_track(item, context=DownloadContext("track"))
    assert over.status == "downloaded"
    assert over.path == res.path
    assert len(session.requested) == before + 1


def test_download_track_mpd_remux_missing_ffmpeg_and_cancel(tmp_path, monkeypatch):
    flac_bytes = make_minimal_flac()
    seg1 = "https://cdn.example.test/init.mp4"
    seg2 = "https://cdn.example.test/seg1.mp4"
    item = make_item(cover_url="")
    mpd_stream = FlacStream(kind="mpd", urls=[seg1, seg2], codec="FLAC", audio_quality="HI_RES_LOSSLESS")
    service = SimpleNamespace(flac_stream=lambda *args, **kwargs: mpd_stream)
    session = FakeSession({seg1: b"INIT", seg2: b"SEG1"})
    cfg = DownloadConfig(tmp_path, layout="folders", embed_cover=False)

    monkeypatch.setattr("tidal_tui.downloads.shutil.which", lambda name: None)
    no_ff = Downloader(service, cfg, session=session).download_track(item, stream=mpd_stream)
    assert no_ff.status == "failed"
    assert "ffmpeg" in no_ff.error

    remux_calls = []

    def fake_run(cmd, **kwargs):
        remux_calls.append(cmd)
        raw_input = Path(cmd[cmd.index("-i") + 1]).read_bytes()
        assert raw_input == b"INITSEG1"
        Path(cmd[-1]).write_bytes(flac_bytes)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("tidal_tui.downloads.shutil.which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr("tidal_tui.downloads.subprocess.run", fake_run)
    ok = Downloader(service, cfg, session=session).download_track(item, stream=mpd_stream)
    assert ok.status == "downloaded"
    assert len(remux_calls) == 1

    # Cancel mid-transfer cleans up temporary .part files.
    cancel = threading.Event()
    cancel_session = FakeSession(
        {"https://cdn.example.test/cancel.flac": flac_bytes},
        on_get=lambda url: cancel.set(),
    )
    bts_stream = FlacStream(kind="bts", urls=["https://cdn.example.test/cancel.flac"], codec="FLAC", audio_quality="LOSSLESS")
    cancelled = Downloader(service, cfg, session=cancel_session).download_track(
        make_item(id="999", cover_url=""),
        stream=bts_stream,
        cancel_event=cancel,
    )
    assert cancelled.status == "cancelled"
    assert not list(tmp_path.rglob("*.part"))


def test_download_collection_library_deduplicates_and_writes_relative_m3u8(tmp_path):
    flac_bytes = make_minimal_flac()
    t1 = make_item(id="1", title="One", artist="Artist A", album="Album X", album_artist="Artist A", track_number=1, cover_url="")
    t2 = make_item(id="2", title="Two", artist="Artist B", album="Album Y", album_artist="Artist B", track_number=1, cover_url="")
    urls = {"1": "https://cdn.example.test/1.flac", "2": "https://cdn.example.test/2.flac"}
    service = SimpleNamespace(
        flac_stream=lambda item, **kwargs: FlacStream(
            kind="bts", urls=[urls[item.id]], codec="FLAC", audio_quality="LOSSLESS"
        )
    )
    session = FakeSession({urls["1"]: flac_bytes, urls["2"]: flac_bytes})
    cfg = DownloadConfig(tmp_path, layout="library", embed_cover=False)
    dl = Downloader(service, cfg, session=session)

    batch1 = dl.download_collection([t1, t2], DownloadContext("playlist", "Mix One"))
    assert batch1.downloaded == 2 and batch1.skipped == 0
    assert batch1.playlist_path == tmp_path / "Playlists" / "Mix One.m3u8"
    content1 = batch1.playlist_path.read_text(encoding="utf-8")
    assert "#EXTM3U" in content1
    assert "#PLAYLIST:Mix One" in content1
    assert "../Library/Artist A/Album X/01 - One.flac" in content1
    assert "../Library/Artist B/Album Y/01 - Two.flac" in content1

    batch2 = dl.download_collection([t1], DownloadContext("playlist", "Mix Two"))
    assert batch2.downloaded == 0 and batch2.skipped == 1
    assert batch2.playlist_path == tmp_path / "Playlists" / "Mix Two.m3u8"
    assert "../Library/Artist A/Album X/01 - One.flac" in batch2.playlist_path.read_text(encoding="utf-8")

    # append_to_m3u8 avoids duplicate entries.
    append_to_m3u8(batch2.playlist_path, t1, batch1.results[0].path, title="Mix Two")
    assert batch2.playlist_path.read_text(encoding="utf-8").count("01 - One.flac") == 1

    # Folders layout writes playlist next to its numbered files.
    folders_cfg = DownloadConfig(tmp_path / "folders", layout="folders", embed_cover=False)
    batch3 = Downloader(service, folders_cfg, session=session).download_collection(
        [t1, t2], DownloadContext("playlist", "Mix One")
    )
    assert batch3.downloaded == 2
    assert batch3.playlist_path == tmp_path / "folders" / "Playlists" / "Mix One" / "Mix One.m3u8"
    content3 = batch3.playlist_path.read_text(encoding="utf-8")
    assert "01 - Artist A - One.flac" in content3
    assert "02 - Artist B - Two.flac" in content3


def test_timeline_time_tokens_and_missing_media_are_handled():
    mpd = """<MPD><BaseURL>https://cdn.example.test/</BaseURL><Period><AdaptationSet>
      <Representation id="mix" codecs="flac" bandwidth="123">
        <SegmentTemplate initialization="init-$RepresentationID$" media="$Bandwidth$-$Time$-$Number%03d$">
          <SegmentTimeline><S t="10" d="6" r="1"/><S d="4"/></SegmentTimeline>
        </SegmentTemplate>
      </Representation>
    </AdaptationSet></Period></MPD>"""
    urls, _, _ = parse_mpd_manifest(mpd)
    assert [url.rsplit("/", 1)[1] for url in urls] == ["init-mix", "123-10-001", "123-16-002", "123-22-003"]
    with pytest.raises(RuntimeError, match="timeline"):
        parse_mpd_manifest(mpd.replace("SegmentTimeline", "NoTimeline"))


def test_interrupted_transfer_keeps_old_files_and_cleans_up(tmp_path, monkeypatch):
    url = "https://cdn.example.test/song"
    song = make_item(cover_url="")
    stream = FlacStream("bts", [url], "FLAC", "LOSSLESS")
    config = DownloadConfig(tmp_path, overwrite=True)
    downloader = Downloader(None, config, FakeSession({url: make_minimal_flac()}))
    target = resolve_track_path(song, config, DownloadContext())
    target.parent.mkdir()
    target.write_bytes(b"original")
    truncated = FakeResponse(make_minimal_flac(), headers={"Content-Length": "999"})
    monkeypatch.setattr(downloader.session, "get", lambda *args, **kwargs: truncated)
    failed = downloader.download_track(song, stream=stream)
    assert failed.status == "failed" and "Incomplete" in failed.error
    assert target.read_bytes() == b"original"

    cancel = threading.Event()
    downloader.session = FakeSession({url: make_minimal_flac()})
    monkeypatch.setattr("tidal_tui.downloads.tag_flac", lambda *args, **kwargs: (cancel.set(), 44100))
    stopped = downloader.download_track(song, stream=stream, cancel_event=cancel)
    assert stopped.status == "cancelled"
    assert target.read_bytes() == b"original"
    assert not list(tmp_path.rglob("*.part"))


def test_preserve_complete_m3u_on_cancel_or_error_and_append_single(tmp_path):
    tracks = [make_item(id=str(i), title=str(i), cover_url="") for i in (1, 2)]
    context = DownloadContext("playlist", "Test")
    cfg = DownloadConfig(tmp_path)
    m3u = resolve_m3u_path(cfg, context)
    m3u.parent.mkdir(parents=True)
    m3u.write_text("previous\n", encoding="utf-8")
    service = SimpleNamespace(flac_stream=lambda item, **kwargs: FlacStream(
        "bts", [f"https://cdn.example.test/{item.id}"], "FLAC", "LOSSLESS"
    ))
    downloader = Downloader(service, cfg, FakeSession({"https://cdn.example.test/1": make_minimal_flac()}))
    cancel = threading.Event()
    downloader.download_collection(tracks, context, on_item_done=lambda *a: cancel.set(), cancel_event=cancel)
    assert m3u.read_text() == "previous\n"
    assert downloader.download_collection(tracks, context).failed == 1
    assert m3u.read_text() == "previous\n"
    one = DownloadContext("playlist", "Test", index=1, total=2)
    assert downloader.download_track(tracks[0], one, update_playlist=True).status == "skipped"
    assert "01 - Marconi Union - 1.flac" in m3u.read_text()


def test_playlist_labels_are_single_lines_and_hash_paths_are_playable(tmp_path):
    track = make_item(artist="#Test", title="Title\n#EXTINF:20,Bad")
    write_m3u8(tmp_path / "mix.m3u8", [(track, tmp_path / "#Test.flac")], "Demo\r\nHeader")
    lines = (tmp_path / "mix.m3u8").read_text().splitlines()
    assert len(lines) == 4
    assert lines[-1] == "./#Test.flac"


def test_header_only_flac_is_neither_published_nor_skipped(tmp_path):
    url = "https://cdn.example.test/direct"
    item = make_item(cover_url="")
    config = DownloadConfig(tmp_path)
    target = resolve_track_path(item, config, DownloadContext())
    target.parent.mkdir()
    header = make_minimal_flac()[:42]
    target.write_bytes(header)
    assert pick_target_path(item, config, DownloadContext()) == (target, False)
    downloader = Downloader(None, config, FakeSession({url: header}))
    stream = FlacStream("bts", [url], "FLAC", "LOSSLESS")
    result = downloader.download_track(item, stream=stream)
    assert result.status == "failed" and "no audio frames" in result.error
    assert not list(tmp_path.rglob("*.part"))
    downloader.session = FakeSession({url: make_minimal_flac()})
    assert downloader.download_track(item, stream=stream).status == "downloaded"
    assert pick_target_path(item, config, DownloadContext()) == (target, True)


def test_playlist_write_failure_is_distinct_from_audio_failure(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    escaped = tmp_path / "elsewhere"
    escaped.mkdir()
    (root / "Playlists").symlink_to(escaped, target_is_directory=True)
    url = "https://cdn.example.test/song"
    service = SimpleNamespace(flac_stream=lambda *a, **kw: FlacStream("bts", [url], "FLAC", "LOSSLESS"))
    downloader = Downloader(service, DownloadConfig(root, layout="library"), FakeSession({url: make_minimal_flac()}))
    batch = downloader.download_collection([make_item(cover_url="")], DownloadContext("playlist", "New mix"))
    assert batch.downloaded == 1
    assert batch.results[0].path.is_file()
    assert "Playlist update failed" in batch.playlist_error
    assert not list(escaped.iterdir())


def test_errors_never_print_signed_audio_url(tmp_path):
    import requests

    url = "https://cdn.example.test/song?token=private"
    def fail(*args, **kwargs):
        raise requests.ConnectionError(url)

    session = SimpleNamespace(get=fail)
    result = Downloader(None, DownloadConfig(tmp_path), session).download_track(
        make_item(), stream=FlacStream("bts", [url], "FLAC", "LOSSLESS")
    )
    assert result.status == "failed" and "private" not in result.error
    assert not list(tmp_path.rglob("*.part"))
