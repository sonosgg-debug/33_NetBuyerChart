import sys
# Python 3.12+ 및 Streamlit Cloud 환경에서 pykrx의 pkg_resources 모듈 임포트 에러 방지용 shim
try:
    import pkg_resources
except Exception:
    try:
        import setuptools.command
        import pkg_resources
    except Exception:
        import types
        pkg_mock = types.ModuleType("pkg_resources")
        pkg_mock.resource_filename = lambda *args, **kwargs: ""
        pkg_mock.resource_string = lambda *args, **kwargs: b""
        pkg_mock.Requirement = type("Requirement", (), {"parse": lambda s: s})
        pkg_mock.get_distribution = lambda *args, **kwargs: type("Dist", (), {"version": "1.0.0"})()
        sys.modules["pkg_resources"] = pkg_mock

import streamlit as st
import datetime
import pandas as pd
import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from dotenv import load_dotenv
import os

# 데이터 로더 모듈 (SQLite 캐시 DB, Naver 모바일 API, KIS 공용 토큰 연동)
from data_loader import (
    get_db_status,
    get_kis_token_status,
    load_stock_tickers,
    calculate_dates,
    fetch_and_process_data,
    build_single_stock_analytics,
    get_latest_expected_trading_day,
    is_krx_trading_day,
    fetch_majors_net_buying_tables,
    build_majors_net_buying_excel,
)

STANDARD_CHART_THEME = {
    'paper_bgcolor': '#1E293B',    # Tailwind Slate-800 (외곽 카드 배경)
    'plot_bgcolor': '#0F172A',     # Tailwind Slate-900 (내부 딥 블랙 플롯)
    'text_main': '#F8FAFC',        # 타이틀/헤더 텍스트 (순백색)
    'text_body': '#E2E8F0',        # 본문 및 축 라벨 (부드러운 화이트)
    'text_muted': '#CBD5E1',       # 축 눈금 수치 텍스트 (Slate-300)
    'grid_color': '#334155',       # 그리드 격자선 (Slate-700)
    'border_color': '#475569',     # 축 기준선 (Slate-600)
    'legend_bg': 'rgba(30, 41, 59, 0.85)',
    'legend_border': '#334155',
    'hover_bg': 'rgba(15, 23, 42, 0.9)',
    'hover_border': '#334155'
}

# .env 파일 로드
load_dotenv()

# 웹 페이지 레이아웃 설정
st.set_page_config(page_title="개별종목 투자자별 매매동향", layout="wide", initial_sidebar_state="expanded")

