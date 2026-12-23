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
import numpy as np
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

    # 2) 로컬 PC 경로 (00 InvestingHub / 00 Bookmarks)
    for hub_name in ("00 InvestingHub", "00 Bookmarks"):
        local_db = BASE_DIR.parent / hub_name / "data" / "krx_market_cache.db"
        if local_db.exists():
            return local_db

    # 3) 앱 내부 data 폴더
    app_db = BASE_DIR / "data" / "krx_market_cache.db"
    if app_db.exists():
        return app_db

    return BASE_DIR.parent / "00 InvestingHub" / "data" / "krx_market_cache.db"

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
_krx_auth_last_failed_ts = 0.0

def setup_krx_auth(force: bool = False):
    """백그라운드 자동 KRX 로그인 세션 설정 (실패 시 60초 쿨다운으로 반복 지연 방지)"""
    global _krx_auth_initialized, _krx_auth_last_failed_ts
    if _krx_auth_initialized and not force:
        return True
    if not force and _krx_auth_last_failed_ts > 0 and (time.time() - _krx_auth_last_failed_ts) < 60:
        return False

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
            _krx_auth_last_failed_ts = 0.0
            return True
        except Exception as e:
            _krx_auth_last_failed_ts = time.time()
            print(f"[KRX Auth Notice] {e}")
    return False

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
        for p in range(1, 8):
            url = f"https://m.stock.naver.com/api/stock/{clean_code}/price?pageSize=60&page={p}"
            r = requests.get(url, headers=headers, timeout=4)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list) and len(data) > 0:
                    raw_rows.extend(data)
                    oldest_d = data[-1].get("localTradedAt", "").replace("-", "")
                    if oldest_d and oldest_d < start_date:
                        break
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
# 7-2. 개별종목 일별 시가총액/거래대금 조회 (캐시 + DB 폴백)
# -----------------------------------------------------------------------------
def _get_latest_shares_from_db(ticker: str):
    """SQLite 캐시 DB에서 개별 종목의 최신 상장주식수 조회 (KRX 폴백용)"""
    db_path = get_krx_db_path()
    if not db_path.exists():
        return None
    clean_code = str(ticker).zfill(6)
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        cur = conn.cursor()
        cur.execute(
            "SELECT shares FROM stock_daily_market WHERE ticker = ? ORDER BY date DESC LIMIT 1",
            (clean_code,),
        )
        row = cur.fetchone()
        conn.close()
        if row and row[0] and float(row[0]) > 0:
            return float(row[0])
    except Exception:
        pass
    return None


def fetch_stock_market_cap_by_date(start_date: str, end_date: str, ticker: str) -> pd.DataFrame:
    """
    개별 종목의 일별 시가총액·거래대금 조회
    1순위: 로컬 pkl 캐시
    2순위: PyKRX stock.get_market_cap_by_date
    """
    clean_code = str(ticker).zfill(6)
    cache_file = CACHE_DIR / f"stock_cap_{clean_code}_{start_date}_{end_date}.pkl"
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    is_live = (end_date >= today_str)

    if not is_live and cache_file.exists():
        try:
            with open(cache_file, "rb") as f:
                cached = pickle.load(f)
            if isinstance(cached, pd.DataFrame) and not cached.empty:
                return cached
        except Exception:
            pass

    setup_krx_auth()
    try:
        from pykrx import stock
        df = stock.get_market_cap_by_date(start_date, end_date, clean_code)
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
        print(f"[StockCap] PyKRX fetch notice for {clean_code}: {e}")

    return pd.DataFrame()


