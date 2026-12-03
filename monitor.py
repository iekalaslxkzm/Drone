# -*- coding: utf-8 -*-
"""
항공교육훈련포털 '무인멀티콥터 조종교육 필기 재시험' 12/8, 1/26 자리 감시 → Gmail 알림
- 시작 시 10~40초 랜덤 대기
- 로그인 캡차는 ddddocr 자동 인식 (최대 3회)
- 같은 자리로 중복 메일 안 보냄 (state.json, Actions 캐시로 유지)
"""
import os
import sys
import re
import json
import time
import random
import smtplib
import traceback
from email.mime.text import MIMEText
from email.header import Header
from pathlib import Path

from PIL import Image
if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.LANCZOS
import ddddocr
from playwright.sync_api import sync_playwright

# ===================== 설정 =====================
LOGIN_URL = os.environ.get("LOGIN_URL", "").strip()
TARGET_URL = os.environ.get("TARGET_URL", "").strip()
PORTAL_ID = os.environ.get("PORTAL_ID", "")
PORTAL_PW = os.environ.get("PORTAL_PW", "")
GMAIL_ADDRESS = os.environ.get("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
ALERT_TO = os.environ.get("ALERT_TO", "").strip() or GMAIL_ADDRESS
TEST_EMAIL = os.environ.get("TEST_EMAIL", "false").lower() == "true"
DEBUG = os.environ.get("DEBUG", "false").lower() == "true"
OUT = Path("out")

MAX_TRY = 3
START_DELAY = (10, 40)                 # 시작 랜덤 대기(초)
# 접수신청 목록에서 찾을 과정 이름 (로그상 '조종교육교관과정(무인멀티콥터)' 한 줄만 '적격'으로 보임)
COURSE_KEYS = ["조종교육교관과정(무인멀티콥터)", "무인멀티콥터"]
APPLY_BTN_WORDS = ["교육신청", "신청", "접수"]
SCHEDULE_URL = "https://www.kaa.atims.kr/pubs/coltvedc/schdulMngt/view/drone/list.do"   # 교육일정 조회(로그인 불필요)
PROBLEM_ALERT_AFTER = 8                # 연속 8회(약 2시간) 로그인 실패/목록 못 찾으면 1회 경고메일

# 행(줄) 안에 이 중 하나라도 있어야 감시 대상으로 인정 (비우면 날짜만 봄)
REQUIRE_ANY = []          # 과정 상세(차수 목록) 화면이라 날짜만으로 찾음

# 감시 날짜: 이름 → 정규식 (JS 정규식)
DATES = {
    "12월 8일": r"(?<!\d)(2026\s*[./-]\s*12\s*[./-]\s*0?8|12\s*[./-]\s*0?8|12월\s*0?8일)(?!\d)",
    "1월 26일": r"(?<!\d)(2027\s*[./-]\s*0?1\s*[./-]\s*26|0?1\s*[./-]\s*26|0?1월\s*26일)(?!\d)",
}
OPEN_WORDS = ["접수가능", "접수중", "신청가능", "접수하기", "신청하기"]
CLOSED_WORDS = ["마감", "정원초과", "접수종료", "종료", "불가", "대기"]

STATE_FILE = Path("state.json")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"alerted": [], "fail_count": 0, "problem_alerted": False}


def save_state(st):
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


# ===================== 메일 =====================
def send_mail(subject, body):
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        log("Gmail Secrets 비어 있음 → 메일 못 보냄")
        return False
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = GMAIL_ADDRESS
    msg["To"] = ALERT_TO
    for i in range(3):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                s.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
                s.sendmail(GMAIL_ADDRESS, [a.strip() for a in ALERT_TO.split(",")], msg.as_string())
            log(f"메일 발송 완료: {subject}")
            return True
        except Exception as e:
            log(f"메일 발송 실패({i + 1}/3): {e}")
            time.sleep(5)
    return False


