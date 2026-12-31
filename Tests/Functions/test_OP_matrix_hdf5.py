from importlib import import_module
from itertools import product

import h5py
import numpy as np
import pytest

from pyleecan.Classes.OPMatrix import OPMatrix
from pyleecan.Classes.Simu1 import Simu1
from pyleecan.Classes.VarLoadCurrent import VarLoadCurrent
from pyleecan.Functions.load import load
from pyleecan.Functions.Load.load_hdf5 import load_hdf5
from pyleecan.Functions.Save.save_hdf5 import pyleecan_dict_to_hdf5, save_hdf5


FIELDS = (
    "N0",
    "Id_ref",
    "Iq_ref",
    "Ud_ref",
    "Uq_ref",
    "If_ref",
    "slip_ref",
    "Tem_av_ref",
    "Pem_av_ref",
)


@pytest.mark.parametrize("field", FIELDS)
def test_nullable_column_uses_existing_list_encoding(tmp_path, field):
    values = np.array([0.0, None, np.nan, np.inf, -np.inf, -0.0, None], dtype=object)
    matrix = OPMatrix(**{field: values})
    path = str(tmp_path / "points.h5")
    matrix.save(path)
    with h5py.File(path, "r") as f:
        assert f[field].attrs["length_list"] == len(values)
        assert f[field]["list_1"][()] == b"NoneValue"
    restored = getattr(load(path), field)
    assert restored.shape == (7,)
    assert restored[0] == 0 and restored[1] is None and restored[-1] is None
    assert (
        np.isnan(restored[2]) and np.isposinf(restored[3]) and np.isneginf(restored[4])
    )
    assert np.signbit(restored[5])
    assert getattr(matrix, field) is values


@pytest.mark.parametrize("depth", [0, 1, 2])
def test_object_columns_in_nested_matrices(tmp_path, depth):
    table = np.array([[900, 2, 3], [1200, 4, None]], dtype=object)
    matrix = OPMatrix(
        N0=table[:, 0],
        Id_ref=table[:, 1],
        Iq_ref=table[:, 2],
        is_output_power=False,
        col_names=["N0", "Id", "Iq"],
    )
    obj = matrix
    if depth:
        obj = VarLoadCurrent(OP_matrix=obj)
    if depth == 2:
        obj = Simu1(var_simu=obj)
    path = str(tmp_path / "simulation.h5")
    obj.save(path)
    saved = load(path)
    if depth == 2:
        saved = saved.var_simu
    if depth:
        assert saved.OP_matrix.parent is saved
        saved = saved.OP_matrix
    assert saved.col_names == ["N0", "Id", "Iq"]
    assert saved.is_output_power is False
    assert saved.Iq_ref.tolist() == [3, None]
    assert saved.Id_ref.tolist() == [2, 4]
    assert saved.N0.tolist() == [900, 1200]
    assert saved.get_OP(0).Iq_ref == 3
    assert table[1, 2] is None and table.dtype == object


@pytest.mark.parametrize(
    "values",
    [
        [None],
        [None, None, None],
        [None, 0, -1],
        [2**53 + 1, None, -(2**53 + 1)],
        [-(2**63), None, 2**63 - 1, np.uint64(2**64 - 1)],
        [np.int16(-4), np.float32(0.25), None, np.int64(9)],
    ],
)
def test_nullable_integers_and_all_missing(tmp_path, values):
    path = str(tmp_path / "numbers.h5")
    matrix = OPMatrix(N0=np.array(values, dtype=object))
    matrix.save(path)
    restored = load(path)
    assert [int(x) if isinstance(x, np.integer) else x for x in restored.N0] == [
        int(x) if isinstance(x, np.integer) else x for x in values
    ]
    for a, b in zip(values, restored.N0):
        if isinstance(a, (int, np.integer)):
            assert isinstance(b, (int, np.integer))


@pytest.mark.parametrize("values", [[], [0, 1], [1.25, -3.0], [3, 0.125]])
def test_dense_object_column_uses_numeric_dataset(tmp_path, values):
    matrix = OPMatrix(N0=np.array(values, dtype=object))
    path = str(tmp_path / "dense.h5")
    matrix.save(path)
    with h5py.File(path, "r") as f:
        assert isinstance(f["N0"], h5py.Dataset)
        assert f["N0"].dtype.kind in "iuf"
    np.testing.assert_array_equal(load(path).N0, values)


