import json
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

SERVER = sys.argv[1] if len(sys.argv) > 1 else "localhost"
DATABASE = "Education"
PREDICTION_DAY = 30
OUT = Path(__file__).with_name("data.js")


def read_sql(query, columns):
    """Run a query with sqlcmd and return a DataFrame (no extra Python drivers needed)."""
    result = subprocess.run(
        ["sqlcmd", "-S", SERVER, "-d", DATABASE, "-E", "-C", "-W", "-h", "-1", "-s", "|",
         "-Q", "SET NOCOUNT ON; " + query],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0 or "Msg " in result.stdout:
        sys.exit("SQL error:\n" + result.stdout + result.stderr)
    text = "\n".join(line for line in result.stdout.splitlines() if line.strip())
    return pd.read_csv(StringIO(text), sep="|", header=None, names=columns,
                       na_values=["NULL"], keep_default_na=False)


outcomes = read_sql(
    "SELECT final_result, COUNT(*) FROM dbo.Fact_Enrollment GROUP BY final_result",
    ["result", "n"])
students = int(read_sql("SELECT COUNT(DISTINCT student_key) FROM dbo.Fact_Enrollment", ["n"]).n[0])

weekly = read_sql("""
    WITH g AS (SELECT student_key, course_key,
                      CASE WHEN final_result IN ('PASS','DISTINCTION') THEN 'passed'
                           WHEN final_result = 'WITHDRAWN' THEN 'withdrawn' ELSE 'failed' END AS grp
               FROM dbo.Fact_Enrollment),
         n AS (SELECT grp, COUNT(*) AS cnt FROM g GROUP BY grp),
         w AS (SELECT g.grp, v.activity_day / 7 AS wk, SUM(CAST(v.sum_click AS bigint)) AS clicks
               FROM dbo.Fact_VLE_Activity v
               JOIN g ON g.student_key = v.student_key AND g.course_key = v.course_key
               WHERE v.activity_day BETWEEN 0 AND 244
               GROUP BY g.grp, v.activity_day / 7)
    SELECT w.grp, w.wk, 1.0 * w.clicks / n.cnt FROM w JOIN n ON n.grp = w.grp""",
    ["grp", "week", "clicks"])

first_task = read_sql("""
    WITH fa AS (SELECT DISTINCT a.assessment_key, a.course_key, d.due_day
                FROM dbo.Fact_Assessment a
                JOIN dbo.Dim_Assessment d ON d.assessment_key = a.assessment_key
                WHERE d.assessment_type <> 'EXAM' AND d.due_day IS NOT NULL),
         first_a AS (SELECT course_key, assessment_key, due_day,
                            ROW_NUMBER() OVER (PARTITION BY course_key ORDER BY due_day, assessment_key) AS rn
                     FROM fa),
         x AS (SELECT e.is_withdrawn,
                      CASE WHEN EXISTS (SELECT 1 FROM dbo.Fact_Assessment s
                                        WHERE s.student_key = e.student_key
                                          AND s.assessment_key = f.assessment_key
                                          AND s.date_submitted IS NOT NULL) THEN 1 ELSE 0 END AS submitted
               FROM dbo.Fact_Enrollment e
               JOIN first_a f ON f.course_key = e.course_key AND f.rn = 1
               WHERE e.date_unregistration IS NULL OR e.date_unregistration > f.due_day)
    SELECT submitted, COUNT(*), AVG(CAST(is_withdrawn AS float)) FROM x GROUP BY submitted""",
    ["submitted", "n", "rate"])


def rate_by(expr, join_student=False):
    join = "JOIN dbo.Dim_Student s ON s.student_key = e.student_key" if join_student else ""
    return read_sql(f"""SELECT {expr}, COUNT(*), AVG(CAST(e.is_withdrawn AS float))
                        FROM dbo.Fact_Enrollment e {join} GROUP BY {expr}""", ["group", "n", "rate"])


credits = rate_by("CASE WHEN e.studied_credits <= 60 THEN 'light' WHEN e.studied_credits <= 120 THEN 'medium' "
                  "WHEN e.studied_credits > 120 THEN 'heavy' ELSE 'unknown' END")
education = rate_by("s.highest_education", join_student=True)
imd = rate_by("s.imd_band", join_student=True)
region = rate_by("s.region", join_student=True)
attempts = rate_by("CASE WHEN e.num_of_prev_attempts > 0 THEN 'repeat' ELSE 'first' END")


def rate(df, group):
    row = df[df.group == group].iloc[0]
    return {"rate": round(float(row.rate), 4), "n": int(row.n)}

enrollments = read_sql(f"""
    SELECT f.student_key, f.course_key, c.code_module, c.code_presentation, s.gender, s.region,
           s.highest_education, s.imd_band, s.age_band, s.disability, f.num_of_prev_attempts,
           f.studied_credits, f.date_registration, f.date_unregistration, CAST(f.is_withdrawn AS int)
    FROM dbo.Fact_Enrollment f
    JOIN dbo.Dim_Student s ON s.student_key = f.student_key
    JOIN dbo.Dim_Course  c ON c.course_key  = f.course_key
    WHERE f.date_unregistration > {PREDICTION_DAY}
       OR (f.date_unregistration IS NULL AND f.is_withdrawn = 0)""",
    ["student_key", "course_key", "code_module", "code_presentation", "gender", "region", "highest_education",
     "imd_band", "age_band", "disability", "num_of_prev_attempts", "studied_credits", "date_registration",
     "date_unregistration", "is_withdrawn"])
clicks = read_sql(f"""
    SELECT student_key, course_key, SUM(sum_click), COUNT(DISTINCT activity_day)
    FROM dbo.Fact_VLE_Activity WHERE activity_day <= {PREDICTION_DAY}
    GROUP BY student_key, course_key""",
    ["student_key", "course_key", "clicks_30", "active_days_30"])
assessments = read_sql(f"""
    SELECT student_key, course_key, COUNT(*), AVG(CAST(score AS float))
    FROM dbo.Fact_Assessment WHERE date_submitted <= {PREDICTION_DAY}
    GROUP BY student_key, course_key""",
    ["student_key", "course_key", "assessments_30", "avg_score_30"])

keys = ["student_key", "course_key"]
df = enrollments.merge(clicks, on=keys, how="left").merge(assessments, on=keys, how="left")
df[["clicks_30", "active_days_30", "assessments_30"]] = df[["clicks_30", "active_days_30", "assessments_30"]].fillna(0)

categorical = ["code_module", "gender", "region", "highest_education", "imd_band", "age_band", "disability"]
numeric = ["num_of_prev_attempts", "studied_credits", "date_registration",
           "clicks_30", "active_days_30", "assessments_30", "avg_score_30"]
X = pd.get_dummies(df[categorical + numeric], columns=categorical, dtype=int)
y = df["is_withdrawn"]

model = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                      LogisticRegression(max_iter=1000, class_weight="balanced"))
df["risk"] = cross_val_predict(model, X, y, cv=5, method="predict_proba")[:, 1]
auc = round(float(roc_auc_score(y, df["risk"])), 3)

