"""Tests for Echo Nano and SD card (MUSIC) playlist synchronization."""
import asyncio
import json
import os
import threading
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from mutagen.flac import FLAC

from tests.test_downloads import FakeSession, make_minimal_flac
from tidal_tui.app import EchoSyncConfirm, TidalApp
from tidal_tui.cli import build_parser, run_config_cli, run_sync_cli
from tidal_tui.downloads import DownloadConfig, Downloader, load_download_config, save_download_config
from tidal_tui.echo_sync import (
    DeviceLibraryIndex,
    EchoDevice,
    EchoSyncConfig,
    EchoSynchronizer,
    EchoVolume,
    detect_echo_nano,
    discover_device_playlists,
    format_echo_m3u_line,
    install_systemd_service,
    load_echo_sync_config,
    pick_echo_target_path,
    prompt_sync_notification,
    render_systemd_unit,
    resolve_echo_track_path,
    sanitize_fat_name,
    save_echo_sync_config,
    uninstall_systemd_service,
    watch_echo_nano,
    write_echo_m3u,
)
from tidal_tui.service import FlacStream, Item, RateLimitError


def write_tagged_flac(path: Path, **tags) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_minimal_flac())
    audio = FLAC(path)
    for key, val in tags.items():
        audio[key] = val if isinstance(val, list) else [str(val)]
    audio.save()
    return path


def make_fake_lsblk(include_internal=True, include_sd=True, sd_vendor="ECHO", sd_model="NANO   SD"):
    devices = []
    if include_internal:
        devices.append({
            "name": "sdb",
            "label": None,
            "mountpoint": None,
            "model": "NANO",
            "vendor": "ECHO",
            "tran": "usb",
            "uuid": None,
            "fstype": None,
            "children": [{
                "name": "sdb1",
                "label": "ECHO NANO",
                "mountpoint": "/run/media/test/ECHO NANO",
                "model": None,
                "vendor": None,
                "tran": None,
                "uuid": "0688-6CD1",
                "fstype": "vfat",
            }],
        })
    if include_sd:
        devices.append({
            "name": "sdc",
            "label": None,
            "mountpoint": None,
            "model": sd_model,
            "vendor": sd_vendor,
            "tran": "usb",
            "uuid": None,
            "fstype": None,
            "children": [{
                "name": "sdc1",
                "label": "MUSIC",
                "mountpoint": "/run/media/test/MUSIC",
                "model": None,
                "vendor": None,
                "tran": None,
                "uuid": "36F2-4745",
                "fstype": "vfat",
            }],
        })
    return {"blockdevices": devices}


class FakeSyncService:
    demo = False

    def __init__(self, playlists, tracks_by_playlist, favorites=None, fail_ids=None, ready=True):
        self.ready = ready
        self._playlists = list(playlists)
        self._tracks_by_playlist = dict(tracks_by_playlist)
        self._favorites = list(favorites or [])
        self._fail_ids = set(fail_ids or ())
        self.stream_requests = []

    def restore(self):
        return self.ready

    def browse(self, view, query="", item=None):
        if view == "playlists":
            return list(self._playlists)
        if view == "playlist":
            return list(self._tracks_by_playlist.get(item.id, []))
        if view == "favorites":
            return list(self._favorites)
        return []

    def flac_stream(self, item, quality="hi_res", allow_mpd=True):
        self.stream_requests.append(str(item.id))
        if str(item.id) in self._fail_ids:
            raise RuntimeError(f"Track {item.id} unavailable")
        return FlacStream(
            kind="bts",
            urls=[f"https://cdn.example.test/{item.id}.flac"],
            codec="FLAC",
            audio_quality="LOSSLESS",
        )


def test_config_roundtrip_preserves_other_keys(tmp_path):
    cfg_file = tmp_path / "config.json"
    dl_cfg = DownloadConfig(tmp_path / "FLACs", layout="library", quality="lossless", embed_cover=False)
    save_download_config(dl_cfg, path=cfg_file)

    echo_cfg = EchoSyncConfig(
        sd_label="MYSD",
        internal_label="ECHO NANO",
        playlists=["Focus", "Chill"],
        include_favorites=True,
        auto_sync=True,
        quality="hi_res",
        embed_cover=True,
    )
    save_echo_sync_config(echo_cfg, path=cfg_file)

    # Saving download config again must preserve echo_sync
    save_download_config(dl_cfg, path=cfg_file)

    loaded_dl = load_download_config(path=cfg_file)
    loaded_echo = load_echo_sync_config(path=cfg_file)
    assert loaded_dl.download_dir == tmp_path / "FLACs"
    assert loaded_dl.layout == "library"
    assert loaded_echo.sd_label == "MYSD"
    assert loaded_echo.playlists == ["Focus", "Chill"]
    assert loaded_echo.include_favorites is True
    assert loaded_echo.auto_sync is True


