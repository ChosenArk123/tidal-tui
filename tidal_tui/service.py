import json
import os
import re
import tempfile
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import requests
import tidalapi
from requests.adapters import HTTPAdapter


class RateLimitError(RuntimeError):
    """Raised when TIDAL responds with HTTP 429 Too Many Requests."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _extract_rate_limit_error(session, exc: Exception) -> RateLimitError | None:
    is_429 = isinstance(exc, tidalapi.exceptions.TooManyRequests) or (
        isinstance(exc, requests.HTTPError)
        and getattr(exc, "response", None) is not None
        and exc.response.status_code == 429
    )
    if not is_429:
        return None
    resp = getattr(getattr(session, "request", None), "latest_err_response", None)
    if resp is None:
        resp = getattr(exc, "response", None)
    retry_after: float | None = None
    if resp is not None:
        raw = resp.headers.get("Retry-After") if getattr(resp, "headers", None) is not None else None
        if raw is not None:
            try:
                parsed = float(str(raw).strip())
                if parsed > 0:
                    retry_after = parsed
            except ValueError:
                retry_after = None
    if retry_after is not None and retry_after >= 60:
        msg = f"TIDAL rate limit hit (HTTP 429). Retry in ~{round(retry_after / 60)} min ({int(retry_after)}s)."
    elif retry_after is not None:
        msg = f"TIDAL rate limit hit (HTTP 429). Retry in {int(retry_after)}s."
    else:
        msg = "TIDAL rate limit hit (HTTP 429). Wait a moment and retry."
    return RateLimitError(msg, retry_after=retry_after)


class TimeoutAdapter(HTTPAdapter):
    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = (5, 15)
        return super().send(request, **kwargs)


def all_pages(fetch, size=50):
    offset = 0
    items = []
    seen = set()
    while True:
        page = fetch(limit=size, offset=offset)
        fresh = [item for item in page if str(item.id) not in seen]
        items.extend(fresh)
        seen.update(str(item.id) for item in fresh)
        if len(page) < size or not fresh:
            return items
        offset += len(page)


def all_track_pages(fetch, size=100):
    """Fetch every page of tracks while preserving order and duplicate entries."""
    offset = 0
    items = []
    prev_ids = None
    while True:
        try:
            page = fetch(limit=size, offset=offset)
        except TypeError:
            if offset == 0:
                return list(fetch())
            raise
        if not page:
            return items
        page_ids = [str(getattr(entry, "id", "")) for entry in page]
        if prev_ids is not None and page_ids == prev_ids:
            return items
        items.extend(page)
        prev_ids = page_ids
        if len(page) < size:
            return items
        offset += len(page)


@dataclass
class Item:
    id: str
    title: str
    artist: str = ""
    album: str = ""
    duration: int = 0
    kind: str = "track"
    cover_url: str = ""
    artists: tuple[str, ...] = ()
    album_artist: str = ""
    track_number: int = 0
    total_tracks: int = 0
    disc_number: int = 0
    total_discs: int = 0
    release_date: str = ""
    isrc: str = ""
    copyright: str = ""
    bpm: int = 0
    key: str = ""
    audio_quality: str = ""
    explicit: bool = False


@dataclass
class FlacStream:
    kind: str
    urls: list[str]
    codec: str
    audio_quality: str
    bit_depth: int = 16
    sample_rate: int = 44100
    track_replay_gain: float | None = None
    track_peak_amplitude: float | None = None
    album_replay_gain: float | None = None
    album_peak_amplitude: float | None = None


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _child(element, name):
    for node in element:
        if _local(node.tag) == name:
            return node
    return None


def _children(element, name):
    return [node for node in element if _local(node.tag) == name]


def _has_content_protection(element):
    return any(_local(node.tag) == "ContentProtection" for node in element.iter())


def _base_url(element, inherited=""):
    node = _child(element, "BaseURL")
    if node is not None and node.text and node.text.strip():
        return urljoin(inherited, node.text.strip()) if inherited else node.text.strip()
    return inherited


_SEGMENT_FIELD = re.compile(r"\$(RepresentationID|Bandwidth|Number|Time)(?:%0(\d{1,2})d)?\$")


def _segment_url(base, pattern, representation, number=None, timestamp=None):
    values = {
        "RepresentationID": representation.get("id"),
        "Bandwidth": representation.get("bandwidth"),
        "Number": number,
        "Time": timestamp,
    }

    def replace(match):
        value = values[match[1]]
        if value is None:
            raise RuntimeError(f"Missing DASH template value: {match[1]}.")
        return str(value).zfill(int(match[2] or 0))

    return urljoin(base, _SEGMENT_FIELD.sub(replace, pattern))


def parse_mpd_manifest(mpd_xml: str) -> tuple[list[str], str, int]:
    """Parse an unencrypted FLAC MPEG-DASH MPD manifest into HTTPS URLs."""
    try:
        root = ET.fromstring(mpd_xml)
    except ET.ParseError as error:
        raise RuntimeError("Could not parse DASH manifest returned by TIDAL.") from error

    mpd_base = _base_url(root)
    period = _child(root, "Period")
    search_root = period if period is not None else root
    period_base = _base_url(search_root, mpd_base) if period is not None else mpd_base

    adaptation_sets = _children(search_root, "AdaptationSet")
    if not adaptation_sets:
        raise RuntimeError("DASH manifest does not contain an audio adaptation set.")

    adaptation_set = next(
        (node for node in adaptation_sets if (node.attrib.get("contentType") or "").lower() == "audio"),
        adaptation_sets[0],
    )
    adapt_base = _base_url(adaptation_set, period_base)

    # Check adaptation-set-level ContentProtection directly on this AdaptationSet.
    if _child(adaptation_set, "ContentProtection") is not None:
        raise RuntimeError("This stream is encrypted and cannot be downloaded.")

    representations = _children(adaptation_set, "Representation")
    if not representations:
        raise RuntimeError("DASH manifest does not contain any representations.")

    seen_codecs = []
    chosen = None
    for rep in representations:
        codecs = rep.attrib.get("codecs") or adaptation_set.attrib.get("codecs") or ""
        if codecs:
            seen_codecs.append(codecs)
        if "flac" in codecs.lower():
            chosen = rep
            break

    if chosen is None:
        codec_info = ", ".join(seen_codecs) if seen_codecs else "unknown"
        raise RuntimeError(f"Expected a FLAC stream, got codec: {codec_info}.")

    if _has_content_protection(chosen):
        raise RuntimeError("This stream is encrypted and cannot be downloaded.")

    rep_base = _base_url(chosen, adapt_base)
    raw_rate = chosen.attrib.get("audioSamplingRate") or adaptation_set.attrib.get("audioSamplingRate") or "44100"
    try:
        sample_rate = int(raw_rate)
    except ValueError:
        sample_rate = 44100

    template = _child(chosen, "SegmentTemplate")
    if template is None:
        template = _child(adaptation_set, "SegmentTemplate")

    urls: list[str] = []
    if template is not None:
        init_template = template.attrib.get("initialization")
        if init_template:
            urls.append(_segment_url(rep_base, init_template, chosen))

        media_template = template.attrib.get("media")
        timeline = _child(template, "SegmentTimeline")
        if not media_template or timeline is None or not _children(timeline, "S"):
            raise RuntimeError("DASH manifest has no media segment timeline.")
        try:
            number = int(template.attrib.get("startNumber", "1"))
        except ValueError as error:
            raise RuntimeError("DASH manifest contains an invalid startNumber.") from error
        timestamp = 0
        for entry in _children(timeline, "S"):
            try:
                timestamp = int(entry.get("t", timestamp))
                duration = int(entry.get("d", "0"))
                repeat = int(entry.get("r", "0"))
            except ValueError as error:
                raise RuntimeError("DASH manifest contains an invalid segment timeline.") from error
            if repeat < 0 or duration <= 0 or len(urls) + repeat >= 100_000:
                raise RuntimeError("DASH manifest uses an unsupported segment timeline.")
            for _ in range(repeat + 1):
                urls.append(_segment_url(rep_base, media_template, chosen, number, timestamp))
                number += 1
                timestamp += duration
    elif rep_base:
        urls.append(rep_base)

    if not urls:
        raise RuntimeError("DASH manifest did not contain any segment URLs.")
    if any(not url.startswith("https://") for url in urls):
        raise RuntimeError("TIDAL returned a non-HTTPS segment URL.")

    return urls, "FLAC", sample_rate


def _optional_gain(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if float(value) == 1.0:
        return None
    return float(value)


def _format_release_date(value):
    if not value:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)


def track_item(track):
    artist_obj = getattr(track, "artist", None)
    artist_name = artist_obj.name if artist_obj and getattr(artist_obj, "name", None) else ""
    raw_artists = getattr(track, "artists", None) or ()
    artists = tuple(a.name for a in raw_artists if getattr(a, "name", None))
    if not artists and artist_name:
        artists = (artist_name,)
    album = getattr(track, "album", None)
    album_artist_obj = getattr(album, "artist", None) if album else None
    album_artist = (
        album_artist_obj.name
        if album_artist_obj and getattr(album_artist_obj, "name", None)
        else artist_name
    )
    release_raw = (getattr(album, "release_date", None) if album else None) or getattr(
        track, "tidal_release_date", None
    )
    copyright_text = str(
        getattr(track, "copyright", None)
        or (getattr(album, "copyright", None) if album else None)
        or ""
    )
    raw_key = str(getattr(track, "key", None) or "").strip()
    raw_scale = str(getattr(track, "key_scale", None) or "").strip().upper()
    if raw_key and raw_key.upper() not in ("UNKNOWN", "NONE"):
        key_label = raw_key + ("m" if raw_scale == "MINOR" and not raw_key.endswith("m") else "")
    else:
        key_label = ""
    bpm = int(getattr(track, "bpm", 0) or 0)
    audio_quality = str(getattr(track, "audio_quality", "") or "")
    explicit = bool(getattr(track, "explicit", False))
    cover_url = album.image(640) if album and hasattr(album, "image") else ""
    return Item(
        str(track.id),
        track.name,
        artist_name,
        album.name if album else "",
        int(getattr(track, "duration", 0) or 0),
        cover_url=cover_url,
        artists=artists,
        album_artist=album_artist,
        track_number=int(getattr(track, "track_num", 0) or 0),
        total_tracks=int(getattr(album, "num_tracks", 0) or 0) if album else 0,
        disc_number=int(getattr(track, "volume_num", 0) or 0),
        total_discs=int(getattr(album, "num_volumes", 0) or 0) if album else 0,
        release_date=_format_release_date(release_raw),
        isrc=str(getattr(track, "isrc", None) or ""),
        copyright=copyright_text,
        bpm=bpm,
        key=key_label,
        audio_quality=audio_quality,
        explicit=explicit,
    )


def album_item(album):
    return Item(str(album.id), album.name, album.artist.name, kind="album",
                cover_url=album.image(640))


def parse_search(query):
    parts = query.strip().split(maxsplit=1)
    if parts and parts[0].casefold() in ("@t", "@a", "@al"):
        if len(parts) == 1:
            raise RuntimeError("Type a name after @t (track), @a (artist), or @al (album).")
        return parts[0].casefold(), parts[1].strip()
    return "", query.strip()


def title_matches(title, query):
    return all(word in title.casefold() for word in query.casefold().split())


class Service:
    def __init__(self, demo=False, state_dir=None):
        self.demo = demo
        self.session = tidalapi.Session()
        self.session.request_session.mount("https://", TimeoutAdapter())
        self.path = (Path(state_dir) if state_dir else
                     Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "tidal-tui") / "session.json"
        self.ready = demo
        self._quality_lock = threading.Lock()
        self._demo_favorites: set[str] = {"0", "2", "4"}

    def restore(self):
        if self.demo:
            return True
        if not self.path.exists():
            return False
        data = json.loads(self.path.read_text())
        if data.get("expiry_time"):
            data["expiry_time"] = datetime.fromisoformat(data["expiry_time"])
        self.ready = self.session.load_oauth_session(**data)
        if self.ready:
            self.save()
        return self.ready

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = {key: getattr(self.session, key) for key in
                ("token_type", "access_token", "refresh_token", "expiry_time")}
        if data["expiry_time"]:
            data["expiry_time"] = data["expiry_time"].isoformat()
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".session-")
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(data, file)
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)

    def login(self, display):
        if self.demo:
            return
        login, future = self.session.login_oauth()
        url = login.verification_uri_complete
        display(url if "://" in url else "https://" + url)
        future.result()
        self.ready = self.session.check_login()
        if not self.ready:
            raise RuntimeError("Login was not completed. Press L to retry.")
        self.save()

    def browse(self, view, query="", item=None):
        mode, query = parse_search(query) if view == "search" else ("", query)
        if self.demo:
            tracks = [
                Item(
                    str(i), title, artist, album, duration,
                    release_date=release, bpm=bpm, key=key, audio_quality=quality,
                )
                for i, (title, artist, album, duration, release, bpm, key, quality) in enumerate([
                    ("Weightless", "Marconi Union", "Ambient Transmissions", 489, "2011-10-16", 60, "Am", "LOSSLESS"),
                    ("Open Eye Signal", "Jon Hopkins", "Immunity", 473, "2013-06-03", 125, "Fm", "HI_RES_LOSSLESS"),
                    ("A Walk", "Tycho", "Dive", 316, "2011-11-08", 112, "G", "LOSSLESS"),
                    ("Kerala", "Bonobo", "Migration", 237, "2017-01-13", 118, "Cm", "HI_RES_LOSSLESS"),
                    ("Says", "Nils Frahm", "Spaces", 482, "2013-11-19", 96, "Dm", "HI_RES_LOSSLESS"),
                    ("Dayvan Cowboy", "Boards of Canada", "The Campfire Headphase", 300, "2005-10-17", 108, "D", "LOSSLESS"),
                ])
            ]
            if view == "playlists":
                return [Item("demo", "Late night / deep focus", "Demo collection", kind="playlist")]
            if view == "artist":
                return [t for t in tracks if t.artist == item.title]
            if view == "album":
                return [t for t in tracks if t.album == item.title]
            if mode == "@a":
                return [Item(t.id, t.artist, kind="artist") for t in tracks
                        if title_matches(t.artist, query)]
            if mode == "@al":
                return [Item(t.album.casefold(), t.album, t.artist, kind="album") for t in tracks
                        if title_matches(t.album, query)]
            if mode == "@t":
                return [t for t in tracks if title_matches(t.title, query)]
            return [t for t in tracks if query.lower() in f"{t.title} {t.artist} {t.album}".lower()]
        if not self.ready:
            raise RuntimeError("Press L to connect your TIDAL account.")
        if view == "search":
            if mode == "@a":
                return [Item(str(a.id), a.name, kind="artist") for a in
                        self.session.search(query, models=[tidalapi.Artist], limit=100)["artists"]]
            if mode == "@al":
                return [album_item(a) for a in
                        self.session.search(query, models=[tidalapi.Album], limit=100)["albums"]]
            tracks = self.session.search(query, models=[tidalapi.Track], limit=100)["tracks"]
            return [track_item(t) for t in tracks if mode != "@t" or title_matches(t.name, query)]
        if view == "artist":
            return [track_item(t) for t in self.session.artist(item.id).get_top_tracks(limit=100)]
        if view == "album":
            return [track_item(t) for t in all_track_pages(self.session.album(item.id).tracks)]
        if view == "playlists":
            return [Item(str(p.id), p.name, kind="playlist") for p in
                    all_pages(self.session.user.playlist_and_favorite_playlists)]
        if view == "playlist":
            return [track_item(t) for t in all_track_pages(self.session.playlist(item.id).tracks)
                    if isinstance(t, tidalapi.Track)]
        return [track_item(t) for t in all_track_pages(self.session.user.favorites.tracks)]

    def _require_ready(self):
        if not self.ready:
            raise RuntimeError("Press L to connect your TIDAL account.")

    def get_track(self, track_id) -> Item:
        self._require_ready()
        return track_item(self.session.track(track_id))

    def get_album(self, album_id) -> Item:
        self._require_ready()
        return album_item(self.session.album(album_id))

    def get_playlist(self, playlist_id) -> Item:
        self._require_ready()
        playlist = self.session.playlist(playlist_id)
        return Item(str(playlist.id), playlist.name, kind="playlist")

    def get_artist(self, artist_id) -> Item:
        self._require_ready()
        artist = self.session.artist(artist_id)
        return Item(str(artist.id), artist.name, kind="artist")

    def demo_favorite_ids(self) -> set[str]:
        return set(self._demo_favorites)

    def _fetch_lrclib_lyrics(self, item: Item) -> tuple[str, str]:
        """Fallback lookup on LRCLIB for free time-synced LRC lyrics."""
        if not item.title:
            return "", ""
        params: dict[str, str | int] = {"track_name": item.title}
        if item.artist:
            params["artist_name"] = item.artist
        if item.album:
            params["album_name"] = item.album
        if item.duration and item.duration > 0:
            params["duration"] = int(item.duration)
        try:
            resp = requests.get(
                "https://lrclib.net/api/get",
                params=params,
                headers={"User-Agent": "tidal-tui/0.1.0"},
                timeout=(2, 3),
            )
            if resp.status_code != 200:
                return "", ""
            data = resp.json()
            if not isinstance(data, dict):
                return "", ""
            return str(data.get("syncedLyrics") or ""), str(data.get("plainLyrics") or "")
        except (requests.RequestException, ValueError, OSError):
            return "", ""

    def lyrics_with_source(self, item: Item) -> tuple[str, str, str]:
        if self.demo:
            from .lyrics import demo_lyrics_for

            subtitles, plain = demo_lyrics_for(item)
            return subtitles, plain, "DEMO"
        self._require_ready()
        tidal_sub, tidal_plain = "", ""
        try:
            lyr = self.session.track(item.id).lyrics()
            tidal_sub = str(getattr(lyr, "subtitles", None) or "")
            tidal_plain = str(getattr(lyr, "text", None) or "")
        except (tidalapi.exceptions.MetadataNotAvailable, tidalapi.exceptions.ObjectNotFound):
            pass
        if tidal_sub.strip():
            return tidal_sub, tidal_plain, "TIDAL"
        lrc_sub, lrc_plain = self._fetch_lrclib_lyrics(item)
        if lrc_sub.strip():
            return lrc_sub, lrc_plain or tidal_plain, "LRCLIB"
        if tidal_plain.strip():
            return "", tidal_plain, "TIDAL"
        if lrc_plain.strip():
            return "", lrc_plain, "LRCLIB"
        return "", "", ""

    def lyrics(self, item: Item) -> tuple[str, str]:
        subtitles, plain, _ = self.lyrics_with_source(item)
        return subtitles, plain

    def track_radio(self, item: Item, limit: int = 30) -> list[Item]:
        if self.demo:
            import random

            tracks = self.browse("favorites")
            rest = [t for t in tracks if t.id != item.id]
            random.shuffle(rest)
            return [item, *rest]
        self._require_ready()
        try:
            raw = self.session.track(item.id).get_track_radio(limit=limit)
        except (tidalapi.exceptions.MetadataNotAvailable, tidalapi.exceptions.ObjectNotFound) as error:
            raise RuntimeError("No track radio available for this track.") from error
        result = [track_item(t) for t in raw]
        if result and all(t.id != item.id for t in result):
            result.insert(0, item)
        return result or [item]

    def toggle_favorite(self, item: Item, *, currently_favorite: bool) -> bool:
        if self.demo:
            if item.id in self._demo_favorites:
                self._demo_favorites.discard(item.id)
                return False
            self._demo_favorites.add(item.id)
            return True
        self._require_ready()
        if currently_favorite:
            self.session.user.favorites.remove_track(item.id)
            return False
        self.session.user.favorites.add_track(item.id)
        return True

    def stream(self, item):
        stream = self.session.track(item.id).get_stream()
        if not stream.is_bts:
            raise RuntimeError("This stream format is unsupported. Try another track.")
        manifest = json.loads(stream.get_manifest_data())
        if manifest.get("encryptionType", "NONE") != "NONE":
            raise RuntimeError("This track requires encrypted playback and cannot be played here.")
        urls = manifest.get("urls", [])
        if not urls or not urls[0].startswith("https://"):
            raise RuntimeError("TIDAL did not return a playable HTTPS stream.")
        return urls[0]

    def flac_stream(self, item, quality="hi_res", allow_mpd=True) -> FlacStream:
        if self.demo:
            raise RuntimeError("Downloads require a signed-in TIDAL account (unavailable in demo mode).")
        self._require_ready()

        if quality == "hi_res" and allow_mpd:
            candidates = [tidalapi.Quality.hi_res_lossless, tidalapi.Quality.high_lossless]
        else:
            candidates = [tidalapi.Quality.high_lossless]

        last_error = None
        for index, candidate in enumerate(candidates):
            has_fallback = index + 1 < len(candidates)
            try:
                with self._quality_lock:
                    config = getattr(self.session, "config", None)
                    prev_quality = config.quality if config is not None else None
                    if config is not None:
                        config.quality = candidate
                    try:
                        stream = self.session.track(item.id).get_stream()
                    finally:
                        if config is not None:
                            config.quality = prev_quality

                common = {
                    "audio_quality": str(getattr(stream, "audio_quality", "") or candidate),
                    "bit_depth": int(getattr(stream, "bit_depth", 16) or 16),
                    "sample_rate": int(getattr(stream, "sample_rate", 44100) or 44100),
                    "track_replay_gain": _optional_gain(getattr(stream, "track_replay_gain", None)),
                    "track_peak_amplitude": _optional_gain(getattr(stream, "track_peak_amplitude", None)),
                    "album_replay_gain": _optional_gain(getattr(stream, "album_replay_gain", None)),
                    "album_peak_amplitude": _optional_gain(getattr(stream, "album_peak_amplitude", None)),
                }

                if stream.is_bts:
                    manifest = json.loads(stream.get_manifest_data())
                    if manifest.get("encryptionType", "NONE") != "NONE":
                        raise RuntimeError("This track is encrypted and cannot be downloaded.")
                    codec = str(manifest.get("codecs", "")).upper()
                    if "FLAC" not in codec:
                        raise RuntimeError(
                            f"TIDAL returned a non-FLAC stream ({codec or 'unknown'}) for this track."
                        )
                    urls = manifest.get("urls", [])
                    if not urls or not urls[0].startswith("https://"):
                        raise RuntimeError("TIDAL did not return a downloadable HTTPS FLAC stream.")
                    return FlacStream(kind="bts", urls=[urls[0]], codec="FLAC", **common)

                if stream.is_mpd:
                    if not allow_mpd:
                        raise RuntimeError(
                            "This track uses a DASH FLAC stream, which requires ffmpeg to save as .flac. "
                            "Install ffmpeg and retry."
                        )
                    urls, codec, sample_rate = parse_mpd_manifest(stream.get_manifest_data())
                    common["sample_rate"] = sample_rate
                    return FlacStream(kind="mpd", urls=urls, codec=codec, **common)

                raise RuntimeError("This stream format is unsupported for FLAC download.")
            except Exception as error:
                if isinstance(error, RateLimitError):
                    raise
                rate_err = _extract_rate_limit_error(self.session, error)
                if rate_err is not None:
                    raise rate_err from error
                last_error = error
                if has_fallback:
                    continue
                if isinstance(error, tidalapi.exceptions.StreamNotAvailable):
                    raise RuntimeError("FLAC stream unavailable for this track.") from error
                if isinstance(error, RuntimeError):
                    raise
                raise RuntimeError("Could not fetch FLAC stream. Check track availability and your login.") from error

        raise RuntimeError(str(last_error) if last_error else "Could not fetch FLAC stream.")

    def aac_stream(self, item) -> FlacStream:
        """Fetch an unencrypted HTTPS AAC (BTS) stream for MP3 transcode fallback."""
        if self.demo:
            raise RuntimeError("Downloads require a signed-in TIDAL account (unavailable in demo mode).")
        self._require_ready()

        candidates = [tidalapi.Quality.low_320k, tidalapi.Quality.low_96k]
        last_error = None
        for index, candidate in enumerate(candidates):
            has_fallback = index + 1 < len(candidates)
            try:
                with self._quality_lock:
                    config = getattr(self.session, "config", None)
                    prev_quality = config.quality if config is not None else None
                    if config is not None:
                        config.quality = candidate
                    try:
                        stream = self.session.track(item.id).get_stream()
                    finally:
                        if config is not None:
                            config.quality = prev_quality

                if not stream.is_bts:
                    raise RuntimeError("This stream format is unsupported for MP3 fallback.")
                manifest = json.loads(stream.get_manifest_data())
                if manifest.get("encryptionType", "NONE") != "NONE":
                    raise RuntimeError("This track is encrypted and cannot be downloaded.")
                urls = manifest.get("urls", [])
                if not urls or not urls[0].startswith("https://"):
                    raise RuntimeError("TIDAL did not return a downloadable HTTPS audio stream.")
                codec = str(manifest.get("codecs", "AAC")).upper()
                return FlacStream(
                    kind="bts",
                    urls=[urls[0]],
                    codec=codec,
                    audio_quality=str(getattr(stream, "audio_quality", "") or candidate),
                    bit_depth=0,
                    sample_rate=int(getattr(stream, "sample_rate", 44100) or 44100),
                )
            except Exception as error:
                if isinstance(error, RateLimitError):
                    raise
                rate_err = _extract_rate_limit_error(self.session, error)
                if rate_err is not None:
                    raise rate_err from error
                last_error = error
                if "encrypted" in str(error).lower():
                    raise
                if has_fallback:
                    continue
                if isinstance(error, tidalapi.exceptions.StreamNotAvailable):
                    raise RuntimeError("Audio stream unavailable for MP3 fallback.") from error
                if isinstance(error, RuntimeError):
                    raise
                raise RuntimeError("Could not fetch audio stream for MP3 fallback.") from error

        raise RuntimeError(str(last_error) if last_error else "Could not fetch audio stream.")
