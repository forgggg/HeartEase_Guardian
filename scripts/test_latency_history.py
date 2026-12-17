import csv

import pytest

from scripts.update_latency_history import HISTORY, KEYS, read_rows, update


def new_batch(tmp_path, mutate=None):
    history = tmp_path / "history.csv"
    history.write_bytes(HISTORY.read_bytes())
    _, rows = read_rows(history)
    batch = tmp_path / "new.csv"
    with batch.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=[*KEYS, "复测整轮秒", "复测核验"], extrasaction="ignore")
        writer.writeheader()
        for i, row in enumerate(rows):
            row.update(复测整轮秒=str(50 - i), 复测核验="通过" if i else "未通过")
            if mutate and i == 0:
                row.update(mutate)
            writer.writerow(row)
    return history, batch


def test_add_is_ranked_without_removing_failed_requests(tmp_path):
    history, batch = new_batch(tmp_path)
    before = update(history)
    samples = update(history, ("复测", batch))
    assert samples[:-1] == before
    assert samples[-1]["times"] == list(range(1, 51))
    assert samples[-1]["verified"] == 49
    assert update(history) == samples
    with pytest.raises(ValueError, match="禁止覆盖"):
        update(history, ("复测", batch))


@pytest.mark.parametrize("mutation", [
    {"题号": "other"}, {"模拟问句": "改动题目"}, {"复测整轮秒": "nan"}, {"复测核验": ""},
])
def test_reject_incomparable_input_before_writing(tmp_path, mutation):
    history, batch = new_batch(tmp_path, mutation)
    with pytest.raises(ValueError):
        update(history, ("复测", batch))
    assert history.read_bytes() == HISTORY.read_bytes()