# -----------------------------------------------------------------------------
# 8. 최종 결합 데이터 처리 및 개별종목 수급 지표 연산 함수
# -----------------------------------------------------------------------------
def fetch_and_process_data(start_date: str, end_date: str, ticker: str):
    """
    주가 데이터와 투자자 거래실적·시총·거래대금 데이터를 병합하여 반환.
    20일 롤링 Z-Score 및 멀티 기간 누적 분석을 위해 선행 버퍼(최소 60영업일 확보)를 함께 로드하여
    반환 DataFrame의 attrs['df_full']에 보관합니다.
    """
    try:
        start_dt = datetime.datetime.strptime(start_date, "%Y%m%d").date()
        end_dt = datetime.datetime.strptime(end_date, "%Y%m%d").date()
        # 선행 버퍼: 조회 시작일보다 40일 이전 또는 종료일 기준 100일 이전 중 더 이른 날짜
        ext_start_dt = min(start_dt - datetime.timedelta(days=40), end_dt - datetime.timedelta(days=100))
        ext_start_date = ext_start_dt.strftime("%Y%m%d")

        # 1. 주가 데이터 (OHLCV)
        df_price_ext = fetch_stock_ohlcv(ext_start_date, end_date, ticker)
        if df_price_ext.empty:
            return pd.DataFrame(), None, "주가 데이터를 가져오지 못했습니다. 네트워크 상태를 확인해 주세요."

        # 2. 투자자별 순매수 데이터 (선행 버퍼 포함)
        df_trading_ext = fetch_investor_trading_value(ext_start_date, end_date, ticker)
        if df_trading_ext.empty:
            return pd.DataFrame(), None, "투자자 순매수 데이터가 존재하지 않습니다."

        df_price_ext.index = pd.to_datetime(df_price_ext.index)
        df_trading_ext.index = pd.to_datetime(df_trading_ext.index)

        # 기관합계 컬럼 보정
        기관_항목 = ["금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금"]
        exist_cols = [c for c in 기관_항목 if c in df_trading_ext.columns]
        if exist_cols and "기관합계" not in df_trading_ext.columns:
            df_trading_ext["기관합계"] = df_trading_ext[exist_cols].sum(axis=1)

        # 투신+사모+연기금 합산 컬럼 생성
        abc_cols = [c for c in ["투신", "사모", "연기금"] if c in df_trading_ext.columns]
        if abc_cols:
            df_trading_ext["투신+사모+연기금"] = df_trading_ext[abc_cols].sum(axis=1)

        # 원 -> 억원 단위 변환
        for col in df_trading_ext.columns:
            df_trading_ext[col] = df_trading_ext[col] / 100_000_000.0

        # 3. 일별 시가총액/거래대금 결합 (PyKRX 우선, 실패 시 DB 상장주식수·거래량 기반 근사 폴백)
        df_cap_ext = fetch_stock_market_cap_by_date(ext_start_date, end_date, ticker)
        base_cols = [c for c in ["종가", "거래량"] if c in df_price_ext.columns]
        df_full = df_price_ext[base_cols].join(df_trading_ext, how="inner")
        df_full.rename(columns={"종가": "주가"}, inplace=True)

        if not df_cap_ext.empty and "시가총액" in df_cap_ext.columns and "거래대금" in df_cap_ext.columns:
            df_full["시가총액_원"] = df_cap_ext["시가총액"].reindex(df_full.index)
            df_full["거래대금_원"] = df_cap_ext["거래대금"].reindex(df_full.index)
        else:
            df_full["시가총액_원"] = np.nan
            df_full["거래대금_원"] = np.nan

        # 결측치 폴백 보정
        if df_full["시가총액_원"].isna().any():
            latest_shares = _get_latest_shares_from_db(ticker)
            if latest_shares:
                df_full["시가총액_원"] = df_full["시가총액_원"].fillna(df_full["주가"] * latest_shares)
        if df_full["거래대금_원"].isna().any() and "거래량" in df_full.columns:
            df_full["거래대금_원"] = df_full["거래대금_원"].fillna(df_full["주가"] * df_full["거래량"])

        # 사용자가 선택한 조회 기간으로 슬라이싱
        start_ts = pd.to_datetime(start_date)
        end_ts = pd.to_datetime(end_date)
        df_combined = df_full.loc[(df_full.index >= start_ts) & (df_full.index <= end_ts)].copy()
        if df_combined.empty:
            df_combined = df_full.copy()

        price_range = f"{df_combined.index[0].strftime('%Y-%m-%d')} ~ {df_combined.index[-1].strftime('%Y-%m-%d')}"
        trading_range = f"{df_combined.index[0].strftime('%Y-%m-%d')} ~ {df_combined.index[-1].strftime('%Y-%m-%d')}"
        info_msg = (
            f'<div style="font-size: 0.8rem; color: #BDC1C6; line-height: 1.4; margin-bottom: 5px;">'
            f'📈 <b>주가 범위</b>: {price_range} | 💰 <b>수급 범위</b>: {trading_range}'
            f'</div>'
        )

        # 확장 데이터프레임 첨부 (롤링 ZScore 및 멀티 기간 누적 지표 계산용)
        df_combined.attrs["df_full"] = df_full
        return df_combined, info_msg, None
    except Exception as e:
        return pd.DataFrame(), None, f"데이터 처리 중 오류가 발생했습니다: {e}"


