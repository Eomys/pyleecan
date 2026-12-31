from unittest.mock import patch

import numpy as np
import pytest

from pyleecan.Classes.OPMatrix import OPMatrix
from pyleecan.Classes.Simu1 import Simu1
from pyleecan.Classes.VarLoadCurrent import VarLoadCurrent
from pyleecan.Methods.Simulation.OPMatrix import OPMatrixException


@pytest.mark.parametrize("width", [3, 4, 5])
@pytest.mark.parametrize("as_list", [False, True])
def test_legacy_matrix_assignment(width, as_list):
    data = np.arange(2 * width, dtype=float).reshape(2, width)
    load = VarLoadCurrent(OP_matrix=data.tolist() if as_list else data)
    names = ["N0", "Id", "Iq", "Tem", "Pem"][:width]
    assert load.OP_matrix.parent is load
    assert load.OP_matrix.col_names == names
    np.testing.assert_array_equal(load.get_OP_array(*names), data)


def test_matrix_object_dict_and_file(tmp_path):
    matrix = OPMatrix()
    matrix.set_OP_array(np.array([[1200.0, 2.0, 3.0]]), "N0", "Id", "Iq")
    path = str(tmp_path / "points.json")
    matrix.save(path)
    load = VarLoadCurrent(OP_matrix=matrix)
    assert load.OP_matrix is matrix
    for source in (matrix.as_dict(), path):
        load.OP_matrix = source
        assert load.OP_matrix.parent is load
        np.testing.assert_array_equal(load.get_OP_array("Id", "Iq"), [[2.0, 3.0]])
    load.OP_matrix = None
    assert load.OP_matrix is None


@pytest.mark.parametrize("as_list", [False, True])
def test_explicit_order_updates_reference_point(as_list):
    data = np.array([[3.0, 900.0, 4.0], [5.0, 1200.0, 6.0]])
    simu = Simu1(var_simu=VarLoadCurrent())
    simu.var_simu.set_OP_array(
        data.tolist() if as_list else data, "Iq", "N0", "Id", input_index=1
    )
    op = simu.input.OP
    assert (op.N0, op.Id_ref, op.Iq_ref) == (1200.0, 6.0, 5.0)


@pytest.mark.parametrize(
    "names, width, inferred",
    [
        (("N0", "Id", "Iq"), 4, ["Tem"]),
        (("N0", "Id", "Iq"), 5, ["Tem", "Pem"]),
        (("N0", "Id", "Iq", "Tem"), 5, ["Pem"]),
        (("N0", "Id", "Iq", "Pem"), 4, []),
    ],
)
def test_inferred_columns(names, width, inferred):
    matrix = OPMatrix()
    with patch.object(matrix.get_logger(), "warning") as warning:
        matrix.set_OP_array(np.ones((1, width)), *names)
    assert matrix.col_names == list(names) + inferred
    if inferred:
        warning.assert_called_once()
        assert all(name in str(warning.call_args) for name in inferred)
    else:
        warning.assert_not_called()


@pytest.mark.parametrize(
    "invalid", [[], [1, 2, 3], [[1, 2], [3]], np.array(1), np.ones((2, 3, 1))]
)
def test_invalid_matrix_shape(invalid):
    load = VarLoadCurrent(OP_matrix=[[1200, 2, 3]])
    previous = load.OP_matrix
    with pytest.raises(OPMatrixException, match="2D"):
        load.OP_matrix = invalid
    assert load.OP_matrix is previous


@pytest.mark.parametrize("width", [0, 1, 2, 6])
def test_invalid_legacy_width(width):
    with pytest.raises(OPMatrixException, match="3, 4 or 5"):
        VarLoadCurrent(OP_matrix=np.ones((2, width)))


@pytest.mark.parametrize(
    "names", [("N0", "Id"), ("N0", None, "Iq"), ("N0", "Id", "unknown")]
)
def test_invalid_input_preserves_previous_points(names):
    load = VarLoadCurrent(OP_matrix=[[1200, 2, 3]])
    previous = load.OP_matrix
    with pytest.raises(OPMatrixException, match="2D"):
        load.set_OP_array(np.ones(3), "N0", "Id", "Iq", is_update_input=False)
    assert load.OP_matrix is previous
    with pytest.raises(OPMatrixException):
        previous.set_OP_array(np.ones((1, 3)), *names)
    assert previous.col_names == ["N0", "Id", "Iq"]
    np.testing.assert_array_equal(previous.get_OP_array("Id", "Iq"), [[2, 3]])


