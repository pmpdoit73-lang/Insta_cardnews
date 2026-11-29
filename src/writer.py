"""Claude로 가전·주방 살림 주제를 고르고 카드뉴스 대본·캡션·해시태그·그림 프롬프트를 쓴다.

형식 두 가지:
- 목록형 (write_cards): 표지 + 팁 6~8장 + 경고·저장 유도
- 인포그래픽형 (write_info, 2026-10-30~): 한 장짜리 총정리표(번호 칸 7개 또는 10개) + 저장·주의 카드
- 스킬형 (write_cards(skill=True), 2026-11-12~ 12:00 회차만): 목록형 + 공개 인스타 스킬
  (Jakeschincariol/instagram-agent-skill, MIT) 규칙. 07:00·17:30은 예전 그대로 (gil 요청).
  표지 → 2번 '왜 알아야 할까요'(stake) → 팁 5~6 → 한눈에 정리 → 경고·저장, 표지 6어절,
  캡션 첫 125자에 키워드+숫자, 훅 공식 26개로 첫 화면 문구 3개 → 점수 최고, 마지막 화면 문구(loop_line)
"""

import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

MODEL = "claude-sonnet-5-5"       # 카드뉴스 대본 (2026-11-16 gil: 요금 절감, Opus → Sonnet)
LIGHT_MODEL = "claude-haiku-5-5"  # 댓글 답글·소통 초안·벤치 분석·쓰레드 홍보글 같은 짧은 글
ROOT = Path(__file__).resolve().parent.parent
PERSONA = (ROOT / "prompts" / "persona.md").read_text(encoding="utf-8")
HOOK_FORMULAS = (ROOT / "prompts" / "hook_formulas.md").read_text(encoding="utf-8")  # 스킬형, /ig-reel
SWIPE_FILE = ROOT / "state" / "swipe.json"  # viral.py가 쓰는 '참고 계정에서 터진 게시물' 기록 (/ig-viral)

KINDS = ["가전 꿀팁", "주방 꿀팁", "살림 꿀팁", "가전 소식"]
TITLE_MAX, TIP_TITLE_MAX, LINE_MAX = 12, 10, 20  # 한 줄 최대 글자 수 (넘으면 render가 글씨를 줄임)
TIPS_MIN, TIPS_MAX = 6, 8  # 팁 카드 수. 표지 + 팁 + 마무리 = 8~10장 (인스타·텔레그램 한도 10장)
N_MARK = "{N}"             # 표지 제목의 팁 개수 자리. 코드가 실제 개수로 바꿔 넣는다

