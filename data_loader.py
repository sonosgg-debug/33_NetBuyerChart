#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===============================================================================
33 NetBuyerChart Data Loader (data_loader.py)
===============================================================================
- 오라클 서버 SQLite 캐시 DB(krx_market_cache.db) 및 KIS 공용 토큰 연동
- 개별 종목 주가(OHLCV) 및 투자자별 순매수 거래실적 데이터 공급
- 로컬 pkl 디스크 캐시(data/cache)를 통한 초고속 즉시 반환 (KRX 트래픽 최소화)
- KIS OpenAPI TR(FHKST01010900) 폴백으로 KRX 장애 시에도 무중단 제공
===============================================================================
"""

import os
import sys
import time
import json
import pickle
import sqlite3
import datetime
from pathlib import Path
from dateutil.relativedelta import relativedelta
import requests
import pandas as pd
from dotenv import load_dotenv

# 한국거래소(KRX) 정규 휴장일 및 법정 공휴일 (2024~2027)
KRX_HOLIDAYS = {
    # 2024
    '20240101', '20240209', '20240212', '20240301', '20240410', '20240501', '20240506',
    '20240515', '20240606', '20240815', '20240916', '20240917', '20240918', '20241001',
    '20241003', '20241009', '20241225', '20241231',
    # 2025
    '20250101', '20250128', '20250129', '20250130', '20250303', '20250501', '20250505',
    '20250506', '20250606', '20250815', '20251003', '20251006', '20251007', '20251008',
    '20251009', '20251225', '20251231',
    # 2026
    '20260101', '20260216', '20260217', '20260218', '20260302', '20260501', '20260505',
    '20260525', '20260603', '20260606', '20260817', '20260924', '20260925', '20261005',
    '20261009', '20261225', '20261231',
    # 2027
    '20270101', '20270208', '20270209', '20270210', '20270301', '20270503', '20270505',
    '20270513', '20270607', '20270816', '20270914', '20270915', '20270916', '20271004',
    '20271011', '20271225', '20271231'
}

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "data" / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# -----------------------------------------------------------------------------
# 1. 오라클 서버 SQLite 캐시 DB 경로 및 상태 확인
# -----------------------------------------------------------------------------
def get_krx_db_path() -> Path:
    """오라클 서버 및 로컬 환경의 krx_market_cache.db 위치 탐색"""
    env_db = os.getenv("KRX_CACHE_DB_PATH")
    if env_db and os.path.exists(env_db):
        return Path(env_db)

    # 1) 오라클 서버 경로
    server_db = Path("/home/ubuntu/apps/data/krx_market_cache.db")
    if server_db.exists():
        return server_db

    # 2) 로컬 PC 경로 (00 Bookmarks/data)
    local_db = BASE_DIR.parent / "00 Bookmarks" / "data" / "krx_market_cache.db"
    if local_db.exists():
        return local_db

    # 3) 앱 내부 data 폴더
    app_db = BASE_DIR / "data" / "krx_market_cache.db"
    if app_db.exists():
        return app_db

    return local_db

def get_db_status() -> dict:
    """캐시 DB 연결 상태 및 최신 수집 일자 확인"""
    db_path = get_krx_db_path()
    if not db_path.exists():
        return {"connected": False, "path": str(db_path), "latest_date": None, "stock_count": 0}
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        cur = conn.cursor()
        cur.execute("SELECT MAX(date), COUNT(DISTINCT ticker) FROM stock_daily_market")
        row = cur.fetchone()
        latest_date, count = row if row else (None, 0)
        conn.close()
        return {
            "connected": True,
            "path": str(db_path),
            "latest_date": latest_date,
            "stock_count": count or 0
        }
    except Exception as e:
        return {"connected": False, "path": str(db_path), "error": str(e), "latest_date": None, "stock_count": 0}

# -----------------------------------------------------------------------------
# 2. 한투(KIS) 공용 토큰 확인 및 상태 반환
# -----------------------------------------------------------------------------
def get_kis_token_status() -> dict:
    """공용 KIS 토큰(kis_token.json) 유효성 및 만료 시간 확인"""
    candidates = [
        os.getenv("KIS_TOKEN_FILE"),
        "/home/ubuntu/apps/kis_token.json",
        str(BASE_DIR.parent / "00 API Key" / "kis_token.json"),
        r"D:\AI Investing\00 API Key\kis_token.json",
        str(BASE_DIR / "data" / "kis_token.json")
    ]
    now_ts = time.time()
    for p in candidates:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    tok = json.load(f)
                exp = tok.get("expires_at", 0)
                if tok.get("access_token") and exp > now_ts + 60:
                    exp_dt = datetime.datetime.fromtimestamp(exp)
                    hours_left = round((exp - now_ts) / 3600, 1)
                    return {
                        "available": True,
                        "path": p,
                        "expires_at": exp_dt.strftime("%Y-%m-%d %H:%M"),
                        "hours_left": hours_left
                    }
            except Exception:
                pass
    return {"available": False, "path": None, "expires_at": None, "hours_left": 0}

def get_kis_access_token() -> str:
    """공용 KIS 토큰 문자열 반환"""
    status = get_kis_token_status()
    if status["available"]:
        with open(status["path"], "r", encoding="utf-8") as f:
            return json.load(f).get("access_token")
    return None

# -----------------------------------------------------------------------------
# 3. KRX 백그라운드 자동 인증 (사용자 UI 프롬프트 없이 무인 구동)
# -----------------------------------------------------------------------------
_krx_auth_initialized = False

def setup_krx_auth():
    """백그라운드 자동 KRX 로그인 세션 설정"""
    global _krx_auth_initialized
    if _krx_auth_initialized:
        return

    # 환경변수 주입 시도
    if not os.getenv("KRX_ID") or not os.getenv("KRX_PW"):
        load_dotenv()
        env_candidates = [
            BASE_DIR / ".env",
            BASE_DIR.parent / "00 API Key" / "KRX ID&PW.txt",
            Path(r"D:\AI Investing\00 API Key\KRX ID&PW.txt"),
            Path("/home/ubuntu/apps/.env")
        ]
        for p in env_candidates:
            if p.exists():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line.startswith("KRX_ID=") or line.startswith("ID :") or line.startswith("ID:"):
                                os.environ["KRX_ID"] = line.split("=" if "=" in line else ":", 1)[1].strip().strip('"').strip("'")
                            elif line.startswith("KRX_PW=") or line.startswith("PW :") or line.startswith("PW:"):
                                os.environ["KRX_PW"] = line.split("=" if "=" in line else ":", 1)[1].strip().strip('"').strip("'")
                except Exception:
                    pass

    # PyKRX 인증 모듈에 주입
    login_id = os.getenv("KRX_ID")
    login_pw = os.getenv("KRX_PW")
    if login_id and login_pw:
        try:
            import pykrx.website.comm.auth as krx_auth
            if hasattr(krx_auth, "login_krx"):
                krx_auth.login_krx(login_id, login_pw)
            _krx_auth_initialized = True
        except Exception as e:
            print(f"[KRX Auth Notice] {e}")

# -----------------------------------------------------------------------------
# 4. 날짜 및 영업일 연산 함수
# -----------------------------------------------------------------------------
def is_krx_trading_day(date_val) -> bool:
    """한국거래소(KRX) 정규 거래일 여부 판별"""
    clean_date = str(date_val).replace('-', '').strip()
    try:
        dt = datetime.datetime.strptime(clean_date, "%Y%m%d")
        return (dt.weekday() < 5) and (clean_date not in KRX_HOLIDAYS)
    except Exception:
        return False

def get_latest_expected_trading_day(target_date: str = None) -> str:
    """가장 최근 거래 완료된 실제 KRX 정규 영업일 YYYY-MM-DD 반환"""
    from datetime import datetime as dt_cls, timezone, timedelta
    kst = timezone(timedelta(hours=9))
    now_kst = dt_cls.now(kst)

    if target_date:
        try:
            clean_date = str(target_date).replace('-', '').strip()
            cur_dt = dt_cls.strptime(clean_date, "%Y%m%d").date()
        except Exception:
            cur_dt = now_kst.date()
        for _ in range(60):
            if is_krx_trading_day(cur_dt):
                return cur_dt.strftime("%Y-%m-%d")
            cur_dt -= timedelta(days=1)
        return cur_dt.strftime("%Y-%m-%d")

    today = now_kst.date()
    if (now_kst.hour > 15 or (now_kst.hour == 15 and now_kst.minute >= 45)) and is_krx_trading_day(today):
        return today.strftime("%Y-%m-%d")

    cur_dt = today - timedelta(days=1)
    for _ in range(60):
        if is_krx_trading_day(cur_dt):
            return cur_dt.strftime("%Y-%m-%d")
        cur_dt -= timedelta(days=1)

    return cur_dt.strftime("%Y-%m-%d")

def calculate_dates(period):
    today = datetime.datetime.strptime(get_latest_expected_trading_day(), "%Y-%m-%d").date()
    if period == "1W":
        start_date = today - datetime.timedelta(weeks=1)
    elif period == "2W":
        start_date = today - datetime.timedelta(weeks=2)
    elif period == "1M":
        start_date = today - relativedelta(months=1)
    elif period == "3M":
        start_date = today - relativedelta(months=3)
    elif period == "6M":
        start_date = today - relativedelta(months=6)
    elif period == "1Y":
        start_date = today - relativedelta(years=1)
    elif period == "YTD":
        start_date = datetime.date(today.year, 1, 1)
    else:
        start_date = today - relativedelta(months=3)
        
    return start_date.strftime("%Y%m%d"), today.strftime("%Y%m%d")

# -----------------------------------------------------------------------------
# 5. 상장 종목 리스트 로드
# -----------------------------------------------------------------------------
def load_stock_tickers():
    """
    상장 종목 전체 리스트 가져오기
    1순위: 오라클 서버 SQLite 캐시 DB stock_daily_market (초고속 0.01초)
    2순위: 로컬 krx_tickers.csv
    3순위: 대표 우량주 fallback
    """
    db_path = get_krx_db_path()
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            df = pd.read_sql("""
                SELECT ticker as 티커, name as 종목 
                FROM stock_daily_market 
                WHERE date = (SELECT MAX(date) FROM stock_daily_market) 
                ORDER BY ticker
            """, conn)
            conn.close()
            if not df.empty:
                return df.set_index('티커')
        except Exception as e:
            print(f"[Tickers] DB query notice: {e}")

    csv_path = BASE_DIR / "krx_tickers.csv"
    if csv_path.exists():
        try:
            df = pd.read_csv(str(csv_path), dtype={'티커': str}, index_col='티커')
            if not df.empty and '종목' in df.columns:
                return df
        except Exception:
            pass

    fallback_data = {
        '005930': '삼성전자', '000660': 'SK하이닉스', '373220': 'LG에너지솔루션',
        '207940': '삼성바이오로직스', '005380': '현대차', '000270': '기아',
        '068270': '셀트리온', '105560': 'KB금융', '055550': '신한지주',
        '035420': 'NAVER', '005490': 'POSCO홀딩스', '012330': '현대모비스',
        '035720': '카카오', '028260': '삼성물산', '051910': 'LG화학',
        '086520': '에코프로', '247540': '에코프로비엠', '196170': '알테오젠'
    }
    return pd.DataFrame(list(fallback_data.items()), columns=['티커', '종목']).set_index('티커')

# -----------------------------------------------------------------------------
# 6. 개별종목 주가 데이터 (OHLCV) 조회
# -----------------------------------------------------------------------------
def fetch_stock_ohlcv(start_date: str, end_date: str, ticker: str) -> pd.DataFrame:
    """
    네이버 모바일 API를 최우선 사용하여 KRX 로그인 없이 240일 치 일봉 OHLCV 즉시 확보
    """
    try:
        clean_code = str(ticker).zfill(6)
        headers = {"User-Agent": "Mozilla/5.0"}
        raw_rows = []
        for p in range(1, 5):
            url = f"https://m.stock.naver.com/api/stock/{clean_code}/price?pageSize=60&page={p}"
            r = requests.get(url, headers=headers, timeout=4)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list) and len(data) > 0:
                    raw_rows.extend(data)
                else:
                    break
            else:
                break

        if raw_rows:
            parsed = []
            for item in raw_rows:
                d_str = item.get("localTradedAt", "").replace("-", "")
                if start_date <= d_str <= end_date:
                    close_p = float(str(item.get("closePrice", "0")).replace(",", ""))
                    open_p = float(str(item.get("openPrice", close_p)).replace(",", ""))
                    high_p = float(str(item.get("highPrice", close_p)).replace(",", ""))
                    low_p = float(str(item.get("lowPrice", close_p)).replace(",", ""))
                    vol = float(str(item.get("accumulatedTradingVolume", "0")).replace(",", ""))
                    parsed.append({
                        "날짜": item.get("localTradedAt"),
                        "시가": open_p,
                        "고가": high_p,
                        "저가": low_p,
                        "종가": close_p,
                        "거래량": vol
                    })
            if parsed:
                df = pd.DataFrame(parsed)
                df["날짜"] = pd.to_datetime(df["날짜"])
                df = df.set_index("날짜").sort_index()
                return df
    except Exception as e:
        print(f"[OHLCV] Naver API notice for {ticker}: {e}")

    # Fallback: pykrx
    try:
        from pykrx import stock
        df = stock.get_market_ohlcv_by_date(start_date, end_date, ticker)
        if not df.empty:
            df.index = pd.to_datetime(df.index)
            return df
    except Exception as e:
        print(f"[OHLCV] PyKRX notice for {ticker}: {e}")

    return pd.DataFrame()

# -----------------------------------------------------------------------------
# 7. 개별종목 투자자별 순매수 데이터 조회 (하이브리드 캐시)
# -----------------------------------------------------------------------------
def fetch_investor_trading_value(start_date: str, end_date: str, ticker: str) -> pd.DataFrame:
    """
    1순위: 로컬/서버 pkl 캐시 (0ms)
    2순위: 백그라운드 자동 인증 PyKRX (세부 기관 데이터 포함)
    3순위: KIS 공용 토큰 TR (FHKST01010900) 폴백 (외국인/기관/개인 수급 보장)
    """
    clean_code = str(ticker).zfill(6)
    cache_file = CACHE_DIR / f"investor_{clean_code}_{start_date}_{end_date}.pkl"
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    is_live = (end_date >= today_str)

    # 1. 디스크 캐시 확인
    if not is_live and cache_file.exists():
        try:
            with open(cache_file, "rb") as f:
                cached_df = pickle.load(f)
            if isinstance(cached_df, pd.DataFrame) and not cached_df.empty:
                return cached_df
        except Exception:
            pass

    # 2. 백그라운드 인증 후 PyKRX 호출 (상세 기관 데이터 포함)
    setup_krx_auth()
    try:
        from pykrx import stock
        df = stock.get_market_trading_value_by_date(start_date, end_date, clean_code, detail=True)
        if df is not None and not df.empty:
            df.index = pd.to_datetime(df.index)
            if not is_live:
                try:
                    with open(cache_file, "wb") as f:
                        pickle.dump(df, f)
                except Exception:
                    pass
            return df
    except Exception as e:
        print(f"[Investor] PyKRX fetch notice for {clean_code}: {e}")

    # 3. KIS 공용 토큰 OpenAPI 폴백 (외국인, 기관합계, 개인 순매수 보장)
    token = get_kis_access_token()
    app_key = os.getenv("KIS_APP_KEY")
    app_secret = os.getenv("KIS_APP_SECRET")
    if token and app_key and app_secret:
        try:
            url = "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/inquire-investor"
            headers = {
                "content-type": "application/json; charset=utf-8",
                "authorization": f"Bearer {token}",
                "appkey": app_key,
                "appsecret": app_secret,
                "tr_id": "FHKST01010900",
                "custtype": "P"
            }
            params = {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": clean_code
            }
            resp = requests.get(url, headers=headers, params=params, timeout=5)
            if resp.status_code == 200:
                raw_out = resp.json().get("output", [])
                records = []
                for row in raw_out:
                    d_raw = str(row.get("stck_bsop_date", ""))
                    if start_date <= d_raw <= end_date:
                        # KIS는 백만원 단위로 반환 -> 원 단위로 변환 (* 1,000,000)
                        prsn = float(row.get("prsn_ntby_tr_pbmn", 0)) * 1_000_000.0
                        frgn = float(row.get("frgn_ntby_tr_pbmn", 0)) * 1_000_000.0
                        orgn = float(row.get("orgn_ntby_tr_pbmn", 0)) * 1_000_000.0
                        records.append({
                            "날짜": f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:]}",
                            "개인": prsn,
                            "외국인": frgn,
                            "기관합계": orgn,
                            "연기금": 0.0,
                            "투신": 0.0,
                            "사모": 0.0
                        })
                if records:
                    kis_df = pd.DataFrame(records)
                    kis_df["날짜"] = pd.to_datetime(kis_df["날짜"])
                    kis_df = kis_df.set_index("날짜").sort_index()
                    return kis_df
        except Exception as e_kis:
            print(f"[Investor] KIS API fallback notice: {e_kis}")

    return pd.DataFrame()

# -----------------------------------------------------------------------------
# 8. 최종 결합 데이터 처리 함수
# -----------------------------------------------------------------------------
def fetch_and_process_data(start_date: str, end_date: str, ticker: str):
    """주가 데이터와 투자자 거래실적 데이터를 병합하여 반환"""
    try:
        # 1. 주가 데이터 (OHLCV)
        df_price = fetch_stock_ohlcv(start_date, end_date, ticker)
        if df_price.empty:
            return pd.DataFrame(), None, "주가 데이터를 가져오지 못했습니다. 네트워크 상태를 확인해 주세요."

        # 2. 투자자별 순매수 데이터
        df_trading = fetch_investor_trading_value(start_date, end_date, ticker)
        if df_trading.empty:
            return pd.DataFrame(), None, "투자자 순매수 데이터가 존재하지 않습니다."

        price_range = f"{df_price.index[0].strftime('%Y-%m-%d')} ~ {df_price.index[-1].strftime('%Y-%m-%d')}"
        trading_range = f"{df_trading.index[0].strftime('%Y-%m-%d')} ~ {df_trading.index[-1].strftime('%Y-%m-%d')}"
        info_msg = (
            f'<div style="font-size: 0.8rem; color: #BDC1C6; line-height: 1.4; margin-bottom: 5px;">'
            f'📈 <b>주가 범위</b>: {price_range} | 💰 <b>수급 범위</b>: {trading_range}'
            f'</div>'
        )

        df_price.index = pd.to_datetime(df_price.index)
        df_trading.index = pd.to_datetime(df_trading.index)

        # 기관합계 컬럼 보정
        기관_항목 = ["금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금"]
        exist_cols = [c for c in 기관_항목 if c in df_trading.columns]
        if exist_cols and "기관합계" not in df_trading.columns:
            df_trading["기관합계"] = df_trading[exist_cols].sum(axis=1)

        # 원 -> 억원 단위 변환
        for col in df_trading.columns:
            df_trading[col] = df_trading[col] / 100_000_000.0

        # 결합 (inner join)
        df_combined = df_price[['종가']].join(df_trading, how='inner')
        df_combined.rename(columns={'종가': '주가'}, inplace=True)

        return df_combined, info_msg, None
    except Exception as e:
        return pd.DataFrame(), None, f"데이터 처리 중 오류가 발생했습니다: {e}"
