"""Read a video's duration from its container header, without ffprobe or mpv.

Supports MP4/M4V/MOV (``mvhd`` box), Matroska/WebM (Segment Info) and AVI
(``avih``/``strh``/OpenDML ``dmlh``). Each reader touches only a few small
regions of the file, so it is fast enough to call on the UI thread.

Also provides :class:`DurationStore`, a small persistent map of durations the
player has reported, used when a header cannot be read.
"""

import json
import os
import struct

__all__ = ['read_duration', 'DurationStore']

_MAX_BOXES = 4096


def read_duration(path):
    """Return the duration in seconds, or ``None`` when it cannot be read."""
    try:
        with open(path, 'rb') as handle:
            head = handle.read(12)
            if len(head) < 12:
                return None
            handle.seek(0)
            if head[:4] == b'\x1a\x45\xdf\xa3':
                seconds = _matroska_duration(handle)
            elif head[:4] == b'RIFF' and head[8:12] in (b'AVI ', b'AVIX'):
                seconds = _avi_duration(handle)
            elif head[4:8] in (b'ftyp', b'moov', b'mdat', b'free', b'wide', b'skip', b'pnot'):
                seconds = _mp4_duration(handle)
            else:
                seconds = None
    except (OSError, ValueError, struct.error, OverflowError):
        return None
    if seconds is None or not (0 < seconds < 7 * 24 * 3600):
        return None
    return float(seconds)


# ----------------------------------------------------------------------
# MP4 / QuickTime
# ----------------------------------------------------------------------

def _iter_boxes(handle, start, end):
    pos = start
    for _ in range(_MAX_BOXES):
        if end is not None and pos + 8 > end:
            return
        handle.seek(pos)
        header = handle.read(8)
        if len(header) < 8:
            return
        size, kind = struct.unpack('>I4s', header)
        header_len = 8
        if size == 1:
            large = handle.read(8)
            if len(large) < 8:
                return
            size = struct.unpack('>Q', large)[0]
            header_len = 16
        elif size == 0:
            if end is None:
                handle.seek(0, os.SEEK_END)
                end = handle.tell()
            size = end - pos
        if size < header_len:
            return
        yield kind, pos + header_len, pos + size
        pos += size


def _mp4_duration(handle):
    for kind, body, box_end in _iter_boxes(handle, 0, None):
        if kind != b'moov':
            continue
        for child, child_body, _ in _iter_boxes(handle, body, box_end):
            if child != b'mvhd':
                continue
            handle.seek(child_body)
            version = handle.read(1)
            if not version:
                return None
            handle.read(3)  # flags
            if version[0] == 1:
                _, _, timescale, duration = struct.unpack('>QQIQ', handle.read(28))
            else:
                _, _, timescale, duration = struct.unpack('>IIII', handle.read(16))
            if not timescale or duration in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                return None
            return duration / timescale
        return None
    return None


# ----------------------------------------------------------------------
# Matroska / WebM
# ----------------------------------------------------------------------

_EBML_HEADER = 0x1A45DFA3
_SEGMENT = 0x18538067
_INFO = 0x1549A966
_CLUSTER = 0x1F43B675
_TIMECODE_SCALE = 0x2AD7B1
_DURATION = 0x4489


def _read_vint(handle, keep_marker):
    first = handle.read(1)
    if not first:
        raise ValueError('EOF')
    byte = first[0]
    length = 1
    mask = 0x80
    while length <= 8 and not byte & mask:
        mask >>= 1
        length += 1
    if length > 8:
        raise ValueError('bad vint')
    value = byte if keep_marker else byte & (mask - 1)
    rest = handle.read(length - 1)
    if len(rest) != length - 1:
        raise ValueError('EOF')
    all_ones = (byte & (mask - 1)) == mask - 1 and all(b == 0xFF for b in rest)
    for b in rest:
        value = (value << 8) | b
    return value, length, all_ones


def _read_element_header(handle):
    element_id, _, _ = _read_vint(handle, keep_marker=True)
    size, _, unknown = _read_vint(handle, keep_marker=False)
    return element_id, (None if unknown else size)


def _matroska_duration(handle):
    handle.seek(0, os.SEEK_END)
    file_end = handle.tell()
    handle.seek(0)
    for _ in range(64):
        if handle.tell() >= file_end:
            return None
        element_id, size = _read_element_header(handle)
        body = handle.tell()
        if element_id == _SEGMENT:
            segment_end = file_end if size is None else min(file_end, body + size)
            return _matroska_segment_duration(handle, body, segment_end)
        if size is None:
            return None
        handle.seek(body + size)
    return None


