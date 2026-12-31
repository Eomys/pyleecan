"""Failure handling and search budgets for HDF5 path saves."""

from errno import ENOMEM, ENOSPC
from importlib import import_module
from io import BytesIO
from itertools import product
import os
from threading import local

import h5py
import numpy as np
import pytest

from pyleecan.Classes.OPMatrix import OPMatrix
from pyleecan.Functions.load import load
from pyleecan.Functions.Load.load_hdf5 import load_hdf5
from pyleecan.Functions.Save.save_hdf5 import save_hdf5

writer = import_module("pyleecan.Functions.Save.save_hdf5")


def matrix(first=2, second=1.25):
    return OPMatrix(N0=np.array([first, None, second], object))


@pytest.fixture
def cold(monkeypatch):
    monkeypatch.setattr(writer._hdf5_layout, "_last", local())


@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize(
    "failure", ["write", "interrupt", "sync", "replace", "incomplete"]
)
def test_atomic_save_keeps_old_bytes_and_cleans_up(
    tmp_path, monkeypatch, exists, failure
):
    path = tmp_path / "points.h5"
    if exists:
        matrix().save(str(path))
        original = path.read_bytes()

    def partial(file, data):
        file["partial"] = [1, 2]
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "write":
            raise OSError(ENOSPC, "out of space")

    def blocked(*args):
        raise PermissionError("busy")

    if failure in ("write", "interrupt", "incomplete"):
        monkeypatch.setattr(writer, "_write_hdf5_data", partial)
    elif failure == "sync":
        monkeypatch.setattr(writer.os, "fsync", blocked)
    else:
        monkeypatch.setattr(writer.os, "replace", blocked)
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else OSError):
        matrix(37).save(str(path))
    if exists:
        assert path.read_bytes() == original
        assert load(str(path)).N0[0] == 2
    assert list(tmp_path.iterdir()) == ([path] if exists else [])


@pytest.mark.parametrize("mode", ["auto", "compact", "legacy"])
def test_atomic_replacement_occurs_only_after_close(tmp_path, monkeypatch, mode):
    path = tmp_path / "points.h5"
    matrix().save(str(path))
    original = path.read_bytes()
    replace = os.replace
    calls = []

    def checked(source, dest):
        assert os.path.dirname(source) == str(tmp_path)
        assert os.path.samefile(dest, path)
        assert path.read_bytes() == original
        assert load(source).N0.tolist() == [7, None, 1.25]
        calls.append(source)
        replace(source, dest)

    monkeypatch.setattr(writer.os, "replace", checked)
    save_hdf5(matrix(7), path, hdf5_op_format=mode)
    assert len(calls) == 1 and list(tmp_path.iterdir()) == [path]
    assert load(str(path)).N0[0] == 7


@pytest.mark.parametrize("code,locked", [(5, False), (32, True), (33, False)])
def test_windows_replace_retries_only_the_rename(tmp_path, monkeypatch, code, locked):
    path = tmp_path / "busy.h5"
    matrix().save(str(path))
    before = path.read_bytes()
    rename = os.replace
    attempts = []
    delays = []

    def busy(source, target):
        attempts.append(source)
        assert path.read_bytes() == before
        if locked or len(attempts) == 1:
            error = PermissionError("temporarily locked")
            error.winerror = code
            raise error
        rename(source, target)

    monkeypatch.setattr(writer, "sleep", delays.append)
    monkeypatch.setattr(writer.os, "replace", busy)
    if locked:
        with pytest.raises(PermissionError):
            matrix(7).save(str(path))
        assert path.read_bytes() == before
        assert len(attempts) == 4 and sum(delays) <= 0.1
    else:
        matrix(7).save(str(path))
        assert load(str(path)).N0[0] == 7
        assert len(attempts) == 2 and len(delays) == 1
    assert len(set(attempts)) == 1 and list(tmp_path.iterdir()) == [path]


def test_read_only_path_is_not_replaced(tmp_path):
    path = tmp_path / "protected.h5"
    matrix().save(str(path))
    original = path.read_bytes()
    path.chmod(0o444)
    try:
        with pytest.raises(PermissionError):
            matrix(8).save(str(path))
        assert path.read_bytes() == original
    finally:
        path.chmod(0o600)


def test_non_file_destination(tmp_path):
    folder = tmp_path / "folder.h5"
    folder.mkdir()
    with pytest.raises(OSError):
        matrix().save(str(folder))
    assert list(tmp_path.iterdir()) == [folder]


def test_bytes_paths_and_file_objects(tmp_path):
    path = tmp_path / "numeric.h5"
    save_hdf5(matrix(), os.fsencode(path), hdf5_op_format="auto")
    assert load(str(path)).N0[0] == 2
    stream = BytesIO()
    save_hdf5(matrix(7), stream, hdf5_op_format="auto")
    assert not stream.closed
    assert load_hdf5(stream)[1]["N0"] == [7, None, 1.25]


