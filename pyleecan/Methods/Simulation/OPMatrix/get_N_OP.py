from . import OPMatrixException
from ._validation import _check_columns


def get_N_OP(self):
    """Return the row count from speed or a stored dq component.

    Parameters
    ----------
    self : OPMatrix
        An OPMatrix object

    Returns
    -------
    N_OP : int
        Number of operating point in the OP_matrix
    """

    _check_columns(self)
    # Keep the established order and allow q-only tables as a fallback.
    for column in (self.N0, self.Id_ref, self.Ud_ref, self.Iq_ref, self.Uq_ref):
        if column is not None:
            return len(column)
    if self.has_slip() and self.If_ref is not None:
        raise OPMatrixException("Cannot build an OPslip point from slip and If.")
    raise OPMatrixException(
        "Cannot determine the number of operating points. "
        "Provide N0, Id, Iq, Ud or Uq."
    )
