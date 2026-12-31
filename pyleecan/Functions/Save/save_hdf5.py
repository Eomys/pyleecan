import os
import stat
import tempfile
from contextlib import ExitStack
from datetime import datetime
from errno import ENOMEM
from io import BytesIO
from itertools import product
from os import PathLike
from struct import pack
from time import sleep

import numpy as np
from h5py import File as FileH5
from h5py import get_config, h5d, h5f, h5g, h5o, h5p, h5s, h5t

from ... import __version__
from ...definitions import PACKAGE_NAME
from .._hdf5_op import write_op_column
from . import _hdf5_layout


_SHORT_ROWS = _hdf5_layout.SHORT_ROWS
# One OPMatrix has at most nine numeric columns. Do not grow the search
# exponentially for collections of matrices or duplicate large simulations.
_MAX_LAYOUT_COLUMNS = 9
# Limit single-column sweeps to two full matrices. Wider collections
# compare the per-column and both uniform layouts in at most three trials.
_MAX_BOUNDED_COLUMNS = 2 * _MAX_LAYOUT_COLUMNS
# Limit metadata even if every field is an empty group with zero payload.
_MAX_TRIAL_FIELDS = 4096
_MAX_TRIAL_BYTES = 64 * 1024**2
_MAX_IMAGE_BYTES = 8 * 1024**2


class _NullableColumn(list):
    """Prevalidated OPMatrix cells and the caller's choice of storage."""

    def __init__(self, storage):
        super().__init__()
        self.storage = storage
        self.candidate = None
        self.scalars = None
        self.stream = None


def _op_column(name, values, storage):
    """Use numeric datasets for dense data and prepare missing cells separately."""
    if isinstance(values, np.ndarray):
        if np.ma.is_masked(values):
            raise ValueError(f"Cannot save masked OPMatrix column {name}.")
        if values.dtype.kind in "UmM":
            raise TypeError(f"Unsupported OPMatrix {name} dtype {values.dtype}.")
        if values.dtype.kind != "O":
            return values
        if values.ndim != 1:
            raise ValueError(f"Expected a one-dimensional OPMatrix column for {name}.")
    elif not isinstance(values, list):
        return values

    cells = _NullableColumn(storage)
    # Batch homogeneous series only. Keep mixed numbers, NumPy scalars and
    # out-of-range values on the row-wise path with its precise diagnostics.
    if (
        storage != "legacy"
        and len(values) >= 128
        and type(values) in (list, np.ndarray)
    ):
        kinds = set(map(type, values))
        if type(None) in kinds and kinds <= {float, type(None)}:
            cells.stream = "float64"
        elif kinds == {int, type(None)}:
            if all(x is None or -(2**63) <= x < 2**63 for x in values):
                cells.stream = "int64"
            elif all(x is None or 2**63 <= x < 2**64 for x in values):
                cells.stream = "uint64"
        if cells.stream is not None:
            cells.extend(values)
            return cells
    for row, value in enumerate(values, 1):
        if value is None or type(value) is float:
            cells.append(value)
            continue
        if isinstance(value, np.generic) and value.dtype.kind in "iuf":
            value = value.item()
        if isinstance(value, int) and not isinstance(value, bool):
            if not -(2**63) <= value < 2**64:
                raise OverflowError(
                    f"OPMatrix {name} row {row} exceeds HDF5 integer range."
                )
        elif value is not None and not isinstance(value, float):
            raise TypeError(f"OPMatrix {name} row {row} must be a real number or None.")
        cells.append(value)

    if None in cells:
        return cells
    array = np.asarray(cells)
    if array.dtype.kind == "f":
        # NumPy can promote mixed signed and unsigned integers to float64.
        if cells and all(isinstance(x, int) and x >= 0 for x in cells):
            return np.asarray(cells, dtype=np.uint64)
        for row, (original, stored) in enumerate(zip(cells, array), 1):
            if isinstance(original, int) and int(stored) != original:
                raise ValueError(f"OPMatrix {name} row {row} loses integer precision.")
    return values if isinstance(values, list) else array