def build_single_stock_analytics(
    df_combined: pd.DataFrame,
    investor: str,
    period_label: str = "3M",
):
    """
    개별종목 대시보드용 2개 분석 테이블 생성:
    1) df_daily_detail: 일별 주가, 순매수(억원), 수급강도(%), 수급지배력(%), 20일 롤링 ZScore
    2) df_period_summary: 1일/3일/5일/20일/선택기간 멀티 기간 누적 수급 지표 요약
    """
    df_full = df_combined.attrs.get("df_full", df_combined).copy()
    if df_full.empty or investor not in df_full.columns:
        return pd.DataFrame(), pd.DataFrame()

    s_inv = df_full[investor].astype(float)
    s_inv_krw = s_inv * 100_000_000.0
    mkt_cap = df_full["시가총액_원"].replace(0, np.nan) if "시가총액_원" in df_full.columns else pd.Series(np.nan, index=df_full.index)
    turnover = df_full["거래대금_원"].replace(0, np.nan) if "거래대금_원" in df_full.columns else pd.Series(np.nan, index=df_full.index)

    # 1. 전체 구간 기준 일별 지표 연산 (조회 시작일 첫 행부터 20일 ZScore 정상 산출)
    df_full["_수급강도"] = ((s_inv_krw / mkt_cap) * 100.0).replace([np.inf, -np.inf], np.nan).round(2)
    df_full["_수급지배력"] = ((s_inv_krw / turnover) * 100.0).replace([np.inf, -np.inf], np.nan).round(2)

    roll_mean = s_inv.rolling(window=20, min_periods=5).mean()
    roll_std = s_inv.rolling(window=20, min_periods=5).std().replace(0, np.nan)
    df_full["_ZScore"] = ((s_inv - roll_mean) / roll_std).replace([np.inf, -np.inf], np.nan).round(2)

    # 선택 기간 슬라이스 -> 일별 데이터 상세 테이블
    df_sel = df_full.reindex(df_combined.index).copy()
    inv_col_name = f"{investor} 순매수 (억원)"
    df_daily_detail = pd.DataFrame(index=df_sel.index)
    df_daily_detail["주가"] = df_sel["주가"]
    df_daily_detail[inv_col_name] = df_sel[investor].round(2)
    df_daily_detail["수급강도(%)"] = df_sel["_수급강도"]
    df_daily_detail["수급지배력(%)"] = df_sel["_수급지배력"]
    df_daily_detail["ZScore"] = df_sel["_ZScore"]
    df_daily_detail.index = df_daily_detail.index.strftime("%Y-%m-%d")
    df_daily_detail = df_daily_detail.sort_index(ascending=False)

    # 2. 멀티 기간 누적 요약 테이블 (1일 / 3일 / 5일 / 20일 / 선택기간)
    latest_close = float(df_full["주가"].iloc[-1])
    latest_mkt_cap = float(mkt_cap.iloc[-1]) if pd.notna(mkt_cap.iloc[-1]) else np.nan
    total_avail = len(df_full)

    def _calc_rolling_z(n_days: int):
        if n_days > 20 or total_avail < max(5, n_days):
            return np.nan
        sub_s = s_inv.tail(20) if n_days <= 5 else s_inv.tail(60)
        rolled = sub_s if n_days == 1 else sub_s.rolling(window=n_days).sum().dropna()
        if len(rolled) < 5:
            return np.nan
        std_val = rolled.std()
        if pd.isna(std_val) or std_val == 0:
            return np.nan
        return round(float((rolled.iloc[-1] - rolled.mean()) / std_val), 2)

    def _summarize_slice(label: str, sub_df: pd.DataFrame, fixed_days=None):
        n_len = len(sub_df)
        if n_len == 0:
            return None
        inv_s = sub_df[investor].astype(float)
        cum_net_eok = float(inv_s.sum())
        cum_net_krw = cum_net_eok * 100_000_000.0

        t_s = sub_df["거래대금_원"].dropna() if "거래대금_원" in sub_df.columns else pd.Series(dtype=float)
        avg_turn_eok = round(float(t_s.mean() / 100_000_000.0), 0) if not t_s.empty else np.nan
        sum_turn_krw = float(t_s.sum()) if not t_s.empty else 0.0

        # 누적 수급강도(%): 20일 이하는 최신 시총 기준, 20일 초과는 기간 평균 시총 기준 (분모 왜곡 방지)
        if n_len <= 20:
            cap_denom = latest_mkt_cap
        else:
            cap_s = sub_df["시가총액_원"].dropna() if "시가총액_원" in sub_df.columns else pd.Series(dtype=float)
            cap_denom = float(cap_s.mean()) if not cap_s.empty else latest_mkt_cap
        cum_intensity = round((cum_net_krw / cap_denom) * 100.0, 2) if (pd.notna(cap_denom) and cap_denom > 0) else np.nan
        cum_dominance = round((cum_net_krw / sum_turn_krw) * 100.0, 2) if sum_turn_krw > 0 else np.nan

        z_val = _calc_rolling_z(fixed_days if fixed_days is not None else n_len)

        # 순매수일(비율) & 최근 연속 순매수일 & 수급폭발일(Z>=2.0)
        buy_days = int((inv_s > 0).sum())
        buy_ratio = (buy_days / n_len) * 100.0
        consec_days = 0
        for v in reversed(inv_s.values):
            if v > 0:
                consec_days += 1
            else:
                break
        burst_days = int((sub_df["_ZScore"] >= 2.0).sum())

        # 기간 주가 등락률(%)
        first_idx = sub_df.index[0]
        pos_in_full = df_full.index.get_loc(first_idx)
        if isinstance(pos_in_full, slice):
            pos_in_full = pos_in_full.start
        base_price = float(df_full["주가"].iloc[pos_in_full - 1]) if pos_in_full > 0 else float(sub_df["주가"].iloc[0])
        ret_pct = round(((latest_close / base_price) - 1.0) * 100.0, 2) if base_price > 0 else np.nan

        # 추정 매집 평단가 (순매수 > 0 일의 종가 가중평균) 및 현재가 괴리율
        pos_df = sub_df[inv_s > 0]
        if not pos_df.empty and float(pos_df[investor].sum()) > 0:
            est_price = float((pos_df["주가"] * pos_df[investor]).sum() / pos_df[investor].sum())
            gap_pct = ((latest_close / est_price) - 1.0) * 100.0
            est_price_str = f"{est_price:,.0f}원 ({gap_pct:+.1f}%)"
        else:
            est_price_str = "—"

        return {
            "구간": label,
            "평균거래대금(억)": avg_turn_eok,
            "누적순매수(억)": int(round(cum_net_eok, 0)),
            "누적수급강도(%)": cum_intensity,
            "누적수급지배력(%)": cum_dominance,
            "ZScore": z_val,
            "순매수일(비율)": f"{buy_days}/{n_len}일 ({buy_ratio:.0f}%)",
            "연속순매수": f"{consec_days}일",
            "수급폭발(Z≥2)": f"{burst_days}일",
            "주가등락률(%)": ret_pct,
            "추정평단가(괴리율)": est_price_str,
        }

    summary_rows = []
    for n_d, lbl in [(1, "1일"), (3, "3일"), (5, "5일"), (10, "10일"), (20, "20일")]:
        if total_avail >= n_d:
            row = _summarize_slice(lbl, df_full.tail(n_d), fixed_days=n_d)
            if row:
                summary_rows.append(row)

    sel_row = _summarize_slice(f"선택기간 ({period_label}, {len(df_sel)}일)", df_sel, fixed_days=len(df_sel))
    if sel_row:
        summary_rows.append(sel_row)

    df_period_summary = pd.DataFrame(summary_rows)
    return df_daily_detail, df_period_summary


# -----------------------------------------------------------------------------
# 9. 메이저 수급 누적 현황 (1일 / 3일 / 5일 / 10일 / 20일) 조회 및 엑셀 생성
# -----------------------------------------------------------------------------
MAJORS_SHEET_NAMES = ["1일누적", "3일누적", "5일누적", "10일누적", "20일누적"]

# 내부 DataFrame / 웹 미리보기용 고유 컬럼명 (20개)
MAJORS_EXCEL_COLUMNS = [
    "종목코드",
    "종목명",
    "시장",
    "시가총액(억)",
    "20일 평균거래대금(억)",
    "기간 평균거래대금(억)",
    "외국인",
    "외국인 수급강도(%)",
    "외국인 수급지배력(%)",
    "외국인 ZScore",
    "외국인 순매수일",
    "기관",
    "연기금",
    "투신",
    "사모펀드",
    "사모 수급강도(%)",
    "사모 수급지배력(%)",
    "사모 ZScore",
    "사모 순매수일",
    "양매수여부",
]

