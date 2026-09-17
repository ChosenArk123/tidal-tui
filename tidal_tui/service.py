from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile

import tidalapi
from requests.adapters import HTTPAdapter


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


@dataclass
class Item:
    id: str
    title: str
    artist: str = ""
    album: str = ""
    duration: int = 0
    kind: str = "track"
    cover_url: str = ""


def track_item(track):
    return Item(str(track.id), track.name, track.artist.name,
                track.album.name if track.album else "", int(track.duration),
                cover_url=track.album.image(640) if track.album else "")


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
            tracks = [Item(str(i), title, artist, album, duration) for i, (title, artist, album, duration) in enumerate([
                ("Weightless", "Marconi Union", "Ambient Transmissions", 489),
                ("Open Eye Signal", "Jon Hopkins", "Immunity", 473),
                ("A Walk", "Tycho", "Dive", 316),
                ("Kerala", "Bonobo", "Migration", 237),
                ("Says", "Nils Frahm", "Spaces", 482),
                ("Dayvan Cowboy", "Boards of Canada", "The Campfire Headphase", 300),
            ])]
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
            return [track_item(t) for t in self.session.album(item.id).tracks()]
        if view == "playlists":
            return [Item(str(p.id), p.name, kind="playlist") for p in
                    all_pages(self.session.user.playlist_and_favorite_playlists)]
        if view == "playlist":
            return [track_item(t) for t in self.session.playlist(item.id).tracks() if isinstance(t, tidalapi.Track)]
        return [track_item(t) for t in self.session.user.favorites.tracks()]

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