def _prepare_columns(data, storage):
    """Copy only containers on the path to an OPMatrix, never caller arrays."""
    if isinstance(data, dict):
        if isinstance(data.get("__class__"), str) and data["__class__"] == "OPMatrix":
            return {
                name: (
                    value
                    if name == "col_names"
                    or not isinstance(name, str)
                    or name.startswith("__")
                    else _op_column(name, value, storage)
                )
                for name, value in data.items()
            }
        items = data.items()
    elif isinstance(data, list):
        items = enumerate(data)
    else:
        return data

    result = data
    for key, child in items:
        if isinstance(child, (dict, list)):
            converted = _prepare_columns(child, storage)
            if converted is not child:
                if result is data:
                    result = data.copy()
                result[key] = converted
    return result


def _hdf5_data(obj, obj_dict, storage):
    if not isinstance(storage, str) or storage not in ("legacy", "compact", "auto"):
        raise ValueError("hdf5_op_format must be 'legacy', 'compact' or 'auto'.")
    if obj_dict is None:
        if isinstance(obj, dict):
            obj_dict = {
                key: val.as_dict(type_handle_ndarray=2) for key, val in obj.items()
            }
        else:
            obj_dict = obj.as_dict(type_handle_ndarray=2)
    data = _prepare_columns(obj_dict, storage).copy()
    data["__save_date__"] = datetime.now().strftime("%Y_%m_%d %Hh%Mmin%Ss ")
    data["__version__"] = PACKAGE_NAME + "_" + __version__
    return data


def save_hdf5(obj, save_path, obj_dict=None, *, hdf5_op_format="legacy"):
    """
    Save a Pyleecan object in HDF5 format.

    Dense OPMatrix columns use numeric datasets. Missing cells are distinct
    from NaN in both supported representations.

    Paths are replaced after the new HDF5 file has been closed and verified.
    Caller-owned file-like objects are written in place.

    Parameters
    ----------
    obj: Pyleecan object
        object to save
    save_path: str
        file path
    obj_dict : dict
        obj.as_dict to save (optionnal to skip call to as_dict)
    hdf5_op_format : str
        "legacy" uses a split list readable by older versions. "compact"
        uses versioned numeric streams for columns containing None. "auto"
        compares layouts for path saves within the search budget, including
        eligible large numeric arrays. Larger searches compare a limited
        set including the per-column choice when resources permit.
        Long columns use streams in both newer modes.
        Both "compact" and "auto" can require a version-aware reader.
    """

    data = _hdf5_data(obj, obj_dict, hdf5_op_format)
    if not isinstance(save_path, (str, bytes, PathLike)):
        with FileH5(save_path, "w") as file5:
            _write_hdf5_data(file5, data)
        return

    _save_path(os.path.realpath(os.fsdecode(save_path)), data, hdf5_op_format)


