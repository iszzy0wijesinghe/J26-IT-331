# GeoNex C4 — Complete Microsoft Planner Task Report

## Student Information

- **Name:** H.D.Sashini Gesahni
- **IT No:** IT23220492
- **Group No:** J26-IT-331
- **Group Repo:** https://github.com/iszzy0wijesinghe/J26-IT-331.git
- **Branch Name:** feature/c4 (https://github.com/iszzy0wijesinghe/J26-IT-331.git)

---

**Source:** `J26-IT-331 (3).xlsx` (latest supplied plan export, 29 October 2026)

**Component:** GeoNex C4 — Trusted Telemetry, Security and Behavioral Anomaly Detection

**Basis:** Planner statuses, checklists, dates and task notes, not independent verification of repository code or experiment evidence.

## Summary

| Group | Total | Completed | Not started |
|---|---:|---:|---:|
| 05 – C4 Development | 11 | 11 | 0 |
| 12 – Completed / Milestones | 6 | 0 | 6 |
| 07 – Data & AI Integration | 12 | 0 | 12 |
| 08 – Testing & Evaluation | 15 | 0 | 15 |
| 09 – Documentation & Proposal | 9 | 0 | 9 |

**Total C4-focused tasks across these buckets: 53, 11 marked Completed, 42 Not started.** The completed C4 literature-review task is in Research & Literature and is listed separately below.

## Completed C4 development tasks — full scope

### 1. Define Trusted Telemetry Architecture

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Geshani | **Priority:** Medium

- **Checklist:** 0/5

**Checklist text (unchecked unless the `0/N` value shows otherwise):**

- [ ] Define freshness requirements
- [ ] Define trusted device identity
- [ ] Define firmware/integrity evidence
- [ ] Define packet authenticity requirements
- [ ] Define provenance metadata

### 2. Develop C4 Behavioural Anomaly Dataset

- **Status:** Completed | **Completed:** 2026-10-15 | **Marked by:** Geshani | **Assigned:** Geshani | **Priority:** Medium

- **Checklist:** 0/6

**Checklist text (unchecked unless the `0/N` value shows otherwise):**

- [ ] Generate cloning scenarios
- [ ] Generate replay scenarios
- [ ] Generate spoofing scenarios
- [ ] Generate trusted-device behaviour
- [ ] Generate firmware-tampering scenarios
- [ ] Prepare anomaly labels

### 3. Develop Trusted/Untrusted Device Classification

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Geshani | **Priority:** Medium

- **Checklist:** 0/5

**Checklist text (unchecked unless the `0/N` value shows otherwise):**

- [ ] Evaluate trusted telemetry
- [ ] Train baseline classifier
- [ ] Evaluate suspicious telemetry
- [ ] Evaluate untrusted telemetry
- [ ] Extract behavioural features

### 4. Design Replay and Freshness Verification

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Geshani | **Priority:** Medium

- **Checklist:** 0/5

**Checklist text (unchecked unless the `0/N` value shows otherwise):**

- [ ] Timestamp checking
- [ ] Record provenance evidence
- [ ] Detect stale packets
- [ ] Nonce/freshness mechanism
- [ ] Replay simulation

### 5. Evaluate C4 Against Basic Authentication

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Geshani | **Priority:** Medium

- **Checklist:** 0/6

**Checklist text (unchecked unless the `0/N` value shows otherwise):**

- [ ] Clone-device test
- [ ] Basic authentication baseline
- [ ] Replay test
- [ ] Proposed attestation/provenance approach
- [ ] Spoofing test
- [ ] Signature/certificate-only baseline

### 6. C4 Trust Verification Development

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Unassigned | **Priority:** Medium

- **Checklist:** No checklist


**Recorded task description:** Develop and improve device trust verification using device identity, telemetry integrity, freshness validation, and device lifecycle status.


### 7. Behavioral Dataset Preparation

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Unassigned | **Priority:** Medium

- **Checklist:** No checklist


**Recorded task description:** Prepare and review the C4 behavioural dataset for trusted, untrusted, and suspicious telemetry classification.


### 8. Machine Learning Model Training and Evaluation

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Unassigned | **Priority:** Medium

- **Checklist:** No checklist


**Recorded task description:** Train, retrain, and compare Logistic Regression, Random Forest, and Isolation Forest models for behavioural anomaly detection.


### 9. Runtime Feature Extraction

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Unassigned | **Priority:** Medium

- **Checklist:** No checklist


**Recorded task description:** Implement runtime feature extraction to ensure incoming telemetry is converted into the same feature format used during model training.


### 10. C4 Trust Gate Integration

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Unassigned | **Priority:** Medium

- **Checklist:** No checklist


**Recorded task description:** Integrate behavioural model predictions with the C4 security verification workflow while ensuring that machine learning cannot override mandatory security failures.


### 11. Device Registry and Lifecycle Management

- **Status:** Completed | **Completed:** 2026-10-29 | **Marked by:** Geshani | **Assigned:** Unassigned | **Priority:** Medium

- **Checklist:** No checklist


**Recorded task description:** Implement and test device registration, activation, suspension, revocation, and retirement workflows.


## C4 research/literature task outside C4 Development

**Conduct Literature Review for C4** — Completed 2026-09-05; checklist 0/7; marked by Geshani.

- [ ] Review device identity/integrity mechanisms
- [ ] Identify suitable baselines
- [ ] Review behavioural anomaly detection
- [ ] Identify C4 research gap
- [ ] Review spoofing and replay detection
- [ ] Review telemetry provenance
- [ ] Review IoT device attestation

## Remaining 42 C4-focused work items and notes

### 12 – Completed / Milestones (6 tasks)

**1. Telemetry Security and Threat Detection** — **Not started**


Test telemetry integrity, freshness, replay detection, tampering, and suspicious device behaviour.

**2. Telemetry Persistence and Quarantine** — **Not started**


Improve telemetry metadata persistence and ensure rejected or suspicious telemetry is handled according to the C4 security policy.

**3. Automated Testing and Validation** — **Not started**


Develop and execute automated tests for the C4 trust service, device registry, runtime integration, and security verification scenarios.

**4. C4 Documentation and PP1 Preparation** — **Not started**


Document the C4 architecture, dataset preparation, model evaluation, integration workflow, test results, and limitations for the PP1 presentation and viva.

**5. C4 - Data & AI Integration** — **Not started**


Prepared and processed the behavioural dataset for C4 machine learning experiments.
Implemented data splitting with device-level separation to reduce data leakage.
Trained and improved Logistic Regression, Random Forest, and Isolation Forest models.
Updated behavioural features and retrained the Random Forest model.
Implemented runtime feature extraction for the behavioural model.
Integrated the runtime feature adapter with the C4 machine learning workflow.
Generated SHAP explainability plots to analyse model feature contributions.

**6. C4 - Security Development and Integration** — **Not started**


Implemented and improved the C4 trust verification service.
Developed device registry and device lifecycle management functionality.
Integrated mandatory security checks with behavioural trust assessment.
Implemented fail-closed handling for missing or invalid runtime features.
Improved telemetry behavioural metadata persistence.
Implemented security review routing for uncertain trust assessments.


### 07 – Data & AI Integration (12 tasks)

**1. C4 - Behavioural Dataset Preparation** — **Not started**


Prepare and validate the C4 behavioural dataset containing trusted, untrusted, and suspicious telemetry records for machine learning experiments.

**2. C4 -Data Preprocessing and Feature Engineering** — **Not started**


Review data quality, preprocess telemetry records, and prepare behavioural features required for anomaly detection and trust classification.

**3. C4 - Dataset Splitting and Leakage Prevention** — **Not started**


Separate training, validation, and testing datasets and verify device-level separation to reduce data leakage and support reliable model evaluation.

**4. C4 - Machine Learning Model Training** — **Not started**


Train Logistic Regression, Random Forest, and Isolation Forest models to identify abnormal device behaviour and suspicious telemetry patterns.

**5. C4 - Model Evaluation and Comparison** — **Not started**


Evaluate model performance using appropriate metrics, including precision, recall, F1-score, detection performance, and false-positive rate.

**6. C4 - Runtime Feature Extraction** — **Not started**


Integrate runtime feature extraction to convert incoming telemetry into the expected feature format used by the trained machine learning model.

**7. C4 - AI Model Integration with C4 Trust Gate** — **Not started**


Integrate behavioural model predictions into the C4 trust assessment workflow while keeping mandatory integrity, freshness, and other security checks independent of AI predictions.

**8. C4 - Fail-Safe AI Prediction Handling** — **Not started**


Handle missing features, invalid inputs, and unavailable or unreliable model predictions safely. Ensure AI predictions cannot override mandatory security failures.

**9. C4 - Telemetry Behavioural Metadata Integration** — **Not started**


Integrate relevant behavioural and security metadata into the telemetry processing and persistence workflow to support trust assessment and investigation.

**10. C4 - AI and Security Integration Testing** — **Not started**


Test the interaction between the trained model, runtime feature adapter, trust service, and security gate using normal, suspicious, tampered, and replayed telemetry scenarios.

**11. C4 - Model Explainability and Result Analysis** — **Not started**


Review feature importance and SHAP explanations to understand which behavioural features influence model predictions.

**12. C4 - Data & AI Technical Documentation** — **Not started**


Document dataset preparation, feature engineering, model training, evaluation results, runtime integration, limitations, and testing evidence for PP1 and the final project report.


### 08 – Testing & Evaluation (15 tasks)

**1. C4 - Unit Testing of C4 Trust Service** — **Not started**


Test individual trust verification functions, including device identity validation, telemetry integrity, freshness checks, and trust decision generation.

**2. C4 - Device Registry Testing** — **Not started**


Verify device registration, activation, suspension, revocation, and retirement, ensuring that device lifecycle status is correctly enforced

**3. C4 - Telemetry Integrity Testing** — **Not started**


Test valid and tampered telemetry packets to verify that changes to protected packet contents are detected and rejected.

**4. C4 - Replay Attack Testing** — **Not started**


Submit previously processed telemetry packets and verify that duplicate sequence numbers or replayed messages are rejected according to the replay protection rules.

**5. C4 - Telemetry Freshness Validation** — **Not started**


Test fresh, outdated, and expired telemetry to verify that timestamps and freshness policies are correctly enforced.

**6. C4 - Behavioural AI Model Evaluation** — **Not started**


Evaluate the Logistic Regression, Random Forest, and Isolation Forest models using appropriate classification metrics, including precision, recall, F1-score, and false-positive rate.

**7. C4 - Dataset Leakage and Generalization Testing** — **Not started**


Verify that devices are separated between training, validation, and testing datasets and evaluate model performance on previously unseen devices.

**8. C4 - Runtime Feature Extraction Testing** — **Not started**


Verify that incoming telemetry is converted into the expected behavioural feature format and that missing, invalid, or inconsistent features are handled safely.

**9. C4 - C4 Trust Gate Integration Testing** — **Not started**


Test the complete workflow connecting telemetry validation, device trust verification, behavioural analysis, and final routing decisions.

**10. C4 - Fail-Closed Security Testing** — **Not started**


Verify that mandatory security failures cannot be overridden by AI predictions and that uncertain or invalid trust assessments are routed for security review when required.

**11. C4 - End-to-End Telemetry Scenario Testing** — **Not started**


Test normal, suspicious, tampered, and replayed telemetry scenarios through the C4 processing workflow and verify the assessment results and routing outcomes.

**12. C4 -Telemetry Persistence and Quarantine Testing** — **Not started**


Verify that relevant telemetry metadata is stored correctly and that rejected or suspicious records are handled according to the configured security and quarantine policies.

**13. C4 - Automated Regression Testing** — **Not started**


Run the automated test suite after code changes to identify regressions across the trust service, device registry, runtime integration, and security controls.

**14. C4 - Test Results Analysis and Documentation** — **Not started**


Record test outcomes, investigate failures, document limitations, and prepare evidence of C4 testing and evaluation for PP1 and the final project report.

**15. C4 - Frontend Dashboard Validation** — **Not started**


Verify that the C4 dashboard displays the correct trust assessment, security status, and routing outcome for valid, tampered, and replayed telemetry.


### 09 – Documentation & Proposal (9 tasks)

**1. C4 - C4 Component Proposal Preparation** — **Not started**


Prepare the Component 4 proposal section describing the problem statement, objectives, proposed solution, and expected contribution to the GeoNex landslide early-warning system.

**2. C4 - Literature Review and Related Work** — **Not started**


Review research papers and existing approaches related to IoT device authentication, telemetry integrity, replay attack prevention, behavioural anomaly detection, and machine learning-based trust assessment.

**3. C4 - Data & AI Model Documentation** — **Not started**


Record the dataset characteristics, preprocessing techniques, feature selection, model configurations, training procedure, and evaluation metrics used in Component 4.

**4. C4 - Security Mechanism Documentation** — **Not started**


Explain telemetry integrity verification, freshness validation, replay protection, device lifecycle management, and fail-closed security handling

**5. C4 - Implementation and Integration Documentation** — **Not started**


Document the implementation of the C4 trust service, device registry, runtime feature extraction, machine learning integration, telemetry persistence, and security routing workflow.

**6. C4 - Testing and Evaluation Report** — **Not started**


Prepare test documentation covering unit tests, integration tests, tampered and replayed telemetry scenarios, model evaluation results, limitations, and validation evidence.

**7. C4 - Research Progress and Diary Updates** — **Not started**


Maintain the individual research diary, weekly progress updates, task records, and evidence of completed hardware and software development activities.

**8. PP1 Presentation and Viva Preparation** — **Not started**


Prepare presentation slides and supporting evidence explaining the C4 objectives, architecture, methodology, implementation, evaluation results, challenges, and individual research contribution.

**9. Final Research Report Preparation** — **Not started**


Organize the Component 4 content for the final report, ensuring consistency between the proposal, implemented system, experimental results, and conclusions.


## Evidence and reporting recommendations

1. **Do not state that security validation is complete solely from task status.** Detailed C4 testing tasks are still marked Not started.
2. **Validate the training datasets and splits.** Provide provenance, label definitions, device-disjoint splits, contamination/leakage checks, and class balances.
3. **Demonstrate the models.** Preserve metrics on held-out test sets, false positive/negative rates, inference examples, features, model artifact versions and explainability.
4. **Demonstrate the trust-gate behavior.** Supply positive and negative tests for identity, signature/integrity, freshness, replay, revoked devices, missing features, and quarantine/security review.
5. **Verify end-to-end integration.** Show device packet → mandatory C4 verification → runtime feature extraction → behavioral model → final trust decision → storage/dashboard.
6. **Repair Planner metadata.** Assign six unassigned completed C4 tasks, reconcile 0/27 checklist items, and update overlapping integration/testing/documentation tasks to match actual verified evidence.
7. **PP1 materials.** Present architecture, threat model, contribution, dataset provenance, methods, comparisons, results, limitations and next steps. Do not claim quantitative performance absent measured results.

---
**Generated directly from the latest uploaded Microsoft Planner workbook.**
