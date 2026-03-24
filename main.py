import os
import asyncio
import aiohttp
import feedparser
from datetime import datetime, time
import pytz
from telegram import Bot
from telegram.error import TelegramError
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ─── 환경변수에서 키 불러오기 ───────────────────────────────────────────
TELEGRAM_TOKEN   = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
DART_API_KEY     = os.environ["DART_API_KEY"]

KST = pytz.timezone("Asia/Seoul")
bot = Bot(token=TELEGRAM_TOKEN)

# ════════════════════════════════════════════════════════════════════════
# 1) 오전 7:30 – 미국 시장 브리핑
# ════════════════════════════════════════════════════════════════════════

NEWS_FEEDS_GLOBAL = {
    "WSJ 마켓":     "https://feeds.a.dj.com/rss/RSSMarketsMain.xml",
    "Reuters 비즈": "https://feeds.reuters.com/reuters/businessNews",
    "Bloomberg":   "https://feeds.bloomberg.com/markets/news.rss",
}

NEWS_FEEDS_KOREA = {
    "한국경제":      "https://www.hankyung.com/feed/industry",
    "매일경제":      "https://www.mk.co.kr/rss/30000001/",
    "연합뉴스 산업": "https://www.yna.co.kr/rss/industry.xml",
}

SECTORS = {
    "기술 (XLK)":        "XLK",
    "에너지 (XLE)":      "XLE",
    "금융 (XLF)":        "XLF",
    "헬스케어 (XLV)":    "XLV",
    "반도체 (SOXX)":     "SOXX",
    "소비재 (XLY)":      "XLY",
    "유틸리티 (XLU)":    "XLU",
}

async def fetch_yahoo_quote(session, symbol: str) -> dict:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=2d"
    headers = {"User-Agent": "Mozilla/5.0"}
    async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as r:
        data = await r.json()
    meta   = data["chart"]["result"][0]["meta"]
    price  = meta["regularMarketPrice"]
    prev   = meta["chartPreviousClose"]
    chg    = ((price - prev) / prev) * 100
    return {"symbol": symbol, "price": price, "change": chg}

async def fetch_fear_greed(session) -> str:
    urls = [
        "https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
        "https://fear-and-greed-index.p.rapidapi.com/v1/fgi",
    ]
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    for url in urls:
        try:
            async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as r:
                data = await r.json(content_type=None)
            if "fear_and_greed" in data:
                score  = float(data["fear_and_greed"]["score"])
                rating = data["fear_and_greed"]["rating"]
            elif "fgi" in data:
                score  = float(data["fgi"]["now"]["value"])
                rating = data["fgi"]["now"]["valueText"]
            else:
                continue
            rating_kr = {
                "Extreme Fear": "극도의 공포",
                "Fear":         "공포",
                "Neutral":      "중립",
                "Greed":        "탐욕",
                "Extreme Greed":"극도의 탐욕",
            }.get(rating, rating)
            return f"{score:.1f} / 100  ({rating_kr})"
        except Exception as e:
            print(f"Fear&Greed 요청 실패 ({url}): {e}")
            continue
    return "데이터 조회 실패"

async def fetch_news_headlines(feeds: dict, count: int = 3) -> list:
    headlines = []
    for source, url in feeds.items():
        try:
            feed = feedparser.parse(url)
            if feed.entries:
                entry = feed.entries[0]
                title = entry.get("title", "").strip()
                link  = entry.get("link", "")
                if title:
                    headlines.append(f"  • [{source}] [{title}]({link})")
        except Exception as e:
            print(f"뉴스 피드 오류 ({source}): {e}")
    return headlines[:count]

def arrow(chg: float) -> str:
    return "🔴▼" if chg < 0 else "🟢▲"

