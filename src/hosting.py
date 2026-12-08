"""사진·영상을 인터넷 주소(URL)로 올린다.

인스타 API는 파일을 직접 받지 않고 공개 URL만 받는다.
우리 전용 저장소(Cloudflare R2)가 준비돼 있으면 맨 먼저 쓰고, 시크릿이 비어 있거나
R2 업로드가 실패한 때만 예전 무료 저장소(litterbox·uguu·tmpfiles)로 넘어간다.

R2 시크릿 이름은 threads-auto와 같다 (두 저장소에 같은 값으로 넣으면 됨):
  CF_ACCOUNT_ID        클라우드플레어 계정 ID
  R2_ACCESS_KEY_ID     R2 API 토큰의 Access Key ID
  R2_SECRET_ACCESS_KEY R2 API 토큰의 Secret Access Key
  R2_PUBLIC_URL        버킷 공개 주소 (예: https://pub-xxxx.r2.dev)
  R2_BUCKET            버킷 이름 (없으면 threads-media)
버킷 안에서는 insta-cardnews/ 아래에만 쌓아 threads-auto 사진과 섞이지 않는다.

실행: python src/hosting.py  → 저장소마다 시험 업로드 결과를 보여 줌
"""

import datetime
import hashlib
import hmac
import os
import time
import urllib.parse

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (insta-cardnews)"}
TIMEOUT = 60


def _mime(filename, data=b""):
    """올릴 때 알려 줄 형식 — 파일 이름보다 실제 내용(매직 바이트)을 먼저 본다.
    12-03~08 인스타가 'image format is not supported'로 실패한 뒤, 이름은 .jpg인데
    내용이 다른 경우까지 막으려고 바이트를 본다 (threads-auto와 같은 방식)."""
    name = filename.lower()
    if name.endswith(".mp4") or data[4:8] == b"ftyp":
        return "video/mp4"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"   # 카드·Cloudflare FLUX 사진은 JPEG로 나온다
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg" if name.endswith((".jpg", ".jpeg")) else "image/png"