# ===================== 로그인 =====================
MARK_JS = r"""
() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));
  document.querySelectorAll('[data-pw-mark]').forEach(e => e.removeAttribute('data-pw-mark'));
  const pw = [...document.querySelectorAll('input[type=password]')].find(vis);
  if (!pw) return {ok: false};
  let scope = pw.closest('form');
  if (!scope) {
    let a = pw.parentElement;
    while (a && a !== document.body && a.querySelectorAll('input').length < 3) a = a.parentElement;
    scope = a || document.body;
  }
  const before = e => !!(pw.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_PRECEDING);
  const after  = e => !!(pw.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING);
  const capRe = /captcha|kaptcha|answer|code|auto|prevent|chk|rand|secur/i;
  const attrs = e => [e.getAttribute('name'), e.id, e.getAttribute('class'), e.getAttribute('src'),
                      e.getAttribute('alt'), e.getAttribute('placeholder'), e.getAttribute('title')].join(' ');
  const texts = [...scope.querySelectorAll('input')].filter(e => vis(e) &&
      ['', 'text', 'tel', 'number', 'email'].includes((e.getAttribute('type') || '').toLowerCase()));
  const idBox = texts.filter(before).pop() || texts[0];
  const capIn = texts.find(e => e !== idBox && capRe.test(attrs(e))) ||
                texts.filter(e => e !== idBox && after(e)).pop();
  const imgs = [...scope.querySelectorAll('img, canvas')].filter(e => vis(e) && e.offsetWidth >= 40 && e.offsetHeight >= 15);
  const capImg = imgs.find(e => capRe.test(attrs(e))) || imgs.find(after) || imgs[0];
  const clickables = [...scope.querySelectorAll('button, input[type=submit], input[type=button], input[type=image], a')].filter(vis);
  const label = e => ((e.innerText || e.value || e.getAttribute('alt') || e.getAttribute('title') || '') + '').replace(/\s/g, '');
  const submit = clickables.find(e => label(e) === '로그인') || clickables.find(e => (e.getAttribute('type') || '') === 'submit');
  const refresh = clickables.find(e => label(e).includes('새로고침') || /refresh|reload/i.test(attrs(e) + (e.getAttribute('onclick') || '')));
  const marks = {id: idBox, pw: pw, cap: capImg, capin: capIn, submit: submit, refresh: refresh};
  for (const [k, e] of Object.entries(marks)) if (e) e.setAttribute('data-pw-mark', k);
  return {ok: !!(idBox && pw && capImg && capIn)};
}
"""


def el(page, key):
    return page.locator(f'[data-pw-mark="{key}"]').first


def wait_idle(page, ms=15000):
    try:
        page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:
        pass


def is_logged_in(page):
    try:
        body = page.inner_text("body", timeout=5000)
    except Exception:
        body = ""
    if "로그아웃" in body:
        return True
    return page.locator("input[type=password]:visible").count() == 0 and "login" not in page.url.lower()


def make_ocr(beta=False):
    try:
        return ddddocr.DdddOcr(show_ad=False, beta=beta)
    except TypeError:
        return ddddocr.DdddOcr(beta=beta)


OCR = make_ocr()


def read_captcha(page):
    cap = el(page, "cap")
    try:
        cap.evaluate("e => e.tagName !== 'IMG' || (e.complete && e.naturalWidth > 0) || "
                     "new Promise(r => { e.onload = r; setTimeout(r, 3000); })")
    except Exception:
        pass
    raw = OCR.classification(cap.screenshot())
    return re.sub(r"[^0-9A-Za-z]", "", raw)


