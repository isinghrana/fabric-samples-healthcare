# FDA Human Drug Adverse Events (FAERS) – Data Dictionary & Lineage

Workspace **hlsfdaadverseeventsdemowus001** · Lakehouse **fda_adverse_events_lakehouse** · Silver and Gold schemas · Generated from the notebooks and `medallion-architecture-plan.md`

## Contents

- **Overview:** [Architecture & flow](#overview), [Source (Bronze)](#source), [Relationships](#relationships)
- **Silver:** [adverse_event_report](#silver-adverse-event-report), [adverse_event_drug](#silver-adverse-event-drug), [adverse_event_reaction](#silver-adverse-event-reaction), [drug_pharm_class](#silver-drug-pharm-class), [load_log](#silver-load-log), [dq_log](#silver-dq-log)
- **Gold:** [dim_date](#gold-dim-date), [dim_drug](#gold-dim-drug), [dim_reaction](#gold-dim-reaction), [dim_country](#gold-dim-country), [dim_pharm_class](#gold-dim-pharm-class), [bridge_drug_pharm_class](#gold-bridge-drug-pharm-class), [fact_report](#gold-fact-report), [fact_report_drug](#gold-fact-report-drug), [fact_report_reaction](#gold-fact-report-reaction), [fact_report_comedication](#gold-fact-report-comedication), [dim_comedication](#gold-dim-comedication), [agg_report_trend_monthly](#gold-agg-report-trend-monthly), [agg_drug_summary](#gold-agg-drug-summary), [agg_drug_reaction](#gold-agg-drug-reaction)
- **Reference:** [Drug identification](#drug-identification), [Data quality](#dq), [Code lookups](#lookups), [Disclaimer](#disclaimer)

<a id="overview"></a>

## Architecture & table-level lineage

| Layer | Contents |
|---|---|
| **Bronze (files)** | Files/fda_ds/*.json.zip<br>Files/fda_ds_unzipped/*.json<br>1,799 files · ~580 GB · 2004q1–2026q3 + all_other |
| **Silver · nb_fda_01_silver_load** | adverse_event_report<br>adverse_event_drug<br>adverse_event_reaction<br>drug_pharm_class<br>load_log · dq_log |
| **Gold · nb_fda_02_gold_build** | dim_date · dim_drug · dim_reaction · dim_country · dim_pharm_class<br>bridge_drug_pharm_class<br>fact_report · fact_report_drug · fact_report_reaction<br>fact_report_comedication · dim_comedication<br>agg_* (4 tables) |
| **Consumers** | Direct Lake semantic model **FDA Adverse Events** → Power BI report<br>Fabric Data Agent (future)<br>Rayfin app (future) |

Orchestrated by pipeline `pl_fda_one_time_build` (Download Dataset → Load Silver → Build Gold; Build Gold ends by refreshing the semantic model). One-time full load; JSON files act as Bronze, so there are no Bronze tables. All tables are Delta, unpartitioned, V-Ordered, with no array/struct/map columns (Direct Lake, SQL endpoint, Data Agent and Rayfin compatible).

> **Row counts** are from a full load of all 92 quarter sets (21.05 M reports). Counts for tables that depend on the rule-based `drug_name` are set by the full build.

<a id="source"></a>

## Source (Bronze) structure

Each file is one multiline JSON object. Lineage paths in this document are written relative to it:

```text
{
  "meta":    { "results": { "total": … } },               ← used only for reconciliation (load_log.meta_total)
  "results": [                                          ← results[]: one element = one safety report → silver.adverse_event_report
    { safetyreportid, safetyreportversion, receivedate, receiptdate, transmissiondate, reporttype, serious, seriousness*,
      occurcountry, primarysourcecountry, primarysource{qualification, reportercountry}, sender{…}, duplicate, reportduplicate, …
      "patient": { patientonsetage, patientonsetageunit, patientsex, patientweight, patientdeath{…},
        "reaction": [ … ]                               ← results[].patient.reaction[] → silver.adverse_event_reaction
        "drug":     [ { drugcharacterization, medicinalproduct, activesubstance{activesubstancename}, …
                       "openfda": { generic_name[], brand_name[], substance_name[], rxcui[], product_type[], pharm_class_*[] } } ]
                                                        ← results[].patient.drug[] → silver.adverse_event_drug, drug_pharm_class
      } } ]
}
```

**Not loaded (excluded on purpose):** openFDA `manufacturer_name`, `product_ndc`, `package_ndc`, `application_number`, `spl_id`, `spl_set_id`, `nui`; drug `drugauthorizationnumb`, `drugbatchnumb`, cumulative/structured dose fields; report `authoritynumb`, `reportduplicate.duplicatenumb`, `receiver.*`; file `meta.*` (except `meta.results.total` for reconciliation).

<a id="relationships"></a>

## Gold relationships

| From | Cardinality | To | Join |
|---|---|---|---|
| fact_report | * → 1 | dim_date | receive_date_key = date_key |
| fact_report | * → 1 | dim_country | occur_country_key = country_key |
| fact_report_drug | * → 1 | fact_report | report_key |
| fact_report_drug | * → 1 | dim_drug | drug_key |
| fact_report_reaction | * → 1 | fact_report | report_key |
| fact_report_reaction | * → 1 | dim_reaction | reaction_key |
| fact_report_comedication | * → 1 | fact_report | report_key |
| fact_report_comedication | * → 1 | dim_comedication | drug_key |
| bridge_drug_pharm_class | * → 1 | dim_drug / dim_pharm_class | drug_key / pharm_class_key |
| agg_report_trend_monthly | * → 1 | dim_date / dim_country | month_date_key / occur_country_key |
| agg_drug_* | * → 1 | dim_drug / dim_reaction | drug_key / reaction_key (names also included) |

> Drugs and reactions are linked **only through the report** (report_key). FAERS doesn't say which drug caused which reaction.

## Silver tables

<a id="silver-adverse-event-report"></a>

### silver.adverse_event_report

- **Grain:** One row per safety report (latest version)
- **Purpose:** Report-level facts: dates, report type, seriousness, reporter, patient demographics, and lineage back to the source JSON record.
- **Upstream:** Files/fda_ds_unzipped/*.json → results[]
- **Keys:** safetyreport_id (business key, unique after finalize); _report_uid (technical key to child rows)
- **Layout:** Not partitioned. Z-order: receive_year, safetyreport_id. V-Order.
- **Rows:** 21,052,346

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `safetyreport_id` | string | FAERS safety report ID (case number). Unique after finalize. | `results[].safetyreportid`, trimmed |
| `safetyreport_version` | int | Version of the report; the highest version is kept. | `results[].safetyreportversion`, cast to int when numeric (empty in 2004–2012 files) |
| `company_number` | string | Case ID assigned by the reporting company. | `results[].companynumb`, cleaned (placeholders such as UNK → NULL) |
| `receive_date` | date | Date FDA first received the report (first version). | `results[].receivedate`, E2B date parse (formats 102/610/602); dates before 1900 or after the load date → NULL |
| `receive_year` | int | Year of receive_date. Z-order column. | Derived: `year(receive_date)` |
| `receive_quarter` | string | Quarter of receive_date, e.g. `2025-Q4`. | Derived from receive_date |
| `receipt_date` | date | Date FDA received the most recent information for the report. | `results[].receiptdate`, E2B date parse |
| `transmission_date` | date | Date the record was created. | `results[].transmissiondate`, E2B date parse |
| `report_type` | string | Spontaneous, Report from study, Other, Not available to sender, or Unknown. | `results[].reporttype` decoded (codes 1–4) |
| `is_expedited` | boolean | Report met expedited (15-day) reporting criteria. | `results[].fulfillexpeditecriteria` = 1 |
| `is_serious` | boolean | Adverse event was serious. | `results[].serious` = 1 |
| `is_death` | boolean | Seriousness: resulted in death. | `results[].seriousnessdeath` = 1 |
| `is_life_threatening` | boolean | Seriousness: life-threatening. | `results[].seriousnesslifethreatening` = 1 |
| `is_hospitalization` | boolean | Seriousness: hospitalization. | `results[].seriousnesshospitalization` = 1 |
| `is_disabling` | boolean | Seriousness: disability. | `results[].seriousnessdisabling` = 1 |
| `is_congenital_anomaly` | boolean | Seriousness: congenital anomaly. | `results[].seriousnesscongenitalanomali` = 1 (source spelling) |
| `is_other_serious` | boolean | Seriousness: other serious condition. | `results[].seriousnessother` = 1 |
| `primary_source_country` | string | Country of the primary reporter (ISO-2 where provided). | `results[].primarysourcecountry`, uppercased |
| `occur_country` | string | Country where the event occurred. Use for US vs non-US. | `results[].occurcountry`, uppercased (empty in early files) |
| `reporter_country` | string | Reporter country from the primary-source section. | `results[].primarysource.reportercountry`, uppercased |
| `reporter_qualification` | string | Physician, Pharmacist, Other health professional, Lawyer, Consumer or non-health professional, or Unknown. | `results[].primarysource.qualification` decoded (codes 1–5) |
| `is_hcp_reported` | boolean | Reported by a healthcare professional. | Derived: qualification in 1, 2, 3 |
| `sender_type` | string | Type of sending organization (openFDA always supplies Regulatory authority). | `results[].sender.sendertype` decoded |
| `sender_organization` | string | Sending organization (openFDA always supplies FDA-Public Use). | `results[].sender.senderorganization`, cleaned |
| `patient_sex` | string | Male, Female, or Unknown. | `results[].patient.patientsex` decoded (0/1/2) |
| `patient_age_years` | double | Patient age at onset, in years (2 decimals). NULL if missing or outside 0–120. | `results[].patient.patientonsetage` × factor for `results[].patient.patientonsetageunit` (800 decade, 801 year, 802 month, 803 week, 804 day, 805 hour) |
| `age_group` | string | 0-17, 18-44, 45-64, 65-74, 75+, or Unknown. | Derived from patient_age_years |
| `patient_weight_kg` | double | Patient weight in kg. NULL if missing or outside 0–600. | `results[].patient.patientweight`, numeric |
| `patient_death_date` | date | Date of death when reported (rarely populated). | `results[].patient.patientdeath.patientdeathdate`, E2B date parse |
| `is_duplicate` | boolean | **Earlier versions of this report were submitted to FDA.** It does not mean the same event was reported separately under another report ID. | `results[].duplicate` = 1 |
| `duplicate_source` | string | Organizations that also hold this case, `; `-joined. | `results[].reportduplicate.duplicatesource`; the source is an object in older files and an array in newer files, so it is read as raw JSON and both shapes are parsed |
| `drug_count` | int | Number of drugs listed on the report. | `size(results[].patient.drug)` |
| `suspect_drug_count` | int | Number of drugs marked as suspect. | Count of `results[].patient.drug[]` with drugcharacterization = 1 |
| `reaction_count` | int | Number of reactions listed on the report. | `size(results[].patient.reaction)` |
| `_source_quarter` | string | Source quarter set, e.g. `2025q4` or `all_other`. | Parsed from the source file name |
| `_source_file` | string | **Lineage:** source JSON file name, e.g. `2025q4-drug-event-0001-of-0029.json`. | Spark `_metadata.file_path`, file name only |
| `_source_record_index` | int | **Lineage:** 0-based position of this report in the file's `results` array. | `posexplode(results)` position |
| `_report_uid` | bigint | Technical key for one specific copy of a report; links child rows to the exact version kept. | `xxhash64(safetyreportid, safetyreportversion, _source_file, position)` |
| `_loaded_ts` | timestamp | When the row was loaded. | Load time |

<a id="silver-adverse-event-drug"></a>

### silver.adverse_event_drug

- **Grain:** One row per report × drug listed on the report
- **Purpose:** Every drug on each report with its role (suspect, concomitant, interacting), the rule-based drug identity, openFDA enrichment, and use details.
- **Upstream:** Files/fda_ds_unzipped/*.json → results[].patient.drug[]
- **Keys:** safetyreport_id + drug_seq; _report_uid → adverse_event_report
- **Layout:** Not partitioned. Z-order: drug_name, safetyreport_id. V-Order.
- **Rows:** 78,346,459

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `safetyreport_id` | string | Parent report. | `results[].safetyreportid` |
| `drug_seq` | int | 1-based position of the drug on the report. | Position in `results[].patient.drug` + 1 |
| `drug_role` | string | Suspect, Concomitant, Interacting, or Unknown. | `results[].patient.drug[].drugcharacterization` decoded (1–3) |
| `medicinal_product` | string | Product name as reported (free text, often a brand plus strength). | `results[].patient.drug[].medicinalproduct`, cleaned |
| `medicinal_product_std` | string | Cosmetic cleanup of medicinal_product: uppercase, trimmed, spaces collapsed, trailing periods removed, placeholders → NULL. | `results[].patient.drug[].medicinalproduct` |
| `active_substance` | string | Active substance as reported (uppercase). Mostly empty before 2013. | `results[].patient.drug[].activesubstance.activesubstancename` |
| `drug_name` | string | **Rule-based drug identity** used for grouping (see Drug identification). Never NULL; `UNKNOWN` if nothing usable. | `openfda.generic_name[]` value matching the reported substance (else the shortest) → else `activesubstancename` → else `medicinalproduct`; normalized (parentheses, combination split, strengths, qualifiers, salt words, placeholders, sorted ingredients) |
| `drug_name_source` | string | Which source produced drug_name: openfda_generic, reported_substance, product_text, or none. | Derived |
| `brand_names_all` | string | All openFDA brand names, `; `-joined. | `results[].patient.drug[].openfda.brand_name[]`, distinct |
| `generic_names_all` | string | All openFDA generic names, `; `-joined. | `results[].patient.drug[].openfda.generic_name[]`, distinct |
| `substance_names_all` | string | All openFDA substance names, `; `-joined. | `results[].patient.drug[].openfda.substance_name[]`, distinct |
| `rxcui_all` | string | All RxNorm RxCUIs from the matched labels, `; `-joined. Kept for future RxNorm normalization. | `results[].patient.drug[].openfda.rxcui[]`, distinct |
| `unii_all` | string | All FDA UNII substance identifiers from the matched labels, `; `-joined. Kept for future substance-level normalization. | `results[].patient.drug[].openfda.unii[]`, distinct |
| `product_type` | string | e.g. HUMAN PRESCRIPTION DRUG, HUMAN OTC DRUG. | `results[].patient.drug[].openfda.product_type[]`, first value |
| `drug_indication` | string | Reason the drug was used, as reported. | `results[].patient.drug[].drugindication`, cleaned |
| `route` | string | Route of administration (e.g. Oral, Subcutaneous). NULL when not reported; Unknown for unrecognized codes. | `results[].patient.drug[].drugadministrationroute`, zero-padded and decoded (001–067) |
| `dosage_text` | string | Dosage as reported. | `results[].patient.drug[].drugdosagetext`, cleaned |
| `dosage_form` | string | Dose form as reported. | `results[].patient.drug[].drugdosageform`, cleaned |
| `action_taken` | string | Drug withdrawn, Dose reduced, Dose increased, Dose not changed, Unknown, Not applicable. | `results[].patient.drug[].actiondrug` decoded (1–6) |
| `rechallenge` | string | Whether the reaction recurred when the drug was restarted. | `results[].patient.drug[].drugrecurreadministration` decoded (1–3) |
| `drug_start_date` | date | Therapy start date. | `results[].patient.drug[].drugstartdate`, E2B date parse |
| `drug_end_date` | date | Therapy end date. | `results[].patient.drug[].drugenddate`, E2B date parse |
| `treatment_duration_days` | double | Treatment duration in days. NULL if outside 0–36,525. | `results[].patient.drug[].drugtreatmentduration` × factor for `drugtreatmentdurationunit` (801 year … 806 minute) |
| `is_openfda_matched` | boolean | openFDA matched the product to a drug label. | `results[].patient.drug[].openfda.generic_name` or `brand_name` non-empty |
| `_source_quarter` | string | Source quarter set. | Parsed from the source file name |
| `_report_uid` | bigint | Link to the exact report copy in adverse_event_report. | Inherited from the parent report |

<a id="silver-adverse-event-reaction"></a>

### silver.adverse_event_reaction

- **Grain:** One row per report × reaction
- **Purpose:** Each reported reaction as a MedDRA Preferred Term with its outcome.
- **Upstream:** Files/fda_ds_unzipped/*.json → results[].patient.reaction[]
- **Keys:** safetyreport_id + reaction_seq; _report_uid → adverse_event_report
- **Layout:** Not partitioned. Z-order: reaction_pt, safetyreport_id. V-Order.
- **Rows:** 63,154,910

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `safetyreport_id` | string | Parent report. | `results[].safetyreportid` |
| `reaction_seq` | int | 1-based position of the reaction on the report. | Position in `results[].patient.reaction` + 1 |
| `reaction_pt` | string | Reaction as a MedDRA Preferred Term (casing harmonized in gold.dim_reaction). | `results[].patient.reaction[].reactionmeddrapt`, cleaned |
| `meddra_version` | string | MedDRA version of the term. | `results[].patient.reaction[].reactionmeddraversionpt` |
| `reaction_outcome` | string | Recovered/resolved, Recovering/resolving, Not recovered/not resolved, Recovered with sequelae, Fatal, Unknown. NULL when not reported. | `results[].patient.reaction[].reactionoutcome` decoded (1–6) |
| `is_fatal_outcome` | boolean | Reaction outcome was fatal. | reactionoutcome = 5 |
| `_source_quarter` | string | Source quarter set. | Parsed from the source file name |
| `_report_uid` | bigint | Link to the exact report copy. | Inherited from the parent report |

<a id="silver-drug-pharm-class"></a>

### silver.drug_pharm_class

- **Grain:** One row per report × drug × pharmacologic class
- **Purpose:** Pharmacologic classes for each drug, so drugs can be analyzed by class.
- **Upstream:** Files/fda_ds_unzipped/*.json → results[].patient.drug[].openfda.pharm_class_*
- **Keys:** _report_uid + drug_seq + class_type + pharm_class
- **Layout:** Not partitioned. Z-order: pharm_class, safetyreport_id. V-Order.
- **Rows:** 96,925,539

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `safetyreport_id` | string | Parent report. | `results[].safetyreportid` |
| `drug_seq` | int | Drug position; joins to adverse_event_drug. | Position in `results[].patient.drug` + 1 |
| `class_type` | string | EPC (established pharmacologic class), MOA (mechanism of action), PE (physiologic effect), CS (chemical structure). | Which openFDA array the value came from |
| `pharm_class` | string | Class name, e.g. `Angiotensin 2 Receptor Blocker [EPC]`. | `results[].patient.drug[].openfda.pharm_class_epc[] / _moa[] / _pe[] / _cs[]`, exploded, cleaned, de-duplicated |
| `_source_quarter` | string | Source quarter set. | Parsed from the source file name |
| `_report_uid` | bigint | Link to the exact report copy. | Inherited from the parent report |

<a id="silver-load-log"></a>

### silver.load_log

- **Grain:** One row per source quarter set loaded
- **Purpose:** Restart log and load reconciliation. Quarters marked Succeeded are skipped on rerun.
- **Upstream:** Load process
- **Keys:** source_quarter
- **Layout:** Small operational table.
- **Rows:** 92

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `source_quarter` | string | Quarter set, e.g. 2025q4 or all_other. | Parsed from file names |
| `file_count` | int | JSON files in the quarter set. | File listing |
| `meta_total` | bigint | Report total that openFDA states for the quarter set. | `meta.results.total` |
| `reports_in_files` | bigint | Reports found in the files. | Count of `results[]` elements |
| `report_rows` | bigint | Report rows written (before version de-duplication). | Load count |
| `drug_rows` | bigint | Drug rows written. | Load count |
| `reaction_rows` | bigint | Reaction rows written. | Load count |
| `pharm_class_rows` | bigint | Pharmacologic-class rows written. | Load count |
| `corrupt_files` | bigint | Files where at least one field didn't match the schema (that field set to NULL). | `_corrupt_record` not NULL |
| `count_matches` | boolean | reports_in_files = meta_total. | Derived |
| `status` | string | Succeeded. | Load process |
| `run_id` | string | Notebook run identifier. | Load process |
| `started_ts` | timestamp | Batch start (UTC). | Load process |
| `ended_ts` | timestamp | Batch end (UTC). | Load process |

<a id="silver-dq-log"></a>

### silver.dq_log

- **Grain:** One row per quarter × table × data-quality rule × run
- **Purpose:** Counts of values cleaned or rejected by each data-quality rule.
- **Upstream:** Load process
- **Keys:** source_quarter + table_name + rule + run_id
- **Layout:** Small operational table.
- **Rows:** varies

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `source_quarter` | string | Quarter set, or `ALL` for the finalize step. | Load process |
| `table_name` | string | Table the rule applies to. | Load process |
| `rule` | string | invalid_receive_date, invalid_receipt_date, invalid_patient_age, invalid_patient_weight, unknown_report_type_code, unknown_qualification_code, unknown_drug_role_code, unknown_route_code, unknown_reaction_outcome_code, missing_safetyreportid, corrupt_files, superseded_versions_removed. | Load process |
| `row_count` | bigint | Rows affected. | Load process |
| `run_id` | string | Notebook run identifier. | Load process |
| `logged_ts` | timestamp | When the count was logged (UTC). | Load process |

## Gold tables

<a id="gold-dim-date"></a>

### gold.dim_date

- **Grain:** One row per calendar day, from the earliest receive date (or 2004-01-01) to 31 December of the latest data year
- **Purpose:** Date dimension for time-based analysis.
- **Upstream:** Generated; range from silver.adverse_event_report.receive_date
- **Keys:** date_key
- **Layout:** Not partitioned. V-Order.
- **Rows:** 14,618

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `date_key` | int | yyyymmdd. | Generated |
| `date` | date | Calendar date. | Generated |
| `year` | int | Year. | Generated |
| `quarter` | int | Quarter 1–4. | Generated |
| `month` | int | Month 1–12. | Generated |
| `month_name` | string | e.g. January. | Generated |
| `month_short` | string | e.g. Jan. | Generated |
| `year_quarter` | string | e.g. 2025-Q4. | Generated |
| `year_month` | string | e.g. 2025-10. | Generated |
| `month_start_date` | date | First day of the month. | Generated |
| `day_of_week` | string | e.g. Monday. | Generated |

<a id="gold-dim-drug"></a>

### gold.dim_drug

- **Grain:** One row per drug_name (rule-based drug identity)
- **Purpose:** Drug dimension. Many reports point to each row. Includes an `UNKNOWN` row (is_unknown = true). The same real drug can still appear under more than one name (see known gaps).
- **Upstream:** silver.adverse_event_drug, silver.drug_pharm_class
- **Keys:** drug_key
- **Layout:** Not partitioned. Z-order: drug_name. V-Order.
- **Rows:** Set by the full build (depends on drug_name)

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `drug_key` | bigint | Surrogate key. | `xxhash64(drug_name)` |
| `drug_name` | string | Rule-based drug name. | silver.adverse_event_drug.drug_name |
| `brand_names` | string | Up to 10 most frequent openFDA brand names across the drug's rows, `; `-joined. | silver.adverse_event_drug.brand_names_all, split and counted |
| `product_type` | string | Most frequent product type. | silver.adverse_event_drug.product_type |
| `pharm_class_epc` | string | Most frequent established pharmacologic class (NULL when openFDA has none). | silver.drug_pharm_class where class_type = EPC |
| `is_unknown` | boolean | True for the `UNKNOWN` drug (no usable name, or only placeholder text). Use it to filter in reports, the Data Agent, and the app. | drug_name = 'UNKNOWN' |

<a id="gold-dim-reaction"></a>

### gold.dim_reaction

- **Grain:** One row per MedDRA Preferred Term (case-insensitive)
- **Purpose:** Reaction dimension.
- **Upstream:** silver.adverse_event_reaction
- **Keys:** reaction_key
- **Layout:** Not partitioned. Z-order: reaction_pt. V-Order.
- **Rows:** 25,442

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `reaction_key` | bigint | Surrogate key. | `xxhash64(lower(cleaned reaction_pt))`; missing → 'unknown'. Cleaning (`^` → `'`, whitespace collapsed) merges duplicates such as `Albright^s disease` / `Albright's disease`. |
| `reaction_pt` | string | Preferred Term in its most common casing, with apostrophes restored (e.g. `Non-Hodgkin's lymphoma`). | silver.adverse_event_reaction.reaction_pt; `^` → `'`, trimmed |

<a id="gold-dim-country"></a>

### gold.dim_country

- **Grain:** One row per country code
- **Purpose:** Country dimension for where the event occurred.
- **Upstream:** silver.adverse_event_report
- **Keys:** country_key
- **Layout:** Not partitioned. V-Order.
- **Rows:** 254

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `country_key` | bigint | Surrogate key. | `xxhash64(country_code)` |
| `country_code` | string | ISO-2 code, other code as reported, or UNKNOWN. | occur_country, else primary_source_country, else UNKNOWN |
| `country_name` | string | English country name for ISO-2 codes; other values title-cased. | Java Locale display name |

<a id="gold-dim-pharm-class"></a>

### gold.dim_pharm_class

- **Grain:** One row per class type × pharmacologic class
- **Purpose:** Pharmacologic class dimension.
- **Upstream:** silver.drug_pharm_class
- **Keys:** pharm_class_key
- **Layout:** Not partitioned. V-Order.
- **Rows:** 1,097

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `pharm_class_key` | bigint | Surrogate key. | `xxhash64(class_type, pharm_class)` |
| `pharm_class` | string | Class name. | silver.drug_pharm_class.pharm_class |
| `class_type` | string | EPC, MOA, PE, or CS. | silver.drug_pharm_class.class_type |

<a id="gold-bridge-drug-pharm-class"></a>

### gold.bridge_drug_pharm_class

- **Grain:** One row per drug × pharmacologic class
- **Purpose:** Many-to-many link between drugs and classes.
- **Upstream:** silver.drug_pharm_class joined to silver.adverse_event_drug
- **Keys:** drug_key + pharm_class_key
- **Layout:** Not partitioned. V-Order.
- **Rows:** Set by the full build (depends on drug_name)

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `drug_key` | bigint | → dim_drug. | `xxhash64(drug_name)` |
| `pharm_class_key` | bigint | → dim_pharm_class. | `xxhash64(class_type, pharm_class)` |

<a id="gold-fact-report"></a>

### gold.fact_report

- **Grain:** One row per safety report
- **Purpose:** Central fact table: one row per case, with readable descriptors and seriousness flags.
- **Upstream:** silver.adverse_event_report (+ silver.adverse_event_reaction for has_fatal_reaction)
- **Keys:** report_key; receive_date_key → dim_date; occur_country_key → dim_country
- **Layout:** Not partitioned. Z-order: receive_date_key. V-Order.
- **Rows:** 21,052,346

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `report_key` | bigint | Surrogate key. | `xxhash64(safetyreport_id)` |
| `safetyreport_id` | string | FAERS report ID. | silver report |
| `receive_date_key` | int | → dim_date. | receive_date as yyyymmdd |
| `receive_date` | date | Date FDA first received the report. | silver report |
| `occur_country_key` | bigint | → dim_country. | xxhash64 of occur_country, else primary_source_country, else UNKNOWN |
| `report_type` | string | See silver. | silver report |
| `reporter_qualification` | string | See silver. | silver report |
| `is_hcp_reported` | boolean | See silver. | silver report |
| `sender_type` | string | See silver. | silver report |
| `patient_sex` | string | See silver. | silver report |
| `age_group` | string | See silver. | silver report |
| `patient_age_years` | double | See silver. | silver report |
| `patient_weight_kg` | double | See silver. | silver report |
| `is_serious, is_death, is_life_threatening, is_hospitalization, is_disabling, is_congenital_anomaly, is_other_serious` | boolean | Seriousness flags. | silver report |
| `is_expedited` | boolean | See silver. | silver report |
| `has_fatal_reaction` | boolean | At least one reaction on the report had a fatal outcome. | max(silver.adverse_event_reaction.is_fatal_outcome) per report |
| `drug_count` | int | Drugs on the report. | silver report |
| `suspect_drug_count` | int | Suspect drugs on the report. | silver report |
| `reaction_count` | int | Reactions on the report. | silver report |

<a id="gold-fact-report-drug"></a>

### gold.fact_report_drug

- **Grain:** One row per report × drug
- **Purpose:** Drugs on each report. Joins to fact_report_reaction only through report_key (FAERS doesn't link a drug to a specific reaction).
- **Upstream:** silver.adverse_event_drug
- **Keys:** report_key → fact_report; drug_key → dim_drug
- **Layout:** Not partitioned. Z-order: drug_key. V-Order.
- **Rows:** 78,346,459

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `report_key` | bigint | → fact_report. | `xxhash64(safetyreport_id)` |
| `drug_key` | bigint | → dim_drug. | `xxhash64(drug_name)` |
| `drug_seq` | int | Drug position on the report. | silver drug |
| `drug_role` | string | Suspect, Concomitant, Interacting, Unknown. | silver drug |
| `is_suspect` | boolean | drug_role = Suspect. | Derived |
| `route` | string | Route of administration. | silver drug |
| `action_taken` | string | Action taken with the drug. | silver drug |
| `rechallenge` | string | Rechallenge result. | silver drug |
| `drug_indication` | string | Reported indication (reason for use), usually a MedDRA term. One casing per term; placeholders such as *Product used for unknown indication* are NULL. | silver drug; cleaned: `^` → `'`, trimmed, spaces collapsed; *product used for unknown indication*, *drug use for unknown indication*, *ill-defined disorder* → NULL; most common casing per `lower(value)` |

<a id="gold-fact-report-comedication"></a>

### gold.fact_report_comedication

- **Grain:** One row per report × drug (same rows as fact_report_drug)
- **Purpose:** Slim copy of fact_report_drug used by the semantic model's **Co-medication** role, so "the drug analyzed" and "the other drugs on the same report" can be filtered independently. Direct Lake can't map two model tables to one Delta table, so this is a separate table.
- **Upstream:** gold.fact_report_drug (after indication cleanup)
- **Keys:** report_key → fact_report; drug_key → dim_comedication
- **Layout:** Not partitioned. Z-order: report_key. V-Order.
- **Rows:** 78,346,459 (equals fact_report_drug)

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `report_key` | bigint | → fact_report. | fact_report_drug.report_key |
| `drug_key` | bigint | → dim_comedication (same values as dim_drug). | fact_report_drug.drug_key |
| `drug_role` | string | Suspect, Concomitant, Interacting, Unknown. | fact_report_drug.drug_role |
| `drug_indication` | string | Cleaned indication of the other drug. A stand-in for the patient's other conditions (comorbidities). | fact_report_drug.drug_indication |

<a id="gold-dim-comedication"></a>

### gold.dim_comedication

- **Grain:** One row per drug_name (same rows as dim_drug)
- **Purpose:** Role-playing copy of dim_drug for the semantic model's **Co-medication** table (other drugs on the same report).
- **Upstream:** gold.dim_drug
- **Keys:** drug_key
- **Layout:** Not partitioned. V-Order.
- **Rows:** Equals dim_drug

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `drug_key` | bigint | Surrogate key. | dim_drug.drug_key |
| `drug_name` | string | Rule-based drug name. | dim_drug.drug_name |
| `brand_names` | string | Up to 10 openFDA brand names. | dim_drug.brand_names |
| `pharm_class_epc` | string | Most frequent established pharmacologic class. | dim_drug.pharm_class_epc |
| `is_unknown` | boolean | True for the `UNKNOWN` drug. | dim_drug.is_unknown |

<a id="gold-fact-report-reaction"></a>

### gold.fact_report_reaction

- **Grain:** One row per report × reaction
- **Purpose:** Reactions on each report.
- **Upstream:** silver.adverse_event_reaction
- **Keys:** report_key → fact_report; reaction_key → dim_reaction
- **Layout:** Not partitioned. Z-order: reaction_key. V-Order.
- **Rows:** 63,154,910

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `report_key` | bigint | → fact_report. | `xxhash64(safetyreport_id)` |
| `reaction_key` | bigint | → dim_reaction. | `xxhash64(lower(cleaned reaction_pt))` |
| `reaction_seq` | int | Reaction position on the report. | silver reaction |
| `reaction_outcome` | string | Reaction outcome. | silver reaction |
| `is_fatal_outcome` | boolean | Outcome was fatal. | silver reaction |

<a id="gold-agg-report-trend-monthly"></a>

### gold.agg_report_trend_monthly

- **Grain:** Month × country × report type × reporter qualification
- **Purpose:** Pre-computed monthly trend of report volume and seriousness.
- **Upstream:** gold.fact_report
- **Keys:** month_start_date + occur_country_key + report_type + reporter_qualification
- **Layout:** Not partitioned. Z-order: month_start_date. V-Order.
- **Rows:** 130,870

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `month_start_date` | date | First day of the receive month. | trunc(receive_date, month) |
| `month_date_key` | int | → dim_date. | month_start_date as yyyymmdd |
| `occur_country_key` | bigint | → dim_country. | fact_report |
| `report_type` | string | Report type. | fact_report |
| `reporter_qualification` | string | Reporter qualification. | fact_report |
| `reports` | bigint | Reports. | count |
| `serious_reports, death_reports, hospitalization_reports, life_threatening_reports` | bigint | Reports with each seriousness flag. | sum of fact_report flags |
| `fatal_outcome_reports` | bigint | Reports with a fatal reaction outcome. | sum of has_fatal_reaction |
| `hcp_reported_reports` | bigint | Reports from healthcare professionals. | sum of is_hcp_reported |

<a id="gold-agg-drug-summary"></a>

### gold.agg_drug_summary

- **Grain:** Suspect drug × period (all_time, last_3_years)
- **Purpose:** Per-drug profile: volume, seriousness, demographics, dates, top indication. Each report counts once per suspect drug. Excludes the `UNKNOWN` drug.
- **Upstream:** gold.fact_report, gold.fact_report_drug (is_suspect), gold.dim_drug
- **Keys:** drug_key + period
- **Layout:** Not partitioned. Z-order: drug_name. V-Order.
- **Rows:** Set by the full build (depends on drug_name)

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `drug_key` | bigint | → dim_drug. | fact_report_drug |
| `drug_name` | string | Drug name (no join needed). | dim_drug |
| `period` | string | all_time, or last_3_years ending at the latest receive date. | Derived from receive_date |
| `reports` | bigint | Reports with this suspect drug. | count |
| `serious_reports, death_reports, hospitalization_reports, life_threatening_reports, fatal_outcome_reports, hcp_reported_reports` | bigint | Reports with each flag. | fact_report flags |
| `female_reports, male_reports` | bigint | Reports by patient sex. | fact_report.patient_sex |
| `age_0_17_reports, age_18_44_reports, age_45_64_reports, age_65_74_reports, age_75_plus_reports, age_unknown_reports` | bigint | Reports by age group. | fact_report.age_group |
| `first_receive_date, last_receive_date` | date | Earliest and latest receive dates. | fact_report.receive_date |
| `top_indication` | string | Most frequent reported indication (cleaned; placeholders excluded). | fact_report_drug.drug_indication |
| `serious_pct` | double | serious_reports / reports (0–1, 4 decimals). | Derived |

<a id="gold-agg-drug-reaction"></a>

### gold.agg_drug_reaction

- **Grain:** Suspect drug × reaction × period, where reports ≥ 3
- **Purpose:** Reactions co-reported with each suspect drug, ranked within the drug. Excludes the `UNKNOWN` drug.
- **Upstream:** gold.fact_report, gold.fact_report_drug, gold.fact_report_reaction, gold.dim_drug, gold.dim_reaction
- **Keys:** drug_key + reaction_key + period
- **Layout:** Not partitioned. Z-order: drug_name, reaction_pt. V-Order.
- **Rows:** Set by the full build (depends on drug_name)

| Column | Type | Description | Source / lineage |
|---|---|---|---|
| `drug_key, drug_name` | bigint, string | Suspect drug. | dim_drug |
| `reaction_key, reaction_pt` | bigint, string | Reaction. | dim_reaction |
| `period` | string | all_time or last_3_years. | Derived |
| `reports` | bigint | Distinct reports listing both the suspect drug and the reaction. | count |
| `serious_reports, death_reports` | bigint | Of those, serious / death reports. | fact_report flags |
| `fatal_outcome_reports` | bigint | Of those, reports where this reaction was fatal. | fact_report_reaction.is_fatal_outcome |
| `rank_in_drug` | int | Rank of the reaction by reports within the drug and period. | row_number |

<a id="drug-identification"></a>

## Drug identification (`drug_name`)

FAERS has no standardized drug identifier. `drug_name` is derived per drug row by simple rules.

#### Step A – choose a source (first available wins)

| Order | Source | Value used | drug_name_source |
|---|---|---|---|
| 1 | `openfda.generic_name[]` | One value from the list (see below) | openfda_generic |
| 2 | `activesubstance.activesubstancename` | Reported active substance | reported_substance |
| 3 | `medicinalproduct` | Reported product name | product_text |
| – | none usable | `UNKNOWN` | none |

#### Choosing among several openFDA generic names

openFDA lists the generic names of every label it matched, so 19.6% of matched drug rows have several values. Each value is normalized (step B), then: (1) use the value that matches the normalized reported active substance; (2) except when that value is just the shortest value plus extra words such as an unlisted salt (combinations with ` / ` are exempt); (3) otherwise use the shortest value, with ties broken alphabetically.

| openFDA generic names | Reported active substance | drug_name | Why |
|---|---|---|---|
| `ASPIRIN; ASPIRIN 81 MG; ASPIRIN 325 MG` | – | `ASPIRIN` | Shortest |
| `METFORMIN; METFORMIN ER 500 MG` | `METFORMIN HYDROCHLORIDE` | `METFORMIN` | Matches after normalization |
| `HYDROCORTISONE; ANTI-ITCH CREAM; ANTI ITCH; …` | `HYDROCORTISONE` | `HYDROCORTISONE` | Matches the reported substance; the shortest value is a marketing description |
| `LIDICAINE; LIDOCAINE; …` | `LIDOCAINE` | `LIDOCAINE` | Matches the reported substance; the shortest value is a label typo |
| `LOSARTAN POTASSIUM AND HYDROCHLOROTHIAZIDE; LOSARTAN POTASSIUM` | `HYDROCHLOROTHIAZIDE\LOSARTAN POTASSIUM` | `HYDROCHLOROTHIAZIDE / LOSARTAN` | Matches the reported combination |
| `CLOPIDOGREL; CLOPIDOGREL BISULFATE` | `CLOPIDOGREL BISULFATE` | `CLOPIDOGREL` | The match only adds a salt word |

#### Step B – normalize

| Order | Rule | Example |
|---|---|---|
| 1 | Remove text in parentheses | `LOSARTAN (LOSARTAN)` → `LOSARTAN` |
| 2 | Split combinations on `\`, `/`, or `AND` | `LOSARTAN POTASSIUM AND HYDROCHLOROTHIAZIDE` → two ingredients |
| 3 | Remove strengths: a leading concentration, a part that is only a strength or number, and everything from a number that follows a space. Numbers inside a name are kept. | `ASPIRIN 81 MG` → `ASPIRIN`; `HUMIRA 40 MG/0.8 ML PEN` → `HUMIRA`; `0.9% SODIUM CHLORIDE INJECTION` → `SODIUM CHLORIDE INJECTION`; `5-FU`, `COVID-19 VACCINE` unchanged |
| 4 | Remove a trailing qualifier: ` NOS`, `, UNSPECIFIED`, ` UNSPECIFIED FORM` | `INSULIN NOS` → `INSULIN`; `MENTHOL, UNSPECIFIED FORM` → `MENTHOL` |
| 5 | Remove a trailing salt word (HYDROCHLORIDE, HCL, SODIUM, POTASSIUM, CALCIUM, MAGNESIUM, BESYLATE, CITRATE, SULFATE, MESYLATE) unless what remains is a mineral (SODIUM, POTASSIUM, CALCIUM, MAGNESIUM, FERROUS, ZINC) | `LOSARTAN POTASSIUM` → `LOSARTAN`; `MAGNESIUM SULFATE` unchanged |
| 6 | Drop placeholder ingredients: text that starts with UNKNOWN or UNSPECIFIED, or consists only of generic words (DRUG, MEDICATION, INGREDIENT, PRODUCT, OTHER, NOT SPECIFIED, NO … NAME, NOS, …) | `UNSPECIFIED INGREDIENT`, `NO DRUG NAME` → nothing; `ASPIRIN / UNKNOWN DRUG` → `ASPIRIN` |
| 7 | Sort ingredients, remove duplicates, join with ` / ` | → `HYDROCHLOROTHIAZIDE / LOSARTAN` |

If nothing is left, the next source in step A is tried. If no source gives a name, `drug_name` is `UNKNOWN` (`drug_name_source` = none). `UNKNOWN` stays in the facts and `dim_drug` (`is_unknown` = true) but is excluded from `agg_drug_summary` and `agg_drug_reaction`.

> **Known gaps:** brand names typed by reporters (`HUMIRA`) and misspellings stay separate; salt words not on the list (BISULFATE, TARTRATE…) still split; dose-form words without a number remain (`LOSARTAN POT TAB`); a strength before the name (`81 MG ASPIRIN`) or a drug only in parentheses (`476 (MESALAZINE)`) loses the name; vague class phrases (`DRUG USED IN DIABETES`) are kept; biosimilars stay distinct (`INFLIXIMAB-DYYB`); openFDA lists that mix products can pick an imperfect generic when no substance is reported; no RxNorm vocabulary is used (`rxcui_all` and `unii_all` are kept for later).

<a id="dq"></a>

## Data quality & validation

| Rule | Action | Logged as (silver.dq_log.rule) |
|---|---|---|
| Missing safetyreportid | Row dropped | missing_safetyreportid |
| Superseded report versions (same ID) | Keep highest version, then latest receipt_date, then latest source quarter; delete older copies and their child rows | superseded_versions_removed |
| Unparseable date, before 1900, or after load date | Set to NULL | invalid_receive_date, invalid_receipt_date |
| Age outside 0–120 years / weight outside 0–600 kg | Set to NULL | invalid_patient_age, invalid_patient_weight |
| Unknown code value | Set to Unknown | unknown_*_code |
| Blank or placeholder text (UNK, N/A, NULL, …) | Set to NULL | – |
| Field not matching the schema in a file | Field set to NULL; file counted | corrupt_files |
| Gold term cleanup (`fact_report_drug.drug_indication`, `dim_reaction.reaction_pt`) | `^` → apostrophe; indication placeholders (*product used for unknown indication*, *drug use for unknown indication*, *ill-defined disorder*) → NULL; one casing per indication | – (Gold) |

**Validation gates:** reports match `meta.results.total` per quarter; one row per safetyreport_id after finalize; no child rows without a parent; every report has `_source_file`; Gold totals reconcile with Silver; Gold keys unique; no orphan drug/reaction keys; `UNKNOWN` absent from drug-level aggregates; no `^` or indication placeholders in Gold; co-medication tables match their sources (row counts, unique keys, no orphan keys).

<a id="lookups"></a>

## Code lookups

#### report_type ← reporttype

| Code | Value |
|---|---|
| `1` | Spontaneous |
| `2` | Report from study |
| `3` | Other |
| `4` | Not available to sender |

#### reporter_qualification ← primarysource.qualification

| Code | Value |
|---|---|
| `1` | Physician |
| `2` | Pharmacist |
| `3` | Other health professional |
| `4` | Lawyer |
| `5` | Consumer or non-health professional |

#### patient_sex ← patientsex

| Code | Value |
|---|---|
| `0` | Unknown |
| `1` | Male |
| `2` | Female |

#### patientonsetageunit → years

| Code | Value |
|---|---|
| `800` | Decade (×10) |
| `801` | Year |
| `802` | Month (÷12) |
| `803` | Week |
| `804` | Day |
| `805` | Hour |

#### drug_role ← drugcharacterization

| Code | Value |
|---|---|
| `1` | Suspect |
| `2` | Concomitant |
| `3` | Interacting |

#### action_taken ← actiondrug

| Code | Value |
|---|---|
| `1` | Drug withdrawn |
| `2` | Dose reduced |
| `3` | Dose increased |
| `4` | Dose not changed |
| `5` | Unknown |
| `6` | Not applicable |

#### rechallenge ← drugrecurreadministration

| Code | Value |
|---|---|
| `1` | Yes - reaction recurred |
| `2` | No - reaction did not recur |
| `3` | Unknown |

#### reaction_outcome ← reactionoutcome

| Code | Value |
|---|---|
| `1` | Recovered/resolved |
| `2` | Recovering/resolving |
| `3` | Not recovered/not resolved |
| `4` | Recovered with sequelae |
| `5` | Fatal |
| `6` | Unknown |

#### drugtreatmentdurationunit → days

| Code | Value |
|---|---|
| `801` | Year |
| `802` | Month |
| `803` | Week |
| `804` | Day |
| `805` | Hour |
| `806` | Minute |

#### route ← drugadministrationroute

| Code | Value |
|---|---|
| `001–067` | 67 E2B routes, e.g. 048 Oral, 058 Subcutaneous, 042 Intravenous (not otherwise specified), 065 Unknown |

<a id="disclaimer"></a>

## Disclaimer

> **About this data.** FAERS adverse event reports are voluntarily submitted and are not validated. They can't establish that a drug caused a reaction, and report counts can't be used to estimate how often a reaction occurs. A report can list several drugs and several reactions, and reactions aren't linked to a specific drug. Cases reported to FDA by more than one party, under different report IDs, aren't de-duplicated. Don't rely on these data to make decisions about medical care.
>
> **Drug identification.** FAERS has no standardized drug identifier. Each reported drug is named by simple rules: the openFDA generic name that matches the reported active substance, otherwise the shortest openFDA generic name; if openFDA has no match, the reported active substance, otherwise the reported product name; then parenthetical text, strengths, qualifiers such as NOS, and common salt words are removed, and combination products are written as alphabetically sorted ingredients. Placeholder entries such as UNSPECIFIED INGREDIENT or UNKNOWN DRUG are grouped as UNKNOWN, which is excluded from drug-level summaries. No authoritative drug vocabulary such as RxNorm is used. Misspellings, brand names entered as free text, and uncommon entries may appear as separate drugs, so drug-level counts are approximate and intended for demonstration only.

---

Source: openFDA Drug Adverse Event bulk downloads ([open.fda.gov/apis/drug/event](https://open.fda.gov/apis/drug/event/); field definitions [drugevent.yaml](https://open.fda.gov/fields/drugevent.yaml)). See [medallion-architecture-plan.md](medallion-architecture-plan.md) for the full design.