@pytest.mark.parametrize("bad", ["NoneValue", True, 1 + 2j, [5], 2**64])
def test_bad_cell_keeps_existing_file(tmp_path, bad):
    path = tmp_path / "original.h5"
    OPMatrix(N0=[900]).save(str(path))
    original = path.read_bytes()
    values = np.empty(2, dtype=object)
    values[0], values[1] = None, bad
    obj = VarLoadCurrent(OP_matrix=OPMatrix(Iq_ref=values))
    with pytest.raises((TypeError, ValueError, OverflowError), match="Iq_ref.*row 2"):
        obj.save(str(path))
    assert path.read_bytes() == original
    assert load(str(path)).N0.tolist() == [900]


def test_prepared_dict_and_collection_do_not_mutate_caller(tmp_path):
    matrix = OPMatrix(Iq_ref=np.array([1, None], dtype=object))
    supplied = matrix.as_dict(type_handle_ndarray=2)
    original_keys = set(supplied)
    path = str(tmp_path / "points.h5")
    save_hdf5(matrix, path, obj_dict=supplied)
    assert set(supplied) == original_keys
    assert supplied["Iq_ref"] is matrix.Iq_ref
    assert load(path).Iq_ref.tolist() == [1, None]
    save_hdf5({"sample": matrix}, path)
    with h5py.File(path, "r") as f:
        assert f["sample/Iq_ref/list_1"][()] == b"NoneValue"


def test_regular_arrays_keep_their_layout(tmp_path):
    path = str(tmp_path / "ordinary.h5")
    m = OPMatrix(
        N0=np.array([1200, 1400], dtype=np.int32),
        Id_ref=np.array([0.25, -3], dtype=np.float32),
        Iq_ref=None,
    )
    m.save(path)
    with h5py.File(path, "r") as f:
        assert f["N0"].dtype == np.int32
        assert f["Id_ref"].dtype == np.float32
        assert f["Iq_ref"][()] == b"NoneValue"
    assert load(path).Iq_ref is None


def test_dense_unsigned_values_remain_exact(tmp_path):
    values = [0, 2**63 + 3, 2**64 - 1]
    m = OPMatrix(N0=np.array(values, dtype=object))
    path = str(tmp_path / "unsigned.h5")
    m.save(path)
    restored = load(path)
    assert restored.N0.dtype == np.uint64
    assert restored.N0.tolist() == values


@pytest.mark.parametrize(
    "values",
    [
        np.array([0.5, 2**53 + 1], dtype=object),
        np.array([None, np.timedelta64(1, "ns")], dtype=object),
        np.array([np.datetime64("2020-01-01")]),
        np.array(["NoneValue"]),
        np.ma.array([1.0, 999.0], mask=[False, True]),
    ],
)
def test_unrepresentable_column_fails_before_truncation(tmp_path, values):
    path = tmp_path / "op.h5"
    OPMatrix(N0=[900]).save(str(path))
    original = path.read_bytes()
    with pytest.raises((TypeError, ValueError), match="N0"):
        OPMatrix(N0=values).save(str(path))
    assert path.read_bytes() == original


def test_optional_columns_in_a_list_of_objects(tmp_path):
    values = np.array([1, None, 5], dtype=object)
    data = {"records": [OPMatrix(N0=values).as_dict(type_handle_ndarray=2)]}
    path = str(tmp_path / "records.h5")
    save_hdf5(None, path, obj_dict=data)
    assert load_hdf5(path)[1]["records"][0]["N0"] == [1, None, 5]
    assert data["records"][0]["N0"] is values