# 사이드바 접기/펼치기 버튼 상시 표시 및 모바일 대비 강화 CSS
st.markdown("""
<style>
    /* Streamlit 고정 상단 헤더 배경 투명화 */
    header[data-testid="stHeader"] {
        background: transparent !important;
    }

    /* 메인 콘텐츠 상단 여백 규격화 */
    .main .block-container,
    [data-testid="stMainBlockContainer"],
    .block-container {
        padding-top: 2.0rem !important;
    }

    /* Headers & Main Title (00 Bookmarks 테마 일치) */
    h1, .main h1, [data-testid="stHeadingWithActionElements"] h1, .main-title {
        color: #8AB4F8 !important;
        -webkit-text-fill-color: #8AB4F8 !important;
        font-size: 2.0rem !important;
        font-weight: 800 !important;
        text-align: center !important;
    }

    /* Button Styling (39 DividendStock 표준 스타일 일치) */
    .stButton button[kind="primary"],
    .stButton > button[kind="primary"],
    section[data-testid="stSidebar"] button[kind="primary"] {
        background-color: #2563eb !important;
        color: #ffffff !important;
        border: none !important;
        font-weight: 600 !important;
        border-radius: 6px !important;
        transition: all 0.2s ease !important;
    }
    .stButton button[kind="primary"]:hover,
    .stButton > button[kind="primary"]:hover,
    section[data-testid="stSidebar"] button[kind="primary"]:hover {
        background-color: #1d4ed8 !important;
        box-shadow: 0 0 10px rgba(37, 99, 235, 0.4) !important;
    }

    /* 다운로드 버튼 공통 통일 스타일 */
    div[data-testid="stDownloadButton"] > button,
    .stDownloadButton > button {
        background-color: #334155 !important;
        color: #f8fafc !important;
        border: 1px solid #475569 !important;
        border-radius: 6px !important;
        font-size: 0.875rem !important;
        font-weight: 500 !important;
        height: 38px !important;
        min-height: 38px !important;
        line-height: 1.2 !important;
        padding: 0 16px !important;
        white-space: nowrap !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        text-align: center !important;
        transition: all 0.2s ease-in-out !important;
        box-sizing: border-box !important;
    }
    div[data-testid="stDownloadButton"] > button:hover,
    .stDownloadButton > button:hover {
        background-color: #475569 !important;
        border-color: #38bdf8 !important;
        color: #ffffff !important;
        box-shadow: 0 0 10px rgba(56, 189, 248, 0.25) !important;
    }
    div[data-testid="stDownloadButton"] > button:active,
    .stDownloadButton > button:active {
        background-color: #1e293b !important;
        border-color: #0284c7 !important;
    }
    div[data-testid="stDownloadButton"] > button p,
    div[data-testid="stDownloadButton"] > button span,
    .stDownloadButton > button p,
    .stDownloadButton > button span {
        font-size: 0.875rem !important;
        font-weight: 500 !important;
        color: inherit !important;
        line-height: inherit !important;
        margin: 0 !important;
        padding: 0 !important;
    }

    /* 사이드바 스타일링 */
    section[data-testid="stSidebar"], [data-testid="stSidebar"] {
        background-color: #1e293b !important;
        border-right: 1px solid #334155 !important;
    }
    section[data-testid="stSidebar"] h1,
    section[data-testid="stSidebar"] h2,
    section[data-testid="stSidebar"] h3 {
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
    }

    /* 사이드바 접기(<<) 및 펼치기(>>) 버튼 항상 표시 및 시인성/대비 강화 */
    [data-testid="stSidebarCollapseButton"] {
        visibility: visible !important;
        opacity: 1 !important;
        display: inline-flex !important;
    }
    
    [data-testid="stSidebarCollapseButton"] button {
        visibility: visible !important;
        opacity: 1 !important;
        background-color: #1e293b !important;
        border: 1.5px solid #38bdf8 !important;
        border-radius: 8px !important;
        width: 38px !important;
        height: 38px !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.4), 0 0 6px rgba(56, 189, 248, 0.2) !important;
        transition: all 0.2s ease !important;
    }
    
    [data-testid="stSidebarCollapseButton"] button *,
    [data-testid="stSidebarCollapseButton"] span,
    [data-testid="stSidebarCollapseButton"] [data-testid="stIconMaterial"],
    [data-testid="stSidebarCollapseButton"] svg {
        color: #ffffff !important;
        fill: #ffffff !important;
        opacity: 1 !important;
        visibility: visible !important;
        font-size: 1.35rem !important;
        font-weight: 700 !important;
    }
    
    [data-testid="stSidebarCollapseButton"] button:hover {
        background-color: #38bdf8 !important;
        border-color: #38bdf8 !important;
    }
    [data-testid="stSidebarCollapseButton"] button:hover * {
        color: #0f172a !important;
        fill: #0f172a !important;
    }

    [data-testid="stSidebarHeader"] {
        padding-top: 0.5rem !important;
        padding-bottom: 0.5rem !important;
    }

    [data-testid="stSidebarCollapsedControl"] {
        visibility: visible !important;
        opacity: 1 !important;
    }
    
    [data-testid="stSidebarCollapsedControl"] button {
        background-color: #1e293b !important;
        border: 1.5px solid #38bdf8 !important;
        border-radius: 8px !important;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.4), 0 0 6px rgba(56, 189, 248, 0.2) !important;
    }
    
    [data-testid="stSidebarCollapsedControl"] button *,
    [data-testid="stSidebarCollapsedControl"] span,
    [data-testid="stSidebarCollapsedControl"] [data-testid="stIconMaterial"],
    [data-testid="stSidebarCollapsedControl"] svg {
        color: #38bdf8 !important;
        fill: #38bdf8 !important;
        opacity: 1 !important;
        visibility: visible !important;
        font-size: 1.35rem !important;
    }
</style>
""", unsafe_allow_html=True)

