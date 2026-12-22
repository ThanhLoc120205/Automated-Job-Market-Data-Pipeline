"""ETL Pipeline: Extract Indeed CSVs, transform/standardize, and load into SQLite."""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"

CANADIAN_PROVINCES: dict[str, str] = {
    "ON": "ON",
    "ONTARIO": "ON",
    "BC": "BC",
    "BRITISH COLUMBIA": "BC",
    "COLOMBIE-BRITANNIQUE": "BC",
    "AB": "AB",
    "ALBERTA": "AB",
    "QC": "QC",
    "QUEBEC": "QC",
    "QUÉBEC": "QC",
    "MB": "MB",
    "MANITOBA": "MB",
    "SK": "SK",
    "SASKATCHEWAN": "SK",
    "NS": "NS",
    "NOVA SCOTIA": "NS",
    "NOUVELLE-ÉCOSSE": "NS",
    "NB": "NB",
    "NEW BRUNSWICK": "NB",
    "NOUVEAU-BRUNSWICK": "NB",
    "NL": "NL",
    "NEWFOUNDLAND AND LABRADOR": "NL",
    "PE": "PE",
    "PEI": "PE",
    "PRINCE EDWARD ISLAND": "PE",
    "NT": "NT",
    "NORTHWEST TERRITORIES": "NT",
    "YT": "YT",
    "YUKON": "YT",
    "NU": "NU",
    "NUNAVUT": "NU",
}


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load YAML pipeline configuration."""
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def setup_logger(log_path: Path) -> logging.Logger:
    """Configure console + file logging."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("job_market_etl")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    return logger


def extract_indeed_jk(url: str) -> str | None:
    """Extract the unique Indeed job key (`jk`) from a job URL."""
    if not url or not isinstance(url, str):
        return None
    match = re.search(r"(?:[?&]jk=|/viewjob\?jk=|/rc/clk\?jk=)([a-zA-Z0-9_-]+)", url)
    return match.group(1) if match else None


def build_job_key(row: pd.Series) -> str:
    """Build a stable primary key using Indeed `jk` or fallback hash."""
    jk = extract_indeed_jk(str(row.get("link", "")))
    if jk:
        return f"jk_{jk}"
    raw_sig = "|".join([
        str(row.get("company", "")).strip().lower(),
        str(row.get("title", "")).strip().lower(),
        str(row.get("location_raw", "")).strip().lower(),
    ])
    digest = hashlib.md5(raw_sig.encode("utf-8")).hexdigest()[:16]
    return f"hash_{digest}"


def parse_salary(salary_raw: Any, salary_cfg: dict[str, Any]) -> dict[str, Any]:
    """Parse raw Indeed salary text into annualized CAD min/max/avg."""
    empty = {
        "salary_min": None,
        "salary_max": None,
        "salary_avg": None,
        "salary_period": "unknown",
    }
    if salary_raw is None or pd.isna(salary_raw):
        return empty
    text = str(salary_raw).strip()
    if not text or text.upper() == "N/A":
        return empty

    lower = text.lower()
    if any(k in lower for k in ("hour", "hr", "/h", "l'heure")):
        multiplier = float(salary_cfg.get("hours_per_year", 2080))
        period = "hourly"
    elif any(k in lower for k in ("week", "wk", "semaine")):
        multiplier = float(salary_cfg.get("weeks_per_year", 52))
        period = "weekly"
    elif any(k in lower for k in ("month", "mo", "mois")):
        multiplier = float(salary_cfg.get("months_per_year", 12))
        period = "monthly"
    elif any(k in lower for k in ("day", "jour")):
        multiplier = float(salary_cfg.get("work_days_per_year", 260))
        period = "daily"
    elif any(k in lower for k in ("year", "annum", "annual", "par an", "an", "yr")):
        multiplier = 1.0
        period = "annual"
    else:
        multiplier = 1.0
        period = "unknown"

    # Support both English ("60,000") and French Canadian ("60 000" / non-breaking space)
    matches = re.findall(r"(\d{1,3}(?:[,\s\u00a0]\d{3})+|\d+(?:\.\d+)?)\s*([kK])?", text)
    values: list[float] = []
    for num_str, k_flag in matches:
        clean_num = re.sub(r"[,\s\u00a0]", "", num_str)
        val = float(clean_num)
        if k_flag:
            val *= 1000.0
        # Heuristic: if period is unknown and number < 200, likely hourly rate
        if period == "unknown" and val < 200:
            val *= float(salary_cfg.get("hours_per_year", 2080))
            period = "hourly_inferred"
        else:
            val *= multiplier

        # Outlier guard: ignore unrealistic annualized CAD figures
        if 15000.0 <= val <= 1000000.0:
            values.append(round(val, 2))

    if not values:
        return empty

    sal_min = min(values[:2])
    sal_max = max(values[:2])
    sal_avg = round((sal_min + sal_max) / 2.0, 2)
    return {
        "salary_min": sal_min,
        "salary_max": sal_max,
        "salary_avg": sal_avg,
        "salary_period": period,
    }