LINES = {"type": "array", "items": {"type": "string"}}
TIP_CARD = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": f"팁 제목 2~{TIP_TITLE_MAX}자 (예: '바스켓 기름때 불리기')"},
        "lines": {**LINES, "description": f"설명 정확히 2줄, 한 줄 {LINE_MAX}자 이내. "
                                          "1줄: 방법 + 구체적 숫자(시간·양), 2줄: 이유나 효과"},
        "note": {"type": "string", "description": "꼭 필요한 주의 한 줄(24자 이내), 없으면 빈 문자열"},
        "image_prompt": {"type": "string",
                         "description": "같은 세트장에서 이 카드만 바뀌는 것 영어 묘사 "
                                        "(올려 둔 음식·물건·손 동작). 글자·얼굴 없이"},
    },
    "required": ["title", "lines", "note", "image_prompt"],
    "additionalProperties": False,
}
WARNING_CARD = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": f"경고 제목 {TITLE_MAX}자 이내 (예: '이건 절대 하지 마세요')"},
        "lines": {**LINES, "description": "하지 말아야 할 것과 이유 2~3줄, 한 줄 24자 이내"},
        "image_prompt": {"type": "string", "description": "같은 세트장에 하지 말아야 할 물건들이 놓인 장면 영어 묘사"},
    },
    "required": ["title", "lines", "image_prompt"],
    "additionalProperties": False,
}
SCRIPT = {
    "type": "object",
    "properties": {
        "title": {**LINES, "description": f"표지 제목 정확히 2줄, 한 줄 {TITLE_MAX}자 이내. "
                                          f"둘째 줄 끝에 개수 자리 {N_MARK} (예: '기름때 확 줄이는' / "
                                          f"'에어프라이어 관리법 {N_MARK}')"},
        "highlight": {"type": "string", "description": "title 안에 그대로 들어 있는 강조할 말 (2~7자, {N} 제외)"},
        "subtitle": {"type": "string", "description": "표지 부제 한 줄 18자 이내, 공감형 (예: '굽기만 하고 청소는 미루셨죠?')"},
        "scene": {"type": "string",
                  "description": "모든 카드가 같이 쓸 세트장 영어 묘사: 주인공 가전 1개 + 밝은 한국 가정 주방 "
                                 "(조리대 재질, 소품, 창가 햇살). 모든 사진이 이 장면을 그대로 씀"},
        "cover_image_prompt": {"type": "string", "description": "표지 사진: 세트장에서 주인공 가전이 돋보이는 장면 영어 묘사"},
        "tips": {"type": "array", "items": TIP_CARD,
                 "description": f"팁 카드 {TIPS_MIN}~{TIPS_MAX}장. 서로 다른 활용법·관리법"},
        "warning": WARNING_CARD,
        "save_line": {"type": "string", "description": "저장 유도 한 줄 20자 이내 (예: '저장해두고 청소할 때 꺼내보세요')"},
        "caption": {"type": "string",
                    "description": "인스타 캡션. 첫 줄은 사람들이 검색할 키워드(예: '에어프라이어 청소법')를 "
                                   "글자 그대로 넣은 1인칭 고백·공감 한 문장 + 이모지 1개 "
                                   "(예: '에어프라이어 청소법, 1년 동안 물로만 헹궜어요 😅'), 이어서 3~5줄 요약, "
                                   "'저장해두고 ~할 때 꺼내보세요, 필요한 가족·친구에게 공유해 주세요' 같은 저장·공유 한 줄, "
                                   "마지막에 누구나 답할 질문 한 줄. 해시태그 제외"},
        "hook": {"type": "string",
                 "description": "릴스 첫 화면 맨 위에 크게 뜰 질문형·손해 회피형 한 줄 16자 이내 "
                                "(예: '에어프라이어, 이거 모르면 손해', '밥솥 청소 아직도 물로만?')"},
        "hashtags": {**LINES, "description": "해시태그 3~5개, # 포함. 주제에 딱 맞는 것만 (예: #에어프라이어 #에어프라이어청소 #살림꿀팁). 너무 넓은 태그(#일상 #좋아요)는 쓰지 마"},
        "photo_query": {"type": "string", "description": "무료 사진 검색용 영어 키워드 2~3단어"},
    },
    "required": ["title", "highlight", "subtitle", "scene", "cover_image_prompt", "tips", "warning",
                 "save_line", "caption", "hook", "hashtags", "photo_query"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {
        "issue": {"type": "string", "description": "고른 주제 한 줄 ('에어프라이어 관리법', '전기밥솥 숨은 활용법' 처럼)"},
        "kind": {"type": "string", "enum": KINDS, "description": "표지 라벨"},
        "angle": {"type": "string", "description": "왜 골랐는지, 지금 계절·살림과 어떻게 이었는지 한 줄"},
        **SCRIPT["properties"],
    },
    "required": ["issue", "kind", "angle", *SCRIPT["required"]],
    "additionalProperties": False,
}


def _trend_text(trends):
    if not trends:
        return "(오늘은 기사를 못 가져왔어. 아래 지침대로 계절 꿀팁을 골라.)"
    lines = []
    for source, titles in trends.items():
        lines.append(f"## {source}")
        lines.extend(f"- {t}" for t in titles)
    return "\n".join(lines)


RULES = (
    "## 형식: 목록형 카드뉴스 (가전·도구 하나 × 활용법·관리법 여러 개)\n"
    f"- 표지 title은 정확히 2줄, 한 줄 {TITLE_MAX}자 이내. 공식: [이득] + [가전 이름] + [활용법·관리법 {N_MARK}].\n"
    f"  개수 숫자는 직접 쓰지 말고 {N_MARK}로 둬 (코드가 실제 팁 개수로 바꿈).\n"
    "- subtitle은 보는 사람이 '내 얘기네' 할 공감 한 줄.\n"
    f"- 팁은 {TIPS_MIN}~{TIPS_MAX}개. 제목은 짧게, 설명은 정확히 2줄(한 줄 {LINE_MAX}자 이내):\n"
    "  1줄 = 방법 + 구체적인 숫자(2분, 20초, 1큰술), 2줄 = 왜 좋은지·효과. 위험할 수 있으면 note에 주의 한 줄.\n"
    "- warning은 '이건 절대 ~하지 마세요' 식으로 하지 말아야 할 것과 이유.\n"
    "- save_line은 '저장해두고 ~할 때 꺼내보세요' 식으로 다시 볼 상황을 짚어.\n"
    "- highlight는 title 안에 글자 그대로 들어 있어야 해.\n"
    "- 시간·온도·양은 널리 알려진 방법만. 숫자를 지어내지 마.\n"
    "- 위험한 방법(전자레인지에 금속, 세제 섞기, 전원 켠 채 손대기)은 절대 권하지 마.\n"
    "- 사진: scene 하나를 모든 카드가 함께 써(같은 가전, 같은 조리대, 같은 햇살). "
    "image_prompt에는 그 카드에서 바뀌는 것(음식·물건·손)만 써. 글자·간판·얼굴이 나오지 않게."
)


def fill_count(post):
    """표지 제목의 {N}을 실제 팁(인포그래픽형은 항목) 개수로 바꾼다 (제목 숫자와 개수가 어긋나지 않게)."""
    n = str(len(post.get("tips") or post.get("items") or []))
    post["title"] = [ln.replace(N_MARK, n) for ln in post.get("title", [])]
    return post


def write_cards(trends, recent_issues=(), external=None, skill=False):
    """trends: {출처: [제목...]}, recent_issues: 최근에 다룬·거절한 이슈(중복 방지).
    skill=True면 스킬형(12:00 회차) 규칙·형식으로 쓴다."""
    recent = "\n".join(f"- {r}" for r in recent_issues) or "(없음)"
    today = datetime.now(timezone(timedelta(hours=9)))
    user_msg = (
        f"오늘은 {today:%Y년 %m월 %d일}이야. 아래는 최근 가전·주방 관련 기사 목록이야.\n\n"
        f"{_trend_text(trends)}\n\n"
        f"최근에 이미 다뤘거나 거절된 주제 (같은 가전·같은 요령은 피해서 골라):\n{recent}\n\n"
        "1. 계정 소개(주방의 질을 높이는 가성비 가전·쿠팡 꿀템)에 딱 맞는 주제 하나를 골라.\n"
        "   - 기사 중에 가전을 쓰는 사람이 꼭 알아야 할 소식(리콜, 전기요금, 쓸모 있는 신기능)이 있으면 '가전 소식'\n"
        "   - 아니면 '이거 몰랐으면 손해' 싶은 꿀팁을 골라 '가전 꿀팁'·'주방 꿀팁'·'살림 꿀팁' 중 하나로.\n"
        "     지금 계절에 맞으면 더 좋아 (예: 가을·겨울엔 김장, 가습기, 전기요금, 난방 가전).\n"
        "   - 누구나 아는 뻔한 얘기보다 '나만 몰랐네' 싶은 구체적인 요령을 골라. kind에 종류를 적어.\n"
        "   - 가전·도구 하나를 정해 '활용법'·'관리법'·'청소법'처럼 여러 요령을 묶을 수 있는 주제가 좋아.\n"
        "2. 그 주제로 목록형 카드뉴스 대본, 캡션, 해시태그, 사진 프롬프트를 만들어.\n"
        + (SKILL_RULES + _hook_text() if skill else RULES) + _external_text(external)
    )
    if skill:
        return fill_count(_checked(user_msg, SKILL_SCHEMA, skill_problems))
    return fill_count(_checked(user_msg, SCHEMA))


def rewrite_cards(d, skill=False):
    """같은 주제로 대본만 새로 쓴다."""
    user_msg = (
        f"주제: {d['issue']}\n종류: {d['kind']}\n시선: {d.get('angle', '')}\n\n"
        f"지난번 표지 제목: {' / '.join(d['title'])}\n\n"
        "같은 주제로 목록형 카드뉴스 대본을 다시 써 줘. 지난번 표지와 다른 각도로 시작해.\n"
        + (SKILL_RULES + _hook_text() if skill else RULES)
    )
    if skill:
        return fill_count(_checked(user_msg, SKILL_SCRIPT, skill_problems))
    return fill_count(_checked(user_msg, SCRIPT))


def problems(post):
    """대본이 카드 규칙에 맞는지 검사. 문제 목록(없으면 빈 목록)."""
    errs = []
    title, tips = post.get("title", []), post.get("tips", [])
    if len(title) != 2:
        errs.append("표지 title이 2줄이 아님")
    if N_MARK not in "".join(title):
        errs.append(f"표지 title에 개수 자리 {N_MARK}가 없음")
    if not TIPS_MIN <= len(tips) <= TIPS_MAX:
        errs.append(f"팁이 {TIPS_MIN}~{TIPS_MAX}개가 아님 ({len(tips)}개)")
    if post.get("highlight") and post["highlight"] not in "".join(title):
        errs.append("표지 highlight가 제목 안에 없음")
    for i, t in enumerate(tips, 1):
        if len(t.get("lines", [])) != 2:
            errs.append(f"팁 {i}번 설명이 2줄이 아님")
    if not 2 <= len(post.get("warning", {}).get("lines", [])) <= 3:
        errs.append("warning 설명이 2~3줄이 아님")
    long = [ln for ln in title if len(ln.replace(N_MARK, "8")) > TITLE_MAX + 2]
    long += [t["title"] for t in tips if len(t.get("title", "")) > TIP_TITLE_MAX + 2]
    long += [ln for t in tips for ln in t.get("lines", []) if len(ln) > LINE_MAX + 3]
    if long:
        errs.append("너무 긴 줄: " + ", ".join(long))
    return errs


def _checked(user_msg, schema, check=None):
    check = check or problems
    post = _ask(user_msg, schema)
    errs = check(post)
    if errs:  # 규칙을 어기면 한 번 더 쓰게 한다
        print(f"[writer] 규칙 위반 → 다시 씀: {errs}")
        try:  # 자기 규칙 위반도 기록 (주간 '고칠 점'에서 반복되면 코드로 막자고 제안)
            import observer
            observer.log("rule", "; ".join(errs))
        except Exception:
            pass
        post = _ask(user_msg + "\n\n주의: 지난번 대본은 이 규칙을 어겼어. 고쳐서 다시 써: " + "; ".join(errs), schema)
        errs = check(post)
        if errs:
            print(f"[writer] 두 번째도 규칙 위반 (그대로 진행, render가 글씨 크기로 맞춤): {errs}")
    return post


def _ask(user_msg, schema, system=None, model=None):
    model = model or MODEL
    extra = {}
    if model != LIGHT_MODEL:  # Haiku는 서버 쪽 대체 모델(fallbacks)을 지원하지 않음
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        system=system or PERSONA,
        messages=[{"role": "user", "content": user_msg}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        **extra,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude가 이번 글쓰기를 거절했어요.")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def _external_text(external):
    """gil이 보내 줄 벤치마킹 카드뉴스 분석 (나중에 추가). 없으면 빈 문자열."""
    if not external:
        return ""
    parts = [f"- {x.get('why_it_works', '')} / 형식: {' / '.join(x.get('format_rules', []))}"
             for x in external[-6:]]
    return ("\n\n## 벤치마킹: gil이 고른 인기 카드뉴스의 형식 (가장 중요)\n" + "\n".join(parts)
            + "\n형식만 따라 하고 내용·문장은 절대 베끼지 마.")


# ---------- 사진 검수 (2026-11-29: 제미나이 한도 초과로 Pexels 사진을 쓸 때 카드와 맞는 사진만 넣기) ----------

PHOTO_CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "seen": {"type": "string", "description": "사진에 보이는 것을 한국어로 짧게 (예: 식탁 위 에어프라이어 바스켓)"},
        "match": {"type": "boolean",
                  "description": "이 카드의 배경으로 그대로 써도 되면 true. 주인공 물건·상황이 다르거나 카드와 상관없으면 false"},
        "problem": {"type": "string", "enum": ["없음", "불일치", "워터마크", "글자", "깨진 사진"],
                    "description": "가장 큰 문제 하나. 문제가 없으면 '없음'"},
        "reason": {"type": "string", "description": "그렇게 판단한 이유 한 줄 (한국어)"},
    },
    "required": ["seen", "match", "problem", "reason"],
    "additionalProperties": False,
}