# -----------------------------------------------------------------------------
# 메인 헤더
# -----------------------------------------------------------------------------
st.markdown("<h1 class='main-title' style='text-align: center; font-size: 2.0rem !important; font-weight: 800 !important; color: #8AB4F8 !important; -webkit-text-fill-color: #8AB4F8 !important; margin-bottom: 10px;'><span style='color: #8AB4F8 !important; -webkit-text-fill-color: #8AB4F8 !important;'>한국증시 종목 투자자별 매매동향</span></h1>", unsafe_allow_html=True)
st.markdown("<div style='text-align: center; color: #BDC1C6; font-size: 0.9rem; margin-bottom: 20px; line-height: 1.6;'>개별 종목의 주가 추이와 기관·외국인·개인 등 투자자별 순매수 거래대금 동향을 다각도로 정밀 분석합니다.</div>", unsafe_allow_html=True)
st.markdown("<hr style='border: 0; height: 1px; background-color: #334155; margin-bottom: 22px;'>", unsafe_allow_html=True)

# -----------------------------------------------------------------------------
# 사이드바 설정 (27번 앱 표준 구조 일치: DB/토큰 상태 위젯 + 검색 필터)
# -----------------------------------------------------------------------------
with st.sidebar:
    st.markdown(
        """
        <div style='padding: 2px 0 12px 0;'>
            <div style='font-size: 1.25rem; font-weight: 700; color: #f8fafc; letter-spacing: -0.01em; display: flex; align-items: center; gap: 8px;'>
                <span>⚙️</span> 조회/분석 설정
            </div>
            <div style='font-size: 0.82rem; color: #94a3b8; margin-top: 4px; line-height: 1.4;'>
                서버 캐시 DB 및 KIS 공용 토큰 기반 매매동향 조회 조건을 설정합니다.
            </div>
        </div>
        <hr style='border: 0; height: 1px; background-color: #334155; margin: 10px 0 14px 0;'>
        """,
        unsafe_allow_html=True
    )

    # 중앙 SQLite DB 및 KIS 공용 토큰 연동 상태 뱃지
    db_status = get_db_status()
    kis_status = get_kis_token_status()
    
    raw_date = str(db_status.get('latest_date') or db_status.get('date') or '')
    if len(raw_date) == 8 and raw_date.isdigit():
        db_date_fmt = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
    else:
        db_date_fmt = raw_date
        
    db_badge_color = "#10b981" if db_status.get('connected') else "#64748b"
    db_badge_text = "🟢 서버 캐시 DB 연동" if db_status.get('connected') else "⚪ 로컬 캐시 모드"
    db_date_str = f"| {db_date_fmt}" if db_status.get('connected') and db_date_fmt else ""
    
    kis_badge_html = "<div style='font-size: 0.76rem; color: #38bdf8; margin-top: 2px;'>🔑 KIS 공용 토큰 연동 활성</div>" if kis_status.get('available') else ""

    st.markdown(
        f"""
        <div style='background-color: #0f172a; border: 1px solid #334155; border-radius: 6px; padding: 8px 10px; margin-bottom: 14px;'>
            <div style='font-size: 0.78rem; font-weight: 600; color: {db_badge_color}; display: flex; align-items: center; justify-content: space-between;'>
                <span>{db_badge_text}</span>
                <span style='color: #94a3b8; font-size: 0.72rem;'>{db_date_str}</span>
            </div>
            {kis_badge_html}
        </div>
        """,
        unsafe_allow_html=True
    )

    st.markdown("<div style='font-size: 0.95rem; font-weight: 700; color: #e2e8f0; margin-bottom: 6px;'>🎯 조회 조건</div>", unsafe_allow_html=True)

    # 종목 로드 (캐시 DB 2,771개 종목 즉시 로드)
    tickers_df = load_stock_tickers()
    if not tickers_df.empty:
        tickers_df['display_name'] = tickers_df['종목'] + " (" + tickers_df.index + ")"
        display_names = sorted(tickers_df['display_name'].tolist())
        
        # 디폴트 종목: 삼성전자
        default_idx = 0
        for idx, name in enumerate(display_names):
            if "삼성전자" in name:
                default_idx = idx
                break
                
        selected_display = st.selectbox("종목 선택", display_names, index=default_idx)
        selected_ticker = selected_display.split("(")[-1].replace(")", "").strip()
        selected_name = tickers_df.loc[selected_ticker, '종목']
    else:
        st.error("종목 정보를 로드할 수 없습니다.")
        st.stop()

    # 조회 기간
    periods = ["1W", "2W", "1M", "3M", "6M", "1Y", "YTD"]
    selected_period = st.selectbox("조회 기간", periods, index=periods.index("3M"))

    # 투자자 선택
    investors = ["외국인", "투신", "사모", "연기금", "투신+사모+연기금", "기관합계", "개인"]
    selected_investor = st.selectbox("분석 투자자", investors, index=0)

    # 액션 버튼 (Update & 조회)
    st.markdown("")
    col_btn1, col_btn2 = st.columns(2)
    with col_btn1:
        btn_update = st.button("🔄 Update", use_container_width=True, help="데이터 캐시를 초기화하고 최신 정보를 다시 불러옵니다.")
    with col_btn2:
        submit_button = st.button("🔍 조회", type="primary", use_container_width=True, help="선택한 조건으로 대시보드를 새로고침합니다.")

    if btn_update:
        st.cache_data.clear()
        st.session_state.pop("majors_sheets", None)
        st.session_state.pop("majors_meta", None)
        st.session_state.pop("majors_excel_bytes", None)
        st.rerun()

    # -------------------------------------------------------------------------
    # 메이저 수급 누적 현황 필터 (27번 앱 사이드바 구조 동일)
    # -------------------------------------------------------------------------
    st.markdown("<hr style='border: 0; height: 1px; background-color: #334155; margin: 16px 0 14px 0;'>", unsafe_allow_html=True)
    st.markdown("<div style='font-size: 0.95rem; font-weight: 700; color: #e2e8f0; margin-bottom: 8px;'>📊 메이저 수급 현황 필터</div>", unsafe_allow_html=True)

    # 1. 시장 선택
    market_choice = st.radio(
        "🏛️ 시장 선택",
        ["코스피 (KOSPI)", "코스닥 (KOSDAQ)", "전체 (ALL)"],
        index=2,
        horizontal=True,
    )
    market_map = {
        "코스피 (KOSPI)": "KOSPI",
        "코스닥 (KOSDAQ)": "KOSDAQ",
        "전체 (ALL)": "ALL",
    }
    selected_market = market_map.get(market_choice, "ALL")

    # 2. 대상 범위 (Scope)
    st.markdown("<div style='font-size: 0.95rem; font-weight: 700; color: #e2e8f0; margin: 10px 0 6px 0;'>🎯 대상 범위 (Scope)</div>", unsafe_allow_html=True)
    SCOPES = [
        "시총 상위 200 (쾌속 모드)",
        "시총 상위 500 (확장 모드)",
        "코스피 200 / 코스닥 150",
        "시장 전체 종목 (전체 모드)",
    ]
    selected_scope = st.selectbox(
        "대상 범위",
        SCOPES,
        index=1,
        label_visibility="collapsed",
    )

    # 3. 최소 시가총액 (억 원)
    MIN_MARKET_CAP_OPTIONS = [0, 300, 500, 1000, 2000, 3000, 5000, 10000]
    st.markdown("<div style='font-size: 0.95rem; font-weight: 700; color: #e2e8f0; margin: 10px 0 6px 0;'>💰 최소 시가총액 (억 원)</div>", unsafe_allow_html=True)
    min_mkt_cap_eok = st.select_slider(
        "최소 시가총액",
        options=MIN_MARKET_CAP_OPTIONS,
        value=5000,
        format_func=lambda x: f"{x:,}억 원" if x > 0 else "제한 없음 (전체)",
        label_visibility="collapsed",
    )

    # 4. 최소 5일 평균 거래대금 (억 원)
    MIN_TURNOVER_5D_OPTIONS = [0, 10, 20, 30, 50, 100, 200, 300, 500, 1000]
    st.markdown("<div style='font-size: 0.95rem; font-weight: 700; color: #e2e8f0; margin: 10px 0 6px 0;'>📊 최소 5일 평균 거래대금 (억 원)</div>", unsafe_allow_html=True)
    min_turnover_5d_eok = st.select_slider(
        "최소 5일 평균 거래대금",
        options=MIN_TURNOVER_5D_OPTIONS,
        value=100,
        format_func=lambda x: f"{x:,}억 원" if x > 0 else "제한 없음 (전체)",
        label_visibility="collapsed",
    )

