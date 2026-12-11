from .. import archive, config


def _seed_batches(tmp_path, batch_ids):
    """Create empty full-size zips under items/covers_0014 for each batch_id and
    return their absolute paths. get_pending() only globs these names; it never
    reads the contents, so empty files are enough.
    """
    item_dir = tmp_path / "items" / "covers_0014"
    item_dir.mkdir(parents=True)
    paths = []
    for batch_id in batch_ids:
        p = item_dir / f"covers_0014_{batch_id}.zip"
        p.touch()
        paths.append(str(p))
    return paths


def test_get_pending_without_bounds_returns_every_zip(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_root", str(tmp_path), raising=False)
    paths = _seed_batches(tmp_path, ["65", "66", "67"])
    assert archive.Batch.get_pending() == sorted(paths)


def test_get_pending_start_id_drops_lower_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_root", str(tmp_path), raising=False)
    _seed_batches(tmp_path, ["65", "66", "67"])
    # covers_0014_66 starts at 14_660_000; start_id keeps batches at or above it.
    pending = archive.Batch.get_pending(start_id=14_660_000)
    assert [archive.Batch.zip_path_to_item_and_batch_id(p) for p in pending] == [
        ("0014", "66"),
        ("0014", "67"),
    ]


def test_get_pending_end_id_drops_higher_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_root", str(tmp_path), raising=False)
    _seed_batches(tmp_path, ["65", "66", "67"])
    # covers_0014_66 starts at 14_660_000; end_id keeps batches at or below it.
    pending = archive.Batch.get_pending(end_id=14_660_000)
    assert [archive.Batch.zip_path_to_item_and_batch_id(p) for p in pending] == [
        ("0014", "65"),
        ("0014", "66"),
    ]


def test_get_pending_start_and_end_id_select_one_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_root", str(tmp_path), raising=False)
    _seed_batches(tmp_path, ["65", "66", "67"])
    pending = archive.Batch.get_pending(start_id=14_660_000, end_id=14_660_000)
    assert [archive.Batch.zip_path_to_item_and_batch_id(p) for p in pending] == [("0014", "66")]


def test_process_pending_passes_bounds_through_to_get_pending(monkeypatch):
    seen = {}

    def fake_get_pending(start_id=None, end_id=None):
        seen["start_id"] = start_id
        seen["end_id"] = end_id
        return []

    monkeypatch.setattr(archive.Batch, "get_pending", staticmethod(fake_get_pending))
    archive.Batch.process_pending(start_id=14_670_000, end_id=14_690_000)
    assert seen == {"start_id": 14_670_000, "end_id": 14_690_000}


def test_get_filename():
    # Basic usage
    assert archive.Batch.get_relpath("0008", "80") == "covers_0008/covers_0008_80"

    # Sizes
    assert archive.Batch.get_relpath("0008", "80", size="s") == "s_covers_0008/s_covers_0008_80"
    assert archive.Batch.get_relpath("0008", "80", size="m") == "m_covers_0008/m_covers_0008_80"
    assert archive.Batch.get_relpath("0008", "80", size="l") == "l_covers_0008/l_covers_0008_80"

    # Ext
    assert archive.Batch.get_relpath("0008", "80", ext="tar") == "covers_0008/covers_0008_80.tar"

    # Ext + Size
    assert archive.Batch.get_relpath("0008", "80", size="l", ext="zip") == "l_covers_0008/l_covers_0008_80.zip"


def test_get_batch_end_id():
    assert archive.CoverDB._get_batch_end_id(start_id=8820500) == 8830000


def test_id_to_item_and_batch_id():
    assert archive.Cover.id_to_item_and_batch_id(987_654_321) == ("0987", "65")