def check_photo(image_bytes, title="", lines=(), topic="", intent=""):
    """카드에 얹을 사진이 그 카드 내용과 어울리는지 Claude가 눈으로 검수한다.

    결과: {seen, match, problem, reason}. 검수 자체가 안 되면 예외를 그대로 올린다(부르는 쪽이 '검수 없이 진행'으로 처리).
    title·lines·topic: 그 카드의 주제·제목·본문. intent: 원래 그리려던 장면(영어 image_prompt, 참고용).
    """
    head = image_bytes[:12]
    media = ("image/png" if head[:4] == b"\x89PNG" else "image/webp" if head[8:12] == b"WEBP"
             else "image/gif" if head[:3] == b"GIF" else "image/jpeg")
    card = []
    if topic:
        card.append(f"주제: {topic}")
    if title:
        card.append(f"제목: {title}")
    if lines:
        card.append("본문:\n" + "\n".join(f"- {ln}" for ln in lines))
    client = anthropic.Anthropic()
    extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"} if MODEL != LIGHT_MODEL else {}
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media,
                                         "data": base64.b64encode(image_bytes).decode()}},
            {"type": "text", "text": (
                "이 사진은 인스타그램 카드뉴스 한 장의 배경으로 쓸 무료 사진(Pexels)이야. "
                "이 카드에 올렸을 때 이상하지 않은지 깐깐하게 검수해 줘.\n"
                "카드 내용:\n" + "\n".join(card) + "\n\n"
                + (f"원래 그리려던 장면(영어 설명, 참고만): {intent}\n\n" if intent else "")
                + "규칙: 사진의 주인공(물건·상황)이 카드 내용과 맞아야 match=true. "
                "비슷하지만 다른 물건이거나(예: 에어프라이어 카드에 전기오븐, 밥솥 카드에 냄비) "
                "카드와 상관없는 장면이면 false. 물건이 아주 작거나 잘려서 무엇인지 알아보기 어려워도 false. "
                "워터마크·로고·읽히는 글자가 크게 있으면 problem은 '워터마크'(글자가 문제면 '글자'), "
                "깨지거나 잘린 사진이면 '깨진 사진'. 분위기·구도·색감·화질은 따지지 마 "
                "(카드 글씨는 우리가 위에 얹어).")},
        ]}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": PHOTO_CHECK_SCHEMA}},
        **extra,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude가 사진 검수를 거절했어요.")
    return json.loads(next(b.text for b in response.content if b.type == "text"))