def test_detect_echo_nano_lsblk_variants_and_fallback(tmp_path):
    both = detect_echo_nano(lsblk_data=make_fake_lsblk(True, True))
    assert both.connected
    assert both.sd is not None and both.sd.drive_letter == "d" and both.sd.uuid == "36F2-4745"
    assert both.internal is not None and both.internal.drive_letter == "c" and both.internal.uuid == "0688-6CD1"
    assert both.target_volume == both.sd
    assert both.volumes == (both.sd, both.internal)

    sd_only = detect_echo_nano(lsblk_data=make_fake_lsblk(False, True))
    assert sd_only.connected and sd_only.sd is not None and sd_only.internal is None
    assert sd_only.target_volume == sd_only.sd

    internal_only = detect_echo_nano(lsblk_data=make_fake_lsblk(True, False))
    assert internal_only.connected and internal_only.internal is not None and internal_only.sd is None
    assert internal_only.target_volume == internal_only.internal

    none = detect_echo_nano(lsblk_data={"blockdevices": []}, search_roots=[tmp_path])
    assert not none.connected and none.target_volume is None

    # Fallback search_roots
    (tmp_path / "MUSIC").mkdir()
    (tmp_path / "ECHO NANO").mkdir()
    found = detect_echo_nano(lsblk_data={"blockdevices": []}, search_roots=[tmp_path])
    assert found.connected
    assert found.sd.mount_point == tmp_path / "MUSIC"
    assert found.internal.mount_point == tmp_path / "ECHO NANO"


def test_detect_echo_nano_prefers_echo_sd_when_multiple_music_labels():
    data = make_fake_lsblk(True, True)
    data["blockdevices"].append({
        "name": "sdd",
        "label": None,
        "mountpoint": None,
        "model": "Generic USB",
        "vendor": "OTHER",
        "tran": "usb",
        "children": [{
            "name": "sdd1",
            "label": "MUSIC",
            "mountpoint": "/run/media/test/OTHER_MUSIC",
            "uuid": "9999-9999",
        }],
    })
    detected = detect_echo_nano(lsblk_data=data)
    assert detected.sd.uuid == "36F2-4745"


def test_fat32_naming_collisions_and_m3u_format(tmp_path):
    assert sanitize_fat_name("CON") == "CON_"
    assert sanitize_fat_name("nul.txt") == "nul.txt_"
    assert sanitize_fat_name("Aux / Test?") == "Aux - Test_"

    sd_root = tmp_path / "MUSIC"
    sd_root.mkdir()
    vol = EchoVolume("sd", sd_root, "d", "MUSIC")
    cfg = EchoSyncConfig()

    item1 = Item("101", "Signal", "Jon Hopkins", "Immunity", 300)
    target1 = resolve_echo_track_path(item1, vol, cfg)
    assert target1 == sd_root / "Music" / "Jon Hopkins" / "Immunity" / "Signal - Jon Hopkins.flac"

    # Case-insensitive existing file belonging to same track -> reused
    existing_ci = sd_root / "Music" / "Jon Hopkins" / "Immunity" / "signal - jon hopkins.flac"
    write_tagged_flac(existing_ci, tidal_track_id="101", title="Signal", artist="Jon Hopkins")
    picked, exists = pick_echo_target_path(item1, vol, cfg)
    assert exists is True and picked == existing_ci

    # Different track ID colliding case-insensitively -> disambiguated path
    item2 = Item("202", "Signal", "Jon Hopkins", "Immunity", 300)
    picked2, exists2 = pick_echo_target_path(item2, vol, cfg)
    assert exists2 is False and "[202]" in picked2.name

    # Echo Nano M3U format: d:\..., backslashes, CRLF, no BOM
    assert format_echo_m3u_line(vol, target1) == r"d:\Music\Jon Hopkins\Immunity\Signal - Jon Hopkins.flac"
    m3u = write_echo_m3u(sd_root / "Playlists" / "Test.m3u", [(vol, target1)])
    raw = m3u.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw == b"d:\\Music\\Jon Hopkins\\Immunity\\Signal - Jon Hopkins.flac\r\n"


