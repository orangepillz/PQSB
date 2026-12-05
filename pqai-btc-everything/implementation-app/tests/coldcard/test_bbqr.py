"""Transport boundaries and official public-domain Coinkite interoperability."""
import base64
import hashlib
import json
from pathlib import Path
import unittest
import zlib
from qsb2.coldcard.bbqr import Collector, encode, LIMITS
from bbqr_reference.join import join_qrs
from bbqr_reference.utils import encode_data


def compressed_frames(raw, trailing=b''):
    compressor=zlib.compressobj(wbits=-10)
    text=base64.b32encode(compressor.compress(raw)+compressor.flush()+trailing).decode().rstrip('=')
    count=(len(text)+511)//512
    def b36(n): return '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n//36]+'0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n%36]
    return ['B$ZP'+b36(count)+b36(i)+text[i*512:(i+1)*512] for i in range(count)]


class BBQrTests(unittest.TestCase):
    def test_all_encodings_types_against_official_reference(self):
        for kind in LIMITS:
            for encoding in ('H','2','Z'):
                for raw in (b'x', bytes(range(256))*8, b'public PSBT '*3000):
                    frames=encode(raw,kind,encoding=encoding,version=15)
                    self.assertTrue(all(f.startswith('B$') for f in frames))
                    self.assertEqual(join_qrs(frames),(kind,raw))
                    collector=Collector([kind])
                    for frame in reversed(frames):
                        progress=collector.add(frame)
                        repeated=collector.add(frame)
                        self.assertEqual(progress,repeated)
                    self.assertTrue(progress['complete'])
                    self.assertEqual(progress['bytes'],raw)
                    # Official encoder bytes are independently decoded too.
                    code,text,mod=encode_data(raw,encoding)
                    chunks=[text[i:i+512] for i in range(0,len(text),512)]
                    def b36(n): return '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n//36]+'0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n%36]
                    official=Collector([kind])
                    for i,chunk in enumerate(chunks):
                        result=official.add('B$'+code+kind+b36(len(chunks))+b36(i)+chunk)
                    self.assertEqual(result['bytes'],raw)

    def test_strict_headers_chunks_and_failed_session_reset(self):
        invalid=['','B$HP000041','B$HP010141','B$HP0!0041','B$HP01004g',
                 'B$HP010041 ','B$HP0100A','B$2P0100AB','B$2P0100MZ======',
                 'B$2P0100A','B$2X0100MY','b$HP010041','B$HP0100'+'41'*2145]
        for frame in invalid:
            with self.subTest(frame=frame[:30]):
                c=Collector()
                with self.assertRaises(ValueError):c.add(frame)
                with self.assertRaises(ValueError):c.add('B$HP010041')
                c.reset();self.assertEqual(c.add('B$HP010041')['bytes'],b'A')
        for frames in (['B$HP020041','B$HP020042'], ['B$HP020041','B$HT020142'],
                       ['B$HP030041','B$HP03014243'],['B$HP02014142','B$HP020041'],
                       ['B$2P0200MY','B$2P0201MY']):
            c=Collector()
            with self.assertRaises(ValueError):
                for frame in frames:c.add(frame)
        with self.assertRaises(ValueError):Collector(['J']).add('B$HP010041')

    def test_bombs_trailing_truncation_and_decoded_cap(self):
        for frames in (compressed_frames(b'x'*512001), compressed_frames(b'ok',b'extra')):
            c=Collector()
            with self.assertRaises(ValueError):
                for frame in frames:c.add(frame)
        # A valid base32 encoding of a truncated deflate stream.
        frames=compressed_frames(b'x'*1000)
        raw=base64.b32decode(frames[0][8:]+'='*((-len(frames[0][8:]))%8))[:-1]
        truncated='B$ZP0100'+base64.b32encode(raw).decode().rstrip('=')
        with self.assertRaises(ValueError):Collector().add(truncated)
        frames=encode(b'x'*512000,'P')
        c=Collector()
        for frame in frames:result=c.add(frame)
        self.assertEqual(len(result['bytes']),512000)
        # Transport type caps apply even to an uncompressed valid frame series.
        frames=encode(b'x'*512001,'J',encoding='2',version=40)
        c=Collector()
        with self.assertRaises(ValueError):
            for frame in frames:c.add(frame[:3]+'P'+frame[4:])

    def test_encoded_limit_is_checked_before_session_completion(self):
        c=Collector(['P'])
        def b36(n): return '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n//36]+'0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[n%36]
        with self.assertRaises(ValueError):
            for i in range(1000):
                c.add('B$HP'+b36(1000)+b36(i)+'41'*2000)
        self.assertTrue(c.failed)
        self.assertEqual(c.parts,{})

    def test_encoding_limits_and_single_frame_framing(self):
        self.assertEqual(encode(b'A','P',encoding='H'),['B$HP010041'])
        for args in ((b'','P'),(b'A','X'),(b'x'*512001,'P')):
            with self.assertRaises(ValueError):encode(*args)
        for version in (0,41,True):
            with self.assertRaises(ValueError):encode(b'A','P',version=version)
        with self.assertRaises(ValueError):encode(bytes(range(256))*1000,'J',encoding='H',version=1)

    def test_vendored_source_and_asset_hashes(self):
        vendor=Path(__file__).resolve().parents[2]/'qsb2/coldcard/assets/vendor'
        manifest=json.loads((vendor/'sources.json').read_text())
        self.assertEqual(manifest['official_bbqr_commit'],'8dc7ef07d0d520763cc0001a885ca8d29ac8719a')
        for name,digest in manifest['sha256'].items():
            self.assertEqual(hashlib.sha256((vendor/name).read_bytes()).hexdigest(),digest,name)
        lock=json.loads((vendor/'package-lock.json').read_text())
        for package,version in {'pako':'2.1.0','qrcode':'1.5.4','qr-scanner':'1.4.2','@scure/base':'1.2.4','bbqr':'1.2.0','esbuild':'0.25.0'}.items():
            value=lock['packages']['node_modules/'+package]
            self.assertEqual(value['version'],version)
            self.assertTrue(value['integrity'].startswith('sha512-'))

    def test_python_accepts_browser_cross_language_vectors(self):
        path=Path(__file__).with_name('bbqr-vectors.json')
        for case in json.loads(path.read_text()):
            c=Collector([case['type']])
            for frame in reversed(case['frames']):result=c.add(frame)
            self.assertEqual(result['bytes'].hex(),case['hex'])

if __name__=='__main__':unittest.main()