# ---------- 인포그래픽형 (한 장짜리 총정리표, 2026-10-30 gil 요청) ----------

INFO_SIZES = (10, 7)  # 항목 수. 칸 = 항목 + '저장!' 칸 + '체크' 칸 → 3열 × 4줄(12칸) 또는 3열 × 3줄(9칸)
INFO_NAME_MAX, INFO_BADGE_MAX, INFO_HINT_MAX = 7, 7, 12
INFO_NINE = 9  # 홀수 날 디자인(C안, 크림 3x3 그리드)은 항목 정확히 9개 (2026-11-24 gil)

INFO_ITEM = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": f"항목 이름 {INFO_NAME_MAX}자 이내 (예: '달걀', '면 티셔츠', '전기장판')"},
        "badge": {"type": "string",
                  "description": f"칸에 크게 들어갈 핵심 숫자·답 {INFO_BADGE_MAX}자 이내 (예: '냉장 3주', '40도', '월 6천원', 'O 가능')"},
        "hint": {"type": "string",
                 "description": f"이름 밑 괄호 안에 들어갈 짧은 설명 {INFO_HINT_MAX}자 이내, 괄호는 쓰지 마 "
                                "(예: '내열 표시 확인', '개봉 후 3일'). 홀수 날 9칸 디자인에서 씀"},
        "detail": {"type": "string", "description": "캡션에 쓸 한 줄 설명 30자 이내 (방법·이유)"},
        "emoji": {"type": "string", "description": "이 항목을 나타내는 이모지 1개 (그림이 안 나올 때 대신 씀)"},
        "icon_prompt": {"type": "string",
                        "description": "이 항목 그림의 영어 묘사: 물건 하나만 (예: 'a carton of fresh eggs'). 글자·얼굴 없이"},
    },
    "required": ["name", "badge", "hint", "detail", "emoji", "icon_prompt"],
    "additionalProperties": False,
}
INFO_SCRIPT = {
    "type": "object",
    "properties": {
        "top_badge": {"type": "string", "description": "맨 위 저장 배지 14자 이내 (예: '장보기 전 저장하세요!')"},
        "title": {**LINES, "description": f"큰 제목 정확히 2줄, 한 줄 {TITLE_MAX}자 이내. 1줄: 상황·공감, "
                                          f"2줄: 대상 + 총정리 {N_MARK} (예: '버리기 아까운 식재료' / '냉장 보관기한 {N_MARK}')"},
        "highlight": {"type": "string", "description": "title 2줄 안에 그대로 들어 있는 강조할 말 (2~8자, {N} 제외)"},
        "basis": {"type": "string",
                  "description": "기준 한 줄 30자 이내: 무엇을 기준으로 정리했는지 (예: '식약처 권장 기준 · 개봉 전 냉장')"},
        "items": {"type": "array", "items": INFO_ITEM,
                  "description": "총정리표 항목 (아래 규칙에 적힌 개수). 같은 기준으로 비교되는 것끼리"},
        "save_tile": {**LINES, "description": "가운데 '저장!' 칸 위에 들어갈 2줄, 한 줄 7자 이내 (예: '장볼 때' / '꺼내 보는 표')"},
        "check": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "마지막 체크 칸 제목 8자 이내 (예: '보관 전 체크')"},
                "lines": {**LINES, "description": "주의 한두 줄, 한 줄 10자 이내"},
            },
            "required": ["title", "lines"],
            "additionalProperties": False,
        },
        "footer_line": {"type": "string", "description": "맨 아래 저장 유도 한 줄 22자 이내 (예: '저장해두고 장보기 전 꺼내보세요')"},
        "footer_highlight": {"type": "string", "description": "footer_line 안에 그대로 들어 있는 강조할 말 (2~8자)"},
        "warning": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": f"둘째 장 경고 제목 {TITLE_MAX}자 이내 (예: '이건 절대 하지 마세요')"},
                "lines": {**LINES, "description": "하지 말아야 할 것과 이유 2~3줄, 한 줄 24자 이내"},
            },
            "required": ["title", "lines"],
            "additionalProperties": False,
        },
        "save_line": {"type": "string", "description": "둘째 장 저장 유도 한 줄 20자 이내"},
        "caption": {"type": "string",
                    "description": "인스타 캡션. 첫 줄은 사람들이 검색할 키워드(예: '식재료 보관기한')를 글자 그대로 넣은 "
                                   "1인칭 공감 한 문장 + 이모지 1개, 빈 줄, "
                                   "'~ 정리했어요' 한두 줄, 빈 줄, 항목을 한 줄에 하나씩 '이름: 핵심(badge) · 한 줄 설명' 으로 "
                                   "전부 다시 적기, 빈 줄, 기준·주의 한 줄, '저장해두고 ~할 때 꺼내보세요, 필요한 가족·친구에게 "
                                   "공유해 주세요' 같은 저장·공유 한 줄, 마지막에 누구나 답할 질문 한 줄. 해시태그 제외"},
        "hashtags": {**LINES, "description": "해시태그 3~5개, # 포함. 주제에 딱 맞는 것만 (예: #에어프라이어 #에어프라이어청소 #살림꿀팁). 너무 넓은 태그(#일상 #좋아요)는 쓰지 마"},
    },
    "required": ["top_badge", "title", "highlight", "basis", "items", "save_tile", "check", "footer_line",
                 "footer_highlight", "warning", "save_line", "caption", "hashtags"],
    "additionalProperties": False,
}
INFO_SCHEMA = {
    "type": "object",
    "properties": {
        "issue": {"type": "string", "description": "고른 주제 한 줄 ('냉장고 식재료 보관기한 총정리' 처럼)"},
        "kind": {"type": "string", "enum": KINDS, "description": "종류"},
        "angle": {"type": "string", "description": "왜 골랐는지, 지금 계절·살림과 어떻게 이었는지 한 줄"},
        **INFO_SCRIPT["properties"],
    },
    "required": ["issue", "kind", "angle", *INFO_SCRIPT["required"]],
    "additionalProperties": False,
}


