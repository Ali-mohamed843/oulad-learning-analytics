# EduInsight: OULAD Education BI Project

**Who withdraws, and can we see it early?**

This is an end-to-end Business Intelligence project on the Open University Learning Analytics Dataset (OULAD). Almost one enrollment in three ends in withdrawal. The project:

- explains who withdraws and why;
- predicts which students are at risk;
- turns the prediction into an early-warning tool for student advisors.

**Power BI Course · Group 23 · Education domain**

**Stack:** SSIS (ETL), SQL Server (galaxy schema), Power BI (DAX dashboard), Python / scikit-learn (machine learning)

---

## Pipeline

```
7 raw CSV files ──► SSIS (clean + load) ──► stg tables ──► Build Star Schema ──► dbo galaxy schema
                                                                                   │
                                     Power BI dashboard ◄──────────────────────────┤
                                                ▲                                  │
                                                └── Fact_Withdrawal_Risk ◄── ML notebooks
```

Run order after any data change: **SSIS → ML notebooks → Power BI Refresh**.

---

## Folder structure

| Folder | Contents |
|---|---|
| `01_Dataset/Uncleaned` | The 7 raw OULAD CSV files (dirty on purpose) |
| `02_SSIS/edu` | SSIS project (`edu.slnx`), package `EDU_Staging.dtsx`, project parameter `DataFolder` |
| `03_SQL_Server` | `01_Create_Database_and_Staging_Tables.sql`, `Create_Star_Schema_Tables.sql` |
| `04_PowerBI` | `OULAD_Dashboard.pbix` (4 pages) |
| `05_Machine_Learning` | `OULAD_Withdrawal_Prediction.ipynb`, `OULAD_Withdrawal_Prediction_Bonus.ipynb`, their CSV outputs, `requirements.txt` |
| `06_Documentation` | `OULAD_Project_Report.pdf` (full project report) |
| `07_Data_Story` | `index.html` (scrolling data story), `data.js`, `build_data.py` |

---

## 1. Data

There are 7 CSV files: courses, student info, registrations, assessments, assessment submissions, learning-platform materials (VLE) and daily clicks per student per material. Together they hold 752,147 raw rows.

The raw files contain these problems:

- blanks;
- numbers written as text (`"two"`, `"60 credits"`, `"-22 days"`);
- `"unknown"` and `"?"` values;
- duplicate rows;
- impossible negative values.

## 2. ETL with SSIS

The package is `EDU_Staging.dtsx`. It runs in this order:

1. **Truncate staging:** every run starts clean.
2. **7 Data Flows,** one per file. Each one runs Flat File Source → Derived Column (trim, upper case, text to number) → Sort (remove duplicates) → Conditional Split (bad rows go to `stg.Reject_*`) → OLE DB Destination (`stg.*`).
3. **Build Star Schema** (Execute SQL Task): one T-SQL transaction that loads the dimensions and then the facts. It checks the row counts and rolls back if any check fails.

The `DataFolder` project parameter holds the path to the CSV files. To run on another PC, change only this value.

**Cleaning rules**

| Problem | Rule |
|---|---|
| `"two"`, `"60 credits"`, `"-22 days"` | converted to 2, 60, -22 |
| Missing or impossible number | `NULL`: values are never invented |
| Missing text (region, imd_band, ...) | `UNKNOWN` |
| Missing key (no student id) | row rejected to `stg.Reject_*` |
| Duplicates | removed |
| Ghost students (activity without enrollment) | removed |

## 3. Galaxy schema (SQL Server, database `Education`)

The model is a **galaxy schema** (also called a fact constellation): 4 fact tables at different grains share the same dimensions (`Dim_Student`, `Dim_Course`). Each fact with its dimensions is a star. Dimensions link only to facts, and no dimension links to another dimension. There are 10 foreign keys, all from a fact to a dimension.

| Table | Type | One row = | Rows |
|---|---|---|---|
| `Dim_Student` | Dimension | one student | 28,656 |
| `Dim_Course` | Dimension | one course in one term | 22 |
| `Dim_Assessment` | Dimension | one assessment (TMA / CMA / Exam) | 206 |
| `Dim_Activity` | Dimension | one learning-platform material | 6,364 |
| `Fact_Enrollment` | Fact | one student in one course | 32,430 |
| `Fact_Assessment` | Fact | one submission | 173,233 |
| `Fact_VLE_Activity` | Fact | one student, one material, one day | 473,644 |
| `Fact_Withdrawal_Risk` | Fact (ML output) | one risk score per enrollment still active on day 30 | 27,234 |

## 4. Power BI dashboard

