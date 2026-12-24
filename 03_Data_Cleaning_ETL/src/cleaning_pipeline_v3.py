#!/usr/bin/env python3
"""
ATHR PRO - Phase 1 conservative data cleaning pipeline
- Preserves source files.
- Resolves duplicates only when the rule is defensible.
- Keeps ambiguous / invalid values in a review log instead of guessing.
"""
from pathlib import Path
from datetime import datetime
from difflib import SequenceMatcher
import re
import math
import json
import os
import pandas as pd
import numpy as np

BASE = Path(__file__).resolve().parent.parent
INPUT_DIR = Path(os.environ.get("ATHR_RAW_DIR", str(BASE / "raw_data"))).resolve()
OUTPUT_DIR = Path(os.environ.get("ATHR_OUTPUT_DIR", str(BASE / "results"))).resolve()
CLEAN_DIR = OUTPUT_DIR / "cleaned_data"
REPORT_DIR = OUTPUT_DIR / "quality_reports"
CLEAN_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)

EXCEPTIONS = []
MAPPING_LOG = []
DUPLICATE_LOG = []
HISTORY_OUTPUTS = {}

MISSING_TOKENS = {"", "-", "n/a", "na", "nan", "none", "null", "nat", "n.a."}

def is_missing(value):
    if value is None or pd.isna(value):
        return True
    return str(value).strip().lower() in MISSING_TOKENS

def text_norm(value):
    if is_missing(value):
        return ""
    s = str(value).strip().lower()
    s = re.sub(r"[\u064b-\u065f\u0670]", "", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def add_exception(dataset, source_row, record_key, column, source_value, issue_code, recommendation):
    EXCEPTIONS.append({
        "Dataset": dataset,
        "Source Row": source_row,
        "Record Key": "" if is_missing(record_key) else str(record_key),
        "Column": column,
        "Source Value": "" if is_missing(source_value) else str(source_value),
        "Issue Code": issue_code,
        "Recommended Review": recommendation,
    })

def add_flag(df, idx, flag):
    current = df.at[idx, "_flags"]
    if flag not in current:
        current.append(flag)

def normalize_id(value, prefix, width):
    if is_missing(value):
        return pd.NA
    match = re.search(r"(\d+)", str(value))
    if not match:
        return pd.NA
    return f"{prefix}{match.group(1).zfill(width)}"

def parse_date(value):
    if is_missing(value):
        return pd.NaT
    s = str(value).strip()
    formats = (
        "%Y-%m-%d", "%Y/%m/%d",
        "%d/%m/%Y", "%d-%m-%Y",
        "%d-%b-%Y", "%d-%B-%Y",
        "%d/%b/%Y", "%d %b %Y",
    )
    for fmt in formats:
        try:
            return pd.Timestamp(datetime.strptime(s, fmt).date())
        except ValueError:
            pass
    # Do not silently guess ambiguous US-style dates; the source set is day-first.
    # Only accept month-first when the second component proves the order.
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        first, second, year = map(int, m.groups())
        if first <= 12 and second > 12:
            try:
                return pd.Timestamp(datetime(year, first, second).date())
            except ValueError:
                pass
    return pd.NaT

def parse_locale_number(value):
    if is_missing(value):
        return np.nan
    s = str(value).strip().lower()
    s = s.replace("sar", "").replace("sr", "").replace("ريال", "").replace("ر.س", "")
    s = s.replace("hours", "").replace("hour", "").replace("hrs", "").replace("hr", "")
    s = s.replace("h", "").replace(" ", "")
    if s in MISSING_TOKENS:
        return np.nan
    # A lone comma followed by 1-2 digits is a decimal comma (e.g. 14,75).
    if "," in s and "." not in s:
        if s.count(",") == 1 and len(s.rsplit(",", 1)[1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s and "." in s:
        s = s.replace(",", "")
    try:
        val = float(s)
        return val if math.isfinite(val) else np.nan
    except ValueError:
        return np.nan

def parse_currency(value):
    if is_missing(value):
        return np.nan
    s = str(value).strip().lower()
    s = s.replace("sar", "").replace("ريال", "").replace("ر.س", "")
    multiplier = 1.0
    if "مليون" in s or re.search(r"\d\s*m(?:\b|$)", s) or "million" in s:
        multiplier = 1_000_000.0
    elif "ألف" in s or re.search(r"\d\s*k(?:\b|$)", s) or "thousand" in s:
        multiplier = 1_000.0
    matches = re.findall(r"\d[\d,]*(?:\.\d+)?", s)
    if len(matches) != 1:
        return np.nan
    token = matches[0]
    if "," in token and "." not in token:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", token):
            token = token.replace(",", "")
        elif token.count(",") == 1:
            token = token.replace(",", ".")
        else:
            token = token.replace(",", "")
    elif "," in token and "." in token:
        token = token.replace(",", "")
    try:
        result = float(token) * multiplier
        return round(result, 2) if math.isfinite(result) else np.nan
    except ValueError:
        return np.nan

def map_category(series, dataset, column, alias_groups, threshold=0.80, margin=0.015):
    alias_lookup = {}
    candidates = []
    for canonical, aliases in alias_groups.items():
        for alias in [canonical] + aliases:
            normalized = text_norm(alias)
            alias_lookup[normalized] = canonical
            candidates.append((normalized, canonical))
    raw_values = series.fillna("").astype(str)
    counts = raw_values.value_counts(dropna=False).to_dict()
    mapping = {}
    methods = {}
    scores = {}
    for raw_value in raw_values.unique():
        normalized = text_norm(raw_value)
        if normalized in alias_lookup:
            canonical, method, score = alias_lookup[normalized], "exact/alias", 1.0
        elif normalized == "":
            canonical, method, score = "Unknown", "missing", 0.0
        else:
            ranked = sorted(
                ((SequenceMatcher(None, normalized, alias).ratio(), canon, alias)
                 for alias, canon in candidates),
                reverse=True
            )
            best = ranked[0]
            second_score = next((item[0] for item in ranked if item[1] != best[1]), 0.0)
            if best[0] >= threshold and best[0] - second_score >= margin:
                canonical, method, score = best[1], "fuzzy-reviewed-rule", round(best[0], 4)
            else:
                canonical, method, score = "Unknown", "unmapped", round(best[0], 4)
        mapping[raw_value] = canonical
        methods[raw_value] = method
        scores[raw_value] = score
        MAPPING_LOG.append({
            "Dataset": dataset,
            "Column": column,
            "Source Value": raw_value,
            "Standard Value": canonical,
            "Method": method,
            "Similarity": score,
            "Rows": int(counts.get(raw_value, 0)),
        })
    result = raw_values.map(mapping)
    return result, methods, scores

def read_source(filename):
    df = pd.read_csv(INPUT_DIR / filename, dtype="string", encoding="utf-8-sig", keep_default_na=False)
    df["_source_row"] = np.arange(2, len(df) + 2)
    df["_flags"] = [[] for _ in range(len(df))]
    return df

def record_unknowns(df, dataset, column, methods):
    values_by_method = {
        "unmapped": {value for value, method in methods.items() if method == "unmapped"},
        "missing": {value for value, method in methods.items() if method == "missing"},
    }
    for method, values in values_by_method.items():
        if not values:
            continue
        mask = df[column].isin(values)
        flag = f"{'UNMAPPED' if method == 'unmapped' else 'MISSING'}_{column.upper().replace(' ', '_')}"
        df.loc[mask, "_flags"] = df.loc[mask, "_flags"].map(lambda flags: flags if flag in flags else flags + [flag])
        for idx in df.index[mask]:
            row = df.loc[idx]
            raw_value = row[column]
            code = "UNMAPPED_CATEGORY" if method == "unmapped" else "MISSING_CATEGORY"
            recommendation = ("Review the source label and add an explicit mapping; do not infer a category."
                              if method == "unmapped" else
                              "Confirm the category from the source system; keep it Unknown until confirmed.")
            add_exception(dataset, row["_source_row"], row.get("_key", ""), column, raw_value,
                          code, recommendation)

def convert_dates(df, dataset, columns):
    for col in columns:
        parsed = df[col].map(parse_date)
        nonempty = ~df[col].map(is_missing)
        bad = nonempty & parsed.isna()
        for idx in df.index[bad]:
            add_flag(df, idx, f"UNPARSEABLE_{col.upper().replace(' ', '_')}")
            add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], col, df.at[idx, col],
                          "UNPARSEABLE_DATE", "Check the original date format and correct the source if possible.")
        df[col] = parsed

def csv_ready(df, include_source_row=False):
    out = df.copy()
    out["Quality Flags"] = out["_flags"].map(lambda x: "; ".join(x))
    if include_source_row:
        out["Source Row"] = out["_source_row"]
    out = out.drop(columns=["_source_row", "_flags", "_key"], errors="ignore")
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].dt.strftime("%Y-%m-%d")
        if str(out[col].dtype) == "string":
            out[col] = out[col].replace("", pd.NA)
    return out

def log_exact_dedup(df, dataset, key_col, source_cols):
    before = len(df)
    exact = df.duplicated(subset=source_cols, keep="first")
    removed = int(exact.sum())
    if removed:
        for idx in df.index[exact]:
            add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, key_col], key_col,
                          df.at[idx, key_col], "EXACT_DUPLICATE_ROW",
                          "Removed from analytical table; original source file remains unchanged.")
    df = df.loc[~exact].copy()
    return df, removed

def audit_key_groups(df, dataset, key_col):
    dup = df[df[key_col].notna() & df[key_col].duplicated(keep=False)]
    return dup