# 엑셀 시트 1행 표시 헤더명 (MajorsNetBuying_YYYY-MM-DD.xlsx 양식 일치)
MAJORS_EXCEL_HEADER_MAP = {
    "외국인 수급강도(%)": "수급강도(%)",
    "외국인 수급지배력(%)": "수급지배력(%)",
    "외국인 ZScore": "ZScore",
    "외국인 순매수일": "순매수일",
    "사모 수급강도(%)": "수급강도(%)",
    "사모 수급지배력(%)": "수급지배력(%)",
    "사모 ZScore": "ZScore",
    "사모 순매수일": "순매수일",
}

MAJORS_INVESTOR_SPECS = [
    ("외국인", "외국인"),
    ("기관합계", "기관"),
    ("연기금", "연기금"),
    ("투신", "투신"),
    ("사모", "사모펀드"),
]


def get_historical_business_days(target_date: str, days_needed: int) -> list:
    """기준일(YYYYMMDD)을 포함하여 과거로 N개의 실제 KRX 영업일 리스트(오름차순) 반환"""
    clean_date = str(target_date).replace("-", "").strip()
    dt = datetime.datetime.strptime(clean_date, "%Y%m%d").date()
    days = []
    for _ in range(max(days_needed * 3, 60)):
        d_str = dt.strftime("%Y%m%d")
        if is_krx_trading_day(d_str):
            days.append(d_str)
            if len(days) >= days_needed:
                break
        dt -= datetime.timedelta(days=1)
    days.sort()
    return days


def fetch_market_cap_from_db(date_str: str, market: str = "ALL"):
    """SQLite 캐시 DB에서 특정 일자의 전종목 시가총액/거래대금/종목명 즉시 조회"""
    db_path = get_krx_db_path()
    if not db_path.exists():
        return None

    clean_date = str(date_str).replace("-", "").strip()
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        if market in ["KOSPI", "KOSDAQ"]:
            query = """
            SELECT ticker, name as 종목명, close as 종가, market_cap as 시가총액,
                   trading_volume as 거래량, trading_value as 거래대금, shares as 상장주식수, market
            FROM stock_daily_market
            WHERE date = ? AND market = ?
            """
            params = (clean_date, market)
        else:
            query = """
            SELECT ticker, name as 종목명, close as 종가, market_cap as 시가총액,
                   trading_volume as 거래량, trading_value as 거래대금, shares as 상장주식수, market
            FROM stock_daily_market
            WHERE date = ?
            """
            params = (clean_date,)

        df = pd.read_sql_query(query, conn, params=params)
        conn.close()

        if not df.empty:
            df["ticker"] = df["ticker"].astype(str).str.zfill(6)
            df.set_index("ticker", inplace=True)
            return df
    except Exception as e:
        print(f"[DB Error] fetch_market_cap_from_db({clean_date}): {e}")
    return None


def fetch_market_cap_with_cache(date_str: str, market: str = "ALL", need_names: bool = False) -> pd.DataFrame:
    """
    특정 날짜의 시장 전체 종목 시가총액/거래대금 조회
    1순위: SQLite 캐시 DB (krx_market_cache.db)
    2순위: 로컬 pkl 캐시
    3순위: PyKRX 직접 호출
    """
    clean_date = get_latest_expected_trading_day(date_str).replace("-", "")

    # 1. SQLite 캐시 DB 우선 조회
    df_db = fetch_market_cap_from_db(clean_date, market=market)
    if df_db is not None and not df_db.empty:
        return df_db

    # 2. 로컬 pkl 캐시 확인
    cache_path = CACHE_DIR / f"mkt_cap_{market}_{clean_date}.pkl"
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    is_live = (clean_date >= today_str)

    if not is_live and cache_path.exists():
        try:
            with open(cache_path, "rb") as f:
                cached = pickle.load(f)
            if isinstance(cached, pd.DataFrame) and not cached.empty:
                if (not need_names) or ("종목명" in cached.columns and "market" in cached.columns):
                    return cached
        except Exception:
            pass

    # 3. PyKRX 폴백
    setup_krx_auth()
    try:
        from pykrx import stock
        time.sleep(0.25)
        if market in ["KOSPI", "KOSDAQ"]:
            df = stock.get_market_cap_by_ticker(clean_date, market=market)
            if not df.empty:
                df.index = df.index.astype(str).str.zfill(6)
                df["market"] = market
        else:
            df_ks = stock.get_market_cap_by_ticker(clean_date, market="KOSPI")
            time.sleep(0.2)
            df_kq = stock.get_market_cap_by_ticker(clean_date, market="KOSDAQ")
            parts = []
            if df_ks is not None and not df_ks.empty:
                df_ks.index = df_ks.index.astype(str).str.zfill(6)
                df_ks["market"] = "KOSPI"
                parts.append(df_ks)
            if df_kq is not None and not df_kq.empty:
                df_kq.index = df_kq.index.astype(str).str.zfill(6)
                df_kq["market"] = "KOSDAQ"
                parts.append(df_kq)
            df = pd.concat(parts) if parts else pd.DataFrame()

        if not df.empty and need_names:
            tickers_ref = load_stock_tickers()
            if not tickers_ref.empty and "종목" in tickers_ref.columns:
                name_map = tickers_ref["종목"].to_dict()
                df["종목명"] = [name_map.get(t, stock.get_market_ticker_name(t) or "") for t in df.index]
            else:
                df["종목명"] = [stock.get_market_ticker_name(t) or "" for t in df.index]

        if not is_live and not df.empty:
            try:
                with open(cache_path, "wb") as f:
                    pickle.dump(df, f)
            except Exception:
                pass
        return df
    except Exception as e:
        print(f"[MarketCap] PyKRX fetch notice ({clean_date}, {market}): {e}")
        return pd.DataFrame()


