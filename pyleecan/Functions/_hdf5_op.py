"""Versioned HDF5 representation for OPMatrix columns containing None."""

import numpy as np
from h5py import Dataset, filters


OP_COLUMN_VERSION = "pyleecan_op_column_version"
# Index 0 denotes None. The other tags index separate, ordered numeric streams.
_TYPES = ("missing", "float64", "int64", "uint64")


def write_op_column(group, values, *, stream=None):
    """Store row types and only the present values, without numeric promotion."""
    group.attrs[OP_COLUMN_VERSION] = 1
    group.attrs["length"] = len(values)
    if stream is not None:
        # Only for prevalidated Python numbers and None. NaN is present.
        tags = np.not_equal(np.asarray(values, dtype=object), None).view(np.uint8)
        count = np.count_nonzero(tags)
        tags *= _TYPES.index(stream)
        _write_vector(group, "types", tags)
        if count:
            # Avoid a second full object array and boolean-indexing copy.
            data = np.fromiter((v for v in values if v is not None), stream, count)
            _write_vector(group, stream, data)
        return
    tags = np.zeros(len(values), dtype=np.uint8)
    streams = {name: [] for name in _TYPES[1:]}
    for row, value in enumerate(values):
        if value is None:
            continue
        if isinstance(value, float):
            tag = 1
        else:
            tag = 2 if value < 2**63 else 3
        tags[row] = tag
        streams[_TYPES[tag]].append(value)

    _write_vector(group, "types", tags)
    for name, stream in streams.items():
        if stream:
            _write_vector(group, name, np.asarray(stream, dtype=name))


def _write_vector(group, name, data):
    # Chunk indexes cost more than compression saves on small datasets.
    if data.nbytes >= 4096 and "gzip" in filters.encode:
        group.create_dataset(
            name, data=data, compression="gzip", compression_opts=1, shuffle=True
        )
    else:
        group[name] = data


def _read_vector(group, name, dtype, count):
    dataset = group.get(name)
    if (
        not isinstance(dataset, Dataset)
        or dataset.shape != (count,)
        or dataset.dtype.newbyteorder("=") != np.dtype(dtype)
    ):
        raise ValueError(f"Invalid OPMatrix {group.name}/{name} shape or dtype.")
    return dataset[()]


def read_op_column(group):
    """Decode a compact column, rejecting unknown versions or inconsistent rows."""
    version = group.attrs[OP_COLUMN_VERSION]
    if not isinstance(version, np.integer) or version != 1:
        raise ValueError(f"Unsupported OPMatrix column version at {group.name}.")
    length = group.attrs.get("length")
    if not isinstance(length, np.integer) or length < 1 or "length_list" in group.attrs:
        raise ValueError(f"Invalid OPMatrix column length at {group.name}.")
    tags = _read_vector(group, "types", np.uint8, int(length))
    counts = np.bincount(tags, minlength=len(_TYPES))
    if len(counts) != len(_TYPES) or not counts[0]:
        raise ValueError(f"Invalid OPMatrix row types at {group.name}.")
    expected = {"types"} | {name for i, name in enumerate(_TYPES[1:], 1) if counts[i]}
    if set(group) != expected:
        raise ValueError(f"Inconsistent OPMatrix value streams at {group.name}.")

    result = np.full(len(tags), None, dtype=object)
    for tag, name in enumerate(_TYPES[1:], 1):
        if counts[tag]:
            result[tags == tag] = _read_vector(group, name, name, counts[tag])
    return result.tolist()