def _matroska_segment_duration(handle, start, end):
    handle.seek(start)
    for _ in range(_MAX_BOXES):
        if handle.tell() >= end:
            return None
        element_id, size = _read_element_header(handle)
        body = handle.tell()
        if element_id == _INFO and size is not None:
            return _matroska_info_duration(handle, body, body + size)
        if element_id == _CLUSTER or size is None:
            return None  # Info always precedes media data.
        handle.seek(body + size)
    return None


def _matroska_info_duration(handle, start, end):
    scale = 1_000_000
    duration = None
    handle.seek(start)
    while handle.tell() < end:
        element_id, size = _read_element_header(handle)
        if size is None:
            return None
        body = handle.tell()
        data = handle.read(size)
        if element_id == _TIMECODE_SCALE and 0 < size <= 8:
            scale = int.from_bytes(data, 'big') or scale
        elif element_id == _DURATION:
            if size == 4:
                duration = struct.unpack('>f', data)[0]
            elif size == 8:
                duration = struct.unpack('>d', data)[0]
        handle.seek(body + size)
    if duration is None:
        return None
    return duration * scale / 1e9


# ----------------------------------------------------------------------
# AVI
# ----------------------------------------------------------------------

def _iter_riff_chunks(handle, start, end):
    pos = start
    for _ in range(_MAX_BOXES):
        if pos + 8 > end:
            return
        handle.seek(pos)
        header = handle.read(8)
        if len(header) < 8:
            return
        kind, size = struct.unpack('<4sI', header)
        yield kind, pos + 8, size
        pos += 8 + size + (size & 1)


def _avi_duration(handle):
    handle.seek(0, os.SEEK_END)
    file_end = handle.tell()
    handle.seek(4)
    riff_size = struct.unpack('<I', handle.read(4))[0]
    riff_end = min(file_end, 8 + riff_size)
    us_per_frame = total_frames = dml_frames = None
    stream_seconds = None
    for kind, body, size in _iter_riff_chunks(handle, 12, riff_end):
        if kind != b'LIST':
            continue
        handle.seek(body)
        if handle.read(4) != b'hdrl':
            continue
        for sub, sub_body, sub_size in _iter_riff_chunks(handle, body + 4, body + size):
            handle.seek(sub_body)
            if sub == b'avih' and sub_size >= 20:
                data = handle.read(20)
                us_per_frame = struct.unpack_from('<I', data, 0)[0]
                total_frames = struct.unpack_from('<I', data, 16)[0]
            elif sub == b'LIST' and sub_size >= 4:
                list_type = handle.read(4)
                for inner, inner_body, inner_size in _iter_riff_chunks(
                        handle, sub_body + 4, sub_body + sub_size):
                    handle.seek(inner_body)
                    if list_type == b'odml' and inner == b'dmlh' and inner_size >= 4:
                        dml_frames = struct.unpack('<I', handle.read(4))[0]
                    elif (list_type == b'strl' and inner == b'strh' and inner_size >= 36
                          and stream_seconds is None):
                        data = handle.read(36)
                        if data[:4] == b'vids':
                            scale, rate, _, length = struct.unpack_from('<IIII', data, 20)
                            if scale and rate and length:
                                stream_seconds = length * scale / rate
        break
    frames = dml_frames or total_frames
    header_seconds = frames * us_per_frame / 1e6 if frames and us_per_frame else None
    candidates = [s for s in (header_seconds, stream_seconds) if s]
    return max(candidates) if candidates else None


# ----------------------------------------------------------------------
# Durations reported by the player
# ----------------------------------------------------------------------

class DurationStore:
    """Persistent ``{path_key: seconds}`` map of durations seen during playback."""

    def __init__(self, path):
        self.path = path
        self._data = {}
        try:
            with open(path, encoding='utf-8') as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                self._data = {str(k): float(v) for k, v in loaded.items()
                              if isinstance(v, (int, float)) and v > 0}
        except (OSError, ValueError, TypeError):
            pass

    def get(self, key):
        return self._data.get(key)

    def set(self, key, seconds):
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            return
        if not key or seconds <= 0:
            return
        old = self._data.get(key)
        if old is not None and abs(old - seconds) < 1.0:
            return
        self._data[key] = round(seconds, 3)
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(self._data, handle)
            os.replace(tmp, self.path)
        except OSError:
            pass