def login(page, dialogs):
    for attempt in range(1, MAX_TRY + 1):
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
        wait_idle(page)
        if page.locator("input[type=password]:visible").count() == 0 and is_logged_in(page):
            return True
        if not page.evaluate(MARK_JS).get("ok"):
            log(f"로그인 폼 탐지 실패 ({attempt}/{MAX_TRY})")
            time.sleep(random.uniform(2, 5))
            continue
        el(page, "id").fill(PORTAL_ID)
        el(page, "pw").fill(PORTAL_PW)
        guess = read_captcha(page)
        if not (4 <= len(guess) <= 6) and page.locator('[data-pw-mark="refresh"]').count():
            el(page, "refresh").click()
            time.sleep(1.5)
            guess = read_captcha(page)
        log(f"로그인 시도 {attempt}/{MAX_TRY}, 캡차 인식 '{guess}'")
        el(page, "capin").fill(guess)
        dialogs.clear()
        if page.locator('[data-pw-mark="submit"]').count():
            el(page, "submit").click()
        else:
            el(page, "capin").press("Enter")
        wait_idle(page)
        time.sleep(2)
        if dialogs:
            log(f"  알림창: {' / '.join(dialogs)}")
        if is_logged_in(page):
            log(f"로그인 성공 (현재 주소: {page.url})")
            return True
        time.sleep(random.uniform(3, 8))
    return False


# ===================== 자리 확인 =====================
ROWS_JS = r"""
([dates, requireAny, openWords, closedWords]) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const dateRes = Object.entries(dates).map(([k, v]) => [k, new RegExp(v)]);
  const ok = e => {
    if (!vis(e)) return false;
    const t = norm(e.innerText);
    if (!t || t.length > 800) return false;
    if (!dateRes.some(([, r]) => r.test(t))) return false;
    return requireAny.length === 0 || requireAny.some(w => t.includes(w));
  };
  let cand = [...document.querySelectorAll('tr, li, dl')].filter(ok);
  if (!cand.length) {   // 표(tr)/목록(li)이 아니면 div 카드형으로 다시 찾기
    cand = [...document.querySelectorAll('div, article, section, p')].filter(ok);
    cand = cand.filter(e => !cand.some(o => o !== e && e.contains(o)));
    // 버튼이 옆 칸에 있을 수 있으니 버튼 있는 조상까지 넓힘
    cand = cand.map(e => {
      let a = e;
      while (a.parentElement && !a.querySelector('a, button, input[type=button]') &&
             norm(a.parentElement.innerText).length < 800) a = a.parentElement;
      return a;
    });
  }
  const rows = [...new Set(cand)].filter((e, _, arr) => !arr.some(o => o !== e && e.contains(o)));   // 가장 안쪽 행만
  return rows.map(r => {
    const t = norm(r.innerText);
    const tNoSpace = t.replace(/\s/g, '');
    const btns = [...r.querySelectorAll('a, button, input[type=button], input[type=submit]')].filter(vis).map(b => ({
      label: norm(b.innerText || b.value || b.getAttribute('title') || b.getAttribute('alt')),
      disabled: !!(b.disabled || b.getAttribute('aria-disabled') === 'true' || /disable|off|end/i.test(b.getAttribute('class') || ''))
    }));
    let status = 'unknown', reason = '';
    const closed = closedWords.find(w => tNoSpace.includes(w));
    const openBtn = btns.find(b => !b.disabled && /접수|신청/.test(b.label) && !closedWords.some(w => b.label.includes(w)));
    const openWord = openWords.find(w => tNoSpace.includes(w));
    const seat = t.match(/(잔여|남은|여석)\D{0,6}(\d+)/);
    if (closed && !openBtn) { status = 'closed'; reason = closed; }
    else if (openBtn) { status = 'open'; reason = '버튼: ' + openBtn.label; }
    else if (openWord) { status = 'open'; reason = openWord; }
    else if (seat && parseInt(seat[2]) > 0) { status = 'open'; reason = seat[0]; }
    else if (seat) { status = 'closed'; reason = seat[0]; }
    const which = dateRes.filter(([, re]) => re.test(t)).map(([k]) => k);
    return {dates: which, status, reason, text: t.slice(0, 300), buttons: btns};
  });
}
"""