async def send_morning_briefing():
    async with aiohttp.ClientSession() as session:
        nasdaq = await fetch_yahoo_quote(session, "^IXIC")
        snp    = await fetch_yahoo_quote(session, "^GSPC")
        fg = await fetch_fear_greed(session)
        sector_lines = []
        for name, sym in SECTORS.items():
            q = await fetch_yahoo_quote(session, sym)
            sector_lines.append(f"  {arrow(q['change'])} {name}: {q['change']:+.2f}%")

    news_lines = await fetch_news_headlines(NEWS_FEEDS_GLOBAL, count=3)
    if not news_lines:
        news_lines = ["  뉴스를 불러오지 못했어요"]

    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "📊 *미국 시장 모닝 브리핑*",
        f"🕐 {datetime.now(KST).strftime('%Y-%m-%d %H:%M')} KST",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "*📈 주요 지수*",
        f"  {arrow(nasdaq['change'])} 나스닥:  {nasdaq['price']:,.2f}  ({nasdaq['change']:+.2f}%)",
        f"  {arrow(snp['change'])} S&P 500: {snp['price']:,.2f}  ({snp['change']:+.2f}%)",
        "",
        "*😨 Fear & Greed 지수*",
        f"  {fg}",
        "",
        "*🏭 섹터별 변동률*",
    ] + sector_lines + [
        "",
        "*📰 주요 뉴스 헤드라인*",
    ] + news_lines + ["━━━━━━━━━━━━━━━━━━━━━━━━"]

    await bot.send_message(
        chat_id=TELEGRAM_CHAT_ID,
        text="\n".join(lines),
        parse_mode="Markdown"
    )
    print(f"[{datetime.now(KST)}] 모닝 브리핑 전송 완료")


# ════════════════════════════════════════════════════════════════════════
# 2) 뉴스 헤드라인 별도 알림 (3시간마다)
# ════════════════════════════════════════════════════════════════════════

async def send_news_alert():
    global_lines = await fetch_news_headlines(NEWS_FEEDS_GLOBAL, count=3)
    korea_lines  = await fetch_news_headlines(NEWS_FEEDS_KOREA, count=3)

    if not global_lines and not korea_lines:
        return

    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "📰 *주요 뉴스 헤드라인*",
        f"🕐 {now_str} KST",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "*🌐 해외 뉴스*",
    ] + (global_lines if global_lines else ["  뉴스를 불러오지 못했어요"]) + [
        "",
        "*🇰🇷 국내 산업 뉴스*",
    ] + (korea_lines if korea_lines else ["  뉴스를 불러오지 못했어요"]) + [
        "━━━━━━━━━━━━━━━━━━━━━━━━"
    ]

    await bot.send_message(
        chat_id=TELEGRAM_CHAT_ID,
        text="\n".join(lines),
        parse_mode="Markdown",
        disable_web_page_preview=True
    )
    print(f"[{datetime.now(KST)}] 뉴스 알림 전송 완료")


# ════════════════════════════════════════════════════════════════════════
# 3) DART – 주요 기관 지분 변동 실시간 감시
# ════════════════════════════════════════════════════════════════════════

WATCH_INSTITUTIONS = [
    "국민연금",
    "삼성자산운용",
    "미래에셋자산운용",
    "한국투자",
    "KB자산운용",
    "신한자산운용",
]

seen_dart_ids: set = set()

async def fetch_dart_major_holdings(session) -> list:
    url = "https://opendart.fss.or.kr/api/majorstock.json"
    params = {
        "crtfc_key": DART_API_KEY,
        "page_no":   "1",
        "page_count":"40",
    }
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
        data = await r.json(content_type=None)
    if data.get("status") != "000":
        return []
    return data.get("list", [])