# 6) How early the model warns: High-risk students on day 30 who later withdrew
flagged = df[(df.risk >= 0.6) & (y == 1) & df.date_unregistration.notna()].copy()
flagged["lead"] = flagged.date_unregistration - PREDICTION_DAY


def warning_signs(r):
    signs = []
    if r.clicks_30 == 0:
        signs.append("No platform activity")
    elif r.active_days_30 <= 2:
        signs.append(f"Only {int(r.active_days_30)} active days")
    if r.assessments_30 == 0:
        signs.append("No assignment submitted")
    elif r.avg_score_30 < 50:
        signs.append("Low early score")
    if r.studied_credits > 120:
        signs.append(f"Heavy load: {int(r.studied_credits)} credits")
    if r.num_of_prev_attempts > 0:
        signs.append("Repeat attempt")
    return signs


pool = flagged[flagged.date_unregistration.between(90, 120) & (flagged.clicks_30 >= 5)
               & flagged.active_days_30.between(2, 5) & (flagged.assessments_30 == 0)]
if pool.empty:
    pool = flagged[flagged.lead.between(45, 100)]
st = pool.sort_values(["risk", "student_key"], ascending=[False, True]).iloc[0]
sk, ck, left_day = int(st.student_key), int(st.course_key), int(st.date_unregistration)
span_weeks = left_day // 7 + 4