def test_library_index_matches_all_tag_types_and_caches(tmp_path):
    sd_root = tmp_path / "MUSIC"
    int_root = tmp_path / "ECHO NANO"
    sd_vol = EchoVolume("sd", sd_root, "d", "MUSIC", uuid="SD-1")
    int_vol = EchoVolume("internal", int_root, "c", "ECHO NANO", uuid="INT-1")
    state_dir = tmp_path / "state"

    f_comment = write_tagged_flac(
        sd_root / "Music" / "Artist A" / "Alb A" / "Song A - Artist A.flac",
        comment="http://www.tidal.com/track/111",
        title="Song A",
        artist="Artist A",
        album="Alb A",
    )
    f_tidal_id = write_tagged_flac(
        int_root / "Song B.flac",
        tidal_track_id="222",
        title="Song B",
        artist="Artist B",
    )
    f_isrc = write_tagged_flac(
        sd_root / "Music" / "Artist C" / "Alb C" / "Song C.flac",
        isrc="usabc1234567",
        title="Different Title",
        artist="Artist C",
    )
    f_fuzzy = write_tagged_flac(
        sd_root / "Music" / "Tycho" / "Dive" / "A Walk - Tycho.flac",
        title="A Walk",
        artist="Tycho",
        album="Dive",
    )
    # System directory should be ignored
    write_tagged_flac(sd_root / "System Volume Information" / "ignored.flac", tidal_track_id="999")

    idx = DeviceLibraryIndex([sd_vol, int_vol], state_dir=state_dir).scan()
    idx.save()
    assert idx.track_count == 4

    assert idx.find(Item("111", "X", "Y")).path == f_comment
    assert idx.find(Item("222", "X", "Y")).path == f_tidal_id
    assert idx.find(Item("222", "X", "Y")).volume.drive_letter == "c"
    assert idx.find(Item("333", "X", "Y", isrc="USABC1234567")).path == f_isrc
    assert idx.find(Item("444", "A Walk!", "Tycho", "Dive")).path == f_fuzzy
    assert idx.find(Item("999", "Ignored", "Nobody")) is None

    # Warm rescan should use cache without re-opening FLAC
    with patch("tidal_tui.echo_sync.FLAC", side_effect=AssertionError("should hit stat cache")):
        idx2 = DeviceLibraryIndex([sd_vol, int_vol], state_dir=state_dir).scan()
    assert idx2.track_count == 4
    assert idx2.find(Item("111", "X", "Y")).path == f_comment

    # Touching file mtime/size invalidates that cache entry
    write_tagged_flac(f_tidal_id, tidal_track_id="2220", title="Updated", artist="Artist B")
    st = f_tidal_id.stat()
    os.utime(f_tidal_id, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    idx3 = DeviceLibraryIndex([sd_vol, int_vol], state_dir=state_dir).scan()
    assert idx3.find(Item("2220", "X", "Y")).path == f_tidal_id


def test_synchronizer_reuses_deduplicates_and_preserves_unrelated(tmp_path):
    sd_root = tmp_path / "MUSIC"
    int_root = tmp_path / "ECHO NANO"
    sd_vol = EchoVolume("sd", sd_root, "d", "MUSIC", uuid="SD-SYNC")
    int_vol = EchoVolume("internal", int_root, "c", "ECHO NANO", uuid="INT-SYNC")
    device = EchoDevice(sd=sd_vol, internal=int_vol)

    unrelated = sd_root / "All My Tracks" / "KeepMe.mp3"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_bytes(b"mp3data")

    existing_sd = write_tagged_flac(
        sd_root / "Music" / "Artist One" / "Album One" / "Track One - Artist One.flac",
        comment="http://www.tidal.com/track/1",
        title="Track One",
        artist="Artist One",
    )
    existing_int = write_tagged_flac(
        int_root / "Internal Track.flac",
        tidal_track_id="2",
        title="Internal Track",
        artist="Artist Two",
    )

    t1 = Item("1", "Track One", "Artist One", "Album One", 200)
    t2 = Item("2", "Internal Track", "Artist Two", "Album Two", 210)
    t3 = Item("3", "Shared New", "Artist Three", "Album Three", 220)
    p1 = Item("p1", "Mix One", kind="playlist")
    p2 = Item("p2", "Mix Two", kind="playlist")
    favs = [t3]

    svc = FakeSyncService(
        playlists=[p1, p2],
        tracks_by_playlist={"p1": [t1, t2, t3], "p2": [t3, t1]},
        favorites=favs,
    )
    flac_bytes = make_minimal_flac()
    fake_session = FakeSession({"https://cdn.example.test/3.flac": flac_bytes})
    cfg = EchoSyncConfig(include_favorites=True, existing_only=False, embed_cover=False)
    downloader = Downloader(svc, DownloadConfig(tmp_path / "dl", embed_cover=False), session=fake_session)
    synchronizer = EchoSynchronizer(svc, cfg, downloader=downloader, state_dir=tmp_path / "state")

    # Dry-run writes nothing
    dry = synchronizer.sync(device, dry_run=True)
    assert dry.dry_run is True
    assert dry.would_download == 1
    assert dry.reused == 5
    assert not (sd_root / "Playlists" / "Mix One.m3u").exists()
    assert svc.stream_requests == []

    # Real sync downloads track 3 exactly ONCE and writes d:\ and c:\ entries
    report = synchronizer.sync(device)
    assert report.failed == 0
    assert report.downloaded == 1
    assert report.reused == 5
    assert svc.stream_requests == ["3"]
    assert unrelated.read_bytes() == b"mp3data"

    m3u1 = (sd_root / "Playlists" / "Mix One.m3u").read_bytes().decode("utf-8")
    assert m3u1 == (
        f"d:\\{existing_sd.relative_to(sd_root).as_posix().replace('/', chr(92))}\r\n"
        f"c:\\{existing_int.relative_to(int_root).as_posix().replace('/', chr(92))}\r\n"
        "d:\\Music\\Artist Three\\Album Three\\Shared New - Artist Three.flac\r\n"
    )
    assert (sd_root / "Playlists" / "Mix Two.m3u").exists()
    assert (sd_root / "Playlists" / "Favorites.m3u").exists()


def test_synchronizer_partial_failure_keeps_existing_m3u_and_lock(tmp_path):
    sd_root = tmp_path / "MUSIC"
    sd_vol = EchoVolume("sd", sd_root, "d", "MUSIC")
    device = EchoDevice(sd=sd_vol)

    existing_m3u = sd_root / "Playlists" / "Focus.m3u"
    existing_m3u.parent.mkdir(parents=True, exist_ok=True)
    existing_m3u.write_bytes(b"d:\\Music\\Old.flac\r\n")

    t_bad = Item("bad", "Broken", "Artist", "Album", 100)
    svc = FakeSyncService([Item("p1", "Focus", kind="playlist")], {"p1": [t_bad]}, fail_ids={"bad"})
    cfg = EchoSyncConfig(existing_only=False, embed_cover=False)
    downloader = Downloader(svc, DownloadConfig(tmp_path / "dl", embed_cover=False), session=FakeSession({}))
    sync = EchoSynchronizer(svc, cfg, downloader=downloader, state_dir=tmp_path / "state")

    report = sync.sync(device)
    assert report.failed == 1
    assert existing_m3u.read_bytes() == b"d:\\Music\\Old.flac\r\n"
    assert "Kept existing Focus.m3u" in report.playlists[0].warning

    # Lock prevents concurrent sync
    lock = sync._acquire_lock()
    try:
        with pytest.raises(RuntimeError, match="already in progress"):
            sync.sync(device)
    finally:
        lock.close()


def test_watcher_prompt_auto_and_systemd_unit(tmp_path):
    sd_root = tmp_path / "MUSIC"
    sd_root.mkdir()
    device = EchoDevice(sd=EchoVolume("sd", sd_root, "d", "MUSIC", uuid="SD-W"))
    cfg = EchoSyncConfig()

    # prompt_sync_notification parses notify-send stdout
    with patch("tidal_tui.echo_sync.shutil.which", return_value="/usr/bin/notify-send"), patch(
        "tidal_tui.echo_sync.subprocess.run"
    ) as run_mock:
        run_mock.return_value.returncode = 0
        run_mock.return_value.stdout = "sync\n"
        assert prompt_sync_notification(device) is True
        run_mock.return_value.stdout = "dismiss\n"
        assert prompt_sync_notification(device) is False

    # watch_echo_nano prompt declined -> no sync
    calls = []
    assert watch_echo_nano(
        cfg,
        once=True,
        auto_sync=False,
        detect_fn=lambda _: device,
        prompt_fn=lambda _: False,
        notify_fn=lambda *a: None,
        sync_fn=lambda *a: calls.append(a),
    ) == 0
    assert calls == []

    # watch_echo_nano auto mode -> syncs once per plug-in edge, resets on unplug
    seq = iter([device, device, EchoDevice(), device])
    stopper = threading.Event()

    def next_dev(_):
        try:
            return next(seq)
        except StopIteration:
            stopper.set()
            return EchoDevice()

    watch_echo_nano(
        cfg,
        auto_sync=True,
        interval=0.2,
        debounce_seconds=0.0,
        stop_event=stopper,
        detect_fn=next_dev,
        notify_fn=lambda *a: None,
        sync_fn=lambda dev, *_: calls.append(dev.fingerprint),
    )
    assert len(calls) == 2

    # systemd unit render/install/uninstall
    assert "ExecStart=/usr/bin/tidal-tui sync watch --auto" in render_systemd_unit("/usr/bin/tidal-tui sync watch --auto")
    unit_file = tmp_path / "systemd" / "tidal-tui-echo-sync.service"
    installed = install_systemd_service(auto_sync=True, enable=False, unit_path=unit_file, executable="/bin/tidal-tui")
    assert installed == unit_file and "--auto" in unit_file.read_text(encoding="utf-8")
    assert uninstall_systemd_service(disable=False, unit_path=unit_file) is True
    assert not unit_file.exists()


def test_existing_only_default_and_discover_playlists(tmp_path):
    sd_root = tmp_path / "MUSIC"
    pl_dir = sd_root / "Playlists"
    pl_dir.mkdir(parents=True)
    # Existing .m3u files on the Nano (including a sanitized FAT32 name)
    (pl_dir / "80s Radio.m3u").write_bytes(b"d:\\Music\\Old.flac\r\n")
    (pl_dir / "Late night - focus.m3u").write_bytes(b"d:\\Music\\Old2.flac\r\n")

    device = EchoDevice(sd=EchoVolume("sd", sd_root, "d", "MUSIC", uuid="SD-EX"))
    discovered = discover_device_playlists(device)
    assert set(discovered) == {"80s radio", "late night - focus"}

    p_match = Item("p1", "80s radio", kind="playlist")
    p_sanitized = Item("p2", "Late night / focus", kind="playlist")
    p_new = Item("p3", "Not On Nano", kind="playlist")
    t1 = Item("1", "Track 1", "Artist 1", "Album 1", 200)
    t2 = Item("2", "Track 2", "Artist 2", "Album 2", 200)
    t3 = Item("3", "Track 3", "Artist 3", "Album 3", 200)

    svc = FakeSyncService(
        playlists=[p_match, p_sanitized, p_new],
        tracks_by_playlist={"p1": [t1], "p2": [t2], "p3": [t3]},
    )
    session = FakeSession({
        f"https://cdn.example.test/{i}.flac": make_minimal_flac() for i in (1, 2, 3)
    })
    downloader = Downloader(svc, DownloadConfig(tmp_path / "dl", embed_cover=False), session=session)
    # Default EchoSyncConfig has existing_only=True
    synchronizer = EchoSynchronizer(svc, EchoSyncConfig(embed_cover=False), downloader=downloader, state_dir=tmp_path / "state")

    report = synchronizer.sync(device)
    assert [p.name for p in report.playlists] == ["80s radio", "Late night / focus"]
    assert not (pl_dir / "Not On Nano.m3u").exists()
    assert report.downloaded == 2

    # Explicit playlist_names overrides existing_only
    report_one = synchronizer.sync(device, playlist_names=["Not On Nano"])
    assert [p.name for p in report_one.playlists] == ["Not On Nano"]
    assert (pl_dir / "Not On Nano.m3u").exists()


def test_sync_cli_status_run_dry_run_and_config(tmp_path, monkeypatch):
    sd_root = tmp_path / "MUSIC"
    (sd_root / "Playlists").mkdir(parents=True)
    (sd_root / "Playlists" / "Calm.m3u").write_bytes(b"d:\\Music\\Old.flac\r\n")
    cfg_file = tmp_path / "config.json"
    parser = build_parser()

    # Config saves echo settings alongside download settings
    out = StringIO()
    args = parser.parse_args([
        "config",
        "--download-dir", str(tmp_path / "DL"),
        "--echo-sd-label", "MUSIC",
        "--echo-auto-sync",
        "--echo-include-favorites",
        "--echo-existing-only",
    ])
    assert run_config_cli(args, config_file=cfg_file, stream=out) == 0
    assert "echo_existing_only:     True" in out.getvalue()
    assert "echo_auto_sync:         True" in out.getvalue()
    assert json.loads(cfg_file.read_text())["echo_sync"]["include_favorites"] is True

    # Guide prints a CLI cheat sheet without needing a device or login
    out = StringIO()
    args = parser.parse_args(["sync", "guide"])
    assert run_sync_cli(args, config_file=cfg_file, stream=out) == 0
    assert "Echo Nano & SD Card (MUSIC) Sync Guide" in out.getvalue()
    assert "tidal-tui sync --dry-run" in out.getvalue()
    assert "tidal-tui sync install-service" in out.getvalue()

    # Status reports connected mount and existing playlists
    out = StringIO()
    args = parser.parse_args(["sync", "status", "--sd-mount", str(sd_root)])
    assert run_sync_cli(args, config_file=cfg_file, stream=out) == 0
    assert "Echo Nano detected:" in out.getvalue() and str(sd_root) in out.getvalue()
    assert "Playlists on device (1): Calm" in out.getvalue()

    # Dry-run & real run via CLI (default existing-only skips "Extra")
    t1 = Item("1", "Weightless", "Marconi Union", "Ambient", 489)
    t2 = Item("2", "Extra Track", "Other Artist", "Other Album", 200)
    svc = FakeSyncService(
        [Item("p1", "Calm", kind="playlist"), Item("p2", "Extra", kind="playlist")],
        {"p1": [t1], "p2": [t2]},
    )
    monkeypatch.setattr(
        "tidal_tui.downloads.requests.Session",
        lambda: FakeSession({
            "https://cdn.example.test/1.flac": make_minimal_flac(),
            "https://cdn.example.test/2.flac": make_minimal_flac(),
        }),
    )
    monkeypatch.setattr("tidal_tui.echo_sync.default_state_dir", lambda: tmp_path / "state")

    out = StringIO()
    args = parser.parse_args(["sync", "--dry-run", "--no-cover", "--sd-mount", str(sd_root)])
    assert run_sync_cli(args, service=svc, config_file=cfg_file, stream=out) == 0
    assert "Echo dry-run" in out.getvalue() and "1 to download" in out.getvalue()
    assert "Extra" not in out.getvalue()

    out = StringIO()
    args = parser.parse_args(["sync", "--no-cover", "--sd-mount", str(sd_root)])
    assert run_sync_cli(args, service=svc, config_file=cfg_file, stream=out) == 0
    assert "Echo sync" in out.getvalue() and "1 downloaded" in out.getvalue()
    assert (sd_root / "Playlists" / "Calm.m3u").exists()
    assert not (sd_root / "Playlists" / "Extra.m3u").exists()

    # --all syncs playlists not yet on the device
    out = StringIO()
    args = parser.parse_args(["sync", "--all", "--no-cover", "--sd-mount", str(sd_root)])
    assert run_sync_cli(args, service=svc, config_file=cfg_file, stream=out) == 0
    assert (sd_root / "Playlists" / "Extra.m3u").exists()


async def test_tui_echo_sync_confirm_plugin_notice_and_cancel(tmp_path, monkeypatch):
    sd_root = tmp_path / "MUSIC"
    sd_root.mkdir()
    device = EchoDevice(sd=EchoVolume("sd", sd_root, "d", "MUSIC"))
    t1 = Item("1", "Weightless", "Marconi Union", "Ambient", 489)
    svc = FakeSyncService([Item("p1", "Calm", kind="playlist")], {"p1": [t1]})

    monkeypatch.setattr("tidal_tui.app.detect_echo_nano", lambda cfg: EchoDevice())
    monkeypatch.setattr("tidal_tui.echo_sync.default_state_dir", lambda: tmp_path / "state")

    app = TidalApp(
        service=svc,
        download_config=DownloadConfig(tmp_path / "DL", embed_cover=False),
        echo_config=EchoSyncConfig(existing_only=False, embed_cover=False),
    )
    app.downloader.session = FakeSession({"https://cdn.example.test/1.flac": make_minimal_flac()})
    notices = []
    orig_notify = app.notify
    app.notify = lambda msg, **kw: (notices.append(str(msg)), orig_notify(msg, **kw))[1]

    async with app.run_test(size=(120, 34)) as pilot:
        await pilot.pause(0.15)
        await app.workers.wait_for_complete()
        # Pressing Y when disconnected shows status
        await pilot.press("y")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        assert "No Echo Nano detected" in str(app.query_one("#status").content)

        # Simulate plugging in the Echo Nano while TUI is running
        monkeypatch.setattr("tidal_tui.app.detect_echo_nano", lambda cfg: device)
        app.schedule_echo_check()
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        assert any("plugged in" in n for n in notices)
        assert app.query_one("#sync_echo").has_class("connected")

        # Press Y -> confirm modal -> Enter -> syncs playlist to SD card
        await pilot.press("y")
        await pilot.pause(0.1)
        await app.workers.wait_for_complete()
        assert isinstance(app.screen, EchoSyncConfirm)
        await pilot.press("enter")
        await pilot.pause(0.15)
        await app.workers.wait_for_complete()
        assert (sd_root / "Playlists" / "Calm.m3u").exists()
        assert "1 downloaded" in str(app.query_one("#status").content)


def test_download_retries_two_attempts_then_succeeds_or_fails(tmp_path):
    flac_bytes = make_minimal_flac()
    attempts = {"count": 0}

    class FlakyService:
        def flac_stream(self, item, quality="hi_res", allow_mpd=True):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("Transient network blip")
            return FlacStream("bts", ["https://cdn.example.test/ok.flac"], "FLAC", "LOSSLESS")

    dl = Downloader(
        FlakyService(),
        DownloadConfig(tmp_path, embed_cover=False),
        session=FakeSession({"https://cdn.example.test/ok.flac": flac_bytes}),
    )
    item = Item("10", "Retry Track", "Artist", "Album", 120)
    res = dl.download_to_path(item, tmp_path / "retry.flac", retry_delay=0.0)
    assert res.status == "downloaded"
    assert attempts["count"] == 2

    # Persistent failure stops after exactly 2 attempts
    always_attempts = {"count": 0}

    class AlwaysFailService:
        def flac_stream(self, item, quality="hi_res", allow_mpd=True):
            always_attempts["count"] += 1
            raise RuntimeError("Still broken")

    dl2 = Downloader(AlwaysFailService(), DownloadConfig(tmp_path, embed_cover=False), session=FakeSession({}))
    res2 = dl2.download_to_path(item, tmp_path / "fail.flac", retry_delay=0.0)
    assert res2.status == "failed"
    assert always_attempts["count"] == 2


def test_mp3_fallback_and_index_prefers_flac(tmp_path):
    import shutil
    import subprocess
    from mutagen.id3 import ID3

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")

    # Generate a tiny real AAC input stream to mimic TIDAL's MP4A.40.2 fallback
    aac_bytes = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "anullsrc=duration=0.2",
         "-c:a", "aac", "-f", "adts", "-"],
        check=True, capture_output=True, timeout=10,
    ).stdout

    class AacOnlyService:
        def flac_stream(self, item, quality="hi_res", allow_mpd=True):
            raise RuntimeError("TIDAL returned a non-FLAC stream (MP4A.40.2) for this track.")

        def aac_stream(self, item):
            return FlacStream("bts", ["https://cdn.example.test/aac.m4a"], "AAC", "HIGH", bit_depth=0)

    dl = Downloader(
        AacOnlyService(),
        DownloadConfig(tmp_path, embed_cover=False),
        session=FakeSession({"https://cdn.example.test/aac.m4a": aac_bytes}),
    )
    item = Item("777", "AAC Track", "Pop Artist", "Pop Album", 180, isrc="USXYZ9999999")
    sd_root = tmp_path / "MUSIC"
    res = dl.download_to_path(
        item,
        sd_root / "Music" / "Pop Artist" / "Pop Album" / "AAC Track - Pop Artist.flac",
        allow_mp3_fallback=True,
        retry_delay=0.0,
    )
    assert res.status == "downloaded", res.error
    assert res.path is not None and res.path.suffix == ".mp3"
    assert res.audio_quality == "MP3_320"
    assert not res.path.with_suffix(".flac").exists()

    tags = ID3(res.path)
    assert str(tags["TIT2"]) == "AAC Track"
    assert str(tags["TPE1"]) == "Pop Artist"
    assert str(tags["TALB"]) == "Pop Album"
    assert any(f.desc == "tidal_track_id" and str(f.text[0]) == "777" for f in tags.getall("TXXX"))

    # DeviceLibraryIndex finds the .mp3
    vol = EchoVolume("sd", sd_root, "d", "MUSIC", uuid="SD-MP3")
    idx = DeviceLibraryIndex([vol], state_dir=tmp_path / "state").scan()
    found_mp3 = idx.find(item)
    assert found_mp3 is not None and found_mp3.path == res.path

    # When a matching .flac also exists, index prefers .flac over .mp3
    flac_path = write_tagged_flac(
        sd_root / "Music" / "Pop Artist" / "Pop Album" / "AAC Track - Pop Artist.flac",
        tidal_track_id="777",
        title="AAC Track",
        artist="Pop Artist",
    )
    idx2 = DeviceLibraryIndex([vol], state_dir=tmp_path / "state").scan()
    assert idx2.find(item).path == flac_path