async def check_dart():
    global seen_dart_ids
    async with aiohttp.ClientSession() as session:
        items = await fetch_dart_major_holdings(session)

    for item in items:
        doc_id    = item.get("rcept_no", "")
        reporter  = item.get("repror_nm", "")
        corp_name = item.get("corp_name", "")
        stock_type= item.get("stkqy_irds_nm", "")
        hold_ratio= item.get("stkqy_irds_rate", "")
        rcept_dt  = item.get("rcept_dt", "")

        if doc_id in seen_dart_ids:
            continue
        if not any(kw in reporter for kw in WATCH_INSTITUTIONS):
            continue

        seen_dart_ids.add(doc_id)

        msg = (
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🏦 *DART 기관 지분 변동 알림*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 보고 기관: *{reporter}*\n"
            f"🏢 대상 종목: {corp_name}\n"
            f"📊 주식 종류: {stock_type}\n"
            f"📉 보유 변동: {hold_ratio}%\n"
            f"📅 접수일: {rcept_dt}\n"
            f"🔗 [공시 보기](https://dart.fss.or.kr/dsaf001/main.do?rcpNo={doc_id})\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━"
        )
        try:
            await bot.send_message(
                chat_id=TELEGRAM_CHAT_ID,
                text=msg,
                parse_mode="Markdown",
                disable_web_page_preview=True
            )
            print(f"[{datetime.now(KST)}] DART 알림 전송: {reporter} / {corp_name}")
        except TelegramError as e:
            print(f"DART 전송 오류: {e}")


# ════════════════════════════════════════════════════════════════════════
# 4) KITA – 한국 메모리 반도체 수출 데이터
# ════════════════════════════════════════════════════════════════════════

last_kita_data: dict = {}

async def fetch_kita_memory_export(session) -> dict | None:
    url = "https://www.kita.net/openApi/tradeStats/getExportStats.do"
    params = {
        "serviceKey": "KITA_FREE",
        "hsSgn":      "854232",
        "statYymm":   datetime.now(KST).strftime("%Y%m"),
        "natCd":      "000",
        "type":       "json",
    }
    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
            data = await r.json(content_type=None)
        return data
    except Exception as e:
        print(f"KITA 요청 오류: {e}")
        return None

async def check_kita():
    global last_kita_data
    async with aiohttp.ClientSession() as session:
        data = await fetch_kita_memory_export(session)

    if not data:
        return

    key = str(data)
    if key == str(last_kita_data):
        return
    last_kita_data = data

    try:
        items = data.get("data") or data.get("list") or []
        if not items:
            return
        latest = items[0]

        export_amt   = latest.get("expAmt",   latest.get("expDlr",  "N/A"))
        export_qty   = latest.get("expQty",   latest.get("expKg",   "N/A"))
        unit_price   = latest.get("unitPrice","N/A")
        period       = latest.get("statYymm", datetime.now(KST).strftime("%Y%m"))

        msg = (
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🇰🇷 *KITA 메모리 반도체 수출 업데이트*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 기준월: {period[:4]}년 {period[4:]}월\n"
            f"💵 수출 금액: {float(export_amt):,.0f} 천달러\n"
            f"📦 수출 중량: {float(export_qty):,.0f} kg\n"
            f"💲 수출 단가: {unit_price}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━"
        )
        await bot.send_message(
            chat_id=TELEGRAM_CHAT_ID,
            text=msg,
            parse_mode="Markdown"
        )
        print(f"[{datetime.now(KST)}] KITA 알림 전송 완료")
    except Exception as e:
        print(f"KITA 파싱 오류: {e}")


# ════════════════════════════════════════════════════════════════════════
# 5) 52주 신고가 / 신저가 알림 (매일 장 마감 후 15:40)
# ════════════════════════════════════════════════════════════════════════

async def fetch_52week_stocks(session, mode: str) -> list:
    """
    네이버 금융에서 52주 신고가/신저가 종목 스크래핑
    mode: 'high' or 'low'
    """
    if mode == "high":
        url = "https://finance.naver.com/sise/sise_high.naver"
    else:
        url = "https://finance.naver.com/sise/sise_low.naver"

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept-Language": "ko-KR,ko;q=0.9",
    }
    results = []
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            html = await r.text(encoding="euc-kr", errors="replace")

        import re
        # 종목명, 코드, 변동률 파싱
        pattern = re.compile(
            r'code=([A-Z0-9]+).*?>([ \w가-힣]+)</a>.*?'
            r'<td[^>]*>([\d,]+)</td>.*?'   # 현재가
            r'<td[^>]*>.*?([\d.]+)%',
            re.DOTALL
        )
        # 더 간단한 파싱: 종목명과 등락률
        name_pattern = re.compile(r'sise_item\.naver\?code=(\w+)[^>]*>([\w\s가-힣·&;]+)</a>')
        rate_pattern  = re.compile(r'([\+\-]?\d+\.\d+)%')

        names = name_pattern.findall(html)
        rates = rate_pattern.findall(html)

        for i, (code, name) in enumerate(names[:10]):
            name = name.strip()
            rate = rates[i] if i < len(rates) else "N/A"
            if name:
                results.append({"code": code, "name": name, "rate": rate})
    except Exception as e:
        print(f"52주 스크래핑 오류: {e}")
    return results[:10]

