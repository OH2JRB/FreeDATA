"""Size limits for data that comes from other stations over the air.

A transfer's size is whatever the sending station claims, and a few kilobytes of
compressed data can expand to gigabytes. Both are bounded here, far above
anything that can be sent over HF in practice (10 MiB takes hours)."""

import gzip
import io
import lzma
import zlib

# the largest ARQ transfer (as sent, compressed) a station accepts
MAX_TRANSFER_BYTES = 10 * 1024 * 1024
# the most a received transfer may expand to
MAX_DECOMPRESSED_BYTES = 32 * 1024 * 1024
# the most the LZMA decoder may allocate: the data names its dictionary size.
# The default preset needs about 9 MiB, the largest one about 65 MiB
MAX_LZMA_MEMORY = 128 * 1024 * 1024
# receive sessions that may run at the same time, and ended ones kept for resume
MAX_RUNNING_RECEIVE_SESSIONS = 4
MAX_KEPT_RECEIVE_SESSIONS = 4


class DecompressionError(ValueError):
    """The data is not valid, or expands beyond MAX_DECOMPRESSED_BYTES."""


def _checked(data):
    if len(data) > MAX_DECOMPRESSED_BYTES:
        raise DecompressionError(f"Data expands to more than {MAX_DECOMPRESSED_BYTES} bytes")
    return data


def inflate(data):
    """Decompresses headerless zlib data."""
    decompressor = zlib.decompressobj(wbits=-zlib.MAX_WBITS)
    try:
        # one byte more than allowed, so exceeding the limit shows
        result = decompressor.decompress(bytes(data), MAX_DECOMPRESSED_BYTES + 1)
        _checked(result)
        result = _checked(result + decompressor.flush())
        if not decompressor.eof:
            raise DecompressionError("Compressed data ended before its end marker")
        return result
    except zlib.error as e:
        raise DecompressionError(str(e)) from e


def _read_limited(stream):
    try:
        with stream:
            return _checked(stream.read(MAX_DECOMPRESSED_BYTES + 1))
    except (OSError, EOFError, lzma.LZMAError, zlib.error) as e:
        raise DecompressionError(str(e)) from e


def gunzip(data):
    return _read_limited(gzip.GzipFile(fileobj=io.BytesIO(bytes(data))))


def unlzma(data):
    # not LZMAFile, which has no memory limit
    data = bytes(data)
    result = bytearray()
    first = True
    while first or data:
        decompressor = lzma.LZMADecompressor(memlimit=MAX_LZMA_MEMORY)
        try:
            result += decompressor.decompress(data, MAX_DECOMPRESSED_BYTES + 1 - len(result))
        except lzma.LZMAError as e:
            if first:
                raise DecompressionError(str(e)) from e
            break  # bytes after the last stream
        _checked(result)
        if not decompressor.eof:
            raise DecompressionError("Compressed data ended before its end marker")
        data = decompressor.unused_data
        first = False
    return bytes(result)