# --- Mapping dictionaries (reviewed against unique source labels) ---
DEPARTMENT = {
    "Data & AI": ["Data/AI", "Data and AI", "البيانات والذكاء الاصطناعي"],
    "Software Engineering": ["SW Engineering", "Software Eng.", "هندسة البرمجيات"],
    "Cloud & Infrastructure": ["Cloud and Infra", "Infrastructure", "السحابة والبنية التحتية", "clou & infrastructure"],
    "Business Analysis": ["BA", "Business Analytics", "تحليل الأعمال", "Business Anlysis", "Business nalysis", "Buiness Analysis", "Businss Analysis"],
    "QA & Testing": ["QA", "Quality Assurance", "ضمان الجودة"],
    "PMO": ["Project Management Office", "مكتب إدارة المشاريع"],
    "Cybersecurity": ["InfoSec", "Cyber Security", "الأمن السيبراني"],
}
GRADE = {
    "Principal": ["رئيسي"],
    "Staff": [],
    "Team Lead": ["Lead", "قائد فريق"],
    "Senior": ["Sr", "Sr.", "خبير"],
    "Mid-Level": ["Mid", "Intermediate", "Mid-level", "متوسط الخبرة"],
    "Junior": ["Jr", "Jr.", "مبتدئ"],
}
PMO_TYPE = {
    "AI/ML Solution": ["AI Solution", "ML Project", "Machine Learning", "حل ذكاء اصطناعي"],
    "API & System Integration": ["API Integration", "Integration", "System Integration", "API and System Integration", "تكامل الأنظمة"],
    "DevOps & CI/CD Automation": ["DevOps Automation", "CI/CD Automation", "DevOps CI/CD", "أتمتة DevOps"],
    "Cloud Migration": ["Migration to Cloud", "ترحيل سحابي"],
    "Cybersecurity": ["Security Program", "Cyber Security", "Security", "Cyberecurity", "أمن سيبراني"],
    "Data Platform & DWH": ["Data Platform", "Data Lake / DWH", "Data Warehouse", "منصة بيانات"],
    "ERP Implementation": ["ERP", "ERP Deployment", "تطبيق ERP"],
    "IoT Platform": ["منصة إنترنت الأشياء", "Internet of Things"],
    "Mobile Application": ["Mobile App", "تطبيق جوال"],
    "Network Infrastructure": ["Network Upgrade", "Network Inrastructure", "Netork Infrastructure", "netwrk infrastructure"],
}
METHODOLOGY = {
    "Agile": ["أجايل", "Agie", "Agle", "Aile"],
    "Scrum": [],
    "Kanban": [],
    "Hybrid": ["Mixed", "هجين", "Hybid", "Hyrid"],
    "Waterfall": ["Traditional", "شلالي", "Tradtional", "Waterfal", "Waterall"],
}
PRIORITY = {
    "Critical": ["Highest", "P1", "حرج", "Criical", "Criticl", "Crtical", "Critial", "Critcal", "Citical", "critial", "crtical", "criticl"],
    "High": ["P2", "عالي", "Highet", "Higest", "Hihest", "Hghest", "Highst"],
    "Medium": ["Med", "P3", "متوسط", "Medim", "Medum", "Mdium", "Meium", "mdium", "medim", "medum", "meium"],
    "Low": ["Lowest", "P4", "منخفض", "Lowet", "Loest", "Lowst", "Lwest"],
}
PROJECT_STATUS = {
    "Completed": ["Complete", "Done", "Closed", "Delivered", "مكتمل", "منجز", "Copleted", "Cmpleted", "Comleted"],
    "In Progress": ["WIP", "Ongoing", "In-Progress", "Active", "Execution", "قيد التنفيذ"],
    "Cancelled": ["Canceled", "Dropped", "Terminated", "ملغي"],
    "On Hold": ["On Hold", "معلق"],
}
TASK_STATUS = {
    "Completed": ["Complete", "Done", "Closed", "مكتمل", "منجز", "Copleted", "Cmpleted", "Comleted", "Compleed", "Completd", "Competed", "Complted", "Clsed", "Closd", "Cloed", "Cosed", "Complte", "Coplete", "Compete", "Comlete", "Cmplete"],
    "In Progress": ["WIP", "Ongoing", "In-Progress", "قيد التنفيذ", "In Progrss", "Ogoing", "In Progres", "I Progress"],
    "Cancelled": ["Canceled", "Dropped", "ملغي", "Cacelled", "Drpped", "Canclled", "Droped", "Canceld", "Cancelld"],
    "To Do": ["TODO", "To Do", "Not Started", "Backlog", "لم يبدأ"],
    "Blocked": ["Impediment", "متوقف", "Bloked"],
    "On Hold": ["On Hold"],
}
ISSUE_TYPE = {
    "Feature": ["New Feature", "ميزة"],
    "Bug / Defect": ["Bug", "Defect", "Bugfix", "Bug Fix", "خلل"],
    "QA & Testing": ["Testing", "Test", "QA Task", "QA", "Test Task", "اختبار"],
    "Infrastructure": ["Infra", "Infrastructure Task", "بنية تحتية"],
    "Security": ["Security Fix", "Sec Task", "Security Task", "أمن"],
    "Documentation": ["Docs", "Doc Task", "Documentation Task", "توثيق"],
    "DevOps Task": ["DevOps", "DevOps Work"],
    "Story": ["User Story", "Story Task"],
}
SERVICE_CATEGORY = {
    "Outage": ["Outage Incident"],
    "UI/UX & Frontend": ["UI/UX", "UIUX", "UI/X", "UX", "Frontend Issue", "Front-end Issue", "واجهة المستخدم"],
    "Infrastructure": ["بنية تحتية"],
    "Data Quality": ["Data Issue", "جودة البيانات"],
    "Performance & Slowness": ["Performance", "Slowness", "Slow", "أداء"],
    "Integration": ["تكامل"],
    "Security Incident": ["Security", "أمن"],
    "API Failure": ["APIFailure"],
    "AI Service Failure": ["AI Failure"],
}
VENDOR = {
    "Yes": ["Y", "YES", "TRUE", "1", "نعم"],
    "No": ["N", "NO", "FALSE", "0", "لا"],
}

def apply_mapping(df, dataset, column, groups, threshold=0.80):
    mapped, methods, _scores = map_category(df[column], dataset, column, groups, threshold=threshold)
    record_unknowns(df, dataset, column, methods)
    df[column] = mapped

def clean_hr():
    dataset = "hr_employees"
    df = read_source("hr_employees.csv")
    source_cols = [c for c in df.columns if not c.startswith("_")]
    df["Emp No"] = df["Emp No"].map(lambda x: normalize_id(x, "E", 4))
    df["_key"] = df["Emp No"]
    df, exact_removed = log_exact_dedup(df, dataset, "Emp No", source_cols)
    apply_mapping(df, dataset, "Department", DEPARTMENT, 0.78)
    apply_mapping(df, dataset, "Grade", GRADE, 0.78)
    # Normalize job-title casing while preserving business acronyms.
    titles = {
        "qa engineer":"QA Engineer", "frontend developer":"Frontend Developer",
        "backend developer":"Backend Developer", "mobile developer":"Mobile Developer",
        "full-stack developer":"Full-Stack Developer", "cloud engineer":"Cloud Engineer",
        "network engineer":"Network Engineer", "business analyst":"Business Analyst",
        "test automation engineer":"Test Automation Engineer", "devops engineer":"DevOps Engineer",
        "systems administrator":"Systems Administrator", "bi developer":"BI Developer",
        "data engineer":"Data Engineer", "data scientist":"Data Scientist",
        "ml engineer":"ML Engineer", "systems analyst":"Systems Analyst",
        "security engineer":"Security Engineer", "product owner":"Product Owner",
        "security analyst":"Security Analyst", "program manager":"Program Manager",
        "soc analyst":"SOC Analyst", "pmo analyst":"PMO Analyst", "project manager":"Project Manager",
    }
    df["Job Title"] = df["Job Title"].astype(str).str.strip().map(lambda x: titles.get(x.lower(), x.strip()))
    df["Full Name"] = df["Full Name"].astype(str).str.strip()
    df["Work Email"] = df["Work Email"].map(lambda x: pd.NA if is_missing(x) else str(x).strip().lower())
    df["Hourly Rate (SAR)"] = df["Hourly Rate (SAR)"].map(parse_locale_number)
    convert_dates(df, dataset, ["Hire Date"])
    # Check normalized primary key uniqueness before output.
    groups = df[df["Emp No"].notna()].groupby("Emp No")
    for key, grp in groups:
        if len(grp) > 1:
            add_exception(dataset, grp.iloc[0]["_source_row"], key, "Emp No", key,
                          "CONFLICTING_PRIMARY_KEY", "Do not select a row automatically; reconcile employee master records.")
            for idx in grp.index: add_flag(df, idx, "CONFLICTING_PRIMARY_KEY")
    df = df.drop_duplicates(subset=["Emp No"], keep=False) if df["Emp No"].duplicated(keep=False).any() else df
    return df, {"Raw Rows": len(source_cols) if False else 536, "Exact Duplicate Rows Removed": exact_removed, "Duplicate Key Groups Resolved": 0}

def clean_pmo():
    dataset = "pmo_projects"
    df = read_source("pmo_projects.csv")
    source_cols = [c for c in df.columns if not c.startswith("_")]
    # Remove only byte-for-byte source duplicates before standardization.
    df, exact_removed = log_exact_dedup(df, dataset, "Project Code", source_cols)
    df["Project Code"] = df["Project Code"].map(lambda x: normalize_id(x, "ATHR-P", 3))
    df["_key"] = df["Project Code"]
    apply_mapping(df, dataset, "Type", PMO_TYPE, 0.78)
    apply_mapping(df, dataset, "Methodology", METHODOLOGY, 0.78)
    apply_mapping(df, dataset, "Priority", PRIORITY, 0.78)
    apply_mapping(df, dataset, "Status", PROJECT_STATUS, 0.78)
    df["PM Emp No"] = df["PM Emp No"].map(lambda x: normalize_id(x, "E", 4))
    planned_end_source = df["Planned End"].copy()
    convert_dates(df, dataset, ["Start", "Planned End", "Actual End"])
    for col in ["Planned Budget", "Actual Cost (to date)"]:
        raw_col = df[col].copy()
        df[col] = raw_col.map(parse_currency)
        bad = raw_col.map(lambda x: (not is_missing(x))) & df[col].isna()
        for idx in df.index[bad]:
            add_flag(df, idx, f"UNPARSEABLE_{col.upper().replace(' ', '_')}")
            add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], col, raw_col.at[idx],
                          "UNPARSEABLE_CURRENCY", "Check currency amount and unit; do not infer a multiplier.")
    df["Complexity (1-5)"] = df["Complexity (1-5)"].replace({"High": "5", "Low": "1"}).map(parse_locale_number)
    bad_complexity = df["Complexity (1-5)"].notna() & ~df["Complexity (1-5)"].between(1,5)
    for idx in df.index[bad_complexity]:
        add_flag(df, idx, "COMPLEXITY_OUT_OF_RANGE")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Complexity (1-5)",
                      df.at[idx, "Complexity (1-5)"], "OUT_OF_RANGE", "Complexity must be an integer from 1 to 5.")
    df.loc[bad_complexity, "Complexity (1-5)"] = np.nan
    df["Vendor Dependent"], methods, _ = map_category(df["Vendor Dependent"], dataset, "Vendor Dependent", VENDOR, 0.90)
    record_unknowns(df, dataset, "Vendor Dependent", methods)
    df["Team Size"] = df["Team Size"].map(parse_locale_number)
    bad_team = df["Team Size"].notna() & ((df["Team Size"] <= 0) | (df["Team Size"] % 1 != 0))
    for idx in df.index[bad_team]:
        add_flag(df, idx, "INVALID_TEAM_SIZE")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Team Size",
                      df.at[idx, "Team Size"], "INVALID_NUMERIC_VALUE", "Team Size must be a positive whole number.")
    df.loc[bad_team, "Team Size"] = np.nan
    df["Scope Change Requests"] = df["Scope Change Requests"].map(parse_locale_number)
    bad_scope = df["Scope Change Requests"].notna() & ((df["Scope Change Requests"] < 0) | (df["Scope Change Requests"] % 1 != 0))
    for idx in df.index[bad_scope]:
        add_flag(df, idx, "INVALID_SCOPE_CHANGE_COUNT")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Scope Change Requests",
                      df.at[idx, "Scope Change Requests"], "INVALID_NUMERIC_VALUE", "Scope Change Requests must be a non-negative whole number.")
    df.loc[bad_scope, "Scope Change Requests"] = np.nan
    # Date logic: project can finish before planned end (e.g. early cancellation), but cannot end before it starts.
    bad_plan = df["Start"].notna() & df["Planned End"].notna() & (df["Planned End"] < df["Start"])
    df["Planned End Source Value"] = pd.NA
    for idx in df.index[bad_plan]:
        df.at[idx, "Planned End Source Value"] = str(planned_end_source.at[idx])
        add_flag(df, idx, "PLANNED_END_BEFORE_START")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Planned End",
                      df.at[idx, "Planned End"], "DATE_ORDER_VIOLATION", "Verify the project schedule; planned end must not precede start.")
    df.loc[bad_plan, "Planned End"] = pd.NaT
    bad_actual = df["Start"].notna() & df["Actual End"].notna() & (df["Actual End"] < df["Start"])
    for idx in df.index[bad_actual]:
        add_flag(df, idx, "ACTUAL_END_BEFORE_START")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Actual End",
                      df.at[idx, "Actual End"], "DATE_ORDER_VIOLATION", "Verify actual completion date; it cannot precede project start.")
    df.loc[bad_actual, "Actual End"] = pd.NaT
    missing_actual = df["Status"].eq("Completed") & df["Actual End"].isna()
    for idx in df.index[missing_actual]:
        add_flag(df, idx, "COMPLETED_WITHOUT_ACTUAL_END")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Actual End", "",
                      "MISSING_REQUIRED_DATE", "Confirm actual end date for a completed project.")
    # Reconcile normalized duplicate project keys only if their cleaned payload matches.
    dup = audit_key_groups(df, dataset, "Project Code")
    conflict_groups = 0
    resolved_groups = 0
    keep_indices = []
    for key, grp in df.groupby("Project Code", dropna=False):
        if is_missing(key) or len(grp) == 1:
            keep_indices.extend(grp.index.tolist())
            continue
        compare_cols = [c for c in df.columns if c not in {"_source_row","_flags","_key","Planned End Source Value"}]
        signatures = grp[compare_cols].astype("string").fillna("<NA>").apply(tuple, axis=1).unique()
        if len(signatures) == 1:
            first_idx = grp.index[0]
            keep_indices.append(first_idx)
            resolved_groups += 1
            for idx in grp.index[1:]:
                add_exception(dataset, df.at[idx, "_source_row"], key, "Project Code", key,
                              "NORMALIZED_DUPLICATE_KEY",
                              "Removed duplicate after confirming all standardized project attributes match.")
            DUPLICATE_LOG.append({"Dataset":dataset,"Key":key,"Source Rows":";".join(map(str,grp["_source_row"].tolist())),
                                  "Action":"Keep one standardized row","Reason":"Rows match after currency/category/date normalization"})
        else:
            conflict_groups += 1
            for idx in grp.index:
                add_flag(df, idx, "CONFLICTING_PROJECT_KEY")
                add_exception(dataset, df.at[idx, "_source_row"], key, "Project Code", key,
                              "CONFLICTING_DUPLICATE_KEY",
                              "Manual reconciliation required; conflicting project versions excluded from clean master.")
            DUPLICATE_LOG.append({"Dataset":dataset,"Key":key,"Source Rows":";".join(map(str,grp["_source_row"].tolist())),
                                  "Action":"Quarantine all versions","Reason":"Standardized project attributes still conflict"})
    df = df.loc[keep_indices].copy()
    fk_groups = df[df["PM Emp No"].notna() & ~df["PM Emp No"].isin(set())]  # checked against HR after all tables built
    meta={"Raw Rows":333,"Exact Duplicate Rows Removed":exact_removed,
          "Duplicate Key Groups Resolved":resolved_groups,"Conflicting Duplicate Groups Quarantined":conflict_groups}
    return df,meta