def _save_path(path, data, storage):
    """Replace a path only after a complete, readable sibling file is closed."""
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        mode = None
    if mode is not None:
        if not stat.S_ISREG(mode):
            raise OSError(f"Expected a regular HDF5 file: {path}")
        if not (mode & 0o222) or not os.access(path, os.W_OK):
            raise PermissionError(f"Cannot overwrite read-only file: {path}")

    fd, temporary = tempfile.mkstemp(
        prefix=".pyleecan-", suffix=".h5", dir=os.path.dirname(path)
    )
    try:
        os.close(fd)
        with ExitStack() as stack:
            if storage == "auto":
                _plan_auto(stack, data, temporary)
            with FileH5(temporary, "w") as file5:
                _write_hdf5_data(file5, data)
        with FileH5(temporary, "r") as check:
            if "__version__" not in check or "__save_date__" not in check:
                raise OSError("Incomplete HDF5 file")
        with open(temporary, "r+b") as stream:
            os.fsync(stream.fileno())
        # On Windows chmod only toggles the read-only flag. Both the new
        # file and any existing, validated target are already writable.
        if mode is not None and os.name != "nt":
            os.chmod(temporary, mode & 0o777)
        _replace_file(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _replace_file(source, target):
    """Allow a short-lived Windows file lock to clear without rewriting data."""
    for delay in (0.01, 0.03, 0.06):
        try:
            return os.replace(source, target)
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            sleep(delay)
    os.replace(source, target)


def pyleecan_dict_to_hdf5(file, obj, obj_dict=None, *, hdf5_op_format="legacy"):
    """
    Save a dict from a pyleecan object in the hdf5 file

    Parameters
    ----------
    file:
        hdf5 file
    obj: Pyleecan object
        object to save
    obj_dict : dict
        obj.as_dict to save (optionnal to skip call to as_dict)
    hdf5_op_format : str
        "legacy", "compact" or "auto". An open file keeps its existing
        contents and allocation settings, so "auto" selects per column.
    """
    _write_hdf5_data(file, _hdf5_data(obj, obj_dict, hdf5_op_format))


def _write_hdf5_data(file, obj_dict):
    # A sparse standalone matrix often contains eight identical unset fields.
    # Reuse their scalar creation parameters, keeping independent datasets.
    missing = None
    matrix = (
        isinstance(obj_dict.get("__class__"), str)
        and obj_dict["__class__"] == "OPMatrix"
        and not get_config().track_order
    )
    for key, val in obj_dict.items():
        # Object that need groups
        if isinstance(val, dict) or isinstance(val, list):
            variable_to_hdf5(file, "", val, key)
        # Dataset
        elif isinstance(val, np.ndarray):
            file[key] = val
        elif (
            val is None
            and matrix
            and isinstance(key, str)
            and key.isascii()
            and "/" not in key
        ):
            if missing is None:
                missing = np.asarray(b"NoneValue")
                dtype = h5t.py_create(missing.dtype)
                space = h5s.create(h5s.SCALAR)
                props = h5p.create(h5p.DATASET_CREATE)
                props.set_obj_track_times(False)
            dataset = h5d.create(file.id, key.encode(), dtype, space, dcpl=props)
            try:
                dataset.write(h5s.ALL, h5s.ALL, missing)
            finally:
                dataset.close()
        elif val is None:
            # None is not available in H5 => we use a string
            file[key] = np.bytes_("NoneValue".encode("ISO-8859-2"))
        elif isinstance(val, str):
            file[key] = np.bytes_(val.encode("ISO-8859-2"))
        else:
            file[key] = val


def _write_nullable_column(file, group_name, name, values):
    """Keep the legacy list keys while reducing per-scalar HDF5 overhead."""
    parent = file[group_name] if group_name else file
    # HDF5 reserves header space for future attributes on new objects. Copying
    # a template discards this padding. Use the 1.8 format for compact headers
    # without changing the output file's version bounds or other datasets.
    with FileH5(BytesIO(), "w", libver=("v108", "v108")) as scratch:
        templates = scratch.create_group("column")
        templates.attrs["length_list"] = len(values)
        scratch.copy(templates, parent, name=name)
        _write_legacy_cells(templates, parent[name], values)


def _write_legacy_cells(templates, column, values):
    """Share scalar templates across short columns in the same scratch file."""
    space = h5s.create(h5s.SCALAR)
    props = h5p.create(h5p.DATASET_CREATE)
    props.set_layout(h5d.COMPACT)
    props.set_obj_track_times(False)
    for row, value in enumerate(values):
        if value is None:
            value = b"NoneValue"
        elif isinstance(value, int) and -(2**31) <= value < 2**31:
            # The legacy loader reads int32 directly as a Python int.
            value = np.int32(value)
        data = np.asarray(value)
        dtype = data.dtype
        key = dtype.str.encode("ascii")
        if key not in templates:
            # Keep only one scalar per dtype in memory, even for long columns.
            template = h5d.create(
                templates.id, key, h5t.py_create(dtype), space, dcpl=props
            )
            template.close()
            if dtype.kind in "iu" and dtype != np.int32:
                # Force .tolist() in old readers to avoid conversion to float.
                templates[key].attrs["array_list"] = True

        target = f"list_{row}".encode("ascii")
        h5o.copy(templates.id, key, column.id, target)
        cell = h5d.open(column.id, target)
        try:
            cell.write(h5s.ALL, h5s.ALL, data)
        finally:
            cell.close()


class _TrialLimit(Exception):
    """The optional layout search has used its memory or work budget."""


def _layout_columns(data):
    """Collect independent choices and estimate the cost of repeated writes."""
    columns = []
    remaining = _MAX_TRIAL_FIELDS
    savings = 0

    def payload(value, in_list=False):
        nonlocal remaining, savings
        remaining -= 1
        if remaining < 0:
            raise _TrialLimit
        if isinstance(value, _NullableColumn):
            if len(value) <= _SHORT_ROWS:
                columns.append(value)
            return 9 * len(value)
        if isinstance(value, np.ndarray):
            # Lists use the normal recursive writer, without fixed-width reservations.
            if not in_list:
                savings += value.nbytes - _hdf5_layout.trial_bytes(value)
            # Nested Unicode arrays expand to lists of individual datasets.
            if value.dtype.kind == "U":
                remaining -= value.size
                if remaining < 0:
                    raise _TrialLimit
            return value.nbytes
        if isinstance(value, dict):
            return sum(
                len(str(name)) + payload(child, in_list)
                for name, child in value.items()
            )
        if isinstance(value, list):
            return sum(payload(v, True) for v in value)
        if isinstance(value, (bytes, str)):
            return len(value)
        return 8

    size = payload(data)
    if len(columns) > _MAX_BOUNDED_COLUMNS:
        # Account for the group, two legacy groups and their cells, and a
        # compact group with at most four vectors, even when templates repeat.
        if sum(8 + len(column) for column in columns) > remaining:
            raise _TrialLimit
    # Keep hard limits on the cost of one candidate. Exceeding the cost
    # of exhaustive enumeration alone need not prevent comparing layouts.
    if size - savings > min(_MAX_IMAGE_BYTES, _MAX_TRIAL_BYTES // 2):
        return (), False
    probes = 1 << min(len(columns), _MAX_LAYOUT_COLUMNS)
    budget = min(_MAX_IMAGE_BYTES, _MAX_TRIAL_BYTES // probes)
    return columns, bool(savings and size > budget)


def _plan_auto(stack, data, temporary):
    columns = ()
    try:
        columns, on_disk = _layout_columns(data)
        if not columns:
            return
        with ExitStack() as trial:
            scratch = trial.enter_context(
                FileH5(
                    f"templates-{id(data)}.h5",
                    "w",
                    driver="core",
                    backing_store=False,
                    libver=("v108", "v108"),
                )
            )
            _select_layout(scratch, data, columns, temporary, reserve=on_disk)
            stack.enter_context(trial.pop_all())
        return
    except OSError as exc:
        if exc.errno != ENOMEM:
            raise
    except (MemoryError, _TrialLimit):
        pass
    # Only search failures due to pressure are recoverable. Discard all
    # candidate handles before continuing with the per-column writer.
    for column in columns:
        column.candidate = None
        column.scalars = None
        column.storage = "auto"


def _layout_size(plan):
    """Compare file lengths, subtracting only layout-independent payload."""
    if isinstance(plan, dict):
        with FileH5(
            f"op-{id(plan)}.h5", "w", driver="core", backing_store=False, block_size=1
        ) as probe:
            _write_hdf5_data(probe, plan)
            probe.flush()
            return probe.id.get_filesize()

    # Preserve the native driver's allocation policy for disk reservations.
    # Reuse the first probe's settings, including h5py-specific track_times.
    name = plan.path or f"op-{id(plan)}.h5"
    if plan.access is None:
        options = (
            {} if plan.path else dict(driver="core", backing_store=False, block_size=1)
        )
        with FileH5(name, "w", **options) as probe:
            plan.access = probe.id.get_access_plist()
            plan.creation = probe.id.get_create_plist()
            plan.windows_driver = plan.path is not None and probe.driver == "windows"
            size = plan.run(probe.id, _MAX_IMAGE_BYTES, _TrialLimit)
    else:
        fid = h5f.create(os.fsencode(name), fcpl=plan.creation, fapl=plan.access)
        try:
            size = plan.run(fid, _MAX_IMAGE_BYTES, _TrialLimit)
        finally:
            fid.close()
    if plan.path is not None:
        return os.path.getsize(plan.path) - plan.reserved
    return size


def _column_key(column):
    """Share scratch templates only for identical prevalidated short cells."""
    # Python equality conflates integers with floats and both signs of zero.
    # Binary64 bytes also retain NaN payloads. Bypass custom number subclasses.
    key = []
    for value in column:
        if value is None or type(value) is int:
            key.append(value)
        elif type(value) is float:
            key.append(pack("d", value))
        else:
            return None
    return tuple(key)


def _baseline_layout(columns, choices):
    """Uncompressed short columns of the same cell types allocate alike."""
    preferences = {}
    baseline = []
    for column, pair in zip(columns, choices):
        types = tuple(map(_hdf5_layout._cell_type, column))
        if types not in preferences:
            preferences[types] = _prefer_compact(pair)
        baseline.append(preferences[types])
    return tuple(baseline)


def _select_layout(scratch, data, columns, temporary, *, reserve):
    """Prepare each short column once and minimize the whole file image."""
    key = _hdf5_layout.signature(data, _NullableColumn)
    path = temporary if reserve else None
    wide = len(columns) > _MAX_BOUNDED_COLUMNS
    tracked = get_config().track_order
    if path is not None and key is None and not (wide and tracked):
        raise _TrialLimit
    previous = _hdf5_layout.previous(key)
    if previous is not None:
        for i, (column, compact) in enumerate(zip(columns, previous)):
            if compact:
                column.candidate = scratch.create_group(str(i))
                write_op_column(column.candidate, column)
            else:
                column.storage = "legacy"
        return
    choices = []
    shared = {}
    templates = scratch.create_group("templates")
    for i, column in enumerate(columns):
        # Keep distinct decisions and copy each selected object independently.
        token = _column_key(column) if len(columns) > _MAX_LAYOUT_COLUMNS else None
        if token in shared:
            choices.append(shared[token])
            continue
        group = scratch.create_group(str(i))
        # Copy the legacy header and its cells separately, just as the
        # original writer does. A whole-group copy allocates different space.
        header = group.create_group("header")
        header.attrs["length_list"] = len(column)
        cells = group.create_group("legacy")
        _write_legacy_cells(templates, cells, column)
        compact = group.create_group("compact")
        write_op_column(compact, column)
        choices.append(((header, cells, _CELL_KEYS[: len(column)]), compact))
        if token is not None:
            shared[token] = choices[-1]

    plan = None
    if key is not None:
        plan = _hdf5_layout.prepare(
            data,
            _NullableColumn,
            _copy_candidate_id,
            variable_to_hdf5,
            path=path,
            scratch=scratch if wide else None,
        )
    elif tracked:
        # With creation-order indexes, flushing an in-memory file can
        # overstate the closed extent. Measure the native file after close.
        if wide:
            plan = _hdf5_layout.prepare(
                data,
                _NullableColumn,
                _copy_candidate_id,
                variable_to_hdf5,
                path=temporary,
                tracked=True,
                scratch=scratch,
            )
    if plan is None and not reserve and (tracked or wide):
        # Wide dictionaries that bypass prepared operations (e.g. Unicode
        # paths) may also release allocated space only when HDF5 closes.
        plan = _hdf5_layout.TrialPlan(temporary)
        plan.steps.append(lambda fid: _write_hdf5_data(FileH5(fid), data))
    if path is not None and not plan:
        # Never pass the full payload to the in-memory driver on this path.
        raise _TrialLimit
    # Lists use the recursive writer even during trials. They must see
    # exactly the same scalar templates as the final write, including mixed nesting.
    if plan is not None and plan.scalars:
        for column in columns:
            column.scalars = plan.scalars
    width = len(columns)
    remaining = _MAX_TRIAL_BYTES
    scores = {}

    def measure(layout):
        nonlocal remaining
        if layout in scores:
            return True
        # Even a failed pair probe must fit in the previous linear trial cap.
        if width > _MAX_LAYOUT_COLUMNS and len(scores) >= 3 * width + 2:
            return False
        for column, pair, index in zip(columns, choices, layout):
            column.candidate = pair[index]
        size = _layout_size(plan or data)
        if size > _MAX_IMAGE_BYTES:
            raise _TrialLimit
        if size > remaining:
            return False
        remaining -= size
        scores[layout] = (size, sum(layout), layout)
        return True

    # Start the normal enumeration in its original order. When a full
    # search looks too expensive, first secure the fallback as a baseline.
    exhaustive = width <= _MAX_LAYOUT_COLUMNS
    legacy = (0,) * width
    if exhaustive and not measure(legacy):
        raise _TrialLimit
    limited = not exhaustive or scores[legacy][0] * (1 << width) > _MAX_TRIAL_BYTES
    more = True
    if limited:
        baseline = _baseline_layout(columns, choices)
        if not measure(baseline):
            raise _TrialLimit
        # Prefix lengths cannot bound the result: HDF5 allocation is
        # order-dependent. For wide collections, try compact first while
        # there is room, then legacy. Always retain the per-column option.
        compact = (1,) * width
        if wide:
            more = measure(compact) and measure(legacy)
        else:
            more = measure(legacy) and measure(compact)
            if more:
                more = _sweep_layout(baseline, legacy, compact, scores, measure)
    if exhaustive and more:
        for layout in product((0, 1), repeat=width):
            if not measure(layout):
                if not limited:
                    # The first trial underestimated the total. A partial
                    # search is usable only if it includes the fallback.
                    baseline = _baseline_layout(columns, choices)
                    if baseline not in scores:
                        raise _TrialLimit
                break
    # A wide search measures the per-column baseline first. If nothing
    # else fits, keep that accepted layout and its prepared scalar headers.
    if len(scores) < 2 and not wide:
        raise _TrialLimit
    best = min(scores.values())[2]
    for column, pair, index in zip(columns, choices, best):
        column.candidate = pair[index]
    if len(scores) == 1 << width:
        _hdf5_layout.remember(key, best)


def _sweep_layout(baseline, legacy, compact, scores, measure):
    """Use a single sweep when a pair beats both uniform endpoints."""
    width = len(legacy)
    best = min(scores.values())[2]
    bounded = width > _MAX_LAYOUT_COLUMNS
    if bounded and scores[compact][0] >= scores[baseline][0]:
        # When compact streams alone don't beat the per-column layout,
        # two legacy headers can cross an allocation boundary even if
        # changing just one makes the file larger. Only expand a winning pair.
        pair = legacy[:2] + compact[2:]
        if not measure(pair):
            return False
        if scores[pair][0] < scores[best][0]:
            anchor = legacy[:1] + compact[1:]
            if not measure(anchor):
                return False
            for i in range(2, width):
                if not measure(anchor[:i] + (0,) + anchor[i + 1 :]):
                    return False
            return True

    for i in range(width):
        trial = best[:i] + (1 - best[i],) + best[i + 1 :]
        if not measure(trial):
            return False
        if scores[trial] < scores[best]:
            best = trial
    if bounded:
        _refine_mixed_layout(best, legacy, compact, scores, measure)
    return True


def _refine_mixed_layout(best, legacy, compact, scores, measure):
    """Try the opposite direction when the sweep favors the costlier format."""
    width = len(best)
    count = sum(best)
    if count in (0, width) or 2 * count == width:
        return
    near, far = (compact, legacy) if 2 * count > width else (legacy, compact)
    if scores[near][0] <= scores[far][0]:
        return

    # A change in HDF5 allocation can make every single flip from the
    # incumbent worse. Start at the closer uniform layout instead. Keep
    # all earlier candidates and the same byte budget. Two best-improvement
    # steps require at most 2 * width - 1 additional distinct trials.
    for _ in range(2):
        winner = near
        for i in range(width):
            trial = near[:i] + (1 - near[i],) + near[i + 1 :]
            if not measure(trial):
                return
            if scores[trial] < scores[winner]:
                winner = trial
        if winner == near:
            return
        near = winner


def _prefer_compact(pair):
    """Reproduce the per-column comparison using the prepared templates."""
    (_, cells, keys), compact = pair
    cells.attrs["length_list"] = len(keys)
    group = compact.parent
    return int(_column_size(group, "compact") < _column_size(group, "legacy"))


_CELL_KEYS = tuple(f"list_{i}".encode("ascii") for i in range(_SHORT_ROWS))


def _copy_candidate(parent, name, source):
    _copy_candidate_id(parent.id, name.encode("utf-8"), source)


def _copy_candidate_id(parent, key, source):
    if not isinstance(source, tuple):
        h5o.copy(source.id, b".", parent, key)
        return
    header, cells, keys = source
    h5o.copy(header.id, b".", parent, key)
    target = h5g.open(parent, key)
    try:
        source_id = cells.id
        for key in keys:
            h5o.copy(source_id, key, target, key)
    finally:
        target.close()


def _column_size(source, key):
    """Compare closed HDF5 images, including headers, under the same link name."""
    image = BytesIO()
    with FileH5(image, "w") as probe:
        source.copy(key, probe, name="column")
    return len(image.getvalue())


def _write_short_column(file, group_name, name, values):
    """Measure only this column, without rewriting the containing simulation."""
    with FileH5(BytesIO(), "w", libver=("v108", "v108")) as candidates:
        _write_nullable_column(candidates, "", "legacy", values)
        write_op_column(candidates.create_group("compact"), values)
        if _column_size(candidates, "compact") < _column_size(candidates, "legacy"):
            parent = file[group_name] if group_name else file
            candidates.copy("compact", parent, name=name)
            return

    # Prefer the original reader on ties. Write cells directly to keep the
    # same header allocation and independent datasets as explicit legacy mode.
    _write_nullable_column(file, group_name, name, values)


def list_to_hdf5(file, group_name, name, list_to_save):
    """
    Save a list in the hdf5 file : save it as a ndarray if possible

    Parameters
    ----------
    file: HDF5 file
        file to save the data
    group_name: str
        name of the group
    name: str
        name to extend the group or to contain the dataset
    list_to_save: list
        list to save

    """
    if isinstance(list_to_save, _NullableColumn):
        if list_to_save.candidate is not None:
            parent = file[group_name] if group_name else file
            return _copy_candidate(parent, name, list_to_save.candidate)
        if list_to_save.storage == "legacy":
            return _write_nullable_column(file, group_name, name, list_to_save)
        # Beyond HDF5's default eight inline links, a split list adds an index.
        # Avoid building a per-cell trial representation for large inputs.
        if list_to_save.storage == "auto" and len(list_to_save) <= _SHORT_ROWS:
            return _write_short_column(file, group_name, name, list_to_save)
        group = file.create_group(group_name + "/" + name, track_order=True)
        return write_op_column(group, list_to_save, stream=list_to_save.stream)

    # warnings.filterwarnings("ignore", category=np.exceptions.VisibleDeprecationWarning)

    # Convert into array
    array_list = np.array(list_to_save)
    # TODO eg np.array([[1, 2], [3, 4, 5]], dtype=object) to avoid warning

    # Check the type to split or save as an array
    if array_list.dtype.kind in ["O", "U"]:
        # Split the list into several datasets
        # Create a new group to contain every dataset
        group_name = group_name + "/" + name
        grp = file.create_group(group_name)

        # Add an attribute to load correctly
        grp.attrs["length_list"] = len(list_to_save)

        # Save every element of the list
        for i, element in enumerate(list_to_save):
            key = "list_{}".format(i)
            variable_to_hdf5(file, group_name, element, key)

    else:  # Save as an array
        if group_name == "":
            file[name] = array_list
            file[name].attrs["array_list"] = True
        else:
            grp = file[group_name]
            grp[name] = array_list
            # Add an attribute to load correctly
            grp[name].attrs["array_list"] = True


def dict_to_hdf5(file, prefix, dict_to_save):
    """Save a nested dictionary, keeping each copied scalar independent."""
    scalars = None
    if (
        type(dict_to_save.get("__class__")) is str
        and dict_to_save["__class__"] == "OPMatrix"
    ):
        scalars = next(
            (
                col.scalars
                for col in dict_to_save.values()
                if isinstance(col, _NullableColumn)
            ),
            None,
        )
    for key, value in dict_to_save.items():
        if isinstance(key, int):
            key = str(key)
        source = scalars.get(_hdf5_layout.scalar_key(key, value)) if scalars else None
        if source is not None:
            _copy_candidate_id(file.id, (prefix + "/" + key).encode(), source)
        else:
            variable_to_hdf5(file, prefix, value, key)


def variable_to_hdf5(file, prefix, variable, name):
    # Unable to save matrix of string (U=unicode) => Convert to list
    if isinstance(variable, np.ndarray) and "U" in str(variable.dtype):
        variable = variable.tolist()
    # Pyleecan object dict
    if isinstance(variable, dict):
        # Create group (Convert key in case of "/")
        group_name = prefix + "/" + name.replace("/", "\\x2F")
        file.create_group(group_name)

        # Call function to create groups and datasets recursively
        dict_to_hdf5(file, group_name, variable)

    # List
    elif isinstance(variable, list):
        # Call function to create groups and datasets recursively
        list_to_hdf5(file, prefix, name, variable)
    # Str
    elif isinstance(variable, str):
        if len(variable) == 0:
            grp = file[prefix]
            grp[name] = variable
        else:
            grp = file[prefix]
            # Create a fixed-width ASCII string according
            # to http://docs.h5py.org/en/stable/strings.html#exceptions-for-python-3
            try:
                grp[name] = np.bytes_(variable.encode("ISO-8859-2"))
            except Exception as e:
                raise Exception(
                    "Error while h5 saving variable " + name + ":\n" + str(e)
                )
    # None
    elif variable is None:
        # Create dataset
        grp = file[prefix]
        grp[name] = "NoneValue"
    else:
        # Create dataset
        grp = file[prefix]
        grp[name] = variable
