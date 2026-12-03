# Indoor PM2.5 event analysis — exploratory findings

## Purpose and scope

This document records an exploratory analysis of the user-provided Qubo AQI CSV and defines a defensible path to distinguish four hypothesised activities from the existing data stream:

1. Door opened and then closed.
2. Door left open for a sustained period.
3. A smoke-like particle event believed to originate in the bathroom.
4. Slow outdoor-air ingress through gaps / forced airflow, potentially overlapping with one of the first three.

**Hardware constraint:** use the existing purifier PM2.5 stream only. Do not require, propose, or assume a second indoor sensor. The existing hourly Open-Meteo/CAMS outdoor PM2.5 series is an ambient reference, not additional indoor hardware. Existing purifier state and weather API fields may be used when present.

This is an observational dataset, not a labelled experiment. The event labels below are hypotheses based on signal shape, not confirmed records of what a person did. PM2.5 alone cannot chemically identify cigarette smoke, determine door position, or prove a pressure-driven leak.

## Dataset and quality

CSV snapshot: 1,727 one-minute rows from 2026-12-02 18:17 to 2026-12-03 23:23 IST (about 29 hours).

| Measure | Result |
| --- | ---: |
| Indoor PM2.5 mean | 81.88 µg/m³ |
| Indoor PM2.5 median | 81 µg/m³ |
| Indoor PM2.5 range | 10–208 µg/m³ |
| Outdoor PM2.5 mean | 148.53 µg/m³ |
| Outdoor PM2.5 median | 163 µg/m³ |
| Outdoor PM2.5 range | 86.6–186.3 µg/m³ |
| Outdoor US AQI mean | 233.32 |
| Indoor below outdoor, paired rows | 96.35% |
| Median indoor/outdoor ratio | 0.612 |
| Pearson correlation of concentration levels | 0.113 |
| Pearson correlation of one-minute first differences | 0.028 |

The level correlation is weak. The first-difference correlation is also close to zero. This argues against treating indoor PM2.5 as a simple immediate copy of outdoor PM2.5.

The local correlation during 17:20–19:45 IST on Dec 3 is about 0.825, but both series trend upward in that interval. It is not independent evidence of infiltration: shared trend, hourly outdoor updates repeated across minute rows, and autocorrelation can inflate a level correlation. Use detrended / first-difference and lagged analyses before assigning an ingress label.

Purifier state was effectively constant in this export: ON, manual mode, fan speed 3, child lock off; filter life changed from 100% to 99%. This prevents comparison of fan speeds or an estimate of purifier causal effect / CADR.

Observed sampling gaps greater than one minute:
- 11 minutes ending at 00:28 IST on Dec 3 (last preceding row is 00:17).
- 2 minutes ending at 03:28 IST.
- 10 minutes ending at 12:52 IST (last preceding row is 12:42).

Do not interpolate these gaps as if they were real measurements. Event onset, peaks, and decay estimates that cross a gap must be marked uncertain or censored.

### Aggregation integrity warning

At 23:07 IST on Dec 3, the export reports instantaneous indoor PM2.5 = 205, avg_pm25 = 459.571, sample_count = 21. If avg_pm25 is the within-minute arithmetic mean of the same PM2.5 samples, it cannot exceed the maximum of those samples (and is inconsistent with the displayed instantaneous value). The repository's minute upsert uses a weighted running-average formula and increments sample_count; audit the count/average update path and source semantics before using avg_pm25 as a model target. The CSV does not include min_pm25/max_pm25, so this invariant cannot be fully diagnosed from this export alone.

For initial event segmentation, prefer the instantaneous indoor_pm25 field after basic range / duplicate / timestamp checks. Treat avg_pm25 as a secondary feature only after its aggregation invariant is validated. Never allow one anomalous average field to dominate the event detector.

## Candidate episodes in this CSV

Times are IST. Boundaries are approximate windows for review, not confirmed action timestamps. The episode list intentionally permits overlapping source and transport hypotheses.

### 1. Dec 2, about 20:16–22:48 — gradual rise and sustained plateau

- Indoor starts near 16–19, begins rising around 20:27, and reaches 165 at 21:20.
- It remains broadly elevated around 110–125 for much of the following hour.
- It then falls to about 76 by 22:48.
- Outdoor PM2.5 moves from about 173.7 to 186.3 while indoor rises much more dramatically.

Interpretation: a sustained exposure / transport state. A door held open followed by closure is compatible with the ramp–plateau–fall shape. A continuing adjacent-room source is also compatible. The sensor cannot prove the door was open.