@pytest.mark.parametrize(
    "failure", ["prescan", "memory", "enomem", "single", "aggregate"]
)
def test_search_pressure_falls_back_without_partial_layout(
    tmp_path, monkeypatch, cold, failure
):
    path = tmp_path / "bounded.h5"
    calls = []
    real_size = writer._layout_size

    def measured(plan):
        calls.append(1)
        if failure == "memory":
            raise MemoryError
        if failure == "enomem":
            raise OSError(ENOMEM, "insufficient memory")
        return real_size(plan)

    if failure == "prescan":

        def no_memory(data):
            raise MemoryError

        monkeypatch.setattr(writer, "_layout_columns", no_memory)
    if failure == "single":
        monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 2048)
    if failure == "aggregate":
        monkeypatch.setattr(writer, "_MAX_TRIAL_BYTES", 12000)
    monkeypatch.setattr(writer, "_layout_size", measured)

    def unexpected(*args):
        pytest.fail("An incomplete candidate reached the final writer")

    original = writer._copy_candidate

    def check_candidate(parent, name, source):
        if parent.file.driver != "core":
            unexpected()
        return original(parent, name, source)

    monkeypatch.setattr(writer, "_copy_candidate", check_candidate)
    before = h5py.h5f.get_obj_count(h5py.h5f.OBJ_ALL, h5py.h5f.OBJ_FILE)
    obj = matrix(2**64 - 1, -0.0)
    obj.save(str(path), hdf5_op_format="auto")
    assert len(calls) == {"prescan": 0, "aggregate": 2}.get(failure, 1)
    assert not hasattr(writer._hdf5_layout._last, "key")
    result = load(str(path)).N0
    assert result.tolist() == obj.N0.tolist() and np.signbit(result[-1])
    assert h5py.h5f.get_obj_count(h5py.h5f.OBJ_ALL, h5py.h5f.OBJ_FILE) == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("kind", ["groups", "unicode"])
def test_metadata_heavy_inputs_skip_trials(tmp_path, monkeypatch, kind):
    def unexpected(*args):
        pytest.fail("Unexpected whole-file trial")

    monkeypatch.setattr(writer, "_MAX_TRIAL_FIELDS", 64)
    monkeypatch.setattr(writer, "_layout_size", unexpected)
    extra = (
        {str(i): {} for i in range(80)} if kind == "groups" else np.array(["a"] * 80)
    )
    data = {"matrix": matrix().as_dict(type_handle_ndarray=2), "meta": {"items": extra}}
    path = tmp_path / "metadata.h5"
    save_hdf5(None, path, data, hdf5_op_format="auto")
    with h5py.File(path) as saved:
        assert len(saved["meta/items"]) == 80
        assert "N0" in saved["matrix"]


def test_repeated_saves_reuse_only_layout(tmp_path, monkeypatch, cold):
    path = str(tmp_path / "points.h5")
    trials = []
    original = writer._layout_size

    def count(plan):
        trials.append(1)
        return original(plan)

    monkeypatch.setattr(writer, "_layout_size", count)
    for value, expected in [
        (1, 2),
        (99, 2),
        (2**53 + 1, 4),
        (2**63, 6),
        (2**64 - 1, 6),
    ]:
        obj = matrix(value, -0.0)
        obj.save(path, hdf5_op_format="auto")
        restored = load(path)
        assert len(trials) == expected
        assert int(restored.N0[0]) == value and np.signbit(restored.N0[-1])
    obj.N0[:] = [None, 2**63, 1.0]
    obj.save(path, hdf5_op_format="auto")
    assert len(trials) == 8
    assert load(path).N0.tolist() == [None, 2**63, 1.0]


def test_mixed_short_and_compressed_columns_are_not_cached(tmp_path, monkeypatch, cold):
    path = str(tmp_path / "mixed.h5")
    for values in (np.zeros(1024, object), np.arange(1024).astype(object)):
        values[17] = None
        obj = matrix()
        obj.Iq_ref = values
        obj.save(path, hdf5_op_format="auto")
        assert load(path).Iq_ref.tolist() == values.tolist()
        assert not hasattr(writer._hdf5_layout._last, "key")


def test_noncontiguous_data_and_duplicate_arrays(tmp_path, cold):
    path = str(tmp_path / "views.h5")
    arr = np.arange(12, dtype=float).reshape(3, 4)[:, 1]
    arr.setflags(write=False)
    obj = matrix()
    obj.Id_ref = arr
    obj.Iq_ref = arr
    for _ in range(2):
        obj.save(path, hdf5_op_format="auto")
        restored = load(path)
        assert restored.Id_ref.tolist() == restored.Iq_ref.tolist() == arr.tolist()
        assert obj.Id_ref is arr and not arr.flags.writeable


@pytest.mark.parametrize("mode", ["auto", "compact"])
@pytest.mark.parametrize(
    "pool",
    [
        [None],
        [None, -0.0, np.nan, np.inf, -np.inf, 7.25],
        [-(2**63), None, 2**53 + 1, 2**63 - 1],
        [2**63, None, 2**64 - 1],
        [2**64 - 1, -1, 2.5, None],
        [np.float32(0.25), None, np.uint64(2**64 - 1)],
    ],
)
def test_long_series_keep_exact_types_and_markers(tmp_path, mode, pool):
    path = str(tmp_path / "long.h5")
    for n in (127, 128, 4097):
        series = np.resize(np.array(pool, dtype=object), n)[::-1]
        series.flags.writeable = False
        matrix = OPMatrix(N0=series)
        with np.errstate(all="raise"):
            matrix.save(path, hdf5_op_format=mode)
        result = load(path).N0
        expected = [x.item() if isinstance(x, np.generic) else x for x in series]
        tags = [
            0 if x is None else 1 if isinstance(x, float) else 2 if x < 2**63 else 3
            for x in expected
        ]
        with h5py.File(path) as saved:
            assert saved["N0/types"][:].tolist() == tags
            for tag, name in enumerate(("float64", "int64", "uint64"), 1):
                assert (name in saved["N0"]) == (tag in tags)
        assert result.shape == series.shape
        for actual, original in zip(result, expected):
            if original is None:
                assert actual is None
            elif isinstance(original, int):
                assert int(actual) == original
            elif np.isnan(original):
                assert np.isnan(actual)
            else:
                assert actual == original and np.signbit(actual) == np.signbit(original)
        assert matrix.N0 is series and not matrix.N0.flags.writeable