# -----------------------------------------------------------------------------
# 메인 화면 시각화 영역 (2개 탭: 기존 개별종목 대시보드 + 신규 메이저 수급 누적 현황)
# -----------------------------------------------------------------------------
tab_single, tab_majors = st.tabs(["📈 개별종목 매매동향", "📊 메이저 수급 누적 현황 (엑셀)"])

with tab_single:
    start_date, end_date = calculate_dates(selected_period)

    st.markdown(
        f"<div style='font-size: 1.20rem; font-weight: 700; color: #8AB4F8; margin: 10px 0 10px 0; display: flex; align-items: center; gap: 8px;'>"
        f"<span>📊</span> {selected_name} ({selected_ticker}) - {selected_period} 분석"
        f"</div>",
        unsafe_allow_html=True
    )

    # 데이터 수집 및 가공
    with st.spinner("수급 및 주가 데이터를 조회하고 있습니다..."):
        df, info_msg, err_msg = fetch_and_process_data(start_date, end_date, selected_ticker)

    if err_msg:
        st.error(err_msg)
        st.info("💡 팁: 네트워크 일시 오류 또는 거래소 데이터 점검 시간일 수 있습니다. '🔄 새로고침' 버튼을 눌러 다시 시도하세요.")
    elif not df.empty:
        if info_msg:
            st.markdown(info_msg, unsafe_allow_html=True)
            st.markdown("")

        if selected_investor not in df.columns:
            st.error(f"선택한 투자자({selected_investor}) 컬럼을 데이터에서 찾을 수 없습니다.")
            st.stop()

        # 메인 레이아웃 분할: 좌측(차트 및 일별 테이블, 70%), 우측(기간합계 요약 테이블, 30%)
        col_left, col_right = st.columns([7, 3])

        with col_left:
            st.markdown(
                f"<div style='font-size: 1.00rem; font-weight: 600; color: #E2E8F0; margin: 10px 0 6px 0; display: flex; align-items: center; gap: 6px;'>"
                f"<span>📅</span> 일별 추이 (선택한 투자자: {selected_investor})"
                f"</div>",
                unsafe_allow_html=True
            )

            # Plotly 이중 Y축 차트
            fig = make_subplots(specs=[[{"secondary_y": True}]])

            # 1. 순매수 거래대금 (우측 Y축, 막대)
            colors = np.where(df[selected_investor] >= 0, '#EF553B', '#636EFA') # 양수: 빨강, 음수: 파랑

            fig.add_trace(
                go.Bar(
                    x=df.index.strftime('%Y-%m-%d'),
                    y=df[selected_investor],
                    name=f"{selected_investor} 순매수 (억원)",
                    marker_color=colors,
                    opacity=0.8,
                    hovertemplate='%{x} 순매수: %{y:.2f} 억원<extra></extra>'
                ),
                secondary_y=True
            )

            # 2. 주가 (좌측 Y축, 꺾은선)
            fig.add_trace(
                go.Scatter(
                    x=df.index.strftime('%Y-%m-%d'),
                    y=df['주가'],
                    name="주가 (종가)",
                    mode='lines+markers',
                    line=dict(color='#2CA02C', width=2),
                    marker=dict(size=6),
                    hovertemplate='%{x} 주가: %{y:,.0f} 원<extra></extra>'
                ),
                secondary_y=False
            )

            # 고대비 Tailwind Slate 다크 테마 레이아웃
            fig.update_layout(
                template="plotly_dark",
                paper_bgcolor=STANDARD_CHART_THEME['paper_bgcolor'],
                plot_bgcolor=STANDARD_CHART_THEME['plot_bgcolor'],
                title=dict(
                    text=f"<b>{selected_name} 주가 및 {selected_investor} 순매수 거래대금 추이</b>",
                    font=dict(color="#F8FAFC", size=15),
                    x=0.5,
                    xanchor="center"
                ),
                hovermode="x unified",
                legend=dict(
                    orientation="h",
                    yanchor="bottom",
                    y=1.02,
                    xanchor="center",
                    x=0.5,
                    bgcolor="rgba(30, 41, 59, 0.85)",
                    bordercolor="#334155",
                    borderwidth=1,
                    font=dict(color="#F8FAFC", size=11)
                ),
                margin=dict(l=20, r=20, t=80, b=20),
                height=450
            )

            fig.update_xaxes(title_text="날짜", type='category', tickangle=-45, gridcolor="#334155", linecolor="#475569", tickfont=dict(color="#cbd5e1"))
            fig.update_yaxes(title_text="주가 (원)", tickformat=",.0f", secondary_y=False, gridcolor="#334155", linecolor="#475569", tickfont=dict(color="#cbd5e1"))
            fig.update_yaxes(title_text="순매수 거래대금 (억원)", secondary_y=True, showgrid=False, linecolor="#475569", tickfont=dict(color="#cbd5e1"))

            st.plotly_chart(fig, use_container_width=True)

            # 일별 데이터 상세 / 기간 누적 데이터 2개 탭
            df_daily_detail, df_period_summary = build_single_stock_analytics(
                df,
                investor=selected_investor,
                period_label=selected_period,
            )

            sub_daily_tab, sub_accum_tab = st.tabs(["📝 일별 데이터 상세", "📊 기간 누적 데이터"])

            with sub_daily_tab:
                if not df_daily_detail.empty:
                    inv_col_name = f"{selected_investor} 순매수 (억원)"

                    def _style_zscore(val):
                        if pd.notna(val) and val >= 2.0:
                            return "color: #f97316; font-weight: 700;"
                        if pd.notna(val) and val <= -2.0:
                            return "color: #38bdf8; font-weight: 700;"
                        return ""

                    styled_daily = (
                        df_daily_detail.style
                        .format(
                            {
                                "주가": "{:,.0f}",
                                inv_col_name: "{:,.2f}",
                                "수급강도(%)": "{:,.2f}",
                                "수급지배력(%)": "{:,.2f}",
                                "ZScore": "{:,.2f}",
                            },
                            na_rep="—",
                        )
                        .map(_style_zscore, subset=["ZScore"])
                    )
                    st.dataframe(styled_daily, use_container_width=True)
                    st.caption("💡 `수급강도(%)`: 당일 순매수 ÷ 당일 시총 | `수급지배력(%)`: 당일 순매수 ÷ 당일 거래대금 | `ZScore`: 최근 20영업일 기준 표준화 점수 (주황색 ≥ +2.0 수급 폭발)")
                else:
                    st.info("표시할 일별 데이터가 없습니다.")

            with sub_accum_tab:
                if not df_period_summary.empty:
                    def _style_signed(val):
                        if pd.notna(val) and val > 0:
                            return "color: #ef4444; font-weight: 600;"
                        if pd.notna(val) and val < 0:
                            return "color: #60a5fa; font-weight: 600;"
                        return ""

                    styled_period = (
                        df_period_summary.style
                        .format(
                            {
                                "평균거래대금(억)": "{:,.0f}",
                                "누적순매수(억)": "{:,.0f}",
                                "누적수급강도(%)": "{:,.2f}",
                                "누적수급지배력(%)": "{:,.2f}",
                                "ZScore": "{:,.2f}",
                                "주가등락률(%)": "{:+,.2f}",
                            },
                            na_rep="—",
                        )
                        .map(_style_signed, subset=["누적순매수(억)", "주가등락률(%)"])
                    )
                    st.dataframe(styled_period, use_container_width=True, hide_index=True)
                    st.caption(
                        "💡 `누적수급강도(%)`: 20일 이하는 최신 시총 기준, 20일 초과는 기간 평균 시총 기준 | "
                        "`ZScore`: 1~5일은 최근 20일, 10~20일은 최근 60일 롤링 분포 기준 (20일 초과 구간은 통계적 왜곡 방지를 위해 `—` 표기) | "
                        "`추정평단가(괴리율)`: 순매수(+)일 종가 가중평균 대비 현재가 이격"
                    )
                else:
                    st.info("표시할 기간 누적 데이터가 없습니다.")

        with col_right:
            st.markdown(
                f"<div style='font-size: 1.00rem; font-weight: 600; color: #E2E8F0; margin: 10px 0 6px 0; display: flex; align-items: center; gap: 6px;'>"
                f"<span>💰</span> {selected_period} 기간합계 요약"
                f"</div>",
                unsafe_allow_html=True
            )
            st.write(f"조회 기간: `{start_date[:4]}-{start_date[4:6]}-{start_date[6:]}` ~ `{end_date[:4]}-{end_date[4:6]}-{end_date[6:]}`")

            # 기간 합계 연산
            투자자_목록 = ["금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금", "투신+사모+연기금", "기관합계", "개인", "외국인", "기타법인", "기타외국인", "전체"]
            exist_investors = [inv for inv in 투자자_목록 if inv in df.columns]

            sum_series = df[exist_investors].sum()
            df_summary = pd.DataFrame({
                '투자자 구분': sum_series.index,
                '순매수 합계 (억원)': sum_series.values
            })

            def highlight_rows(row):
                val = row['투자자 구분']
                if val in ["외국인", "개인", "기관합계", "투신+사모+연기금", "전체"]:
                    return ['font-weight: bold; color: #8AB4F8;'] * len(row)
                return [''] * len(row)

            styled_summary = df_summary.style.apply(highlight_rows, axis=1).format({
                '순매수 합계 (억원)': '{:.2f}'
            })

            st.dataframe(styled_summary, use_container_width=True, height=500, hide_index=True)
            st.info("💡 모든 값은 억원 단위이며, 양수(+)는 순매수, 음수(-)는 순매도를 의미합니다.")

    else:
        st.warning("데이터가 비어 있습니다. 기간 설정 또는 종목을 변경해 다시 시도하세요.")

