"""Cloudflare 무료 이미지 대체 시험 — 네트워크·API 키 없이 돈다.  python3 tests/test_cloudflare_fallback.py"""
import base64
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import images  # noqa: E402

ENV = {"CF_ACCOUNT_ID": "acc", "CF_API_TOKEN": "tok"}


def ok_resp(data=b"IMG"):
    r = MagicMock(status_code=200)
    r.json.return_value = {"success": True, "result": {"image": base64.b64encode(data).decode()}}
    return r


class CloudflareFallback(unittest.TestCase):
    def test_gemini_fail_uses_cloudflare_not_pexels(self):
        with patch.dict(os.environ, ENV), patch.object(images, "gemini_image", side_effect=RuntimeError("402")), \
             patch.object(images.requests, "post", return_value=ok_resp()) as post, \
             patch.object(images, "_pexels_pick") as pex:
            data, note = images.get_image("air fryer", "air fryer", "kitchen")
        self.assertEqual(data, b"IMG")
        self.assertIn("Cloudflare", note)
        pex.assert_not_called()
        self.assertLessEqual(len(post.call_args.kwargs["json"]["prompt"]), 2048)

    def test_no_keys_skips_cloudflare(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(images, "gemini_image", side_effect=RuntimeError("x")), \
             patch.object(images.requests, "post") as post, \
             patch.object(images, "_pexels_pick", return_value=(b"P", "Pexels")) as pex:
            self.assertEqual(images.get_image("a", "a", "s"), (b"P", "Pexels"))
        post.assert_not_called()
        pex.assert_called_once()

    def test_cloudflare_error_falls_to_pexels(self):
        bad = MagicMock(status_code=401)
        bad.json.return_value = {"errors": [{"code": 10000, "message": "auth"}]}
        with patch.dict(os.environ, ENV), patch.object(images, "gemini_image", side_effect=RuntimeError("x")), \
             patch.object(images.requests, "post", return_value=bad), \
             patch.object(images, "_pexels_pick", return_value=(b"P", "Pexels")):
            self.assertEqual(images.get_image("a", "a", "s"), (b"P", "Pexels"))

    def test_icon_and_hero_fallback(self):
        with patch.dict(os.environ, ENV), patch.object(images, "_gemini", side_effect=RuntimeError("402")), \
             patch.object(images.requests, "post", return_value=ok_resp()):
            self.assertEqual(images.get_icon("pot")[0], b"IMG")
            self.assertEqual(images.get_hero("fridge")[0], b"IMG")
        with patch.dict(os.environ, {}, clear=True), patch.object(images, "_gemini", side_effect=RuntimeError("402")):
            self.assertIsNone(images.get_icon("pot")[0])


if __name__ == "__main__":
    unittest.main()
