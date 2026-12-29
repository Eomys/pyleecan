# -*- coding: utf-8 -*-
import pytest

from pyleecan.Classes.LamSlot import LamSlot
from pyleecan.Classes.Slot19 import Slot19
from pyleecan.Classes.Slot import Slot

# For AlmostEqual
DELTA = 1e-5

slot19_test = list()

# Internal Slot (inwards)
lam = LamSlot(is_internal=True, Rint=0.02, Rext=0.1)
lam.slot = Slot19(Zs=8, H0=0.03, W0=0.02, W1=0.03, Wx_is_rad=False)
slot19_test.append({"test_obj": lam, "S_exp": 7.522092e-04})

# External Slot (outwards)
lam = LamSlot(is_internal=False, Rint=0.1, Rext=0.2)
lam.slot = Slot19(Zs=8, H0=0.03, W0=0.02, W1=0.03, Wx_is_rad=False)
slot19_test.append({"test_obj": lam, "S_exp": 7.515148e-04})


# python -m pytest ./Tests/Methods/Slot/test_Slot19_meth.py
class Test_Slot19_meth(object):
    """pytest for Slot19 methods"""

    @pytest.mark.parametrize("test_dict", slot19_test)
    def test_comp_surface(self, test_dict):
        """Check that the computation of the surface is correct"""
        test_obj = test_dict["test_obj"]
        result = test_obj.slot.comp_surface()

        a = result
        b = test_dict["S_exp"]
        msg = "For Surface: Return " + str(a) + " expected " + str(b)
        assert abs((a - b) / a - 0) < DELTA, msg

        # Check that the analytical method returns the same result as the numerical one
        b = Slot.comp_surface(test_obj.slot, Ndisc=400)
        msg = "Return " + str(a) + " expected " + str(b)
        assert abs((a - b) / a - 0) < DELTA, msg