def test_unrelated_objects_keep_their_normal_hdf5_behavior(tmp_path):
    path = str(tmp_path / "other.h5")
    saved = {"__class__": "Unrelated", "Iq_ref": np.array([1.0, 2.0], dtype=np.float32)}
    save_hdf5(None, path, obj_dict=saved)
    with h5py.File(path, "r") as h5:
        assert h5["Iq_ref"].dtype == np.float32
        assert "array_list" not in h5["Iq_ref"].attrs
    saved["Iq_ref"] = np.array([1.0, None], dtype=object)
    with pytest.raises(TypeError):
        save_hdf5(None, str(tmp_path / "unrelated.h5"), obj_dict=saved)


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_explicit_dict_written_to_open_hdf5_file(tmp_path, mode):
    matrix = OPMatrix(
        Id_ref=np.array([None, 2**53 + 1], dtype=object),
        Iq_ref=np.array([0.0, 4.5]),
        col_names=["Id", "Iq"],
    )
    supplied = matrix.as_dict(type_handle_ndarray=mode)
    column = supplied["Id_ref"]
    path = str(tmp_path / "prepared.h5")
    with h5py.File(path, "w") as h5:
        pyleecan_dict_to_hdf5(h5, matrix, obj_dict=supplied)
        assert h5.id.valid
    restored = load(path)
    assert supplied["Id_ref"] is column
    assert restored.Id_ref.tolist() == [None, 2**53 + 1]
    assert restored.Iq_ref.tolist() == [0.0, 4.5]
    assert restored.col_names == ["Id", "Iq"]


