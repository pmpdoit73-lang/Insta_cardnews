"""Pexels 대체 사진 고르기 시험 — 네트워크·API 키 없이 돈다.

  python3 tests/test_photo_pick.py
  (또는 python3 -m unittest tests.test_photo_pick)

확인하는 것:
1. 제미나이가 되면 예전처럼 제미나이 사진을 쓰고 Pexels는 부르지 않는다
2. 제미나이가 429로 실패하면 Pexels 여러 장 중 카드와 안 맞는 사진은 거르고 맞는 사진을 고른다
3. 같은 카드뉴스 세트에서 이미 쓴 사진은 다시 쓰지 않고, 앞 카드가 버린 사진은 다시 묻지 않는다
4. 검수를 못 하거나(Anthropic 오류) 5장이 모두 애매하면 첫 사진으로 안전하게 넘어간다 (카드가 비지 않게)
5. 세로 사진이 없으면 방향 조건 없이 한 번 더 찾는다 / 결과가 아예 없으면 '사진 준비 실패'
6. writer.check_photo가 카드 내용을 넣어 Claude에 묻고 결과를 그대로 돌려준다
7. draft가 카드 순서대로 카드 문구를 넘긴다
"""

import base64
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

import images  # noqa: E402
import writer  # noqa: E402

PHOTOS = [
    {"id": 11, "url": "https://pexels.test/11.jpg", "author": "작가A"},
    {"id": 12, "url": "https://pexels.test/12.jpg", "author": "작가B"},
    {"id": 13, "url": "https://pexels.test/13.jpg", "author": "작가C"},
    {"id": 14, "url": "https://pexels.test/14.jpg", "author": "작가D"},
    {"id": 15, "url": "https://pexels.test/15.jpg", "author": "작가E"},
]
CARD = {"title": "바스켓 기름때 불리기", "lines": ["뜨거운 물에 10분", "코팅이 오래가요"], "topic": "에어프라이어 관리법"}


def mismatch(seen="전기오븐", problem="불일치"):
    return {"seen": seen, "match": False, "problem": problem, "reason": f"{seen}이(가) 보임"}


MATCH = {"seen": "에어프라이어 바스켓", "match": True, "problem": "없음", "reason": "카드 내용과 맞음"}


def fake_download(url):
    """사진 바이트 대신 주소를 담아 둔다 (어느 사진이 뽑혔는지 알아보기 쉽게)."""
    return b"JPEG" + url.encode()


def verdict_by_url(mapping):
    """_download가 돌려준 바이트로 사진을 알아보고 정해 둔 검수 결과를 준다."""
    def fake_check(data, title="", lines=(), topic="", intent=""):
        url = data[4:].decode()
        if isinstance(mapping, Exception):
            raise mapping
        return mapping[url]
    return fake_check


def gemini_fail(*a, **kw):
    raise RuntimeError("429 RESOURCE_EXHAUSTED")


class PexelsPickTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"PEXELS_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)
        dl = patch.object(images, "_download", fake_download)
        dl.start()
        self.addCleanup(dl.stop)

    def _check_mock(self, mapping):
        return MagicMock(side_effect=verdict_by_url(mapping))

    def test_gemini_success_keeps_old_path(self):
        """1. 제미나이가 되면 Pexels를 부르지 않는다."""
        with patch.object(images, "gemini_image", return_value=b"GEMINI") as gemini, \
                patch.object(images, "pexels_photos") as pexels:
            data, note = images.get_image("prompt", "query", "scene", card=CARD, used={})
        self.assertEqual((data, note), (b"GEMINI", "제미나이"))
        self.assertEqual(gemini.call_count, 1)
        pexels.assert_not_called()

    def test_gemini_429_picks_matching_photo(self):
        """2. 429 뒤 Pexels 후보 중 안 맞는 11·12번을 거르고 맞는 13번을 고른다."""
        mapping = {p["url"]: mismatch() for p in PHOTOS}
        mapping["https://pexels.test/13.jpg"] = MATCH
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", self._check_mock(mapping)) as check:
            data, note = images.get_image("prompt", "query", "scene", card=CARD, used={})
        self.assertEqual(data, b"JPEGhttps://pexels.test/13.jpg")
        self.assertEqual(note, "Pexels (작가C) · 일치 확인")
        self.assertEqual(check.call_count, 3)  # 11 불일치 → 12 불일치 → 13 일치
        self.assertEqual(check.call_args.kwargs["topic"], CARD["topic"])
        self.assertEqual(check.call_args.args[1], CARD["title"])
        self.assertEqual(check.call_args.args[2], CARD["lines"])
        self.assertEqual(check.call_args.kwargs["intent"], "prompt")  # 그리려던 장면도 같이 넘긴다

    def test_skips_photo_already_used_in_set(self):
        """3. 앞 카드가 쓴 사진은 검수도 하지 않고 건너뛴다."""
        used = {PHOTOS[0]["id"]: True}
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)) as pexels, \
                patch.object(writer, "check_photo", self._check_mock({p["url"]: MATCH for p in PHOTOS})) as check:
            data, note = images.get_image("prompt", "query", "scene", card=CARD, used=used)
        self.assertEqual(data, b"JPEGhttps://pexels.test/12.jpg")
        self.assertEqual(pexels.call_args.kwargs["count"], images.PEXELS_CHECKS + 1)  # 쓴 사진 수만큼 더 받아 둔다
        self.assertEqual(check.call_count, 1)
        self.assertTrue(used[PHOTOS[1]["id"]])

    def test_two_cards_same_set_never_repeat_photo(self):
        """3-2. 세트 안에서 두 카드가 같은 사진을 받지 않고, 버린 사진은 다시 묻지 않는다."""
        used = {}
        mapping = {p["url"]: mismatch() for p in PHOTOS}
        mapping["https://pexels.test/11.jpg"] = MATCH
        check = self._check_mock(mapping)
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", check):
            first, _ = images.get_image("p1", "query", "", card=CARD, used=used)
            second, _ = images.get_image("p2", "query", "", card=CARD, used=used)
        self.assertEqual(first, b"JPEGhttps://pexels.test/11.jpg")
        self.assertNotEqual(second, first)
        self.assertEqual(check.call_count, 5)  # 1번째 1장(일치) + 2번째 4장(11번은 이미 써서 건너뜀)
        self.assertEqual(used[11], True)
        self.assertEqual(used[12], True)  # 애매해서 폴백으로 쓴 사진도 '씀'으로 표시

    def test_second_card_does_not_recheck_rejected_photo(self):
        """3-3. 앞 카드에서 '안 맞음'으로 본 사진은 다음 카드에서 다시 묻지 않는다(요금)."""
        used = {11: False, 12: False}  # 앞 카드가 이미 보고 버린 사진
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", self._check_mock({p["url"]: MATCH for p in PHOTOS})) as check:
            data, _ = images.get_image("prompt", "query", "", card=CARD, used=used)
        self.assertEqual(data, b"JPEGhttps://pexels.test/13.jpg")  # 11·12는 다시 묻지 않고 13부터
        self.assertEqual(check.call_count, 1)

    def test_check_failure_falls_back_to_first_photo(self):
        """4-1. 검수 자체가 안 되면(Anthropic 오류) 첫 사진으로 진행."""
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", self._check_mock(RuntimeError("Anthropic 500"))):
            data, note = images.get_image("prompt", "query", "", card=CARD, used={})
        self.assertEqual(data, b"JPEGhttps://pexels.test/11.jpg")
        self.assertEqual(note, "Pexels (작가A)")

    def test_all_ambiguous_falls_back_to_first_photo(self):
        """4-2. 5장이 모두 애매하면 첫 사진으로 진행 (카드가 비지 않게)."""
        mapping = {p["url"]: mismatch() for p in PHOTOS}
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", self._check_mock(mapping)) as check:
            data, note = images.get_image("prompt", "query", "", card=CARD, used={})
        self.assertEqual(data, b"JPEGhttps://pexels.test/11.jpg")
        self.assertEqual(note, "Pexels (작가A)")
        self.assertEqual(check.call_count, images.PEXELS_CHECKS)

    def test_watermark_photo_rejected(self):
        """2-2. 내용은 맞아도 워터마크가 크면 match=false로 걸러진다."""
        mapping = {p["url"]: mismatch("사진사 로고", "워터마크") for p in PHOTOS}
        mapping["https://pexels.test/12.jpg"] = MATCH
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", self._check_mock(mapping)):
            data, _ = images.get_image("prompt", "query", "", card=CARD, used={})
        self.assertEqual(data, b"JPEGhttps://pexels.test/12.jpg")

    def test_download_failure_tries_next_photo(self):
        """받기가 깨진 사진은 건너뛰고 다음 사진을 쓴다."""
        def flaky(url):
            if url.endswith("11.jpg"):
                raise RuntimeError("timeout")
            return fake_download(url)
        with patch.object(images, "_download", flaky), \
                patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", return_value=list(PHOTOS)), \
                patch.object(writer, "check_photo", self._check_mock({p["url"]: MATCH for p in PHOTOS})):
            data, _ = images.get_image("prompt", "query", "", card=CARD, used={})
        self.assertEqual(data, b"JPEGhttps://pexels.test/12.jpg")

    def test_no_result_is_reported_not_crashed(self):
        """5-2. 결과가 아예 없으면 (None, '사진 준비 실패')."""
        with patch.object(images, "gemini_image", gemini_fail), \
                patch.object(images, "pexels_photos", side_effect=RuntimeError("Pexels 검색 결과 없음")):
            data, note = images.get_image("prompt", "query", "", card=CARD, used={})
        self.assertIsNone(data)
        self.assertEqual(note, "사진 준비 실패")


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class PexelsSearchTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"PEXELS_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)

    def test_portrait_empty_retries_without_orientation(self):
        """5-1. 세로 사진이 없으면 방향 조건 없이 한 번 더 찾는다."""
        calls = []

        def fake_get(url, params=None, headers=None, timeout=None):
            calls.append(dict(params))
            if "orientation" in params:
                return FakeResponse({"photos": []})
            return FakeResponse({"photos": [{"id": 7, "photographer": "작가",
                                             "src": {"large2x": "https://pexels.test/7.jpg"}}]})

        with patch.object(images.requests, "get", fake_get):
            found = images.pexels_photos("air fryer", count=3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].get("orientation"), "portrait")
        self.assertNotIn("orientation", calls[1])
        self.assertEqual(calls[0]["per_page"], 3)
        self.assertEqual(found, [{"id": 7, "url": "https://pexels.test/7.jpg", "author": "작가"}])

    def test_no_key_raises(self):
        with patch.dict(os.environ, {"PEXELS_API_KEY": ""}):
            with self.assertRaises(RuntimeError):
                images.pexels_photos("air fryer")


