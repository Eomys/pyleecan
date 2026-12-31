"""Reusable operations for measuring HDF5 layouts, never for the final data."""

import os
from threading import local

import numpy as np
from h5py import File, get_config, string_dtype, h5d, h5f, h5g, h5o, h5p, h5s, h5t


# Keep just the last structural key and bit mask on each writer thread.
# No user arrays, HDF5 handles, or serialized file images survive a save.
_last = local()
SHORT_ROWS = 8
_ARRAY_CHARGE = 4096


def trial_bytes(value):
    """Charge a fixed allowance for each dataset reserved on disk."""
    if (
        type(value) is np.ndarray
        and value.nbytes >= 64 * 1024
        and value.dtype.kind in "biuf"
        and not value.dtype.metadata
    ):
        # The trial never materializes this buffer. Budget for the dataset
        # metadata, then check its actual contribution after close.
        return _ARRAY_CHARGE
    return value.nbytes


def sparse_hint(fid):
    """Let Windows skip zeroing gaps in a newly truncated trial file."""
    if os.name != "nt":
        return
    try:
        import ctypes
        import msvcrt

        # Optional FSCTL_SET_SPARSE on the Windows driver's descriptor.
        # Ownership stays with HDF5. Unsupported filesystems can ignore it.
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fid.get_vfd_handle()))
        returned = ctypes.c_ulong()
        ctypes.windll.kernel32.DeviceIoControl(
            handle, 0x900C4, None, 0, None, 0, ctypes.byref(returned), None
        )
    except (ImportError, OSError, NotImplementedError, ValueError):
        pass


def _cell_type(value):
    if value is None:
        return "missing"
    if isinstance(value, float):
        return "float64"
    if -(2**31) <= value < 2**31:
        return "int32"
    return "int64" if value < 2**63 else "uint64"


def _signature(value, column_type, budget):
    """Key only layouts whose allocation depends on structure, not content."""
    budget[0] -= 1
    if budget[0] < 0:
        return None
    if isinstance(value, column_type):
        # The size of a compressed stream depends on the actual numbers.
        if len(value) > SHORT_ROWS:
            return None
        return ("column", tuple(map(_cell_type, value)))
    if type(value) is dict:
        items = []
        for name, child in value.items():
            if (
                type(name) is not str
                or not name
                or not name.isascii()
                or len(name) > 128
                or "/" in name
            ):
                return None
            shape = _signature(child, column_type, budget)
            if shape is None:
                return None
            items.append((name, shape))
        return ("dict", tuple(items))
    if type(value) is list:
        if len(value) > budget[0]:
            return None
        items = tuple(_signature(item, column_type, budget) for item in value)
        if None in items:
            return None
        return ("list", items)
    if value is None:
        return ("none",)
    if type(value) is str:
        return ("str", len(value))
    if type(value) in (int, float, bool):
        return ("scalar", np.asarray(value).dtype.str)
    if type(value) is np.ndarray or isinstance(value, np.generic):
        if value.dtype.kind in "biuf" and not value.dtype.metadata:
            return ("array", value.dtype.str, value.shape)
    return None


def signature(data, column_type):
    if get_config().track_order:
        return None
    return _signature(data, column_type, [1024])


def previous(key):
    if key is not None and key == getattr(_last, "key", None):
        return _last.mask


def remember(key, mask):
    if key is not None:
        _last.key, _last.mask = key, mask


def scalar_key(name, value):
    """Only for nested OPMatrix dictionaries with prevalidated ASCII keys."""
    if value is None:
        return "missing"
    if name == "__class__":
        return "class"
    if name == "is_output_power" and type(value) is bool:
        return "true" if value else "false"
    return None


class TrialPlan:
    """Operations shared across one search, without retaining an open file."""

    def __init__(self, path):
        self.path = path
        self.steps = []
        self.reserved = 0
        self.creation = self.access = None
        self.windows_driver = False
        self.scalars = {}

    def run(self, fid, limit, error):
        if self.windows_driver:
            sparse_hint(fid)
        for i, op in enumerate(self.steps, 1):
            op(fid)
            if i % 32 == 0 and fid.get_filesize() - self.reserved > limit:
                raise error
        if self.path is None:
            h5f.flush(fid)
            return fid.get_filesize()


