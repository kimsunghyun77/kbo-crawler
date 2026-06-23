from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
import time
from bs4 import BeautifulSoup
import pymysql

AZURE_IP = "20.46.127.6"


# ─── 드라이버 팩토리 (한 번만 생성, 재사용) ───
def build_driver() -> webdriver.Chrome:
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1920,1080")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    options.page_load_strategy = "eager"
    prefs = {"profile.managed_default_content_settings.images": 2}
    options.add_experimental_option("prefs", prefs)
    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()), options=options
    )
    driver.set_page_load_timeout(30)
    return driver


# ─── [Step 1] 셀레니움 기반 규정타석 타자 명단 수집 ───
def get_qualified_batters(driver: webdriver.Chrome) -> list[dict]:
    print("🔍 [Step 1] KBO 규정 타석 충족 타자 명단 확보 중...")
    players = []

    url = "https://www.koreabaseball.com/Record/Player/HitterBasic/Basic1.aspx"
    driver.get(url)
    time.sleep(3)

    # 테이블 CSS Fallback 탐색
    table = None
    selectors = ["table.tData", "#tblRecord", ".record_result table", "table"]
    for sel in selectors:
        try:
            WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, f"{sel} tbody tr"))
            )
            table = driver.find_element(By.CSS_SELECTOR, sel)
            print(f"  ✅ 테이블 발견: [{sel}]")
            break
        except Exception:
            continue

    if table is None:
        print("  ❌ 테이블을 찾지 못했습니다.")
        return []

    page = 1
    prev_first_name = None

    while True:
        print(f"  📄 {page}페이지 수집 중...")
        rows = driver.find_elements(By.CSS_SELECTOR, "tbody tr")

        curr_first_name = None
        for i, row in enumerate(rows):
            cols = row.find_elements(By.TAG_NAME, "td")
            if len(cols) < 3:
                continue
            try:
                name_link = cols[1].find_element(By.TAG_NAME, "a")
                name = name_link.text.strip()
                href = name_link.get_attribute("href") or ""
                team_name = cols[2].text.strip()
                if i == 0:
                    curr_first_name = name
                if "playerId=" in href:
                    player_id = href.split("playerId=")[-1].split("&")[0]
                    if name and name not in [p["name"] for p in players]:
                        players.append({"name": name, "player_id": player_id, "team": team_name})
            except Exception:
                continue

        # Idempotent Break
        if curr_first_name and curr_first_name == prev_first_name:
            print(f"  → 중복 감지('{curr_first_name}') → 마지막 페이지 도달")
            break
        prev_first_name = curr_first_name
        print(f"  → 현재까지 수집: {len(players)}명")

        next_clicked = False
        for ns in ["a.next", ".paging a.next", "#paging a.next", "a[class='next']"]:
            try:
                btn = driver.find_element(By.CSS_SELECTOR, ns)
                if "disabled" not in (btn.get_attribute("class") or ""):
                    driver.execute_script("arguments[0].click();", btn)
                    time.sleep(2)
                    page += 1
                    next_clicked = True
                    break
            except Exception:
                continue

        if not next_clicked:
            print("  → 다음 버튼 없음 → 종료")
            break

    return players


# ─── [Step 2] 개별 선수 상세 스탯 수집 (Selenium 재사용) ───

TEAM_NAME_MAP = {
    "롯데":  ["롯데", "롯데 자이언츠", "롯데자이언츠"],
    "삼성":  ["삼성", "삼성 라이온즈", "삼성라이온즈"],
    "두산":  ["두산", "두산 베어스", "두산베어스"],
    "LG":   ["LG", "LG 트윈스", "LG트윈스"],
    "KT":   ["KT", "KT 위즈", "KT위즈"],
    "SSG":  ["SSG", "SSG 랜더스", "SSG랜더스"],
    "NC":   ["NC", "NC 다이노스", "NC다이노스"],
    "한화":  ["한화", "한화 이글스", "한화이글스"],
    "키움":  ["키움", "키움 히어로즈", "키움히어로즈"],
    "KIA":  ["KIA", "KIA 타이거즈", "KIA타이거즈"],
}

DETAIL_OFFSETS = {
    "avg": 0, "games": 1, "pa": 2,  "ab": 3,  "runs": 4,
    "hits": 5, "2b": 6,  "3b": 7,  "hr": 8,   "tb": 9,
    "rbi": 10, "sb": 11, "cs": 12, "sac": 13, "sf": 14,
    "bb": 15,  "ibb": 16, "hbp": 17, "so": 18, "gdp": 19,
    "slg": 20, "obp": 21,
    # offset 22 = woba (건너뜀)
    "ops": 23,
}
FLOAT_COLS = {"avg", "slg", "obp", "ops"}


