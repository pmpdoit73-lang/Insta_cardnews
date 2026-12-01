"""카드 배경 사진 준비: 제미나이 실사 생성 → 실패하면 Cloudflare Workers AI(FLUX.1 schnell, 무료 사용량) 생성
→ 그것도 안 되면 Pexels 무료 사진(키가 있을 때만). (threads-auto와 같은 순서)
CF_ACCOUNT_ID·CF_API_TOKEN이 비어 있으면 Cloudflare는 소리 없이 건너뛴다.
인포그래픽형은 칸마다 들어갈 만화풍 그림(get_icon)을 만든다.

표지 사진을 먼저 만들고, 나머지 카드는 그 사진을 참고 이미지로 넣어 같은 세트장(같은 가전·조리대·햇살)으로 맞춘다.

Pexels로 대체할 때는 검색 결과 여러 장을 받아 Claude가 카드 내용과 맞는 사진을 골라 쓰고(get_image),
같은 카드뉴스 세트에서 이미 쓴 사진은 다시 쓰지 않는다.

사진에는 글씨를 넣지 않는다. 글씨는 render.py가 얹는다.
결과는 (사진 바이트, 출처 설명). 둘 다 실패하면 (None, 이유) → render가 시험용 배경을 씀.
"""

import base64
import io
import os

import requests

GEMINI_IMAGE_MODEL = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
TIMEOUT = 90
# Cloudflare Workers AI: 무료 사용량이 있는 FLUX.1 schnell (이 모델은 prompt·steps만 받고, 그림은 정사각)
CF_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"
CF_STEPS = 4
CF_PROMPT_MAX = 2048

STYLE = (
    "A realistic lifestyle photograph for a Korean Instagram kitchen-tips post. "
    "Bright, warm morning sunlight through a window, cozy clean Korean home kitchen, "
    "true-to-life colors and textures, shot on a good camera at eye level. "
    "NOT a 3D render, NOT an illustration, NOT a glossy advertisement. "
    "Keep the lower third of the frame simple (counter surface, soft shadow) because text will be placed there. "
    "Vertical 4:5 composition. Absolutely no text, no letters, no numbers, no labels with writing, "
    "no logos, no watermarks, no faces (hands are fine). "
)
SAME_SET = (
    "Use the attached photo as the reference. Keep exactly the same kitchen, the same appliance, "
    "the same counter, props, lighting, colors and camera angle, so it looks like the next photo of the same shoot. "
    "Change only this: "
)

ICON_STYLE = (  # 2026-11-23 gil: 9장 카드뉴스처럼 3D 캐릭터 그림으로
    "A cute 3D animated character version of the object, Pixar-like 3D render, "
    "big round expressive eyes and a small friendly face on the object itself, tiny arms, "
    "soft studio lighting, glossy toy-like materials, warm pastel colors. "
    "One single character, centered, filling most of the frame. Pure plain white background, "
    "no shadow on the background, no frame, no border. "
    "Absolutely no text, no letters, no numbers, no labels with writing, no logos. "
)
HERO_STYLE = (
    "A cute 3D animated character, Pixar-like 3D render, big round expressive eyes, tiny arms, "
    "soft studio lighting, glossy toy-like materials, warm colors. One single character, centered, "
    "full body visible, filling about 80% of the frame. Pure plain white background, no frame, "
    "no text, no letters, no numbers, no logos. Character: "
)
ICON_SAME_STYLE = (
    "Use the attached illustration only as the style reference: same drawing style, outline thickness, "
    "color palette and white background. Draw a different object: "
)


def _gemini(parts, aspect):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY 없음")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_IMAGE_MODEL}:generateContent"
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}},
    }
    resp = requests.post(url, params={"key": key}, json=body, timeout=TIMEOUT)
    resp.raise_for_status()
    for cand in resp.json().get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            data = part.get("inlineData") or part.get("inline_data")
            if data and data.get("data"):
                return base64.b64decode(data["data"])
    raise RuntimeError("Gemini 응답에 이미지가 없음")


def _image_part(data):
    mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}