def test_failed_file_load_does_not_update_input(tmp_path):
    simu = Simu1(var_simu=VarLoadCurrent())
    initial = simu.input.OP
    simu.var_simu.set_OP_array(str(tmp_path / "missing.json"))
    assert simu.var_simu.OP_matrix is None
    assert simu.input.OP is initial


@pytest.mark.parametrize("as_list", [False, True])
def test_polar_columns_in_integer_rows(as_list):
    data = np.array([[900, 2, 1, 4, -1]])
    data.setflags(write=False)
    load = VarLoadCurrent()
    load.set_OP_array(
        data.tolist() if as_list else data,
        "N0",
        "I0",
        "Phi0",
        "U0",
        "UPhi0",
        is_update_input=False,
    )
    np.testing.assert_allclose(
        load.get_OP_array("Id", "Iq", "Ud", "Uq"),
        [[2 * np.cos(1), 2 * np.sin(1), 4 * np.cos(1), -4 * np.sin(1)]],
    )


@pytest.mark.parametrize(
    "names, width, conflict",
    [
        (("N0", "Id", "Id"), 3, (2, 3)),
        (("N0", "Id", "ID_ref"), 3, (2, 3)),
        (("N0", "Id", "Tem"), 4, (3, 4)),
        (("T", "N0", "Iq"), 5, (1, 4)),
        (("N0", "Id", "Iq", "power"), 5, (4, 5)),
        (("N0", "I0", "Iq"), 3, (2, 3)),
        (("N0", "DI", "IPhi0", "I0"), 4, (2, 4)),
        (("N0", "U0", "Uq_ref"), 3, (2, 3)),
        (("UPhi0", "U0", "Ud"), 3, (2, 3)),
        (("I0", "Phi0", "IPhi0"), 3, (2, 3)),
    ],
)
def test_conflicting_columns_preserve_matrix(names, width, conflict):
    matrix = OPMatrix(is_output_power=False)
    matrix.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    data = np.arange(2 * width, dtype=float).reshape(2, width)
    before = data.copy()
    with patch.object(matrix.get_logger(), "warning") as warning:
        with pytest.raises(OPMatrixException) as exc:
            matrix.set_OP_array(data, *names)
    warning.assert_not_called()
    message = str(exc.value)
    for number in conflict:
        assert f"column {number} " in message
        if number <= len(names):
            assert names[number - 1] in message
        else:
            assert "inferred" in message
    np.testing.assert_array_equal(data, before)
    assert matrix.col_names == ["N0", "Id", "Iq"]
    assert matrix.is_output_power is False
    np.testing.assert_array_equal(matrix.get_OP_array("all"), [[900, 2, 3]])


def test_conflict_keeps_reference_point():
    simu = Simu1(var_simu=VarLoadCurrent())
    load = simu.var_simu
    load.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    previous, reference = load.OP_matrix, simu.input.OP
    with pytest.raises(OPMatrixException):
        load.set_OP_array([[1200, 2, 30, 45]], "N0", "Id", "Tem")
    assert load.OP_matrix is previous
    assert simu.input.OP is reference


def test_polar_and_cartesian_for_different_quantities():
    matrix = OPMatrix()
    matrix.set_OP_array([[4, 5, 1200, 3]], "Uq", "I0", "N0", "Ud")
    assert matrix.col_names == ["Uq", "Id", "N0", "Ud", "Iq"]
    np.testing.assert_array_equal(matrix.get_OP_array("all"), [[4, 5, 1200, 3, 0]])


@pytest.mark.parametrize(
    "phase, required", [("Phi0", "I0"), ("IPhi0", "I0"), ("UPhi0", "U0")]
)
def test_angle_without_magnitude(phase, required):
    with pytest.raises(OPMatrixException, match=f"requires {required}"):
        OPMatrix().set_OP_array([[1200, 0.3]], "N0", phase)


