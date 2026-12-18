# VOICE+VISION — NUMBERS (living)

> **Rule: number ya to asal measure hai, ya `NC` (not collected).**
> Andaaza, purana ya doosri lane ka number yahan kabhi nahi. Har number ke
> saath date + source (soak log file / drill) likho. NC ko 0 mat samjho.

## Soak numbers (3-day soak — abhi chala nahi)

| Number | Threshold | Value | Date | Source |
|--------|-----------|-------|------|--------|
| Soak span (hours) | 72 | NC | — | soak start hi nahi hua |
| Wake latency p50 (ms) | — | NC | — | — |
| Wake latency p95 (ms) | ≤ 1500 | NC | — | — |
| Wake latency max (ms) | — | NC | — | — |
| Wake samples (n) | — | NC | — | — |
| False-wake / day | ≤ 1.0 | NC | — | — |
| Voice-ID guest FAR | 0 | NC | — | — |
| Voice-ID owner FRR | ≤ 0.20 | NC | — | — |
| Privacy drills passed | 5/5 roz | NC | — | — |
| Frames on disk (max scan) | 0 | NC | — | — |
| NC noise-cancel (dB) | NC lane tay kare | NC | — | — |
| **Verdict** | PASS | **NC** | 2026-12-18 | design/fixture only |

## Lane numbers (V1–V9 apni rows yahan jodein — ek lane, ek section)

Har lane sirf apna section edit kare taaki parallel lanes takrayein nahi.
Format: `| number | threshold | value/NC | date | source |`

### V10 soak harness (2026-12-18)
| Fixture tests | 12/12 | 12 passed | 2026-12-18 | `tests/test_voice_soak_v10.py` |
| Downloads needed | 0 | 0 | 2026-12-18 | pure stdlib |

### V1–V9
| — | — | NC | — | lanes apni rows jodein |
