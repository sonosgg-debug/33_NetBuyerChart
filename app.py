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
    get_latest_expected_trading_day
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
        max-height: 38px !important;
        line-height: 36px !important;
        padding: 0 16px !important;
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

    # 1. 서버 캐시 DB 연결 상태 안내 위젯
    db_info = get_db_status()
    if db_info.get("connected"):
        latest_d = str(db_info.get("latest_date", ""))
        if len(latest_d) == 8:
            latest_fmt = f"{latest_d[:4]}-{latest_d[4:6]}-{latest_d[6:]}"
        else:
            latest_fmt = latest_d or "확인 중"
        st.markdown(
            f"""
            <div style='background-color: #0f172a; border: 1px solid #10b981; border-radius: 8px; padding: 10px 12px; margin-bottom: 10px;'>
                <div style='font-size: 0.85rem; font-weight: 700; color: #10b981; display: flex; align-items: center; gap: 6px;'>
                    <span>🟢</span> 서버 캐시 DB 연동 모드
                </div>
                <div style='font-size: 0.78rem; color: #94a3b8; margin-top: 4px; line-height: 1.4;'>
                    최신 수집일: <span style='color: #f8fafc; font-weight: 600;'>{latest_fmt}</span> ({db_info.get("stock_count", 0):,}개 종목)<br>
                    <span style='color: #64748b;'>로그인 불필요 · 초고속 즉시 조회</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True
        )
    else:
        st.markdown(
            """
            <div style='background-color: #0f172a; border: 1px solid #f59e0b; border-radius: 8px; padding: 10px 12px; margin-bottom: 10px;'>
                <div style='font-size: 0.85rem; font-weight: 700; color: #f59e0b; display: flex; align-items: center; gap: 6px;'>
                    <span>🟡</span> 로컬 파일 캐시 모드
                </div>
                <div style='font-size: 0.78rem; color: #94a3b8; margin-top: 4px;'>
                    서버 캐시 DB 미발견 (로컬 파일 캐시로 동작)
                </div>
            </div>
            """,
            unsafe_allow_html=True
        )

    # 2. KIS 공용 토큰 상태 안내 배지
    kis_info = get_kis_token_status()
    if kis_info.get("available"):
        expires_str = kis_info.get("expires_at", "")
        st.markdown(
            f"""
            <div style='background-color: #0f172a; border: 1px solid #38bdf8; border-radius: 8px; padding: 8px 12px; margin-bottom: 14px;'>
                <div style='font-size: 0.82rem; font-weight: 700; color: #38bdf8; display: flex; align-items: center; gap: 6px;'>
                    <span>🔑</span> KIS 공용 토큰 연동 활성
                </div>
                <div style='font-size: 0.74rem; color: #94a3b8; margin-top: 2px;'>
                    만료: {expires_str} (무중단 보완 백업)
                </div>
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
    investors = ["외국인", "투신", "사모", "연기금", "기관합계", "개인"]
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
        st.rerun()

# -----------------------------------------------------------------------------
# 메인 화면 시각화 영역 (로그인 장벽 없이 상시 즉시 렌더링)
# -----------------------------------------------------------------------------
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

        # 일별 데이터 상세 테이블
        st.markdown(
            "<div style='font-size: 1.00rem; font-weight: 600; color: #E2E8F0; margin: 14px 0 6px 0; display: flex; align-items: center; gap: 6px;'>"
            "<span>📝</span> 일별 데이터 상세"
            "</div>",
            unsafe_allow_html=True
        )
        df_display = df[['주가', selected_investor]].copy()
        df_display.rename(columns={selected_investor: f'{selected_investor} 순매수 (억원)'}, inplace=True)
        df_display.index = df_display.index.strftime('%Y-%m-%d')

        styled_display = df_display.sort_index(ascending=False).style.format({
            '주가': '{:,.0f}',
            f'{selected_investor} 순매수 (억원)': '{:.2f}'
        })
        st.dataframe(styled_display, use_container_width=True)

    with col_right:
        st.markdown(
            f"<div style='font-size: 1.00rem; font-weight: 600; color: #E2E8F0; margin: 10px 0 6px 0; display: flex; align-items: center; gap: 6px;'>"
            f"<span>💰</span> {selected_period} 기간합계 요약"
            f"</div>",
            unsafe_allow_html=True
        )
        st.write(f"조회 기간: `{start_date[:4]}-{start_date[4:6]}-{start_date[6:]}` ~ `{end_date[:4]}-{end_date[4:6]}-{end_date[6:]}`")

        # 기간 합계 연산
        투자자_목록 = ["금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금", "기관합계", "개인", "외국인", "기타법인", "기타외국인", "전체"]
        exist_investors = [inv for inv in 투자자_목록 if inv in df.columns]

        sum_series = df[exist_investors].sum()
        df_summary = pd.DataFrame({
            '투자자 구분': sum_series.index,
            '순매수 합계 (억원)': sum_series.values
        })

        def highlight_rows(row):
            val = row['투자자 구분']
            if val in ["외국인", "개인", "기관합계", "전체"]:
                return ['font-weight: bold; color: #8AB4F8;'] * len(row)
            return [''] * len(row)

        styled_summary = df_summary.style.apply(highlight_rows, axis=1).format({
            '순매수 합계 (억원)': '{:.2f}'
        })

        st.dataframe(styled_summary, use_container_width=True, height=500, hide_index=True)
        st.info("💡 모든 값은 억원 단위이며, 양수(+)는 순매수, 음수(-)는 순매도를 의미합니다.")

else:
    st.warning("데이터가 비어 있습니다. 기간 설정 또는 종목을 변경해 다시 시도하세요.")

st.markdown("---")
st.markdown("<div style='text-align: center; color: #64748b; font-size: 0.8rem; margin-top: 8px; margin-bottom: 24px; line-height: 1.6;'>⚠️ 본 서비스에서 제공하는 모든 정보는 투자 참고용이며, 투자의 최종 결정과 책임은 투자자 본인에게 있습니다.</div>", unsafe_allow_html=True)