- The dashboard imports the tables from `localhost` / `Education`.
- All relationships are one-to-many and single direction.
- 28 DAX measures, each stored on the fact table it summarises.
- The module and presentation slicers are synced across all pages.

| Page | Answers |
|---|---|
| **Overview** | 28,656 students, 32,430 enrollments, 47.21% pass rate, 31.17% withdrawal rate. Withdrawal by module, by term and by final result. |
| **Who Withdraws** | Withdrawal by age, education, deprivation (IMD), disability and region. |
| **Engagement** | Clicks vs final result, activity types, assessment scores, late submissions, clicks vs score. |
| **Early Warning** | Advisor action list of the highest-risk students with their warning signs, plus what-if slicers for advisor capacity, success rate and tuition fee. |

## 5. Machine Learning

There are two notebooks in `05_Machine_Learning`. Both read their data from SQL Server and save their results to SQL Server.

**`OULAD_Withdrawal_Prediction.ipynb`**

- Predicts `is_withdrawn` for all 32,430 enrollments using profile, study load and whole-course activity (total clicks, submissions, average score).
- Compares Logistic Regression with a Decision Tree.
- Saves `student_withdrawal_predictions.csv` and writes `dbo.Fact_Withdrawal_Risk`.

**`OULAD_Withdrawal_Prediction_Bonus.ipynb`: day-30 early warning**

- **Goal:** predict `is_withdrawn` for the 27,234 students still registered on day 30 of the course.
- **No data leakage:** only information known by day 30 is used: profile, study load, first-30-day clicks, active days, early submissions and early scores.
- **Method:** stratified 80/20 split, median imputation fitted on the training set, balanced class weights, Logistic Regression compared with a Decision Tree.
- **Result:** Logistic Regression wins, with ROC-AUC 0.695 and recall 64%.

| Risk level | Actual withdrawal rate |
|---|---|
| Low | 9.0% |
| Medium | 17.2% |
| High | 34.7% |

- **Output:** risk score, risk level and warning signs for every student still registered on day 30. They are written to `dbo.Fact_Withdrawal_Risk` (6,128 High risk) and feed the Early Warning page. Test-set predictions are saved to `withdrawal_predictions.csv`.
- **Business meaning:** calling the top 1,000 students on the list reaches 502 real withdrawers; a random list reaches 181 (2.8 times better). At a 20% success rate and £2,500 per enrollment, that protects about £251,000 in tuition.

Run the Bonus notebook last, because both notebooks write `dbo.Fact_Withdrawal_Risk` and the dashboard uses the day-30 results.

## 6. Data story

`07_Data_Story/index.html` is a scrolling web page that tells the project's story with the real numbers. Open it in a browser. `build_data.py` regenerates `data.js` from SQL Server.

---

## How to run

**Requirements**

- SQL Server 2022 (Developer or Express) and SSMS.
- Visual Studio 2022 with the SQL Server Integration Services Projects extension.
- Power BI Desktop.
- Python 3.11 or later with the packages in `05_Machine_Learning/requirements.txt`.
- ODBC Driver 17 or 18 for SQL Server.

**Steps**

1. In SSMS, run `03_SQL_Server/01_Create_Database_and_Staging_Tables.sql`, then `03_SQL_Server/Create_Star_Schema_Tables.sql`.
2. Open `02_SSIS/edu/edu.slnx` in Visual Studio. Set the `DataFolder` parameter to your `01_Dataset/Uncleaned` folder, open `EDU_Staging.dtsx` and press Start. Every task must turn green.
3. In `05_Machine_Learning`, run `pip install -r requirements.txt`. Then click Run All in `OULAD_Withdrawal_Prediction.ipynb`, and after it in `OULAD_Withdrawal_Prediction_Bonus.ipynb`.
4. Open `04_PowerBI/OULAD_Dashboard.pbix` and click Refresh.
5. Open `07_Data_Story/index.html` in a browser.

---

## Team (Group 23)

| # | Name | ID |
|---|---|---|
| 1 | Ali Mohamed Elsayed Abbas | 212400614 |
| 2 | Ahmed Mohamed Soliman Abdelnaby | 212400085 |
| 3 | Shahd Magdy Abdelwahed Elghandour | 212400961 |
| 4 | Shorouk Ahmed Ramadan Ali | 212400519 |
| 5 | Jana Mohamed Belal Rashwan | 212401488 |
| 6 | Raghad Ehab Mahmoud Mohamed | 212401503 |

**Data source:** Kuzilek J., Hlosta M., Zdrahal Z. *Open University Learning Analytics dataset.* Scientific Data 4, 170171 (2017). Available from the UCI Machine Learning Repository.
