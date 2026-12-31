from ....Classes.OPdq import OPdq
from ....Classes.OPdqf import OPdqf
from ....Classes.OPslip import OPslip
from . import OPMatrixException
from ._validation import _check_columns, _real_value


def get_OP(self, index):
    """Build an operating point from one row.

    A missing dq column stays unset on OPdq and OPdqf. OPslip stores
    magnitude and angle, so each supplied pair must be complete.

    Parameters
    ----------
    self : OPMatrix
        OPMatrix object to extract the OP from
    index : int
        Index of the OP to extract

    Returns
    -------
    OP : OP
        OP object

    Raises
    ------
    OPMatrixException
        If the columns do not align, the selected row contains a value
        that is not finite and real, or the point cannot hold all fields.
    """

    # A caller can replace individual columns after importing a matrix.
    count = _check_columns(self)
    row = int(index)
    if row < 0 and count is not None:
        row += count

    def scalar(field):
        # The OP setters expect Python numbers. Keep the matrix dtype intact.
        column = getattr(self, field)
        if column is None:
            return None
        return _real_value(column[index], field, row)

    def set_pair(d, q, setter):
        if getattr(self, d + "_ref") is None and getattr(self, q + "_ref") is None:
            return
        first, second = scalar(d + "_ref"), scalar(q + "_ref")
        if self.has_slip() and (first is None or second is None):
            raise OPMatrixException(
                f"OPslip requires both {d} and {q} to compute magnitude and angle."
            )
        try:
            setter(first, second)
        except (OverflowError, FloatingPointError) as exc:
            raise OPMatrixException(
                f"OP_matrix row {row + 1} overflows while converting {d} and {q}."
            ) from exc

    if self.has_slip():
        if self.If_ref is not None:
            raise OPMatrixException("OPslip cannot represent both slip and If.")
        OP = OPslip()
    elif self.If_ref is not None:
        OP = OPdqf()
    else:
        OP = OPdq()

    if self.N0 is not None:
        OP.N0 = scalar("N0")
    set_pair("Id", "Iq", OP.set_Id_Iq)
    set_pair("Ud", "Uq", OP.set_Ud_Uq)
    if self.Tem_av_ref is not None:
        OP.Tem_av_ref = scalar("Tem_av_ref")
    if self.Pem_av_ref is not None:
        if self.is_output_power in [None, True]:
            OP.Pem_av_ref = scalar("Pem_av_ref")
        else:
            OP.Pem_av_in = scalar("Pem_av_ref")
    if self.slip_ref is not None:
        OP.slip_ref = scalar("slip_ref")
    if self.If_ref is not None:
        OP.If_ref = scalar("If_ref")

    return OP
