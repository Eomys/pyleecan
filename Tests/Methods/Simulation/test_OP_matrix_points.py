import numpy as np
import pytest

from pyleecan.Classes.OPMatrix import OPMatrix
from pyleecan.Classes.InputCurrent import InputCurrent
from pyleecan.Classes.InputVoltage import InputVoltage
from pyleecan.Classes.OPdq import OPdq
from pyleecan.Classes.OPdqf import OPdqf
from pyleecan.Classes.OPslip import OPslip
from pyleecan.Classes.Simu1 import Simu1
from pyleecan.Classes.VarLoadCurrent import VarLoadCurrent
from pyleecan.Classes.VarLoadVoltage import VarLoadVoltage
from pyleecan.Methods.Simulation.OPMatrix import OPMatrixException


@pytest.mark.parametrize(
    "axis, other", [("Id", "Iq"), ("Iq", "Id"), ("Ud", "Uq"), ("Uq", "Ud")]
)
@pytest.mark.parametrize("excitation", [False, True])
def test_single_axis_preserves_unknown_component(axis, other, excitation):
    simu = Simu1(var_simu=VarLoadCurrent())
    names = [axis, "If"] if excitation else [axis]
    data = [[0, 3], [4, 5]] if excitation else [[0], [4]]
    simu.var_simu.set_OP_array(data, *names, input_index=1)
    matrix = simu.var_simu.OP_matrix
    assert matrix.get_N_OP() == 2
    assert getattr(matrix.get_OP_list()[0], axis + "_ref") == 0
    point = simu.input.OP
    expected_class = OPdqf if excitation else OPdq
    assert type(point) is expected_class
    assert getattr(point, axis + "_ref") == 4
    assert getattr(point, other + "_ref") is None
    if excitation:
        assert point.If_ref == 5
    polar = point.get_I0_Phi0() if axis.startswith("I") else point.get_U0_UPhi0()
    assert all(value is None for value in polar.values())


@pytest.mark.parametrize(
    "name, missing",
    [("Id", "Iq"), ("Iq", "Id"), ("Ud", "Uq"), ("Uq", "Ud"), ("If", "If")],
)
def test_unrepresentable_slip_point_does_not_replace_input(name, missing):
    simu = Simu1(var_simu=VarLoadCurrent())
    load = simu.var_simu
    load.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    before, op = load.OP_matrix, simu.input.OP
    args = ([[1200, 0.03, 4]], "N0", "slip", name)
    with pytest.raises(OPMatrixException, match=missing):
        load.set_OP_array(*args)
    assert load.OP_matrix is before and simu.input.OP is op
    load.set_OP_array(*args, is_update_input=False)
    assert load.OP_matrix.slip_ref[0] == 0.03
    assert getattr(load.OP_matrix, name + "_ref")[0] == 4
    with pytest.raises(OPMatrixException, match=missing):
        load.OP_matrix.get_OP_list()


def test_slip_with_complete_pairs_uses_the_existing_conversion():
    matrix = OPMatrix()
    matrix.set_OP_array(
        [[1200, 0.02, 3, 4, 0, 0]], "N0", "slip", "Id", "Iq", "Ud", "Uq"
    )
    op = matrix.get_OP(0)
    assert type(op) is OPslip
    assert (op.I0_ref, op.U0_ref, op.UPhi0_ref) == (5, 0, 0)
    assert op.IPhi0_ref == pytest.approx(np.arctan2(4, 3))


def test_slip_and_excitation_without_a_speed_column():
    simu = Simu1(var_simu=VarLoadCurrent())
    with pytest.raises(OPMatrixException, match="slip and If"):
        simu.var_simu.set_OP_array([[0.03, 2]], "slip_ref", "fi")


@pytest.mark.parametrize("axis", ["Id", "Iq", "Ud", "Uq"])
def test_partial_pair_is_preserved_in_each_simulation_input(axis):
    if axis.startswith("I"):
        sim = Simu1(input=InputCurrent(Nt_tot=16), var_simu=VarLoadCurrent())
    else:
        sim = Simu1(input=InputVoltage(Nt_tot=16), var_simu=VarLoadVoltage())
    sim.var_simu.set_OP_array([[900, 0], [1200, -3]], "N0", axis, input_index=1)
    inputs = sim.var_simu.get_input_list()
    assert [item.OP.N0 for item in inputs] == [900, 1200]
    assert [getattr(item.OP, axis + "_ref") for item in inputs] == [0, -3]
    assert getattr(sim.input.OP, axis + "_ref") == -3