@pytest.mark.parametrize("invalid", [2**64, -(2**63) - 1, True, "NoneValue"])
def test_long_series_still_reject_bad_last_row(tmp_path, invalid):
    series = np.array([None] + [2] * 126 + [invalid], object)
    with pytest.raises((TypeError, OverflowError), match="row 128"):
        OPMatrix(N0=series).save(str(tmp_path / "bad.h5"), hdf5_op_format="auto")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("order", ["first", "last", "nested", "strided"])
def test_large_fixed_width_data_uses_bounded_trials(tmp_path, monkeypatch, cold, order):
    path = tmp_path / "large.h5"
    monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 128 * 1024)
    sizes = []
    measure = writer._layout_size

    def count(plan):
        size = measure(plan)
        sizes.append(size)
        return size

    monkeypatch.setattr(writer, "_layout_size", count)
    bulk = np.arange(65536, dtype=">i8").reshape(256, 256)
    if order == "strided":
        bulk = bulk[::-1, ::2]
    obj = matrix(2, 2).as_dict(type_handle_ndarray=2)
    data = (
        {"bulk": bulk, "points": obj}
        if order == "first"
        else {"points": obj, "bulk": bulk}
    )
    if order == "nested":
        data = {"inner": data}
    for value in (47, 53):
        bulk[-1, -1] = value
        save_hdf5(None, path, data, hdf5_op_format="auto")
        with h5py.File(path) as file:
            group = file["inner"] if order == "nested" else file
            assert group["bulk"].dtype == bulk.dtype
            assert np.array_equal(group["bulk"][()], bulk)
        assert len(sizes) == 2 and max(sizes) <= writer._MAX_IMAGE_BYTES


@pytest.mark.parametrize(
    "case", ["unsupported", "prepare", "memory", "too_many", "list"]
)
def test_reduced_trial_never_writes_unbounded_input(tmp_path, monkeypatch, cold, case):
    def fail(*args, **kwargs):
        pytest.fail("Unbounded image reached the trial driver")

    def exhausted(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 128 * 1024)
    monkeypatch.setattr(writer, "_layout_size", fail)
    bulk = np.arange(65536)
    data = {"points": matrix().as_dict(type_handle_ndarray=2), "bulk": bulk}
    if case == "unsupported":
        data["other"] = 2j
    elif case == "prepare":
        monkeypatch.setattr(writer._hdf5_layout, "prepare", lambda *a, **k: None)
    elif case == "memory":
        monkeypatch.setattr(writer._hdf5_layout, "prepare", exhausted)
    elif case == "too_many":
        data.update({str(i): bulk for i in range(32)})
    else:
        data["bulk"] = [bulk]
    path = tmp_path / "fallback.h5"
    save_hdf5(None, path, data, hdf5_op_format="auto")
    with h5py.File(path) as saved:
        assert np.array_equal(saved["bulk"][()], np.asarray(data["bulk"]))
        assert "N0" in saved["points"]