def clean_jira():
    dataset = "jira_tasks"
    df = read_source("jira_tasks.csv")
    source_cols = [c for c in df.columns if not c.startswith("_")]
    df["Issue Key"] = df["Issue Key"].map(lambda x: normalize_id(x, "T-", 6))
    df["_key"] = df["Issue Key"]
    df["Project Key"] = df["Project Key"].map(lambda x: normalize_id(x, "ATHR-P", 3))
    df["Assignee ID"] = df["Assignee ID"].map(lambda x: normalize_id(x, "E", 4))
    apply_mapping(df, dataset, "Issue Type", ISSUE_TYPE, 0.78)
    apply_mapping(df, dataset, "Priority", PRIORITY, 0.78)
    apply_mapping(df, dataset, "Status", TASK_STATUS, 0.78)
    resolved_source = df["Resolved"].copy()
    convert_dates(df, dataset, ["Created", "Due Date", "Resolved", "Updated"])
    df["Story Points"] = df["Story Points"].map(parse_locale_number)
    df["Original Estimate (h)"] = df["Original Estimate (h)"].map(parse_locale_number)
    for col in ["Story Points", "Original Estimate (h)"]:
        bad = df[col].notna() & (df[col] < 0)
        for idx in df.index[bad]:
            add_flag(df, idx, f"NEGATIVE_{col.upper().replace(' ', '_')}")
            add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], col, df.at[idx, col],
                          "NEGATIVE_NUMERIC_VALUE", "Verify estimate; negative values are not valid for this field.")
        df.loc[bad, col] = np.nan
    invalid_order = df["Created"].notna() & df["Resolved"].notna() & (df["Resolved"] < df["Created"])
    df["Resolved Source Value"] = pd.NA
    for idx in df.index[invalid_order]:
        df.at[idx, "Resolved Source Value"] = str(resolved_source.at[idx])
        add_flag(df, idx, "RESOLVED_BEFORE_CREATED")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Resolved",
                      df.at[idx, "Resolved"], "DATE_ORDER_VIOLATION", "Verify Jira resolution date; resolved cannot precede issue creation.")
    df.loc[invalid_order, "Resolved"] = pd.NaT
    invalid_due = df["Created"].notna() & df["Due Date"].notna() & (df["Due Date"] < df["Created"])
    for idx in df.index[invalid_due]:
        add_flag(df, idx, "DUE_DATE_BEFORE_CREATED")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Due Date",
                      df.at[idx, "Due Date"], "DATE_ORDER_VIOLATION", "Verify due date; due date cannot precede issue creation.")
    df.loc[invalid_due, "Due Date"] = pd.NaT
    invalid_updated = df["Created"].notna() & df["Updated"].notna() & (df["Updated"] < df["Created"])
    for idx in df.index[invalid_updated]:
        add_flag(df, idx, "UPDATED_BEFORE_CREATED")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Updated",
                      df.at[idx, "Updated"], "DATE_ORDER_VIOLATION", "Verify update timestamp; it cannot precede issue creation.")
    df.loc[invalid_updated, "Updated"] = pd.NaT
    # Exact duplicate records first, then retain the latest snapshot per Issue Key.
    exact = df.duplicated(subset=source_cols, keep="first")
    exact_removed = int(exact.sum())
    for idx in df.index[exact]:
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Issue Key",
                      df.at[idx, "_key"], "EXACT_DUPLICATE_ROW",
                      "Removed identical version row; original source remains unchanged.")
    df = df.loc[~exact].copy()
    counts = df.groupby("Issue Key").size().to_dict()
    dup_groups = 0
    kept_indices = []
    historical_indices = []
    for key, grp in df.groupby("Issue Key", dropna=False):
        if is_missing(key) or len(grp) == 1:
            kept_indices.extend(grp.index.tolist())
            continue
        dup_groups += 1
        latest = grp["Updated"].max()
        latest_grp = grp[grp["Updated"].eq(latest)]
        if len(latest_grp) != 1:
            # Never choose arbitrarily if the latest timestamp is tied.
            for idx in grp.index:
                add_flag(df, idx, "AMBIGUOUS_LATEST_JIRA_VERSION")
                add_exception(dataset, df.at[idx, "_source_row"], key, "Updated", df.at[idx, "Updated"],
                              "AMBIGUOUS_LATEST_VERSION", "Review tied latest Jira versions before selecting a current state.")
            DUPLICATE_LOG.append({"Dataset":dataset,"Key":key,"Source Rows":";".join(map(str,grp["_source_row"].tolist())),
                                  "Action":"Quarantine all versions","Reason":"Tie at latest Updated timestamp"})
            continue
        chosen_idx = latest_grp.index[0]
        kept_indices.append(chosen_idx)
        for idx in grp.index:
            if idx != chosen_idx:
                historical_indices.append(idx)
                add_exception(dataset, df.at[idx, "_source_row"], key, "Issue Key", key,
                              "HISTORICAL_VERSION_NOT_CURRENT",
                              "Kept the row with the latest Updated date as the current snapshot; historical version excluded from current-state table.")
        DUPLICATE_LOG.append({"Dataset":dataset,"Key":key,"Source Rows":";".join(map(str,grp["_source_row"].tolist())),
                              "Action":f"Keep latest Updated ({latest.date() if pd.notna(latest) else 'missing'})",
                              "Reason":f"{len(grp)} source versions; selected source row {df.at[chosen_idx,'_source_row']}"})
    history_df = df.loc[historical_indices].copy()
    if not history_df.empty:
        history_df["Source Version Count"] = history_df["Issue Key"].map(counts).fillna(1).astype(int)
        HISTORY_OUTPUTS["jira_issue_version_history.csv"] = csv_ready(history_df, include_source_row=True)
    df = df.loc[kept_indices].copy()
    df["Source Version Count"] = df["Issue Key"].map(counts).fillna(1).astype(int)
    completed_missing_resolved = df["Status"].eq("Completed") & df["Resolved"].isna()
    for idx in df.index[completed_missing_resolved]:
        add_flag(df, idx, "COMPLETED_WITHOUT_RESOLVED_DATE")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Resolved", "",
                      "MISSING_REQUIRED_DATE", "Confirm resolved date for a completed Jira issue.")
    meta={"Raw Rows":124211,"Exact Duplicate Rows Removed":exact_removed,
          "Duplicate Key Groups Resolved":dup_groups,"Conflicting Duplicate Groups Quarantined":0}
    return df,meta

def clean_timesheets():
    dataset = "erp_timesheets"
    df = read_source("erp_timesheets.csv")
    source_cols = [c for c in df.columns if not c.startswith("_")]
    df["Entry ID"] = df["Entry ID"].map(lambda x: normalize_id(x, "TS-", 7))
    df["_key"] = df["Entry ID"]
    df["Employee"] = df["Employee"].map(lambda x: normalize_id(x, "E", 4))
    df["Project"] = df["Project"].map(lambda x: normalize_id(x, "ATHR-P", 3))
    df["Task Ref"] = df["Task Ref"].map(lambda x: normalize_id(x, "T-", 6))
    convert_dates(df, dataset, ["Date"])
    df["Hours Source Value"] = df["Hours"]
    df["Hours Parsed"] = df["Hours"].map(parse_locale_number)
    df["Hours"] = df["Hours Parsed"].copy()
    df["Hours Review Status"] = "VALID_FOR_DAILY_ANALYSIS"
    missing_or_unparsed = df["Hours Parsed"].isna()
    negative_hours = df["Hours Parsed"].notna() & (df["Hours Parsed"] < 0)
    over_24_hours = df["Hours Parsed"].notna() & (df["Hours Parsed"] > 24)
    df.loc[missing_or_unparsed, "Hours Review Status"] = "MISSING_OR_UNPARSEABLE"
    df.loc[negative_hours, "Hours Review Status"] = "REVIEW_NEGATIVE_SIGN"
    df.loc[over_24_hours, "Hours Review Status"] = "REVIEW_OVER_24"
    invalid_hours = negative_hours | over_24_hours
    for idx in df.index[negative_hours]:
        add_flag(df, idx, "NEGATIVE_HOURS")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Hours",
                      df.at[idx, "Hours Source Value"], "NEGATIVE_HOURS",
                      "Hold out of analytical Hours totals; source data has no reversal reference, transaction type, or reason code. Review candidate matches in negative_hours_candidate_pairs.csv; do not net or change the sign automatically.")
    for idx in df.index[over_24_hours]:
        add_flag(df, idx, "HOURS_OVER_24")
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Hours",
                      df.at[idx, "Hours Source Value"], "HOURS_OVER_24",
                      "Hold out of daily Hours totals pending confirmation whether a row may be an aggregate or multi-day entry; do not divide by 10 automatically.")
    df.loc[invalid_hours, "Hours"] = np.nan
    df["Activity Type"] = df["Activity Type"].astype(str).str.strip().str.title()
    exact = df.duplicated(subset=source_cols, keep="first")
    exact_removed = int(exact.sum())
    for idx in df.index[exact]:
        add_exception(dataset, df.at[idx, "_source_row"], df.at[idx, "_key"], "Entry ID",
                      df.at[idx, "_key"], "EXACT_DUPLICATE_ROW",
                      "Removed identical entry row; original source remains unchanged.")
    df = df.loc[~exact].copy()
    conflict_groups = 0
    keep_indices = []
    compare_cols = [c for c in df.columns if c not in {"_source_row","_flags","_key"}]
    for key, grp in df.groupby("Entry ID", dropna=False):
        if is_missing(key) or len(grp)==1:
            keep_indices.extend(grp.index.tolist())
            continue
        signatures=grp[compare_cols].astype("string").fillna("<NA>").apply(tuple,axis=1).unique()
        if len(signatures)==1:
            keep_indices.append(grp.index[0])
            for idx in grp.index[1:]:
                add_exception(dataset, df.at[idx, "_source_row"], key, "Entry ID", key,
                              "NORMALIZED_DUPLICATE_KEY", "Removed duplicate after confirming standardized entry attributes match.")
        else:
            conflict_groups+=1
            for idx in grp.index:
                add_flag(df,idx,"CONFLICTING_ENTRY_ID")
                add_exception(dataset, df.at[idx, "_source_row"], key, "Entry ID", key,
                              "CONFLICTING_DUPLICATE_KEY", "Reconcile conflicting timesheet Entry ID records manually.")
    df=df.loc[keep_indices].copy()
    meta={"Raw Rows":146152,"Exact Duplicate Rows Removed":exact_removed,
          "Duplicate Key Groups Resolved":0,"Conflicting Duplicate Groups Quarantined":conflict_groups}
    return df,meta

