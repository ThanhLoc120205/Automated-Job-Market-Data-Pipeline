"""Streamlit Dashboard for Automated Canada Job Market Data Pipeline."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.etl import load_config, run_pipeline

st.set_page_config(
    page_title="Canada Job Market Data Pipeline",
    layout="wide",
    initial_sidebar_state="expanded",
)


@st.cache_data(ttl=60)
def load_data_from_sqlite(db_path: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Load jobs, job_skills, and etl_runs tables from SQLite."""
    path = Path(db_path)
    if not path.exists():
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    with sqlite3.connect(path) as conn:
        jobs_df = pd.read_sql_query(
            """
            SELECT job_key, company, title, link, salary_raw, salary_min, salary_max,
                   salary_avg, salary_period, is_salary_outlier, location_raw, city,
                   province, is_remote, work_mode, apply_method, job_type, posted_date,
                   crawled_at, crawled_date, first_seen_at, last_seen_at, days_active,
                   seniority_level, role_category, skills, page_num, source_file, updated_at
            FROM jobs
            """,
            conn,
        )
        skills_df = pd.read_sql_query("SELECT * FROM job_skills", conn)
        runs_df = pd.read_sql_query(
            "SELECT * FROM etl_runs ORDER BY run_id DESC LIMIT 25", conn
        )
    return jobs_df, skills_df, runs_df


