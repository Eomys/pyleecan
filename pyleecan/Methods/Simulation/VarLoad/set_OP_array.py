from numpy import ndarray
from ....Classes.OPMatrix import OPMatrix
from ._set_OP_matrix import _as_op_matrix


def set_OP_array(self, OP_matrix, *arg_list, is_update_input=True, input_index=0):
    """Set operating points and optionally select the simulation's reference point.

    Prefer explicit column names, for example
    ``load.set_OP_array(points, "N0", "Id", "Iq", "Tem")``.
    Assigning ``load.OP_matrix`` directly does not update the simulation input.
    Each quantity may appear only once. Aliases such as Id and Id_ref,
    inferred columns and components derived from I0 or U0 all count.
    Conflicting columns raise OPMatrixException before the matrix or the
    reference point changes. If the selected row cannot be converted to a
    reference point, the previous matrix and simulation input are retained.

    Parameters
    ----------
    self : VarLoad
        A VarLoad object
    OP_matrix : ndarray, list of lists, OPMatrix, dict, str or None
        One row per operating point. An existing OPMatrix, its serialized
        dictionary or a path to a saved OPMatrix file (.json, .json.gz or
        .h5) already defines its columns. None clears the matrix.
    *arg_list : str
        Column names in data order for arrays and lists of rows.
        See OPMatrix.set_OP_array for defaults and conversions.
    is_update_input : bool
        Update the parent simulation's input from the selected row.
    input_index : int
        Zero-based row index for the reference point (default 0).
    """

    if isinstance(OP_matrix, (ndarray, list)):
        matrix = OPMatrix()
        matrix.set_OP_array(OP_matrix, *arg_list)
    else:
        matrix = _as_op_matrix(self, OP_matrix)

    if is_update_input and matrix is not None:
        _update_input(self, matrix, input_index)
    self.OP_matrix = matrix


def _update_input(self, matrix, input_index):
    """Build the reference point before replacing the current matrix."""
    # Scan parent to find the input
    Sinput = None
    if self.parent is not None and hasattr(self.parent, "input"):
        Sinput = self.parent.input
    elif (
        self.parent is not None
        and self.parent.parent is not None
        and hasattr(self.parent.parent, "input")
    ):
        Sinput = self.parent.parent.input
    if Sinput is None:
        self.get_logger().warning("Can't find input when setting OP_matrix")
        return

    # Set the input OP
    if input_index >= matrix.get_N_OP():
        self.get_logger.warning(
            "Index "
            + str(input_index)
            + " is not in the OP_matrix with "
            + str(matrix.get_N_OP())
            + " OP(s)"
        )
        input_index = 0
    Sinput.OP = matrix.get_OP(input_index)
