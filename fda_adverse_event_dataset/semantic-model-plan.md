# FDA Human Drug Adverse Events (FAERS): Semantic Model Plan

This plan describes a Direct Lake semantic model on the Gold schema of `fda_adverse_events_lakehouse`. The model is the single place where metrics are defined. Consumers are added in this order:

1. **Power BI report**
2. **Fabric Data Agent**
3. **Rayfin app**

The design is deliberately simple:
- It uses Gold fact and dimension tables only.
- It has no aggregate tables, no disproportionality statistics (PRR/ROR), and no relative-date logic.
- Trends are by **calendar year**.
- Country is left out.

Inputs:

- [medallion-architecture-plan.md](./medallion-architecture-plan.md): the Gold design (§4) and the disclaimer (§8)
- [data-dictionary.html](./data-dictionary.html): column definitions and lineage
- Reviews of the live Gold data on 2026-12-13 and 2026-12-14. Their findings are listed in [§3](#3-gold-prerequisites).

---

## 1. Goals and design principles

| Goal | How the model meets it |
|---|---|
| **Cover the analysis areas in §2** | The model supports the categories of questions users ask, not a fixed list. The example questions are used to test it. |
| **One definition per metric** | Every metric is an explicit DAX measure. The report, the agent, and the app all query the model. |
| **Follow FAERS counting rules** | Measures count distinct reports. Drugs and reactions are linked only through the report. The `UNKNOWN` drug is left out of drug-level analysis. |
| **Simple** | 10 tables, single-direction relationships (except the small drug–class bridge), and about 30 measures |
| **Readable by AI** | Business-friendly names, short descriptions, synonyms, AI instructions, and verified answers |
| **Honest about the data** | Counts are never called risk or incidence, and answers state the limitations in §2.6. |

**Environment:**
- Workspace `hlsfdaadverseeventsdemowus001`
- F64 capacity `fabhlsiq002usw3`, West US 3
- Lakehouse `fda_adverse_events_lakehouse`, schema `gold`
- Data covers reports received from 2004 through **2026-09-30**, so **2026 is a partial year**.

---

## 2. Analysis areas

Each area lists what users can analyze, the main fields and measures, and example questions. Measures are defined in [§7](#7-measures).

### 2.1 Drug safety profile
- **What users can analyze:**
  - Which reactions are reported for a drug
  - How serious those reports are: death, hospitalization, life-threatening
  - What actions were taken with the drug
- **Fields and measures:**
  - Drug, Reaction, and the Seriousness flags
  - `[Suspect Drug Reports]`, `[Serious Reports]`, `[Death Reports]`, `[Hospitalization Reports]`
  - `[Serious %]` and `[Reaction Share %]`
- **Example questions:**
  - *Most common adverse events for a drug.*
  - *Serious events (death, hospitalization) reported with a medication.*

### 2.2 Trends by year
- **What users can analyze:**
  - Report volume by year for any drug, reaction, or class
  - Change from the previous year
  - Monthly patterns within each year
- **Fields and measures:**
  - Date (Year, Quarter, Month Name)
  - `[Reports Prior Year]`, `[Reports YoY Change]`, `[Reports YoY %]`
- **Example questions:**
  - *Has reporting for a drug increased over time?*
  - *Top adverse events in 2025.*
  - *Drugs with the largest increase in reports from 2024 to 2025.*
  - *Monthly or seasonal patterns.*

### 2.3 Patient demographics
- **What users can analyze:** reactions and seriousness by age group and sex.
- **Fields and measures:**
  - The existing **Age Group** column (0-17, 18-44, 45-64, 65-74, 75+, Unknown). **Elderly means 65-74 plus 75+.**
  - Patient Sex
  - `[Reaction Share %]`, `[Elderly Share %]`, `[Female Share %]`, `[Average Patient Age]`
- **Example questions:**
  - *Most common events in elderly patients taking a drug.*
  - *Differences between male and female patients.*
  - *Are certain age groups more affected?*

### 2.4 Co-medications and clinical context
- **What users can analyze:**
  - Other drugs listed on the same reports as a drug
  - The conditions those drugs treat, which stand in for comorbidities
  - Indications for the drug itself
- **Fields and measures:**
  - Co-medication, Co-medication Indication, and Indication
  - `[Co-medication Reports]`, `[Co-medication Share %]`, `[Serious %]`
- **Example questions:**
  - *Co-medications reported alongside serious events.*
  - *Conditions associated with more serious reports.*

### 2.5 Drug and class comparison
- **What users can analyze:**
  - Two or more drugs side by side, using shares rather than counts
  - How drugs rank within a therapeutic (pharmacologic) class
- **Fields and measures:**
  - Drug (multi-select) and Pharmacologic Class (EPC)
  - `[Suspect Drug Reports]`, `[Suspect Serious Reports]`, `[Serious %]`, `[Death %]`, `[Reaction Share %]`
- **Example questions:**
  - *Drug A vs Drug B.*
  - *Drugs in a class with the most serious reports.*

### 2.6 Limitations to state in answers
- **No risk or incidence.** FAERS has no count of the patients who took each drug.
- **Reported with, not caused by.** A report shows a drug and a reaction appeared together, not that one caused the other.
- **Receive date.** The date is when FDA received the report, not when the event happened. Monthly peaks in April, July, and October come from how companies submit reports, not from seasons.
- **2026 is partial.** It covers January to September. Questions are expected to name the years they compare, and answers that include 2026 should say it's partial.
- **Missing demographics.** 43% of reports have no age group, and 13% have no sex recorded.
- **No comorbidity field.** Co-medication indications stand in for it. Only about 44% of drug rows have a usable indication.
- **Approximate drug names.** Names come from simple rules (see the medallion plan §3.5), so the same drug can appear under more than one name.

---

## 3. Gold prerequisites

`nb_fda_02_gold_build` needs two P0 changes: the term cleanup ([§3.1](#31-p0-term-cleanup-specification)) and the co-medication tables ([§3.2](#32-p0-co-medication-tables)).

| Priority | Change | Why |
|---|---|---|
| **P0** | Clean indication and reaction terms (§3.1) | Indication and co-medication indication analysis. Today one condition can appear under several spellings, and placeholders rank at the top. |
| **P0** | Write two slim co-medication tables (§3.2): `gold.fact_report_comedication` and `gold.dim_comedication` | Direct Lake doesn't support two model tables reading the same Delta table (§4). |
| P1 | Add `class_type_name` to `dim_pharm_class`: Established Pharmacologic Class, Mechanism of Action, Physiologic Effect, Chemical Structure | Readable class types for users and the agent |
| P1 | Set implausible values to `NULL` in Silver: weight over 300 kg or equal to 0, age over 110 | Accurate demographic averages |
| P1 | Add the descriptions from §5 to the OneLake catalog | Better results for the agent and the app |
| P2 | Improve drug-name normalization: unify punctuation, remove route prefixes, and use RxNorm | Comparing drugs. Today 300,766 of 487,735 drugs appear only once. |

**Not used by the model:**
- `dim_country`, and the `occur_country_key` column on `fact_report`
- All `agg_*` tables

The remaining `agg_*` tables stay in Gold unchanged; the PRR/ROR table `agg_drug_reaction_signal` has been removed from the Gold notebook. `agg_drug_summary` and `agg_drug_reaction` serve as reference values for validation (§11).

### 3.1 P0 term cleanup specification

**Profile of the current values** (2026-12-14):
- `drug_indication` has 33,716 distinct values. Ignoring case leaves 21,372.
- Three placeholders cover about 17.6M of 78.3M rows: *"Product used for unknown indication"* (16.98M), *"Drug use for unknown indication"* (435K), and *"Ill-defined disorder"* (154K).
- 848,797 rows (483 distinct values) contain `^` where the source had an apostrophe, for example `CROHN^S DISEASE`.
- 307 `dim_reaction` terms have the same `^` problem.

**Rules,** applied in `nb_fda_02_gold_build` when it builds `fact_report_drug` and `dim_reaction`:

| Step | Rule | Example |
|---|---|---|
| 1 | Replace `^` with `'`, trim the value, and collapse repeated spaces | `CROHN^S DISEASE` → `CROHN'S DISEASE` |
| 2 | Set placeholders to `NULL`, matching without regard to case: `product used for unknown indication`, `drug use for unknown indication`, `ill-defined disorder` | Becomes `NULL` |
| 3 | Use one casing per term: group by `lower(value)` and keep the most common casing. Use the existing `most_frequent` helper, which `dim_reaction` already uses. | `RHEUMATOID ARTHRITIS` / `Rheumatoid arthritis` → whichever casing is more common |
| 4 | For reactions, apply step 1 to `reaction_pt` **before** hashing `reaction_key`, in both `dim_reaction` and `fact_report_reaction`. 216 of the 307 `^` terms already exist with an apostrophe, so this merges each pair into one reaction. | `Albright^s disease` + `Albright's disease` → one key, displayed `Albright's disease` |

**Implementation notes:**
- Build the indication lookup (`lower(clean value)` → display value, about 21K rows) once. Broadcast-join it to `fact_report_drug`. Keep the column name `drug_indication`.
- Keep medical terms that contain *unspecified* or *unknown*, such as `MALIGNANT NEOPLASM OF UNKNOWN PRIMARY SITE`. They're real MedDRA terms.
- `agg_drug_summary.top_indication` reads from the cleaned Gold column, so it benefits without further changes. Its existing filter for the unknown-indication placeholder becomes unnecessary but is harmless.
- Add these validation checks:
  - no `^` in `fact_report_drug.drug_indication` or `dim_reaction.reaction_pt`
  - no placeholder values remain
  - the number of distinct indications is about 21K
  - row counts are unchanged
- Update the `drug_indication` and `reaction_pt` entries in [data-dictionary.html](./data-dictionary.html).

### 3.2 P0 co-medication tables

Two new tables, written by `nb_fda_02_gold_build` **after** the term cleanup so that indications are already clean:

| Table | Columns | Rows | Built from |
|---|---|---|---|
| `gold.fact_report_comedication` | `report_key`, `drug_key`, `drug_role`, `drug_indication` | 78.3M | `gold.fact_report_drug`, using only these four columns |
| `gold.dim_comedication` | `drug_key`, `drug_name`, `brand_names`, `pharm_class_epc`, `is_unknown` | 487.7K | `gold.dim_drug` |

Notes:
- These are physical copies. The fact copy has 4 of the 9 columns, so it's much smaller than `fact_report_drug`. Write both with the same Gold profile: V-Order, optimize-write, and Z-order on `report_key` for the fact table.
- The two tables don't change any existing table. They're always rebuilt together with their sources.
- Add these validation checks:
  - row counts equal their source tables
  - `drug_key` is unique in `dim_comedication`
  - no `drug_key` in the fact table is missing from `dim_comedication`
- Add both tables to [data-dictionary.html](./data-dictionary.html) and to the medallion plan §4.1.

---

## 4. Storage, connection, and scope

| Decision | Choice |
|---|---|
| Storage mode | **Direct Lake on OneLake**. It reads the V-Ordered Gold Delta tables in place. |
| Connection | One shared expression using `AzureStorage.DataLake("https://onelake.dfs.fabric.microsoft.com/<workspaceId>/<lakehouseId>")`. Every table is an `entity` partition with `schemaName: gold`. The installer remaps the IDs. |
| Refresh | Turn on automatic framing (keep Direct Lake data up to date). Also add a semantic model refresh at the end of `pl_fda_one_time_build`. |
| Capacity (F64) | The largest table is `fact_report_drug`, with 78.3M rows. The slim `fact_report_comedication` table has the same row count but only 4 columns. Both are well within the F64 limit of 1.5B rows per table. Direct Lake loads only the columns that queries use, so co-medication data uses memory only when co-medication visuals or questions use it. |
| Model settings | `discourageImplicitMeasures = true`; auto date/time off; culture `en-US`; Q&A on |

| Model table | Gold source | Role | Rows | Visible |
|---|---|---|---|---|
| **Safety Report** | `fact_report` | Main fact table; one row per report | 21.05M | Yes |
| **Report Drug** | `fact_report_drug` | One row per report × drug | 78.3M | Yes |
| **Report Reaction** | `fact_report_reaction` | One row per report × reaction | 63.2M | Yes |
| **Report Co-medication** | `fact_report_comedication` (P0, §3.2) | The other drugs on each report | 78.3M | Only Co-medication Role and Co-medication Indication are visible |
| **Date** | `dim_date` | Date table | 14.6K | Yes |
| **Drug** | `dim_drug` | The drug being analyzed | 487.7K | Yes |
| **Co-medication** | `dim_comedication` (P0, §3.2) | Other drugs on the same report | 487.7K | Yes |
| **Reaction** | `dim_reaction` | MedDRA Preferred Term (the standard medical term for the adverse event) | 25.4K | Yes |
| **Pharmacologic Class** | `dim_pharm_class` | Therapeutic class | 1.1K | Yes |
| **Drug Class Bridge** | `bridge_drug_pharm_class` | Many-to-many link between drugs and classes | 7.6K | Hidden |

**Why co-medication has its own tables:** a co-medication question needs two independent drug filters on the same report: "drug X is a suspect" and "list the *other* drugs." With only one Drug table, selecting drug X hides every other drug. Power BI's standard pattern for this is a *role-playing dimension*: a second copy of the drug dimension with its own relationships.

The pattern used here has been checked against best practices:

| Check | Result |
|---|---|
| Can two model tables read the same Delta table? | **No.** The [Direct Lake limitations](https://learn.microsoft.com/fabric/fundamentals/direct-lake-overview#considerations-and-limitations) state that adding multiple tables from the same source table isn't supported in Power BI Desktop or web modeling. Some XMLA tools can create it, but **Edit tables and refresh then fail with an error**. The plan therefore uses separate Gold tables (§3.2). |
| Role-playing dimension | Yes. Microsoft star-schema guidance recommends a duplicate dimension table when two roles must filter at the same time. Inactive relationships with `USERELATIONSHIP` can't apply both filters at once. |
| Is the filter path ambiguous? | No. Drug and Co-medication each filter only their own line table, all line tables meet at Safety Report, and the model relationships are single-direction. |
| Is a drug excluded from its own co-medications? | Yes, inside `[Reports]` (§7.1). Without this, filtering a Co-medication Indication would match the suspect drug's own row. For example, rheumatoid arthritis is adalimumab's own indication. |
| Performance | The co-medication cross-filter runs only when the Co-medication tables are filtered (§7.1). Other queries don't pay for it. |
| AI clarity | Two drug tables could confuse Copilot or the agent. The Co-medication descriptions start with "Other drugs on the same report", and the AI instructions route drug questions to **Drug**. |

Confirm this works during the build. If it doesn't, write a slim `gold.fact_report_comedication` table (`report_key`, `drug_key`, `drug_role`, `drug_indication`).

---

## 5. Table and column design

Conventions:
- Names use readable words with spaces.
- Keys are `Int64`, hidden, and not summarized.
- Numeric columns that measures aggregate are hidden.
- Every visible object has a description of 200 characters or fewer that starts with how to use it.
- Gold `float` columns are `Double` in Direct Lake. They stay hidden and are shown only through formatted measures.

### Safety Report (`fact_report`)
"One row per FAERS safety report (case). Use [Reports] or [Suspect Drug Reports] to count cases. Date is the FDA receive date."

| Column | Settings |
|---|---|
| Report Key, Receive Date Key | Hidden; relationship keys |
| Safety Report ID (`safetyreport_id`) | Visible, used only on the Report Detail page. It's the largest column in the model (21M unique values), but Direct Lake loads it only when Report Detail is used. Left out of the AI schema. Not summarized. |
| Report Type, Reporter Qualification, Is HCP Reported | Folder **Reporter** |
| Age Group | Folder **Patient**. Description: "0-17, 18-44, 45-64, 65-74, 75+, Unknown. Elderly = 65-74 and 75+." The values already sort correctly as text. |
| Patient Sex | Folder **Patient** |
| Is Serious, Is Death, Is Life Threatening, Is Hospitalization, Is Disabling, Is Congenital Anomaly, Is Other Serious, Has Fatal Reaction | Folder **Seriousness** |
| Patient Age Years, Patient Weight Kg, Drug Count, Suspect Drug Count, Reaction Count | Hidden; used by measures |
| **Not included** | `occur_country_key`, `receive_date` (use **Date**), `sender_type`, `is_expedited` |

### Report Drug (`fact_report_drug`)
"One row per drug on a report. Drug Role shows whether the drug is a suspect or a co-medication. Indication is the reported reason for use."

| Column | Settings |
|---|---|
| Report Key, Drug Key | Hidden |
| Drug Role, Is Suspect, Route, Action Taken, Rechallenge | Visible |
| Indication (`drug_indication`) | Visible. Cleaned in P0. |
| **Not included** | `drug_seq` |

### Report Co-medication (`fact_report_comedication`)
"Other drugs on the same report as the selected Drug. Use for co-medication and comorbidity questions, not for the drug itself."

| Column | Settings |
|---|---|
| Report Key, Drug Key | Hidden |
| Co-medication Role (`drug_role`) | Visible |
| Co-medication Indication (`drug_indication`) | Visible. A condition the patient had, used as a stand-in for comorbidity. |
| **Not included** | None; the Gold table has only these four columns |

### Report Reaction (`fact_report_reaction`)
"One row per reaction on a report. Reactions are linked to the report, not to a specific drug."

| Column | Settings |
|---|---|
| Report Key, Reaction Key | Hidden |
| Reaction Outcome, Is Fatal Outcome | Visible |
| **Not included** | `reaction_seq` |

### Date (`dim_date`)
- **Date table:** mark it as the date table on **Date**, with data category Time.
- **Visible:** Date (shown as the report receive date on Report Detail), Year, Quarter, Year Quarter, Month, Month Name, Year Month, and Month Start Date.
- **Hidden:** Date Key.
- **Not included:** Day of Week and Month Short.
- **Sort order:** Month Name sorts by Month.
- **Not summarized:** Year, Quarter, and Month.
- **Hierarchy:** Calendar → Year › Quarter › Month Name.

### Drug (`dim_drug`) and Co-medication (`dim_comedication`)
| Column | Drug | Co-medication |
|---|---|---|
| Drug Key | Hidden | Hidden |
| Drug Name | **Default label** | Renamed **Co-medication Name**; default label |
| Brand Names | Visible. Search by brand here. | Visible |
| Pharmacologic Class EPC | Visible. Each drug's single main class. | Visible |
| Product Type | Visible | Not in the Gold table |
| Is Unknown | Visible. Measures exclude it. | Visible |

The Co-medication table description: "Other drugs on the same report as the selected Drug. For questions about a drug itself, use Drug."

### Reaction (`dim_reaction`)
- **Visible:** Reaction (`reaction_pt`), the default label. Its description: "MedDRA Preferred Term for the adverse event (side effect)."
- **Hidden:** Reaction Key.

### Pharmacologic Class and Drug Class Bridge
- **Pharmacologic Class:** Pharmacologic Class (default label), Class Type, and Class Type Name (P1). The hierarchy is Class Type Name › Pharmacologic Class.
- **Drug Class Bridge:** hidden.

---

## 6. Relationships and filter flow

| From (many) | To (one) | Key | Cross-filter |
|---|---|---|---|
| Safety Report | Date | Receive Date Key → Date Key | Single |
| Report Drug | Safety Report | Report Key | Single (turned on in both directions inside measures) |
| Report Drug | Drug | Drug Key | Single |
| Report Co-medication | Safety Report | Report Key | Single (turned on in both directions inside measures) |
| Report Co-medication | Co-medication | Drug Key | Single |
| Report Reaction | Safety Report | Report Key | Single (turned on in both directions inside measures) |
| Report Reaction | Reaction | Reaction Key | Single |
| Drug Class Bridge | Pharmacologic Class | Pharm Class Key | Single |
| Drug Class Bridge | Drug | Drug Key | **Both** (the bridge has only 7.6K rows) |

**Safety Report** is the hub. A filter on **Drug**, **Co-medication**, or **Reaction** reaches the report through its line table. It reaches the other line tables through the base measure `[Reports]`, which turns on both-way filtering for those relationships.

Every count is built on `[Reports]`, so the report, the agent, and the app all get the same answer. The model relationships stay single-direction, which keeps queries fast and avoids ambiguous filter paths for the agent.

---

## 7. Measures

Each measure has a format string, a display folder, and a description. The DAX below is a sketch. Check it against §11 before release.

### 7.1 Volume and seriousness (table **Safety Report**)

```dax
Reports =
IF (
    ISCROSSFILTERED ( 'Report Co-medication' ),
    -- Co-medication path: also link the co-medication lines, and never count the selected drug as its own co-medication
    VAR _drugSelected = ISFILTERED ( 'Drug'[Drug Name] ) || ISFILTERED ( 'Drug'[Brand Names] )
    VAR _drugs = VALUES ( 'Drug'[Drug Key] )
    RETURN
        CALCULATE (
            COUNTROWS ( 'Safety Report' ),
            CROSSFILTER ( 'Report Drug'[Report Key], 'Safety Report'[Report Key], BOTH ),
            CROSSFILTER ( 'Report Co-medication'[Report Key], 'Safety Report'[Report Key], BOTH ),
            CROSSFILTER ( 'Report Reaction'[Report Key], 'Safety Report'[Report Key], BOTH ),
            KEEPFILTERS ( FILTER ( ALL ( 'Co-medication'[Drug Key] ),
                NOT _drugSelected || NOT ( 'Co-medication'[Drug Key] IN _drugs ) ) )
        ),
    -- Default path: no co-medication filter, so skip that cross-filter
    CALCULATE (
        COUNTROWS ( 'Safety Report' ),
        CROSSFILTER ( 'Report Drug'[Report Key], 'Safety Report'[Report Key], BOTH ),
        CROSSFILTER ( 'Report Reaction'[Report Key], 'Safety Report'[Report Key], BOTH )
    )
)
// Distinct safety reports matching all filters. For a drug, prefer [Suspect Drug Reports].  #,##0
```

Notes on `[Reports]`:
- The self-exclusion applies only when a drug is selected **by name or brand**, through a slicer, a drill-through, or a visual row. It doesn't apply to the `Is Unknown` page filter or to a class filter, which would otherwise exclude every drug.
- `Drug Key` is the same hash in `dim_drug` and `dim_comedication`, so the keys can be compared directly.

```dax
Suspect Drug Reports =
CALCULATE ( [Reports], KEEPFILTERS ( 'Report Drug'[Is Suspect] = TRUE () ), KEEPFILTERS ( 'Drug'[Is Unknown] = FALSE () ) )
// Default count for any drug question: reports where the filtered drug is a suspect.  #,##0

Serious Reports         = CALCULATE ( [Reports], KEEPFILTERS ( 'Safety Report'[Is Serious] = TRUE () ) )
Death Reports, Hospitalization Reports, Life Threatening Reports, Fatal Outcome Reports   // same pattern
Suspect Serious Reports = CALCULATE ( [Suspect Drug Reports], KEEPFILTERS ( 'Safety Report'[Is Serious] = TRUE () ) )
Suspect Death Reports, Suspect Hospitalization Reports                                     // same pattern
Serious %               = DIVIDE ( [Serious Reports], [Reports] )                          // 0.0%
Death %, Hospitalization %                                                                 // same pattern
```

### 7.2 Shares and demographics (folder **Comparison**)

```dax
Reaction Share % =
DIVIDE ( [Suspect Drug Reports], CALCULATE ( [Suspect Drug Reports], REMOVEFILTERS ( 'Reaction' ) ) )
// Of the drug's reports in the current context (year, sex, age group), the share that list this reaction.
// Use to compare drugs, sexes or age groups fairly.  0.0%

Elderly Share % =
DIVIDE (
    CALCULATE ( [Reports], KEEPFILTERS ( 'Safety Report'[Age Group] IN { "65-74", "75+" } ) ),
    CALCULATE ( [Reports], KEEPFILTERS ( 'Safety Report'[Age Group] <> "Unknown" ) )
)
// Share of reports with known age that are for patients 65 or older.  0.0%

Female Share %  = DIVIDE ( CALCULATE ( [Reports], KEEPFILTERS ( 'Safety Report'[Patient Sex] = "Female" ) ),
                           CALCULATE ( [Reports], KEEPFILTERS ( 'Safety Report'[Patient Sex] IN { "Female", "Male" } ) ) )
// Share of reports with known sex that are for female patients.  0.0%

Average Patient Age = average of 'Safety Report'[Patient Age Years], using the same two code paths as [Reports]   // 0.0
```

### 7.3 Trends by year (folder **Trend**)

```dax
Reports Prior Year = CALCULATE ( [Reports], SAMEPERIODLASTYEAR ( 'Date'[Date] ) )
Reports YoY Change = IF ( NOT ISBLANK ( [Reports Prior Year] ), [Reports] - [Reports Prior Year] )
Reports YoY %      = DIVIDE ( [Reports YoY Change], [Reports Prior Year] )
Suspect Drug Reports Prior Year, Suspect Drug Reports YoY Change, Suspect Drug Reports YoY %   // same pattern on [Suspect Drug Reports]
Latest Receive Date = CALCULATE ( MAX ( 'Safety Report'[Receive Date] ), REMOVEFILTERS () )    // shows 2026-09-30, so users know 2026 is partial
```

### 7.4 Co-medication (folder **Co-medication**)

```dax
Co-medication Reports =
CALCULATE ( [Suspect Drug Reports], KEEPFILTERS ( 'Co-medication'[Is Unknown] = FALSE () ) )
// Reports where the filtered drug is a suspect and this other drug is also listed.
// [Reports] already excludes the selected drug from its own co-medications.  #,##0

Co-medication Share % = DIVIDE ( [Co-medication Reports], CALCULATE ( [Suspect Drug Reports], REMOVEFILTERS ( 'Co-medication' ) ) )
// Share of the drug's reports that also list this co-medication.  0.0%
```

Every measure goes through `[Reports]`, so `[Serious %]` by **Co-medication Indication** also excludes the selected drug's own indication. For example, with adalimumab selected, "Rheumatoid arthritis" counts only reports where *another* drug was taken for it. That matches the SQL in the comorbidity example (adalimumab + rheumatoid arthritis: 73,964 reports, 76.1% serious).

**Added during the build:**
- **`[Suspect Serious %]`, `[Suspect Death %]`, `[Suspect Hospitalization %]`:** for a single drug, `[Serious %]` counts every report that lists the drug in any role. The suspect versions match `agg_drug_summary` (adalimumab: 50.8%). Agent instructions should route drug-level percentages to them.
- **`[Average Monthly Reports]`:** used for the month-pattern chart.

**Deployed model:** `FDA Adverse Events` (`4373eb4a-6f1a-4167-82ec-cb501d84eaf3`). All 30 measures evaluate without errors, and every check in §11 reconciles with SQL. Typical warm query times are 1–6 seconds.

`Latest Receive Date` reads `Receive Date`, which is otherwise hidden. Include it hidden for this measure only.

---

## 8. Power BI report (first consumer)

The report has four regular pages and two hidden drill-through pages.

| Page | Areas | Content |
|---|---|---|
| **Overview & Trends** | §2.2 | **Filters:** a Year slicer that defaults to **2025**, the latest complete year. **Cards:** Reports, Serious %, Death Reports, Reports YoY %, and Latest Receive Date. **Visuals:** Reports and Serious Reports by year; a Year × Month Name heatmap; the top 10 reactions and top 10 suspect drugs for the selected year; and drugs ranked by Suspect Drug Reports YoY Change, which compares the selected year with the year before. |
| **Drug Safety Profile** | §2.1, §2.3, §2.4 | **Filters:** the drill-through filter on Drug Name (default ADALIMUMAB; change it in the filter pane) and an Age Group slicer. A drug slicer is not used, because it would combine with the drill-through filter and blank the page when you drill to a different drug. **Cards:** Reports, Serious %, Death %, Hospitalization %, Elderly Share %, and Female Share %. **Visuals:** suspect reports by year; the most reported reactions; reports and Reaction Share % by age group (select a reaction to compare); the top co-medications in serious reports; Serious % by co-medication indication; and the top indications. |
| **Drug Comparison** | §2.5 | **Filters:** a multi-select drug slicer and a Pharmacologic Class (EPC) slicer. **Visuals:** a side-by-side matrix with Drug on columns showing Suspect Drug Reports, Serious %, Death %, and Elderly Share %; the top reactions by Reaction Share % for each drug; and a drug ranking within the selected class by Suspect Serious Reports. |
| **About the Data** | §2.6 | A static text page with no data visuals. It explains: **source and coverage** (openFDA FAERS bulk files, reports received 2004 to 2026-09-30, 21.05M reports, 2026 partial); **how to read the numbers** (a report, a suspect drug, a serious report, "reported with" rather than "caused by", and why the report compares shares); the **limitations** in §2.6; a **summary of the drug-naming rules**; a **glossary** (Suspect Drug Reports, Reaction Share %, Elderly, Co-medication, Indication, Pharmacologic Class); and links to the data dictionary and openFDA. The disclaimer text is the same one used in the Data Agent instructions and the Rayfin app footer. |

The drug pages have page filters `Drug[Is Unknown] = FALSE` and `Report Drug[Is Suspect] = TRUE`. With the suspect filter, every card and percentage on those pages is suspect-based.

**Drill-through targets:**

| Target | Opened from | Drill-through field | Content |
|---|---|---|---|
| **Drug Safety Profile** (the regular page above) | Any visual showing Drug Name: top drugs, YoY ranking, class ranking, the comparison matrix, or the Reaction page's top drugs | `Drug[Drug Name]` | The same page, filtered to the drug. It also opens normally from the drug slicer. Year and Age Group filters carry over. |
| **Reaction** (hidden page) | Any visual showing Reaction: top reactions on Overview, Drug Safety Profile, or Drug Comparison | `Reaction[Reaction]` | **Cards:** Reports, Serious %, Death %, Fatal Outcome Reports. **Visuals:** Reports by year; the top 15 suspect drugs reported with the reaction, with each drug's Reaction Share %; Age Group × Patient Sex; and the Reaction Outcome mix. |
| **Report Detail** (hidden page) | Any visual showing Reaction, with drug and year context carried over | `Reaction[Reaction]` (default *Injection site pain*) | **Visuals:** cards for Reports, Serious % and Death %; a report list with one row per report (Safety Report ID, Date, Report Type, Reporter Qualification, Patient Sex, Age Group, seriousness flags), newest first; and "Other drugs on the selected report" (co-medication role, indication and name). Power BI loads the list in pages of rows as you scroll, so no fixed 500-row cap was added. |

Turn on "Keep all filters" for drill-through so that the Year slicer and other page filters carry over. Each drill-through page has a back button.

---

## 9. AI readiness and Data Agent (second consumer)

### 9.1 Synonyms (configured in Prep data for AI)
| Object | Synonyms |
|---|---|
| Reports, Suspect Drug Reports | cases, adverse event reports, safety reports, ICSRs |
| Drug | medication, medicine, product, generic name, substance |
| Brand Names | brand, trade name |
| Reaction | adverse event, side effect, AE, ADR, symptom, preferred term |
| Serious Reports | serious adverse events, SAE |
| Co-medication | concomitant medication, other drugs, co-prescribed drug |
| Indication, Co-medication Indication | condition, diagnosis, reason for use, comorbidity |
| Pharmacologic Class | therapeutic class, drug class, EPC |
| Age Group | age, age band; elderly, seniors, older adults = 65-74 and 75+; children, pediatric = 0-17 |
| Reports YoY Change | increase, growth, change from prior year |

### 9.2 AI data schema
**Expose:**
- Visible dimensions
- The measures in §7
- The descriptive columns on the line tables: Drug Role, Indication, Co-medication Indication, Reaction Outcome, Action Taken, Rechallenge, and Route

**Exclude:**
- Safety Report ID
- All hidden columns
- Drug Class Bridge

### 9.3 Draft AI instructions (configured by the user; under 10,000 characters)

```text
FAERS: voluntary, unvalidated adverse event reports received by FDA, 2004 to 2026-09-30. 2026 is a partial year (Jan–Sep).
Counting
- For any question about a drug, use [Suspect Drug Reports]. Use [Reports] for overall volume.
- To compare drugs, sexes or age groups, use shares: [Reaction Share %], [Serious %], [Death %], [Elderly Share %],
  [Female Share %]. Don't compare raw counts between drugs.
- Exclude Drug[Is Unknown] = TRUE from drug rankings.
Definitions
- Elderly = Safety Report[Age Group] in "65-74", "75+". Children = "0-17".
- Trends are by calendar year (Date[Year]). Compare the years the user names, using the YoY measures.
  If an answer includes 2026, say it covers Jan–Sep only.
- Therapeutic class = Pharmacologic Class with Class Type = "EPC".
- Brand names (e.g. Humira): match Drug[Brand Names] containing the brand, or the generic Drug Name.
- Co-medications = Co-medication with [Co-medication Reports]. Comorbidities = Co-medication Indication.
Wording
- Say "reported with", never "caused by". Never call counts risk, rate or incidence.
- For monthly or seasonal questions, note the date is FDA receive date and quarter-start peaks reflect submission cycles.
- For demographic questions, note ~43% of reports lack age group and ~13% lack sex.
- Country or regional questions: say country isn't included in this model.
```

### 9.4 Verified answers (configured by the user)
1. The top 15 reactions for a selected drug, with Reaction Share %
2. Serious, death, and hospitalization reports for a selected drug, by year
3. The top 10 reactions in a selected year
4. The drugs with the largest increase in reports from 2024 to 2025
5. The drugs with the most serious reports in a selected therapeutic class

### 9.5 Data Agent setup
- **Data source:** the semantic model only.
- **Agent instructions:** answer drug safety reporting questions and state the limitations in §2.6. Decline to give clinical advice.
- **Evaluation set:** about 30 questions across the five areas in §2, phrased in several ways. Check the expected answers with SQL on Gold, and run the set again after every change to the model.

---

## 10. Rayfin app (third consumer)

| App feature | Source |
|---|---|
| Drug and reaction profiles, trends, comparisons | **Semantic model** through the Power BI `executeQueries` REST API (DAX), using the same measures as the report and agent |
| Drug name type-ahead and brand search | **SQL analytics endpoint** on `gold.dim_drug` |
| Footer | The disclaimer (medallion plan §8) and the limitations in §2.6 |

Model object names are a contract with the app. Renaming any of them is a breaking change.

---

## 11. Build, deploy, and validate

1. **Gold P0 changes:** apply the term cleanup (§3.1), write the co-medication tables (§3.2), rerun `nb_fda_02_gold_build`, and update [data-dictionary.html](./data-dictionary.html).
2. **Build the model** with the Power BI Modeling MCP in one pass: the shared expression, then tables and columns, then relationships, then measures, then hierarchies and descriptions. Name it **FDA Adverse Events** and deploy it to `hlsfdaadverseeventsdemowus001`.
3. **Store it as PBIP/TMDL** in `fda_adverse_event_dataset/workspace/`. Add it to `install-manifest.json` so `nb_fda_install` remaps the IDs.
4. **Reconcile with SQL on Gold:**

| Check | Expected |
|---|---|
| `[Reports]` with no filters | 21,052,346 |
| `[Serious Reports]` | 12,062,838 |
| `[Reports]` by year | 2024: 1,319,106; 2025: 1,307,794; 2026 (Jan–Sep): 1,035,214 |
| `[Reports]` by Patient Sex | Female 11,091,381; Male 7,275,457; Unknown 2,685,508 |
| `[Reports]` for Age Group 65-74 plus 75+ | 4,386,804 |
| `[Suspect Drug Reports]` per drug, all time | Equals `gold.agg_drug_summary.reports` (`all_time`) |
| `[Suspect Drug Reports]` per drug × reaction | Equals `gold.agg_drug_reaction.reports` (`all_time`, where reports ≥ 3) |
| `[Co-medication Reports]` for one drug pair | Equals a SQL distinct count of reports with both drugs. For example, adalimumab as suspect with methotrexate in serious reports: 79,796. |
| `[Reports]` for adalimumab × Co-medication Indication "Rheumatoid arthritis" | 73,964 reports, 76.1% serious. Adalimumab's own indication must be excluded. |
| `[Reports]` for adalimumab with no co-medication filter | Unchanged whether or not the co-medication tables exist in the model, which confirms the default path is used |

5. **Performance:** report visuals should load in under 3 seconds on F64. `[Reports]` already skips the co-medication cross-filter unless co-medication tables are filtered. If co-medication visuals are still slow, use `TREATAS` on Report Key instead of `CROSSFILTER` in that path.
6. **AI readiness:** the user applies the configuration in §9. Then run the evaluation set.
7. **Build the report:** create the pages in §8 and store them as PBIR next to the model.

---

## 12. Open decisions

| Decision | Default in this plan |
|---|---|
| Default year on report pages | 2025, the latest complete year. The YoY measures compare it with 2024. |
| Whether to add a MedDRA System Organ Class hierarchy for reactions | No; it requires a MedDRA license |
| Whether row-level security is needed | No; openFDA data is public |