def gemini_image(prompt, scene="", ref=None):
    """scene: 모든 카드가 함께 쓰는 세트장 묘사. ref: 표지 사진 바이트(있으면 같은 세트장으로 맞춤)."""
    if ref:
        parts = [_image_part(ref), {"text": STYLE + SAME_SET + prompt}]
    else:
        parts = [{"text": STYLE + "Scene: " + scene + " Subject: " + prompt}]
    return _gemini(parts, "4:5")


def cloudflare_ready():
    """Cloudflare Workers AI를 쓸 설정(계정 ID·토큰)이 있는지."""
    return bool(os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN"))


def cloudflare_image(prompt):
    """Cloudflare Workers AI FLUX.1 schnell로 그림을 만든다 (바이트). 프롬프트는 2048자 안으로 자른다."""
    account, token = os.environ.get("CF_ACCOUNT_ID"), os.environ.get("CF_API_TOKEN")
    if not account or not token:
        raise RuntimeError("CF_ACCOUNT_ID/CF_API_TOKEN 없음")
    url = f"https://api.cloudflare.com/client/v4/accounts/{account.strip()}/ai/run/{CF_IMAGE_MODEL}"
    body = {"prompt": prompt[:CF_PROMPT_MAX], "steps": CF_STEPS}
    resp = requests.post(url, headers={"Authorization": f"Bearer {token.strip()}"}, json=body, timeout=TIMEOUT)
    if resp.status_code >= 400:  # 이유(코드·문구)까지 남긴다
        try:
            errs = [(e.get("code"), e.get("message")) for e in resp.json().get("errors", [])]
        except ValueError:
            errs = resp.text[:200]
        raise RuntimeError(f"Cloudflare HTTP {resp.status_code}: {errs}")
    payload = resp.json()
    if payload.get("success") is False:
        raise RuntimeError(f"Cloudflare 실패: {payload.get('errors')}")
    data = (payload.get("result") or {}).get("image")
    if not data:
        raise RuntimeError("Cloudflare 응답에 이미지가 없음")
    return base64.b64decode(data)


def pexels_photos(query, count=5):
    """검색 결과 여러 장: [{"id": 사진 번호, "url": 받을 주소, "author": 작가}, ...].

    카드 배경은 세로(4:5)라서 세로 사진으로 먼저 찾고, 세로 사진이 없으면 방향 조건 없이 한 번 더 찾는다
    (render가 배경을 채우므로 정사각·가로 사진이라도 카드가 비는 것보다 낫다).
    """
    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        raise RuntimeError("PEXELS_API_KEY 없음")
    query = (query or "").strip()
    if not query:
        raise RuntimeError("Pexels 검색어 없음")
    for orientation in ("portrait", None):
        params = {"query": query, "per_page": max(1, min(int(count), 80))}
        if orientation:
            params["orientation"] = orientation
        resp = requests.get(
            "https://api.pexels.com/v1/search",
            params=params,
            headers={"Authorization": key},
            timeout=30,
        )
        resp.raise_for_status()
        photos = []
        for p in resp.json().get("photos", []):
            src = p.get("src") or {}
            url = src.get("large2x") or src.get("large")
            if url:
                photos.append({"id": p.get("id") or url, "url": url, "author": p.get("photographer", "")})
        if photos:
            return photos
    raise RuntimeError(f"Pexels 검색 결과 없음: {query}")


def pexels_photo(query):
    """검색 결과 첫 장 (예전 호출부 호환)."""
    photo = pexels_photos(query, 1)[0]
    img = requests.get(photo["url"], timeout=30)
    img.raise_for_status()
    return img.content, photo["author"]


def _download(url):
    img = requests.get(url, timeout=30)
    img.raise_for_status()
    return img.content


def get_icon(icon_prompt, ref=None):
    """인포그래픽 칸에 넣을 만화풍 그림 하나. ref: 첫 그림 바이트(있으면 같은 그림체로 맞춤).

    결과는 (그림 바이트, 출처 설명). 실패하면 (None, 이유) → render가 이모지로 대신 그린다.
    """
    for r in ([ref, None] if ref else [None]):  # 그림체 맞추기가 안 되면 참고 그림 없이 한 번 더
        try:
            if r:
                parts = [_image_part(r), {"text": ICON_STYLE + ICON_SAME_STYLE + icon_prompt}]
            else:
                parts = [{"text": ICON_STYLE + "Subject: " + icon_prompt}]
            return _gemini(parts, "1:1"), "제미나이"
        except Exception as e:
            print(f"[images] Gemini 그림 실패: {e}")
    if cloudflare_ready():  # 제미나이가 안 되면 무료 Cloudflare (참고 그림은 못 받으니 문장으로 그림체를 맞춤)
        try:
            return cloudflare_image(ICON_STYLE + "Subject: " + icon_prompt), "Cloudflare 무료"
        except Exception as e:
            print(f"[images] Cloudflare 그림 실패: {e}")
    return None, "이모지"


SHEET_STYLE = (  # 2026-11-24 gil: 그림 요금 절감 — 아이콘 10개를 한 줄짜리 시트 2장으로 만들어 잘라 쓴다
    "A sheet of separate cute 3D animated characters, Pixar-like 3D render, "
    "big round expressive eyes and a small friendly face on each object itself, tiny arms, "
    "soft studio lighting, glossy toy-like materials, warm pastel colors. "
    "All characters share exactly the same style and size. Pure plain white background, no shadows on the background, "
    "no frame, no borders, no grid lines. Absolutely no text, no letters, no numbers, no labels, no logos. "
)


def sheet_chunks(n):
    """시트 한 장에 한 줄로 그릴 개수들. 10개 → [5, 5], 7개 → [4, 3].
    (2줄 이상을 한 장에 시키면 제미나이가 줄·칸 수를 마음대로 바꿔서, 한 줄짜리 시트 2장으로 한다)"""
    first = (n + 1) // 2
    return [first, n - first]


def _ink(im):
    """흰 바탕이 아닌 곳을 255로 칠한 흑백 그림 (그림자·살짝 회색인 곳도 포함)."""
    from PIL import ImageOps
    return ImageOps.invert(im.convert("L")).point(lambda v: 255 if v > 18 else 0)


def _runs(profile, min_gap):
    """프로필(칸마다 내용 픽셀 수)에서 내용이 이어진 구간 [(시작, 끝)]. 빈 구간이 min_gap 이상이면 나눈다."""
    runs, start, gap = [], None, 0
    for i, v in enumerate(profile):
        if v > 0:
            if start is None:
                start = i
            end, gap = i, 0
        elif start is not None:
            gap += 1
            if gap >= min_gap:
                runs.append((start, end + 1))
                start = None
    if start is not None:
        runs.append((start, end + 1))
    return runs


def _split_row(sheet, count):
    """한 줄 시트에서 캐릭터 칸(좌표) count개를 찾는다. 캐릭터가 같은 간격으로 놓인다고 보고,
    칸 경계 근처에서 내용이 가장 적은 세로줄(흰 틈, 팔이 닿았으면 가장 얇은 곳)을 경계로 삼는다.
    모서리의 어두운 그림자·잡티는 무시한다. 빈 칸이 있으면 None."""
    from PIL import ImageOps
    ink = ImageOps.invert(sheet.convert("L")).point(lambda v: 255 if v > 60 else 0)
    w, h = sheet.size
    from PIL import ImageDraw
    d = ImageDraw.Draw(ink)  # 가장자리 6픽셀은 비움 (모서리 그림자·잡티)
    d.rectangle([0, 0, w, 6], fill=0); d.rectangle([0, h - 6, w, h], fill=0)
    d.rectangle([0, 0, 6, h], fill=0); d.rectangle([w - 6, 0, w, h], fill=0)
    colp = [sum(1 for y in range(0, h, 2) if ink.getpixel((x, y))) for x in range(w)]
    cell = w / count
    cuts = [0]
    for k in range(1, count):
        lo, hi = int(cell * (k - 0.35)), int(cell * (k + 0.35))
        cuts.append(min(range(lo, hi), key=lambda x: (colp[x], abs(x - cell * k))))
    cuts.append(w)
    rects = []
    for x0, x1 in zip(cuts, cuts[1:]):
        box = ink.crop((x0, 0, x1, h)).getbbox()
        if not box or box[2] - box[0] < cell * 0.2 or box[3] - box[1] < h * 0.06:
            return None
        pad = 6
        rects.append((max(x0, x0 + box[0] - pad), max(0, box[1] - pad), min(x1, x0 + box[2] + pad), min(h, box[3] + pad)))
    return rects


def _one_sheet(prompts, debug_name=None, debug_dir=None):
    """캐릭터 len(prompts)개를 한 줄로 그린 시트 한 장 → 칸마다 정사각 흰 바탕 JPEG 바이트. 못 자르면 전부 None. 한 번 더 시도."""
    from PIL import Image
    n = len(prompts)
    listing = "; ".join(f"{i + 1}) {p}" for i, p in enumerate(prompts))
    prompt = (SHEET_STYLE +
              f"Layout: ONE single horizontal row with exactly {n} characters, left to right, evenly spaced, "
              f"each one separate with wide empty white space between them so none touch or overlap. "
              f"Draw ONLY these {n} characters, no extras, no second row: " + listing)
    for attempt in range(2):
        try:
            sheet = Image.open(io.BytesIO(_gemini([{"text": prompt}], "16:9"))).convert("RGB")
        except Exception as e:
            print(f"[images] Gemini 아이콘 시트 실패: {e}")
            continue
        if debug_dir:
            sheet.save(os.path.join(debug_dir, f"{debug_name}_{attempt + 1}.jpg"), quality=90)
        rects = _split_row(sheet, n)
        if not rects:
            print(f"[images] 시트 칸 수가 {n}개와 안 맞음 (시도 {attempt + 1})")
            continue
        out = []
        for rect in rects:
            cell = sheet.crop(rect)
            side = max(cell.size)  # 정사각 흰 바탕에 올려 render.icon_image가 그대로 다듬게
            sq = Image.new("RGB", (side, side), "white")
            sq.paste(cell, ((side - cell.width) // 2, (side - cell.height) // 2))
            buf = io.BytesIO()
            sq.save(buf, "JPEG", quality=92)
            out.append(buf.getvalue())
        return out
    return [None] * n


def get_icon_sheet(icon_prompts, debug_dir=None):
    """아이콘을 한 줄짜리 시트 2장(제미나이 2번 호출)으로 만들어 칸마다 잘라 돌려준다. 10번 → 2번.

    결과: 항목마다 그림 바이트(JPEG) 또는 None(못 잘랐음 → 호출한 쪽이 그 항목만 따로 만든다).
    debug_dir를 주면 원본 시트를 sheet_1_1.jpg 같은 이름으로 저장(시험용).
    """
    out, start = [], 0
    for k, count in enumerate(sheet_chunks(len(icon_prompts)), 1):
        if count:
            out += _one_sheet(icon_prompts[start:start + count], f"sheet_{k}", debug_dir)
        start += count
    return out


def get_hero(prompt, ref=None):
    """총정리 2번째 카드의 큰 3D 캐릭터 하나 (주인공 가전이 '멈춰!' 하는 모습). 실패하면 (None, 이유)."""
    for r in ([ref, None] if ref else [None]):
        try:
            parts = ([_image_part(r), {"text": "Same 3D character style as the attached image. " + HERO_STYLE + prompt}]
                     if r else [{"text": HERO_STYLE + prompt}])
            return _gemini(parts, "1:1"), "제미나이"
        except Exception as e:
            print(f"[images] Gemini 캐릭터 실패: {e}")
    if cloudflare_ready():
        try:
            return cloudflare_image(HERO_STYLE + prompt), "Cloudflare 무료"
        except Exception as e:
            print(f"[images] Cloudflare 캐릭터 실패: {e}")
    return None, "없음"


PEXELS_CHECKS = 5  # 무료 사진은 최대 5장까지 검수해서 카드와 맞는 것을 고른다


def _check_photo(data, card, intent=""):
    """카드에 쓸 사진이 그 카드 내용과 어울리는지 Claude가 눈으로 본다.
    검수 자체가 안 되면(키 없음·Anthropic 오류) None → 부르는 쪽이 '검수 없이 진행'으로 처리."""
    if not card:
        return None
    try:
        import writer  # Claude 호출은 writer에 모여 있음 (서로 부르는 문제를 피해 여기서 부름)
        verdict = writer.check_photo(data, card.get("title", ""), card.get("lines", ()),
                                     topic=card.get("topic", ""), intent=intent)
        print(f"[images] 사진 검수: {'일치' if verdict.get('match') else '불일치'} — "
              f"사진 속 '{verdict.get('seen', '')}' ({verdict.get('reason', '')})")
        return verdict
    except Exception as e:
        print(f"[images] 사진 검수 실패, 검수 없이 진행: {e}")
        return None


def _pexels_pick(query, card, intent, used, limit=PEXELS_CHECKS):
    """Pexels 후보를 limit장까지 검수해 카드와 맞는 첫 사진을 고른다 → (사진 바이트, 설명).

    used: 이 카드뉴스 세트에서 사진 번호 → True(이미 쓴 사진) / False(앞 카드에서 안 맞아서 버린 사진) 기록.
    한번 버린 사진은 다음 카드에서 다시 Claude에게 묻지 않는다(요금 아끼기). 부르는 쪽이 세트마다 {}를 만들어 계속 넘긴다.
    검수를 못 하거나 끝까지 애매하면 첫 번째로 받은 사진을 쓴다 (카드가 비지 않게).
    """
    used = {} if used is None else used
    try:
        found = pexels_photos(query, count=limit + len(used))  # 앞 카드가 쓴·버린 사진을 빼도 limit장이 남게
    except Exception as e:
        print(f"[images] Pexels 실패: {e}")
        return None, "사진 준비 실패"
    first, checked = None, 0
    for photo in found:
        before = used.get(photo["id"])
        if before is True:  # 다른 카드가 이미 쓴 사진
            continue
        try:
            data = _download(photo["url"])
        except Exception as e:
            print(f"[images] Pexels 사진 받기 실패: {e}")
            continue
        note = f"Pexels ({photo['author']})" if photo["author"] else "Pexels"
        if first is None:
            first = (data, note, photo["id"])
        if before is False:  # 앞 카드에서 이미 '안 맞음'으로 본 사진
            continue
        checked += 1
        verdict = _check_photo(data, card, intent)
        if verdict is None:  # 검수 자체가 안 됨 → 첫 사진으로 진행
            used[photo["id"]] = True
            return first[0], first[1]
        if verdict.get("match"):
            used[photo["id"]] = True
            return data, f"{note} · 일치 확인"
        used[photo["id"]] = False
        if checked >= limit:
            break
    if first:
        used[first[2]] = True
        print(f"[images] Pexels {checked}장 모두 애매 → 첫 사진으로 진행")
        return first[0], first[1]
    return None, "사진 준비 실패"


def get_image(image_prompt, photo_query, scene="", ref=None, card=None, used=None):
    """카드 배경 사진 한 장. 제미나이 생성 → 실패하면 Cloudflare 무료 생성 → 그것도 안 되면 Pexels 무료 사진.

    card: {"title", "lines", "topic"} — 있으면 Pexels 후보를 Claude가 검수해 카드 내용과 맞는 것을 고른다.
    used: 한 카드뉴스 세트에서 쓴·버린 Pexels 사진 기록(dict). 부르는 쪽이 세트마다 {} 하나를 만들어 계속 넘긴다.
    """
    try:
        return gemini_image(image_prompt, scene, ref), "제미나이"
    except Exception as e:
        print(f"[images] Gemini 실패: {e}")
    if ref:  # 같은 세트장 맞추기가 안 되면 세트장 묘사만으로 한 번 더
        try:
            return gemini_image(image_prompt, scene), "제미나이"
        except Exception as e:
            print(f"[images] Gemini 재시도 실패: {e}")
    if cloudflare_ready():
        try:
            return cloudflare_image(STYLE + "Scene: " + (scene or "cozy Korean home kitchen") + " Subject: " + image_prompt), "Cloudflare 무료"
        except Exception as e:
            print(f"[images] Cloudflare 실패: {e}")
    return _pexels_pick(photo_query, card, image_prompt, used)