async def fetch_stock_news(session, stock_name: str) -> str:
    """네이버 금융 뉴스에서 종목 관련 최신 헤드라인 1개 가져오기"""
    try:
        url = f"https://m.stock.naver.com/api/json/search/searchNews.nhn?query={stock_name}&pageSize=1"
        headers = {"User-Agent": "Mozilla/5.0"}
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as r:
            data = await r.json(content_type=None)
        items = data.get("result", {}).get("newsList", [])
        if items:
            return items[0].get("title", "").strip()
    except Exception:
        pass
    return ""

async def send_52week_alert():
    async with aiohttp.ClientSession() as session:
        highs = await fetch_52week_stocks(session, "high")
        lows  = await fetch_52week_stocks(session, "low")

        # 각 종목별 관련 뉴스 1개씩 가져오기
        high_lines = []
        for s in highs[:7]:
            news = await fetch_stock_news(session, s["name"])
            line = f"  📌 *{s['name']}* ({s['rate']}%)"
            if news:
                line += f"\n      📰 {news[:40]}..."
            high_lines.append(line)

        low_lines = []
        for s in lows[:7]:
            news = await fetch_stock_news(session, s["name"])
            line = f"  📌 *{s['name']}* ({s['rate']}%)"
            if news:
                line += f"\n      📰 {news[:40]}..."
            low_lines.append(line)

    now_str = datetime.now(KST).strftime("%Y-%m-%d")
    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "📊 *52주 신고가 / 신저가*",
        f"📅 {now_str} 장 마감",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "*🚀 52주 신고가 종목*",
    ] + (high_lines if high_lines else ["  데이터 없음"]) + [
        "",
        "*📉 52주 신저가 종목*",
    ] + (low_lines if low_lines else ["  데이터 없음"]) + [
        "━━━━━━━━━━━━━━━━━━━━━━━━"
    ]

    await bot.send_message(
        chat_id=TELEGRAM_CHAT_ID,
        text="\n".join(lines),
        parse_mode="Markdown",
        disable_web_page_preview=True
    )
    print(f"[{datetime.now(KST)}] 52주 신고가/신저가 알림 전송 완료")


# ════════════════════════════════════════════════════════════════════════
# 스케줄러 설정 & 실행
# ════════════════════════════════════════════════════════════════════════

async def main():
    scheduler = AsyncIOScheduler(timezone=KST)

    # 매일 오전 7:30 – 모닝 브리핑
    scheduler.add_job(send_morning_briefing, "cron", hour=7, minute=30)

    # 매 3시간마다 – 뉴스 헤드라인 별도 알림
    scheduler.add_job(send_news_alert, "interval", hours=3)

    # 매 10분마다 – DART 기관 지분 변동 체크
    scheduler.add_job(check_dart, "interval", minutes=10)

    # 매 30분마다 – KITA 수출 데이터 체크
    scheduler.add_job(check_kita, "interval", minutes=30)

    # 매일 15:40 – 52주 신고가/신저가 알림 (장 마감 후)
    scheduler.add_job(send_52week_alert, "cron", hour=15, minute=40)

    scheduler.start()
    print(f"[{datetime.now(KST)}] ✅ 봇 시작됨 – 스케줄러 실행 중")

    await send_morning_briefing()
    await check_dart()
    await check_kita()

    while True:
        await asyncio.sleep(60)

if __name__ == "__main__":
    asyncio.run(main())
