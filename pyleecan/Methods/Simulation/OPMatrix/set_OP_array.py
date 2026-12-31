from numpy import asarray, exp, isfinite, zeros
from . import OPMatrixException
from ._validation import _FIELD_BY_NAME, _has_masked_values, _real_value


_POLAR_NAMES = {
    "i0": "I0",
    "phi0": "Phi0",
    "iphi0": "Phi0",
    "u0": "U0",
    "uphi0": "UPhi0",
}
_POLAR_AXES = (("I0", "Phi0", "Id", "Iq"), ("U0", "UPhi0", "Ud", "Uq"))


def _resolve_columns(names, supplied):
    """Identify each source column before a conversion can overwrite another."""

    def describe(index):
        suffix = ", inferred" if index >= supplied else ""
        return f"column {index + 1} ({names[index]!r}{suffix})"

    positions = {}
    for index, name in enumerate(names):
        key = name.lower()
        field = _FIELD_BY_NAME.get(key) or _POLAR_NAMES.get(key)
        if field is None:
            raise OPMatrixException(f"Unknown OP_matrix {describe(index)}.")
        if field in positions:
            raise OPMatrixException(
                f"OP_matrix {describe(positions[field])} and {describe(index)} "
                f"both specify {field}. Give each column a distinct quantity."
            )
        positions[field] = index

    for magnitude, phase, d, q in _POLAR_AXES:
        if magnitude not in positions:
            if phase in positions:
                raise OPMatrixException(
                    f"OP_matrix {describe(positions[phase])} requires {magnitude}."
                )
            continue
        # A missing angle still produces both components, including a zero q.
        for axis in (d, q):
            field = axis + "_ref"
            if field in positions:
                raise OPMatrixException(
                    f"OP_matrix {describe(positions[magnitude])} and "
                    f"{describe(positions[field])} both specify {axis}. "
                    f"Choose either {magnitude} or {d}/{q}."
                )
    return positions


def _as_op_array(value):
    """Check the row/column layout before reading or replacing any columns."""
    if _has_masked_values(value):
        raise OPMatrixException(
            "OP_matrix contains masked values. Fill or remove them before import."
        )
    try:
        data = asarray(value)
    except (TypeError, ValueError) as exc:
        raise OPMatrixException(
            "OP_matrix must be a rectangular 2D array with one operating point per row."
        ) from exc
    if data.ndim != 2:
        raise OPMatrixException(
            "OP_matrix must be a 2D array with one operating point per row, "
            f"got shape {data.shape}."
        )
    return data


def _polar_column(column, name):
    """Check values before performing a conversion on the whole column."""
    if column.dtype.hasobject:
        # A missing cell elsewhere can give a numeric column object dtype.
        for row, value in enumerate(column):
            _real_value(value, name, row)
        try:
            column = column.astype(float)
        except (TypeError, ValueError, OverflowError) as exc:
            raise OPMatrixException(f"Expected numeric values for {name}.") from exc
    if column.dtype.kind not in "iuf":
        raise OPMatrixException(f"Expected real numeric values for {name}.")
    valid = isfinite(column)
    if not valid.all():
        raise OPMatrixException(
            f"OP_matrix row {valid.argmin() + 1} requires a finite value for {name}."
        )
    return column


def set_OP_array(self, OP_matrix, *arg_list):
    """Set operating points from rows with named columns.

    Supply one name per column, for example
    ``matrix.set_OP_array(points, "N0", "Id", "Iq", "Pem")``
    for speed, dq currents and power without torque.

    Parameters
    ----------
    self : OPMatrix
        OPMatrix object to update
    OP_matrix : ndarray or list of lists
        A 2D array with one row per operating point. The matrix keeps
        independent copies of the supplied columns. Polar columns must
        be finite for conversion. Other columns are checked row by row
        when get_OP builds the operating point.
    *arg_list : str
        Column names in data order. Without names, tables with one to five
        columns use the corresponding prefix of N0, Id, Iq, Tem, Pem.
        For compatibility, three names may omit a trailing Tem or both
        Tem and Pem. Four names may omit a trailing Pem. Other counts
        must match. Inferred trailing names are logged as a warning.
        I0/Phi0 and U0/UPhi0 are converted to Id/Iq and Ud/Uq respectively.
        Angles are in radians and default to zero when omitted.
        Choose one representation per quantity. For example, I0 can be
        combined with Ud and Uq, but it already defines both Id and Iq.

    Raises
    ------
    OPMatrixException
        If the table has masked values, is not rectangular and 2D, or if
        columns are unknown or conflict after resolving aliases, defaults
        and polar coordinates.
    """
    OP_matrix = _as_op_array(OP_matrix)
    width = OP_matrix.shape[1]
    if len(arg_list) == 1 and isinstance(arg_list[0], tuple):
        arg_list = arg_list[0]
    supplied = len(arg_list)
    arg_list = list(arg_list)

    defaults = ["N0", "Id", "Iq", "Tem", "Pem"]
    if not arg_list and 1 <= width <= len(defaults):
        arg_list = defaults[:width]
    elif 3 <= supplied < width <= len(defaults):
        arg_list.extend(defaults[supplied:width])
    if not width:
        raise OPMatrixException("OP_matrix must have at least one column.")
    if len(arg_list) != width:
        raise OPMatrixException(
            f"Expected one name per OP_matrix column, got {len(arg_list)} "
            f"names for {width} columns."
        )
    if not all(isinstance(name, str) for name in arg_list):
        raise OPMatrixException("OP_matrix column names must be strings.")

    positions = _resolve_columns(arg_list, supplied)
    if not supplied:
        self.get_logger().info("Assuming OP_matrix columns %s", arg_list)
    elif supplied < width:
        self.get_logger().warning(
            "Assuming trailing OP_matrix columns %s. Specify all column names "
            "in set_OP_array to avoid ambiguity.",
            arg_list[supplied:],
        )

    # Callers can reuse their input buffer after the reference point is set.
    values = {field: OP_matrix[:, i].copy() for field, i in positions.items()}
    for magnitude, phase, d, q in _POLAR_AXES:
        if magnitude not in positions:
            continue
        amplitude = _polar_column(values.pop(magnitude), arg_list[positions[magnitude]])
        arg_list[positions[magnitude]] = d
        if phase in positions:
            angle = _polar_column(values.pop(phase), arg_list[positions[phase]])
            z = amplitude * exp(1j * angle)
            values[d + "_ref"] = z.real
            values[q + "_ref"] = z.imag
            arg_list[positions[phase]] = q
        else:
            values[d + "_ref"] = amplitude
            values[q + "_ref"] = zeros(OP_matrix.shape[0])
            arg_list.append(q)

    is_output_power = self.is_output_power
    self._set_None()
    self.is_output_power = is_output_power
    for attr, column in values.items():
        setattr(self, attr, column)
    self.col_names = arg_list