def fetch_investor_net_purchases_by_period(
    start_date: str,
    end_date: str,
    market: str = "ALL",
    investor: str = "외국인",
) -> pd.DataFrame:
    """
    특정 기간(start_date ~ end_date) 동안 지정 투자자의 전종목 순매수 거래대금 조회 (로컬 pkl 캐시 지원)
    """
    start_clean = str(start_date).replace("-", "").strip()
    end_clean = str(end_date).replace("-", "").strip()

    cache_path = CACHE_DIR / f"net_buy_{investor}_{market}_{start_clean}_{end_clean}.pkl"
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    is_live = (end_clean >= today_str)

    if not is_live and cache_path.exists():
        try:
            with open(cache_path, "rb") as f:
                cached = pickle.load(f)
            if isinstance(cached, pd.DataFrame) and not cached.empty:
                return cached
        except Exception:
            pass

    setup_krx_auth()
    try:
        from pykrx import stock
        time.sleep(0.15)
        df = stock.get_market_net_purchases_of_equities_by_ticker(
            start_clean, end_clean, market=market, investor=investor
        )
        if df is not None and not df.empty:
            df.index = df.index.astype(str).str.zfill(6)
            if not is_live:
                try:
                    with open(cache_path, "wb") as f:
                        pickle.dump(df, f)
                except Exception:
                    pass
            return df
    except Exception as e:
        print(f"[NetBuy] PyKRX fetch notice ({investor}, {market}, {start_clean}~{end_clean}): {e}")
    return pd.DataFrame()


