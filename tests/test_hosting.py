"""사진·영상을 올릴 때 형식을 맞게 알려 주는지, 올린 주소에 진짜 파일이 나오는지 확인한다.

  python3 tests/test_hosting.py
  (또는 python3 -m unittest tests.test_hosting)

네트워크 없이 돈다 — 업로드·확인 요청은 모두 가짜로 바꿔 끼운다.

확인하는 것:
1. 형식(MIME)을 파일 이름이 아니라 내용(매직 바이트)으로 판단한다 (JPEG에 .png 이름이 붙어도 JPEG)
2. JPEG에 .png 이름이 붙었으면 올릴 때 .jpg로 고친다
3. 모든 저장소가 실패하면 UploadFailed(사진 업로드 실패)로 끝난다
4. 앞 저장소가 HTML 페이지를 주면 건너뛰고 다음 저장소를 쓴다
5. tmpfiles.org/dl/의 302 HTML 안내 페이지(content-type text/html)는 '파일 있음'으로 보지 않는다
6. tmpfiles는 /dl/ 주소로 바꾼다
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

import hosting  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png"
NO_R2 = {"CF_ACCOUNT_ID": "", "R2_ACCESS_KEY_ID": "", "R2_SECRET_ACCESS_KEY": "", "R2_PUBLIC_URL": ""}


class FakeResponse:
    def __init__(self, status=200, ctype="image/jpeg", body=JPEG):
        self.status_code = status
        self.headers = {"Content-Type": ctype}
        self._body = body

    def iter_content(self, size):
        yield self._body[:size]

    def close(self):
        pass


def broken(image_bytes, filename):
    raise RuntimeError("boom")


class MimeTest(unittest.TestCase):
    def test_format_is_sniffed_from_bytes(self):
        self.assertEqual(hosting._mime("1234.png", PNG), "image/png")
        self.assertEqual(hosting._mime("1234.png", JPEG), "image/jpeg")   # 이름은 png, 내용은 JPEG
        self.assertEqual(hosting._mime("1234.mp4", b"....ftyp"), "video/mp4")
        self.assertEqual(hosting._mime("reel.mp4", b""), "video/mp4")     # 이름만 봐도 mp4

    def test_jpeg_upload_name_is_fixed(self):
        self.assertEqual(hosting._real_name(JPEG, "20261208-0700.png"), "20261208-0700.jpg")
        self.assertEqual(hosting._real_name(PNG, "20261208-0700.png"), "20261208-0700.png")
        self.assertEqual(hosting._real_name(b"....ftyp", "clip.mp4"), "clip.mp4")


class UploadTest(unittest.TestCase):
    def test_all_hosts_fail_raises(self):
        with patch.dict(os.environ, NO_R2), patch.object(hosting, "HOSTS", [("fake", broken)]):
            with self.assertRaises(RuntimeError) as caught:
                hosting.upload_temp(PNG, "x.png")
        self.assertIn("업로드 실패", str(caught.exception))

    def test_skips_host_that_serves_a_page(self):
        hosts = [("html", lambda d, f: "https://bad/x.jpg"), ("good", lambda d, f: "https://good/x.jpg")]
        with patch.dict(os.environ, NO_R2), patch.object(hosting, "HOSTS", hosts), \
                patch.object(hosting, "verify", lambda url, data: url.startswith("https://good")):
            self.assertEqual(hosting.upload_temp(JPEG, "a.png"), "https://good/x.jpg")

    def test_tmpfiles_url_is_rewritten_to_dl(self):
        class ApiResponse:
            @staticmethod
            def raise_for_status():
                pass

            @staticmethod
            def json():
                return {"data": {"url": "https://tmpfiles.org/1234/a.jpg"}}

        with patch.object(hosting.requests, "post", return_value=ApiResponse()):
            self.assertEqual(hosting._tmpfiles(JPEG, "a.jpg"), "https://tmpfiles.org/dl/1234/a.jpg")


class VerifyTest(unittest.TestCase):
    def test_accepts_the_real_file(self):
        with patch.object(hosting.requests, "get", return_value=FakeResponse()):
            self.assertTrue(hosting.verify("https://files.test/a.jpg", JPEG))

    def test_rejects_tmpfiles_html_page(self):
        """12-03~08 인스타 'image format is not supported'의 원인 — 주소가 HTML 안내 페이지를 준다."""
        page = b"<!DOCTYPE html><html><body>download</body></html>"
        html = FakeResponse(ctype="text/html; charset=utf-8", body=page)
        with patch.object(hosting.requests, "get", return_value=html):
            self.assertFalse(hosting.verify("https://tmpfiles.org/dl/abc/a.jpg", JPEG))

    def test_rejects_other_bytes(self):
        other = FakeResponse(body=b"<html>not my file</html>")
        with patch.object(hosting.requests, "get", return_value=other):
            self.assertFalse(hosting.verify("https://files.test/a.jpg", JPEG))

    def test_rejects_error_status(self):
        with patch.object(hosting.requests, "get", return_value=FakeResponse(status=404)):
            self.assertFalse(hosting.verify("https://files.test/gone.jpg", JPEG))

    def test_looks_same(self):
        self.assertTrue(hosting._looks_same(JPEG[:64], JPEG))
        self.assertFalse(hosting._looks_same(b"<!DOCTYPE html><html>", JPEG))


if __name__ == "__main__":
    unittest.main()
