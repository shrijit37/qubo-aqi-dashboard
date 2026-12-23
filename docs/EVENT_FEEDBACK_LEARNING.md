# Human-feedback event learning — implementation design

## Goal and constraints

Build a gradually improving, user-calibrated classifier for indoor PM2.5 events. It should distinguish the user's four hypotheses while supporting overlapping causes:

- Door opened and closed.
- Door left open.
- Smoke-like bathroom / adjacent-room particle source.
- Slow outdoor-air ingress through gaps / forced airflow.

**No second indoor sensor or new hardware.** Use the existing Qubo indoor PM2.5 readings, existing hourly Open-Meteo/CAMS outdoor context, purifier state, and existing weather API data where useful. The existing outdoor model series is context, not a second indoor sensor.

The system must remain advisory. It must not control the purifier or silently turn an uncertain prediction into a fact.

## Design principle: deterministic segmentation first, adaptive classification second

Do not train a black-box model directly on every minute. The unit of learning is a complete detected event with its shape and recovery, not an individual correlated minute.

Recommended flow:

    minute readings
        -> quality checks / gap flags
        -> robust baseline + change-point segmentation
        -> event feature snapshot
        -> multi-label prediction + confidence / abstention
        -> occasional human review
        -> immutable feedback record
        -> periodic candidate model update
        -> chronological evaluation
        -> promote only if it beats the current model

Keep the detector, feature extractor, classifier, and feedback store independently versioned.

## Human feedback UX: occasional, low-friction, useful

Show a small “Was this event identified correctly?” card only after an event has ended and its recovery window is sufficiently observed.

Suggested cadence:
- Default cap: at most one prompt per day, configurable to a few prompts per week.
- Prioritize high-uncertainty events, model disagreement, new event shapes, and examples near a decision boundary.
- Reserve a small random sample of high-confidence predictions and quiet / no-event windows. Reviewing only uncertain predictions creates selection bias and cannot measure false negatives or calibration.
- Do not prompt during every minute of an active event. Defer until the event is complete.
- Allow “skip / ask later” and remember the prompt cooldown.
- Never infer a label from a skipped prompt.

Suggested controls (multi-select where appropriate):
- Door opened, then closed.
- Door was left open.
- Bathroom smoking / smoke entered from bathroom.
- Other indoor / adjacent-room source.
- Slow air entering through gaps / forced airflow.
- Multiple causes (select any combination).
- No relevant event / false alarm.
- Not sure / cannot remember.

Optional corrections:
- Adjust approximate start and end on the event timeline.
- Mark whether the source was in the room or adjacent.
- Rate memory confidence (sure / somewhat sure / guess).
- “Other” should not require free text; optional notes can be omitted to avoid collecting unnecessary personal details.

Do not force the user to choose one class. Transport and particle source are separate axes. For example, the user may select both “door left open” and “bathroom smoke entered”.

## Event and feedback data model

Keep raw readings immutable. Add versioned event / review tables rather than rewriting readings or forecasts.

### air_events

Suggested fields:
- event_id (stable primary key).
- start_minute, end_minute, peak_minute.
- baseline_before, peak_pm25, baseline_after.
- excess_auc, rise_slope, time_to_peak_min.
- plateau_duration_min, plateau_slope.
- secondary_peak_count, peak_prominence.
- recovery_start_minute, recovery_t50_min, recovery_t90_min, decay_tau_min.
- outdoor_start_pm25, outdoor_peak_pm25, outdoor_lag_min, indoor_outdoor_ratio_start / end.
- gap_minutes, data_quality_flags.
- transport_prediction, source_prediction, per-label confidence.
- feature_snapshot_json (frozen features used for this prediction).
- detector_version, classifier_version, created_at.

### event_feedback

Suggested fields:
- feedback_id, event_id, created_at.
- transport_labels_json and source_labels_json (multi-label).
- no_event / false_alarm flag.
- corrected_start_minute and corrected_end_minute, nullable.
- reviewer_confidence (sure / somewhat sure / unsure).
- prompt_reason (uncertain, disagreement, random audit, new pattern).
- feature_snapshot_version and model_version_seen.
- training_eligible and exclusion_reason.

