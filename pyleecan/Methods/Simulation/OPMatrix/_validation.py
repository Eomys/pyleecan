"""Validation shared by OPMatrix imports and operating point selection."""

from numpy import floating, integer, isfinite, ndarray
from numpy.ma import is_masked

from . import OPMatrixException


_FIELD_BY_NAME = {
    alias: field
    for field, aliases in {
        "N0": ("n0", "no", "0n", "on"),
        "Id_ref": ("id", "di", "id_ref"),
        "Iq_ref": ("iq", "qi", "iq_ref"),
        "Tem_av_ref": ("tem", "t", "tem_av", "tem_av_ref", "torque"),
        "Pem_av_ref": ("pem", "p", "pem_av", "pem_av_ref", "power"),
        "Ud_ref": ("ud", "du", "ud_ref"),
        "Uq_ref": ("uq", "qu", "uq_ref"),
        "slip_ref": ("slip", "slip_ref"),
        "If_ref": ("if", "fi"),
    }.items()
    for alias in aliases
}
_FIELDS = tuple(dict.fromkeys(_FIELD_BY_NAME.values()))


def _has_masked_values(value):
    """Check before asarray can discard masks on a table, row or cell."""
    if isinstance(value, (list, tuple)):
        return any(_has_masked_values(item) for item in value)
    if isinstance(value, ndarray):
        return is_masked(value) or (
            value.dtype.hasobject and any(is_masked(item) for item in value.flat)
        )
    return False


def _check_columns(matrix, check_masks=False):
    """Check the shape of every supplied column, even for negative indexing."""
    count = None
    first = None
    for field in _FIELDS:
        column = getattr(matrix, field)
        if column is None:
            continue
        if column.ndim != 1:
            raise OPMatrixException(
                f"Expected a 1D OP_matrix column for {field}, got shape {column.shape}."
            )
        if count is None:
            count, first = len(column), field
        elif len(column) != count:
            raise OPMatrixException(
                f"OP_matrix column {field} has length {len(column)}, "
                f"expected {count} to match {first}."
            )
        if check_masks and _has_masked_values(column):
            raise OPMatrixException(f"OP_matrix contains masked values in {field}.")
    return count


def _real_value(value, field, row, *, allow_missing=False):
    """Return a real scalar before OPslip or NumPy can coerce it."""
    if isinstance(value, (integer, floating)):
        value = value.item()
    if allow_missing and value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and (allow_missing or isfinite(value)):
        return value
    raise OPMatrixException(
        f"OP_matrix row {row + 1} requires a finite real value for {field}."
    )
