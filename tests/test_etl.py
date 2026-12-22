"""Unit and integration tests for the Automated Job Market ETL Pipeline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import yaml

from src.etl import (
    classify_role_category,
    classify_seniority,
    extract_skills,
    parse_location,
    parse_salary,
    run_pipeline,
)

SALARY_CFG = {
    "hours_per_year": 2080,
    "weeks_per_year": 52,
    "months_per_year": 12,
    "work_days_per_year": 260,
}


def test_parse_salary_variants() -> None:
    annual = parse_salary("$60,000 - $80,000 a year", SALARY_CFG)
    assert annual["salary_min"] == 60000.0
    assert annual["salary_max"] == 80000.0
    assert annual["salary_avg"] == 70000.0
    assert annual["salary_period"] == "annual"

    hourly = parse_salary("$35 an hour", SALARY_CFG)
    assert hourly["salary_avg"] == 35 * 2080
    assert hourly["salary_period"] == "hourly"

    monthly = parse_salary("$5,000 - $6,000 a month", SALARY_CFG)
    assert monthly["salary_min"] == 60000.0
    assert monthly["salary_max"] == 72000.0
    assert monthly["salary_period"] == "monthly"

    k_salary = parse_salary("$75K - $95K a year", SALARY_CFG)
    assert k_salary["salary_min"] == 75000.0
    assert k_salary["salary_max"] == 95000.0

    na_salary = parse_salary("N/A", SALARY_CFG)
    assert na_salary["salary_avg"] is None

    fr_salary = parse_salary("60 000 $ - 75 000 $ par an", SALARY_CFG)
    assert fr_salary["salary_min"] == 60000.0
    assert fr_salary["salary_max"] == 75000.0
    assert fr_salary["salary_period"] == "annual"

    outlier = parse_salary("$5 a year", SALARY_CFG)
    assert outlier["salary_avg"] is None

    en_dash_hourly = parse_salary("$28.26–$34.43 an hour - Permanent, Full-time", SALARY_CFG)
    assert en_dash_hourly["salary_min"] == round(28.26 * 2080, 2)
    assert en_dash_hourly["salary_max"] == round(34.43 * 2080, 2)
    assert en_dash_hourly["salary_period"] == "hourly"


def test_parse_location_canada() -> None:
    on = parse_location("Toronto, ON")
    assert on == {"city": "Toronto", "province": "ON", "is_remote": 0, "work_mode": "On-site"}

    remote_ca = parse_location("Remote in Canada")
    assert remote_ca["is_remote"] == 1
    assert remote_ca["work_mode"] == "Remote"
    assert remote_ca["province"] == "Canada-Wide"

    hybrid = parse_location("Toronto, ON • Hybrid work")
    assert hybrid == {"city": "Toronto", "province": "ON", "is_remote": 0, "work_mode": "Hybrid"}

    remote_bc = parse_location("Remote in Vancouver, BC")
    assert remote_bc == {"city": "Vancouver", "province": "BC", "is_remote": 1, "work_mode": "Remote"}

    hybrid_in = parse_location("Hybrid work in Toronto, ON")
    assert hybrid_in == {"city": "Toronto", "province": "ON", "is_remote": 0, "work_mode": "Hybrid"}


def test_classify_title_and_skills() -> None:
    import pandas as pd

    from src.etl import detect_salary_outlier, load_config

    assert classify_seniority("Data Analyst Intern (Co-op)") == "Intern"
    assert classify_seniority("Junior Business Intelligence Analyst") == "Junior"
    assert classify_seniority("Senior Data Engineer") == "Senior"
    assert classify_seniority("Intermediate Data Analyst") == "Mid"
    assert classify_seniority("Analyste intermédiaire") == "Mid"
    assert classify_seniority("Assistant Professor in AI") != "Junior"
    assert classify_seniority("Directrice des données") == "Lead/Manager"

    cfg = load_config()
    role_rules = cfg["role_categories"]
    assert classify_role_category("Junior Data Analyst", role_rules) == "Data Analyst"
    assert classify_role_category("Business Intelligence Analyst", role_rules) == "BI Analyst"
    assert classify_role_category("Analyste en données et intelligence d’affaires", role_rules) == "BI Analyst"
    assert classify_role_category("Senior Data Engineer", role_rules) == "Data Engineer"
    assert classify_role_category("Senior Applied AI Engineer", role_rules) == "AI/ML Engineer"
    assert classify_role_category("DevOps & Cloud Infrastructure Engineer (AWS)", role_rules) == "Cloud/DevOps Engineer"
    assert classify_role_category("Software Developer", role_rules) == "Software/QA Engineer"
    assert classify_role_category("Assistant Professor in Artificial Intelligence", role_rules) == "Academic/Research"

    skills = extract_skills(
        "Data Analyst",
        "Remote role requiring SQL, Python, R, and Power BI.",
        ["SQL", "Python", "R", "Power BI", "Tableau"],
    )
    assert skills == ["SQL", "Python", "R", "Power BI"]

    no_r_false_positive = extract_skills(
        "INFORMATIQUE ET RÉSEAUTIQUE",
        "Remote work for R&D. Rémunération et Références exigées using SQL.",
        ["SQL", "R"],
    )
    assert no_r_false_positive == ["SQL"]

    r_context = extract_skills(
        "Data Scientist",
        "Experience with Python/R and creating visualizations in R using ggplot2.",
        ["Python", "R"],
    )
    assert r_context == ["Python", "R"]

    prof_row = pd.Series({
        "title": "Assistant Professor in AI",
        "salary_avg": 239.47 * 2080,
        "salary_period": "hourly",
        "role_category": "Academic/Research",
        "job_type": "Part-time",
    })
    assert detect_salary_outlier(prof_row, SALARY_CFG) == 1

    normal_row = pd.Series({
        "title": "Data Analyst",
        "salary_avg": 40.0 * 2080,
        "salary_period": "hourly",
        "role_category": "Data Analyst",
        "job_type": "Full-time",
    })
    assert detect_salary_outlier(normal_row, SALARY_CFG) == 0


def test_end_to_end_pipeline_with_legacy_and_new_csv(tmp_path: Path, monkeypatch) -> None:
    import src.etl as etl_mod

    raw_dir = tmp_path / "data" / "raw"
    processed_dir = tmp_path / "data" / "processed"
    db_path = tmp_path / "data" / "job_market.db"
    log_path = tmp_path / "logs" / "pipeline.log"
    raw_dir.mkdir(parents=True)

    # Legacy 7-column CSV
    (raw_dir / "legacy.csv").write_text(
        "CompanyName,Job Title,Link,Salary,Location,Apply Method,Page\n"
        '"Acme Corp","Junior Data Analyst","https://ca.indeed.com/viewjob?jk=abc123","$60,000 a year","Toronto, ON","Apply Now",1\n',
        encoding="utf-8",
    )
    # Upgraded 11-column CSV with duplicate jk=abc123 but richer description
    (raw_dir / "upgraded.csv").write_text(
        "CompanyName,Job Title,Link,Salary,Location,Apply Method,Job Type,Posted Date,Crawled At,Job Description,Page\n"
        '"Acme Corp","Junior Data Analyst","https://ca.indeed.com/viewjob?jk=abc123&xkcb=99","$60,000 a year","Toronto, ON","Apply Now","Full-time","Today","2026-12-13T10:00:00Z","Need SQL and Python.",1\n'
        '"Beta Inc","Senior Data Engineer","https://ca.indeed.com/viewjob?jk=xyz789","$50 an hour","Vancouver, BC","Apply on Company Site","Contract","Posted 2 days ago","2026-12-13T10:05:00Z","AWS and Spark.",1\n',
        encoding="utf-8",
    )

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "paths": {
                    "raw_dir": "data/raw",
                    "processed_dir": "data/processed",
                    "sqlite_db": "data/job_market.db",
                    "log_file": "logs/pipeline.log",
                },
                "salary": SALARY_CFG,
                "skills_keywords": ["SQL", "Python", "AWS", "Spark"],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(etl_mod, "PROJECT_ROOT", tmp_path)
    summary = run_pipeline(cfg_path)

    assert summary["files_processed"] == 2
    assert summary["raw_rows"] == 3
    assert summary["loaded_rows"] == 2

    with sqlite3.connect(db_path) as conn:
        jobs_count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        skills_count = conn.execute("SELECT COUNT(*) FROM job_skills").fetchone()[0]
        runs_count = conn.execute("SELECT COUNT(*) FROM etl_runs WHERE status = 'SUCCESS'").fetchone()[0]
        acme_row = conn.execute(
            "SELECT job_description, crawled_date, days_active FROM jobs WHERE job_key = 'jk_abc123'"
        ).fetchone()

    assert jobs_count == 2
    assert skills_count == 4
    assert runs_count == 1
    assert "SQL and Python" in acme_row[0]
    assert acme_row[1] == "2026-12-13"
    assert acme_row[2] == 0
    assert (processed_dir / "clean_jobs.csv").exists()
    assert log_path.exists()

    # Second incremental run 3 days later with same job_key jk_abc123
    (raw_dir / "later.csv").write_text(
        "CompanyName,Job Title,Link,Salary,Location,Apply Method,Job Type,Posted Date,Crawled At,Job Description,Page\n"
        '"Acme Corp","Junior Data Analyst","https://ca.indeed.com/viewjob?jk=abc123","$60,000 a year","Toronto, ON","Apply Now","Full-time","Today","2026-12-16T10:00:00Z","Need SQL and Python.",1\n',
        encoding="utf-8",
    )
    run_pipeline(cfg_path)
    with sqlite3.connect(db_path) as conn:
        first_seen, last_seen, days_active = conn.execute(
            "SELECT first_seen_at, last_seen_at, days_active FROM jobs WHERE job_key = 'jk_abc123'"
        ).fetchone()
    assert first_seen.startswith("2026-12-13")
    assert last_seen.startswith("2026-12-16")
    assert days_active == 3