Keep each review append-only. If a user changes a label later, append a correction / superseding review instead of destroying the original. This allows audit and model rollback.

### event_model_versions

Suggested fields:
- version, created_at, feature_schema_version.
- training_feedback_ids / dataset fingerprint.
- algorithm and parameters.
- validation metrics by class.
- previous_version, promoted_at, rollback_reason.

Do not store raw free-text diary content by default. Do not store precise personal activity beyond the event labels the user explicitly chooses.

## Feature design

Compute event-level features from existing signals:

### Shape and magnitude
- Baseline-relative peak and peak prominence.
- Maximum and robust average rise slope.
- Time from onset to peak.
- Excess AUC (integral above pre-event baseline).
- Event duration and plateau fraction.
- Number, spacing and prominence of secondary peaks.
- One-minute noise / MAD and short-vs-long moving averages.

### Recovery
- Recovery onset delay after peak.
- t50 / t80 / t90 of excess concentration.
- Exponential decay τ when a single stable decay segment exists.
- Multi-phase / interrupted-decay flag.
- Whether the event returned to baseline before the next event.

### Ambient linkage
- Outdoor PM2.5 change at its true hourly cadence.
- Indoor response at candidate lags (5–120 minutes).
- Detrended / first-difference response, not level correlation alone.
- Indoor/outdoor ratio change and convergence.
- Whether outdoor is flat / falling during indoor rise.
- Existing outdoor temperature, humidity, pressure and wind as optional contextual covariates, with an explicit warning that these do not measure indoor pressure or airflow.

### Quality / operating context
- Missing-minute count and longest gap in event.
- avg_pm25 aggregation-invariant flag.
- Purifier on/off, fan speed, mode, filter life.
- MQTT / shadow-refresh source mix if available.

Normalize features against the user's own rolling baseline where possible. Keep units and feature schema versioned.

## Learning strategy: improve safely as labels accumulate

### Phase 0 — rules + personal calibration (first implementation)

Start with transparent rules and class-specific feature summaries. For each reviewed label, update per-class medians / robust ranges for features such as rise slope, plateau fraction, excess AUC, secondary peaks and recovery t50.

Use robust scaling (median and MAD / IQR) and a simple nearest-prototype or distance-to-class-profile score. This is suitable for sparse labels and easy to explain. Do not let a single review move a threshold dramatically; use shrinkage toward the initial rule thresholds and minimum sample counts.

### Phase 1 — calibrated multi-label classifier

Once there are enough reviewed examples, compare a regularized logistic model per label against the rules / prototype baseline. A practical initial gate is at least 10 positive reviewed events for a label and a comparable set of negative examples; this is a starting criterion, not a guarantee of statistical sufficiency. If counts are lower, remain in Phase 0.

The app currently keeps its forecast model pure Python standard library because the container is intentionally lightweight. Prefer a small pure-Python implementation or the prototype approach first. Do not add scikit-learn / NumPy to the production image without a deliberate dependency and image-size review.

### Phase 2 — periodic, not instant, updates

Human feedback should not immediately rewrite the live model. Instead:
1. Append the review.
2. Recompute candidate class profiles / model in a background or explicit maintenance task.
3. Evaluate it on a chronological holdout of reviewed events.
4. Compare it with the current model and rules baseline.
5. Promote only if it improves agreed metrics without unacceptable regressions.
6. Retain the previous model version and make rollback trivial.

Never use the model's own unreviewed predictions as ground-truth labels. Pseudo-label self-training can reinforce a wrong assumption (for example, repeatedly calling every slow rise a leak).

### Phase 3 — active learning prompt selection

Use a small review budget. Rank completed events by:
- low maximum class confidence / high entropy;
- disagreement between rule-based and adaptive predictions;
- unusual feature distance from all known class profiles;
- underrepresented class;
- random audit probability, including high-confidence examples and quiet windows.