def test_mp3_fallback_failure_retains_flac_error(tmp_path):
    class BothFailService:
        def browse(self, view, query="", item=None):
            if view == "playlists":
                return [Item("p1", "Pop", kind="playlist")]
            if view == "playlist":
                return [Item("888", "Broken Track", "Some Artist", "Some Album", 180)]
            return []

        def flac_stream(self, item, quality="hi_res", allow_mpd=True):
            raise RuntimeError("TIDAL returned a non-FLAC stream (MP4A.40.2) for this track.")

        def aac_stream(self, item):
            raise RuntimeError("Could not fetch audio stream for MP3 fallback.")

    svc = BothFailService()
    dl = Downloader(
        svc,
        DownloadConfig(tmp_path / "DL", embed_cover=False),
        session=FakeSession({}),
    )
    dl.has_ffmpeg = lambda: True
    item = Item("888", "Broken Track", "Some Artist", "Some Album", 180)
    res = dl.download_to_path(
        item,
        tmp_path / "DL" / "broken.flac",
        allow_mp3_fallback=True,
        retry_delay=0.0,
    )
    assert res.status == "failed"
    assert res.error is not None
    assert "non-FLAC stream (MP4A.40.2)" in res.error
    assert "MP3 fallback failed: Could not fetch audio stream for MP3 fallback." in res.error

    sd_root = tmp_path / "MUSIC"
    sd_root.mkdir()
    device = EchoDevice(sd=EchoVolume("sd", sd_root, "d", "MUSIC"))
    sync = EchoSynchronizer(
        svc,
        EchoSyncConfig(existing_only=False, embed_cover=False),
        downloader=dl,
        state_dir=tmp_path / "state",
    )
    report = sync.sync(device)
    assert report.failed == 1
    assert len(report.playlists[0].errors) == 1
    err = report.playlists[0].errors[0]
    assert err.startswith("Some Artist - Broken Track: ")
    assert "non-FLAC stream (MP4A.40.2)" in err
    assert "MP3 fallback failed: Could not fetch audio stream for MP3 fallback." in err