@pytest.mark.parametrize("kind", ["float", "int", "all_missing"])
def test_nullable_storage_is_smaller_than_plain_split_list(tmp_path, kind):
    values = np.arange(512, dtype=float if kind == "float" else int).astype(object)
    if kind == "all_missing":
        values[:] = None
    else:
        values[len(values) // 2] = None

    # Use the same HDF5 library for the reference, since header sizes vary.
    reference = tmp_path / "plain.h5"
    with h5py.File(reference, "w") as h5:
        column = h5.create_group("N0")
        column.attrs["length_list"] = len(values)
        for row, value in enumerate(values):
            key = f"list_{row}"
            column[key] = "NoneValue" if value is None else value
            if isinstance(value, int):
                column[key].attrs["array_list"] = True

    path = tmp_path / "points.h5"
    OPMatrix(N0=values).save(str(path))
    assert path.stat().st_size < 0.7 * reference.stat().st_size
    with h5py.File(path, "r", libver=("earliest", "v108")) as h5:
        column = h5["N0"]
        assert len(column) == column.attrs["length_list"] == len(values)
        assert column["list_0"].id.get_create_plist().get_layout() == h5py.h5d.COMPACT
    assert load(str(path)).N0.tolist() == values.tolist()


def test_repeated_cells_are_independently_writable(tmp_path):
    path = str(tmp_path / "repeated.h5")
    values = np.array([1.25, None, 1.25, None, 7, 7], dtype=object)
    OPMatrix(Id_ref=values, Iq_ref=values).save(path)
    with h5py.File(path, "r+") as h5:
        column = h5["Iq_ref"]
        column["list_0"][()] = -0.0
        column["list_1"].attrs["edited"] = True
        column["list_4"][()] = 8
        assert "edited" not in column["list_3"].attrs
        assert "edited" not in h5["Id_ref/list_1"].attrs
    restored = load(path)
    assert restored.Id_ref.tolist() == values.tolist()
    assert restored.Iq_ref.tolist() == [-0.0, None, 1.25, None, 8, 7]
    assert np.signbit(restored.Iq_ref[0])


def test_nullable_scalar_type_boundaries(tmp_path):
    values = [
        None,
        -(2**31),
        2**31 - 1,
        -(2**31) - 1,
        2**31,
        2**53 + 1,
        2**63 - 1,
        2**63,
        2**64 - 1,
        1.0,
        1,
        -0.0,
        0.0,
        None,
    ]
    path = str(tmp_path / "bounds.h5")
    OPMatrix(Iq_ref=np.array(values, dtype=object)).save(path)
    restored = load(path).Iq_ref
    assert len(restored) == len(values)
    for original, saved in zip(values, restored):
        if original is None:
            assert saved is None
        elif isinstance(original, int):
            assert isinstance(saved, (int, np.integer)) and int(saved) == original
        else:
            assert isinstance(saved, (float, np.floating))
            assert saved == original and np.signbit(saved) == np.signbit(original)


@pytest.mark.parametrize("field", FIELDS)
def test_compact_column_can_be_exported_for_legacy_readers(tmp_path, field):
    values = np.array(
        [
            None,
            -0.0,
            np.nan,
            -np.inf,
            np.inf,
            2**53 + 1,
            -(2**63),
            2**64 - 1,
            1,
            1.0,
            None,
        ],
        dtype=object,
    )
    values.setflags(write=False)
    matrix = OPMatrix(**{field: values})
    obj = Simu1(var_simu=VarLoadCurrent(OP_matrix=matrix))
    compact = str(tmp_path / "compact.h5")
    legacy = str(tmp_path / "legacy.h5")
    obj.save(compact, hdf5_op_format="compact")
    assert getattr(matrix, field) is values and not values.flags.writeable
    loaded = load(compact)
    loaded.save(legacy)
    key = "var_simu/OP_matrix/" + field
    with h5py.File(compact, "r") as h5:
        group = h5[key]
        assert group.attrs["pyleecan_op_column_version"] == 1
        assert set(group) == {"types", "float64", "int64", "uint64"}
        assert group["types"][()].tolist() == [0, 1, 1, 1, 1, 2, 2, 3, 2, 1, 0]
    with h5py.File(legacy, "r") as h5:
        assert h5[key].attrs["length_list"] == len(values)
        assert h5[key]["list_0"][()] == b"NoneValue"
    for restored in (loaded, load(legacy)):
        column = getattr(restored.var_simu.OP_matrix, field)
        assert column.shape == values.shape
        assert column[0] is None and column[-1] is None
        assert column[1] == 0 and np.signbit(column[1])
        assert np.isnan(column[2]) and np.isneginf(column[3]) and np.isposinf(column[4])
        assert column[5:10].tolist() == values[5:10].tolist()
        assert all(isinstance(x, (int, np.integer)) for x in column[5:9])
        assert isinstance(column[9], (float, np.floating))


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_compact_prepared_matrices_in_an_open_file(tmp_path, mode):
    path = str(tmp_path / "both.h5")
    matrix = OPMatrix(
        N0=np.array([None, None], dtype=object), Iq_ref=np.array([1.0, 3.0])
    )
    data = matrix.as_dict(type_handle_ndarray=mode)
    original = data["N0"]
    with h5py.File(path, "w") as h5:
        # Ordinary lists retain their split representation even in a compact file.
        supplied = {"legacy": {"N0": [None, None]}, "records": [data]}
        pyleecan_dict_to_hdf5(h5, None, supplied, hdf5_op_format="compact")
        assert set(h5["records/list_0/N0"]) == {"types"}
        assert isinstance(h5["records/list_0/Iq_ref"], h5py.Dataset)
        assert h5["legacy/N0"].attrs["length_list"] == 2
    restored = load_hdf5(path)[1]
    assert restored["records"][0]["N0"] == restored["legacy"]["N0"] == [None, None]
    assert data["N0"] is original


@pytest.mark.parametrize("kind", ["random", "all_missing", "alternating", "integers"])
def test_compact_column_has_bounded_dataset_count(tmp_path, kind):
    values = np.random.default_rng(582).normal(size=4096).astype(object)
    if kind == "integers":
        values = np.arange(4096).astype(object)
    if kind == "all_missing":
        values[:] = None
    elif kind == "alternating":
        values[::2] = None
    else:
        values[2048] = None
    obj = OPMatrix(N0=values)
    legacy = tmp_path / "split.h5"
    compact = tmp_path / "compact.h5"
    obj.save(str(legacy), hdf5_op_format="legacy")
    obj.save(str(compact), hdf5_op_format="compact")
    with h5py.File(compact, "r") as h5:
        assert len(h5["N0"]) <= 2
        assert h5["N0/types"].shape == (len(values),)
    assert compact.stat().st_size < legacy.stat().st_size / 4
    assert load(str(compact)).N0.tolist() == values.tolist()


@pytest.mark.parametrize("bad", ["automatic", "v2", None, 1])
def test_invalid_storage_preserves_existing_file(tmp_path, bad):
    path = tmp_path / "important.h5"
    matrix = OPMatrix(N0=np.array([1, None], dtype=object))
    matrix.save(str(path))
    original = path.read_bytes()
    with pytest.raises(ValueError, match="hdf5_op_format"):
        matrix.save(str(path), hdf5_op_format=bad)
    assert path.read_bytes() == original


@pytest.mark.parametrize("suffix", [".json", ".pkl"])
def test_compact_option_only_applies_to_hdf5(tmp_path, suffix):
    path = tmp_path / ("matrix" + suffix)
    with pytest.raises(ValueError, match="hdf5_op_format"):
        OPMatrix().save(str(path), hdf5_op_format="compact")
    assert not path.exists()


@pytest.mark.parametrize(
    "damage",
    [
        "version",
        "version_type",
        "length",
        "tag",
        "types",
        "missing",
        "extra",
        "width",
        "shape",
        "ambiguous",
    ],
)
def test_compact_reader_rejects_inconsistent_metadata(tmp_path, damage):
    path = str(tmp_path / "bad.h5")
    OPMatrix(N0=np.array([None, 2, 3.5], dtype=object)).save(
        path, hdf5_op_format="compact"
    )
    with h5py.File(path, "r+") as h5:
        group = h5["N0"]
        if damage == "version":
            group.attrs["pyleecan_op_column_version"] = 2
        elif damage == "version_type":
            group.attrs["pyleecan_op_column_version"] = 1.0
        elif damage == "length":
            group.attrs["length"] = 4
        elif damage == "tag":
            group["types"][1] = 9
        elif damage == "types":
            del group["types"]
        elif damage == "missing":
            del group["int64"]
        elif damage == "extra":
            group["uint64"] = np.array([1], dtype=np.uint64)
        elif damage == "width":
            del group["int64"]
            group["int64"] = np.array([2], dtype=np.int32)
        elif damage == "shape":
            del group["float64"]
            group["float64"] = np.array([[3.5]])
        elif damage == "ambiguous":
            group.attrs["length_list"] = 3
    with pytest.raises(ValueError, match="OPMatrix.*N0"):
        load(path)


@pytest.mark.parametrize(
    "values",
    [
        [None],
        [None, -0.0],
        [None, None, None],
        [1, None, 0.5],
        [None, 2**63, 2**64 - 1],
        [2**53 + 1, None, -(2**63), 1.0],
        [1, 2.0, None, 2**64 - 1, 3],
        [None] * 6,
        [1.25] * 6 + [None],
        [1] * 7 + [None],
        [1.25] * 7 + [None],
        [None, 0.5, 2**63, 1, 0.0, 3, -1, None],
        [None] + list(range(8)),
        [None] + list(range(1023)),
    ],
)
def test_auto_column_size_and_values(tmp_path, values):
    source = np.array(values, dtype=object)
    source.setflags(write=False)
    matrix = OPMatrix(Iq_ref=source)
    sizes = {}
    for mode in ("legacy", "compact", "auto"):
        path = tmp_path / (mode + ".h5")
        matrix.save(str(path), hdf5_op_format=mode)
        sizes[mode] = path.stat().st_size
    assert sizes["auto"] <= min(sizes["legacy"], sizes["compact"])
    restored = load(str(tmp_path / "auto.h5"))
    assert restored.Iq_ref.tolist() == values
    assert matrix.Iq_ref is source and not source.flags.writeable
    for a, b in zip(values, restored.Iq_ref):
        if isinstance(a, int):
            assert isinstance(b, (int, np.integer)) and int(b) == a
        elif isinstance(a, float):
            assert isinstance(b, (float, np.floating)) and np.signbit(a) == np.signbit(
                b
            )


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_auto_selects_each_column_in_an_open_file(tmp_path, mode):
    matrix = OPMatrix(
        Id_ref=np.array([1, None, 0.5], dtype=object),
        Iq_ref=np.array([None, None, None], dtype=object),
        N0=np.array([900, 1200, 1500], dtype=np.int32),
    )
    supplied = matrix.as_dict(type_handle_ndarray=mode)
    original = supplied["Id_ref"]
    path = str(tmp_path / "auto.h5")
    with h5py.File(path, "w") as h5:
        h5.attrs["unrelated"] = "kept"
        pyleecan_dict_to_hdf5(h5, matrix, supplied, hdf5_op_format="auto")
        assert h5["Id_ref"].attrs["length_list"] == 3
        assert h5["Iq_ref"].attrs["pyleecan_op_column_version"] == 1
        assert isinstance(h5["N0"], h5py.Dataset)
        assert h5["Ud_ref"][()] == b"NoneValue"
        assert h5.attrs["unrelated"] == "kept"
    assert supplied["Id_ref"] is original
    restored = load(path)
    assert restored.Id_ref.tolist() == [1, None, 0.5]
    assert restored.Iq_ref.tolist() == [None] * 3
    assert restored.N0.tolist() == [900, 1200, 1500]
    restored.save(path)
    with h5py.File(path, "r") as h5:
        assert h5["Iq_ref"].attrs["length_list"] == 3
        assert h5["Id_ref"].attrs["length_list"] == 3


def test_auto_large_column_skips_scalar_trials(tmp_path, monkeypatch):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")

    def unexpected(*args, **kwargs):
        pytest.fail("A long column should never be split into scalar datasets")

    monkeypatch.setattr(writer, "_write_nullable_column", unexpected)
    path = str(tmp_path / "long.h5")
    values = np.array([None, 1.0, 2**64 - 1, -(2**63)] * 1024, dtype=object)
    OPMatrix(Iq_ref=values).save(path, hdf5_op_format="auto")
    assert load(path).Iq_ref.tolist() == values.tolist()


@pytest.mark.parametrize("open_file", [True, False])
def test_auto_tie_uses_legacy_layout(tmp_path, monkeypatch, open_file):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")
    monkeypatch.setattr(writer, "_column_size", lambda source, key: 123)
    monkeypatch.setattr(writer, "_layout_size", lambda data: 123)
    path = str(tmp_path / "tie.h5")
    obj = OPMatrix(N0=np.array([None] * 8, dtype=object))
    if open_file:
        with h5py.File(path, "w") as h5:
            pyleecan_dict_to_hdf5(h5, obj, hdf5_op_format="auto")
    else:
        obj.save(path, hdf5_op_format="auto")
    with h5py.File(path, "r") as h5:
        assert h5["N0"].attrs["length_list"] == 8


@pytest.mark.parametrize("bad", [True, "NoneValue", 2**64, 1 + 1j])
def test_auto_invalid_cells_protect_destination(tmp_path, bad):
    path = tmp_path / "keep.h5"
    OPMatrix(N0=[900]).save(str(path))
    original = path.read_bytes()
    with pytest.raises((TypeError, OverflowError), match="Iq_ref.*row 2"):
        OPMatrix(Iq_ref=np.array([None, bad], dtype=object)).save(
            str(path), hdf5_op_format="auto"
        )
    assert path.read_bytes() == original


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "columns",
    [
        [[2, 2, None, 2], [1, 0.25, None, 2**64 - 1]],
        [[None] * 3, [2, None, 2], [1, None, 2]],
        [[2, None, 2], [1, None, -1], [1.25, None, 1.25]],
    ],
)
def test_auto_matches_smallest_closed_file(tmp_path, monkeypatch, columns, nested):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")
    fields = dict(zip(FIELDS, columns))
    obj = OPMatrix(**{k: np.array(v, dtype=object) for k, v in fields.items()})
    if nested:
        obj = Simu1(var_simu=VarLoadCurrent(OP_matrix=obj))
    path = tmp_path / "chosen.h5"
    obj.save(str(path), hdf5_op_format="auto")

    # The open-file writer does not run the whole-file planner. Force each
    # short-column choice in turn and compare actual lengths after close.
    sizes = []
    original = writer._write_short_column

    def fixed(file, group_name, name, values):
        if name in split:
            return writer._write_nullable_column(file, group_name, name, values)
        return original(file, group_name, name, values)

    monkeypatch.setattr(writer, "_write_short_column", fixed)
    monkeypatch.setattr(
        writer, "_column_size", lambda source, key: int(key == "legacy")
    )
    reference = tmp_path / "reference.h5"
    for mask in product([False, True], repeat=len(fields)):
        split = {key for key, use_list in zip(fields, mask) if use_list}
        with h5py.File(reference, "w") as h5:
            pyleecan_dict_to_hdf5(h5, obj, hdf5_op_format="auto")
        sizes.append(reference.stat().st_size)
    assert path.stat().st_size == min(sizes)
    obj = load(str(path))
    if nested:
        obj = obj.var_simu.OP_matrix
    for name, values in fields.items():
        assert getattr(obj, name).tolist() == values