def prepare(
    data,
    column_type,
    copy_column,
    write_variable,
    *,
    path=None,
    tracked=False,
    scratch=None
):
    """Prepare types, spaces and names once. Always use the real dimensions."""
    if tracked and _signature(data, column_type, [1024]) is None:
        return None
    plan = TrialPlan(path)
    matrix = isinstance(data.get("__class__"), str) and data["__class__"] == "OPMatrix"
    props = h5p.create(h5p.DATASET_CREATE)
    props.set_obj_track_times(False)
    if tracked:
        props.set_attr_creation_order(h5p.CRT_ORDER_TRACKED | h5p.CRT_ORDER_INDEXED)
    scalar = props.copy()
    scalar.set_alloc_time(h5d.ALLOC_TIME_EARLY)
    scalar.set_fill_time(h5d.FILL_TIME_NEVER)

    def vector(name, value, variable_string, named):
        if variable_string:
            array = np.asarray(value, dtype=string_dtype())
        else:
            array = np.asarray(value)
            if array.dtype.kind not in "biufS" or array.dtype.metadata:
                return False

        # Tracked files can share the same reservation for contiguous
        # unfiltered storage. Other arrays still use the recursive writer.
        bulk = path is not None and trial_bytes(array) < array.nbytes
        if tracked and array.ndim and not bulk:
            return False
        dtype = h5t.py_create(array.dtype, logical=True)
        space = h5s.create_simple(array.shape)
        # Allocate unfiltered storage without writing placeholder data.
        # Keep the exact dimensions, creation order and late linking.
        reserve = not tracked and array.ndim == 0 and not variable_string
        if bulk:
            plan.reserved += array.nbytes - array.itemsize
            reserve = True
        elif not array.flags.c_contiguous:
            return False

        def write(fid):
            # Group.__setitem__ writes an anonymous dataset, then links it.
            # Linking before allocation can change the space used by later
            # objects. Only top-level OPMatrix missing markers are named first.
            dataset = h5d.create(
                fid,
                name if named else None,
                dtype,
                space,
                dcpl=scalar if reserve else props,
            )
            try:
                if array.size and not reserve:
                    dataset.write(h5s.ALL, h5s.ALL, array)
                if not named:
                    h5o.link(dataset, fid, name)
            finally:
                dataset.close()

        plan.steps.append(write)
        return True

    group_props = None

    def tracked_group(fid, key):
        # Sample the actual h5py creation properties once per search.
        nonlocal group_props
        if group_props is None:
            group_props = File(fid).create_group(key).id.get_create_plist()
        else:
            h5g.create(fid, key, gcpl=group_props).close()

    def collect(items, parent=""):
        reuse = (
            scratch is not None
            and parent
            and type(items.get("__class__")) is str
            and items["__class__"] == "OPMatrix"
            and any(isinstance(v, column_type) for v in items.values())
        )
        for name, value in items.items():
            full = parent + "/" + name
            key = full.encode()
            token = scalar_key(name, value) if reuse else None
            if isinstance(value, column_type):
                plan.steps.append(
                    lambda fid, k=key, v=value: copy_column(fid, k, v.candidate)
                )
            elif token is not None:
                # Match the recursive writer's scalar types. Copying a dataset
                # drops unused header padding but preserves independent values.
                if token not in plan.scalars:
                    if value is None:
                        value = "NoneValue"  # variable-length UTF-8
                    elif token == "class":
                        value = np.bytes_(value.encode("ISO-8859-2"))
                    scratch[token] = value
                    plan.scalars[token] = scratch[token]
                plan.steps.append(
                    lambda fid, k=key, src=plan.scalars[token]: copy_column(fid, k, src)
                )
            elif type(value) is dict:
                if tracked:
                    plan.steps.append(lambda fid, k=key: tracked_group(fid, k))
                else:
                    plan.steps.append(lambda fid, k=key: h5g.create(fid, k).close())
                if not collect(value, full):
                    return False
            elif isinstance(value, list):
                # Preserve the normal list indexing and attributes.
                plan.steps.append(
                    lambda fid, p=parent, n=name, v=value: write_variable(
                        File(fid), p, v, n
                    )
                )
            else:
                variable_string = bool(parent) and (
                    value is None or isinstance(value, str) and not value
                )
                named = not tracked and matrix and not parent and value is None
                if value is None:
                    value = "NoneValue" if parent else b"NoneValue"
                elif isinstance(value, str) and not variable_string:
                    value = np.bytes_(value.encode("ISO-8859-2"))
                if not vector(key, value, variable_string, named):
                    return False
        return True

    if collect(data):
        return plan