def test_mp3_fallback_skipped_on_rate_limit_and_transient_errors(tmp_path):
    item = Item("901", "Track One", "Artist", "Album", 180)
    aac_calls = {"count": 0}

    class RateLimitedService:
        def flac_stream(self, item, quality="lossless", allow_mpd=True):
            raise RateLimitError("TIDAL rate limit hit (HTTP 429). Retry in ~15 min (900s).", retry_after=900.0)

        def aac_stream(self, item):
            aac_calls["count"] += 1
            raise AssertionError("aac_stream should not be called on HTTP 429")

    dl = Downloader(RateLimitedService(), DownloadConfig(tmp_path / "DL", embed_cover=False), session=FakeSession({}))
    dl.has_ffmpeg = lambda: True
    res = dl.download_to_path(item, tmp_path / "DL" / "rl.flac", allow_mp3_fallback=True, retry_delay=0.0)
    assert res.status == "failed"
    assert res.retry_after == 900.0
    assert aac_calls["count"] == 0

    class TransientService:
        def flac_stream(self, item, quality="lossless", allow_mpd=True):
            raise RuntimeError("Could not fetch FLAC stream. Check track availability and your login.")

        def aac_stream(self, item):
            aac_calls["count"] += 1
            raise AssertionError("aac_stream should not be called on generic/transient errors")

    dl2 = Downloader(TransientService(), DownloadConfig(tmp_path / "DL", embed_cover=False), session=FakeSession({}))
    dl2.has_ffmpeg = lambda: True
    res2 = dl2.download_to_path(item, tmp_path / "DL" / "tr.flac", allow_mp3_fallback=True, retry_delay=0.0)
    assert res2.status == "failed"
    assert res2.retry_after is None
    assert aac_calls["count"] == 0

    class NonFlacService:
        def flac_stream(self, item, quality="lossless", allow_mpd=True):
            raise RuntimeError("TIDAL returned a non-FLAC stream (MP4A.40.2) for this track.")

        def aac_stream(self, item):
            aac_calls["count"] += 1
            raise RuntimeError("No AAC either")

    dl3 = Downloader(NonFlacService(), DownloadConfig(tmp_path / "DL", embed_cover=False), session=FakeSession({}))
    dl3.has_ffmpeg = lambda: True
    res3 = dl3.download_to_path(item, tmp_path / "DL" / "nf.flac", allow_mp3_fallback=True, retry_delay=0.0)
    assert res3.status == "failed"
    assert aac_calls["count"] == 2
    assert "non-FLAC stream (MP4A.40.2)" in res3.error