@pytest.mark.parametrize("name", ["I0", "U0"])
@pytest.mark.parametrize("bad", [None, np.nan, np.inf, -np.inf])
def test_invalid_amplitude_without_angle(name, bad):
    matrix = OPMatrix()
    with pytest.raises(OPMatrixException, match="row 1") as error:
        matrix.set_OP_array([[bad]], name)
    assert name in str(error.value)


def test_legacy_assignment_copies_rows_but_preserves_explicit_matrix_identity():
    source = np.array([[900.0, 0.0, 4.0]])
    load = VarLoadCurrent(OP_matrix=source)
    point = load.OP_matrix
    source[:] = 17
    np.testing.assert_array_equal(point.get_OP_array("all"), [[900, 0, 4]])
    load.OP_matrix = point
    assert load.OP_matrix is point
    point.N0[0] = 1234
    assert load.OP_matrix.N0[0] == 1234


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf, None])
@pytest.mark.parametrize("name", ["N0", "Iq", "Tem", "Pem", "slip", "If"])
def test_invalid_cell_only_blocks_the_affected_point(name, bad):
    simu = Simu1(var_simu=VarLoadCurrent())
    load = simu.var_simu
    names = ("Id", "N0") if name == "N0" else ("N0", name)
    rows = [[100, 0], [200, bad]]
    load.set_OP_array(rows, *names)
    before, op = load.OP_matrix, simu.input.OP
    with pytest.raises(OPMatrixException, match="row 2") as error:
        load.set_OP_array(rows, *names, input_index=1)
    assert name in str(error.value)
    assert load.OP_matrix is before and simu.input.OP is op
    with pytest.raises(OPMatrixException, match="row 2"):
        before.get_OP(-1)
    with pytest.raises(OPMatrixException, match="row 2"):
        before.get_OP_list()


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf, None])
@pytest.mark.parametrize("names", [("I0", "IPhi0"), ("U0", "UPhi0")])
def test_invalid_angle_cannot_be_converted(names, bad):
    matrix = OPMatrix()
    matrix.set_OP_array([[900, 2, 3]], "N0", "Id", "Iq")
    with np.errstate(all="raise"), pytest.raises(
        OPMatrixException, match="row 2"
    ) as error:
        matrix.set_OP_array([[3, 0], [4, bad]], *names)
    assert names[1] in str(error.value)
    np.testing.assert_array_equal(matrix.get_OP_array("all"), [[900, 2, 3]])


def test_missing_unrelated_cell_does_not_break_polar_conversion():
    matrix = OPMatrix()
    matrix.set_OP_array([[2, 0, 12], [3, 0, None]], "I0", "Phi0", "Tem")
    assert matrix.get_OP(0).Tem_av_ref == 12
    assert matrix.Id_ref[1] == 3
    with pytest.raises(OPMatrixException, match="Tem"):
        matrix.get_OP(1)


@pytest.mark.parametrize("layout", ["regular", "reversed", "broadcast", "polar"])
def test_array_import_takes_an_independent_snapshot(layout):
    source = np.array([[900, 2, 3], [1200, 5, 4]])
    table = source
    names = ("N0", "Id", "Iq")
    if layout == "reversed":
        table, names = source[:, ::-1], names[::-1]
    elif layout == "broadcast":
        table = np.broadcast_to(source[0], (2, 3))
    elif layout == "polar":
        table, names = source[:, :2], ("N0", "I0")
    simu = Simu1(var_simu=VarLoadCurrent())
    simu.var_simu.set_OP_array(table, *names)
    matrix = simu.var_simu.OP_matrix
    for column in (matrix.N0, matrix.Id_ref, matrix.Iq_ref):
        assert not np.shares_memory(column, source)
    source[0] = 777
    assert matrix.get_OP(0).N0 == simu.input.OP.N0 == 900
    matrix.Id_ref[0] = 6
    assert source[0, 1] == 777


@pytest.mark.parametrize("column", [[1], [1, 2, 999], [], np.array(1), [[1], [2]]])
def test_invalid_column_cannot_mix_operating_points(column):
    matrix = OPMatrix(N0=[900, 1200], Id_ref=column, Iq_ref=[10, 20])
    for method in (matrix.get_N_OP, matrix.get_OP_list, lambda: matrix.get_OP(-1)):
        with pytest.raises(OPMatrixException, match="Id_ref"):
            method()