def info_rules(nine=False):
    count = ("- items는 정확히 9개 (3x3 그리드 디자인). " if nine else "- items는 정확히 10개 (주제가 좁으면 7개). ")
    head = (
    "## 형식: 인포그래픽형 '한 장짜리 총정리표' (저장해 두고 다시 꺼내 보는 자료)\n"
    "- 주제는 같은 기준으로 여러 개를 비교·정리할 수 있는 것: 식재료별 보관기한, 얼룩별 지우는 법, "
    "용기별 전자레인지 가능 여부, 세탁기호, 가전 교체 주기, 계절 가전 전기요금 같은 것. "
    "'OO 활용법'처럼 한 가전의 요령 모음은 목록형이 하니까 피해.\n"
    )
    return head + count + (
    f"모든 항목의 badge는 같은 기준의 숫자·답이어야 해 "
    f"(보관기한이면 전부 기간, 온도면 전부 온도). 이름 {INFO_NAME_MAX}자, badge {INFO_BADGE_MAX}자 이내, hint {INFO_HINT_MAX}자 이내(이름 밑 괄호 설명).\n"
    f"- title 2줄, 한 줄 {TITLE_MAX}자 이내. 개수 숫자는 직접 쓰지 말고 {N_MARK}로 둬 (코드가 실제 개수로 바꿈).\n"
    "- basis에는 무엇을 기준으로 했는지 써서 믿을 만한 자료로 보이게 해 (예: '식약처 권장 기준', '제품 설명서 기준').\n"
    "- 숫자는 널리 알려진 값만. 모르는 값은 지어내지 말고 그 항목을 빼고 다른 항목을 골라.\n"
    "- 위험한 방법(전자레인지에 금속, 세제 섞기)은 절대 권하지 마.\n"
    "- icon_prompt는 물건 하나만 영어로 짧게 (그림 스타일은 코드가 정함). 글자·얼굴이 나오지 않게.\n"
    "- highlight는 title 안에, footer_highlight는 footer_line 안에 글자 그대로 들어 있어야 해."
)


