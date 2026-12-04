from datetime import date

from podcast_fit.state import RotationMemory

TODAY = date(2026, 12, 4)


def test_round_trip(tmp_path):
    path = tmp_path / "state" / "rotation.json"
    memory = RotationMemory()
    memory.record(["spotify:episode:a"], TODAY)
    memory.save(path)
    assert RotationMemory.load(path).rotated == {"spotify:episode:a": TODAY}


def test_recently_rotated_only_within_memory_window():
    memory = RotationMemory({"spotify:episode:old": date(2026, 9, 1),
                             "spotify:episode:new": date(2026, 11, 20)})
    assert memory.recently_rotated(TODAY, memory_days=60) == {"spotify:episode:new"}


def test_prune():
    memory = RotationMemory({"spotify:episode:old": date(2026, 9, 1)})
    memory.prune(TODAY, memory_days=60)
    assert memory.rotated == {}


def test_missing_file_is_empty(tmp_path):
    memory = RotationMemory.load(tmp_path / "nope.json")
    assert memory.rotated == {} and memory.warning is None


def test_corrupt_file_is_empty_with_warning(tmp_path):
    path = tmp_path / "rotation.json"
    path.write_text("{not json", encoding="utf-8")
    memory = RotationMemory.load(path)
    assert memory.rotated == {} and "unreadable" in memory.warning


def test_holds_no_titles(tmp_path):
    path = tmp_path / "rotation.json"
    memory = RotationMemory()
    memory.record(["spotify:episode:a"], TODAY)
    memory.save(path)
    assert set(path.read_text()) <= set('{}[]":,-\n abcdefghijklmnopqrstuvwxyz0123456789')