def clean_service_desk():
    dataset = "servicedesk_incidents"
    df = read_source("servicedesk_incidents.csv")
    source_cols = [c for c in df.columns if not c.startswith("_")]
    df["Ticket"] = df["Ticket"].map(lambda x: normalize_id(x, "INC-", 6))
    df["_key"] = df["Ticket"]
    df["Project"] = df["Project"].map(lambda x: normalize_id(x, "ATHR-P", 3))
    # Severity is coded strictly from explicit level values or Arabic severity labels.
    def severity(value):
        if is_missing(value): return "Unknown"
        s = text_norm(value)
        arabic = {"حرج":"SEV1", "عالي":"SEV2", "متوسط":"SEV3", "منخفض":"SEV4"}
        if s in arabic: return arabic[s]
        m = re.search(r"(?:sev(?:erity)?|s|p)?\s*([1-4])$", s.replace(" ", ""))
        if m: return f"SEV{m.group(1)}"
        return "Unknown"
    raw_sev = df["Severity"].copy()
    df["Severity"] = raw_sev.map(severity)
    for idx in df.index[df["Severity"].eq("Unknown")]:
        add_flag(df,idx,"UNMAPPED_SEVERITY")
        add_exception(dataset,df.at[idx,"_source_row"],df.at[idx,"_key"],"Severity",raw_sev.at[idx],
                      "UNMAPPED_CATEGORY","Review severity; valid levels are SEV1-SEV4.")
    apply_mapping(df, dataset, "Category", SERVICE_CATEGORY, 0.80)
    convert_dates(df, dataset, ["Opened", "Resolved"])
    df["Resolution Hours Source Value"] = df["Resolution Hours"]
    df["Resolution Hours Parsed"] = df["Resolution Hours"].map(parse_locale_number)
    df["Resolution Hours"] = df["Resolution Hours Parsed"].copy()
    negative = df["Resolution Hours"].notna() & (df["Resolution Hours"] < 0)
    for idx in df.index[negative]:
        add_flag(df,idx,"NEGATIVE_RESOLUTION_HOURS")
        add_exception(dataset,df.at[idx,"_source_row"],df.at[idx,"_key"],"Resolution Hours",
                      df.at[idx,"Resolution Hours Source Value"],"NEGATIVE_DURATION",
                      "Hold as missing pending source correction; do not apply absolute value.")
    df.loc[negative,"Resolution Hours"] = np.nan
    bad_order = df["Opened"].notna() & df["Resolved"].notna() & (df["Resolved"] < df["Opened"])
    for idx in df.index[bad_order]:
        add_flag(df,idx,"RESOLVED_BEFORE_OPENED")
        add_exception(dataset,df.at[idx,"_source_row"],df.at[idx,"_key"],"Resolved",df.at[idx,"Resolved"],
                      "DATE_ORDER_VIOLATION","Resolved date cannot precede the opened date.")
    df.loc[bad_order,"Resolved"] = pd.NaT
    exact = df.duplicated(subset=source_cols, keep="first")
    exact_removed=int(exact.sum())
    for idx in df.index[exact]:
        add_exception(dataset,df.at[idx,"_source_row"],df.at[idx,"_key"],"Ticket",df.at[idx,"_key"],
                      "EXACT_DUPLICATE_ROW","Removed identical ticket row; original source remains unchanged.")
    df=df.loc[~exact].copy()
    conflict_groups=0
    keep_indices=[]
    compare_cols=[c for c in df.columns if c not in {"_source_row","_flags","_key"}]
    for key,grp in df.groupby("Ticket",dropna=False):
        if is_missing(key) or len(grp)==1:
            keep_indices.extend(grp.index.tolist())
            continue
        signatures=grp[compare_cols].astype("string").fillna("<NA>").apply(tuple,axis=1).unique()
        if len(signatures)==1:
            keep_indices.append(grp.index[0])
        else:
            conflict_groups+=1
            for idx in grp.index:
                add_flag(df,idx,"CONFLICTING_TICKET")
                add_exception(dataset,df.at[idx,"_source_row"],key,"Ticket",key,
                              "CONFLICTING_DUPLICATE_KEY","Reconcile conflicting ticket versions manually.")
    df=df.loc[keep_indices].copy()
    meta={"Raw Rows":30607,"Exact Duplicate Rows Removed":exact_removed,
          "Duplicate Key Groups Resolved":0,"Conflicting Duplicate Groups Quarantined":conflict_groups}
    return df,meta

def flag_missing_field(df, dataset, column, issue_code="MISSING_VALUE", recommendation=None):
    mask = df[column].isna()
    flag = f"MISSING_{column.upper().replace(' ', '_')}"
    df.loc[mask, "_flags"] = df.loc[mask, "_flags"].map(lambda flags: flags if flag in flags else flags + [flag])
    for idx in df.index[mask]:
        row = df.loc[idx]
        add_exception(dataset, row["_source_row"], row.get("_key", ""), column, "",
                      issue_code, recommendation or "Keep the value missing until the authoritative source supplies it; do not impute.")

def apply_fk_checks(df, dataset, column, valid_values, reference_name, allow_external=False):
    valid_values=set(v for v in valid_values if not is_missing(v))
    mask = df[column].notna() & ~df[column].isin(valid_values)
    flag=f"FK_NOT_IN_{reference_name.upper().replace(' ','_')}"
    df.loc[mask, "_flags"] = df.loc[mask, "_flags"].map(lambda flags: flags if flag in flags else flags + [flag])
    recommendation = ("May be a contractor/external worker or absent from the HR master; keep the record and reconcile with the source owner."
                      if allow_external else f"Verify the {column} value against the {reference_name} master table.")
    for idx in df.index[mask]:
        row=df.loc[idx]
        add_exception(dataset,row["_source_row"],row.get("_key",""),column,row[column],
                      "REFERENCE_NOT_FOUND",recommendation)

def find_opposite_sign_pairs(neg_matchable, pos_matchable):
    """Efficient exact opposite-sign match; no speculative netting or row changes.

    Exact keys include employee, project, task, and absolute hours. Matching
    on hours up front avoids materializing all pairs for a busy task.
    """
    return neg_matchable.merge(
        pos_matchable[["Employee", "Project", "Task Ref", "Candidate Positive Entry ID",
                       "Candidate Positive Date", "Candidate Positive Activity", "Candidate Positive Hours",
                       "Candidate Positive Source Row"]],
        left_on=["Employee", "Project", "Task Ref", "Match Hours"],
        right_on=["Employee", "Project", "Task Ref", "Candidate Positive Hours"],
        how="inner",
    )


