"""Numerical terrain products on a single projected raster grid."""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import heapq
import math

import numpy as np
from affine import Affine
from shapely import linestrings
from shapely.geometry import LineString
from shapely.ops import linemerge, unary_union


class TerrainProcessingError(RuntimeError):
    pass


def horn_slope(elevation: np.ndarray, valid: np.ndarray, pixel_size: float) -> np.ndarray:
    if elevation.shape != valid.shape or elevation.ndim != 2 or pixel_size <= 0:
        raise ValueError("elevation, valid mask, and pixel size are incompatible")
    slope = np.full(elevation.shape, np.nan, dtype=np.float32)
    if min(elevation.shape) < 3:
        return slope

    valid = valid & np.isfinite(elevation)
    z = elevation.astype(np.float64, copy=False)
    center_valid = valid[1:-1, 1:-1]
    neighborhood_valid = (
        valid[:-2, :-2] & valid[:-2, 1:-1] & valid[:-2, 2:]
        & valid[1:-1, :-2] & valid[1:-1, 1:-1] & valid[1:-1, 2:]
        & valid[2:, :-2] & valid[2:, 1:-1] & valid[2:, 2:]
    )
    usable = center_valid & neighborhood_valid
    dz_dx = (
        z[:-2, 2:] + 2 * z[1:-1, 2:] + z[2:, 2:]
        - z[:-2, :-2] - 2 * z[1:-1, :-2] - z[2:, :-2]
    ) / (8 * pixel_size)
    dz_dy = (
        z[2:, :-2] + 2 * z[2:, 1:-1] + z[2:, 2:]
        - z[:-2, :-2] - 2 * z[:-2, 1:-1] - z[:-2, 2:]
    ) / (8 * pixel_size)
    interior = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
    target = slope[1:-1, 1:-1]
    target[usable] = interior[usable]
    return slope


def hillshade(elevation: np.ndarray, valid: np.ndarray, pixel_size: float) -> np.ndarray:
    """Return visual illumination from a northwest light at 45 degrees altitude."""
    if elevation.shape != valid.shape or elevation.ndim != 2 or not math.isfinite(pixel_size) or pixel_size <= 0:
        raise ValueError("elevation, valid mask, and pixel size are incompatible")
    output = np.full(elevation.shape, np.nan, dtype=np.float32)
    if min(elevation.shape) < 3:
        return output
    valid = valid & np.isfinite(elevation)
    z = elevation.astype(np.float64, copy=False)
    usable = (
        valid[:-2, :-2] & valid[:-2, 1:-1] & valid[:-2, 2:]
        & valid[1:-1, :-2] & valid[1:-1, 1:-1] & valid[1:-1, 2:]
        & valid[2:, :-2] & valid[2:, 1:-1] & valid[2:, 2:]
    )
    east = (z[:-2, 2:] + 2 * z[1:-1, 2:] + z[2:, 2:]
            - z[:-2, :-2] - 2 * z[1:-1, :-2] - z[2:, :-2]) / (8 * pixel_size)
    north = -(z[2:, :-2] + 2 * z[2:, 1:-1] + z[2:, 2:]
              - z[:-2, :-2] - 2 * z[:-2, 1:-1] - z[:-2, 2:]) / (8 * pixel_size)
    azimuth = math.radians(315)
    altitude = math.radians(45)
    light = (math.sin(altitude) - math.cos(altitude) *
             (east * math.sin(azimuth) + north * math.cos(azimuth))) / np.sqrt(1 + east**2 + north**2)
    output[1:-1, 1:-1][usable] = np.clip(light[usable], 0, 1)
    return output