Apply a prompt cooldown and avoid repeatedly asking about the same event. A quiet-window audit is important because an event detector can miss events entirely; reviewing only detected events measures classification quality conditional on detection, not event recall.

## Confidence, abstention and overlapping labels

Return separate probabilities / scores for transport and source labels. Example output:

    transport: held_open_candidate (0.78)
    source: smoke_like_bursty (0.63)
    quality: gap_affected (false)
    explanation: long plateau, repeated peaks, slow decay
    status: ask_for_feedback

These numbers are illustrative, not calibrated performance.

Use three outcomes:
- confident prediction;
- ambiguous / ask occasionally;
- unknown / abstain.

A smoke-like label must never be rendered as “confirmed cigarette smoking”. PM2.5 does not identify chemical composition. The user feedback may label an event as smoking, but model output remains a sensor-based inference and should be phrased as “smoke-like pattern” unless the user explicitly confirms the activity.

## Evaluation and promotion gates

Track metrics per label and per dimension:
- precision, recall, F1 and confusion matrix;
- false alarms per day;
- missed events found through quiet-window reviews;
- abstention / unknown rate;
- calibration (e.g. Brier score or reliability bins);
- performance by event duration and data-quality condition;
- performance on new future events, not random minute splits.

Keep every minute from the same event in one split. Prefer chronological holdout (train on older reviewed events, test on newer ones). Report confidence intervals or at least sample counts; a small number of labels must not be presented as strong accuracy.

Promote only if the candidate beats the current rules / prototype baseline on held-out events and does not materially worsen high-cost errors. Keep a shadow period after promotion, log both old and new predictions, and provide rollback.

## Integration with the existing repository

Current foundations:
- app.py stores minute-level readings in SQLite, including indoor PM2.5, minute average, sample count, source and purifier state.
- outdoor PM2.5 / AQI is stored separately at hourly cadence.
- forecast.py / forecast_store.py provide a pure-standard-library shadow forecast and outcome scoring. That forecast predicts a future concentration trend; it is not an event detector or labelled classifier.
- night_air.py already performs evidence-oriented lag / ratio / decay analysis for the post-sunset hypothesis, with explicit limitations.
- Existing tests use unittest and synthetic time series.

Recommended implementation sequence:
1. Add pure functions in a new event_detection.py for quality flags, dynamic baseline, segmentation, event features, decay fitting and rule scores. No database or HTTP dependencies.
2. Add synthetic tests for short pulses, held plateaus, repeated bursts, slow ambient-linked ramps, mixed events, gaps, missing data, baseline drift and outlier aggregation.
3. Add SQLite schema + migration for air_events, event_feedback and model versions. Keep raw readings and forecast_log unchanged.
4. Add read-only event history API and a protected feedback POST endpoint with validation, CSRF / Origin checks consistent with existing write routes.
5. Add a compact Insights event timeline and occasional feedback card. Keep prompt cooldown server-side so multiple devices do not ask repeatedly.
6. Add a training / evaluation module that rebuilds candidate profiles from reviewed feedback and logs metrics. Keep predictions shadow-only until validated.
7. Add a manual export / delete path for event feedback and model reset so the user can correct or remove labels.

Keep this work separate from forecast control. The dashboard is currently read-only and the new classifier must remain read-only too.

## Acceptance criteria for a first implementation

- No second indoor sensor or new hardware is required.
- A data gap cannot be interpreted as a flat / clean interval or as recovery.
- Event segmentation is deterministic for the same input and detector version.
- Each event has an explainable feature snapshot and explicit quality flags.
- Human labels are multi-label and can represent “no event” / “not sure”.
- Feedback is append-only and tied to the exact prediction / feature version shown to the user.
- Prompt frequency is capped and uncertainty / disagreement / random audits guide selection.
- No unreviewed model prediction becomes a training label.
- Candidate updates are evaluated chronologically and promoted only when they beat the baseline.
- Model versions can be rolled back; the model never controls the purifier.
