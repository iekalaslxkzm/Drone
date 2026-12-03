from playwright.sync_api import sync_playwright

# 항공교육훈련포털 주소 (정확한 재시험 페이지 URL을 알면 그걸로 변경)
TARGET_URL = "https://www.kaa.atims.kr/pubs/coltvedc/edcMngt/view/reqstList.do"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    # 모바일 차단 우회용 PC 크롬 설정
    context = browser.new_context(
        viewport={"width": 1920, "height": 1080},
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        locale="ko-KR",
    )
    page = context.new_page()
    page.goto(TARGET_URL, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(3000)

    # PC 화면 스크린샷 & HTML 소스 저장
    page.screenshot(path="page.png", full_page=True)
    with open("page.html", "w", encoding="utf-8") as f:
        f.write(page.content())

    browser.close()
