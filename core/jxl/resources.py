"""Header-only raster estimates and portable available-memory budgeting."""
import os
import warnings
from pathlib import Path

MAX_PIXELS = 160_000_000
MIB = 1024 * 1024


def available_memory():
    amounts = []
    if os.name == 'nt':
        try:
            import ctypes
            class MemoryStatus(ctypes.Structure):
                _fields_ = [('length', ctypes.c_ulong),
                    ('load',
                        ctypes.c_ulong)] + [(name,
                        ctypes.c_ulonglong) for name in ('total_phys',
                        'avail_phys',
                        'total_page',
                        'avail_page',
                        'total_virtual',
                        'avail_virtual',
                        'extended')]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                amounts.append(status.avail_phys)
        except (AttributeError, OSError):
            pass
    try:
        for line in Path('/proc/meminfo').read_text(encoding="utf-8").splitlines():
            if line.startswith('MemAvailable:'):
                parts = line.split()
                if len(parts) > 1:
                    amounts.append(int(parts[1]) * 1024)
    except (OSError, ValueError):
        pass
    if not amounts:
        try:
            amounts.append(os.sysconf('SC_AVPHYS_PAGES') * os.sysconf('SC_PAGE_SIZE'))
        except (AttributeError, OSError, ValueError):
            pass
    try:
        limit = int(Path('/sys/fs/cgroup/memory.max').read_text(encoding="utf-8"))
        used = int(Path('/sys/fs/cgroup/memory.current').read_text(encoding="utf-8"))
        amounts.append(max(1, limit - used))
    except (OSError, ValueError):
        pass
    return min(value for value in amounts if value > 0) if any(value > 0 for value in amounts) else 2 * 1024 * MIB


def memory_budget():
    return max(64 * MIB, min(8 * 1024 * MIB, available_memory() // 2))


def plan(path, mode, budget=0):
    """Header-only (memory cost, pixels, kind); legacy JXLs without dimensions
    run alone with no pixel estimate."""
    path = Path(path)
    size = path.stat().st_size
    if size > 512 * MIB:
        raise ValueError('Choose an image file smaller than 512 MiB')
    highbit = False
    if path.suffix.lower() == '.jxl':
        from core.jxl.metadata import read_record
        record = read_record(path)
        if record is None:
            if mode == 'display':
                # Estimate from the header instead of returning the budget
                # itself (which made the budget check a no-op): a legacy JXL
                # still decodes to a full RGBA frame in the app process.
                try:
                    # registers the JXL codec with PIL (pylint: disable-next=unused-import)
                    import pillow_jxl  # noqa: F401 - registers the JXL codec
                    from PIL import Image
                    with Image.open(path) as image:
                        pixels = image.width * image.height
                except Exception:
                    return max(budget, memory_budget()), 0, 'lossless'
                if not 0 < pixels <= MAX_PIXELS:
                    raise ValueError('Image exceeds the 160 megapixel limit')
                return 128 * MIB + pixels * 32 + size * 3, pixels, 'lossless'
            raise ValueError('This JXL has no Rems conversion record')
        width, height = record.get('width'), record.get('height')
        if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
            if mode != 'display':
                raise ValueError('This JXL conversion record has invalid dimensions')
            # display: fall through to the header probe below via pixels=0
            width = height = 0
        highbit = record.get('bit_depth') == 16
        pixels = width * height
        if mode == 'display':
            # the record is file-controlled data: a lying 10x10 record on
            # a gigapixel codestream must not bypass the pixel bound
            try:
                import pillow_jxl  # noqa: F401 - registers the JXL codec
                from PIL import Image
                with Image.open(path) as image:
                    pixels = max(pixels, image.width * image.height)
            except Exception:
                if not pixels:
                    return max(budget, memory_budget()), 0, 'lossless'

        reversible = mode != 'display' and record.get('encoding') == 'jpeg'
    else:
        from PIL import Image
        with warnings.catch_warnings():
            # The explicit 160 MP check below runs before any pixel load.
            warnings.simplefilter('ignore', Image.DecompressionBombWarning)
            with Image.open(path) as image:
                if image.format not in ('PNG', 'JPEG', 'WEBP'):
                    raise ValueError('Only still PNG, JPG/JPEG and WebP images are supported')
                if getattr(image, 'n_frames', 1) != 1 or getattr(image, 'is_animated', False):
                    raise ValueError('Animated images are not supported')
                if image.format == 'PNG':
                    from core.jxl.highbit import png_info
                    highbit = (png_info(path) or {}).get('bit_depth') == 16
                pixels = image.width * image.height
                reversible = mode == 'auto' and image.format == 'JPEG'
    if not 0 < pixels <= MAX_PIXELS:
        raise ValueError('Image exceeds the 160 megapixel limit')
    cost = 128 * MIB + pixels * (64 if highbit else (12 if reversible else 32)) + size * 3
    kind = 'jpeg' if reversible else ('highbit' if highbit else 'lossless')
    return cost, pixels, kind


def estimate_memory(path, mode, budget):
    return plan(path, mode, budget)[0]