@pytest.mark.parametrize("source", ["matrix", "dict", "json", "json.gz", "h5"])
@pytest.mark.parametrize("update", [False, True])
def test_misaligned_import_preserves_reference(tmp_path, source, update):
    sim = Simu1(var_simu=VarLoadCurrent())
    load = sim.var_simu
    load.set_OP_array([[900, 1, 2]], "N0", "Id", "Iq")
    old, op = load.OP_matrix, sim.input.OP
    matrix = OPMatrix(N0=[1000, 1200], Tem_av_ref=[3, 5, 999])
    if source == "matrix":
        candidate = matrix
    elif source == "dict":
        candidate = matrix.as_dict()
    else:
        candidate = str(tmp_path / ("points." + source))
        compressed = source.endswith(".gz")
        matrix.save(
            candidate[:-3] if compressed else candidate,
            type_compression=int(compressed),
        )
    with pytest.raises(OPMatrixException, match="Tem_av_ref"):
        load.set_OP_array(candidate, input_index=-1, is_update_input=update)
    assert load.OP_matrix is old and sim.input.OP is op
    assert matrix.parent is None


def test_existing_matrix_rechecked_after_column_replacement():
    matrix = OPMatrix(N0=[900, 1200], If_ref=[2, 3])
    load = VarLoadCurrent(OP_matrix=matrix)
    assert load.OP_matrix.get_OP(-1).If_ref == 3
    matrix.If_ref = [9]
    with pytest.raises(OPMatrixException, match="If_ref"):
        load.OP_matrix.get_OP(-1)
    matrix.If_ref = [2, 5]
    assert load.OP_matrix.get_OP(-1).If_ref == 5


@pytest.mark.parametrize("bad", [1 + 2j, np.complex128(4j), True, np.bool_(True), "4"])
@pytest.mark.parametrize("slip", [False, True])
def test_invalid_scalar_is_rejected_before_dq_conversion(bad, slip):
    matrix = OPMatrix(
        N0=[900, 1200], Id_ref=np.array([1, bad], dtype=object), Iq_ref=[2, 3]
    )
    if slip:
        matrix.slip_ref = [0.1, 0.02]
    assert matrix.get_OP(0).N0 == 900
    with pytest.raises(OPMatrixException, match="row 2.*Id_ref"):
        matrix.get_OP(-1)


@pytest.mark.parametrize("bad", [True, "3", np.complex128(1 + 4j)])
def test_object_array_cannot_silently_cast_an_invalid_polar_cell(bad):
    matrix = OPMatrix()
    matrix.set_OP_array([[900, 1, 2]])
    points = np.array([[2, 0], [bad, 1]], dtype=object)
    with pytest.raises(OPMatrixException, match="row 2.*I0"):
        matrix.set_OP_array(points, "I0", "Phi0")
    assert matrix.get_OP(0).N0 == 900


@pytest.mark.parametrize("suffix", ["json", "json.gz", "h5"])
def test_saved_q_only_matrix_batch_roundtrip(tmp_path, suffix):
    matrix = OPMatrix(is_output_power=False)
    matrix.set_OP_array([[0, 12], [-3, 17]], "qi", "power")
    path = str(tmp_path / ("q." + suffix))
    compressed = suffix.endswith(".gz")
    matrix.save(path[:-3] if compressed else path, type_compression=int(compressed))
    sim = Simu1(input=InputCurrent(Nt_tot=16), var_simu=VarLoadCurrent())
    sim.var_simu.set_OP_array(path, input_index=-1)
    assert sim.input.OP.Pem_av_in == 17
    assert sim.input.OP.Iq_ref == -3 and sim.input.OP.Id_ref is None
    inputs = sim.var_simu.get_input_list()
    assert [(item.OP.Iq_ref, item.OP.Pem_av_in) for item in inputs] == [
        (0, 12),
        (-3, 17),
    ]


@pytest.mark.parametrize("d,q", [("Id", "Iq"), ("Ud", "Uq")])
def test_slip_magnitude_overflow_is_reported_before_assignment(d, q):
    sim = Simu1(var_simu=VarLoadCurrent())
    load = sim.var_simu
    load.set_OP_array([[900, 3, 4]], "N0", "Id", "Iq")
    old, op = load.OP_matrix, sim.input.OP
    with pytest.raises(OPMatrixException, match="row 1.*" + d):
        load.set_OP_array([[1200, 1.7e308, 1.7e308, 0.02]], "N0", d, q, "slip")
    assert load.OP_matrix is old and sim.input.OP is op


@pytest.mark.parametrize("compressed", [False, True])
def test_missing_json_cell_stays_missing(tmp_path, compressed):
    matrix = OPMatrix()
    matrix.set_OP_array([[900, 0], [1200, None]], "N0", "Iq")
    path = str(tmp_path / "missing.json")
    matrix.save(path, type_compression=int(compressed))
    load = VarLoadCurrent(OP_matrix=path + (".gz" if compressed else ""))
    assert load.OP_matrix.get_OP(0).Iq_ref == 0
    assert load.OP_matrix.Iq_ref[1] is None
    with pytest.raises(OPMatrixException, match="row 2.*Iq"):
        load.OP_matrix.get_OP(1)