class FakeMessages:
    def __init__(self, reply, records):
        self.reply, self.records = reply, records

    def create(self, **kwargs):
        self.records.append(kwargs)
        block = type("Block", (), {"type": "text", "text": self.reply})()
        return type("Resp", (), {"stop_reason": "end_turn", "content": [block]})()


class PhotoCheckTest(unittest.TestCase):
    def _client(self, reply, records):
        messages = FakeMessages(reply, records)
        beta = type("Beta", (), {"messages": messages})()

        class Client:
            def __init__(self):
                self.beta = beta

        return Client

    def test_check_photo_sends_card_and_parses_verdict(self):
        """6. check_photo가 카드 내용·사진을 넣어 묻고 결과를 그대로 돌려준다."""
        records = []
        reply = '{"seen": "에어프라이어 바스켓", "match": true, "problem": "없음", "reason": "맞음"}'
        photo = b"\xff\xd8\xff\xe0photo"
        with patch.object(writer.anthropic, "Anthropic", self._client(reply, records)):
            verdict = writer.check_photo(photo, "바스켓 기름때 불리기",
                                         ["뜨거운 물에 10분", "코팅이 오래가요"],
                                         topic="에어프라이어 관리법", intent="a greasy air fryer basket")
        self.assertTrue(verdict["match"])
        self.assertEqual(verdict["problem"], "없음")
        sent = records[0]
        self.assertEqual(sent["model"], writer.MODEL)
        content = sent["messages"][0]["content"]
        self.assertEqual(content[0]["source"]["media_type"], "image/jpeg")
        self.assertEqual(content[0]["source"]["data"], base64.b64encode(photo).decode())
        text = content[1]["text"]
        for piece in ("에어프라이어 관리법", "바스켓 기름때 불리기", "뜨거운 물에 10분", "a greasy air fryer basket"):
            self.assertIn(piece, text)
        self.assertEqual(sent["output_config"]["format"]["schema"], writer.PHOTO_CHECK_SCHEMA)

    def test_refusal_raises_so_caller_can_fall_back(self):
        """6-2. Claude가 검수를 거절하면 예외 → 부르는 쪽이 '검수 없이 진행'."""
        records = []

        class RefusingClient:
            def __init__(self):
                messages = FakeMessages("", records)
                messages.create = lambda **kw: type("Resp", (), {
                    "stop_reason": "refusal", "content": []})()
                self.beta = type("Beta", (), {"messages": messages})()

        with patch.object(writer.anthropic, "Anthropic", RefusingClient):
            with self.assertRaises(RuntimeError):
                writer.check_photo(b"\xff\xd8\xff\xe0photo", "제목", topic="주제")


