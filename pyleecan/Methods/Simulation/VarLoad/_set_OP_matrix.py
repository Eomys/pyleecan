from numpy import ndarray

from ....Functions.load import load_init_dict
from ....Functions.Load.import_class import import_class
from ....Classes._check import check_var
from ..OPMatrix import OPMatrixException
from ..OPMatrix._validation import _check_columns
from ..OPMatrix.set_OP_array import _as_op_array


def _as_op_matrix(self, value):
    """Load an OPMatrix or convert a legacy table with the default column order.

    A string is a path to a saved Pyleecan object. File read failures are
    logged and clear the property. The constructor also uses -1 to create
    an empty OPMatrix.
    """
    if isinstance(value, str):  # Load from file
        try:
            value = load_init_dict(value)[1]
        except Exception:
            self.get_logger().error(
                "Error while loading " + value + ", setting None instead"
            )
            value = None
    if isinstance(value, dict) and "__class__" in value:
        class_obj = import_class(
            "pyleecan.Classes", value.get("__class__"), "OP_matrix"
        )
        value = class_obj(init_dict=value)
    elif isinstance(value, (list, ndarray)):
        value = _as_op_array(value)
        if value.shape[1] not in (3, 4, 5):
            raise OPMatrixException(
                "OP_matrix requires 3, 4 or 5 columns (N0, Id, Iq, optional Tem "
                "and Pem). Use set_OP_array with column names for other layouts."
            )
        class_obj = import_class("pyleecan.Classes", "OPMatrix", "OP_matrix")
        value_obj = class_obj()
        value_obj.set_OP_array(value)
        value = value_obj
    elif type(value) is int and value == -1:  # Default constructor
        OP_matrix = import_class("pyleecan.Classes", "OPMatrix", "OP_matrix")
        value = OP_matrix()
    check_var("OP_matrix", value, "OPMatrix")
    if value is not None:
        _check_columns(value, check_masks=True)
    return value


def _set_OP_matrix(self, value):
    """Assign a validated matrix and link it to its owner."""
    self._OP_matrix = _as_op_matrix(self, value)

    if self._OP_matrix is not None:
        self._OP_matrix.parent = self
