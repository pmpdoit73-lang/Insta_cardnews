"""Cloudflare R2로 먼저 올리는지 — threads-auto와 같은 시크릿 이름·서명 방식, 키는 insta-cardnews/ 아래.

  python3 tests/test_hosting_r2.py
  (또는 python3 -m unittest tests.test_hosting_r2)

네트워크 없이 돈다.

확인하는 것:
1. R2 시크릿 네 개가 다 있어야 R2를 쓴다 (하나라도 비면 무료 저장소로)
2. 서명 헤더(SigV4)가 AWS 방식대로 만들어지고 서명 길이가 64자다
3. 올릴 때 버킷 안 insta-cardnews/ 아래에만 쌓이고, 주소는 R2_PUBLIC_URL로 시작한다
4. 같은 초에 캐러셀 여러 장을 올려도 키가 겹치지 않는다
5. R2가 실패하면 예전 무료 저장소로 넘어간다
6. R2 시크릿이 없으면 R2를 부르지 않는다
"""

import datetime
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

import hosting  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"card"
R2_ENV = {"CF_ACCOUNT_ID": "acc", "R2_ACCESS_KEY_ID": "key",
          "R2_SECRET_ACCESS_KEY": "secret", "R2_PUBLIC_URL": "https://pub-abc.r2.dev/"}
NO_R2 = {"CF_ACCOUNT_ID": "", "R2_ACCESS_KEY_ID": "", "R2_SECRET_ACCESS_KEY": "", "R2_PUBLIC_URL": ""}


class FakePut:
    status_code = 200
    text = ""


class R2Test(unittest.TestCase):
    def test_ready_needs_every_secret(self):
        with patch.dict(os.environ, R2_ENV):
            self.assertTrue(hosting.r2_ready())
        with patch.dict(os.environ, dict(R2_ENV, R2_PUBLIC_URL=" ")):
            self.assertFalse(hosting.r2_ready())
        with patch.dict(os.environ, NO_R2):
            self.assertFalse(hosting.r2_ready())

    def test_sigv4_header_shape(self):
        now = datetime.datetime(2013, 5, 24, tzinfo=datetime.timezone.utc)
        headers = hosting.r2_headers("PUT", "acc.r2.cloudflarestorage.com", "/b/k.png", b"abc",
                                     "image/png", "AKIDEXAMPLE", "secret", now=now)
        self.assertEqual(headers["x-amz-date"], "20130524T000000Z")
        self.assertTrue(headers["authorization"].startswith(
            "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20130524/auto/s3/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, Signature="))
        self.assertEqual(len(headers["authorization"].split("Signature=")[1]), 64)
        self.assertNotIn("host", headers)

    def test_upload_uses_r2_first_with_insta_prefix(self):
        calls = []

        def fake_put(url, data, headers, timeout):
            calls.append(url)
            return FakePut()

        with patch.dict(os.environ, R2_ENV), \
                patch.object(hosting.requests, "put", fake_put), \
                patch.object(hosting, "verify", lambda url, data: True):
            url = hosting.upload_temp(JPEG, "20261208-0700-card1.jpg")

        self.assertTrue(calls[0].startswith(
            "https://acc.r2.cloudflarestorage.com/threads-media/insta-cardnews/"))
        self.assertTrue(url.startswith("https://pub-abc.r2.dev/insta-cardnews/"))
        self.assertTrue(url.endswith("-20261208-0700-card1.jpg"))

    def test_keys_do_not_collide_within_a_second(self):
        keys = {hosting.r2_key("card1.jpg", JPEG + bytes([n])) for n in range(5)}
        self.assertEqual(len(keys), 5)
        self.assertTrue(all(key.startswith("insta-cardnews/") for key in keys))

    def test_r2_failure_falls_back_to_free_host(self):
        def failing_put(url, data, headers, timeout):
            raise RuntimeError("R2 403: denied")

        with patch.dict(os.environ, R2_ENV), \
                patch.object(hosting.requests, "put", failing_put), \
                patch.object(hosting, "HOSTS", [("fake", lambda d, f: "https://free.test/x.jpg")]), \
                patch.object(hosting, "verify", lambda url, data: True):
            self.assertEqual(hosting.upload_temp(JPEG, "a.jpg"), "https://free.test/x.jpg")

    def test_no_secrets_never_calls_r2(self):
        called = []
        free = lambda d, f: called.append("free") or "https://free.test/x.jpg"  # noqa: E731
        r2 = lambda *a, **k: called.append("r2") or FakePut()  # noqa: E731
        with patch.dict(os.environ, NO_R2), \
                patch.object(hosting, "HOSTS", [("fake", free)]), \
                patch.object(hosting.requests, "put", r2), \
                patch.object(hosting, "verify", lambda url, data: True):
            hosting.upload_temp(JPEG, "a.jpg")
        self.assertEqual(called, ["free"])


if __name__ == "__main__":
    unittest.main()