def parse_location(location_raw: Any) -> dict[str, Any]:
    """Parse raw Indeed location into city, Canadian province code, is_remote, and work_mode."""
    if location_raw is None or pd.isna(location_raw):
        return {
            "city": "Unknown",
            "province": "Unknown",
            "is_remote": 0,
            "work_mode": "Unknown",
        }

    text = re.sub(r"\s+", " ", str(location_raw)).strip()
    if not text or text.upper() == "N/A":
        return {
            "city": "Unknown",
            "province": "Unknown",
            "is_remote": 0,
            "work_mode": "Unknown",
        }

    lower = text.lower()
    is_remote = int(any(kw in lower for kw in ("remote", "work from home", "télétravail")))
    is_hybrid = "hybrid" in lower or "hybride" in lower

    if is_remote:
        work_mode = "Remote"
    elif is_hybrid:
        work_mode = "Hybrid"
    else:
        work_mode = "On-site"

    # Strip work-mode annotations to isolate geographical place
    cleaned = re.sub(r"[•|–-]\s*(hybrid work|hybrid|remote|hybride|télétravail).*$", "", text, flags=re.I)
    cleaned = re.sub(r"^(?:hybrid\s+work\s+in|temporarily\s+remote\s+in|remote\s+in|hybrid\s+in)\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\b(?:remote|hybrid)\b", "", cleaned, flags=re.I).strip(" ,•-")

    if not cleaned or cleaned.lower() == "canada":
        return {
            "city": "Canada-Wide" if is_remote else "Canada",
            "province": "Canada-Wide",
            "is_remote": is_remote,
            "work_mode": work_mode,
        }

    # Try matching ", ON" or " ON" at the end or full province name
    province = "Other"
    city = cleaned

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) >= 2:
        prov_candidate = re.sub(r"\b\d[A-Z]\d\b.*$", "", parts[-1], flags=re.I).strip()
        # Handle "ON M5V 1E3" or "Ontario"
        tokens = prov_candidate.upper().split()
        if prov_candidate.upper() in CANADIAN_PROVINCES:
            province = CANADIAN_PROVINCES[prov_candidate.upper()]
            city = ", ".join(parts[:-1])
        elif tokens and tokens[0] in CANADIAN_PROVINCES:
            province = CANADIAN_PROVINCES[tokens[0]]
            city = ", ".join(parts[:-1])
        else:
            city = parts[0]
    else:
        upper_cleaned = cleaned.upper()
        if upper_cleaned in CANADIAN_PROVINCES:
            province = CANADIAN_PROVINCES[upper_cleaned]
            city = "Province-Wide"
        else:
            for name, code in CANADIAN_PROVINCES.items():
                if len(name) > 2 and re.search(rf"\b{re.escape(name)}\b", upper_cleaned):
                    province = code
                    break

    return {
        "city": city or "Unknown",
        "province": province,
        "is_remote": is_remote,
        "work_mode": work_mode,
    }