def _litterbox(image_bytes, filename):
    resp = requests.post("https://litterbox.catbox.moe/resources/internals/api.php",
                         headers=HEADERS, timeout=TIMEOUT,
                         data={"reqtype": "fileupload", "time": "72h"},
                         files={"fileToUpload": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    return resp.text.strip()


def _uguu(image_bytes, filename):
    resp = requests.post("https://uguu.se/upload", headers=HEADERS, timeout=TIMEOUT,
                         files={"files[]": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    return resp.json()["files"][0]["url"]


def _tmpfiles(image_bytes, filename):
    resp = requests.post("https://tmpfiles.org/api/v1/upload", headers=HEADERS, timeout=TIMEOUT,
                         files={"file": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    url = resp.json()["data"]["url"]
    return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)  # 사진 자체로 바로 가는 주소


# ── Cloudflare R2 (gil 전용 저장소, 12-08) ─────────────────────────────
# tmpfiles.org/dl/가 302로 HTML 안내 페이지를 돌려줘 인스타가 사진을 못 읽는 일이 반복돼,
# threads-auto에서 이미 쓰고 있는 R2를 같은 시크릿 이름으로 여기에도 붙였다.
R2_DEFAULT_BUCKET = "threads-media"   # threads-auto와 같은 버킷, 키만 insta-cardnews/로 나눔
R2_PREFIX = "insta-cardnews"


def r2_ready():
    return all(os.environ.get(k, "").strip() for k in
               ("CF_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_PUBLIC_URL"))


def _sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def r2_headers(method, host, path, body, content_type, access_key, secret_key, now=None):
    """S3 방식(AWS SigV4) 서명 헤더 — boto3 없이 requests만으로 올리려고 직접 만든다."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"content-type": content_type, "host": host,
               "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, path, "",
                           "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                           signed, payload_hash])
    scope = f"{day}/auto/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(("AWS4" + secret_key).encode(), day)
    for part in ("auto", "s3", "aws4_request"):
        k = _sign(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                                f"SignedHeaders={signed}, Signature={signature}")
    del headers["host"]  # requests가 알아서 넣는다
    return headers


def r2_key(filename, data=b""):
    """버킷 안 저장 경로 — insta-cardnews/{연월}/{시각}-{내용 앞 8자}-{이름}.
    같은 초에 여러 장을 올려도(캐러셀) 앞 8자가 달라 덮어쓰지 않는다."""
    stamp = int(time.time())
    digest = hashlib.sha256(data).hexdigest()[:8] if data else "0" * 8
    return f"{R2_PREFIX}/{time.strftime('%Y%m')}/{stamp}-{digest}-{filename}"


def _r2(image_bytes, filename):
    account = os.environ["CF_ACCOUNT_ID"].strip()
    bucket = os.environ.get("R2_BUCKET", "").strip() or R2_DEFAULT_BUCKET
    key = r2_key(filename, image_bytes)
    path = "/" + bucket + "/" + urllib.parse.quote(key)
    host = f"{account}.r2.cloudflarestorage.com"
    headers = r2_headers("PUT", host, path, image_bytes, _mime(filename, image_bytes),
                         os.environ["R2_ACCESS_KEY_ID"].strip(),
                         os.environ["R2_SECRET_ACCESS_KEY"].strip())
    resp = requests.put(f"https://{host}{path}", data=image_bytes, headers=headers, timeout=TIMEOUT)
    if resp.status_code >= 300:
        raise RuntimeError(f"R2 {resp.status_code}: {resp.text[:150]}")
    return os.environ["R2_PUBLIC_URL"].strip().rstrip("/") + "/" + urllib.parse.quote(key)


HOSTS = [("litterbox", _litterbox), ("uguu", _uguu), ("tmpfiles", _tmpfiles)]


def _real_name(image_bytes, filename):
    """JPEG 내용을 .png 이름으로 올리면 서버·인스타가 잘못 알아볼 수 있어 이름을 맞춰 준다."""
    if filename.lower().endswith(".png") and image_bytes[:3] == b"\xff\xd8\xff":
        return filename[:-4] + ".jpg"
    return filename


def _looks_same(head, data):
    """받은 앞부분이 올린 파일의 앞부분과 같은가 (오류 페이지·HTML이 아닌지)."""
    return bool(head) and head[:16] == data[:16]


def verify(url, data):
    """올린 주소를 다시 받아서 진짜 그 파일이 나오는지 확인한다.
    tmpfiles.org/dl/는 302로 HTML 안내 페이지를 돌려주는 때가 있어(그래서 인스타 'image format is not supported'),
    상태 코드·Content-Type·앞부분을 함께 본다."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT, stream=True)
        head = next(resp.iter_content(64), b"")
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        status = resp.status_code
        resp.close()
    except Exception as e:
        print(f"[hosting] 확인 실패 {url}: {str(e)[:80]}")
        return False
    if status != 200:
        return False
    if ctype.startswith(("text/html", "application/xhtml", "text/plain")):
        return False
    return _looks_same(head, data)


class UploadFailed(RuntimeError):
    """모든 저장소에 올리기 실패 — 게시 쪽이 이걸 보고 사진 없이 넘어간다."""


_r2_noted = False


def upload_temp(image_bytes, filename="post.png"):
    global _r2_noted
    filename = _real_name(image_bytes, filename)
    errors = []
    use_r2 = r2_ready()
    if not use_r2 and not _r2_noted:
        print("[hosting] R2 시크릿(CF_ACCOUNT_ID·R2_ACCESS_KEY_ID·R2_SECRET_ACCESS_KEY·R2_PUBLIC_URL)이"
              " 비어 있어 무료 저장소로 대신 올립니다")
        _r2_noted = True
    hosts = ([("r2", _r2)] if use_r2 else []) + HOSTS
    for name, upload in hosts:
        try:
            url = upload(image_bytes, filename)
            if not url.startswith("https://"):
                errors.append(f"{name}: {url[:100]}")
            elif not verify(url, image_bytes):
                errors.append(f"{name}: 주소에서 파일이 안 나옴 ({url})")
            else:
                print(f"[hosting] {name} 업로드 성공: {url}")
                return url
        except Exception as e:
            errors.append(f"{name}: {str(e)[:100]}")
        print(f"[hosting] {errors[-1]}")
    raise UploadFailed("사진·영상 업로드 실패 (" + " / ".join(errors) + ")")


if __name__ == "__main__":
    import base64
    # 1x1 픽셀 PNG
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    print("R2 준비됨:", r2_ready())
    for name, upload in ([("r2", _r2)] if r2_ready() else []) + HOSTS:
        try:
            print(name, "→", upload(png, "test.png"))
        except Exception as e:
            print(name, "실패:", e)