def test_echo_sync_stops_early_on_long_rate_limit(tmp_path):
    sd_root = tmp_path / "MUSIC"
    (sd_root / "Playlists").mkdir(parents=True)
    m3u_path = sd_root / "Playlists" / "Pop.m3u"
    m3u_path.write_text("d:\\Music\\existing.flac\r\n", encoding="utf-8")

    flac_calls = {"count": 0}

    class RateLimitSyncService:
        def browse(self, view, query="", item=None):
            if view == "playlists":
                return [Item("p1", "Pop", kind="playlist")]
            if view == "playlist":
                return [
                    Item("1", "One", "Artist", "Album", 180),
                    Item("2", "Two", "Artist", "Album", 180),
                    Item("3", "Three", "Artist", "Album", 180),
                ]
            return []

        def flac_stream(self, item, quality="lossless", allow_mpd=True):
            flac_calls["count"] += 1
            raise RateLimitError("TIDAL rate limit hit (HTTP 429). Retry in ~20 min (1200s).", retry_after=1200.0)

    svc = RateLimitSyncService()
    dl = Downloader(svc, DownloadConfig(tmp_path / "DL", embed_cover=False), session=FakeSession({}))
    device = EchoDevice(sd=EchoVolume("sd", sd_root, "d", "MUSIC"))
    sync = EchoSynchronizer(
        svc,
        EchoSyncConfig(existing_only=False, embed_cover=False),
        downloader=dl,
        state_dir=tmp_path / "state",
    )
    report = sync.sync(device, request_delay=0.0)
    assert flac_calls["count"] == 1
    assert report.failed == 3
    assert any("Stopped sync early" in err for err in report.playlists[0].errors)
    # Existing .m3u must remain untouched.
    assert m3u_path.read_bytes() == b"d:\\Music\\existing.flac\r\n"