### 2. Dec 2, about 22:49–00:00 — distinct second pulse

- Indoor is about 76 at 22:49, rises rapidly, peaks at 170 at 23:07, and falls to about 74 by midnight.
- Outdoor remains roughly 185–186 during most of the pulse.

Interpretation: a distinct indoor/adjacent particle pulse is more plausible than a contemporaneous outdoor spike. A brief door event, smoke-like burst, or other indoor aerosol could produce this shape. The dip before the pulse makes it important not to merge it blindly with episode 1.

### 3. Dec 3, 00:00–05:49 — overnight rise, plateau, decay and secondary bump

- Indoor rises from about 74 at midnight to 134 at 01:29.
- It then declines to about 74 around 02:28.
- A secondary bump reaches about 92 around 02:48.
- By about 05:49 it is near 27.
- Outdoor PM2.5 declines over the same broad period, from around 185 to around 160.

Interpretation: multi-stage event with a long recovery. The secondary bump may be a new short event or a fluctuation on the recovery tail. The 11-minute gap near 00:17–00:28 weakens confidence in the initial event boundary. A single exponential fitted across the entire interval would be misleading; fit separate decay segments only after change-point detection and stable-baseline checks.

### 4. Dec 3, about 08:17–12:40 — major morning event with repeated peaks

- Indoor rises from about 32 to a maximum of 208 at 09:19.
- Secondary increases include about 160 at 09:53 and about 163 at 10:28.
- It subsequently declines to about 21 by 12:40.
- Outdoor is nearly flat around 175–176 during the initial rise, then falls toward about 110.6 by the end.

Interpretation: strong indoor or adjacent-space particle event; repeated peaks and a long tail are compatible with repeated source bursts, smoke-like aerosol, or source plus open-door transport. The initial rise is not explained by a simultaneous outdoor rise. This is the strongest smoke-like candidate in the export, but not proof of cigarette smoking: PM2.5 cannot identify chemical composition or source location.

### 5. Dec 3, about 12:53–16:19 — afternoon rise and broad plateau

- There is a 10-minute sampling gap immediately before this window.
- Indoor is about 34 at 12:53, rises to about 108 around 13:40, remains around 90–100 for a while, then trends down toward the 60s/70s.
- Outdoor falls from around 110.6 toward 86.6.

Interpretation: sustained indoor/adjacent particle event is more consistent with the initial rise than simple outdoor-driven ingress. A held-open door or continuing source is plausible. The end of recovery is not cleanly observed within this window.

### 6. Dec 3, about 17:20–19:44 — slow deterioration while outdoor also rises

- Indoor rises from about 52 to 126.
- Outdoor rises from about 98.5 to 134.1.
- The level correlation within this selected interval is about 0.825.

Interpretation: compatible with delayed outdoor-air ingress through gaps, but not sufficient to prove it. The shared upward trend, hourly outdoor sampling, and possible concurrent indoor source are confounders. This should be labelled “ambient-linked slow rise candidate”, not “confirmed leak”.

### 7. Dec 3, about 19:45–23:23 — elevated background with late excursions

- Indoor remains elevated and trends upward overall, with a peak of 205 at 23:07 and 164 one minute later.
- Outdoor rises more modestly from about 134.1 to 143.9.
- The 23:07 row also contains the avg_pm25 integrity anomaly described above.

Interpretation: potentially mixed slow ingress plus one or more indoor particle events. Treat the 23:07 instantaneous jump as a candidate excursion with a data-quality flag, not a clean labelled event.

## What the signal can and cannot distinguish

| Hypothesis | Useful signal shape | What remains unobservable |
| --- | --- | --- |
| Door opened then closed | abrupt positive change, short exposure window, identifiable recovery onset, relatively compact excess-area pulse | exact door action and door state |
| Door left open | rise followed by sustained elevated plateau; later change point into decay | whether the plateau is caused by an open door or continuous source |
| Bathroom smoking | strong or repeated particle bursts, high excess area, slow residual tail, no matching outdoor rise | chemical composition, smoking vs incense / cooking / dust, exact source room |
| Gap / forced-air ingress | slow baseline drift, outdoor rise precedes indoor rise, repeated lagged response, indoor/outdoor ratio convergence | pressure differential, leakage path, actual airflow direction |

The four labels must not be mutually exclusive. A door may be left open while smoke enters; gap ingress may raise the baseline before a separate burst. Model transport and source as separate label dimensions.

