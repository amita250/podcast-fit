from podcast_fit.auth import SCOPES


def test_never_asks_to_change_playlist_covers():
    assert "ugc-image-upload" not in SCOPES


def test_only_the_scopes_we_need():
    assert set(SCOPES) == {
        "user-library-read", "user-read-playback-position",
        "playlist-read-private", "playlist-modify-private", "playlist-modify-public",
    }