@pytest.mark.parametrize("repeat", [False, True])
def test_disk_trials_match_every_full_write(tmp_path, monkeypatch, cold, repeat):
    path = tmp_path / "points-旧.h5"
    obj = OPMatrix(
        N0=np.array([2, 2, None, 2], object),
        Id_ref=np.array([1, 0.25, None, 2**64 - 1], object),
    )
    bulk = np.arange(32768, dtype=">i8").reshape(16, 32, 64)
    data = {"matrix": obj.as_dict(type_handle_ndarray=2), "inner": {"bulk": bulk}}
    if repeat:
        data = {"initial": bulk, **data}
        monkeypatch.setattr(writer._hdf5_layout, "sparse_hint", lambda path: None)
    monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 192 * 1024)
    measure = writer._layout_size
    lengths = []

    def record(plan):
        cost = measure(plan)
        assert plan.path and plan.reserved == (1 + repeat) * (
            bulk.nbytes - bulk.itemsize
        )
        assert cost + plan.reserved == os.path.getsize(plan.path)
        with h5py.File(plan.path) as trial:
            dataset = trial["inner/bulk"]
            assert dataset.shape == bulk.shape and dataset.dtype == bulk.dtype
            assert dataset.id.get_storage_size() == bulk.nbytes
            assert (
                dataset.id.get_create_plist().get_fill_time()
                == h5py.h5d.FILL_TIME_NEVER
            )
        lengths.append(cost + plan.reserved)
        return cost

    monkeypatch.setattr(writer, "_layout_size", record)
    for last in (55, 66):
        bulk[-1, -1, -1] = last
        save_hdf5(None, path, data, hdf5_op_format="auto")
        assert len(lengths) == 4
        assert path.stat().st_size == min(lengths)
        with h5py.File(path) as real:
            assert np.array_equal(real["inner/bulk"][()], bulk)
            if repeat:
                assert np.array_equal(real["initial"][()], bulk)

    # Force every representation through the regular writer, without any trials.
    short = writer._write_short_column

    def force(file, group, name, values):
        if legacy[name]:
            return writer._write_nullable_column(file, group, name, values)
        return short(file, group, name, values)

    monkeypatch.setattr(writer, "_plan_auto", lambda *a, **k: None)
    monkeypatch.setattr(writer, "_write_short_column", force)
    monkeypatch.setattr(
        writer, "_column_size", lambda source, key: int(key == "legacy")
    )
    actual = []
    for first, second in product((True, False), repeat=2):
        legacy = {"N0": first, "Id_ref": second}
        save_hdf5(None, path, data, hdf5_op_format="auto")
        actual.append(path.stat().st_size)
    assert lengths == actual
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "failure", [OSError(ENOSPC, "full"), KeyboardInterrupt(), MemoryError(), "limit"]
)
def test_aborted_disk_search_discards_partial_choice(
    tmp_path, monkeypatch, cold, failure
):
    if failure == "limit":
        failure = writer._TrialLimit()
    path = tmp_path / "points.h5"
    path.write_bytes(b"original")
    monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 128 * 1024)
    bulk = np.arange(65536)
    data = {"points": matrix().as_dict(type_handle_ndarray=2), "bulk": bulk}
    measure = writer._layout_size
    calls = []

    def interrupt(plan):
        calls.append(plan.path)
        assert plan.path and path.read_bytes() == b"original"
        size = measure(plan)
        if len(calls) == 2:
            raise failure
        return size

    monkeypatch.setattr(writer, "_layout_size", interrupt)
    if isinstance(failure, (MemoryError, writer._TrialLimit)):
        save_hdf5(None, path, data, hdf5_op_format="auto")
        with h5py.File(path) as result:
            assert np.array_equal(result["bulk"][()], bulk)
            assert "N0" in result["points"]
    else:
        with pytest.raises(type(failure)):
            save_hdf5(None, path, data, hdf5_op_format="auto")
        assert path.read_bytes() == b"original"
    assert len(calls) == 2 and calls[0] == calls[1]
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "width,limit", [(5, 240000), (9, 280000), (10, 64 * 1024**2), (18, 64 * 1024**2)]
)
def test_bounded_search_includes_old_layout(tmp_path, monkeypatch, cold, width, limit):
    data = {f"p{i}": matrix(2, 2).as_dict(type_handle_ndarray=2) for i in range(width)}
    path = tmp_path / "points.h5"
    with monkeypatch.context() as old:
        old.setattr(writer, "_plan_auto", lambda *args: None)
        save_hdf5(None, path, data, hdf5_op_format="auto")
    prior = path.stat().st_size
    monkeypatch.setattr(writer, "_MAX_TRIAL_BYTES", limit)
    measured = []
    measure = writer._layout_size

    def record(plan):
        size = measure(plan)
        measured.append(size)
        return size

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert 2 <= len(measured) <= width + 3
    assert prior in measured
    if sum(measured) > limit:
        measured.pop()
    assert sum(measured) <= limit
    assert path.stat().st_size == min(measured) <= prior
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    restored = load_hdf5(str(path))[1]
    assert all(restored[key]["N0"] == [2, None, 2] for key in data)
    assert list(tmp_path.iterdir()) == [path]