## Recommended event-detection pipeline

### 1. Data quality and timebase

- Parse timestamps as UTC and display / analyse in the configured local timezone (IST for this export).
- Preserve the original minute rows; do not silently fill missing minutes.
- Mark gaps, duplicate minutes, non-finite values, impossible ranges, and suspicious aggregation fields.
- Use outdoor PM2.5 at its actual hourly timestamp / cadence. Do not pretend the repeated minute-joined values are independent minute observations.
- Use purifier state / fan / mode / filter-life as contextual covariates, not as event labels.

### 2. Dynamic baseline and event segmentation

Build a robust local baseline from a trailing 60–120 minute window, excluding the candidate event itself. A rolling lower quantile or median of known quiet periods is preferable to a global fixed threshold.

Compute:
- 1-, 3-, 5-, 10- and 30-minute smoothed indoor PM2.5.
- Residual above dynamic baseline.
- Robust slope / first difference.
- Local median absolute deviation (MAD).
- Excess area above baseline (AUC).
- Time to peak, peak prominence and count of secondary peaks.
- Plateau fraction and plateau slope.
- Recovery start and time-to-baseline.

Use a state machine or change-point detector:
1. Quiet / baseline.
2. Candidate rise (e.g. positive residual and persistent slope).
3. Active / plateau.
4. Recovery (persistent negative slope).
5. Closed event after residual remains near baseline for a configurable quiet period.

Thresholds should be calibrated from the user's own reviewed events, not hard-coded as universal AQI cutoffs. Require persistence across several observations to suppress one-minute noise. Do not let a missing-data gap count as persistence.

### 3. Recovery fingerprint

For a completed event, estimate pre-event baseline B and post-event baseline C∞ from stable windows. Model excess concentration only when the decay segment is monotonic enough:

    excess(t) = C(t) - C∞
    excess(t) ≈ A × exp(-t / τ)
    half-life = ln(2) × τ

Record t50 (time to remove half the event's excess), t80 / t90 if estimable, and time to return within a tolerance of baseline. If another peak occurs, a gap interrupts the segment, or baseline drifts, mark the fit as censored / multi-phase rather than forcing one τ.

A recovery half-life is a fingerprint of the combined room + source + purifier state. It is not purifier CADR and cannot alone identify the event source.

### 4. Multi-label classification

Compute separate scores / labels for:

- Transport: short door-transient candidate, held-open candidate, slow ambient-ingress candidate, unknown transport.
- Source: smoke-like / bursty source, sustained particle source, no clear source, unknown source.
- Data quality: clean, gap-affected, aggregation anomaly, sensor excursion.

Then allow combinations such as held-open + smoke-like source or slow ingress + short burst. Include an explicit unknown / abstain outcome.

### 5. Outdoor linkage

Use lagged regression on aligned hourly outdoor data and indoor changes, not only level correlation. Compare:
- outdoor first difference at its true cadence;
- indoor change over following 5–120 minutes;
- detrended residual correlation;
- response consistency across multiple independent outdoor changes;
- indoor/outdoor ratio, with safeguards when outdoor is near zero;
- periods with no indoor event as controls.

A single rising interval is not enough to infer leakage. Weather API context already available in the project can be considered, but it is not a measurement of indoor pressure or room airflow.

## Validation and reporting

The current CSV contains no ground-truth event labels. It supports exploratory signal descriptions only. No supervised event classifier has been trained or validated on this export. The existing shadow forecast is a separate next-value trend forecast and must not be described as an event classifier.

Before reporting model accuracy:
- collect human-reviewed event labels;
- use chronological train / validation / test splits;
- keep all minutes from one event in the same split to avoid leakage;
- report per-class precision, recall, F1, confusion matrix, false alarms per day, missed events, and abstention rate;
- compare against a rules-only baseline;
- report uncertainty and the number of reviewed events per class.

## Conclusions

The recording contains multiple distinct shapes: a gradual ramp and plateau, a compact pulse, multi-stage overnight recovery, a large repeated-peak morning event, an afternoon sustained rise while outdoor levels fall, and an evening slow rise while outdoor levels increase.

Those shapes justify building an event detector around change points, excess area, plateau duration, repeated peaks, outdoor lag, and recovery fingerprints. They do **not** justify declaring that any specific event was definitely door opening, bathroom smoking, or a leak. Occasional human feedback is the mechanism to turn these hypotheses into a labelled, user-calibrated dataset.