def normalize_info(post, nine=False):
    """항목 수를 10개 또는 7개(홀수 날 9칸 디자인은 9개)로 맞춘다 (칸이 3열로 꽉 차게). 넘치면 뒤에서 자른다."""
    items = post.get("items", [])
    for n in ((INFO_NINE,) if nine else INFO_SIZES):
        if len(items) >= n:
            post["items"] = items[:n]
            break
    return fill_count(post)


def info_problems(post, nine=False):
    errs = []
    title, items = post.get("title", []), post.get("items", [])
    if len(title) != 2:
        errs.append("title이 2줄이 아님")
    if N_MARK not in "".join(title):
        errs.append(f"title에 개수 자리 {N_MARK}가 없음")
    if len(items) not in ((INFO_NINE,) if nine else INFO_SIZES):
        errs.append(f"items가 {'9개' if nine else '10개(또는 7개)'}가 아님 ({len(items)}개)")
    if post.get("highlight") and post["highlight"] not in "".join(title):
        errs.append("highlight가 title 안에 없음")
    if post.get("footer_highlight") and post["footer_highlight"] not in post.get("footer_line", ""):
        errs.append("footer_highlight가 footer_line 안에 없음")
    if len(post.get("save_tile", [])) != 2:
        errs.append("save_tile이 2줄이 아님")
    if not 2 <= len(post.get("warning", {}).get("lines", [])) <= 3:
        errs.append("warning 설명이 2~3줄이 아님")
    long = [ln for ln in title if len(ln.replace(N_MARK, "10")) > TITLE_MAX + 2]
    long += [x["name"] for x in items if len(x.get("name", "")) > INFO_NAME_MAX + 2]
    long += [x["badge"] for x in items if len(x.get("badge", "")) > INFO_BADGE_MAX + 2]
    long += [x["hint"] for x in items if len(x.get("hint", "")) > INFO_HINT_MAX + 3]
    if long:
        errs.append("너무 긴 글: " + ", ".join(long))
    return errs


def write_info(trends, recent_issues=(), nine=False):
    """인포그래픽형 총정리표 대본. trends·recent_issues는 write_cards와 같다."""
    recent = "\n".join(f"- {r}" for r in recent_issues) or "(없음)"
    today = datetime.now(timezone(timedelta(hours=9)))
    user_msg = (
        f"오늘은 {today:%Y년 %m월 %d일}이야. 아래는 최근 가전·주방 관련 기사 목록이야.\n\n"
        f"{_trend_text(trends)}\n\n"
        f"최근에 이미 다뤘거나 거절된 주제 (겹치지 않게 골라):\n{recent}\n\n"
        "1. 계정 소개(주방의 질을 높이는 가성비 가전·살림 꿀팁)에 맞고, 주부·자취생이 '이거 저장해 둬야겠다' 할 "
        "총정리표 주제 하나를 골라. 지금 계절에 맞으면 더 좋아. kind에 종류를 적어.\n"
        "2. 그 주제로 한 장짜리 총정리표 대본, 둘째 장(주의·저장) 문구, 캡션, 해시태그, 그림 프롬프트를 만들어.\n"
        + info_rules(nine)
    )
    return normalize_info(_checked(user_msg, INFO_SCHEMA, lambda p: info_problems(p, nine)), nine)


def rewrite_info(d, nine=False):
    """같은 주제로 총정리표 대본만 새로 쓴다."""
    user_msg = (
        f"주제: {d['issue']}\n종류: {d['kind']}\n시선: {d.get('angle', '')}\n\n"
        f"지난번 제목: {' / '.join(d['title'])}\n\n"
        "같은 주제로 총정리표 대본을 다시 써 줘. 제목은 다른 각도로.\n" + info_rules(nine)
    )
    return normalize_info(_checked(user_msg, INFO_SCRIPT, lambda p: info_problems(p, nine)), nine)


# ---------- 스킬형 (2026-11-12 gil 요청, 12:00 회차만) ----------
# 공개 스킬 Jakeschincariol/instagram-agent-skill (MIT)의 ig-carousel·ig-reel·ig-caption 규칙을 옮김.
# 목록형 대본에 필드 몇 개를 더하고(stake, loop_line, hook_options, hook_formula) 규칙 검사를 더한다.

SKILL_TIPS_MIN, SKILL_TIPS_MAX = 5, 6  # 표지 + 왜 + 팁 + 정리 + 마무리 = 9~10장 (텔레그램 묶음 한도 10장)
COVER_WORDS = 6                        # 표지 제목 2줄 합쳐 최대 어절 수 (개수 숫자 빼고)
PEEK = 125                             # 인스타 피드에서 '더보기' 전에 보이는 캡션 글자 수

SKILL_FIELDS = {
    "stake": {
        "type": "object",
        "description": "2번 카드: 이걸 모르면 생기는 손해. 이 카드만 봐도 이해되게",
        "properties": {
            "title": {"type": "string", "description": f"큰 제목 {TITLE_MAX}자 이내 (예: '이거 모르면 손해예요')"},
            "lines": {**LINES, "description": "왜 중요한지 1~2줄, 한 줄 22자 이내. 구체적 손해·숫자"},
        },
        "required": ["title", "lines"],
        "additionalProperties": False,
    },
    "hook_options": {
        "type": "array",
        "description": "릴스 첫 화면 문구 후보 정확히 3개. 훅 공식 목록에서 서로 다른 공식 3개로",
        "items": {
            "type": "object",
            "properties": {
                "formula": {"type": "integer", "description": "훅 공식 번호 1~27"},
                "text": {"type": "string", "description": "화면 문구 16자 이내 (27번 '왜?' 질문형만 22자까지)"},
                "score": {"type": "integer",
                          "description": "0~100. 구체성(숫자·가전 이름)·손해/이득의 크기·2초 안에 읽히는지로 매긴 점수"},
            },
            "required": ["formula", "text", "score"],
            "additionalProperties": False,
        },
    },
    "hook_formula": {"type": "integer", "description": "고른 hook의 공식 번호"},
    "loop_line": {"type": "string",
                  "description": "릴스 마지막 화면 맨 위 문구 16자 이내. hook의 핵심 낱말을 그대로 다시 써서 "
                                 "처음으로 돌아가게 (hook '에어프라이어, 이거 모르면 손해' → '이제 에어프라이어 손해 끝')"},
}