with tab_majors:
    st.markdown(
        "<div style='font-size: 1.20rem; font-weight: 700; color: #8AB4F8; margin: 10px 0 6px 0; display: flex; align-items: center; gap: 8px;'>"
        "<span>🏛️</span> 메이저 수급 누적 현황 (1일 / 3일 / 5일 / 10일 / 20일 누적)"
        "</div>",
        unsafe_allow_html=True,
    )
    cap_label = f"{min_mkt_cap_eok:,}억 원 이상" if min_mkt_cap_eok > 0 else "제한 없음"
    turn_label = f"{min_turnover_5d_eok:,}억 원 이상" if min_turnover_5d_eok > 0 else "제한 없음"
    st.caption(
        f"적용 필터 — 시장: **{market_choice}** | 대상 범위: **{selected_scope}** | "
        f"최소 시가총액: **{cap_label}** | 최소 5일 평균 거래대금: **{turn_label}**"
    )

    col_m_date, col_m_btn = st.columns([3, 1], vertical_alignment="bottom")
    with col_m_date:
        default_bday = datetime.datetime.strptime(get_latest_expected_trading_day(), "%Y-%m-%d").date()
        majors_date = st.date_input("조회 기준일", value=default_bday, key="majors_target_date")
        majors_date_str = majors_date.strftime("%Y%m%d")
        actual_majors_date_fmt = get_latest_expected_trading_day(majors_date_str)
    with col_m_btn:
        run_majors_btn = st.button("🔍 수급 현황 조회", type="primary", use_container_width=True, key="btn_run_majors")

    if not is_krx_trading_day(majors_date_str):
        st.info(
            f"💡 선택하신 기준일({majors_date.strftime('%Y-%m-%d')})은 휴장일(주말/공휴일)입니다. "
            f"가장 최근 거래일인 **{actual_majors_date_fmt}** 기준으로 자동 보정하여 조회합니다."
        )

    if run_majors_btn:
        progress_bar = st.progress(0, text="메이저 수급 현황 조회를 준비 중입니다...")

        def _update_progress(ratio, msg):
            progress_bar.progress(int(ratio * 100), text=msg)

        sheets_dict, meta_info = fetch_majors_net_buying_tables(
            target_date=majors_date_str,
            market=selected_market,
            scope=selected_scope,
            min_market_cap_eok=min_mkt_cap_eok,
            min_turnover_5d_eok=min_turnover_5d_eok,
            progress_callback=_update_progress,
        )
        progress_bar.empty()

        if meta_info.get("error"):
            st.error(f"❌ {meta_info['error']}")
            st.session_state.pop("majors_sheets", None)
            st.session_state.pop("majors_meta", None)
            st.session_state.pop("majors_excel_bytes", None)
        elif meta_info.get("warning"):
            st.warning(meta_info["warning"])
            st.session_state.pop("majors_sheets", None)
            st.session_state.pop("majors_meta", None)
            st.session_state.pop("majors_excel_bytes", None)
        else:
            excel_bytes = build_majors_net_buying_excel(sheets_dict)
            st.session_state["majors_sheets"] = sheets_dict
            st.session_state["majors_meta"] = {
                **meta_info,
                "market_choice": market_choice,
                "scope": selected_scope,
                "min_mkt_cap_eok": min_mkt_cap_eok,
                "min_turnover_5d_eok": min_turnover_5d_eok,
            }
            st.session_state["majors_excel_bytes"] = excel_bytes

    if "majors_sheets" in st.session_state and st.session_state["majors_sheets"]:
        saved_sheets = st.session_state["majors_sheets"]
        saved_meta = st.session_state["majors_meta"]
        saved_excel = st.session_state["majors_excel_bytes"]
        act_date_str = saved_meta["actual_date"]
        excel_filename = f"MajorsNetBuying_{act_date_str}.xlsx"

        if saved_meta.get("partial_warning"):
            st.warning(f"⚠️ {saved_meta['partial_warning']}")

        col_res_title, col_res_dl = st.columns([8, 2], vertical_alignment="bottom")
        with col_res_title:
            st.markdown(
                f"<div style='font-size: 1.05rem; font-weight: 700; color: #E2E8F0; margin: 12px 0 4px 0;'>"
                f"📋 조회 결과: 총 {saved_meta['stock_count']:,}개 종목 (기준일: {act_date_str})"
                f"</div>",
                unsafe_allow_html=True,
            )
            st.caption(
                f"시장: {saved_meta['market_choice']} | 범위: {saved_meta['scope']} | "
                f"정렬: 시가총액(억) 내림차순 | 단위: 억 원 (수급 정수 반올림)"
            )
        with col_res_dl:
            st.download_button(
                label="📥 엑셀 파일 다운로드",
                data=saved_excel,
                file_name=excel_filename,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                help=f"다운로드 파일명: {excel_filename}",
            )

        sub_tab_1d, sub_tab_3d, sub_tab_5d, sub_tab_10d, sub_tab_20d = st.tabs(["1일누적", "3일누적", "5일누적", "10일누적", "20일누적"])
        period_ranges = saved_meta.get("period_ranges", {})

        def _render_majors_df(df_sheet: pd.DataFrame, range_txt: str):
            if range_txt:
                st.caption(f"🗓️ 집계 기간: `{range_txt}` | 양매수여부(`O`): 해당 기간 외국인 > 0 및 사모펀드 > 0")
            if df_sheet is None or df_sheet.empty:
                st.info("표시할 데이터가 없습니다.")
                return

            fmt_map = {
                "시가총액(억)": "{:,.0f}",
                "20일 평균거래대금(억)": "{:,.0f}",
                "기간 평균거래대금(억)": "{:,.0f}",
                "외국인": "{:,.0f}",
                "외국인 수급강도(%)": "{:,.2f}",
                "외국인 수급지배력(%)": "{:,.2f}",
                "외국인 ZScore": "{:,.2f}",
                "외국인 순매수일": "{:,.0f}",
                "기관": "{:,.0f}",
                "연기금": "{:,.0f}",
                "투신": "{:,.0f}",
                "사모펀드": "{:,.0f}",
                "사모 수급강도(%)": "{:,.2f}",
                "사모 수급지배력(%)": "{:,.2f}",
                "사모 ZScore": "{:,.2f}",
                "사모 순매수일": "{:,.0f}",
            }

            def _style_dual(val):
                if val == "O":
                    return "color: #38bdf8; font-weight: 700;"
                return "color: #94a3b8;"

            styled = (
                df_sheet.style
                .format(fmt_map)
                .map(_style_dual, subset=["양매수여부"])
            )
            st.dataframe(styled, use_container_width=True, height=560, hide_index=True)

        with sub_tab_1d:
            _render_majors_df(saved_sheets.get("1일누적"), period_ranges.get("1일누적", ""))
        with sub_tab_3d:
            _render_majors_df(saved_sheets.get("3일누적"), period_ranges.get("3일누적", ""))
        with sub_tab_5d:
            _render_majors_df(saved_sheets.get("5일누적"), period_ranges.get("5일누적", ""))
        with sub_tab_10d:
            _render_majors_df(saved_sheets.get("10일누적"), period_ranges.get("10일누적", ""))
        with sub_tab_20d:
            _render_majors_df(saved_sheets.get("20일누적"), period_ranges.get("20일누적", ""))
    else:
        st.info("💡 좌측 사이드바에서 시장·대상 범위·시가총액·거래대금 필터를 선택한 후 **[🔍 수급 현황 조회]** 버튼을 눌러주세요.")

st.markdown("---")
st.markdown("<div style='text-align: center; color: #64748b; font-size: 0.8rem; margin-top: 8px; margin-bottom: 24px; line-height: 1.6;'>⚠️ 본 서비스에서 제공하는 모든 정보는 투자 참고용이며, 투자의 최종 결정과 책임은 투자자 본인에게 있습니다.</div>", unsafe_allow_html=True)