me = read_sql(f"""SELECT activity_day / 7, SUM(sum_click) FROM dbo.Fact_VLE_Activity
                  WHERE student_key = {sk} AND course_key = {ck} AND activity_day >= 0
                  GROUP BY activity_day / 7""", ["week", "clicks"])
peers = read_sql(f"""
    SELECT v.activity_day / 7,
           1.0 * SUM(v.sum_click) / (SELECT COUNT(*) FROM dbo.Fact_Enrollment
                                     WHERE course_key = {ck} AND final_result IN ('PASS', 'DISTINCTION'))
    FROM dbo.Fact_VLE_Activity v
    JOIN dbo.Fact_Enrollment e ON e.student_key = v.student_key AND e.course_key = v.course_key
    WHERE v.course_key = {ck} AND e.final_result IN ('PASS', 'DISTINCTION') AND v.activity_day >= 0
    GROUP BY v.activity_day / 7""", ["week", "clicks"])
weeks = range(span_weeks)

data = {
    "enrollments": int(outcomes.n.sum()),
    "students": students,
    "outcomes": {r.result: int(r.n) for r in outcomes.itertuples()},
    "weekly": {g: [round(float(v), 2) for v in
                   weekly[weekly.grp == g].set_index("week").clicks.reindex(range(35), fill_value=0)]
               for g in ["passed", "failed", "withdrawn"]},
    "firstTask": {"submitted": rate(first_task.rename(columns={"submitted": "group"}), 1),
                  "missed": rate(first_task.rename(columns={"submitted": "group"}), 0)},
    "factors": {
        "credits": {"light": rate(credits, "light"), "heavy": rate(credits, "heavy")},
        "education": {"none": rate(education, "NO FORMAL QUALS"),
                      "postgrad": rate(education, "POST GRADUATE QUALIFICATION")},
        "imd": {"poorest": rate(imd, "0-10%"), "richest": rate(imd, "90-100%")},
        "region": {"low": {"name": region.sort_values("rate").iloc[0].group, **rate(region, region.sort_values("rate").iloc[0].group)},
                   "high": {"name": region.sort_values("rate").iloc[-1].group, **rate(region, region.sort_values("rate").iloc[-1].group)}},
        "attempts": {"first": rate(attempts, "first"), "repeat": rate(attempts, "repeat")},
    },
    "warning": {
        "day": PREDICTION_DAY,
        "auc": auc,
        "rows": int(len(df)),
        "withdrew": int(y.sum()),
        "flagged": int(len(flagged)),
        "medianLead": int(flagged.lead.median()),
        "student": {
            "course": f"{st.code_module} {st.code_presentation}",
            "credits": int(st.studied_credits),
            "repeat": bool(st.num_of_prev_attempts > 0),
            "risk": int(round(st.risk * 100)),
            "signs": warning_signs(st),
            "leftDay": left_day,
            "weekly": [int(v) for v in me.set_index("week").clicks.reindex(weeks, fill_value=0)],
            "peers": [round(float(v), 2) for v in peers.set_index("week").clicks.reindex(weeks, fill_value=0)],
        },
    },
}

OUT.write_text("window.STORY = " + json.dumps(data, ensure_ascii=False, indent=1) + ";\n", encoding="utf-8")
w = data["warning"]
print(f"Wrote {OUT.name}: {data['enrollments']} enrollments, model AUC {w['auc']}, "
      f"{w['flagged']} flagged withdrawers, median warning {w['medianLead']} days, story student {w['student']['course']}")