def classify_seniority(title: Any) -> str:
    """Classify job title into seniority level (English + French Canada)."""
    if not title or pd.isna(title):
        return "Unspecified"
    lower = str(title).lower()

    if re.search(r"\b(intern|internship|co-?op|student|stage|stagiaire|apprentice|apprenti|summer\s+20\d{2})\b", lower):
        return "Intern"
    if re.search(
        r"\b(lead|leader|principal|staff|manager|mgr|director|directeur|directrice|head of|vp|vice president|chef|responsable|superviseur|superviseure|supervisor|architect|architecte)\b",
        lower,
    ):
        return "Lead/Manager"
    if re.search(
        r"\b(senior|sr\.?|s[ée]nior|iii|avanc[ée]|exp[ée]riment[ée]|expert(?:e)?|confirm[ée])\b",
        lower,
    ):
        return "Senior"
    # Avoid classifying academic ranks ("Assistant/Associate Professor") as Junior corporate roles
    is_professor = bool(re.search(r"\b(professor|professeur)\b", lower))
    if not is_professor and re.search(
        r"\b(junior|jr\.?|entry[- ]?level|associate|new grad|graduate|d[ée]butant(?:e)?|assistant(?:e)?)\b",
        lower,
    ):
        return "Junior"
    if re.search(
        r"\b(intermediate|interm[ée]diaire|mid[- ]?level|mid|ii|specialist|sp[ée]cialiste)\b",
        lower,
    ):
        return "Mid"
    return "Unspecified"


DEFAULT_ROLE_CATEGORIES: list[dict[str, Any]] = [
    {"name": "Academic/Research", "patterns": [r"\bprofessor\b", r"\bprofesseur\b", r"\benseignant(?:e)?\b", r"\bresearch analyst\b"]},
    {"name": "Analytics Engineer", "patterns": [r"\banalytics engineer\b"]},
    {"name": "Data Engineer", "patterns": [r"\bdata engineer(?:ing)?\b", r"\betl\b"]},
    {"name": "AI/ML Engineer", "patterns": [r"\bai engineer\b", r"\bapplied ai\b", r"\bml engineer\b", r"\bmachine learning engineer\b"]},
    {"name": "Data Scientist", "patterns": [r"\bdata scientist\b", r"\bmachine learning\b"]},
    {"name": "BI Analyst", "patterns": [r"\bbusiness intelligence\b", r"\bbi\b"]},
    {"name": "Data Analyst", "patterns": [r"\bdata analyst\b", r"\banalytics\b", r"\breporting analyst\b"]},
    {"name": "Business Analyst", "patterns": [r"\bbusiness analyst\b", r"\bsystems? analyst\b"]},
]


def classify_role_category(
    title: Any,
    role_categories: list[dict[str, Any]] | None = None,
) -> str:
    """Group job titles into standardized Tech/Data/Cloud/IT role categories using config rules."""
    if not title or pd.isna(title):
        return "Other"
    lower = str(title).lower()
    rules = role_categories if role_categories is not None else DEFAULT_ROLE_CATEGORIES

    for rule in rules:
        name = rule.get("name", "Other")
        for pattern in rule.get("patterns", []):
            if re.search(pattern, lower):
                return name
    return "Other"


# Strict programming-context regex for the "R" language to avoid matching
# French words starting with "RÉ..." (RÉSEAUTIQUE, Régulier, Références) or "R&D".
R_LANGUAGE_PATTERNS = [
    re.compile(r"(?:python|sql|sas|spss|stata|julia|java)\s*[/,&]\s*R(?![A-Za-z\u00C0-\u024F0-9+&#-])", re.I),
    re.compile(r"(?<![A-Za-z\u00C0-\u024F0-9])R\s*[/,&]\s*(?:python|sql|sas|spss|stata|julia|visual basic|tableau|power bi)", re.I),
    re.compile(r"(?<![A-Za-z\u00C0-\u024F0-9])R\s+(?:programming|language|studio|shiny|packages?|scripts?|coding)\b", re.I),
    re.compile(r"\b(?:programming|language|using|in|with|proficiency in|experience in|experience with)\s+R(?![A-Za-z\u00C0-\u024F0-9+&#-])"),
    re.compile(r",\s*R\s*,"),
    re.compile(r"\b(?:rstudio|ggplot2?)\b", re.I),
]