def main() -> None:
    cfg = load_config()
    db_path = PROJECT_ROOT / cfg["paths"]["sqlite_db"]

    st.title("Automated Canada Job Market Dashboard")
    st.caption(
        "Dữ liệu thu thập từ Indeed Canada (Chrome Extension) → Chuẩn hóa ETL (Python/Pandas) → Lưu trữ SQLite → Trực quan hóa Streamlit & Plotly"
    )

    with st.sidebar:
        st.header("Điều khiển Pipeline")
        if st.button("Chạy lại ETL Pipeline", width="stretch"):
            with st.spinner("Đang quét data/raw/ và cập nhật SQLite..."):
                summary = run_pipeline()
                st.cache_data.clear()
            st.success(
                f"Đã xử lý {summary['files_processed']} file | "
                f"{summary['raw_rows']} dòng thô → {summary['loaded_rows']} job sạch."
            )

        st.divider()

    jobs_df, skills_df, runs_df = load_data_from_sqlite(str(db_path))

    if jobs_df.empty:
        st.warning(
            "Chưa có dữ liệu trong SQLite. Hãy đặt file CSV vào `data/raw/` và bấm **Chạy lại ETL Pipeline** ở thanh bên."
        )
        return

    # Ensure crawled_date exists cleanly for date range filtering and trend chart
    if "crawled_date" not in jobs_df.columns:
        jobs_df["crawled_date"] = pd.to_datetime(jobs_df["crawled_at"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
    jobs_df["crawled_date"] = jobs_df["crawled_date"].fillna(
        pd.to_datetime(jobs_df["crawled_at"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
    )
    if "days_active" not in jobs_df.columns:
        jobs_df["days_active"] = 0
    jobs_df["days_active"] = pd.to_numeric(jobs_df["days_active"], errors="coerce").fillna(0).astype(int)

    valid_dates = pd.to_datetime(jobs_df["crawled_date"], errors="coerce").dropna().dt.date

    # --- Sidebar Filters ---
    with st.sidebar:
        st.header("Bộ lọc dữ liệu")
        search_query = st.text_input("Tìm theo tiêu đề hoặc công ty", "")

        date_range = None
        if not valid_dates.empty:
            min_date = valid_dates.min()
            max_date = valid_dates.max()
            date_range = st.date_input(
                "Khoảng thời gian crawl",
                value=(min_date, max_date),
                min_value=min_date,
                max_value=max_date,
            )

        provinces = sorted(jobs_df["province"].dropna().unique().tolist())
        selected_provinces = st.multiselect("Tỉnh bang (Province)", provinces, default=provinces)

        roles = sorted(jobs_df["role_category"].dropna().unique().tolist())
        selected_roles = st.multiselect("Nhóm ngành (Role)", roles, default=roles)

        seniorities = sorted(jobs_df["seniority_level"].dropna().unique().tolist())
        selected_seniorities = st.multiselect("Cấp bậc (Seniority)", seniorities, default=seniorities)

        work_modes = sorted(jobs_df["work_mode"].dropna().unique().tolist())
        selected_work_modes = st.multiselect("Hình thức (Work Mode)", work_modes, default=work_modes)

        available_skills = sorted(skills_df["skill"].dropna().unique().tolist()) if not skills_df.empty else []
        selected_skills = st.multiselect("Lọc theo kỹ năng (Skills)", available_skills)

        include_outliers = st.checkbox(
            "Bao gồm ngoại lệ lương (giảng dạy/thỉnh giảng)",
            value=False,
            help="Mặc định loại trừ các tin trả theo giờ giảng dạy >= $85/h khi tính Mean/Median và vẽ biểu đồ lương.",
        )

    # Apply filters
    filtered = jobs_df[
        jobs_df["province"].isin(selected_provinces)
        & jobs_df["role_category"].isin(selected_roles)
        & jobs_df["seniority_level"].isin(selected_seniorities)
        & jobs_df["work_mode"].isin(selected_work_modes)
    ].copy()

    if search_query.strip():
        q = search_query.strip().lower()
        filtered = filtered[
            filtered["title"].str.lower().str.contains(q, na=False)
            | filtered["company"].str.lower().str.contains(q, na=False)
        ]

    if selected_skills and not skills_df.empty:
        matching_keys = skills_df[skills_df["skill"].isin(selected_skills)]["job_key"].unique()
        filtered = filtered[filtered["job_key"].isin(matching_keys)]

    if date_range:
        if isinstance(date_range, (tuple, list)) and len(date_range) == 2:
            start_d, end_d = date_range
        elif isinstance(date_range, (tuple, list)) and len(date_range) == 1:
            start_d = end_d = date_range[0]
        else:
            start_d = end_d = date_range
        row_dates = pd.to_datetime(filtered["crawled_date"], errors="coerce").dt.date
        filtered = filtered[(row_dates >= start_d) & (row_dates <= end_d)]

    tab_overview, tab_explorer, tab_pipeline = st.tabs(
        ["Tổng quan thị trường", "Tra cứu việc làm", "Nhật ký ETL"]
    )

    with tab_overview:
        total_jobs = len(filtered)
        if "is_salary_outlier" in filtered.columns and not include_outliers:
            salary_pool = filtered[filtered["is_salary_outlier"].fillna(0) == 0]
            outlier_count = int((filtered["is_salary_outlier"].fillna(0) == 1).sum())
        else:
            salary_pool = filtered
            outlier_count = 0
        salary_valid = salary_pool["salary_avg"].dropna()
        avg_sal = salary_valid.mean() if not salary_valid.empty else None
        med_sal = salary_valid.median() if not salary_valid.empty else None
        remote_pct = (
            (filtered["work_mode"].isin(["Remote", "Hybrid"]).mean() * 100)
            if total_jobs > 0
            else 0.0
        )

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Tổng số việc làm", f"{total_jobs:,}")
        col2.metric(
            "Lương TB (Annual CAD)",
            f"${avg_sal:,.0f}" if avg_sal is not None else "N/A",
        )
        col3.metric(
            "Lương Trung vị (CAD)",
            f"${med_sal:,.0f}" if med_sal is not None else "N/A",
        )
        col4.metric("Tỷ lệ Remote / Hybrid", f"{remote_pct:.1f}%")
        if outlier_count > 0:
            st.caption(
                f"Đã loại trừ {outlier_count} bản ghi ngoại lệ lương (giảng dạy/thỉnh giảng theo giờ) khỏi KPI Mean/Median và biểu đồ lương. "
                "Vẫn hiển thị đầy đủ trong tab Tra cứu việc làm."
            )

        if filtered.empty:
            st.info("Không có việc làm nào khớp với bộ lọc hiện tại.")
        else:
            r1_c1, r1_c2 = st.columns(2)

            with r1_c1:
                prov_counts = (
                    filtered.groupby("province", as_index=False)["job_key"]
                    .count()
                    .rename(columns={"job_key": "Số lượng job", "province": "Tỉnh bang"})
                    .sort_values("Số lượng job", ascending=True)
                )
                fig_prov = px.bar(
                    prov_counts,
                    x="Số lượng job",
                    y="Tỉnh bang",
                    orientation="h",
                    title="Phân bố việc làm theo Tỉnh bang Canada",
                    text="Số lượng job",
                    color="Số lượng job",
                    color_continuous_scale="Blues",
                )
                fig_prov.update_layout(showlegend=False, coloraxis_showscale=False)
                st.plotly_chart(fig_prov, width="stretch")

            with r1_c2:
                wm_counts = (
                    filtered.groupby("work_mode", as_index=False)["job_key"]
                    .count()
                    .rename(columns={"job_key": "Số lượng", "work_mode": "Hình thức"})
                )
                fig_wm = px.pie(
                    wm_counts,
                    names="Hình thức",
                    values="Số lượng",
                    hole=0.45,
                    title="Tỷ lệ Hình thức làm việc (Remote / Hybrid / On-site)",
                    color_discrete_sequence=px.colors.qualitative.Set2,
                )
                st.plotly_chart(fig_wm, width="stretch")

            r2_c1, r2_c2 = st.columns(2)

            with r2_c1:
                sal_df = salary_pool.dropna(subset=["salary_avg"]).copy()
                if sal_df.empty:
                    st.info("Không có dữ liệu mức lương hợp lệ trong tập lọc hiện tại.")
                else:
                    fig_sal = px.box(
                        sal_df,
                        x="seniority_level",
                        y="salary_avg",
                        color="seniority_level",
                        points="all",
                        title="Phân bố mức lương năm (CAD) theo Cấp bậc",
                        labels={"seniority_level": "Cấp bậc", "salary_avg": "Lương trung bình (CAD/năm)"},
                    )
                    fig_sal.update_layout(showlegend=False)
                    st.plotly_chart(fig_sal, width="stretch")

            with r2_c2:
                filtered_skills = skills_df[skills_df["job_key"].isin(filtered["job_key"])]
                if filtered_skills.empty:
                    st.info("Chưa trích xuất được kỹ năng từ mô tả công việc.")
                else:
                    top_skills = (
                        filtered_skills.groupby("skill", as_index=False)["job_key"]
                        .count()
                        .rename(columns={"skill": "Kỹ năng", "job_key": "Số job yêu cầu"})
                        .sort_values("Số job yêu cầu", ascending=True)
                        .tail(15)
                    )
                    fig_skills = px.bar(
                        top_skills,
                        x="Số job yêu cầu",
                        y="Kỹ năng",
                        orientation="h",
                        title="Top Kỹ năng được yêu cầu nhiều nhất",
                        text="Số job yêu cầu",
                        color="Số job yêu cầu",
                        color_continuous_scale="Teal",
                    )
                    fig_skills.update_layout(coloraxis_showscale=False)
                    st.plotly_chart(fig_skills, width="stretch")

            r3_c1, r3_c2 = st.columns(2)

            with r3_c1:
                top_companies = (
                    filtered.groupby("company", as_index=False)["job_key"]
                    .count()
                    .rename(columns={"company": "Công ty", "job_key": "Số tin tuyển dụng"})
                    .sort_values("Số tin tuyển dụng", ascending=True)
                    .tail(10)
                )
                fig_comp = px.bar(
                    top_companies,
                    x="Số tin tuyển dụng",
                    y="Công ty",
                    orientation="h",
                    title="Top Nhà tuyển dụng",
                    text="Số tin tuyển dụng",
                )
                st.plotly_chart(fig_comp, width="stretch")

            with r3_c2:
                role_counts = (
                    filtered.groupby("role_category", as_index=False)["job_key"]
                    .count()
                    .rename(columns={"role_category": "Nhóm ngành", "job_key": "Số lượng"})
                    .sort_values("Số lượng", ascending=False)
                )
                fig_role = px.bar(
                    role_counts,
                    x="Nhóm ngành",
                    y="Số lượng",
                    title="Phân bố theo Nhóm ngành dữ liệu",
                    text="Số lượng",
                    color="Nhóm ngành",
                )
                fig_role.update_layout(showlegend=False)
                st.plotly_chart(fig_role, width="stretch")

            # Daily job trend chart
            daily_counts = (
                filtered.dropna(subset=["crawled_date"])
                .groupby("crawled_date", as_index=False)["job_key"]
                .count()
                .rename(columns={"crawled_date": "Ngày thu thập", "job_key": "Số lượng job"})
                .sort_values("Ngày thu thập")
            )
            if not daily_counts.empty:
                fig_daily = px.bar(
                    daily_counts,
                    x="Ngày thu thập",
                    y="Số lượng job",
                    title="Số lượng việc làm thu thập theo ngày",
                    text="Số lượng job",
                    color_discrete_sequence=["#2563EB"],
                )
                fig_daily.update_xaxes(type="category")
                fig_daily.update_traces(textposition="outside")
                st.plotly_chart(fig_daily, width="stretch")

    with tab_explorer:
        st.subheader(f"Danh sách việc làm ({len(filtered)} kết quả)")
        display_cols = [
            "company",
            "title",
            "role_category",
            "seniority_level",
            "city",
            "province",
            "work_mode",
            "salary_raw",
            "salary_avg",
            "is_salary_outlier",
            "apply_method",
            "job_type",
            "posted_date",
            "crawled_date",
            "days_active",
            "skills",
            "link",
        ]
        st.dataframe(
            filtered[display_cols],
            width="stretch",
            hide_index=True,
            column_config={
                "company": "Công ty",
                "title": "Tiêu đề",
                "role_category": "Nhóm ngành",
                "seniority_level": "Cấp bậc",
                "city": "Thành phố",
                "province": "Tỉnh bang",
                "work_mode": "Hình thức",
                "salary_raw": "Lương gốc",
                "salary_avg": st.column_config.NumberColumn("Lương TB (CAD/năm)", format="$%,.0f"),
                "is_salary_outlier": st.column_config.CheckboxColumn("Ngoại lệ lương"),
                "apply_method": "Ứng tuyển",
                "job_type": "Loại hình",
                "posted_date": "Ngày đăng",
                "crawled_date": "Ngày crawl",
                "days_active": st.column_config.NumberColumn("Số ngày tồn tại", format="%d ngày"),
                "skills": "Kỹ năng",
                "link": st.column_config.LinkColumn("Liên kết", display_text="Mở tin"),
            },
        )

        csv_bytes = filtered.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig")
        st.download_button(
            label="Tải danh sách đã lọc (CSV)",
            data=csv_bytes,
            file_name="filtered_canada_jobs.csv",
            mime="text/csv",
        )

    with tab_pipeline:
        st.subheader("Lịch sử chạy ETL Pipeline")
        if runs_df.empty:
            st.info("Chưa có log lịch sử chạy.")
        else:
            st.dataframe(
                runs_df,
                width="stretch",
                hide_index=True,
                column_config={
                    "run_id": "Run ID",
                    "run_at": "Thời gian chạy (UTC)",
                    "files_processed": "Số file CSV",
                    "raw_rows": "Số dòng thô",
                    "unique_rows": "Số job sạch",
                    "status": "Trạng thái",
                    "notes": "Ghi chú",
                },
            )


if __name__ == "__main__":
    main()
