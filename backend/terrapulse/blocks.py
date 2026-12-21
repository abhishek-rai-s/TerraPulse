"""Group neighbouring 1 km cells into square blocks so one Earth Engine request serves many cells.

Cells stay the cache unit. Most of a small request is waiting for the service, so a block of 100 cells
takes about as long to fetch as a few single cells."""
from __future__ import annotations

import contextvars
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import replace

from .grid import build_cell_grid

DEFAULT_BLOCK_CELLS = 10
DEFAULT_PARALLEL_REQUESTS = 8
# Errors a smaller request can avoid; anything else (no network, no access) fails straight away.
_SIZE_ERRORS = ("memory", "too large", "too many pixels", "must be less than", "timed out")


def block_settings(S) -> tuple[int, int]:
    processing = getattr(S, "processing", None)
    return (max(1, int(getattr(processing, "download_block_cells", DEFAULT_BLOCK_CELLS))),
            max(1, int(getattr(processing, "parallel_downloads", DEFAULT_PARALLEL_REQUESTS))))


def group_cells(cells, size: int) -> list[list]:
    """Split [(ix, iy, ...)] into lists of cells that share a size x size block of the national grid."""
    groups: dict[tuple[int, int], list] = {}
    for cell in cells:
        groups.setdefault((cell[1] // size, cell[0] // size), []).append(cell)
    return [groups[key] for key in sorted(groups)]


def block_grid(S, cells):
    """The smallest pixel grid covering these cells (aligned with, and as fine as, the cell grids)."""
    xs, ys = [cell[0] for cell in cells], [cell[1] for cell in cells]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    top_left = build_cell_grid(S, x0, y1)
    if x0 == x1 and y0 == y1:
        return top_left
    bounds = [top_left.bounds_lonlat] + [build_cell_grid(S, x, y).bounds_lonlat for x, y in ((x1, y1), (x0, y0), (x1, y0))]
    return replace(top_left, width=top_left.width * (x1 - x0 + 1), height=top_left.height * (y1 - y0 + 1),
                   bounds_lonlat=(min(b[0] for b in bounds), min(b[1] for b in bounds),
                                  max(b[2] for b in bounds), max(b[3] for b in bounds)))


def cell_slices(cells, cell, pixels: int) -> tuple[slice, slice]:
    """Where one cell's pixels sit in the raster of block_grid(cells)."""
    col = (cell[0] - min(item[0] for item in cells)) * pixels
    row = (max(item[1] for item in cells) - cell[1]) * pixels
    return slice(row, row + pixels), slice(col, col + pixels)


def fetch_splitting(cells, fetch):
    """Yield (cells, fetch(cells)), halving the block whenever the service says the request is too big."""
    try:
        result = fetch(cells)
    except Exception as exc:
        if len(cells) == 1 or not any(text in str(exc).lower() for text in _SIZE_ERRORS):
            raise
        axis = 0 if len({cell[0] for cell in cells}) >= len({cell[1] for cell in cells}) else 1
        ordered = sorted(cells, key=lambda cell: (cell[axis], cell[1 - axis]))
        middle = len(ordered) // 2
        yield from fetch_splitting(ordered[:middle], fetch)
        yield from fetch_splitting(ordered[middle:], fetch)
        return
    yield cells, result


def run_parallel(jobs, work, workers: int, on_start=lambda job: None, on_done=lambda job, result: None):
    """Run work(job) on a few threads. Callbacks run on the calling thread; if one raises (cancellation),
    or a job fails, nothing new starts and the error is raised once the running jobs have ended."""
    queue = iter(jobs)
    running = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        def start_next():
            job = next(queue, None)
            if job is None:
                return False
            on_start(job)
            # Copy the context so download timings and Earth Engine profiles still reach the run log.
            running[pool.submit(contextvars.copy_context().run, work, job)] = job
            return True
        while len(running) < workers and start_next():
            pass
        while running:
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            finished = [(running.pop(future), future) for future in done]
            failure = None
            for job, future in finished:
                if future.exception() is None:
                    on_done(job, future.result())
                else:
                    failure = failure or future.exception()
            if failure is not None:
                raise failure
            while len(running) < workers and start_next():
                pass