class PhotoCardsTest(unittest.TestCase):
    def test_card_texts_follow_prompt_order(self):
        """7. 표지 → 팁들 → 경고 순서로 카드 문구를 넘긴다 (프롬프트 순서와 같게)."""
        draft = __import__("draft")
        d = {
            "issue": "에어프라이어 관리법",
            "title": ["기름때 확 줄이는", "에어프라이어 관리법 7"],
            "subtitle": "굽기만 하고 청소는 미루셨죠?",
            "tips": [{"title": "바스켓 불리기", "lines": ["뜨거운 물 10분", "코팅이 오래가요"]},
                     {"title": "트레이 세척", "lines": ["식초 한 큰술", "냄새까지 잡아요"]}],
            "warning": {"title": "이건 절대 하지 마세요", "lines": ["식기세척기 넣지 마세요"]},
        }
        cards = draft._photo_cards(d)
        self.assertEqual(len(cards), 4)  # 표지 + 팁 2 + 경고
        self.assertEqual(cards[0]["title"], "기름때 확 줄이는 / 에어프라이어 관리법 7")
        self.assertEqual(cards[0]["lines"], ["굽기만 하고 청소는 미루셨죠?"])
        self.assertEqual(cards[1]["title"], "바스켓 불리기")
        self.assertEqual(cards[3]["title"], "이건 절대 하지 마세요")
        self.assertTrue(all(c["topic"] == "에어프라이어 관리법" for c in cards))


class FillPhotosWiringTest(unittest.TestCase):
    def test_get_image_gets_each_card_in_prompt_order(self):
        """8. draft가 표지·팁·경고 순서대로 그 카드 문구를 넘기고, 한 세트 안에서 같은 used 기록을 같이 쓴다."""
        import tempfile

        draft = __import__("draft")
        d = {
            "id": "20261129-0700",
            "format": "list",
            "issue": "에어프라이어 관리법",
            "title": ["기름때 확 줄이는", "에어프라이어 관리법 7"],
            "subtitle": "굽기만 하고 청소는 미루셨죠?",
            "cover_image_prompt": "cover scene",
            "scene": "kitchen",
            "photo_query": "air fryer cleaning",
            "tips": [{"title": "바스켓 불리기", "lines": ["뜨거운 물 10분", "코팅이 오래가요"],
                      "image_prompt": "p1"},
                     {"title": "트레이 세척", "lines": ["식초 한 큰술", "냄새까지 잡아요"],
                      "image_prompt": "p2"}],
            "warning": {"title": "이건 절대 하지 마세요", "lines": ["식기세척기 넣지 마세요"],
                        "image_prompt": "pw"},
        }
        fake_image = MagicMock(return_value=(b"JPEG", "Pexels (작가)"))
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(draft, "DRAFT_DIR", Path(tmp)), \
                patch.object(draft.images, "get_image", fake_image):
            (Path(tmp) / d["id"]).mkdir()  # create()가 만들어 두는 초안 폴더
            draft._fill_photos(d)
        calls = fake_image.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["cover scene", "p1", "p2", "pw"])
        self.assertEqual([c.kwargs["card"]["title"] for c in calls],
                         ["기름때 확 줄이는 / 에어프라이어 관리법 7", "바스켓 불리기", "트레이 세척",
                          "이건 절대 하지 마세요"])
        self.assertTrue(all(c.kwargs["used"] is calls[0].kwargs["used"] for c in calls))  # 세트 전체가 같은 기록
        self.assertEqual(d["image_note"], "4장 모두 Pexels (작가)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