def test_auto_plans_across_objects_without_mutating_input(tmp_path, monkeypatch):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")
    measure = writer._layout_size
    trials = []

    def count(data):
        trials.append(measure(data))
        return trials[-1]

    monkeypatch.setattr(writer, "_layout_size", count)
    values = np.array([None, 1, -0.0], dtype=object)
    values.setflags(write=False)
    supplied = OPMatrix(Iq_ref=values).as_dict(type_handle_ndarray=2)
    data = {"records": [supplied, supplied], "third": supplied}
    path = tmp_path / "records.h5"
    save_hdf5(None, path, obj_dict=data, hdf5_op_format="auto")
    assert len(trials) == 8 and min(trials) == path.stat().st_size
    restored = load_hdf5(str(path))[1]
    for record in restored["records"] + [restored["third"]]:
        assert record["Iq_ref"] == values.tolist()
        assert np.signbit(record["Iq_ref"][-1])
    assert supplied["Iq_ref"] is values and not values.flags.writeable
    assert set(data) == {"records", "third"}


def test_auto_limits_duplicate_matrices_to_two_layouts(tmp_path, monkeypatch):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")
    measure = writer._layout_size
    sizes = []

    def record(plan):
        sizes.append(measure(plan))
        return sizes[-1]

    monkeypatch.setattr(writer, "_layout_size", record)
    obj = OPMatrix(Iq_ref=np.array([None, 1.0], dtype=object))
    path = tmp_path / "many.h5"
    save_hdf5({str(i): obj for i in range(19)}, path, hdf5_op_format="auto")
    # Identical preferences make the baseline one of the uniform layouts.
    assert len(sizes) == 2 and path.stat().st_size == min(sizes)
    saved = load_hdf5(str(path))[1]
    assert all(saved[i]["Iq_ref"] == [None, 1.0] for i in range(19))


