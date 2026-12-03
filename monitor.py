# -*- coding: utf-8 -*-
"""
항공교육훈련포털 무인멀티콥터 '재입과과정' 12/8, 1/26 자리 감시 → Gmail 알림
- 시작 시 10~40초 랜덤 대기
- 로그인 캡차는 ddddocr 자동 인식 (최대 3회)
- 같은 자리로 중복 메일 안 보냄 (state.json, Actions 캐시로 유지)
"""
import os
import sys
# 같은 폴더의 inspect.py 가 파이썬 표준모듈 inspect 와 충돌하지 않게 (지우지 마세요)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != _HERE]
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
# 접수신청 목록에서 [교육신청]을 누를 과정 (로그상 '적격'으로 떠 있는 줄)
COURSE_KEYS = ["조종교육교관과정(무인멀티콥터)", "무인멀티콥터"]
APPLY_BTN_WORDS = ["교육신청", "신청", "접수"]
PROBLEM_ALERT_AFTER = 8                # 연속 8회(약 2시간) 실패하면 1회 경고메일

# 달력 일정 중 이 글자가 들어간 것만 봄
# (실제 달력 일정은 '78차(시흥드론교육센터 1층 대강당)' 형태라 '재입과' 글자가 없음 → '차'로 모든 차수 감시)
KEYWORD = "차"

# 감시 대상: (표시이름, 년, 월, 일, 차수)  ← 이 두 개만 봄
#  26-79차(64명) : 12.08(화) 14시 / 시흥드론교육센터 1층 대강당
#  27-1차(64명)  : 27.01.26(화) 14시 / 시흥드론교육센터 1층 대강당
TARGETS = [("12월 8일 79차", 2026, 12, 8, "79차"), ("1월 26일 1차", 2027, 1, 26, "1차")]
MAX_MONTH_MOVES = 3                    # 다음 달 버튼 최대 몇 번 누를지