def _skill_schema(base):
    props = dict(base["properties"])
    props.update(SKILL_FIELDS)
    props["hook"] = {"type": "string",
                     "description": "hook_options 중 점수가 가장 높은 것의 text를 글자 그대로 (릴스 첫 화면 맨 위)"}
    props["tips"] = {**props["tips"], "description": f"팁 카드 {SKILL_TIPS_MIN}~{SKILL_TIPS_MAX}장. 서로 다른 활용법·관리법"}
    props["save_line"] = {"type": "string",
                          "description": "마지막 카드 보내기 유도 한 줄 20자 이내 (예: '자취 시작한 친구한테 보내주세요')"}
    props["caption"] = {**props["caption"],
                        "description": props["caption"]["description"]
                        + f". 첫 줄은 40자 이내, 첫 {PEEK}자(더보기 전) 안에 키워드와 숫자(개수·시간·양)"}
    return {**base, "properties": props, "required": [*base["required"], *SKILL_FIELDS]}


SKILL_SCRIPT = _skill_schema(SCRIPT)
SKILL_SCHEMA = _skill_schema(SCHEMA)

SKILL_RULES = (
    RULES.replace(f"- 팁은 {TIPS_MIN}~{TIPS_MAX}개.", f"- 팁은 {SKILL_TIPS_MIN}~{SKILL_TIPS_MAX}개.")
    + "\n\n## 추가 규칙 (인스타 스킬형)\n"
    f"- 표지는 짧고 크게: title 2줄을 합쳐 {COVER_WORDS}어절 이내, 개수 숫자 빼고 (표지가 결과의 80%를 정해).\n"
    "- stake는 2번 카드. 표지 다음에 '이걸 왜 알아야 하는지'를 구체적인 손해·숫자로. "
    "이 카드만 봐도 이해되게 써 (인스타가 2번 카드부터 다시 보여 주기도 해).\n"
    "- 끝에서 두 번째 '한눈에 정리' 카드는 코드가 팁 제목으로 만들어. 그래서 팁 제목은 따로 읽어도 뜻이 통하게.\n"
    "- 릴스 첫 화면 문구(hook): 아래 훅 공식 중 이 주제에 맞는 서로 다른 공식 3개로 hook_options를 쓰고 "
    "점수를 매긴 뒤, 가장 높은 것을 hook에 글자 그대로 넣어. 첫 화면은 2초 안에 읽혀야 해.\n"
    "- loop_line은 hook의 핵심 낱말을 그대로 다시 써서, 영상이 처음으로 돌아갈 때 자연스럽게 이어지게.\n"
    f"- 캡션 첫 줄은 짧게(40자 이내). 첫 {PEEK}자 안에 검색 키워드와 숫자가 보여야 해 (그 뒤는 '더보기'로 숨겨짐).\n"
    "\n## 추가 규칙 (보내기·3초, 2026-11-20 viral-instagram-reels 스킬)\n"
    "- 새 사람에게 퍼지는 가장 큰 신호는 'DM으로 친구에게 보내기'야 (좋아요보다 몇 배 커). 그래서 (위의 save_line 규칙 대신) save_line은 "
    "'OO하는 친구한테 보내주세요'처럼 이걸 꼭 봐야 할 한 사람(상황)을 떠올리게 써. '팔로우' 부탁은 쓰지 마.\n"
    "- 캡션에도 같은 보내기 한 줄을 넣어 ('~하는 가족·친구에게 보내주세요').\n"
    "- 첫 3초가 갈림길: hook은 인사·소개('안녕하세요', '오늘은') 없이 바로 구체적인 손해·숫자·결과로. "
    "끝까지 보면 얻는 것(결과)을 미리 살짝 보여 줘.\n"
    "- 소리를 끄고 봐도 다 통하게: 화면 글씨만으로 이해돼야 해.\n"
    "- 우리를 처음 보는 사람 기준으로 써. '지난번에', '저번 영상' 같은 말 금지.\n"
    "- 캡션 첫 줄의 검색 키워드(가전 이름+고민)를 표지 제목에도 같은 낱말로 넣어 (화면 글씨도 검색에 잡힘).\n"
    "\n## 추가 규칙 ('왜?' 질문형, 2026-11-23 @hea_lthyfriends 벤치마킹: 평소 3~5배 터진 릴스가 모두 이 모양)\n"
    "- 주제는 누구나 겪지만 이유는 모르는 주방·살림 '왜?'로 골라 (예: 남은 치킨 데우면 왜 눅눅해져요?, "
    "욕실 분홍 물때는 왜 자꾸 생겨요?, 밥솥 밥은 왜 노랗게 변해요?). 관리법 목록은 그 답으로 이어지게.\n"
    "- hook_options 3개 중 하나는 반드시 27번 '왜? 말풍선' 공식으로, 물음표로 끝나게. 점수가 비슷하면 27번을 hook으로.\n"
    "- hook은 시청자가 댓글로 묻는 말투 (예: '남은 치킨 데우면 왜 눅눅해져요?'). 영상 첫 화면에 흰 말풍선으로 나가.\n"
    "- stake(2번 카드)는 '왜 그런지' 원리를 한 줄로 쉽게 (예: 식으면서 빠진 수분이 튀김옷으로 다시 들어가요).\n"
    "- cover_image_prompt는 주인공 물건(가전·음식·도구)을 귀여운 3D 애니메이션 캐릭터로: 큰 눈, 작은 팔, 표정이 있는 "
    "Pixar 느낌 캐릭터가 실제 같은 주방 장면에 크게(클로즈업) 있게 영어로 써. 얼굴은 화면 위·가운데, 아래 40%는 제목 글씨 자리라 비워 둬.\n"
    "  (예: 'A cute 3D animated character version of a fried chicken drumstick with big expressive eyes, "
    "worried face and tiny arms, sitting on a plate inside a microwave, realistic warm kitchen lighting, "
    "Pixar-like render, close-up, face in the upper middle, bottom 40% plain counter')"
)