@pytest.mark.parametrize("case", ["bulk", "open", "dense", "long"])
def test_auto_limits_whole_file_trials(tmp_path, monkeypatch, case):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected whole-file search")

    monkeypatch.setattr(writer, "_layout_size", unexpected)
    values = np.array([None, 1.0], dtype=object)
    obj = OPMatrix(Iq_ref=values)
    path = str(tmp_path / "bounded.h5")
    if case == "bulk":
        monkeypatch.setattr(writer, "_MAX_TRIAL_BYTES", 1024)
        save_hdf5(
            None,
            path,
            {"obj": obj.as_dict(type_handle_ndarray=2), "bulk": np.arange(1024)},
            hdf5_op_format="auto",
        )
        assert load_hdf5(path)[1]["bulk"].size == 1024
    elif case == "open":
        with h5py.File(path, "w") as h5:
            h5["unrelated"] = np.array([11, 13])
            pyleecan_dict_to_hdf5(h5, obj, hdf5_op_format="auto")
            assert h5["unrelated"][()].tolist() == [11, 13]
    else:
        values = (
            np.arange(12) if case == "dense" else np.array([None] * 9, dtype=object)
        )
        OPMatrix(N0=values).save(path, hdf5_op_format="auto")
        assert load(path).N0.tolist() == values.tolist()


def test_failed_auto_trial_keeps_destination(tmp_path, monkeypatch):
    writer = import_module("pyleecan.Functions.Save.save_hdf5")
    path = tmp_path / "keep.h5"
    OPMatrix(N0=[900]).save(str(path))
    previous = path.read_bytes()

    def fail(data):
        raise OSError("failed trial")

    monkeypatch.setattr(writer, "_layout_size", fail)
    with pytest.raises(OSError, match="failed trial"):
        OPMatrix(N0=np.array([None, 1], object)).save(str(path), hdf5_op_format="auto")
    assert path.read_bytes() == previous