def check_page(page):
    return page.evaluate(ROWS_JS, [DATES, REQUIRE_ANY, OPEN_WORDS, CLOSED_WORDS])


def debug_page(page, tag):
    """못 찾았을 때 원인 파악용: 주소/제목/키워드 줄을 로그로, DEBUG면 파일 저장"""
    try:
        title = page.title()
        body = page.inner_text("body", timeout=5000)
    except Exception:
        title, body = "", ""
    log(f"  [디버그:{tag}] 주소={page.url} 제목={title} 글자수={len(body)}")
    hits = []
    for line in body.splitlines():
        t = line.strip()
        if t and (any(w in t for w in ["멀티콥터", "재시험", "필기", "초경량", "조회", "검색", "접수"])
                  or re.search(r"20\d\d[./-]\d{1,2}[./-]\d{1,2}", t)):
            hits.append(t[:150])
    for h in hits[:40]:
        log(f"    | {h}")
    if not hits:
        log("    | (관련 글자 없음)")
    if DEBUG:
        OUT.mkdir(exist_ok=True)
        name = re.sub(r"[^0-9A-Za-z가-힣]+", "_", tag)[:30]
        try:
            page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
            (OUT / f"{name}.html").write_text(page.content(), encoding="utf-8")
        except Exception as e:
            log(f"    디버그 저장 실패: {e}")


def check_here(page, tag, results):
    rows = check_page(page)
    log(f"[{tag}] {page.url} → 해당 행 {len(rows)}개")
    for r in rows:
        r["url"] = page.url
        results.append(r)
    if not rows:
        debug_page(page, tag)
    return rows


def goto_and_check(page, url, tag, results):
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    wait_idle(page)
    time.sleep(random.uniform(1.5, 3))
    return check_here(page, tag, results)


def click_in_course_row(page, btn_words, tag):
    """과정 이름이 있는 줄에서 버튼(교육신청/일정조회)을 눌러 차수 목록 화면으로 이동. 새 창이면 그 창을 돌려줌"""
    row = None
    for key in COURSE_KEYS:
        loc = page.locator("tr", has_text=key)
        if loc.count():
            row = loc.first
            log(f"[{tag}] 과정 줄 찾음: {key}")
            break
    if row is None:
        log(f"[{tag}] 과정 줄({COURSE_KEYS[0]})을 못 찾음")
        return None
    btn = None
    for w in btn_words:
        loc = row.locator("a, button, input[type=button], input[type=submit], span[onclick]").filter(has_text=w)
        if loc.count():
            btn = loc.first
            break
        loc = row.locator(f"input[value*='{w}']")
        if loc.count():
            btn = loc.first
            break
    if btn is None:
        log(f"[{tag}] 줄 안에 {btn_words} 버튼 없음")
        return None
    ctx = page.context
    before = len(ctx.pages)
    btn.click()
    wait_idle(page)
    time.sleep(random.uniform(2, 3.5))
    if len(ctx.pages) > before:            # 팝업 새 창
        newp = ctx.pages[-1]
        try:
            newp.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        wait_idle(newp)
        log(f"[{tag}] 새 창 열림: {newp.url}")
        return newp
    return page                            # 같은 창 이동 또는 레이어 팝업


def collect_rows(page):
    results = []
    # ① 접수신청 목록 → 무인멀티콥터 줄의 [교육신청] 클릭 → 차수(날짜) 목록 확인
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    wait_idle(page)
    time.sleep(random.uniform(1, 2.5))
    p2 = click_in_course_row(page, APPLY_BTN_WORDS, "접수신청")
    if p2 is not None and check_here(p2, "접수신청_차수목록", results):
        return results
    # ② 못 찾으면 교육일정 조회 → 무인멀티콥터 줄의 [일정조회] 로 한 번 더 (원인 파악용)
    try:
        page.goto(SCHEDULE_URL, wait_until="domcontentloaded", timeout=30000)
        wait_idle(page)
        time.sleep(random.uniform(1, 2.5))
        p3 = click_in_course_row(page, ["일정조회"], "교육일정")
        if p3 is not None:
            for r in check_here(p3, "교육일정_차수목록", []):
                r["status"] = "unknown"          # 일정조회 화면은 접수 가능 여부 판단용이 아님
                results.append(r)
    except Exception as e:
        log(f"[교육일정] 실패: {e}")
    return results


