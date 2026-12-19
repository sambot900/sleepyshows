"""Container-header duration reading (MP4, Matroska, AVI) and the learned-duration store."""
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from media_duration import DurationStore, read_duration


def box(kind, body):
    return struct.pack('>I4s', 8 + len(body), kind) + body


def mvhd(timescale, duration, version=0):
    if version == 1:
        body = bytes([1, 0, 0, 0]) + struct.pack('>QQIQ', 0, 0, timescale, duration)
    else:
        body = bytes([0, 0, 0, 0]) + struct.pack('>IIII', 0, 0, timescale, duration)
    return box(b'mvhd', body + b'\0' * 80)


def ebml_id(value):
    return value.to_bytes((value.bit_length() + 7) // 8, 'big')


def ebml_size(n):
    return bytes([0x01]) + n.to_bytes(7, 'big')  # 8-byte size vint.


def element(value, body):
    return ebml_id(value) + ebml_size(len(body)) + body


def riff_chunk(kind, body):
    pad = b'\0' if len(body) % 2 else b''
    return struct.pack('<4sI', kind, len(body)) + body + pad


def riff_list(kind, body):
    return riff_chunk(b'LIST', kind + body)


class ReadDurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'wb') as handle:
            handle.write(data)
        return path

    def test_mp4_with_movie_header_first_or_last_and_64_bit_fields(self):
        ftyp = box(b'ftyp', b'isom\0\0\0\0isom')
        mdat = box(b'mdat', b'\0' * 64)
        first = self.write('a.mp4', ftyp + box(b'moov', mvhd(1000, 1287500)) + mdat)
        self.assertAlmostEqual(read_duration(first), 1287.5)
        last = self.write('b.m4v', ftyp + mdat + box(b'moov', mvhd(90000, 90000 * 1320, version=1)))
        self.assertAlmostEqual(read_duration(last), 1320.0)
        large = ftyp + struct.pack('>I4sQ', 1, b'mdat', 16 + 32) + b'\0' * 32
        self.assertAlmostEqual(read_duration(self.write('c.mov', large + box(b'moov', mvhd(600, 600 * 60)))), 60.0)

    def test_matroska_reads_segment_info_with_scale(self):
        header = element(0x1A45DFA3, element(0x4282, b'matroska'))
        seek_head = element(0x114D9B74, b'\0' * 20)
        info = element(0x1549A966, element(0x2AD7B1, (1_000_000).to_bytes(3, 'big'))
                       + element(0x4489, struct.pack('>d', 2475000.0)))
        cluster = element(0x1F43B675, b'\0' * 16)
        path = self.write('a.mkv', header + element(0x18538067, seek_head + element(0xEC, b'\0' * 5) + info + cluster))
        self.assertAlmostEqual(read_duration(path), 2475.0)
        info32 = element(0x1549A966, element(0x2AD7B1, (100_000).to_bytes(3, 'big'))
                         + element(0x4489, struct.pack('>f', 13200.0)))
        self.assertAlmostEqual(read_duration(self.write('b.webm', header + element(0x18538067, info32))), 1.32)

    def test_avi_uses_main_header_stream_header_or_opendml_total(self):
        avih = riff_chunk(b'avih', struct.pack('<IIIII', 41708, 0, 0, 0, 1000) + b'\0' * 36)
        strh = riff_chunk(b'strh', b'vids' + b'\0' * 16 + struct.pack('<IIII', 1001, 24000, 0, 32000) + b'\0' * 20)
        hdrl = riff_list(b'hdrl', avih + riff_list(b'strl', strh))
        path = self.write('a.avi', b'RIFF' + struct.pack('<I', 4 + len(hdrl)) + b'AVI ' + hdrl)
        self.assertAlmostEqual(read_duration(path), 32000 * 1001 / 24000, places=3)
        odml = riff_list(b'odml', riff_chunk(b'dmlh', struct.pack('<I', 60000) + b'\0' * 244))
        hdrl = riff_list(b'hdrl', avih + odml)
        path = self.write('b.avi', b'RIFF' + struct.pack('<I', 4 + len(hdrl)) + b'AVI ' + hdrl)
        self.assertAlmostEqual(read_duration(path), 60000 * 41708 / 1e6, places=3)

    def test_unreadable_inputs_return_none(self):
        self.assertIsNone(read_duration(os.path.join(self.tmp.name, 'missing.mkv')))
        self.assertIsNone(read_duration(self.write('empty.mp4', b'')))
        self.assertIsNone(read_duration(self.write('text.mkv', b'not a video file at all')))
        self.assertIsNone(read_duration(self.write('cut.mp4', box(b'ftyp', b'isom')[:-2])))
        self.assertIsNone(read_duration(self.write('nomoov.mp4', box(b'ftyp', b'isom') + box(b'mdat', b'\0' * 8))))
        self.assertIsNone(read_duration(self.write('zero.mp4', box(b'ftyp', b'isom') + box(b'moov', mvhd(0, 0)))))
        self.assertIsNone(read_duration(self.write('cut.mkv', b'\x1a\x45\xdf\xa3\x81')))


class DurationStoreTests(unittest.TestCase):
    def test_saves_and_reloads_valid_durations(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'sub', 'episode_durations.json')
            store = DurationStore(path)
            store.set('d:/shows/a.mkv', 1300.4)
            store.set('', 99)
            store.set('d:/shows/b.mkv', 0)
            reloaded = DurationStore(path)
            self.assertEqual(reloaded.get('d:/shows/a.mkv'), 1300.4)
            self.assertIsNone(reloaded.get('d:/shows/b.mkv'))
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('{broken')
            self.assertIsNone(DurationStore(path).get('d:/shows/a.mkv'))


if __name__ == '__main__':
    unittest.main()