def priority_flood(elevation: np.ndarray, valid: np.ndarray, epsilon: float = 1e-4) -> np.ndarray:
    """Fill depressions to adjacent outlets; preserve NoData as a barrier."""
    if elevation.shape != valid.shape or elevation.ndim != 2 or epsilon <= 0:
        raise ValueError("elevation, valid mask, and epsilon are incompatible")
    height, width = elevation.shape
    valid = valid & np.isfinite(elevation)
    if not valid.any():
        raise TerrainProcessingError("No valid terrain cells are available for conditioning")
    # A barrier border lets every cell look at its eight neighbours without bounds checks.
    stride = width + 2
    padded = np.zeros((height + 2, stride), dtype=bool)
    padded[1:-1, 1:-1] = valid
    enclosed = np.ones(valid.shape, dtype=bool)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            enclosed &= padded[1 + dr:height + 1 + dr, 1 + dc:width + 1 + dc]
    outlets = np.zeros(padded.shape, dtype=bool)
    outlets[1:-1, 1:-1] = valid & ~enclosed
    levels = np.zeros(padded.shape, dtype=np.float64)
    levels[1:-1, 1:-1] = np.where(valid, elevation, 0)

    # Plain lists and bytes: indexing NumPy arrays one cell at a time is several times slower.
    closed = bytearray((~padded | outlets).astype(np.uint8).tobytes())
    level_of = levels.ravel().tolist()
    heap = [(level_of[index], index) for index in np.flatnonzero(outlets).tolist()]
    heapq.heapify(heap)
    neighbours = (-stride - 1, -stride, -stride + 1, -1, 1, stride - 1, stride, stride + 1)
    push, pop = heapq.heappush, heapq.heappop
    while heap:
        level, index = pop(heap)
        raised = level + epsilon
        for offset in neighbours:
            neighbour = index + offset
            if closed[neighbour]:
                continue
            closed[neighbour] = 1
            current = level_of[neighbour]
            if current < raised:
                level_of[neighbour] = current = raised
            push(heap, (current, neighbour))

    if not all(closed):
        raise TerrainProcessingError("Hydrological conditioning could not reach every valid terrain cell")
    filled = np.array(level_of, dtype=np.float64).reshape(padded.shape)[1:-1, 1:-1]
    filled[~valid] = np.nan
    return filled.astype(np.float32)