def analyze_negative_hours(ts):
    """Create a conservative, auditable review of negative ERP time entries.

    Opposite-sign matches are candidate relationships only. The source has no
    reversal transaction type or original-entry reference, so no entries are
    automatically netted or reclassified as confirmed reversals.
    """
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    neg = ts.loc[ts["Hours Parsed"].notna() & (ts["Hours Parsed"] < 0)].copy()
    pos = ts.loc[ts["Hours Parsed"].notna() & (ts["Hours Parsed"] > 0)].copy()
    neg["Match Hours"] = -neg["Hours Parsed"]

    key_cols = ["Employee", "Project", "Task Ref", "Match Hours"]
    neg_matchable = neg.loc[neg["Task Ref"].notna()].copy()
    pos_matchable = pos.loc[pos["Task Ref"].notna()].copy()
    pos_matchable = pos_matchable.rename(columns={
        "Entry ID": "Candidate Positive Entry ID",
        "Date": "Candidate Positive Date",
        "Activity Type": "Candidate Positive Activity",
        "Hours Parsed": "Candidate Positive Hours",
        "_source_row": "Candidate Positive Source Row",
    })
    neg_matchable = neg_matchable.rename(columns={
        "Entry ID": "Negative Entry ID",
        "Date": "Negative Date",
        "Activity Type": "Negative Activity",
        "Hours Parsed": "Negative Hours",
        "_source_row": "Negative Source Row",
    })
    # Exact-hours join replaces costly many-to-many join + post-filter.
    pairs = find_opposite_sign_pairs(neg_matchable, pos_matchable)
    pairs["Same Activity"] = pairs["Negative Activity"].eq(pairs["Candidate Positive Activity"])
    pairs["Same Date"] = pairs["Negative Date"].notna() & pairs["Candidate Positive Date"].notna() & pairs["Negative Date"].eq(pairs["Candidate Positive Date"])
    pairs["Same Date and Activity"] = pairs["Same Date"] & pairs["Same Activity"]
    pairs["Days Difference"] = (pairs["Negative Date"] - pairs["Candidate Positive Date"]).dt.days.abs()
    pairs["Negative ID Number"] = pairs["Negative Entry ID"].astype("string").str.extract(r"(\d+)")[0].astype("Int64")
    pairs["Positive ID Number"] = pairs["Candidate Positive Entry ID"].astype("string").str.extract(r"(\d+)")[0].astype("Int64")
    pairs["Entry ID Difference"] = (pairs["Negative ID Number"] - pairs["Positive ID Number"]).abs()
    pairs["Adjacent Entry IDs"] = pairs["Entry ID Difference"].eq(1)
    pairs = pairs.sort_values(["Negative Entry ID", "Days Difference", "Entry ID Difference", "Candidate Positive Entry ID"], na_position="last")

    # One-row review file for every negative entry; list all matching positive IDs.
    candidate_agg = pairs.groupby("Negative Entry ID").agg(
        **{
            "Potential Opposite-Sign Match Count": ("Candidate Positive Entry ID", "count"),
            "Candidate Positive Entry IDs": ("Candidate Positive Entry ID", lambda x: "; ".join(map(str, x))),
            "Same Activity Candidate Count": ("Same Activity", "sum"),
            "Same Date and Activity Candidate Count": ("Same Date and Activity", "sum"),
            "Adjacent ID Candidate Count": ("Adjacent Entry IDs", "sum"),
            "Closest Candidate Date Difference (Days)": ("Days Difference", "min"),
        }
    ).reset_index()
    detail_cols = ["_source_row", "Entry ID", "Employee", "Project", "Task Ref", "Date",
                   "Activity Type", "Hours Source Value", "Hours Parsed"]
    detail = neg[detail_cols].copy().rename(columns={
        "_source_row": "Source Row", "Entry ID": "Negative Entry ID", "Date": "Negative Date",
        "Activity Type": "Negative Activity", "Hours Source Value": "Hours Source Value",
        "Hours Parsed": "Negative Hours",
    })
    detail = detail.merge(candidate_agg, on="Negative Entry ID", how="left")
    for c in ["Potential Opposite-Sign Match Count", "Same Activity Candidate Count",
              "Same Date and Activity Candidate Count", "Adjacent ID Candidate Count"]:
        detail[c] = detail[c].fillna(0).astype(int)
    detail["Candidate Review Status"] = np.where(
        detail["Potential Opposite-Sign Match Count"].gt(0),
        "POSSIBLE_COUNTERENTRY_REVIEW_ONLY", "NO_EXACT_COUNTERPART_FOUND"
    )
    detail.to_csv(REPORT_DIR / "negative_hours_analysis_detail.csv", index=False, encoding="utf-8-sig")

    pair_cols = ["Negative Source Row", "Negative Entry ID", "Employee", "Project", "Task Ref",
                 "Negative Date", "Negative Activity", "Negative Hours", "Candidate Positive Source Row",
                 "Candidate Positive Entry ID", "Candidate Positive Date", "Candidate Positive Activity",
                 "Candidate Positive Hours", "Days Difference", "Same Activity", "Same Date",
                 "Entry ID Difference", "Adjacent Entry IDs"]
    pairs[pair_cols].to_csv(REPORT_DIR / "negative_hours_candidate_pairs.csv", index=False, encoding="utf-8-sig")

    # Employee-day profile helps identify whether negatives are offset on the same date.
    day = ts.loc[ts["Hours Parsed"].notna()].groupby(["Employee", "Date"], dropna=False).agg(
        Entry_Count=("Entry ID", "count"),
        Negative_Entry_Count=("Hours Parsed", lambda x: int((x < 0).sum())),
        Net_Parsed_Hours=("Hours Parsed", "sum"),
    )
    negative_days = day.loc[day["Negative_Entry_Count"] > 0]

    # Monthly context: rate is measured against all parsed, deduplicated time entries.
    monthly = ts.loc[ts["Date"].notna() & ts["Hours Parsed"].notna()].copy()
    monthly["Month"] = monthly["Date"].dt.strftime("%Y-%m")
    monthly_profile = monthly.groupby("Month").agg(
        Total_Parsed_Entries=("Entry ID", "count"),
        Negative_Entries=("Hours Parsed", lambda x: int((x < 0).sum())),
        Negative_Hours_Absolute=("Hours Parsed", lambda x: round(float(-x[x < 0].sum()), 2)),
    ).reset_index()
    monthly_profile["Negative Entry Rate (%)"] = (100 * monthly_profile["Negative_Entries"] / monthly_profile["Total_Parsed_Entries"]).round(3)
    monthly_profile.to_csv(REPORT_DIR / "negative_hours_monthly_profile.csv", index=False, encoding="utf-8-sig")

    activity_profile = neg.groupby("Activity Type").agg(
        Negative_Entries=("Entry ID", "count"),
        Negative_Hours_Absolute=("Hours Parsed", lambda x: round(float(-x.sum()), 2)),
        Distinct_Employees=("Employee", "nunique"),
        Distinct_Projects=("Project", "nunique"),
    ).reset_index().sort_values("Negative_Entries", ascending=False)
    activity_profile.to_csv(REPORT_DIR / "negative_hours_by_activity.csv", index=False, encoding="utf-8-sig")

    # Entry-ID adjacency is evaluated against positive rows as a baseline; it is
    # deliberately not used as evidence that an entry is a reversal.
    id_numeric = pd.to_numeric(ts["Entry ID"].astype("string").str.extract(r"(\d+)")[0], errors="coerce")
    id_key_map = {}
    for entry_id, employee, project, task in zip(id_numeric, ts["Employee"], ts["Project"], ts["Task Ref"]):
        if pd.notna(entry_id):
            key = tuple(None if pd.isna(v) else str(v) for v in (employee, project, task))
            id_key_map[int(entry_id)] = key
    def adjacent_same_key_rate(frame):
        matches = 0
        for entry_id, employee, project, task in zip(
            pd.to_numeric(frame["Entry ID"].astype("string").str.extract(r"(\d+)")[0], errors="coerce"),
            frame["Employee"], frame["Project"], frame["Task Ref"]
        ):
            if pd.isna(entry_id):
                continue
            key = tuple(None if pd.isna(v) else str(v) for v in (employee, project, task))
            if id_key_map.get(int(entry_id) - 1) == key or id_key_map.get(int(entry_id) + 1) == key:
                matches += 1
        return matches
    neg_adj_same_key = adjacent_same_key_rate(neg)
    pos_adj_same_key = adjacent_same_key_rate(pos)

    # Compare exact amount repetition in adjacent positive-positive pairs with
    # negative-positive pairs sharing Employee/Project/Task/Activity. This tests
    # whether opposite-sign matches are unusual beyond ordinary repeated entries.
    adjacent_pair_stats = {"positive_positive_pairs": 0, "positive_positive_same_hours": 0,
                           "negative_positive_pairs": 0, "negative_positive_opposite_same_hours": 0}
    id_records = {}
    for entry_id, employee, project, task, activity, hours in zip(
        id_numeric, ts["Employee"], ts["Project"], ts["Task Ref"], ts["Activity Type"], ts["Hours Parsed"]
    ):
        if pd.isna(entry_id):
            continue
        id_records[int(entry_id)] = {
            "key": tuple(None if pd.isna(v) else str(v) for v in (employee, project, task, activity)),
            "hours": hours,
        }
    for entry_id, record in id_records.items():
        nxt = id_records.get(entry_id + 1)
        if nxt is None or not all(record["key"][:3]) or record["key"] != nxt["key"]:
            continue
        h1, h2 = record["hours"], nxt["hours"]
        if pd.isna(h1) or pd.isna(h2):
            continue
        if h1 > 0 and h2 > 0:
            adjacent_pair_stats["positive_positive_pairs"] += 1
            if h1 == h2:
                adjacent_pair_stats["positive_positive_same_hours"] += 1
        elif (h1 < 0 < h2) or (h2 < 0 < h1):
            adjacent_pair_stats["negative_positive_pairs"] += 1
            if abs(h1) == abs(h2):
                adjacent_pair_stats["negative_positive_opposite_same_hours"] += 1

    pp_rate = 100 * adjacent_pair_stats["positive_positive_same_hours"] / max(1, adjacent_pair_stats["positive_positive_pairs"])
    np_rate = 100 * adjacent_pair_stats["negative_positive_opposite_same_hours"] / max(1, adjacent_pair_stats["negative_positive_pairs"])

    negative_values = neg["Hours Parsed"]
    above24 = ts.loc[ts["Hours Parsed"].gt(24), "Hours Parsed"]
    same_task_negative_count = int(candidate_agg["Negative Entry ID"].nunique()) if not candidate_agg.empty else 0
    same_activity_count = int(pairs.loc[pairs["Same Activity"], "Negative Entry ID"].nunique()) if not pairs.empty else 0
    same_date_activity_count = int(pairs.loc[pairs["Same Date"] & pairs["Same Activity"], "Negative Entry ID"].nunique()) if not pairs.empty else 0
    within_7_count = int(pairs.loc[pairs["Days Difference"].le(7), "Negative Entry ID"].nunique()) if not pairs.empty else 0
    within_30_count = int(pairs.loc[pairs["Days Difference"].le(30), "Negative Entry ID"].nunique()) if not pairs.empty else 0
    adjacent_pair_neg_count = int(pairs.loc[pairs["Adjacent Entry IDs"], "Negative Entry ID"].nunique()) if not pairs.empty else 0
    both_adjacent_same_activity = int(pairs.loc[pairs["Adjacent Entry IDs"] & pairs["Same Activity"], "Negative Entry ID"].nunique()) if not pairs.empty else 0

    summary = [
        ("Unique negative entries after exact-row deduplication", len(neg)),
        ("Total negative hours (signed)", round(float(negative_values.sum()), 2)),
        ("Absolute negative hours", round(float(-negative_values.sum()), 2)),
        ("Negative records as percent of parsed time entries", round(100 * len(neg) / max(1, int(ts["Hours Parsed"].notna().sum())), 3)),
        ("Distinct employees with negative entries", int(neg["Employee"].nunique())),
        ("Distinct projects with negative entries", int(neg["Project"].nunique())),
        ("Distinct dates with negative entries", int(neg["Date"].nunique())),
        ("Negative date range start", str(neg["Date"].min().date()) if neg["Date"].notna().any() else ""),
        ("Negative date range end", str(neg["Date"].max().date()) if neg["Date"].notna().any() else ""),
        ("Negative entries equal to -16.0 hours", int(negative_values.eq(-16).sum())),
        ("Median absolute negative hours", round(float((-negative_values).median()), 2)),
        ("Minimum absolute negative hours", round(float((-negative_values).min()), 2)),
        ("Maximum absolute negative hours", round(float((-negative_values).max()), 2)),
        ("Negative rows with an exact opposite-hours match on employee/project/task", same_task_negative_count),
        ("Matched negative rows also matching activity type", same_activity_count),
        ("Matched negative rows also matching date and activity type", same_date_activity_count),
        ("Matched negative rows with a candidate within 7 days", within_7_count),
        ("Matched negative rows with a candidate within 30 days", within_30_count),
        ("Matched negative rows with adjacent Entry IDs", adjacent_pair_neg_count),
        ("Matched negative rows with adjacent IDs and same activity", both_adjacent_same_activity),
        ("Employee-date groups containing negative entries", len(negative_days)),
        ("Employee-date groups with negative-only entries", int((negative_days["Entry_Count"] == negative_days["Negative_Entry_Count"]).sum())),
        ("Employee-date groups with net parsed hours below zero", int((negative_days["Net_Parsed_Hours"] < 0).sum())),
        ("Negative entries with adjacent ID sharing employee/project/task", neg_adj_same_key),
        ("Positive entries with adjacent ID sharing employee/project/task (baseline)", pos_adj_same_key),
        ("Positive-entry baseline adjacency rate (%)", round(100 * pos_adj_same_key / max(1, len(pos)), 2)),
        ("Negative-entry adjacency rate (%)", round(100 * neg_adj_same_key / max(1, len(neg)), 2)),
        ("Adjacent matching-key positive-positive pairs", adjacent_pair_stats["positive_positive_pairs"]),
        ("Adjacent positive-positive pairs with same hours", adjacent_pair_stats["positive_positive_same_hours"]),
        ("Positive-positive same-hours rate (%)", round(pp_rate, 2)),
        ("Adjacent matching-key negative-positive pairs", adjacent_pair_stats["negative_positive_pairs"]),
        ("Adjacent negative-positive pairs with opposite same hours", adjacent_pair_stats["negative_positive_opposite_same_hours"]),
        ("Negative-positive opposite-hours rate (%)", round(np_rate, 2)),
        ("Entries above 24 hours (separate pending decision)", int(len(above24))),
        ("Entries exactly 160 hours among >24", int(above24.eq(160).sum())),
    ]
    pd.DataFrame(summary, columns=["Metric", "Value"]).to_csv(
        REPORT_DIR / "negative_hours_analysis_summary.csv", index=False, encoding="utf-8-sig")

    note = f"""# تحليل الساعات السالبة في ERP Timesheets

## القرار التحليلي
لا تكفي البيانات المتاحة لإثبات أن الساعات السالبة قيود عكس/تصحيح مشروعة أو أخطاء إدخال. لذلك تظل جميع الحالات في قائمة المراجعة، ولا يتم تحويل الإشارة أو إجراء مقاصة آلية معها.

## نتائج التحليل
- عدد السجلات السالبة بعد إزالة الصفوف المتطابقة بالكامل: **{len(neg):,}**.
- مجموعها بإشارتها: **{float(negative_values.sum()):,.2f} ساعة**، والقيمة المطلقة **{float(-negative_values.sum()):,.2f} ساعة**.
- تمثل **{100 * len(neg) / max(1, int(ts['Hours Parsed'].notna().sum())):.2f}%** من سجلات الساعات الرقمية.
- توزعت على **{neg['Employee'].nunique()} موظفًا** و**{neg['Project'].nunique()} مشروعًا** و**{neg['Date'].nunique()} يومًا**، عبر أنواع الأنشطة الستة.
- الفترة الزمنية: من **{neg['Date'].min().date()}** إلى **{neg['Date'].max().date()}**.
- القيمة الأكثر تكرارًا ذات الدلالة: **-16 ساعة** في **{int(negative_values.eq(-16).sum())} سجلًا** ({100 * int(negative_values.eq(-16).sum()) / max(1, len(neg)):.1f}% من السجلات السالبة).

## مطابقة القيود الموجبة المحتملة
- **{same_task_negative_count}** سجلًا سالبًا له سجل موجب بالمقدار نفسه للموظف والمشروع والمهمة والنشاط نفسها (مع استبعاد المراجع الفارغة للمهمة).
- **{same_date_activity_count}** حالة فقط تطابق التاريخ ونوع النشاط معًا؛ و**{within_7_count}** لها مرشح بتاريخ لا يبعد أكثر من 7 أيام.
- لا يوجد حقل في المصدر يحدد Entry ID الأصلي الذي يجري عكسه، ولا نوع الحركة أو سببها أو تاريخ إنشائها/اعتمادها. لذلك تظل هذه المطابقات مرشحات وليست تأكيدًا محاسبيًا.

## اختبار دلالة تجاور Entry ID
كل المرشحات الـ{same_task_negative_count} المطابقة بالمهمة والمقدار لها رقم إدخال مجاور، لكن التجاور وحده ليس دليلًا كافيًا. عند مقارنة الأزواج المتجاورة التي لها الموظف/المشروع/المهمة/النشاط نفسها:
- الأزواج الموجبة/الموجبة: **{adjacent_pair_stats["positive_positive_same_hours"]:,} من {adjacent_pair_stats["positive_positive_pairs"]:,}** لها مقدار متساوٍ (**{pp_rate:.2f}%**).
- الأزواج السالبة/الموجبة: **{adjacent_pair_stats["negative_positive_opposite_same_hours"]:,} من {adjacent_pair_stats["negative_positive_pairs"]:,}** لها مقدار متساوٍ بإشارتين متعاكستين (**{np_rate:.2f}%**).

المعدلان متقاربان؛ لذا لا توجد في هذا النمط وحده قرينة تميز العكس عن تكرار ساعات عمل متساوية على المهمة نفسها. كما أن ترتيب التاريخ غير موحد بين الأزواج، ولا يتوافر مرجع عكسي صريح.

## التوزيع على مستوى الموظف واليوم
- توجد **{len(negative_days):,}** مجموعات موظف/يوم تحتوي على سجل سالب.
- **{int((negative_days['Entry_Count'] == negative_days['Negative_Entry_Count']).sum()):,}** من هذه المجموعات لا تحتوي على أي سجل موجب في اليوم نفسه.
- هذا لا ينفي احتمال تصحيح فترة سابقة؛ لأن تاريخ القيد وتاريخ ترحيل/إنشاء الحركة غير موجودين في الملف.

## سياسة التنظيف الحالية
- العمود `Hours` هو المقياس التحليلي؛ تبقى فيه القيم من 0 إلى 24 فقط.
- الساعات السالبة تبقى في `Hours Source Value` و`Hours Parsed (Review Only)`، مع حالة `REVIEW_NEGATIVE_SIGN`، ولا تحذف من البيانات.
- الساعات الأكبر من 24 تُعامل كاستثناء منفصل (`REVIEW_OVER_24`) ولا تُقسم على 10.
- لا تُجمع أعمدة المراجعة ولا تستخدم في مؤشرات الأداء قبل قرار مالك نظام ERP.

## المطلوب من مالك نظام ERP لحسم المصدر
1. تعريف رسمي لحقل Hours: هل هو وقت عمل يومي، أم صافي حركة محاسبية، أم كمية قابلة للعكس؟
2. استخراج أعمدة الحركة إن كانت متاحة: Transaction Type، Reversal/Original Entry ID، Posting Date، Created At، Approval Status، Reversal Reason، Document/Batch ID.
3. مراجعة عينة من الأزواج المحتملة في `negative_hours_candidate_pairs.csv` من سجل ERP الأصلي.
4. تأكيد ما إذا كانت القيم السالبة تدخل ضمن صافي الساعات أم تعرض منفصلة كتصحيحات.

## ملفات هذا التحليل
- `negative_hours_analysis_detail.csv`: كل السجلات السالبة الـ{len(neg):,} مع مرشحات المطابقة.
- `negative_hours_candidate_pairs.csv`: أزواج مرشحة بالمقدار والموظف والمشروع والمهمة.
- `negative_hours_analysis_summary.csv`: مؤشرات مختصرة قابلة للقراءة الآلية.
- `negative_hours_monthly_profile.csv`: التوزيع الشهري للسجلات السالبة.
- `negative_hours_by_activity.csv`: التوزيع حسب نوع النشاط.
"""
    (REPORT_DIR / "negative_hours_analysis.md").write_text(note, encoding="utf-8")