# 목록형(날짜가 2026.12.08 처럼 적힌 경우) 대비 정규식
DATES = {
    "12월 8일": r"(?<!\d)(2026\s*[./-]\s*12\s*[./-]\s*0?8|12\s*[./-]\s*0?8|12월\s*0?8일)(?!\d)",
    "1월 26일": r"(?<!\d)(2027\s*[./-]\s*0?1\s*[./-]\s*26|0?1\s*[./-]\s*26|0?1월\s*26일)(?!\d)",
}
REQUIRE_ANY = [KEYWORD]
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
        if t and (any(w in t for w in ["멀티콥터", "재입과", "재시험", "필기", "신청", "접수", "월", "마감", "잔여"])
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


CAL_JS = r"""
([kw, closedWords]) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || e.getClientRects().length));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const pad = n => String(n).padStart(2, '0');
  const ymRe = /(20\d\d)\s*[.년\-\/]\s*(\d{1,2})(?!\d)\s*월?/;
  // 1) 달력 제목(년/월)
  let ym = null, ymText = '';
  const heads = [...document.querySelectorAll(
      "[class*=month],[class*=Month],[id*=month],[class*=toolbar] h2,[class*=fc-] h2,[class*=cal] [class*=tit]," +
      "[class*=cal] strong,[class*=cal] h2,[class*=cal] h3,[class*=cal] h4,[class*=cal] span,caption,h2,h3,h4,strong,span,em,p,div")]
      .filter(vis);
  for (const e of heads) {
    const t = norm(e.innerText);
    if (t.length > 25) continue;
    const m = t.match(ymRe);
    if (m) { ym = [parseInt(m[1]), parseInt(m[2])]; ymText = t; break; }
  }
  // 2) data-date 칸 (FullCalendar 등)
  const dd = [...document.querySelectorAll('[data-date]')].filter(e => vis(e) && /^\d{4}-\d{2}-\d{2}/.test(e.getAttribute('data-date')));
  const dataDates = [...new Set(dd.map(e => e.getAttribute('data-date').slice(0, 10)))].sort();
  const tds = [...document.querySelectorAll('td')].filter(vis);
  // 3) 일정(이벤트)처럼 보이는 글자 요소들 (가장 안쪽만)
  const evSel = 'td a, td span, td div, td li, td p, td strong, td em, [class*=event], [class*=Event], [class*=schedule], [class*=sch]';
  let evs = [...document.querySelectorAll(evSel)].filter(e => vis(e) && /[가-힣]/.test(norm(e.innerText)) && norm(e.innerText).length <= 120);
  evs = evs.filter(e => !evs.some(o => o !== e && e.contains(o) && norm(o.innerText) === norm(e.innerText)));
  evs = evs.filter(e => !evs.some(o => o !== e && e.contains(o)));   // 안쪽 것만
  const inter = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 2 &&
                          Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
  const allEvents = [], hits = [];
  for (const e of evs) {
    const t = norm(e.innerText);
    if (/^(일|월|화|수|목|금|토|오늘|today|이전|다음|이전달|다음달)$/i.test(t)) continue;
    allEvents.push(t.slice(0, 80));
    if (!t.includes(kw)) continue;
    const r = e.getBoundingClientRect();
    let dates = [];
    // (a) data-date 칸과 겹치는 위치로 날짜 결정
    for (const c of dd) {
      if (c.contains(e) || inter(r, c.getBoundingClientRect())) dates.push(c.getAttribute('data-date').slice(0, 10));
    }
    // (b) 숫자로 시작하는 td 안에 들어있으면 그 날짜
    if (!dates.length && ym) {
      const td = e.closest('td');
      const m = td && norm(td.innerText).match(/^(\d{1,2})(?!\d)/);
      const cls = td ? ((td.getAttribute('class') || '') + ' ' + (td.parentElement.getAttribute('class') || '')) : '';
      if (m && !/prev|next|other|dim|disable|gray|grey/i.test(cls)) dates.push(`${ym[0]}-${pad(ym[1])}-${pad(parseInt(m[1]))}`);
    }
    // 이 일정 하나만 들어있는 가장 큰 덩어리까지 넓혀서 '마감' 표시 확인 (같은 칸 다른 차수의 마감과 섞이지 않게)
    let box = e;
    while (box.parentElement && box.parentElement.tagName !== 'TR' && box.parentElement !== document.body &&
           evs.filter(o => box.parentElement.contains(o) && norm(o.innerText).includes(kw)).length <= 1) box = box.parentElement;
    const ctxText = norm(box.innerText);
    let closed = closedWords.find(w => (t + ctxText).replace(/\s/g, '').includes(w)) || '';
    const seat = (t + ' ' + ctxText).match(/(잔여|남은|여석)\D{0,6}(\d+)/);
    if (!closed && seat && parseInt(seat[2]) === 0) closed = seat[0];
    // 글자 대신 클래스명(end/close/finish/full/disable 등)으로 마감 표시하는 경우
    const clsChain = [];
    for (let a = e; a && a !== box.parentElement && a.tagName !== 'TD'; a = a.parentElement) clsChain.push(a.getAttribute('class') || '');
    const clsAll = clsChain.join(' ');
    if (!closed && /end|close|finish|full|disabl|magam|deadline/i.test(clsAll)) closed = '클래스:' + clsAll.trim().slice(0, 40);
    const cs = getComputedStyle(e);
    hits.push({text: t.slice(0, 150), dates: [...new Set(dates)].sort(), closed,
               cls: clsAll.trim().slice(0, 80), box: ctxText.slice(0, 120),
               click: ((e.closest('a') && e.closest('a').getAttribute('href')) || e.getAttribute('onclick') ||
                       (e.closest('[onclick]') && e.closest('[onclick]').getAttribute('onclick')) || '').slice(0, 80),
               color: cs.color + ' / ' + cs.backgroundColor + ' / ' + cs.textDecorationLine});
  }
  return {ym, ymText, tdCount: tds.length, dataDates, allEvents: [...new Set(allEvents)].slice(0, 40), hits};
}
"""


def click_in_course_row(page, btn_words, tag):
    """과정 이름이 있는 줄에서 [교육신청] 버튼 클릭. 새 창이면 그 창을 돌려줌"""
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
    time.sleep(random.uniform(2.5, 4))
    if len(ctx.pages) > before:            # 팝업 새 창
        newp = ctx.pages[-1]
        try:
            newp.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        wait_idle(newp)
        time.sleep(1.5)
        log(f"[{tag}] 새 창 열림: {newp.url}")
        return newp
    return page


def find_calendar(page, wait_s=8):
    """페이지(와 iframe)들 중 달력이 있는 곳을 찾아 (frame, 결과) 반환. 늦게 그려지는 달력 대비 최대 wait_s초 대기"""
    end = time.time() + wait_s
    best = (None, None)
    while True:
        for f in page.frames:
            try:
                info = f.evaluate(CAL_JS, [KEYWORD, CLOSED_WORDS])
            except Exception:
                continue
            good = info.get("tdCount", 0) >= 28 or len(info.get("dataDates", [])) >= 28
            if good and (info.get("ym") or info.get("dataDates")):
                return f, info
            if good and best[0] is None:
                best = (f, info)
        if time.time() > end:
            return best
        time.sleep(1)


def click_next_month(frame):
    sels = ["a:has-text('다음달')", "button:has-text('다음달')", "a:has-text('다음 달')", "button:has-text('다음 달')",
            "[title*='다음']", "[alt*='다음']", "[class*=next]", "[id*=next]", "[class*=Next]",
            "a:text-is('>')", "button:text-is('>')", "a:text-is('▶')", "button:text-is('▶')",
            "a:text-is('›')", "button:text-is('›')", "a:text-is('다음')", "button:text-is('다음')"]
    for sel in sels:
        loc = frame.locator(sel)
        try:
            for i in range(min(loc.count(), 5)):
                el_ = loc.nth(i)
                if el_.is_visible():
                    tag = el_.evaluate("e => e.tagName")
                    if tag == "IMG":
                        el_ = el_.locator("xpath=..")
                    el_.click()
                    return sel
        except Exception:
            continue
    return None


def month_days(y, m):
    import calendar
    return {f"{y}-{m:02d}-{d:02d}" for d in range(1, calendar.monthrange(y, m)[1] + 1)}


def read_calendar(page, results):
    """달력에서 12/8, 1/26 날짜의 재입과 일정 확인. 필요하면 다음 달로 넘김"""
    frame, info = find_calendar(page)
    if frame is None:
        log("[달력] 달력을 못 찾음")
        debug_page(page, "달력없음")
        return False
    want = {label: f"{y}-{m:02d}-{d:02d}" for label, y, m, d, _ in TARGETS}
    names = {label: n for label, _, _, _, n in TARGETS}
    covered, hits_by_date, views = set(), {}, set()
    for move in range(MAX_MONTH_MOVES + 1):
        dd = info.get("dataDates") or []
        ym = tuple(info["ym"]) if info.get("ym") else None
        view_key = (ym, dd[0] if dd else None, dd[-1] if dd else None)
        log(f"[달력] 제목='{info.get('ymText') or '?'}' data-date {len(dd)}개"
            f"{(' (' + dd[0] + '~' + dd[-1] + ')') if dd else ''} / 일정글자 {len(info['allEvents'])}개 / '{KEYWORD}' {len(info['hits'])}개")
        for t in info["allEvents"][:25]:
            log(f"    · {t}")
        for h in info["hits"]:
            log(f"    ★ {h['dates'] or '날짜모름'} {h['text'][:60]} {('[' + h['closed'] + ']') if h['closed'] else '[마감표시 없음]'}")
            log(f"        덩어리='{h['box'][:70]}' class='{h['cls'][:50]}' 클릭='{h['click'][:50]}' 색={h['color']}")
        if view_key in views:
            log("[달력] 다음 달로 안 넘어감")
            break
        views.add(view_key)
        # 이 화면에서 확인 가능한 날짜 범위
        if dd:
            covered |= set(dd)
        elif ym:
            covered |= month_days(*ym)
        else:
            log("[달력] 년/월도 data-date도 못 읽음")
            debug_page(page, "달력_날짜모름")
            return False
        for h in info["hits"]:
            for d in h["dates"]:
                hits_by_date.setdefault(d, []).append(h)
        if all(v in covered for v in want.values()):
            break
        if move == MAX_MONTH_MOVES:
            break
        sel = click_next_month(frame)
        if not sel:
            log("[달력] 다음 달 버튼을 못 찾음")
            debug_page(page, "달력_다음달버튼없음")
            break
        log(f"[달력] 다음 달 클릭 ({sel})")
        wait_idle(page, 10000)
        time.sleep(random.uniform(2, 3.5))
        frame, info = find_calendar(page)
        if frame is None:
            log("[달력] 다음 달로 넘긴 뒤 달력을 못 찾음")
            break

    if DEBUG:
        debug_page(page, "달력_마지막화면")
    found_any = False
    for label, iso in want.items():
        if iso not in covered:
            log(f"  → {label}: 달력에서 그 달을 확인 못함")
            continue
        found_any = True
        hs_all = hits_by_date.get(iso, [])
        nm = names[label]
        hs = [h for h in hs_all if re.search(r"(?<!\d)" + re.escape(nm), h["text"])] or hs_all
        if not hs:
            log(f"  → {label}: 그 날짜에 차수 일정 없음")
            results.append({"dates": [label], "status": "closed", "reason": "달력에 없음", "text": "", "url": page.url})
        for h in hs:
            status = "closed" if h["closed"] else "open"
            reason = h["closed"] or f"달력 {iso}에 마감 표시 없는 차수 있음"
            log(f"  → {label}: [{status}] {reason} | {h['text'][:90]}")
            results.append({"dates": [label], "status": status, "reason": reason, "text": h["text"], "url": page.url})
    return found_any


def collect_rows(page):
    results = []
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    wait_idle(page)
    time.sleep(random.uniform(1, 2.5))
    p2 = click_in_course_row(page, APPLY_BTN_WORDS, "접수신청")
    if p2 is None:
        debug_page(page, "접수신청목록")
        return results
    if read_calendar(p2, results):
        return results
    # 달력 해석이 안 되면 목록형(2026.12.08 같은 날짜 글자)으로 한 번 더
    check_here(p2, "교육신청후_목록형", results)
    return results


# ===================== 메인 =====================
def main():
    if TEST_EMAIL:
        ok = send_mail("[테스트] 재입과 자리 감시 메일 테스트", "메일 설정이 정상입니다.")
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
                if not rows:
                    problem = "달력/일정을 읽지 못함 (페이지 구조 확인 필요)"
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
                        body = (f"조종교육교관과정(무인멀티콥터) {d} 차수가 마감이 아닌 상태로 보입니다!\n\n"
                                f"판단 근거: {r['reason']}\n행 내용: {r['text']}\n\n"
                                f"페이지: {r['url']}\n확인 시각: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                                f"바로 로그인해서 접수하세요.")
                        if send_mail(f"[자리 알림] 무인멀티콥터 {d} 신청 가능", body):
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
            if send_mail("[감시 경고] 재입과 자리 감시가 계속 실패 중",
                         f"{st['fail_count']}회 연속 실패했습니다.\n\n{problem}\n\nGitHub Actions 로그를 확인하세요."):
                st["problem_alerted"] = True
    else:
        st["fail_count"] = 0
        st["problem_alerted"] = False

    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