def d8_flow_accumulation(
    conditioned: np.ndarray,
    valid: np.ndarray,
    pixel_width: float,
    pixel_height: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return downstream flat indices and contributing cell counts, including self."""
    if conditioned.shape != valid.shape or conditioned.ndim != 2:
        raise ValueError("conditioned raster and valid mask are incompatible")
    if pixel_width <= 0 or pixel_height <= 0:
        raise ValueError("pixel dimensions must be positive")

    height, width = conditioned.shape
    valid = valid & np.isfinite(conditioned)
    best_drop = np.zeros(conditioned.shape, dtype=conditioned.dtype)
    downstream = np.full(conditioned.shape, -1, dtype=np.int64)
    index = np.arange(conditioned.size, dtype=np.int64).reshape(conditioned.shape)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if not dr and not dc:
                continue
            here = (slice(max(0, -dr), height - max(0, dr)), slice(max(0, -dc), width - max(0, dc)))
            there = (slice(max(0, dr), height - max(0, -dr)), slice(max(0, dc), width - max(0, -dc)))
            with np.errstate(invalid="ignore"):
                drop = (conditioned[here] - conditioned[there]) / math.hypot(dr * pixel_height, dc * pixel_width)
                steeper = valid[here] & valid[there] & (drop > best_drop[here])
            best_drop[here][steeper] = drop[steeper]
            downstream[here][steeper] = index[there][steeper]
    downstream = downstream.ravel()

    # Pass each cell's count on once everything upstream of it has arrived, one wave of cells at a time.
    mask = valid.ravel()
    indegree = np.bincount(downstream[downstream >= 0], minlength=conditioned.size)
    accumulation = mask.astype(np.int64)
    wave = np.flatnonzero(mask & (indegree == 0))
    processed = 0
    while wave.size:
        processed += wave.size
        targets = downstream[wave]
        flowing = targets >= 0
        targets = targets[flowing]
        np.add.at(accumulation, targets, accumulation[wave[flowing]])
        np.subtract.at(indegree, targets, 1)
        wave = np.unique(targets[indegree[targets] == 0])
    if processed != int(mask.sum()):
        raise TerrainProcessingError("D8 flow network contains a cycle")

    return downstream.reshape(conditioned.shape), accumulation.reshape(conditioned.shape)


def topographic_wetness(
    accumulation: np.ndarray,
    slope_degrees: np.ndarray,
    valid: np.ndarray,
    cell_width: float,
    minimum_slope_degrees: float = 0.1,
) -> np.ndarray:
    if accumulation.shape != slope_degrees.shape or accumulation.shape != valid.shape:
        raise ValueError("accumulation, slope, and valid mask must have the same shape")
    if cell_width <= 0 or minimum_slope_degrees <= 0 or minimum_slope_degrees >= 90:
        raise ValueError("TWI cell width or minimum slope is invalid")
    output = np.full(accumulation.shape, np.nan, dtype=np.float32)
    usable = valid & np.isfinite(slope_degrees) & (accumulation > 0)
    beta = np.radians(np.maximum(slope_degrees[usable], minimum_slope_degrees))
    specific_area = accumulation[usable].astype(np.float64) * cell_width
    output[usable] = np.log(specific_area / np.tan(beta)).astype(np.float32)
    return output


def median_mad_thresholds(values: np.ndarray) -> dict:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise TerrainProcessingError("No valid values are available for threshold calculation")
    median = float(np.median(finite))
    mad = float(np.median(np.abs(finite - median)))
    robust_sd = 1.4826 * mad
    return {
        "method": "median_mad_fixed_v2",
        "median": median,
        "mad": mad,
        "robust_sd": robust_sd,
        "scale": 1.4826,
        "thresholds": [median - robust_sd, median, median + robust_sd],
        "uniform": bool(np.all(finite == finite[0])),
    }


def twi_classes(values: np.ndarray, thresholds: list[float]) -> np.ndarray:
    if len(thresholds) != 3 or not all(math.isfinite(value) for value in thresholds):
        raise ValueError("TWI requires three finite, ordered thresholds")
    low, high, very_high = thresholds
    if not low <= high <= very_high:
        raise ValueError("TWI thresholds must be ordered")
    output = np.full(values.shape, -1, dtype=np.int8)
    valid = np.isfinite(values)
    output[valid] = np.where(
        values[valid] < low, 0,
        np.where(values[valid] < high, 1,
                 np.where(values[valid] <= very_high, 2, 3)),
    )
    return output


def slope_classes(values: np.ndarray) -> np.ndarray:
    output = np.full(values.shape, -1, dtype=np.int8)
    valid = np.isfinite(values)
    thresholds = np.degrees(np.arctan(np.array([1, 3, 8, 15, 30]) / 100))
    output[valid] = np.digitize(values[valid], thresholds[:-1], right=False) + (values[valid] > thresholds[-1])
    return output


def area_weighted_statistics(values: np.ndarray, mask: np.ndarray, row_area_m2: np.ndarray) -> dict:
    if values.shape != mask.shape or values.ndim != 2 or row_area_m2.shape != (values.shape[0],):
        raise ValueError("values, mask, and row area are incompatible")
    valid = mask & np.isfinite(values)
    if not valid.any():
        return {"count": 0, "area_km2": 0.0, "min": None, "max": None, "mean": None, "median": None}
    weights = np.broadcast_to(row_area_m2[:, None], values.shape)[valid]
    samples = values[valid].astype(np.float64)
    order = np.argsort(samples)
    sorted_values, sorted_weights = samples[order], weights[order]
    median_index = np.searchsorted(np.cumsum(sorted_weights), sorted_weights.sum() / 2, side="left")
    return {
        "count": int(valid.sum()),
        "area_km2": float(weights.sum() / 1e6),
        "min": float(samples.min()),
        "max": float(samples.max()),
        "mean": float(np.average(samples, weights=weights)),
        "median": float(sorted_values[min(median_index, len(sorted_values) - 1)]),
    }


def area_weighted_histogram(
    values: np.ndarray,
    mask: np.ndarray,
    row_area_m2: np.ndarray,
    bins: int = 20,
) -> list[dict]:
    if values.shape != mask.shape or values.ndim != 2 or row_area_m2.shape != (values.shape[0],) or bins < 1:
        raise ValueError("values, mask, row area, and bin count are incompatible")
    valid = mask & np.isfinite(values)
    if not valid.any():
        return []
    samples = values[valid].astype(np.float64)
    weights = np.broadcast_to(row_area_m2[:, None], values.shape)[valid]
    minimum, maximum = float(samples.min()), float(samples.max())
    if minimum == maximum:
        edges = np.linspace(minimum - 0.5, maximum + 0.5, bins + 1)
    else:
        edges = np.linspace(minimum, maximum, bins + 1)
    areas, _ = np.histogram(samples, bins=edges, weights=weights)
    return [
        {
            "start": float(edges[index]),
            "end": float(edges[index + 1]),
            "center": float((edges[index] + edges[index + 1]) / 2),
            "area_km2": float(areas[index] / 1e6),
        }
        for index in range(bins)
    ]


def class_area_statistics(classes: np.ndarray, mask: np.ndarray, row_area_m2: np.ndarray, labels: list[str]) -> list[dict]:
    if classes.shape != mask.shape or row_area_m2.shape != (classes.shape[0],):
        raise ValueError("classes, mask, and row area are incompatible")
    area = np.broadcast_to(row_area_m2[:, None], classes.shape)
    total = float(area[mask & (classes >= 0)].sum())
    output = []
    for code, label in enumerate(labels):
        selected = mask & (classes == code)
        class_area = float(area[selected].sum())
        output.append({
            "class": label,
            "area_km2": class_area / 1e6,
            "percentage": class_area / total * 100 if total else 0.0,
        })
    return output


def contour_lines(
    elevation: np.ndarray,
    valid: np.ndarray,
    transform: Affine,
    interval: float,
    max_levels: int = 5000,
    level_range: tuple[float, float] | None = None,
) -> list[tuple[float, LineString]]:
    if elevation.shape != valid.shape or elevation.ndim != 2 or not math.isfinite(interval) or interval <= 0:
        raise ValueError("contour input or interval is invalid")
    valid_values = elevation[valid & np.isfinite(elevation)]
    if valid_values.size == 0:
        return []
    if level_range is None:
        minimum, maximum = float(valid_values.min()), float(valid_values.max())
    else:
        minimum, maximum = level_range
        if not math.isfinite(minimum) or not math.isfinite(maximum) or minimum > maximum:
            raise ValueError("contour level range is invalid")
    decimal_interval = Decimal(str(interval))
    first = int((Decimal(str(minimum)) / decimal_interval).to_integral_value(rounding=ROUND_CEILING))
    last = int((Decimal(str(maximum)) / decimal_interval).to_integral_value(rounding=ROUND_FLOOR))
    if last - first + 1 > max_levels:
        raise TerrainProcessingError("Contour interval would create too many lines; increase the interval")
    levels = np.array([float(index * decimal_interval) for index in range(first, last + 1)])

    # Corner values of every 2 x 2 pixel square, clockwise from the top left; squares touching NoData are left out.
    corner_offsets = ((0, 0), (0, 1), (1, 1), (1, 0))
    height, width = elevation.shape
    usable = valid & np.isfinite(elevation)
    corners = [elevation[dr:height - 1 + dr, dc:width - 1 + dc] for dr, dc in corner_offsets]
    complete = np.logical_and.reduce([usable[dr:height - 1 + dr, dc:width - 1 + dc] for dr, dc in corner_offsets])
    rows, cols = np.nonzero(complete & (np.minimum.reduce(corners) < np.maximum.reduce(corners)))
    values = np.stack([corner[rows, cols].astype(np.float64) for corner in corners], axis=1)
    # One entry per (square, level it crosses), square by square.
    first_level = np.searchsorted(levels, values.min(axis=1), side="right")
    crossings = np.searchsorted(levels, values.max(axis=1), side="right") - first_level
    square = np.repeat(np.arange(len(rows)), crossings)
    level_index = np.arange(len(square)) - np.repeat(np.cumsum(crossings) - crossings, crossings) + first_level[square]

    segments_by_level: dict[float, np.ndarray] = {}
    codes, first_seen = np.unique(level_index, return_index=True)
    order = np.argsort(level_index, kind="stable")
    groups = dict(zip(codes.tolist(), np.split(order, np.cumsum(np.bincount(level_index)[codes])[:-1]))) if len(codes) else {}
    for code in codes[np.argsort(first_seen)].tolist():
        level, members = float(levels[code]), square[groups[code]]
        points, crossed = [], []
        for start, end in ((0, 1), (1, 2), (2, 3), (3, 0)):
            a, b = values[members, start], values[members, end]
            crossed.append(((a < level) & (level <= b)) | ((b < level) & (level <= a)))
            fraction = np.divide(level - a, b - a, out=np.zeros_like(a), where=crossed[-1])
            (r0, c0), (r1, c1) = corner_offsets[start], corner_offsets[end]
            x = (cols[members] + c0) + (c1 - c0) * fraction + 0.5
            y = (rows[members] + r0) + (r1 - r0) * fraction + 0.5
            points.append(np.stack([x * transform.a + y * transform.b + transform.c,
                                    x * transform.d + y * transform.e + transform.f], axis=1))
        # A level crosses two edges of a square (one segment) or all four (two segments), so the crossings
        # taken in edge order pair up into segments.
        ends = np.stack(points, axis=1)[np.stack(crossed, axis=1)].reshape(-1, 2, 2)
        segments_by_level[level] = linestrings(ends)
    contours = []
    for level, segments in segments_by_level.items():
        merged = linemerge(unary_union(segments))
        if merged.geom_type == "LineString":
            contours.append((level, merged))
        else:
            contours.extend((level, geometry) for geometry in merged.geoms if geometry.geom_type == "LineString")
    return contours