def test_bounded_search_ignores_over_budget_candidate(tmp_path, monkeypatch, cold):
    data = {str(i): matrix(2, 2).as_dict(type_handle_ndarray=2) for i in range(10)}
    path = tmp_path / "points.h5"
    monkeypatch.setattr(writer, "_MAX_TRIAL_BYTES", 150000)
    sizes = iter((75000, 60000, 30000))
    calls = []

    def record(plan):
        calls.append(next(sizes))
        return calls[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    monkeypatch.setattr(writer, "_prefer_compact", lambda pair: 0)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert calls == [75000, 60000, 30000]
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    with h5py.File(path) as result:
        assert all("types" in result[key + "/N0"] for key in data)


@pytest.mark.parametrize(
    "failure", [MemoryError(), OSError(ENOMEM, "full"), OSError(ENOSPC, "full")]
)
def test_bounded_search_failure_discards_choices(tmp_path, monkeypatch, cold, failure):
    data = {str(i): matrix(2, 2).as_dict(type_handle_ndarray=2) for i in range(10)}
    path = tmp_path / "points.h5"
    path.write_bytes(b"original")
    calls = []
    measure = writer._layout_size

    def interrupt(plan):
        calls.append(measure(plan))
        if len(calls) == 2:
            raise failure
        return calls[-1]

    def reject(*args):
        pytest.fail("partial result used after error")

    monkeypatch.setattr(writer, "_layout_size", interrupt)
    monkeypatch.setattr(writer, "_copy_candidate", reject)
    if isinstance(failure, OSError) and failure.errno == ENOSPC:
        with pytest.raises(OSError, match="full"):
            save_hdf5(None, path, data, hdf5_op_format="auto")
        assert path.read_bytes() == b"original"
    else:
        save_hdf5(None, path, data, hdf5_op_format="auto")
        with h5py.File(path) as result:
            assert all(key + "/N0" in result for key in data)
    assert len(calls) == 2
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("count", [1, 6])
def test_reserve_large_arrays_without_writing_placeholders(
    tmp_path, monkeypatch, cold, count
):
    path = tmp_path / "reserve.h5"
    data = {"points": matrix().as_dict(type_handle_ndarray=2)}
    bulk = np.arange(65536, dtype=">u4").reshape(256, 256)[::-1, ::2]
    data.update({f"a{i}": bulk for i in range(count)})
    monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 128 * 1024)
    costs = []
    measure = writer._layout_size

    def record(plan):
        cost = measure(plan)
        costs.append(cost)
        with h5py.File(plan.path, "r") as result:
            for i in range(count):
                d = result[f"a{i}"]
                assert (
                    d.id.get_create_plist().get_alloc_time()
                    == h5py.h5d.ALLOC_TIME_EARLY
                )
                assert (
                    d.id.get_create_plist().get_fill_time() == h5py.h5d.FILL_TIME_NEVER
                )
                assert d.id.get_storage_size() == bulk.nbytes
        return cost

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert len(costs) == 2
    assert path.stat().st_size == min(costs) + count * (bulk.nbytes - bulk.itemsize)
    with h5py.File(path) as result:
        for i in range(count):
            assert np.array_equal(result[f"a{i}"][()], bulk)
            assert result[f"a{i}"].dtype == bulk.dtype
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("width", [10, 18])
def test_creation_order_uses_closed_lengths(tmp_path, monkeypatch, cold, width):
    path = tmp_path / "tracked.h5"
    data = {
        f"pt_{i}": matrix(2, 2).as_dict(type_handle_ndarray=2) for i in range(width)
    }
    config = h5py.get_config()
    monkeypatch.setattr(config, "track_order", True)
    measure = writer._layout_size
    sizes = []

    def record(plan):
        size = measure(plan)
        assert plan.path and plan.reserved == 0
        assert size == os.path.getsize(plan.path)
        sizes.append(size)
        return size

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert 2 <= len(sizes) <= width + 3
    assert path.stat().st_size == min(sizes)
    with h5py.File(path) as result:
        # Older h5py versions iterate the File itself in lexical order.
        assert [key for key in result["/"] if key.startswith("pt_")] == list(data)
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("value,second_legacy", [(2, 4), (2**63, 2)])
def test_twelve_columns_match_independently_written_witness(
    tmp_path, monkeypatch, cold, value, second_legacy
):
    """Both fixtures need two legacy columns to reach the shortest layout."""
    path = tmp_path / "wide.h5"
    data = {
        f"p{i}": matrix(value, value).as_dict(type_handle_ndarray=2) for i in range(12)
    }
    short = writer._write_short_column

    def force(file, group, name, column):
        index = int(group.lstrip("/")[1:])
        if index in (0, second_legacy):
            return writer._write_nullable_column(file, group, name, column)
        return short(file, group, name, column)

    with monkeypatch.context() as direct:
        direct.setattr(writer, "_plan_auto", lambda *args: None)
        direct.setattr(writer, "_write_short_column", force)
        direct.setattr(writer, "_column_size", lambda source, key: int(key == "legacy"))
        save_hdf5(None, path, data, hdf5_op_format="auto")
    witness = path.stat().st_size
    sizes = []
    measure = writer._layout_size

    def record(plan):
        sizes.append(measure(plan))
        return sizes[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert path.stat().st_size == min(sizes) <= witness
    assert len(sizes) <= len(data) + 2
    assert sum(sizes) <= writer._MAX_TRIAL_BYTES
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    loaded = load_hdf5(str(path))[1]
    assert all(loaded[key]["N0"] == [value, None, value] for key in data)
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("dominant", [0, 1])
@pytest.mark.parametrize("limit", [0, 4, 13, 50])
def test_refinement_respects_budget_and_keeps_the_incumbent(dominant, limit):
    width = 11
    legacy, compact = (0,) * width, (1,) * width
    near, far = (compact, legacy) if dominant else (legacy, compact)

    def swap(*bits):
        return tuple(1 - v if i in bits else v for i, v in enumerate(near))

    incumbent = swap(1, 3, 5)
    first = swap(6)
    optimum = swap(6, 9)
    costs = {incumbent: 50, first: 60, optimum: 40, near: 100, far: 80}
    scores = {x: (costs[x], sum(x), x) for x in (near, far, incumbent)}
    checked = []

    def measure(trial):
        if trial in scores:
            return True
        if len(checked) == limit:
            return False
        checked.append(trial)
        scores[trial] = (costs.get(trial, 120), sum(trial), trial)
        return True

    writer._refine_mixed_layout(incumbent, legacy, compact, scores, measure)
    assert len(checked) == min(limit, 2 * width - 1)
    assert min(scores.values())[2] == (optimum if limit == 50 else incumbent)


@pytest.mark.parametrize("failure", [MemoryError(), OSError(ENOSPC, "full")])
@pytest.mark.parametrize("width", [12, 19])
def test_refinement_failure_is_atomic(tmp_path, monkeypatch, cold, failure, width):
    path = tmp_path / "points.h5"
    path.write_bytes(b"original")
    data = {f"p{i}": matrix(2, 2).as_dict(type_handle_ndarray=2) for i in range(width)}
    measure = writer._layout_size
    calls = []

    def interrupt(plan):
        calls.append(measure(plan))
        if len(calls) < (4 if width == 12 else 2):
            return calls[-1]
        raise failure

    monkeypatch.setattr(writer, "_layout_size", interrupt)
    if isinstance(failure, MemoryError):
        save_hdf5(None, path, data, hdf5_op_format="auto")
        loaded = load_hdf5(str(path))[1]
        assert all(loaded[key]["N0"] == [2, None, 2] for key in data)
    else:
        with pytest.raises(OSError, match="full"):
            save_hdf5(None, path, data, hdf5_op_format="auto")
        assert path.read_bytes() == b"original"
    assert len(calls) == (4 if width == 12 else 2)
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    assert list(tmp_path.iterdir()) == [path]


def wide_matrices(width):
    pattern = [
        (1.25, 1.25),
        (2**63, 2**63),
        (2, 2),
        (1, -1),
        (None, None),
        (-0.0, np.inf),
    ]
    return {
        f"p{i}": matrix(*(pattern[i % len(pattern)] if i < 18 else (2, 2))).as_dict(
            type_handle_ndarray=2
        )
        for i in range(width)
    }


@pytest.mark.parametrize(
    "width,track,bulk",
    [
        (19, False, False),
        (19, True, False),
        (19, False, True),
        (19, True, True),
        (20, True, False),
        (27, False, True),
        (36, False, False),
    ],
)
def test_wide_layout_includes_both_endpoints_and_baseline(
    tmp_path, monkeypatch, cold, width, track, bulk
):
    path = tmp_path / "wide.h5"
    data = wide_matrices(width)
    monkeypatch.setattr(h5py.get_config(), "track_order", track)
    if bulk:
        monkeypatch.setattr(writer, "_MAX_IMAGE_BYTES", 256 * 1024)
        data["values"] = np.arange(65536, dtype=">i8")[::-1]

    def save():
        save_hdf5(None, path, data, hdf5_op_format="auto")
        return path.stat().st_size

    # Force each layout via the ordinary column writer, independently of
    # whole-file search. Explicit compact mode creates different group headers.
    with monkeypatch.context() as direct, h5py.File(
        BytesIO(), "w", libver=("v108", "v108")
    ) as scratch:
        direct.setattr(writer, "_plan_auto", lambda *args: None)
        # Independently reproduce the smaller scalar headers for these matrices.
        scratch["none"] = "NoneValue"
        scratch["class"] = np.bytes_(b"OPMatrix")
        scratch["power"] = True
        variable = writer.variable_to_hdf5

        def copy_scalar(file, prefix, value, name):
            if prefix:
                if value is None:
                    return scratch.copy("none", file[prefix], name=name)
                if name in ("__class__", "is_output_power"):
                    source = "class" if name == "__class__" else "power"
                    return scratch.copy(source, file[prefix], name=name)
            return variable(file, prefix, value, name)

        direct.setattr(writer, "variable_to_hdf5", copy_scalar)
        baseline = save()
        direct.setattr(writer, "_column_size", lambda group, key: int(key == "legacy"))
        compact = save()
        direct.setattr(writer, "_column_size", lambda group, key: int(key == "compact"))
        legacy = save()

    measure = writer._layout_size
    sizes = []

    def record(plan):
        cost = measure(plan)
        if track:
            assert len(plan.steps) > 1
        if bulk:
            assert plan.reserved == data["values"].nbytes - data["values"].itemsize
        else:
            assert plan.reserved == 0
        if bulk or track:
            assert plan.path
        sizes.append(cost + plan.reserved)
        return cost

    monkeypatch.setattr(writer, "_layout_size", record)
    result = save()
    assert result == min(sizes) == min(baseline, compact, legacy)
    assert 2 <= len(sizes) <= 3
    assert set(sizes) == {baseline, legacy, compact}
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    saved = load_hdf5(str(path))[1]
    for i in range(width):
        name = f"p{i}"
        actual = saved[name]["N0"]
        assert list(actual) == list(data[name]["N0"])
        if i in (5, 11, 17):
            assert np.signbit(actual[0])
    if bulk:
        assert np.array_equal(saved["values"], data["values"])
    with h5py.File(path, "r+") as f:
        group = f["p0"]
        if track:
            assert list(group) == list(data["p0"])
            assert list(f["/"])[:width] == list(data)[:width]
        marker = group["Id_ref"]
        info = h5py.check_string_dtype(marker.dtype)
        assert info.encoding == "utf-8" and info.length is None
        assert marker.shape == () and marker[()] == b"NoneValue"
        assert marker.id.get_create_plist().get_attr_creation_order() == (
            3 if track else 0
        )
        marker[()] = "changed"
        assert group["Iq_ref"][()] == f["p1/Id_ref"][()] == b"NoneValue"
        assert data["p0"]["Id_ref"] is None
    assert list(tmp_path.iterdir()) == [path]


def test_wide_tracked_array_uses_native_writer(tmp_path, monkeypatch, cold):
    path = tmp_path / "tracked-array.h5"
    data = wide_matrices(19)
    data["array"] = np.arange(64)[::-1]
    monkeypatch.setattr(h5py.get_config(), "track_order", True)
    sizes = []
    measure = writer._layout_size

    def record(plan):
        assert plan.path and len(plan.steps) == 1 and plan.reserved == 0
        sizes.append(measure(plan))
        assert sizes[-1] == os.path.getsize(plan.path)
        return sizes[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert path.stat().st_size == min(sizes)
    with h5py.File(path) as saved:
        assert list(saved["/"])[: len(data)] == list(data)
        assert np.array_equal(saved["array"][()], data["array"])
    assert getattr(writer._hdf5_layout._last, "key", None) is None


def test_wide_templates_preserve_cell_bits_and_independent_storage(
    tmp_path, monkeypatch, cold
):
    path = tmp_path / "values.h5"
    nan1, nan2 = (
        np.array([0x7FF8000000000001, 0x7FF8000000000002], np.uint64)
        .view(np.float64)
        .tolist()
    )
    values = [0.0, -0.0, 0, 2**31 - 1, 2**31, 2**63, 2**64 - 1, -(2**63), nan1, nan2]
    data = {
        f"p{i}": matrix(value, value).as_dict(type_handle_ndarray=2)
        for i, value in enumerate(values * 2)
    }

    def check_key(x):
        return writer._column_key([x, None, x])

    assert len({check_key(x) for x in values}) == len(values)
    assert check_key(1) != check_key(1.0)
    assert check_key(float("inf")) != check_key(-float("inf"))
    real = writer.write_op_column
    built = []

    def count(group, col, *args, **kwargs):
        built.append(group.name)
        return real(group, col, *args, **kwargs)

    monkeypatch.setattr(writer, "write_op_column", count)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert len(built) == len(values)
    with h5py.File(path, "r") as f:
        for i in range(len(values)):
            left = f[f"p{i}/N0"]
            right = f[f"p{i+len(values)}/N0"]
            assert left.id != right.id
            assert all(left[k].id != right[k].id for k in left if k in right)
    loaded = load_hdf5(str(path))[1]
    for i, value in enumerate(values * 2):
        actual = loaded[f"p{i}"]["N0"]
        assert actual[1] is None
        for x in (actual[0], actual[2]):
            if type(value) is int:
                assert isinstance(x, (int, np.integer)) and int(x) == value
            else:
                assert isinstance(x, (float, np.floating))
                assert np.float64(x).tobytes() == np.float64(value).tobytes()


@pytest.mark.parametrize("width", [19, 27])
def test_wide_metadata_guard_retains_per_column_fallback(
    tmp_path, monkeypatch, cold, width
):
    path = tmp_path / "fallback.h5"
    data = wide_matrices(width)
    monkeypatch.setattr(writer, "_MAX_TRIAL_FIELDS", width * 14)

    def unexpected(*args):
        pytest.fail("trial ignored the scratch metadata budget")

    monkeypatch.setattr(writer, "_layout_size", unexpected)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    loaded = load_hdf5(str(path))[1]
    for key in data:
        assert list(loaded[key]["N0"]) == list(data[key]["N0"])
    assert getattr(writer._hdf5_layout._last, "key", None) is None


@pytest.mark.parametrize("accepted", [1, 2])
@pytest.mark.parametrize("tracked", [False, True])
def test_wide_trial_budget_never_selects_unaccepted_endpoint(
    tmp_path, monkeypatch, cold, accepted, tracked
):
    monkeypatch.setattr(h5py.get_config(), "track_order", tracked)
    path = tmp_path / "budget.h5"
    data = wide_matrices(19)
    measure = writer._layout_size
    observed = []

    def record(plan):
        observed.append(measure(plan))
        return observed[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert len(observed) == 3
    full = observed.copy()
    assert full[1] < full[0] < full[2]
    monkeypatch.setattr(writer, "_MAX_TRIAL_BYTES", sum(full[:accepted]))
    observed.clear()
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert observed == full[: accepted + 1]
    assert path.stat().st_size == min(full[:accepted])
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("case", ["memory", "disk", "budget", "mixed_list"])
def test_tracked_wide_search_cleanup_and_list_consistency(
    tmp_path, monkeypatch, cold, case
):
    data = wide_matrices(19)
    monkeypatch.setattr(h5py.get_config(), "track_order", True)
    path = tmp_path / "prior.h5"
    path.write_bytes(b"prior contents")
    if case == "mixed_list":
        data["extra"] = [matrix(7, 3).as_dict(type_handle_ndarray=2)]
    if case == "budget":
        monkeypatch.setattr(writer, "_MAX_TRIAL_BYTES", 200000)
    measure = writer._layout_size
    sizes = []

    def record(plan):
        assert set(plan.scalars) == {"missing", "true", "class"}
        sizes.append(measure(plan))
        if len(sizes) == 3:
            if case == "memory":
                raise MemoryError
            if case == "disk":
                raise OSError(ENOSPC, "disk full")
        if case != "mixed_list":
            # Force a compact win, then a smaller but over-budget trial.
            return (110000, 90000, 80000)[len(sizes) - 1]
        return sizes[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    if case == "disk":
        with pytest.raises(OSError, match="disk full"):
            save_hdf5(None, path, data, hdf5_op_format="auto")
        assert path.read_bytes() == b"prior contents"
    else:
        save_hdf5(None, path, data, hdf5_op_format="auto")
        with h5py.File(path) as f:
            assert f["p0/Id_ref"][()] == b"NoneValue"
            if case == "mixed_list":
                assert f["extra/list_0/If_ref"][()] == b"NoneValue"
                assert path.stat().st_size == min(sizes)
            if case == "budget":
                assert path.stat().st_size == sizes[1]
        result = load_hdf5(str(path))[1]
        for i in range(19):
            assert list(result[f"p{i}"]["N0"]) == list(data[f"p{i}"]["N0"])
    if case != "mixed_list":
        assert len(sizes) == 3
    assert getattr(writer._hdf5_layout._last, "key", None) is None
    assert list(tmp_path.iterdir()) == [path]


def test_wide_native_marker_scope(tmp_path, monkeypatch, cold):
    data = wide_matrices(19)
    data.update(
        other={"missing": None, "empty": ""}, root=None, numbers=np.arange(1 << 17)
    )
    path = tmp_path / "scope.h5"
    save_hdf5(None, path, data, hdf5_op_format="auto")
    with h5py.File(path) as f:
        assert f["root"].dtype == np.dtype("S9")
        assert f["other/missing"][()] == b"NoneValue"
        assert f["other/empty"][()] == b""
        assert np.array_equal(f["numbers"][...], data["numbers"])

    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected layout search")

    monkeypatch.setattr(writer, "_plan_auto", forbidden)
    for mode in ["legacy", "compact"]:
        save_hdf5(None, path, data, hdf5_op_format=mode)
        with h5py.File(path) as f:
            assert ("length_list" in f["p0/N0"].attrs) == (mode == "legacy")
            assert f["p0/Id_ref"][()] == b"NoneValue"
    stream = BytesIO()
    save_hdf5(None, stream, data, hdf5_op_format="auto")
    with h5py.File(stream) as f:
        assert f["p1/Iq_ref"][()] == b"NoneValue"
        assert np.array_equal(f["numbers"][...], data["numbers"])


@pytest.mark.parametrize("tracked", [False, True])
@pytest.mark.parametrize("vary", [False, True])
def test_wide_automatic_scalar_templates(tmp_path, monkeypatch, cold, tracked, vary):
    monkeypatch.setattr(h5py.get_config(), "track_order", tracked)
    data = wide_matrices(19)
    if vary:
        for i, row in enumerate(data.values()):
            a = row["N0"]
            if a[0] is not None:
                a[0] = (
                    (i + 1) * 1.5
                    if isinstance(a[0], float)
                    else 2**63 + i if a[0] >= 2**63 else i + 1
                )
    path = tmp_path / "scalars.h5"
    lengths = []
    measure = writer._layout_size

    def record(plan):
        assert set(plan.scalars) == {"missing", "true", "class"}
        lengths.append(measure(plan))
        return lengths[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert len(lengths) == 3
    assert path.stat().st_size == min(lengths)
    loaded = load_hdf5(str(path))[1]
    for k, row in data.items():
        assert list(loaded[k]["N0"]) == list(row["N0"])
    with h5py.File(path, "r+") as f:
        for k, dtype in (("is_output_power", "?"), ("__class__", "S8")):
            ds = f["p0"][k]
            assert ds.dtype == np.dtype(dtype) and ds.shape == ()
            assert ds.id.get_create_plist().get_attr_creation_order() == (
                3 if tracked else 0
            )
            assert ds.id != f["p1"][k].id
        f["p0/is_output_power"][()] = False
        f["p0/__class__"][()] = b"changed"
        assert f["p1/is_output_power"][()]
        assert f["p1/__class__"][()] == b"OPMatrix"
    assert getattr(writer._hdf5_layout._last, "key", None) is None


@pytest.mark.parametrize("tracked", [False, True])
def test_wide_flags_keep_distinct_types_and_values(
    tmp_path, monkeypatch, cold, tracked
):
    monkeypatch.setattr(h5py.get_config(), "track_order", tracked)
    data = wide_matrices(19)
    flags = (False, True, 1, 0, np.bool_(False), None)
    for i, flag in enumerate(flags):
        data[f"p{i}"]["is_output_power"] = flag
    nested = matrix().as_dict(type_handle_ndarray=2)
    nested["is_output_power"] = False
    data.update(child=[nested], other={"__class__": "Example", "is_output_power": 1})
    path = tmp_path / "mixed.h5"
    save_hdf5(None, path, data, hdf5_op_format="auto")
    with h5py.File(path) as f:
        for i, expected in enumerate(flags):
            actual = f[f"p{i}/is_output_power"]
            if expected is None:
                assert actual[()] == b"NoneValue"
            else:
                assert actual.dtype == np.asarray(expected).dtype
                assert actual[()] == expected
        assert not f["child/list_0/is_output_power"][()]
        assert f["other/__class__"][()] == b"Example"
        assert f["other/is_output_power"].dtype.kind == "i"
        assert data["p0"]["is_output_power"] is False


@pytest.mark.parametrize("name", ["工况", "x" * 129])
def test_wide_recursive_trials_measure_closed_file(tmp_path, monkeypatch, cold, name):
    data = wide_matrices(19)
    data[name] = data.pop("p18")
    path = tmp_path / "recursive.h5"
    measure = writer._layout_size
    sizes = []

    def record(plan):
        assert plan.path and len(plan.steps) == 1
        size = measure(plan)
        assert size == os.path.getsize(plan.path)
        sizes.append(size)
        return size

    monkeypatch.setattr(writer, "_layout_size", record)
    save_hdf5(None, path, data, hdf5_op_format="auto")
    assert len(sizes) == 3 and min(sizes) == path.stat().st_size
    assert load_hdf5(str(path))[1][name]["N0"] == [2, None, 2]
    assert list(tmp_path.iterdir()) == [path]
