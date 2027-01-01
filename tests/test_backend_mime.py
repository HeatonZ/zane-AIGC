"""Pure MIME inference and unchanged HTTP media response contracts."""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from backend.core.media import detect_media_mime_type, serve_media_file

ROOT = Path(__file__).resolve().parents[1]


class MimeTests(unittest.TestCase):
    def test_original_export_and_pure_function_are_equivalent(self):
        pure = importlib.import_module("backend.core.mime").detect_media_mime_type
        cases = [
            ((" IMAGE/PNG ; charset=utf-8", "wrong.mp4"), "image/png"),
            (("application/json", "video.mp4"), "application/json"),
            (("application/octet-stream", "photo.JPG"), "image/jpeg"),
            ((None, None, "", "movie.MKV"), "video/x-matroska"),
            (("", "audio.wav"), "audio/wav"),
            ((None, "audio.aif"), "audio/aiff"),
            ((None, "audio.opus"), "audio/opus"),
            ((None, "audio.m4a"), "audio/mp4"),
            ((None, "image.tiff"), "image/tiff"),
            ((None, "clip.mov"), "video/quicktime"),
            ((None, "clip.m4v"), "video/x-m4v"),
            ((None, "clip.webm"), "video/webm"),
            ((None, "clip.mpeg"), "video/mpeg"),
            ((None, "unknown.extension-that-does-not-exist", "fallback.png"), "image/png"),
            ((None,), "application/octet-stream"),
            ((" ; charset=utf-8", "unknown.extension-that-does-not-exist"), "application/octet-stream"),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(pure(*arguments), expected)
                self.assertEqual(detect_media_mime_type(*arguments), expected)
        self.assertIs(pure, detect_media_mime_type)

    def test_pure_mime_import_does_not_load_http_or_engine(self):
        code = """
import sys
from backend.core.mime import detect_media_mime_type
assert detect_media_mime_type(None, 'video.mp4') == 'video/mp4'
assert not any(name.startswith(('backend.contracts', 'backend.engine', 'fastapi', 'starlette', 'httpx')) for name in sys.modules)
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_providers_do_not_import_http_media_contract_for_mime(self):
        for filename in ("core.py", "comfyui.py", "video_postproc.py"):
            tree = ast.parse((ROOT / "backend/engine/providers" / filename).read_text(encoding="utf-8"))
            imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                       and node.module == "backend.core.media"]
            self.assertEqual(imports, [], filename)


class MediaResponseTests(unittest.TestCase):
    def test_range_etag_head_and_security_headers_are_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "clip.mp4"
            target.write_bytes(b"abcdef")
            base = {
                "Accept-Ranges": "bytes", "Cache-Control": "private, no-cache",
                "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
                "ETag": '"0123456789abcdef-6"',
            }
            cases = [
                ({}, 200, b"abcdef", {"Content-Length": "6"}),
                ({"method": "HEAD"}, 200, b"", {"Content-Length": "6"}),
                ({"range_header": "bytes=1-3"}, 206, b"bcd", {"Content-Range": "bytes 1-3/6", "Content-Length": "3"}),
                ({"range_header": "bytes=-2"}, 206, b"ef", {"Content-Range": "bytes 4-5/6", "Content-Length": "2"}),
                ({"range_header": "bytes=4-"}, 206, b"ef", {"Content-Range": "bytes 4-5/6", "Content-Length": "2"}),
                ({"range_header": "bytes=4-99", "method": "HEAD"}, 206, b"", {"Content-Range": "bytes 4-5/6", "Content-Length": "2"}),
                ({"range_header": "bytes=9-"}, 416, b"", {"Content-Range": "bytes */6", "Content-Length": "0"}),
                ({"range_header": "bytes=0-1,3-4"}, 416, b"", {"Content-Range": "bytes */6", "Content-Length": "0"}),
                ({"range_header": "bytes=-0"}, 416, b"", {"Content-Range": "bytes */6", "Content-Length": "0"}),
                ({"range_header": "invalid"}, 416, b"", {"Content-Range": "bytes */6", "Content-Length": "0"}),
                ({"if_none_match": '"other", "0123456789abcdef-6"'}, 304, None, {}),
                ({"if_none_match": "*", "range_header": "invalid"}, 304, None, {}),
                ({"if_none_match": "*", "cache_control": "no-store"}, 200, b"abcdef", {"Content-Length": "6"}),
            ]
            for options, status, body, extra_headers in cases:
                with self.subTest(options=options):
                    result = serve_media_file(target, sha256_hint="0123456789abcdef", **options)
                    self.assertEqual(result.status_code, status)
                    self.assertEqual(result.raw_body, body)
                    self.assertEqual(result.headers, {**base, **extra_headers})
                    if status != 304:
                        self.assertEqual(result.media_type, "video/mp4")


    def test_webp_thumbnail_and_immutable_cache(self):
        from PIL import Image
        from backend.core.media import IMMUTABLE_CACHE_CONTROL, parse_preview_width

        self.assertIsNone(parse_preview_width(None))
        self.assertIsNone(parse_preview_width("abc"))
        self.assertEqual(parse_preview_width("16"), 64)
        self.assertEqual(parse_preview_width("320"), 320)
        self.assertEqual(parse_preview_width("9999"), 1600)

        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "large.png"
            Image.new("RGB", (1200, 1800), (120, 160, 200)).save(target, format="PNG")
            res = serve_media_file(target, preview_width=320, immutable_cache=True)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.media_type, "image/webp")
            self.assertEqual(res.headers["Cache-Control"], IMMUTABLE_CACHE_CONTROL)
            self.assertIsNotNone(res.raw_body)
            self.assertTrue(res.raw_body.startswith(b"RIFF"))
            self.assertLess(len(res.raw_body), target.stat().st_size)


if __name__ == "__main__":
    unittest.main()