def fetch_majors_net_buying_tables(
    target_date: str,
    market: str = "ALL",
    scope: str = "시총 상위 500 (확장 모드)",
    min_market_cap_eok: int = 5000,
    min_turnover_5d_eok: int = 100,
    progress_callback=None,
):
    """
    사이드바 필터 조건에 맞춰 1일누적 / 3일누적 / 5일누적 메이저 수급 테이블을 생성합니다.
    반환: (sheets_dict, meta_dict)
    """
    def _report(ratio: float, msg: str):
        if progress_callback:
            try:
                progress_callback(min(max(ratio, 0.0), 1.0), msg)
            except Exception:
                pass

    actual_date_fmt = get_latest_expected_trading_day(target_date)
    actual_date = actual_date_fmt.replace("-", "")
    _report(0.05, f"기준일({actual_date_fmt}) 시가총액 및 시장 데이터를 로드 중입니다...")

    df_base = fetch_market_cap_with_cache(actual_date, market=market, need_names=True)
    if df_base is None or df_base.empty:
        return {}, {
            "actual_date": actual_date_fmt,
            "error": f"기준일({actual_date_fmt})의 시장(시가총액) 데이터를 가져오지 못했습니다.",
        }

    # 시장 컬럼 보정
    if "market" not in df_base.columns:
        df_base["market"] = market if market in ["KOSPI", "KOSDAQ"] else "기타"
    df_base["market"] = df_base["market"].replace({"코스피": "KOSPI", "코스닥": "KOSDAQ"})

    # 1. 대상 범위 (Scope) 필터링
    if ("200" in scope) and ("코스피" not in scope):
        df_filtered = df_base.sort_values(by="시가총액", ascending=False).head(200).copy()
    elif "500" in scope:
        df_filtered = df_base.sort_values(by="시가총액", ascending=False).head(500).copy()
    elif "코스피 200" in scope or "150" in scope:
        if market == "KOSPI":
            df_filtered = df_base.sort_values(by="시가총액", ascending=False).head(200).copy()
        elif market == "KOSDAQ":
            df_filtered = df_base.sort_values(by="시가총액", ascending=False).head(150).copy()
        else:
            df_ks = df_base[df_base["market"] == "KOSPI"].sort_values(by="시가총액", ascending=False).head(200)
            df_kq = df_base[df_base["market"] == "KOSDAQ"].sort_values(by="시가총액", ascending=False).head(150)
            df_filtered = pd.concat([df_ks, df_kq]).copy() if (not df_ks.empty or not df_kq.empty) else df_base.sort_values(by="시가총액", ascending=False).head(350).copy()
    else:
        df_filtered = df_base.copy()

    # 2. 최소 시가총액 필터링
    min_cap_krw = float(min_market_cap_eok) * 100_000_000.0
    if min_cap_krw > 0:
        df_filtered = df_filtered[df_filtered["시가총액"] >= min_cap_krw].copy()

    if df_filtered.empty:
        return {}, {
            "actual_date": actual_date_fmt,
            "stock_count": 0,
            "warning": "선택하신 시가총액 및 대상 범위 조건을 만족하는 종목이 없습니다.",
        }

    # 3. 최근 20영업일 거래대금 수집 (20일 평균, 5일 평균 필터 및 1일/3일/5일 기간 평균거래대금 산출)
    recent_20_days = get_historical_business_days(actual_date, 20)
    turnover_by_date = {}
    for idx_d, d_str in enumerate(recent_20_days):
        _report(0.08 + 0.22 * ((idx_d + 1) / max(len(recent_20_days), 1)), f"거래대금 데이터 수집 중 ({idx_d + 1}/{len(recent_20_days)}일: {d_str})...")
        if d_str == actual_date:
            df_cap_d = df_base
        else:
            df_cap_d = fetch_market_cap_with_cache(d_str, market=market, need_names=False)
        if df_cap_d is not None and not df_cap_d.empty and "거래대금" in df_cap_d.columns:
            turnover_by_date[d_str] = df_cap_d["거래대금"]

    def _calc_avg_turnover_krw(days_slice):
        series_list = [turnover_by_date[d] for d in days_slice if d in turnover_by_date]
        if not series_list:
            return pd.Series(dtype=float)
        return pd.concat(series_list, axis=1).mean(axis=1)

    def _calc_sum_turnover_krw(days_slice):
        series_list = [turnover_by_date[d] for d in days_slice if d in turnover_by_date]
        if not series_list:
            return pd.Series(dtype=float)
        return pd.concat(series_list, axis=1).sum(axis=1)

    avg_20d_krw = _calc_avg_turnover_krw(recent_20_days)
    avg_10d_krw = _calc_avg_turnover_krw(recent_20_days[-10:])
    avg_5d_krw = _calc_avg_turnover_krw(recent_20_days[-5:])
    avg_3d_krw = _calc_avg_turnover_krw(recent_20_days[-3:])
    avg_1d_krw = _calc_avg_turnover_krw(recent_20_days[-1:])

    sum_20d_krw = _calc_sum_turnover_krw(recent_20_days)
    sum_10d_krw = _calc_sum_turnover_krw(recent_20_days[-10:])
    sum_5d_krw = _calc_sum_turnover_krw(recent_20_days[-5:])
    sum_3d_krw = _calc_sum_turnover_krw(recent_20_days[-3:])
    sum_1d_krw = _calc_sum_turnover_krw(recent_20_days[-1:])

    # 최소 5일 평균 거래대금 필터링
    min_turnover_krw = float(min_turnover_5d_eok) * 100_000_000.0
    if min_turnover_krw > 0 and not avg_5d_krw.empty:
        valid_tickers = avg_5d_krw[avg_5d_krw >= min_turnover_krw].index
        df_filtered = df_filtered[df_filtered.index.isin(valid_tickers)].copy()

    if df_filtered.empty:
        return {}, {
            "actual_date": actual_date_fmt,
            "stock_count": 0,
            "warning": "선택하신 최소 5일 평균 거래대금 조건을 만족하는 종목이 없습니다.",
        }

    # 시가총액(억) 내림차순 정렬
    df_filtered = df_filtered.sort_values(by="시가총액", ascending=False).copy()
    target_tickers = df_filtered.index

    # 종목명 보정
    if "종목명" not in df_filtered.columns:
        tickers_ref = load_stock_tickers()
        name_map = tickers_ref["종목"].to_dict() if (not tickers_ref.empty and "종목" in tickers_ref.columns) else {}
        df_filtered["종목명"] = [name_map.get(t, "") for t in target_tickers]

    # 4. Z-Score 산출용 최근 60영업일 일별 외국인 / 사모펀드 패널 구축 (방안 A)
    # - 1일/3일/5일 누적: 최근 20영업일 분포 기준
    # - 20일 누적: 최근 60영업일 내 20일 롤링 누적 분포 기준 (최대 41개 표본)
    recent_60_days = get_historical_business_days(actual_date, 60)
    frgn_panel_rows = {}
    pef_panel_rows = {}
    total_panel_steps = len(recent_60_days)
    for idx_d, d_str in enumerate(recent_60_days):
        _report(
            0.30 + 0.40 * ((idx_d + 1) / max(total_panel_steps, 1)),
            f"외국인·사모 Z-Score 산출용 60일 패널 구축 중 ({idx_d + 1}/{total_panel_steps}일: {d_str})...",
        )
        df_frgn_day = fetch_investor_net_purchases_by_period(d_str, d_str, market=market, investor="외국인")
        if df_frgn_day is not None and not df_frgn_day.empty and "순매수거래대금" in df_frgn_day.columns:
            frgn_panel_rows[d_str] = df_frgn_day["순매수거래대금"].reindex(target_tickers).fillna(0.0)

        df_pef_day = fetch_investor_net_purchases_by_period(d_str, d_str, market=market, investor="사모")
        if df_pef_day is not None and not df_pef_day.empty and "순매수거래대금" in df_pef_day.columns:
            pef_panel_rows[d_str] = df_pef_day["순매수거래대금"].reindex(target_tickers).fillna(0.0)

    df_frgn_panel = pd.DataFrame(frgn_panel_rows).T.sort_index() if frgn_panel_rows else pd.DataFrame(columns=target_tickers)
    df_pef_panel = pd.DataFrame(pef_panel_rows).T.sort_index() if pef_panel_rows else pd.DataFrame(columns=target_tickers)

    def _calc_panel_zscore(df_panel: pd.DataFrame, n_days: int) -> pd.Series:
        """
        지정 패널의 N일 누적 Z-Score 산출
        - n_days=1, 3, 5: 최근 20영업일 구간 내 N일 롤링 합계 분포 기준
        - n_days=10, 20: 최근 60영업일 구간 내 N일 롤링 합계 분포 기준
        """
        if df_panel.empty:
            return pd.Series(0.0, index=target_tickers)
        sub_panel = df_panel.tail(20) if n_days <= 5 else df_panel
        if len(sub_panel) < max(5, n_days):
            return pd.Series(0.0, index=target_tickers)
        rolled = sub_panel if n_days == 1 else sub_panel.rolling(window=n_days).sum().dropna(how="all")
        if len(rolled) < 5:
            return pd.Series(0.0, index=target_tickers)
        means = rolled.mean(axis=0)
        stds = rolled.std(axis=0).replace(0, np.nan)
        latest = rolled.iloc[-1]
        z = ((latest - means) / stds).reindex(target_tickers).replace([np.inf, -np.inf], np.nan).fillna(0.0)
        return z.round(2)

    # 5. 1일누적 / 3일누적 / 5일누적 / 10일누적 / 20일누적 시트별 투자자 순매수 수집 및 조립
    period_specs = [
        ("1일누적", 1, avg_1d_krw, sum_1d_krw),
        ("3일누적", 3, avg_3d_krw, sum_3d_krw),
        ("5일누적", 5, avg_5d_krw, sum_5d_krw),
        ("10일누적", 10, avg_10d_krw, sum_10d_krw),
        ("20일누적", 20, avg_20d_krw, sum_20d_krw),
    ]
    total_calls = len(period_specs) * len(MAJORS_INVESTOR_SPECS)
    call_idx = 0
    failed_period_calls = 0
    sheets_dict = {}
    period_ranges = {}
    mkt_cap_denom = df_filtered["시가총액"].replace(0, np.nan)

    for sheet_name, n_days, period_turnover_krw, period_sum_turnover_krw in period_specs:
        days_slice = recent_20_days[-n_days:] if len(recent_20_days) >= n_days else recent_20_days
        start_d = days_slice[0]
        end_d = days_slice[-1]
        period_ranges[sheet_name] = f"{start_d[:4]}-{start_d[4:6]}-{start_d[6:]} ~ {end_d[:4]}-{end_d[4:6]}-{end_d[6:]}"

        raw_inv = {}
        for pykrx_inv, col_label in MAJORS_INVESTOR_SPECS:
            call_idx += 1
            _report(
                0.70 + 0.25 * (call_idx / total_calls),
                f"[{sheet_name}] {col_label} 수급 데이터 조회 중 ({call_idx}/{total_calls})...",
            )
            df_inv = fetch_investor_net_purchases_by_period(start_d, end_d, market=market, investor=pykrx_inv)
            if df_inv is not None and not df_inv.empty and "순매수거래대금" in df_inv.columns:
                raw_inv[col_label] = df_inv["순매수거래대금"].reindex(target_tickers).fillna(0.0)
            else:
                failed_period_calls += 1
                raw_inv[col_label] = pd.Series(0.0, index=target_tickers)

        out = pd.DataFrame(index=target_tickers)
        out["종목코드"] = target_tickers.astype(str)
        out["종목명"] = df_filtered["종목명"].values
        out["시장"] = df_filtered["market"].values
        out["시가총액(억)"] = (df_filtered["시가총액"] / 100_000_000.0).round(0).astype("int64")
        out["20일 평균거래대금(억)"] = (avg_20d_krw.reindex(target_tickers).fillna(0.0) / 100_000_000.0).round(0).astype("int64")
        out["기간 평균거래대금(억)"] = (period_turnover_krw.reindex(target_tickers).fillna(0.0) / 100_000_000.0).round(0).astype("int64")

        # 투자자별 순매수 (억 원, 정수 반올림)
        for _, col_label in MAJORS_INVESTOR_SPECS:
            out[col_label] = (raw_inv[col_label] / 100_000_000.0).round(0).astype("int64")

        denom_turnover = period_sum_turnover_krw.reindex(target_tickers).replace(0, np.nan)

        # 외국인 수급 지표 (수급강도=시총비, 수급지배력=거래대금비, ZScore, 순매수일)
        frgn_raw = raw_inv["외국인"]
        out["외국인 수급강도(%)"] = ((frgn_raw / mkt_cap_denom) * 100.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).round(2)
        out["외국인 수급지배력(%)"] = ((frgn_raw / denom_turnover) * 100.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).round(2)
        out["외국인 ZScore"] = _calc_panel_zscore(df_frgn_panel, n_days)
        if not df_frgn_panel.empty:
            out["외국인 순매수일"] = (df_frgn_panel.reindex(days_slice).fillna(0.0) > 0).sum(axis=0).reindex(target_tickers).fillna(0).astype("int64")
        else:
            out["외국인 순매수일"] = 0

        # 사모펀드 수급 지표 (수급강도=시총비, 수급지배력=거래대금비, ZScore, 순매수일)
        pef_raw = raw_inv["사모펀드"]
        out["사모 수급강도(%)"] = ((pef_raw / mkt_cap_denom) * 100.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).round(2)
        out["사모 수급지배력(%)"] = ((pef_raw / denom_turnover) * 100.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).round(2)
        out["사모 ZScore"] = _calc_panel_zscore(df_pef_panel, n_days)
        if not df_pef_panel.empty:
            out["사모 순매수일"] = (df_pef_panel.reindex(days_slice).fillna(0.0) > 0).sum(axis=0).reindex(target_tickers).fillna(0).astype("int64")
        else:
            out["사모 순매수일"] = 0

        # 양매수여부: 해당 기간 외국인 > 0 AND 사모펀드 > 0 -> O / X
        dual_mask = (frgn_raw > 0) & (pef_raw > 0)
        out["양매수여부"] = dual_mask.map(lambda x: "O" if x else "X")

        sheets_dict[sheet_name] = out[MAJORS_EXCEL_COLUMNS].reset_index(drop=True)

    # 전체 수급 조회 실패 시(0으로 채워진 가짜 표 노출 방지) 명확한 오류 반환
    if failed_period_calls >= total_calls:
        return {}, {
            "actual_date": actual_date_fmt,
            "error": (
                f"KRX 정보데이터시스템 응답 오류(점검 시간, 세션 차단 또는 로그인 실패)로 "
                f"기준일({actual_date_fmt})의 투자자별 수급 데이터를 가져오지 못했습니다. "
                f"잠시 후 다시 시도하거나 캐시가 완료된 직전 거래일을 선택해 주세요."
            ),
        }

    partial_warnings = []
    if failed_period_calls > 0:
        partial_warnings.append(f"기간 수급 조회 {failed_period_calls}/{total_calls}건 누락")
    if len(df_frgn_panel) < 20 or len(df_pef_panel) < 20:
        partial_warnings.append(f"일별 패널 일부 누락 (외국인 {len(df_frgn_panel)}일 / 사모 {len(df_pef_panel)}일)")

    _report(1.0, "수급 현황 집계 완료!")
    meta = {
        "actual_date": actual_date_fmt,
        "stock_count": len(df_filtered),
        "turnover_days_loaded": len(turnover_by_date),
        "period_ranges": period_ranges,
        "failed_period_calls": failed_period_calls,
        "panel_days": {"외국인": len(df_frgn_panel), "사모": len(df_pef_panel)},
    }
    if partial_warnings:
        meta["partial_warning"] = (
            "KRX 서버 응답 지연/오류로 일부 수급 데이터가 누락되었습니다 ("
            + ", ".join(partial_warnings)
            + "). 누락된 항목은 0으로 표시될 수 있습니다."
        )
    return sheets_dict, meta


