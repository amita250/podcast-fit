import pytest
import yaml

from podcast_fit.config import ConfigError, load_secrets, parse_config


def base_profile(**overrides) -> dict:
    profile = {
        "name": "Walk",
        "playlist_id": "pl1",
        "min_minutes": 20,
        "max_minutes": 30,
    }
    profile.update(overrides)
    return profile


def test_minimal_profile_gets_defaults():
    config = parse_config({"profiles": [base_profile()]})
    profile = config.profiles[0]
    assert (profile.min_count, profile.max_count) == (4, 7)
    assert profile.rotate_after_days == 14
    assert profile.include_saved is True and profile.saved_within_days == 60
    assert profile.rules.max_age_days == 120
    assert profile.shows == "followed"
    assert profile.rules.use_remaining_time is True
    assert config.market == "IL"
    assert config.rotation_memory_days == 60


def test_v1_target_count_still_loads_as_fixed_size():
    profile = parse_config({"profiles": [base_profile(target_count=8)]}).profiles[0]
    assert (profile.min_count, profile.max_count) == (8, 8)


def test_min_and_max_count():
    profile = parse_config(
        {"profiles": [base_profile(min_count=4, max_count=6)]}).profiles[0]
    assert (profile.min_count, profile.max_count) == (4, 6)


def test_max_age_can_be_turned_off():
    profile = parse_config({"profiles": [base_profile(max_age_days=None)]}).profiles[0]
    assert profile.rules.max_age_days is None


def test_started_episodes_default_and_override():
    assert parse_config({"profiles": [base_profile()]}).profiles[0].rules.started_episodes == "last"
    config = parse_config({"profiles": [base_profile(started_episodes="exclude")]})
    assert config.profiles[0].rules.started_episodes == "exclude"


def test_explicit_show_list():
    config = parse_config({"profiles": [base_profile(shows=["a", "b"])]})
    assert config.profiles[0].shows == ("a", "b")


def test_example_config_is_valid():
    with open("config.example.yaml", encoding="utf-8") as fh:
        config = parse_config(yaml.safe_load(fh))
    assert len(config.profiles) >= 1


@pytest.mark.parametrize("bad, message", [
    ({}, "profiles"),
    ({"profiles": []}, "profiles"),
    ({"profiles": [base_profile(playlist_id="")]}, "playlist_id"),
    ({"profiles": [base_profile(min_minutes=40, max_minutes=30)]}, "greater"),
    ({"profiles": [base_profile(shows="everything")]}, "shows"),
    ({"profiles": [base_profile(shows=[])]}, "shows"),
    ({"profiles": [base_profile(target_count=0)]}, "target_count"),
    ({"profiles": [base_profile(min_count=0)]}, "min_count"),
    ({"profiles": [base_profile(min_count=5, max_count=3)]}, "max_count"),
    ({"profiles": [base_profile(rotate_after_days="soon")]}, "rotate_after_days"),
    ({"profiles": [base_profile(started_episodes="maybe")]}, "started_episodes"),
    ({"profiles": [base_profile(), base_profile()]}, "unique"),
])
def test_invalid_configs(bad, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(bad)


def test_missing_secrets_are_listed(monkeypatch):
    for name in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match="SPOTIFY_CLIENT_ID.*SPOTIFY_REFRESH_TOKEN"):
        load_secrets(env_path=None)


def test_refresh_token_optional_for_login(monkeypatch):
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "secret")
    monkeypatch.delenv("SPOTIFY_REFRESH_TOKEN", raising=False)
    secrets_ = load_secrets(env_path=None, require_refresh_token=False)
    assert secrets_.refresh_token is None
