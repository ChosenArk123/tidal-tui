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
