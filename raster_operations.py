"""
Raster operations shared by the QGIS plugin (local TIFFs) and remote_tasks.py (remote TIFFs, in Slurm jobs). Remote TIFFs' copies, mosaics and display
are the RemoteRaster plugin's.
"""

# IMPORTS #
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window, from_bounds
import concurrent.futures
import math
import numpy as np
import os
import rasterio
import rasterio.features
import threading
import time

MAX_LOCAL_WORKERS = 8 # threads for a scan on the user's computer, so QGIS keeps some CPUs

def _report(progress, done, total, message):
    """Reports progress to the progress callback."""

    if progress is not None:
        progress(done, total, message)

def _available_cpus():
    """The CPUs this process may use: in a Slurm job, the ones it was given (its CPU affinity), not the whole node's."""

    try:
        return len(os.sched_getaffinity(0))
    except AttributeError: # macOS and Windows
        return min(os.cpu_count() or 1, MAX_LOCAL_WORKERS)

def _scan_blocks(path, resolution, extent_left, extent_top, num_patch_rows, num_patch_cols, patch_size_pixels, memory_bytes, bytes_per_pixel,
                 scan_block, progress, message):
    """
    Runs scan_block(vrt, window, patch_row_count, patch_col_count) on blocks of patches of one TIFF, aligned to the patch grid with a WarpedVRT
    (which pads outside the TIFF without writing anything), in parallel threads: GDAL reads, decompresses and warps outside Python's lock, so the
    blocks go at once on several CPUs. Each thread opens the TIFF once (GDAL datasets can't be shared between threads). The blocks being read at
    once use about memory_bytes in all (bytes_per_pixel each pixel): each thread's block is at most its share, however wide the raster, as a block
    is as many whole patch rows as fit, or part of one row (a full-width row of patches times 32 threads ran out of memory). Yields
    (patch_row_idx, patch_col_idx, patch_row_count, patch_col_count, scan_block's result) as they finish, not in order.
    """

    out_width = num_patch_cols * patch_size_pixels # width of the output grid in pixels
    out_height = num_patch_rows * patch_size_pixels # height of the output grid in pixels
    aligned_transform = from_origin(extent_left, extent_top, resolution, resolution) # transform to align the grid origin
    workers = _available_cpus()
    patches_per_block = max(1, memory_bytes // workers // (patch_size_pixels * patch_size_pixels * bytes_per_pixel))
    block_cols = min(num_patch_cols, patches_per_block) # as wide as possible: a TIFF stored in rows is read once per block across it
    block_rows = min(num_patch_rows, max(1, patches_per_block // block_cols))
    blocks = [(row, col, min(block_rows, num_patch_rows - row), min(block_cols, num_patch_cols - col))
              for row in range(0, num_patch_rows, block_rows) for col in range(0, num_patch_cols, block_cols)]
    local = threading.local()
    opened = []
    opened_lock = threading.Lock()

    def scan(block):
        patch_row_idx, patch_col_idx, patch_row_count, patch_col_count = block

        if not hasattr(local, 'vrt'):
            src = rasterio.open(path)
            local.vrt = WarpedVRT(src, crs=src.crs, transform=aligned_transform, width=out_width, height=out_height, resampling=Resampling.nearest)

            with opened_lock:
                opened.append((local.vrt, src))

        window = Window(col_off=patch_col_idx * patch_size_pixels, row_off=patch_row_idx * patch_size_pixels,
                        width=patch_col_count * patch_size_pixels, height=patch_row_count * patch_size_pixels)

        return (*block, scan_block(local.vrt, window, patch_row_count, patch_col_count))

    done, total = 0, num_patch_rows * num_patch_cols # in patches
    _report(progress, done, total, message)

    try:
        with concurrent.futures.ThreadPoolExecutor(min(workers, len(blocks))) as executor:
            for future in concurrent.futures.as_completed([executor.submit(scan, block) for block in blocks]):
                patch_row_idx, patch_col_idx, patch_row_count, patch_col_count, result = future.result()
                done += patch_row_count * patch_col_count
                _report(progress, done, total, message)

                yield patch_row_idx, patch_col_idx, patch_row_count, patch_col_count, result
    finally:
        for vrt, src in opened:
            vrt.close()
            src.close()

def _overview_factors(width, height):
    """Returns overview levels (2, 4, 8, ...) down to ~256 pixels across."""

    factors = []

    while max(width, height) // (2 ** (len(factors) + 1)) >= 256: # while the largest dimension is at least 256 pixels across
        factors.append(2 ** (len(factors) + 1))

    return factors

def compute_statistics(tiffs, progress=None):
    """Computes statistics for a list of TIFFs. tiffs: list of {'path', 'modality', 'selected_bands'}. Returns {modality: {means, stds, mins, maxs}}."""

    modality_statistics = {}

    for i, tiff in enumerate(tiffs):
        modality = tiff['modality']
        selected_bands = tiff['selected_bands']
        _report(progress, i, len(tiffs), f'Calculating statistics for {tiff["path"].rsplit("/", 1)[-1]}')

        if modality not in modality_statistics:
            modality_statistics[modality] = {'sum': np.zeros(len(selected_bands), dtype=np.float64),
                                             'sum_of_squares': np.zeros(len(selected_bands), dtype=np.float64),
                                             'count': np.zeros(len(selected_bands), dtype=np.int64),
                                             'min': np.full(len(selected_bands), np.inf, dtype=np.float64),
                                             'max': np.full(len(selected_bands), -np.inf, dtype=np.float64)}

        with rasterio.open(tiff['path']) as src:
            for _, window in src.block_windows(1):
                block_data = src.read(selected_bands, window=window, masked=True)

                for band_idx, band_data in enumerate(block_data):
                    valid_pixels = band_data.compressed().astype(np.float64)

                    if valid_pixels.size > 0:
                        modality_statistics[modality]['sum'][band_idx] += valid_pixels.sum()
                        modality_statistics[modality]['sum_of_squares'][band_idx] += (valid_pixels ** 2).sum()
                        modality_statistics[modality]['count'][band_idx] += valid_pixels.size
                        modality_statistics[modality]['min'][band_idx] = min(modality_statistics[modality]['min'][band_idx], valid_pixels.min())
                        modality_statistics[modality]['max'][band_idx] = max(modality_statistics[modality]['max'][band_idx], valid_pixels.max())

    _report(progress, len(tiffs), len(tiffs), 'Statistics calculated')
    statistics = {}

    for modality, modality_stats in modality_statistics.items():
        count = modality_stats['count']
        means = modality_stats['sum'] / count
        stds = np.sqrt(modality_stats['sum_of_squares'] / count - means ** 2)
        statistics[modality] = {'means': means.tolist(), 'stds': stds.tolist(), 'mins': modality_stats['min'].tolist(), 'maxs': modality_stats['max'].tolist()}

    return statistics

def patchify(tiffs, patch_size, dk=None, progress=None):
    """
    Lays a patch grid over one site and finds the patches worth keeping.
    tiffs: list of {'path', 'resolution'}; dk: optional {'path', 'resolution', 'band'} for domain knowledge ranking.
    Returns {extent_left, extent_top, rows, cols, keep: [[row, col], ...], rank_indices: [...] | None, scan_seconds: {TIFF name: seconds}} with
    rank_indices aligned to keep. Each TIFF is scanned in parallel threads, one per available CPU (see _scan_blocks).
    """

    # Calculate the extent of the site
    extent_left = extent_bottom = math.inf
    extent_right = extent_top = -math.inf

    for tiff in tiffs:
        with rasterio.open(tiff['path']) as src:
            extent_left = min(extent_left, src.bounds.left)
            extent_bottom = min(extent_bottom, src.bounds.bottom)
            extent_right = max(extent_right, src.bounds.right)
            extent_top = max(extent_top, src.bounds.top)

    num_patch_cols = math.ceil((extent_right - extent_left) / patch_size) # number of patches in the x-direction
    num_patch_rows = math.ceil((extent_top - extent_bottom) / patch_size) # number of patches in the y-direction

    # No-data filtering
    keep_patch_grid = np.zeros((num_patch_rows, num_patch_cols), dtype=bool) # boolean grid tracking which patches have >= 50% valid pixels in at least one modality
    scan_seconds = {} # {TIFF name: seconds its scan took}, for the log

    for tiff in tiffs:
        patch_size_pixels = int(round(patch_size / tiff['resolution'])) # patch size in pixels for this resolution
        name = tiff['path'].rsplit('/', 1)[-1]
        started = time.perf_counter()

        def valid_fraction(vrt, window, patch_row_count, patch_col_count, patch_size_pixels=patch_size_pixels):
            pixel_mask = vrt.dataset_mask(window=window) > 0 # 2D mask (255=valid, 0=nodata) across all bands
            return pixel_mask.reshape(patch_row_count, patch_size_pixels, patch_col_count, patch_size_pixels).mean(axis=(1, 3)) # (patch_row_count, patch_col_count)

        # ~256 MB of mask (1 byte per pixel) at once, shared by the threads
        for row, col, rows, cols, patch_mask in _scan_blocks(tiff['path'], tiff['resolution'], extent_left, extent_top, num_patch_rows, num_patch_cols,
                                                                        patch_size_pixels, 256_000_000, 1, valid_fraction, progress, f'Scanning valid patches in {name}'):
            keep_patch_grid[row : row + rows, col : col + cols] |= (patch_mask >= 0.5)

        scan_seconds[name] = round(time.perf_counter() - started, 1)

    valid_rows, valid_cols = np.nonzero(keep_patch_grid)
    rank_indices = None

    # Domain knowledge ranking
    if dk is not None:
        patch_size_pixels = int(round(patch_size / dk['resolution']))
        rank_grid = np.full((num_patch_rows, num_patch_cols), -1.0, dtype=np.float64)

        def peak_to_peak(vrt, window, patch_row_count, patch_col_count):
            data = vrt.read(dk['band'], window=window, masked=True)
            reshaped = data.reshape(patch_row_count, patch_size_pixels, patch_col_count, patch_size_pixels)
            # Compute (max - min) across the pixel axes (1, 3) for every patch simultaneously
            return np.ma.filled(reshaped.max(axis=(1, 3)) - reshaped.min(axis=(1, 3)), -1.0) # (patch_row_count, patch_col_count)

        # ~64 MB of float32 (4 bytes per pixel) at once, shared by the threads
        for row, col, rows, cols, ranks in _scan_blocks(dk['path'], dk['resolution'], extent_left, extent_top, num_patch_rows, num_patch_cols,
                                                                   patch_size_pixels, 64_000_000, 4, peak_to_peak, progress, 'Ranking patches with domain knowledge'):
            rank_grid[row : row + rows, col : col + cols] = ranks

        rank_indices = rank_grid[valid_rows, valid_cols].tolist()

    return {'extent_left': extent_left,
            'extent_top': extent_top,
            'rows': num_patch_rows,
            'cols': num_patch_cols,
            'keep': np.stack([valid_rows, valid_cols], axis=1).tolist(),
            'rank_indices': rank_indices,
            'scan_seconds': scan_seconds}

def crop_to_roi(src_path, polygon, dst_path, progress=None):
    """
    Writes a tiled copy of src_path cropped to polygon (GeoJSON geometry in the raster CRS), with overviews for fast display. Pixels outside the polygon
    are set to the no data value; a raster without one (e.g. a RemoteRaster mosaic, which marks no data with a mask) gets an internal mask instead,
    of its own mask inside the polygon.
    """

    os.makedirs(os.path.dirname(dst_path), exist_ok=True)

    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), rasterio.open(src_path) as src: # a mask is written inside the TIFF, not beside it
        minx, miny, maxx, maxy = rasterio.features.bounds(polygon)
        out_window = from_bounds(minx, miny, maxx, maxy, src.transform)
        out_window = out_window.intersection(Window(0, 0, src.width, src.height))
        out_window = out_window.round_offsets().round_lengths()
        out_transform = src.window_transform(out_window)
        profile = src.profile.copy()
        profile.update({
            'driver': 'GTiff',
            'height': int(out_window.height),
            'width': int(out_window.width),
            'transform': out_transform,
            'tiled': True,
            'blockxsize': 512,
            'blockysize': 512
        })
        profile.setdefault('compress', 'deflate') # e.g. a mosaic VRT, which has no compression of its own

        with rasterio.open(dst_path, 'w', **profile) as dst:
            windows = [dst_window for _, dst_window in dst.block_windows(1)]

            for i, dst_window in enumerate(windows):
                src_window = Window(
                    col_off=dst_window.col_off + out_window.col_off,
                    row_off=dst_window.row_off + out_window.row_off,
                    width=dst_window.width,
                    height=dst_window.height
                )
                data = src.read(window=src_window)
                outside = rasterio.features.geometry_mask(
                    [polygon],
                    out_shape=(int(dst_window.height), int(dst_window.width)),
                    transform=src.window_transform(src_window),
                    invert=False
                )

                if src.nodata is None:
                    dst.write(data, window=dst_window)
                    dst.write_mask(np.where(outside, 0, src.dataset_mask(window=src_window)).astype('uint8'), window=dst_window)
                else:
                    for band in range(src.count):
                        data[band][outside] = src.nodata

                    dst.write(data, window=dst_window)
                _report(progress, i + 1, len(windows), f'Cropping {src_path.rsplit("/", 1)[-1]} to the ROI')

            _report(progress, 0, 0, f'Building overviews for {dst_path.rsplit("/", 1)[-1]}')
            dst.build_overviews(_overview_factors(dst.width, dst.height), Resampling.average)

    return dst_path

def set_nodata(path, value, progress=None):
    """Sets a local TIFF's no data value (a remote TIFF's is set in RemoteRaster)."""

    with rasterio.open(path, 'r+') as src:
        src.nodata = value

def first_pixel(path):
    """Value of the top-left pixel of band 1, used as the recommended no data value."""

    with rasterio.open(path) as src:
        return src.read(1, window=Window(0, 0, 1, 1))[0, 0].item()
