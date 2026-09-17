import json
import stat
from types import SimpleNamespace

import pytest

from tidal_tui.service import Service, Item


def test_session_saved_privately_and_restored(tmp_path):
    service = Service(state_dir=tmp_path)
    service.session = SimpleNamespace(token_type="Bearer", access_token="example",
                                      refresh_token="refresh", expiry_time=None)
    service.save()
    assert stat.S_IMODE(service.path.stat().st_mode) == 0o600
    assert json.loads(service.path.read_text())["access_token"] == "example"
    service.session.load_oauth_session = lambda **kwargs: kwargs["access_token"] == "example"
    assert service.restore()


@pytest.mark.parametrize("manifest,success", [
    ({"urls": ["https://example.com/audio"], "encryptionType": "NONE"}, True),
    ({"urls": ["https://example.com/audio"], "encryptionType": "AES"}, False),
    ({"urls": []}, False),
    ({"urls": ["file:///etc/passwd"]}, False),
])
def test_stream_validation(manifest, success):
    service = Service()
    stream = SimpleNamespace(is_bts=True, get_manifest_data=lambda: json.dumps(manifest))
    service.session = SimpleNamespace(track=lambda _: SimpleNamespace(get_stream=lambda: stream))
    if success:
        assert service.stream(Item("1", "Song")) == "https://example.com/audio"
    else:
        with pytest.raises(RuntimeError):
            service.stream(Item("1", "Song"))


def test_playlists_include_saved_and_created_across_pages():
    service = Service()
    service.ready = True
    playlists = [SimpleNamespace(id=str(i), name=f"Playlist {i}") for i in range(65)]
    calls = []
    def combined(limit, offset):
        calls.append(offset)
        return playlists[offset:offset + limit]
    service.session = SimpleNamespace(user=SimpleNamespace(playlist_and_favorite_playlists=combined))
    result = service.browse("playlists")
    assert len(result) == 65
    assert calls == [0, 50]
    assert result[-1].title == "Playlist 64"


@pytest.mark.parametrize("query,titles", [
    ("@t Weightless", ["Weightless"]),
    ("@t Tycho", []),
    (" @T  open signal ", ["Open Eye Signal"]),
    ("@a Tycho", ["Tycho"]),
    ("@al Dive", ["Dive"]),
    ("@a Weightless", []),
    ("Tycho", ["A Walk"]),
])
def test_search_prefixes_demo(query, titles):
    assert [t.title for t in Service(demo=True).browse("search", query)] == titles


@pytest.mark.parametrize("query", ["@t", " @A  "])
def test_search_prefix_requires_query(query):
    with pytest.raises(RuntimeError, match="Type a name"):
        Service(demo=True).browse("search", query)


def test_search_routes_to_catalog_models_and_opens_artist_or_album():
    import tidalapi

    service = Service()
    service.ready = True
    track = SimpleNamespace(id=1, name="Weightless", artist=SimpleNamespace(name="Marconi Union"),
                            album=None, duration=489)
    unrelated = SimpleNamespace(id=2, name="Another song")
    calls = []

    album = SimpleNamespace(id=4, name="Ambient Transmissions", artist=SimpleNamespace(name="Marconi Union"),
                            image=lambda size: "https://example.test/cover.jpg")

    def search(query, models, limit):
        calls.append((query, models))
        return {"tracks": [track, unrelated], "artists": [SimpleNamespace(id=3, name="Marconi Union")],
                "albums": [album]}

    service.session = SimpleNamespace(search=search, artist=lambda id: SimpleNamespace(get_top_tracks=lambda limit: [track]),
                                      album=lambda id: SimpleNamespace(tracks=lambda: [track]))
    assert [t.title for t in service.browse("search", "@t Weightless")] == ["Weightless"]
    artist = service.browse("search", "@a Marconi")[0]
    assert artist.kind == "artist"
    assert service.browse("artist", item=artist)[0].title == "Weightless"
    album_result = service.browse("search", "@al Ambient")[0]
    assert album_result.kind == "album"
    assert service.browse("album", item=album_result)[0].title == "Weightless"
    assert calls == [("Weightless", [tidalapi.Track]), ("Marconi", [tidalapi.Artist]),
                     ("Ambient", [tidalapi.Album])]