def _safe_float(v: str) -> float:
    try:
        return float(v.replace("-", "0").strip())
    except Exception:
        return 0.0


def _safe_int(v: str) -> int:
    try:
        return int(v.replace("-", "0").strip())
    except Exception:
        return 0


def get_player_stats(driver: webdriver.Chrome, player_id: str, team_name: str) -> dict | None:
    url = (
        "https://www.koreabaseball.com/Record/Player/HitterDetail/Basic.aspx"
        f"?playerId={player_id}"
    )
    try:
        driver.get(url)
        # 스탯 테이블이 로딩될 때까지 대기
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "table tbody tr td"))
        )

        # page_source → BeautifulSoup 메모리 파싱 (Selenium DOM 쿼리 최소화)
        soup = BeautifulSoup(driver.page_source, "html.parser")
        tds = soup.find_all("td")
        cells = [td.get_text(strip=True) for td in tds]

        if not cells:
            print(f"    ⚠ 셀이 비어있음 (page_source 렌더링 실패)")
            return None

        # 팀명 후보 전체 시도 → 마지막 등장 인덱스(최신 시즌)
        variants = TEAM_NAME_MAP.get(team_name, [team_name])
        start = -1
        for v in variants:
            indices = [i for i, c in enumerate(cells) if c == v]
            if indices:
                start = indices[-1]
                break

        if start == -1:
            print(f"    ⚠ 팀명({team_name}) 미발견. 셀 덤프(앞30): {cells[:30]}")
            return None

        if start + 24 > len(cells):
            print(f"    ⚠ 범위 부족 (start={start}, 전체={len(cells)})")
            return None

        stats = {}
        for col, offset in DETAIL_OFFSETS.items():
            raw = cells[start + 1 + offset]
            stats[col] = _safe_float(raw) if col in FLOAT_COLS else _safe_int(raw)

        if stats["ops"] <= 0:
            stats["ops"] = round(stats["slg"] + stats["obp"], 3)

        return stats

    except Exception as e:
        print(f"    ⚠ 예외: {e}")
        return None


# ─── [Step 3] Azure DB 적재 ───
def update_db(name: str, team: str, data: dict) -> None:
    try:
        conn = pymysql.connect(host=AZURE_IP, user="root", password="daniel123", db="dbc")
        with conn.cursor() as cursor:
            sql = """
                REPLACE INTO lotte_stats (
                    player_name, team, avg, games, pa, ab, runs, hits,
                    `2b`, `3b`, hr, tb, rbi, sb, cs, sac, sf,
                    bb, ibb, hbp, so, gdp, slg, obp, ops
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s
                )
            """
            cursor.execute(sql, [name, team] + list(data.values()))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"  ❌ {name} DB 에러: {e}")


# ─── 메인 실행 ───
if __name__ == "__main__":
    print("===================================================")
    print("⚾  KBO 리그 규정 타석 타자 전체 파이프라인 가동")
    print("===================================================")

    # 드라이버 한 번만 생성 → Step1, Step2 모두 재사용
    driver = build_driver()

    try:
        players = get_qualified_batters(driver)

        if not players:
            print("❌ 선수 명단을 가져오지 못했습니다.")
        else:
            print(f"\n✅ 총 {len(players)}명 명단 확보 완료!")
            print("🚀 [Step 2 & 3] 상세 데이터 추출 및 DB 적재 시작...\n")

            success_count = 0
            fail_list = []

            for p in players:
                print(f"  ➡️  [{p['team']}] {p['name']} 수집 중...", end=" ", flush=True)
                stats = get_player_stats(driver, p["player_id"], p["team"])

                if stats:
                    update_db(p["name"], p["team"], stats)
                    print("성공 ✅")
                    success_count += 1
                else:
                    print("실패 ❌")
                    fail_list.append(p)

                time.sleep(0.3)

            print(f"\n🎉 [FINISH] 총 {success_count}명 성공 / {len(fail_list)}명 실패")

            if fail_list:
                print("\n⚠ 실패 목록:")
                for p in fail_list:
                    print(f"   - [{p['team']}] {p['name']} (id: {p['player_id']})")
    finally:
        driver.quit()
