"""Rems metadata in an uncompressed JPEG XL application box, independent of codecs.

Keep the exact category:tag text used by JPEG COM, PNG text and WebP Rems chunks.
The conversion record travels WITH the image, so restore survives app reinstalls.
"""
import json
import os
import tempfile
from pathlib import Path

SIGNATURE = b'\x00\x00\x00\x0cJXL \r\n\x87\n'
BOX = b'rems'
MAX_METADATA = 4 * 1024 * 1024


def boxes(data):
    if not data.startswith(SIGNATURE):
        raise ValueError('A JPEG XL container is required for embedded Rems tags')
    offset = 0
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError('Truncated JXL box')
        size = int.from_bytes(data[offset:offset + 4], 'big')
        kind, header = data[offset + 4:offset + 8], 8
        if size == 1:
            if offset + 16 > len(data):
                raise ValueError('Truncated extended JXL box')
            size, header = int.from_bytes(data[offset + 8:offset + 16], 'big'), 16
        if size == 0:
            size = len(data) - offset
        if size < header or offset + size > len(data):
            raise ValueError('Invalid JXL box length')
        yield kind, data[offset + header:offset + size], data[offset:offset + size]
        offset += size


def read_record(path):
    # Streaming reader: scanning metadata must not allocate an entire JXL raster.
    with open(path, 'rb') as stream:
        if stream.read(12) != SIGNATURE:
            return None
        total = os.fstat(stream.fileno()).st_size
        while stream.tell() < total:
            start = stream.tell()
            header = stream.read(8)
            if len(header) != 8:
                raise ValueError('Truncated JXL box')
            size, kind, length = int.from_bytes(header[:4], 'big'), header[4:], 8
            if size == 1:
                extended = stream.read(8)
                if len(extended) != 8:
                    raise ValueError('Truncated extended JXL box')
                size, length = int.from_bytes(extended, 'big'), 16
            if size == 0:
                size = total - start
            if size < length or start + size > total:
                raise ValueError('Invalid JXL box length')
            if kind == BOX:
                if size - length > MAX_METADATA:
                    raise ValueError('Rems tag metadata exceeds 4 MiB')
                try:
                    record = json.loads(stream.read(size - length).decode('utf-8'))
                except RecursionError as exc:
                    raise ValueError('Rems tag metadata is nested too deeply') from exc
                if not isinstance(record, dict) or record.get('schema') != 'Rems_Dl/JXL/1':
                    raise ValueError('Unknown Rems JXL metadata schema')
                if record.get('text') is not None and not isinstance(record['text'], str):
                    raise ValueError('Invalid Rems tag text')
                return record
            stream.seek(start + size)
    return None


def write_record(path, record):
    record = dict(record, schema='Rems_Dl/JXL/1')
    payload = json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(payload) > MAX_METADATA:
        raise ValueError('Rems tag metadata exceeds 4 MiB; conversion stopped')
    path = Path(path)
    try:
        mode = path.stat().st_mode & 0o7777
    except OSError:
        mode = None
    box = (len(payload) + 8).to_bytes(4, 'big') + BOX + payload
    fd, temporary = tempfile.mkstemp(prefix='.rems-jxl-meta-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out, open(path, 'rb') as source:
            # Stream box by box: the source is never held in memory, and every
            # box is validated before anything is replaced. Our box goes before
            # the codestream; no source pixels or other boxes change.
            if source.read(12) != SIGNATURE:
                raise ValueError('A JPEG XL container is required for embedded Rems tags')
            total = os.fstat(source.fileno()).st_size
            offset = 12
            out.write(SIGNATURE)
            placed = False
            while offset < total:
                start = offset
                header = source.read(8)
                if len(header) != 8:
                    raise ValueError('Truncated JXL box')
                size, kind, length = int.from_bytes(header[:4], 'big'), header[4:], 8
                extra = b''
                if size == 1:
                    extra = source.read(8)
                    if len(extra) != 8:
                        raise ValueError('Truncated extended JXL box')
                    size, length = int.from_bytes(extra, 'big'), 16
                if size == 0:
                    size = total - start
                body = size - length
                if body < 0 or start + size > total:
                    raise ValueError('Invalid JXL box length')
                if kind == BOX:
                    source.seek(body, 1)  # drop a stale record from an earlier write
                else:
                    if not placed and kind not in (b'JXL ', b'ftyp'):
                        out.write(box)
                        placed = True
                    out.write(header + extra)
                    remaining = body
                    while remaining:
                        chunk = source.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise ValueError('Truncated JXL box')
                        out.write(chunk)
                        remaining -= len(chunk)
                offset = start + size
            if not placed:
                out.write(box)
            out.flush()
            os.fsync(out.fileno())
        if mode is not None:
            os.chmod(temporary, mode)  # mkstemp is 0600; keep the file's bits
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    if read_record(path) != record:
        raise ValueError('JXL metadata verification failed')


def write_text(path, text):
    record = read_record(path) or {}
    record['text'] = text
    write_record(path, record)