def _hook_text():
    """훅 공식 목록 + (있으면) 참고 계정에서 요즘 터진 공식 (/ig-viral 결과)."""
    text = "\n\n## 훅 공식 (hook_options에 쓸 번호)\n" + HOOK_FORMULAS
    try:
        import watch  # 직접 본 참고 릴스 분석 (watch.py). 여기서 불러야 서로 부르는 문제가 없음
        text += watch.prompt_text()
    except Exception as e:
        print(f"[writer] 참고 릴스 분석 못 붙임: {e}")
    try:
        swipe = json.loads(SWIPE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return text
    hits = [x for x in swipe.get("reels", []) if x.get("multiple", 0) >= 3][-30:]
    if not hits:
        return text
    counts = {}
    for x in hits:
        if x.get("formula"):
            counts[x["formula"]] = counts.get(x["formula"], 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:3]
    lines = [f"- 공식 {f}번: 터진 게시물 {n}개" for f, n in top]
    lines += [f"- 예: '{x.get('cover_text', '')}' ({x.get('multiple')}배, 공식 {x.get('formula')}번)"
              for x in sorted(hits, key=lambda x: -x.get("multiple", 0))[:4]]
    return (text + "\n\n## 요즘 참고 계정에서 평소보다 3배 이상 터진 게시물 (gil이 모은 증거, 기본값보다 우선)\n"
            + "\n".join(lines) + "\n이 공식을 우선 고려하되, 문장은 절대 베끼지 말고 우리 주제·숫자로 새로 써.")


def _words(title):
    """표지 제목 어절 수 (개수 숫자 {N}은 빼고 셈)."""
    return len(" ".join(ln.replace(N_MARK, "") for ln in title).split())


def _shares_word(a, b):
    """두 문구가 2글자 이상 낱말을 하나라도 같이 쓰는지 (쉼표·물음표 등은 떼고)."""
    strip = lambda t: {w.strip(",.?!~·'\"") for w in t.split()}
    words = {w for w in strip(a) if len(w) >= 2}
    other = strip(b)
    return any(w in o or o in w for w in words for o in other if len(o) >= 2)


def skill_problems(post):
    """스킬형 규칙 검사: 목록형 검사(팁 개수만 5~6개로) + 추가 규칙."""
    errs = [e for e in problems(post) if not e.startswith("팁이 ")]
    tips = post.get("tips", [])
    if not SKILL_TIPS_MIN <= len(tips) <= SKILL_TIPS_MAX:
        errs.append(f"팁이 {SKILL_TIPS_MIN}~{SKILL_TIPS_MAX}개가 아님 ({len(tips)}개)")
    if _words(post.get("title", [])) > COVER_WORDS:
        errs.append(f"표지 제목이 {COVER_WORDS}어절을 넘음 ({_words(post['title'])}어절)")
    cap = (post.get("caption") or "").strip()
    if cap and not any(ch.isdigit() for ch in cap[:PEEK]):
        errs.append(f"캡션 첫 {PEEK}자 안에 숫자가 없음")
    if cap and len(cap.split("\n")[0]) > 45:
        errs.append("캡션 첫 줄이 45자를 넘음")
    stake = post.get("stake") or {}
    if not stake.get("title") or not 1 <= len(stake.get("lines", [])) <= 2:
        errs.append("stake(2번 카드)가 제목 + 1~2줄이 아님")
    opts = post.get("hook_options") or []
    if len(opts) != 3 or len({o.get("formula") for o in opts}) != 3:
        errs.append("hook_options가 서로 다른 공식 3개가 아님")
    elif post.get("hook") not in [o.get("text") for o in opts]:
        errs.append("hook이 hook_options 중 하나와 글자 그대로 같지 않음")
    if 27 not in [o.get("formula") for o in opts]:
        errs.append("hook_options에 27번 '왜? 말풍선' 공식이 없음")
    if "보내" not in (post.get("save_line") or "") + cap:
        errs.append("save_line이나 캡션에 '친구에게 보내주세요' 같은 보내기 유도가 없음")
    if any(w in (post.get("hook") or "") for w in ("안녕", "오늘은")):
        errs.append("hook이 인사·소개로 시작함 (바로 손해·숫자·결과로)")
    if post.get("hook") and post.get("loop_line") and not _shares_word(post["hook"], post["loop_line"]):
        errs.append("loop_line이 hook의 낱말을 다시 쓰지 않음")
    return errs
