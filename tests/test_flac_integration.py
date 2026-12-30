"""Exercise real FFmpeg muxing, decoding and metadata with short local test signals."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from mutagen.flac import FLAC

from tests.test_downloads import FakeSession, make_item
from tidal_tui.downloads import DownloadConfig, Downloader
from tidal_tui.service import FlacStream, Service

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def ffmpeg(*args):
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args],
        check=True, capture_output=True, timeout=10,
    ).stdout


def test_real_dash_to_tagged_flac_without_reencoding(tmp_path):
    mpd = tmp_path / "audio.mpd"
    source = "sine=frequency=880:duration=0.5:sample_rate=96000"
    ffmpeg("-f", "lavfi", "-i", source, "-ac", "2", "-c:a", "flac", "-sample_fmt", "s32",
           "-bits_per_raw_sample", "24", "-strict", "-2", "-seg_duration", "0.16", "-f", "dash", mpd)
    base = "https://cdn.example.test/"
    manifest = mpd.read_text().replace("<Period ", f"<BaseURL>{base}</BaseURL><Period ", 1)
    api_stream = SimpleNamespace(is_bts=False, is_mpd=True, get_manifest_data=lambda: manifest)
    service = Service()
    service.ready = True
    service.session = SimpleNamespace(track=lambda _: SimpleNamespace(get_stream=lambda: api_stream))
    segments = {base + path.name: path.read_bytes() for path in tmp_path.glob("*.m4s")}
    assert len(segments) > 2
    session = FakeSession(segments)
    dl = Downloader(service, DownloadConfig(tmp_path, embed_cover=False), session=session)
    progress = []
    result = dl.download_track(make_item(), on_progress=lambda n, total: progress.append((n, total)))
    assert result.status == "downloaded", result.error
    assert progress == [(n + 1, len(segments)) for n in range(len(segments))]
    assert set(session.requested) == set(segments)
    assert (result.bit_depth, result.sample_rate) == (24, 96000)
    audio = FLAC(result.path)
    assert audio["tidal_track_id"] == ["101"]
    assert audio.info.total_samples == 48000
    assert audio.info.channels == 2
    # A native STREAMINFO block in fragmented MP4 may omit the sample count.
    # Verify every decoded sample as well as the repaired header.
    original = tmp_path / "original.mp4"
    original.write_bytes(b"".join(segments[url] for url in session.requested))
    decoded = ffmpeg("-i", result.path, "-f", "s32le", "-")
    assert len(decoded) == 48000 * 2 * 4
    assert decoded == ffmpeg("-i", original, "-f", "s32le", "-")
    assert not list(tmp_path.rglob("*.part"))


def test_mislabeled_aac_cannot_be_saved_as_flac(tmp_path):
    body = ffmpeg("-f", "lavfi", "-i", "anullsrc=duration=0.2", "-c:a", "aac", "-f", "adts", "-")
    url = "https://cdn.example.test/wrong"
    dl = Downloader(None, DownloadConfig(tmp_path, embed_cover=False), session=FakeSession({url: body}))
    result = dl.download_track(make_item(), stream=FlacStream("bts", [url], "FLAC", "LOSSLESS"))
    assert result.status == "failed"
    assert not list(tmp_path.rglob("*.flac"))
    assert not list(tmp_path.rglob("*.part"))