def test_device_index_deduplicates_remaster_and_edition_variants(tmp_path):
    sd_root = tmp_path / "MUSIC"
    vol = EchoVolume("sd", sd_root, "d", "MUSIC", uuid="SD-DEDUP")

    human_nature = write_tagged_flac(
        sd_root / "Music" / "Michael Jackson" / "Thriller" / "Human Nature - Michael Jackson.flac",
        tidal_track_id="101",
        title="Human Nature",
        artist="Michael Jackson",
        album="Thriller",
    )
    in_the_air = write_tagged_flac(
        sd_root / "Music" / "Phil Collins" / "Face Value" / "In the Air Tonight - Phil Collins.flac",
        tidal_track_id="102",
        title="In the Air Tonight",
        artist="Phil Collins",
        album="Face Value",
    )
    out_of_touch = write_tagged_flac(
        sd_root / "Music" / "Daryl Hall & John Oates" / "Big Bam Boom" / "Out of Touch (Video Mix).flac",
        tidal_track_id="103",
        title="Out of Touch (Video Mix)",
        artist="Daryl Hall & John Oates",
        album="Big Bam Boom",
    )
    just_two = write_tagged_flac(
        sd_root / "Music" / "Grover Washington, Jr" / "Winelight" / "Just the Two of Us.flac",
        tidal_track_id="104",
        title="Just the Two of Us",
        artist="Grover Washington, Jr., Bill Withers",
        album="Winelight",
    )
    base_song = write_tagged_flac(
        sd_root / "Music" / "Usher" / "Confessions" / "Love in This Club.flac",
        tidal_track_id="105",
        title="Love in This Club",
        artist="USHER",
        album="Confessions",
    )

    # Also add a matching .mp3 for Human Nature to verify .flac preference.
    import shutil
    import subprocess
    if shutil.which("ffmpeg"):
        mp3_path = sd_root / "Music" / "Michael Jackson" / "Thriller" / "Human Nature (Album Version).mp3"
        mp3_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "anullsrc=duration=0.1",
             "-c:a", "libmp3lame", "-b:a", "128k", str(mp3_path)],
            check=True, capture_output=True, timeout=10,
        )
        from mutagen.id3 import ID3, TIT2, TPE1, TALB
        tags = ID3()
        tags["TIT2"] = TIT2(encoding=3, text="Human Nature (Album Version)")
        tags["TPE1"] = TPE1(encoding=3, text="Michael Jackson")
        tags["TALB"] = TALB(encoding=3, text="Thriller")
        tags.save(mp3_path, v2_version=3)

    idx = DeviceLibraryIndex([vol], state_dir=tmp_path / "state").scan()

    assert idx.find(Item("201", "Human Nature (Album Version)", "Michael Jackson", "Thriller")).path == human_nature
    assert idx.find(Item("202", "In the Air Tonight (2015 Remaster)", "Phil Collins", "Face Value (Deluxe Edition)")).path == in_the_air
    assert idx.find(Item("203", "Out of Touch", "Daryl Hall & John Oates", "Very Best")).path == out_of_touch
    assert idx.find(Item("204", "Just the Two of Us (feat. Bill Withers)", "Grover Washington, Jr.", "Anthology")).path == just_two

    # Distinct versions must NOT falsely match base tracks.
    assert idx.find(Item("301", "Love in This Club, Pt. II (feat. Beyoncé)", "USHER", "Here I Stand")) is None
    assert idx.find(Item("302", "In the Air Tonight (Live)", "Phil Collins", "Live")) is None
    assert idx.find(Item("303", "In the Air Tonight (Acoustic)", "Phil Collins", "Acoustic")) is None
    assert idx.find(Item("304", "Out of Touch (Remix)", "Daryl Hall & John Oates", "Remixes")) is None
    assert idx.find(Item("105", "Love in This Club", "USHER", "Confessions")).path == base_song
