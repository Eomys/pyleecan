from os.path import join
from unittest.mock import patch

import numpy as np
import pytest

from pyleecan.Classes.ElecLUTdq import ElecLUTdq
from pyleecan.Classes.InputCurrent import InputCurrent
from pyleecan.Classes.InputVoltage import InputVoltage
from pyleecan.Classes.OPdq import OPdq
from pyleecan.Classes.Output import Output
from pyleecan.Classes.Simu1 import Simu1
from pyleecan.Classes.VarLoadCurrent import VarLoadCurrent
from pyleecan.Functions.load import load
from pyleecan.definitions import DATA_DIR


pytestmark = pytest.mark.Electrical


@pytest.fixture
def output():
    machine = load(join(DATA_DIR, "Machine", "Toyota_Prius.json"))
    elec = ElecLUTdq(
        n_Id=3,
        n_Iq=3,
        type_skin_effect=0,
        LUT_simu=Simu1(input=InputCurrent(), var_simu=VarLoadCurrent()),
    )
    return Output(simu=Simu1(machine=machine, input=InputCurrent(), elec=elec))


def _current_grid(output):
    """Capture the actual operating points just before the magnetic simulation."""

    class GridReady(Exception):
        pass

    with patch.object(Simu1, "run", autospec=True, side_effect=GridReady) as run:
        with pytest.raises(GridReady):
            output.simu.elec.run()

    return run.call_args.args[0].var_simu.get_OP_array("Id", "Iq")


@pytest.mark.parametrize("input_type", [InputCurrent, InputVoltage])
@pytest.mark.parametrize("limit, density", [(12.5, None), (0.0, 2e6), (9.75, 2e6)])
def test_elec_lutdq_preserves_current_limit(output, input_type, limit, density):
    """An explicit limit takes precedence, including zero."""
    output.simu.input = input_type(OP=OPdq(N0=600.0))
    elec = output.simu.elec
    elec.Irms_max = limit
    elec.Jrms_max = density
    grid = _current_grid(output)

    assert elec.Irms_max == limit
    np.testing.assert_array_equal(grid.min(axis=0), [-limit, -limit])
    np.testing.assert_array_equal(grid.max(axis=0), [limit, limit])


def test_elec_lutdq_uses_density_without_current_limit(output):
    output.simu.input.OP = OPdq(N0=600.0)
    elec = output.simu.elec
    elec.Jrms_max = 2e6
    winding = output.simu.machine.stator.winding
    limit = elec.Jrms_max * winding.conductor.comp_surface_active() * winding.Npcp
    grid = _current_grid(output)

    np.testing.assert_allclose(grid.min(axis=0), [-limit, -limit])
    np.testing.assert_allclose(grid.max(axis=0), [limit, limit])


def test_elec_lutdq_requires_current_or_density(output):
    with pytest.raises(Exception, match="Irms_max and Jrms_max cannot be both None"):
        output.simu.elec.run()
