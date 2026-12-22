# Automated Job Market Data Pipeline (Canada)

Hệ thống thu thập, làm sạch, lưu trữ và trực quan hóa dữ liệu thị trường việc làm Canada từ Indeed (`ca.indeed.com`), phục vụ phân tích dữ liệu Data Analyst.

## Kiến trúc tổng thể (3 tầng)

1. **Extract (Chrome Extension):** `Run_tool_lay_job_indeed/`
   - Thu thập 11 trường dữ liệu: `CompanyName`, `Job Title`, `Link`, `Salary`, `Location`, `Apply Method`, `Job Type`, `Posted Date`, `Crawled At`, `Job Description`, `Page`.
   - Có cơ chế fallback selector chống lỗi `N/A`, tự phục hồi trang 404, và random delay giảm rủi ro bị chặn/CAPTCHA.
2. **Transform & Load (Python + Pandas + SQLite):** `src/etl.py`
   - Tự động quét & gộp toàn bộ file CSV trong `data/raw/` (tương thích cả CSV cũ 7 cột lẫn CSV mới 11 cột).
   - Chuẩn hóa mức lương về **Annual CAD** (`salary_min`, `salary_max`, `salary_avg`).
   - Tách `city`, `province` (tỉnh bang Canada), `work_mode` (`Remote`/`Hybrid`/`On-site`).
   - Phân loại `seniority_level`, `role_category` và trích xuất kỹ năng (`SQL`, `Python`, `Power BI`, `Tableau`, `AWS`...).
   - Khử trùng lặp theo `jk` key hoặc `(company, title, location)` và lưu vào `data/job_market.db` (SQLite WAL mode) cùng bảng `job_skills` và `etl_runs`.
3. **Serve & Visualize (Streamlit + Plotly):** `src/app.py`
   - Dashboard tương tác với bộ lọc đa chiều, KPI tổng quan, phân tích lương theo cấp bậc, bản đồ/biểu đồ tỉnh bang, top kỹ năng, bảng tra cứu chi tiết và nhật ký chạy ETL.

## Cấu trúc thư mục

```text
Automated_Job_Market_Data_Pipeline/
├── Run_tool_lay_job_indeed/   # Chrome Extension (Manifest V3)
├── data/
│   ├── raw/                   # Nơi lưu các file CSV crawl từ Extension
│   ├── processed/             # Snapshot dữ liệu sạch (clean_jobs.csv)
│   └── job_market.db          # SQLite Database chính
├── logs/                      # Log quá trình chạy ETL (pipeline.log)
├── src/
│   ├── etl.py                 # Script Extract - Transform - Load
│   └── app.py                 # Streamlit Dashboard
├── tests/
│   └── test_etl.py            # Kiểm thử unit & integration cho ETL
├── config.yaml                # Cấu hình đường dẫn, quy đổi lương, danh sách kỹ năng
└── requirements.txt           # Thư viện Python
```

## Hướng dẫn chạy

1. **Cài đặt thư viện:**
   ```bash
   pip install -r requirements.txt
   ```
2. **Thu thập dữ liệu (hoặc dùng file mẫu sẵn trong `data/raw/`):**
   - Cài Extension `Run_tool_lay_job_indeed` vào Chrome (`chrome://extensions/` → Developer Mode → Load unpacked).
   - Vào `ca.indeed.com`, tìm việc và tải file CSV vào `data/raw/`.
3. **Chạy ETL Pipeline:**
   ```bash
   python src/etl.py
   ```
4. **Mở Dashboard Streamlit:**
   ```bash
   streamlit run src/app.py
   ```
5. **Chạy kiểm thử tự động:**
   ```bash
   pytest -v
   ```