# ===================== 메인 =====================
def main():
    if TEST_EMAIL:
        ok = send_mail("[테스트] 재시험 자리 감시 메일 테스트", "메일 설정이 정상입니다.")
        return 0 if ok else 1

    delay = random.uniform(*START_DELAY)
    log(f"시작 전 랜덤 대기 {delay:.1f}초")
    time.sleep(delay)

    if not (LOGIN_URL and PORTAL_ID and PORTAL_PW):
        log("LOGIN_URL / PORTAL_ID / PORTAL_PW 확인 필요")
        return 1

    st = load_state()
    problem = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080}, locale="ko-KR", timezone_id="Asia/Seoul",
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"))
        page = ctx.new_page()
        dialogs = []

        def on_dialog(d):
            dialogs.append(d.message)
            log(f"  [{d.type}] {d.message}")
            try:
                if d.type == "confirm":
                    d.dismiss()          # 신청 확정 같은 확인창은 절대 '확인' 안 누름
                else:
                    d.accept()
            except Exception:
                pass
        page.on("dialog", on_dialog)
        ctx.on("page", lambda pg: pg.on("dialog", on_dialog))   # 팝업 새 창에도 적용

        try:
            if not login(page, dialogs):
                problem = f"{MAX_TRY}회 연속 로그인 실패 (캡차 인식 실패 또는 계정 문제)"
            else:
                rows = collect_rows(page)
                retest = [r for r in rows if "재시험" in r["text"]]
                if retest:
                    rows = retest
                if not rows:
                    problem = "12/8·1/26 재시험 행을 찾지 못함 (페이지 구조/주소 확인 필요)"
                for r in rows:
                    log(f"  {r['dates']} [{r['status']}] {r['reason']} | {r['text'][:120]}")

                open_now = set()
                for r in rows:
                    if r["status"] != "open":
                        continue
                    for d in r["dates"]:
                        open_now.add(d)
                        if d in st["alerted"]:
                            log(f"  {d}: 이미 알림 보냄 → 생략")
                            continue
                        body = (f"무인멀티콥터 필기 재시험 {d} 자리가 접수 가능해 보입니다!\n\n"
                                f"판단 근거: {r['reason']}\n행 내용: {r['text']}\n\n"
                                f"페이지: {r['url']}\n확인 시각: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                                f"바로 로그인해서 접수하세요.")
                        if send_mail(f"[자리 알림] 무인멀티콥터 재시험 {d} 접수 가능", body):
                            st["alerted"].append(d)
                # 다시 마감되면 알림 기록 지움 → 다음에 또 열리면 다시 알림
                st["alerted"] = [d for d in st["alerted"] if d in open_now]
        except Exception:
            problem = "실행 중 오류:\n" + traceback.format_exc()[-1500:]
        finally:
            browser.close()

    if problem:
        st["fail_count"] = st.get("fail_count", 0) + 1
        log(f"문제 발생({st['fail_count']}회 연속): {problem}")
        if st["fail_count"] >= PROBLEM_ALERT_AFTER and not st.get("problem_alerted"):
            if send_mail("[감시 경고] 재시험 자리 감시가 계속 실패 중",
                         f"{st['fail_count']}회 연속 실패했습니다.\n\n{problem}\n\nGitHub Actions 로그를 확인하세요."):
                st["problem_alerted"] = True
    else:
        st["fail_count"] = 0
        st["problem_alerted"] = False

    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