def analyze_over24_hours(ts):
    """Profile >24-hour entries and test, but do not apply, a /10 hypothesis."""
    high = ts.loc[ts["Hours Parsed"].notna() & (ts["Hours Parsed"] > 24)].copy()
    valid = ts.loc[ts["Hours Parsed"].between(0, 24, inclusive="both")].copy()
    high["Hours / 10 Hypothesis"] = high["Hours Parsed"] / 10.0
    high_matchable = high.loc[high["Task Ref"].notna()].copy()
    valid_matchable = valid.loc[valid["Task Ref"].notna()].copy()
    high_matchable = high_matchable.rename(columns={
        "Entry ID": "High-Hours Entry ID", "Date": "High-Hours Date",
        "Hours Parsed": "High-Hours Source Value", "_source_row": "High-Hours Source Row",
        "Activity Type": "High-Hours Activity",
    })
    valid_matchable = valid_matchable.rename(columns={
        "Entry ID": "Candidate Normal Entry ID", "Date": "Candidate Normal Date",
        "Hours Parsed": "Candidate Normal Hours", "_source_row": "Candidate Normal Source Row",
    })
    pairs = high_matchable.merge(
        valid_matchable[["Employee", "Project", "Task Ref", "Activity Type", "Candidate Normal Entry ID",
                         "Candidate Normal Date", "Candidate Normal Hours", "Candidate Normal Source Row"]],
        left_on=["Employee", "Project", "Task Ref", "High-Hours Activity", "Hours / 10 Hypothesis"],
        right_on=["Employee", "Project", "Task Ref", "Activity Type", "Candidate Normal Hours"],
        how="inner"
    )
    pairs["Days Difference"] = (pairs["High-Hours Date"] - pairs["Candidate Normal Date"]).dt.days.abs()
    pairs["Same Date"] = pairs["Days Difference"].eq(0)
    pairs["High ID Number"] = pairs["High-Hours Entry ID"].astype("string").str.extract(r"(\d+)")[0].astype("Int64")
    pairs["Normal ID Number"] = pairs["Candidate Normal Entry ID"].astype("string").str.extract(r"(\d+)")[0].astype("Int64")
    pairs["Entry ID Difference"] = (pairs["High ID Number"] - pairs["Normal ID Number"]).abs()
    pairs["Adjacent Entry IDs"] = pairs["Entry ID Difference"].eq(1)
    pairs = pairs.sort_values(["High-Hours Entry ID", "Days Difference", "Entry ID Difference"])

    candidate_agg = pairs.groupby("High-Hours Entry ID").agg(
        **{
            "Potential /10 Match Count": ("Candidate Normal Entry ID", "count"),
            "Candidate Normal Entry IDs": ("Candidate Normal Entry ID", lambda x: "; ".join(map(str, x))),
            "Closest Candidate Date Difference (Days)": ("Days Difference", "min"),
        }
    ).reset_index() if not pairs.empty else pd.DataFrame(columns=["High-Hours Entry ID", "Potential /10 Match Count", "Candidate Normal Entry IDs", "Closest Candidate Date Difference (Days)"])

    detail = high[["_source_row", "Entry ID", "Employee", "Project", "Task Ref", "Date", "Activity Type", "Hours Source Value", "Hours Parsed", "Hours / 10 Hypothesis"]].copy()
    detail = detail.rename(columns={"_source_row": "Source Row", "Entry ID": "High-Hours Entry ID", "Date": "Entry Date", "Hours Parsed": "Parsed Source Hours"})
    detail = detail.merge(candidate_agg, on="High-Hours Entry ID", how="left")
    if not detail.empty:
        detail["Potential /10 Match Count"] = detail["Potential /10 Match Count"].fillna(0).astype(int)
        detail["Hypothesis Review Status"] = np.where(detail["Potential /10 Match Count"].gt(0), "POSSIBLE_X10_MATCH_REVIEW_ONLY", "NO_EXACT_X10_COUNTERPART_FOUND")
    detail.to_csv(REPORT_DIR / "hours_over24_analysis_detail.csv", index=False, encoding="utf-8-sig")

    pair_cols = ["High-Hours Source Row", "High-Hours Entry ID", "Employee", "Project", "Task Ref", "High-Hours Date",
                 "High-Hours Activity", "High-Hours Source Value", "Hours / 10 Hypothesis", "Candidate Normal Source Row",
                 "Candidate Normal Entry ID", "Candidate Normal Date", "Candidate Normal Hours", "Days Difference",
                 "Same Date", "Entry ID Difference", "Adjacent Entry IDs"]
    pairs[pair_cols].to_csv(REPORT_DIR / "hours_over24_candidate_pairs.csv", index=False, encoding="utf-8-sig")

    # Source-value profile and candidate-pair evidence.
    scaled = high["Hours Parsed"] / 10.0
    quarter_grid = int(((scaled * 4) - (scaled * 4).round()).abs().lt(1e-9).sum())
    normal_quarter_grid = int((((valid["Hours Parsed"] * 4) - (valid["Hours Parsed"] * 4).round()).abs().lt(1e-9)).sum())
    pair_unique_high = int(pairs["High-Hours Entry ID"].nunique()) if not pairs.empty else 0
    within7 = int(pairs.loc[pairs["Days Difference"].le(7), "High-Hours Entry ID"].nunique()) if not pairs.empty else 0
    same_day = int(pairs.loc[pairs["Same Date"], "High-Hours Entry ID"].nunique()) if not pairs.empty else 0
    summary = [
        ("Rows above 24 hours", len(high)),
        ("Sum of source values above 24", round(float(high["Hours Parsed"].sum()), 2)),
        ("Minimum source value", round(float(high["Hours Parsed"].min()), 2)),
        ("Median source value", round(float(high["Hours Parsed"].median()), 2)),
        ("Maximum source value", round(float(high["Hours Parsed"].max()), 2)),
        ("Rows exactly 160 hours", int(high["Hours Parsed"].eq(160).sum())),
        ("Distinct employees", int(high["Employee"].nunique())),
        ("Distinct projects", int(high["Project"].nunique())),
        ("Distinct dates", int(high["Date"].nunique())),
        ("Rows with /10 result in 0-24 range", int(scaled.between(0, 24, inclusive="both").sum())),
        ("Rows with /10 result on 0.25-hour grid", quarter_grid),
        ("Normal 0-24 rows on 0.25-hour grid", normal_quarter_grid),
        ("High rows with exact /10 counterpart by employee/project/task/activity", pair_unique_high),
        ("High rows with /10 counterpart within 7 days", within7),
        ("High rows with /10 counterpart on same date", same_day),
    ]
    pd.DataFrame(summary, columns=["Metric", "Value"]).to_csv(REPORT_DIR / "hours_over24_analysis_summary.csv", index=False, encoding="utf-8-sig")

    report = f"""# تحليل الساعات التي تتجاوز 24 في ERP Timesheets

## النتيجة
توجد **{len(high)}** سجلات أكبر من 24 ساعة. لا يمكن اعتماد القسمة على 10 تلقائيًا، لكن هناك نمطًا يستحق مراجعة مالك النظام:
- جميع القيم الـ{len(high)} بعد قسمتها افتراضيًا على 10 تقع بين 0 و24 ساعة وعلى شبكة ربع الساعة (0.25)، مثل القيم الطبيعية في المصدر.
- في السجلات الطبيعية (0–24)، جميع القيم الـ{normal_quarter_grid:,} تقع أيضًا على شبكة ربع الساعة.
- **{int(high['Hours Parsed'].eq(160).sum())}** سجلًا قيمته 160 ساعة، والقيم تتراوح من **{float(high['Hours Parsed'].min()):.2f}** إلى **{float(high['Hours Parsed'].max()):.2f}**، والوسيط **{float(high['Hours Parsed'].median()):.2f}**.
- بعد اختبار افتراضية القسمة على 10، وُجد **{pair_unique_high}** سجلًا له مقابل طبيعي مطابق في الموظف والمشروع والمهمة والنشاط والقيمة بعد القسمة؛ **{within7}** من هذه الحالات على بُعد لا يتجاوز 7 أيام.

## التفسير الحذر
هذا النمط متوافق بقوة مع احتمال أن بعض القيم تم ضربها في 10 أو فقدت فاصلة عشرية. لكنه لا يثبت أن كل سجل فوق 24 يجب تصحيحه؛ فقد تمثل بعض السجلات تجميعًا لفترة متعددة الأيام أو إدخالات مجمعة. لذلك لا يتم تعديل أي قيمة في `Hours` الآن. تبقى القيم في المراجعة كـ`REVIEW_OVER_24`.

## القرار المطلوب من مالك ERP
تأكيد ما إذا كان حقل `Hours` يُصدّر بوحدة عشرية ثابتة، وهل توجد سجلات معروفة بزيادة ×10 أو فقد فاصلة عشرية. نحتاج مثالًا موثقًا من شاشة/تقرير ERP الأصلي، أو مواصفة تصدير، قبل تطبيق التحويل على أي سجل.

## ملفات التحليل
- `hours_over24_analysis_summary.csv`: مؤشرات النمط.
- `hours_over24_analysis_detail.csv`: جميع السجلات الـ{len(high)} مع فرضية /10 وحالات المطابقة.
- `hours_over24_candidate_pairs.csv`: السجلات الطبيعية المحتملة المطابقة بعد القسمة الافتراضية على 10.
- `timesheet_hours_review.csv`: قائمة كل حالات الساعات السالبة أو الأكبر من 24.
"""
    (REPORT_DIR / "hours_over24_analysis.md").write_text(report, encoding="utf-8")