def extract_skills(title: Any, description: Any, skills_keywords: list[str]) -> list[str]:
    """Extract standardized technical skills mentioned in title or description."""
    combined = f"{title or ''} {description or ''}"
    if not combined.strip() or combined.strip().upper() == "N/A N/A":
        return []

    matched: list[str] = []
    for skill in skills_keywords:
        if skill == "R":
            if any(pat.search(combined) for pat in R_LANGUAGE_PATTERNS):
                matched.append("R")
        else:
            escaped = re.escape(skill)
            if re.search(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", combined, flags=re.I):
                matched.append(skill)
    return matched


def detect_salary_outlier(row: pd.Series, salary_cfg: dict[str, Any]) -> int:
    """Flag non-representative annualized salaries (e.g. hourly teaching/lecturing >= $85/hr)."""
    sal_avg = row.get("salary_avg")
    if sal_avg is None or pd.isna(sal_avg):
        return 0

    hours_per_year = float(salary_cfg.get("hours_per_year", 2080))
    max_hourly_teaching = float(salary_cfg.get("max_hourly_teaching_cad", 85.0))
    min_annual = float(salary_cfg.get("min_annual_cad", 15000.0))
    max_annual = float(salary_cfg.get("max_annual_cad", 1000000.0))

    if sal_avg < min_annual or sal_avg > max_annual:
        return 1

    if row.get("salary_period") == "hourly":
        hourly_rate = sal_avg / hours_per_year
        title_lower = str(row.get("title", "")).lower()
        job_type_lower = str(row.get("job_type", "")).lower()
        is_teaching_or_non_ft = (
            row.get("role_category") == "Academic/Research"
            or bool(re.search(r"\b(professor|professeur|enseignant|instructor|lecturer|tutor|mentor|trainer|atpuo)\b", title_lower))
            or bool(re.search(r"\b(part[- ]?time|casual|seasonal|contract|temps partiel)\b", job_type_lower))
        )
        if hourly_rate >= max_hourly_teaching and is_teaching_or_non_ft:
            return 1
    return 0


def extract_raw_csvs(
    raw_dir: Path,
    logger: logging.Logger,
    processed_filenames: set[str] | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    """Read and concatenate unprocessed CSV files in `data/raw/`."""
    csv_files = sorted(raw_dir.glob("*.csv"))
    if processed_filenames:
        csv_files = [p for p in csv_files if p.name not in processed_filenames]

    if not csv_files:
        logger.info("No new CSV files to process in %s", raw_dir)
        return pd.DataFrame(), []

    expected_cols = [
        "CompanyName",
        "Job Title",
        "Link",
        "Salary",
        "Location",
        "Apply Method",
        "Job Type",
        "Posted Date",
        "Crawled At",
        "Job Description",
        "Page",
    ]

    frames: list[pd.DataFrame] = []
    loaded_names: list[str] = []
    for path in csv_files:
        try:
            df = pd.read_csv(path, dtype=str, keep_default_na=False)
            for col in expected_cols:
                if col not in df.columns:
                    df[col] = "N/A"
            df = df[expected_cols].copy()
            df["source_file"] = path.name
            frames.append(df)
            loaded_names.append(path.name)
            logger.info("Read %d rows from %s", len(df), path.name)
        except Exception as exc:
            logger.error("Failed reading %s: %s", path.name, exc)

    if not frames:
        return pd.DataFrame(), []

    combined = pd.concat(frames, ignore_index=True)
    return combined, loaded_names


def transform_jobs(raw_df: pd.DataFrame, cfg: dict[str, Any], logger: logging.Logger) -> pd.DataFrame:
    """Standardize raw job records and deduplicate."""
    if raw_df.empty:
        return raw_df

    df = raw_df.rename(
        columns={
            "CompanyName": "company",
            "Job Title": "title",
            "Link": "link",
            "Salary": "salary_raw",
            "Location": "location_raw",
            "Apply Method": "apply_method",
            "Job Type": "job_type",
            "Posted Date": "posted_date",
            "Crawled At": "crawled_at",
            "Job Description": "job_description",
            "Page": "page_num",
        }
    ).copy()

    for text_col in ["company", "title", "link", "salary_raw", "location_raw", "apply_method", "job_type", "posted_date", "crawled_at", "job_description"]:
        df[text_col] = df[text_col].astype(str).str.strip().replace({"": "N/A", "nan": "N/A"})

    df["page_num"] = pd.to_numeric(df["page_num"], errors="coerce").fillna(0).astype(int)
    df["job_key"] = df.apply(build_job_key, axis=1)

    # Parse Salary
    salary_parsed = df["salary_raw"].apply(lambda s: parse_salary(s, cfg.get("salary", {}))).apply(pd.Series)
    df = pd.concat([df, salary_parsed], axis=1)

    # Parse Location
    loc_parsed = df["location_raw"].apply(parse_location).apply(pd.Series)
    df = pd.concat([df, loc_parsed], axis=1)

    # Classify Title & Extract Skills
    salary_cfg = cfg.get("salary", {})
    role_categories = cfg.get("role_categories")
    df["seniority_level"] = df["title"].apply(classify_seniority)
    df["role_category"] = df["title"].apply(lambda t: classify_role_category(t, role_categories))
    df["is_salary_outlier"] = df.apply(lambda r: detect_salary_outlier(r, salary_cfg), axis=1)

    skills_keywords = cfg.get("skills_keywords", [])
    df["skills_list"] = df.apply(
        lambda r: extract_skills(r["title"], r["job_description"], skills_keywords),
        axis=1,
    )
    df["skills"] = df["skills_list"].apply(lambda items: ", ".join(items) if items else "N/A")

    # Fill missing crawled_at with current UTC ISO timestamp
    fallback_ts = datetime.now(timezone.utc).isoformat()
    df["crawled_at"] = df["crawled_at"].apply(lambda v: fallback_ts if v == "N/A" else v)
    parsed_dt = pd.to_datetime(df["crawled_at"], format="ISO8601", errors="coerce", utc=True)
    df["crawled_date"] = parsed_dt.dt.strftime("%Y-%m-%d").fillna(datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    df["days_active"] = 0

    # Score completeness so deduplication keeps the richest record
    df["_completeness"] = (
        (df["salary_avg"].notna()).astype(int) * 2
        + (df["job_description"] != "N/A").astype(int) * 2
        + (df["job_type"] != "N/A").astype(int)
        + (df["posted_date"] != "N/A").astype(int)
    )
    df = df.sort_values(by=["_completeness", "crawled_at"], ascending=[False, False])

    before_dedup = len(df)
    df = df.drop_duplicates(subset=["job_key"], keep="first")

    # Secondary deduplication on normalized (company, title, location_raw)
    df["_sig"] = (
        df["company"].str.lower().str.strip()
        + "|"
        + df["title"].str.lower().str.strip()
        + "|"
        + df["location_raw"].str.lower().str.strip()
    )
    df = df.drop_duplicates(subset=["_sig"], keep="first").drop(columns=["_completeness", "_sig"])

    logger.info("Deduplicated %d -> %d unique jobs", before_dedup, len(df))
    return df.reset_index(drop=True)


def init_sqlite_schema(conn: sqlite3.Connection) -> None:
    """Create SQLite tables and indexes if they do not exist."""
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            job_key TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            title TEXT NOT NULL,
            link TEXT,
            salary_raw TEXT,
            salary_min REAL,
            salary_max REAL,
            salary_avg REAL,
            salary_period TEXT,
            is_salary_outlier INTEGER DEFAULT 0,
            location_raw TEXT,
            city TEXT,
            province TEXT,
            is_remote INTEGER,
            work_mode TEXT,
            apply_method TEXT,
            job_type TEXT,
            posted_date TEXT,
            crawled_at TEXT,
            crawled_date TEXT,
            first_seen_at TEXT,
            last_seen_at TEXT,
            days_active INTEGER DEFAULT 0,
            seniority_level TEXT,
            role_category TEXT,
            skills TEXT,
            job_description TEXT,
            page_num INTEGER,
            source_file TEXT,
            updated_at TEXT
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS job_skills (
            job_key TEXT NOT NULL,
            skill TEXT NOT NULL,
            PRIMARY KEY (job_key, skill),
            FOREIGN KEY (job_key) REFERENCES jobs(job_key) ON DELETE CASCADE
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS etl_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at TEXT NOT NULL,
            files_processed INTEGER NOT NULL,
            raw_rows INTEGER NOT NULL,
            unique_rows INTEGER NOT NULL,
            status TEXT NOT NULL,
            notes TEXT
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processed_files (
            filename TEXT PRIMARY KEY,
            processed_at TEXT NOT NULL,
            row_count INTEGER NOT NULL
        );
        """
    )
    # Lightweight schema migration for existing DBs
    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
    }
    if "first_seen_at" not in existing_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN first_seen_at TEXT;")
    if "last_seen_at" not in existing_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN last_seen_at TEXT;")
    if "is_salary_outlier" not in existing_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN is_salary_outlier INTEGER DEFAULT 0;")
    if "crawled_date" not in existing_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN crawled_date TEXT;")
    if "days_active" not in existing_cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN days_active INTEGER DEFAULT 0;")

    # Backfill time-derived columns for pre-existing rows
    conn.execute(
        """
        UPDATE jobs
        SET crawled_date = SUBSTR(crawled_at, 1, 10)
        WHERE (crawled_date IS NULL OR crawled_date = '')
          AND crawled_at IS NOT NULL AND LENGTH(crawled_at) >= 10;
        """
    )
    conn.execute(
        """
        UPDATE jobs
        SET days_active = MAX(
            0,
            CAST(julianday(SUBSTR(last_seen_at, 1, 10)) - julianday(SUBSTR(first_seen_at, 1, 10)) AS INTEGER)
        )
        WHERE first_seen_at IS NOT NULL AND last_seen_at IS NOT NULL
          AND LENGTH(first_seen_at) >= 10 AND LENGTH(last_seen_at) >= 10;
        """
    )

    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_province ON jobs(province);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_role ON jobs(role_category);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_seniority ON jobs(seniority_level);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_crawled_date ON jobs(crawled_date);")
    conn.commit()


def load_to_sqlite(
    clean_df: pd.DataFrame,
    db_path: Path,
    files_processed: int,
    raw_rows: int,
    file_names: list[str],
    logger: logging.Logger,
) -> int:
    """Upsert transformed jobs and skill bridge records into SQLite."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()

    with sqlite3.connect(db_path) as conn:
        init_sqlite_schema(conn)

        if clean_df.empty:
            conn.execute(
                """
                INSERT INTO etl_runs (run_at, files_processed, raw_rows, unique_rows, status, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now_iso, files_processed, raw_rows, 0, "NO_DATA", "No CSV rows found"),
            )
            conn.commit()
            return 0

        job_cols = [
            "job_key",
            "company",
            "title",
            "link",
            "salary_raw",
            "salary_min",
            "salary_max",
            "salary_avg",
            "salary_period",
            "is_salary_outlier",
            "location_raw",
            "city",
            "province",
            "is_remote",
            "work_mode",
            "apply_method",
            "job_type",
            "posted_date",
            "crawled_at",
            "crawled_date",
            "first_seen_at",
            "last_seen_at",
            "days_active",
            "seniority_level",
            "role_category",
            "skills",
            "job_description",
            "page_num",
            "source_file",
            "updated_at",
        ]

        export_df = clean_df.copy()
        export_df["first_seen_at"] = export_df["crawled_at"]
        export_df["last_seen_at"] = export_df["crawled_at"]
        export_df["updated_at"] = now_iso

        placeholders = ", ".join(["?"] * len(job_cols))
        col_list = ", ".join(job_cols)
        update_assignments = ", ".join(
            f"{c} = excluded.{c}"
            for c in job_cols
            if c not in ("job_key", "first_seen_at", "last_seen_at", "days_active")
        )
        upsert_sql = (
            f"INSERT INTO jobs ({col_list}) VALUES ({placeholders}) "
            f"ON CONFLICT(job_key) DO UPDATE SET "
            f"first_seen_at = MIN(COALESCE(jobs.first_seen_at, excluded.first_seen_at), excluded.first_seen_at), "
            f"last_seen_at = MAX(COALESCE(jobs.last_seen_at, excluded.last_seen_at), excluded.last_seen_at), "
            f"days_active = MAX(0, CAST("
            f"julianday(SUBSTR(MAX(COALESCE(jobs.last_seen_at, excluded.last_seen_at), excluded.last_seen_at), 1, 10)) - "
            f"julianday(SUBSTR(MIN(COALESCE(jobs.first_seen_at, excluded.first_seen_at), excluded.first_seen_at), 1, 10)) "
            f"AS INTEGER)), "
            f"{update_assignments}"
        )

        rows_to_insert = [
            tuple(None if pd.isna(v) else v for v in row)
            for row in export_df[job_cols].itertuples(index=False, name=None)
        ]
        conn.executemany(upsert_sql, rows_to_insert)

        # Refresh job_skills for processed keys
        job_keys = export_df["job_key"].tolist()
        conn.executemany("DELETE FROM job_skills WHERE job_key = ?", [(k,) for k in job_keys])

        skill_rows: list[tuple[str, str]] = []
        for _, row in export_df.iterrows():
            for skill in row["skills_list"]:
                skill_rows.append((row["job_key"], skill))
        if skill_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO job_skills (job_key, skill) VALUES (?, ?)",
                skill_rows,
            )

        if file_names:
            conn.executemany(
                "INSERT OR REPLACE INTO processed_files (filename, processed_at, row_count) VALUES (?, ?, ?)",
                [(fname, now_iso, len(export_df)) for fname in file_names],
            )

        conn.execute(
            """
            INSERT INTO etl_runs (run_at, files_processed, raw_rows, unique_rows, status, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                files_processed,
                raw_rows,
                len(export_df),
                "SUCCESS",
                f"Files: {', '.join(file_names)}",
            ),
        )
        conn.commit()
        logger.info("Loaded %d unique jobs and %d skill tags into %s", len(export_df), len(skill_rows), db_path)
        return len(export_df)


def run_pipeline(config_path: Path = DEFAULT_CONFIG_PATH, force: bool = False) -> dict[str, Any]:
    """Execute the full Extract -> Transform -> Load pipeline."""
    cfg = load_config(config_path)
    paths = cfg["paths"]

    raw_dir = PROJECT_ROOT / paths["raw_dir"]
    processed_dir = PROJECT_ROOT / paths["processed_dir"]
    db_path = PROJECT_ROOT / paths["sqlite_db"]
    log_path = PROJECT_ROOT / paths["log_file"]

    raw_dir.mkdir(parents=True, exist_ok=True)
    processed_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logger(log_path)

    logger.info("Starting Job Market ETL Pipeline (force=%s)...", force)
    processed_filenames: set[str] = set()
    if db_path.exists() and not force:
        with sqlite3.connect(db_path) as conn:
            init_sqlite_schema(conn)
            processed_filenames = {
                row[0] for row in conn.execute("SELECT filename FROM processed_files").fetchall()
            }

    raw_df, file_names = extract_raw_csvs(raw_dir, logger, processed_filenames=processed_filenames)
    raw_count = len(raw_df)

    clean_df = transform_jobs(raw_df, cfg, logger)
    loaded_count = load_to_sqlite(
        clean_df=clean_df,
        db_path=db_path,
        files_processed=len(file_names),
        raw_rows=raw_count,
        file_names=file_names,
        logger=logger,
    )

    if not clean_df.empty:
        csv_out = processed_dir / "clean_jobs.csv"
        clean_df.drop(columns=["skills_list"]).to_csv(csv_out, index=False, encoding="utf-8-sig")
        logger.info("Saved clean snapshot CSV to %s", csv_out)

    logger.info("Pipeline finished: raw=%d, loaded=%d", raw_count, loaded_count)
    return {
        "files_processed": len(file_names),
        "raw_rows": raw_count,
        "loaded_rows": loaded_count,
        "db_path": str(db_path),
    }


if __name__ == "__main__":
    import sys

    force_run = "--force" in sys.argv
    summary = run_pipeline(force=force_run)
    print(f"ETL Summary: {summary}")