@pytest.mark.parametrize("dtype", [np.float16, np.float32, np.int16, np.uint32])
@pytest.mark.parametrize(
    "name, d, q", [("I0", "Id_ref", "Iq_ref"), ("U0", "Ud_ref", "Uq_ref")]
)
def test_reference_from_amplitude_without_angle(dtype, name, d, q):
    simu = Simu1(var_simu=VarLoadCurrent())
    points = np.array([[900, 4], [1200, 5]], dtype=dtype)
    points.setflags(write=False)
    simu.var_simu.set_OP_array(points, "N0", name, input_index=1)
    op = simu.input.OP
    assert (op.N0, getattr(op, d), getattr(op, q)) == (1200, 5, 0)
    assert simu.var_simu.OP_matrix.N0.dtype == points.dtype


@pytest.mark.parametrize("source", ["matrix", "row", "cell", "object"])
def test_masked_values_cannot_leak_into_reference(source):
    data = np.ma.array([[1200, 1, 999]], mask=[[False, False, True]])
    if source == "row":
        data = [data[0]]
    elif source == "cell":
        data = [[1200, 1, np.ma.masked]]
    elif source == "object":
        data = np.array([[1200, 1, np.ma.masked]], dtype=object)
    simu = Simu1(var_simu=VarLoadCurrent())
    load = simu.var_simu
    load.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    previous, reference = load.OP_matrix, simu.input.OP
    with pytest.raises(OPMatrixException, match="masked"):
        load.set_OP_array(data, "N0", "Id", "Iq")
    with pytest.raises(OPMatrixException, match="masked"):
        load.OP_matrix = data
    assert load.OP_matrix is previous
    assert simu.input.OP is reference


def test_unmasked_array_is_accepted():
    data = np.ma.array([[1200, 1, 2]], mask=False)
    matrix = OPMatrix()
    matrix.set_OP_array(data, "N0", "Id", "Iq")
    np.testing.assert_array_equal(matrix.get_OP_array("all"), [[1200, 1, 2]])


def test_mask_in_unselected_row_of_existing_matrix():
    simu = Simu1(var_simu=VarLoadCurrent())
    load = simu.var_simu
    load.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    previous, reference = load.OP_matrix, simu.input.OP
    candidate = OPMatrix(
        N0=[1000, 1200], Id_ref=[1, 2], Iq_ref=np.ma.array([3, 999], mask=[0, 1])
    )
    with pytest.raises(OPMatrixException, match="masked"):
        load.set_OP_array(candidate, input_index=0)
    assert load.OP_matrix is previous
    assert simu.input.OP is reference
    assert candidate.parent is None


@pytest.mark.parametrize("name", ["Id", "Iq", "Ud", "Uq", "I0", "U0"])
def test_mask_in_unselected_row_is_rejected(name):
    matrix = OPMatrix()
    matrix.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    points = np.ma.array([[1200, 1], [1500, 999]], mask=[[0, 0], [0, 1]])
    with pytest.raises(OPMatrixException, match="masked"):
        matrix.set_OP_array(points, "N0", name)
    np.testing.assert_array_equal(matrix.get_OP_array("all"), [[900, 2, 3]])


@pytest.mark.parametrize("source", ["array", "matrix", "dictionary", "path"])
def test_reference_failure_keeps_both_objects(source, tmp_path):
    simu = Simu1(var_simu=VarLoadCurrent())
    load = simu.var_simu
    load.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    previous, reference = load.OP_matrix, simu.input.OP
    candidate = OPMatrix()
    candidate.set_OP_array([[5.0]], "Tem")
    if source == "array":
        args = ([[5.0]], "Tem")
    elif source == "matrix":
        args = (candidate,)
    elif source == "dictionary":
        args = (candidate.as_dict(),)
    else:
        path = str(tmp_path / "torque.json")
        candidate.save(path)
        args = (path,)
    with pytest.raises(OPMatrixException):
        load.set_OP_array(*args)
    assert load.OP_matrix is previous
    assert simu.input.OP is reference
    assert candidate.parent is None
    load.set_OP_array(*args, is_update_input=False)
    np.testing.assert_array_equal(load.OP_matrix.Tem_av_ref, [5])
    assert simu.input.OP is reference