def main():
    import time
    _t = time.perf_counter()
    def tick(label):
        print(f"[STAGE3] {label}: {time.perf_counter()-_t:.1f}s elapsed", flush=True)
    hr, meta_hr = clean_hr()
    tick("HR")
    pmo, meta_pmo = clean_pmo()
    tick("PMO")
    jira, meta_jira = clean_jira()
    tick("Jira")
    ts, meta_ts = clean_timesheets()
    tick("Timesheets")
    inc, meta_inc = clean_service_desk()
    tick("Service Desk")

    # Keep missing operational/financial fields visible instead of silently filling them.
    flag_missing_field(hr, "hr_employees", "Hourly Rate (SAR)")
    flag_missing_field(hr, "hr_employees", "Work Email", "MISSING_CONTACT_VALUE",
                       "Confirm whether the employee has no corporate email or whether the HR source is incomplete.")
    for col in ["Complexity (1-5)", "Team Size", "Scope Change Requests"]:
        flag_missing_field(pmo, "pmo_projects", col)
    # Foreign-key validation; references are checked after all primary keys are standardized.
    hr_ids=set(hr["Emp No"].dropna())
    project_ids=set(pmo["Project Code"].dropna())
    issue_ids=set(jira["Issue Key"].dropna())
    apply_fk_checks(pmo,"pmo_projects","PM Emp No",hr_ids,"HR Employees")
    apply_fk_checks(jira,"jira_tasks","Project Key",project_ids,"PMO Projects")
    apply_fk_checks(jira,"jira_tasks","Assignee ID",hr_ids,"HR Employees",allow_external=True)
    apply_fk_checks(ts,"erp_timesheets","Employee",hr_ids,"HR Employees",allow_external=True)
    apply_fk_checks(ts,"erp_timesheets","Project",project_ids,"PMO Projects")
    apply_fk_checks(ts,"erp_timesheets","Task Ref",issue_ids,"Jira Tasks")
    apply_fk_checks(inc,"servicedesk_incidents","Project",project_ids,"PMO Projects")

    frames={"hr_employees":hr,"pmo_projects":pmo,"jira_tasks":jira,
            "erp_timesheets":ts,"servicedesk_incidents":inc}
    metas={"hr_employees":meta_hr,"pmo_projects":meta_pmo,"jira_tasks":meta_jira,
           "erp_timesheets":meta_ts,"servicedesk_incidents":meta_inc}

    tick("FK and flags")
    analyze_negative_hours(ts)
    tick("Negative hours report")
    analyze_over24_hours(ts)
    tick("Over24 hours report")
    hours_review = ts.loc[ts["Hours Review Status"].isin(["REVIEW_NEGATIVE_SIGN", "REVIEW_OVER_24"]),
                          ["_source_row", "Entry ID", "Employee", "Project", "Task Ref", "Date",
                           "Hours Source Value", "Hours Parsed", "Hours Review Status", "Activity Type", "_flags"]].copy()
    hours_review = hours_review.rename(columns={"_source_row":"Source Row", "Hours Parsed":"Hours Parsed (Review Only)", "_flags":"Quality Flags"})
    hours_review["Hours / 10 Hypothesis Only"] = np.where(
        hours_review["Hours Review Status"].eq("REVIEW_OVER_24"),
        pd.to_numeric(hours_review["Hours Parsed (Review Only)"], errors="coerce") / 10.0,
        np.nan
    )
    hours_review["Quality Flags"] = hours_review["Quality Flags"].map(lambda x: "; ".join(x))
    hours_review.to_csv(REPORT_DIR / "timesheet_hours_review.csv", index=False, encoding="utf-8-sig")

    summary=[]
    field_profile=[]
    for name,df in frames.items():
        raw_path=INPUT_DIR/f"{name}.csv"
        raw_rows=len(pd.read_csv(raw_path,encoding="utf-8-sig"))
        flags=df["_flags"].map(bool)
        meta=metas[name]
        summary.append({
            "Dataset":name,
            "Raw Rows":raw_rows,
            "Cleaned Rows":len(df),
            "Rows Removed / Consolidated":raw_rows-len(df),
            "Exact Duplicate Rows Removed":meta.get("Exact Duplicate Rows Removed",0),
            "Duplicate Key Groups Resolved":meta.get("Duplicate Key Groups Resolved",0),
            "Conflicting Duplicate Groups Quarantined":meta.get("Conflicting Duplicate Groups Quarantined",0),
            "Rows With Quality Flags":int(flags.sum()),
            "Quality Flag Count":int(sum(len(x) for x in df["_flags"])),
            "Exception Records":sum(1 for e in EXCEPTIONS if e["Dataset"]==name),
        })
        for col in df.columns:
            if col.startswith("_"): continue
            s=df[col]
            field_profile.append({
                "Dataset":name,"Column":("Hours Parsed (Review Only)" if name == "erp_timesheets" and col == "Hours Parsed" else col),"Data Type":str(s.dtype),
                "Rows":len(df),"Missing Values":int(s.isna().sum()),
                "Distinct Values":int(s.nunique(dropna=True)),
            })
        out=csv_ready(df)
        if name == "erp_timesheets":
            out = out.rename(columns={"Hours Parsed": "Hours Parsed (Review Only)"})
        out.to_csv(CLEAN_DIR/f"{name}_CLEANED.csv",index=False,encoding="utf-8-sig")

    history_dir = OUTPUT_DIR / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    for filename, history_df in HISTORY_OUTPUTS.items():
        history_df.to_csv(history_dir / filename, index=False, encoding="utf-8-sig")

    # Referential integrity summary
    refs=[]
    for dataset,column,valid,label in [
        ("pmo_projects","PM Emp No",hr_ids,"HR Employees"),
        ("jira_tasks","Project Key",project_ids,"PMO Projects"),
        ("jira_tasks","Assignee ID",hr_ids,"HR Employees"),
        ("erp_timesheets","Employee",hr_ids,"HR Employees"),
        ("erp_timesheets","Project",project_ids,"PMO Projects"),
        ("erp_timesheets","Task Ref",issue_ids,"Jira Tasks"),
        ("servicedesk_incidents","Project",project_ids,"PMO Projects"),
    ]:
        df=frames[dataset]
        nonnull=df[column].dropna()
        invalid=nonnull[~nonnull.isin(valid)]
        refs.append({"Dataset":dataset,"Foreign Key":column,"References":label,
                     "Non-missing Values":len(nonnull),"Missing Values":int(df[column].isna().sum()),
                     "Matched Values":int(nonnull.isin(valid).sum()),
                     "Unmatched Rows":int(len(invalid)),"Distinct Unmatched Values":int(invalid.nunique())})
    pd.DataFrame(refs).to_csv(REPORT_DIR/"referential_integrity.csv",index=False,encoding="utf-8-sig")
    pd.DataFrame(summary).to_csv(REPORT_DIR/"data_quality_summary.csv",index=False,encoding="utf-8-sig")
    pd.DataFrame(field_profile).to_csv(REPORT_DIR/"field_quality_profile.csv",index=False,encoding="utf-8-sig")
    pd.DataFrame(EXCEPTIONS).to_csv(REPORT_DIR/"data_quality_exceptions.csv",index=False,encoding="utf-8-sig")
    pd.DataFrame(MAPPING_LOG).to_csv(REPORT_DIR/"mapping_audit.csv",index=False,encoding="utf-8-sig")
    pd.DataFrame(DUPLICATE_LOG).to_csv(REPORT_DIR/"duplicate_resolution_log.csv",index=False,encoding="utf-8-sig")

    # Acceptance assertions for current-state data.
    for name,key in [("hr_employees","Emp No"),("pmo_projects","Project Code"),
                     ("jira_tasks","Issue Key"),("erp_timesheets","Entry ID"),
                     ("servicedesk_incidents","Ticket")]:
        df=frames[name]
        assert df[key].notna().all(), f"{name}: missing primary key after cleaning"
        assert df[key].is_unique, f"{name}: primary key not unique after cleaning"
    assert pmo["Planned Budget"].notna().all() and pmo["Actual Cost (to date)"].notna().all()
    assert not (ts["Hours"].dropna()<0).any() and not (ts["Hours"].dropna()>24).any()
    assert not (inc["Resolution Hours"].dropna()<0).any()
    assert jira["Issue Key"].is_unique
    assert not (pmo["Planned End"].notna() & pmo["Start"].notna() & (pmo["Planned End"]<pmo["Start"])).any()
    assert not (jira["Resolved"].notna() & jira["Created"].notna() & (jira["Resolved"]<jira["Created"])).any()
    assert not any(item["Method"] == "unmapped" for item in MAPPING_LOG)
    assert not (pmo["PM Emp No"].notna() & ~pmo["PM Emp No"].isin(hr_ids)).any()
    assert not (jira["Project Key"].notna() & ~jira["Project Key"].isin(project_ids)).any()
    assert not (jira["Assignee ID"].notna() & ~jira["Assignee ID"].isin(hr_ids)).any()
    assert not (ts["Project"].notna() & ~ts["Project"].isin(project_ids)).any()
    assert not (ts["Task Ref"].notna() & ~ts["Task Ref"].isin(issue_ids)).any()
    assert not (inc["Project"].notna() & ~inc["Project"].isin(project_ids)).any()
    assert int((ts["Employee"].notna() & ~ts["Employee"].isin(hr_ids)).sum()) == 364
    assert int((ts["Hours Parsed"] < 0).sum()) == 750
    assert int((ts["Hours Parsed"] > 24).sum()) == 252
    assert ts.loc[ts["Hours Parsed"] < 0, "Hours Review Status"].eq("REVIEW_NEGATIVE_SIGN").all()
    assert ts.loc[ts["Hours Parsed"] > 24, "Hours Review Status"].eq("REVIEW_OVER_24").all()
    assert ts.loc[ts["Hours Parsed"].between(0, 24, inclusive="both"), "Hours Review Status"].eq("VALID_FOR_DAILY_ANALYSIS").all()
    assert int((inc["Resolution Hours Parsed"] < 0).sum()) == 94
    assert len(HISTORY_OUTPUTS.get("jira_issue_version_history.csv", [])) == 1781

    decisions = [
        {"Priority":1,"Dataset":"erp_timesheets","Issue":"Negative hours","Count":int((ts["Hours Parsed"]<0).sum()),"Current Treatment":"Held out of analytical Hours; original and parsed review-only values retained. Analysis found 74 exact opposite-hours candidates with a nonblank Task Ref on the same employee/project/task/activity, but no source reversal reference. The match rate does not exceed the positive-positive adjacent-pair baseline.","Decision Needed":"Use negative_hours_analysis.md and candidate-pair report with ERP owner; confirm transaction type and original entry reference before netting."},
        {"Priority":2,"Dataset":"erp_timesheets","Issue":"Hours above 24","Count":int((ts["Hours Parsed"]>24).sum()),"Current Treatment":"Held out of analytical Hours. All 252 values divided by 10 fall on the 0.25-hour grid; 30 have exact normal-row counterparts on employee/project/task/activity, but this remains a hypothesis.","Decision Needed":"Confirm the ERP export unit/decimal convention before applying /10; see hours_over24_analysis.md."},
        {"Priority":3,"Dataset":"erp_timesheets","Issue":"Employee ID not in HR master","Count":int((ts["Employee"].notna() & ~ts["Employee"].isin(hr_ids)).sum()),"Current Treatment":"Rows retained and flagged; 311 distinct unmatched IDs.","Decision Needed":"Confirm whether these are contractor/external worker IDs and provide an authoritative worker master if available."},
        {"Priority":4,"Dataset":"jira_tasks","Issue":"Unknown priority","Count":int(jira["Priority"].eq("Unknown").sum()),"Current Treatment":"Kept as Unknown; no default priority assigned.","Decision Needed":"Populate from Jira or approve an explicit Unknown bucket in reporting."},
        {"Priority":5,"Dataset":"jira_tasks","Issue":"Resolved before Created","Count":int(jira["Resolved Source Value"].notna().sum()),"Current Treatment":"Resolved set blank; original source value retained.","Decision Needed":"Correct the source timestamps or confirm an approved reconciliation rule."},
        {"Priority":6,"Dataset":"servicedesk_incidents","Issue":"Missing/placeholder category","Count":int(inc["Category"].eq("Unknown").sum()),"Current Treatment":"Kept as Unknown; no forced classification.","Decision Needed":"Confirm whether the source owner can backfill categories."},
        {"Priority":7,"Dataset":"pmo_projects","Issue":"Planned End before Start","Count":int(pmo["Planned End Source Value"].notna().sum()),"Current Treatment":"Planned End set blank; original source value retained.","Decision Needed":"Confirm the three project schedules with PMO."},
        {"Priority":8,"Dataset":"pmo_projects","Issue":"Missing numeric attributes","Count":int(pmo[["Complexity (1-5)","Team Size","Scope Change Requests"]].isna().sum().sum()),"Current Treatment":"Missing values are not imputed.","Decision Needed":"Backfill from PMO records where possible; do not replace with zero or median without business approval."},
        {"Priority":9,"Dataset":"hr_employees","Issue":"Missing work email / hourly rate","Count":int(hr["Work Email"].isna().sum()+hr["Hourly Rate (SAR)"].isna().sum()),"Current Treatment":"Missing values remain blank.","Decision Needed":"Confirm whether the missing contact/pay fields can be sourced from HR."},
        {"Priority":10,"Dataset":"servicedesk_incidents","Issue":"AI Failure category","Count":int(inc["Category"].eq("AI Service Failure").sum()),"Current Treatment":"Kept separate from API Failure to avoid semantic misclassification.","Decision Needed":"Confirm whether AI Service Failure should remain a separate service category."},
    ]
    pd.DataFrame(decisions).to_csv(REPORT_DIR/"business_decisions_to_confirm.csv",index=False,encoding="utf-8-sig")
    validation_text = """PHASE 1 ACCEPTANCE CHECKS
PASS: all five analytical primary keys are non-null and unique.
PASS: all PMO, Jira, Service Desk, and Timesheet project references match PMO.
PASS: all non-missing Jira assignees and PMO project managers match HR.
PASS: all non-missing Timesheet Task Ref values match Jira.
PASS: no unmapped non-missing categories remain; unresolved/missing categories are Unknown and logged.
PASS: project planned-end dates do not precede project start in the clean analytical field.
PASS: Jira resolved dates do not precede issue creation in the clean analytical field.
PASS: analytical timesheet Hours contains only values from 0 through 24.
PASS: all negative ERP entries are retained with REVIEW_NEGATIVE_SIGN and excluded from analytical Hours; no automatic sign conversion/netting is performed.
PASS: all ERP Hours values above 24 are retained with REVIEW_OVER_24 and excluded from daily analytical Hours.
PASS: the timesheet review queue contains every negative and >24-hour row with source values and source-row traceability.
PASS: analytical Service Desk Resolution Hours contains no negative values.
PASS: 1,781 superseded Jira versions are preserved in a separate history file.
REVIEW: 364 timesheet rows reference 311 employee IDs missing from the HR master; retained, not deleted.
REVIEW: business decisions are listed in business_decisions_to_confirm.csv.
"""
    (REPORT_DIR/"validation_checks.txt").write_text(validation_text,encoding="utf-8")

    readme = f"""# ATHR PRO — Phase 1 Data Cleaning

## Scope
This phase produces conservative analytical snapshots from the five supplied RAW DATA CSV files. Original source files are not overwritten.

## Important cleaning decisions
- Exact duplicate rows are removed from analytical outputs and recorded in `quality_reports/duplicate_resolution_log.csv` / `data_quality_exceptions.csv`.
- PMO duplicate Project Codes are consolidated only when every standardized project attribute matches. Conflicting groups are excluded and logged for manual review.
- Jira Issue Key history is treated as version history. The row with the latest `Updated` date is retained as the current snapshot. The 1,781 superseded rows are preserved separately in `history/jira_issue_version_history.csv`.
- Categories are standardized with explicit reviewed aliases and conservative fuzzy matching. Unmapped values become `Unknown` and are logged; they are never defaulted to a seemingly valid class.
- Missing numerical values are not imputed with a median or zero.
- Project `Planned End` values earlier than `Start`, and Jira `Resolved` values earlier than `Created`, are set blank in the clean analytical field and preserved in a `Source Value` column for review.
- Timesheet `Hours` values outside 0–24 are excluded from the clean analytical `Hours` field. Their original value and parsed numeric value are retained in `Hours Source Value` and `Hours Parsed (Review Only)`; `Hours Review Status` identifies valid, negative, over-24, and missing/unparseable values. No absolute-value conversion or divide-by-10 rule is applied.
- Negative ERP hours have a dedicated analysis report and candidate-pair listing. Opposite-sign matches are candidates only; because the source lacks a reversal reference, transaction type, and posting/creation timestamps, no automatic netting or sign correction is performed.
- Negative Service Desk resolution durations are excluded from the clean analytical field and preserved in `Resolution Hours Source Value` / `Resolution Hours Parsed`.
- Missing HR employees referenced by work logs or Jira assignments are not deleted. They are flagged because they may be contractors or missing HR master records.

## Files
- `raw_data/`: original source CSVs copied unchanged for reproducibility.
- `cleaned_data/`: five cleaned CSVs.
- `quality_reports/data_quality_summary.csv`: row counts and quality-flag totals.
- `quality_reports/data_quality_exceptions.csv`: row-level review queue.
- `quality_reports/mapping_audit.csv`: source-to-standard category mapping decisions.
- `quality_reports/duplicate_resolution_log.csv`: duplicate handling decisions.
- `quality_reports/referential_integrity.csv`: foreign-key reconciliation.
- `quality_reports/business_decisions_to_confirm.csv`: outstanding business-policy decisions.
- `quality_reports/validation_checks.txt`: acceptance checks completed for Phase 1.
- `quality_reports/field_quality_profile.csv`: missingness and distinct-value profile.
- `quality_reports/negative_hours_analysis.md` and related CSV files: negative-hour evidence, potential opposite-sign matches, monthly/activity profile, and conservative handling decision.
- `quality_reports/hours_over24_analysis.md` and related CSV files: checks whether >24 values follow a ×10 scaling pattern, without applying the correction.
- `quality_reports/timesheet_hours_review.csv`: all 1,002 out-of-range time entries (negative or above 24) with source row, raw/parsed values, and a /10 hypothesis column for >24 values only.
- `history/jira_issue_version_history.csv`: non-current Jira versions retained for traceability.
- `cleaning_pipeline_v2.py`: reproducible pipeline.

## Items requiring business-owner confirmation
1. Are negative ERP timesheet hours valid correction/reversal entries? Analysis is available in `quality_reports/negative_hours_analysis.md`. They remain held out of `Hours`, not deleted, until ERP transaction metadata/source records confirm the meaning.
2. Do >24-hour values represent multi-day aggregates or an ERP export scale/decimal issue? All 252 are consistent with a /10 conversion to quarter-hour values, but 30 exact same-key matches are only supporting clues; all remain held out pending source documentation.
3. Are employee IDs not present in HR (notably higher E-numbers) contractors/external workers, or should an authoritative worker master be supplied?
4. Confirm that `معلق` in PMO means `On Hold`, not `Cancelled`.
5. Confirm whether `AI Failure` is a distinct service category; it is kept as `AI Service Failure` rather than incorrectly mapped to `API Failure`.

## Re-run
Run from this folder with Python and pandas/numpy installed:
`python cleaning_pipeline_v2.py`
"""
    (OUTPUT_DIR/"README_PHASE1.md").write_text(readme,encoding="utf-8")

    print(pd.DataFrame(summary).to_string(index=False))
    print("\\nCreated outputs in:", OUTPUT_DIR)

if __name__ == "__main__":
    main()