def build_majors_net_buying_excel(sheets_dict: dict) -> bytes:
    """
    MajorsNetBuying_YYYY-MM-DD.xlsx 템플릿 서식과 동일하게 4개 시트(1일누적/3일누적/5일누적/20일누적) 엑셀 바이트 생성
    """
    import io
    from openpyxl.styles import PatternFill, Font, Alignment
    from openpyxl.utils import get_column_letter

    buf = io.BytesIO()

    # 헤더 색상 매핑 (MajorsNetBuying_YYYY-MM-DD.xlsx 템플릿 기준)
    fill_navy = PatternFill(start_color="2F5597", end_color="2F5597", fill_type="solid")
    fill_green = PatternFill(start_color="70AD47", end_color="70AD47", fill_type="solid")
    fill_amber = PatternFill(start_color="FFC000", end_color="FFC000", fill_type="solid")
    fill_orange = PatternFill(start_color="ED7D31", end_color="ED7D31", fill_type="solid")

    font_header_white = Font(name="Malgun Gothic", size=10, bold=True, color="FFFFFF")
    font_header_black = Font(name="Malgun Gothic", size=10, bold=True, color="000000")
    font_data = Font(name="맑은 고딕", size=10)

    align_center = Alignment(horizontal="center", vertical="center")
    align_left = Alignment(horizontal="left", vertical="center")
    align_right = Alignment(horizontal="right", vertical="center")

    col_min_widths = {
        "종목코드": 12.0,
        "종목명": 18.0,
        "시장": 12.0,
        "시가총액(억)": 15.0,
        "20일 평균거래대금(억)": 22.0,
        "기간 평균거래대금(억)": 22.0,
        "외국인": 12.0,
        "외국인 수급강도(%)": 14.0,
        "외국인 수급지배력(%)": 15.0,
        "외국인 ZScore": 12.0,
        "외국인 순매수일": 11.0,
        "기관": 12.0,
        "연기금": 12.0,
        "투신": 12.0,
        "사모펀드": 13.0,
        "사모 수급강도(%)": 14.0,
        "사모 수급지배력(%)": 15.0,
        "사모 ZScore": 12.0,
        "사모 순매수일": 11.0,
        "양매수여부": 13.0,
    }

    frgn_group = {"외국인", "외국인 수급강도(%)", "외국인 수급지배력(%)", "외국인 ZScore", "외국인 순매수일"}
    inst_group = {"기관", "연기금", "투신"}
    pef_group = {"사모펀드", "사모 수급강도(%)", "사모 수급지배력(%)", "사모 ZScore", "사모 순매수일"}
    decimal_cols = {
        "외국인 수급강도(%)",
        "외국인 수급지배력(%)",
        "외국인 ZScore",
        "사모 수급강도(%)",
        "사모 수급지배력(%)",
        "사모 ZScore",
    }

    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for sheet_name in MAJORS_SHEET_NAMES:
            df_sheet = sheets_dict.get(sheet_name)
            if df_sheet is None:
                df_sheet = pd.DataFrame(columns=MAJORS_EXCEL_COLUMNS)
            df_sheet.to_excel(writer, sheet_name=sheet_name, index=False)

            ws = writer.sheets[sheet_name]
            max_row = ws.max_row
            max_col = ws.max_column

            # 자동 필터
            ws.auto_filter.ref = f"A1:{get_column_letter(max_col)}{max_row}"

            # 1행 헤더 스타일 및 표시 헤더명 매핑
            internal_headers = [str(ws.cell(row=1, column=c).value or "").strip() for c in range(1, max_col + 1)]
            for col_idx, h_name in enumerate(internal_headers, 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.value = MAJORS_EXCEL_HEADER_MAP.get(h_name, h_name)
                cell.alignment = align_center
                if h_name in frgn_group:
                    cell.fill = fill_green
                    cell.font = font_header_black
                elif h_name in inst_group:
                    cell.fill = fill_amber
                    cell.font = font_header_black
                elif h_name in pef_group:
                    cell.fill = fill_orange
                    cell.font = font_header_black
                else:
                    cell.fill = fill_navy
                    cell.font = font_header_white

            # 데이터 셀 스타일 및 서식 (모든 음수 빨간색 표시)
            for row_idx in range(2, max_row + 1):
                for col_idx, h_name in enumerate(internal_headers, 1):
                    cell = ws.cell(row=row_idx, column=col_idx)
                    cell.font = font_data
                    if h_name == "종목코드":
                        code_val = str(cell.value or "").strip()
                        if code_val.isdigit():
                            cell.value = code_val.zfill(6)
                        cell.number_format = "@"
                        cell.alignment = align_center
                    elif h_name == "종목명":
                        cell.alignment = align_left
                    elif h_name in ["시장", "양매수여부"]:
                        cell.alignment = align_center
                    elif h_name in decimal_cols:
                        cell.number_format = "#,##0.00;[Red]-#,##0.00;0.00"
                        cell.alignment = align_right
                    else:
                        cell.number_format = "#,##0;[Red]-#,##0;0"
                        cell.alignment = align_right

            # 열 너비 조절
            for col_idx, h_name in enumerate(internal_headers, 1):
                col_letter = get_column_letter(col_idx)
                max_len = 0
                for row_idx in range(1, max_row + 1):
                    val_str = str(ws.cell(row=row_idx, column=col_idx).value or "")
                    byte_len = sum(2 if ord(ch) > 127 else 1 for ch in val_str)
                    if byte_len > max_len:
                        max_len = byte_len
                min_w = col_min_widths.get(h_name, 12.0)
                ws.column_dimensions[col_letter].width = max(min_w, max_len + 3)

    return buf.getvalue()
