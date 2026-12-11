# Gold Standard Baseline Summary (Protocol 1.2)

**Status:** Provisional (pending owner 30-cell spot-check: <=1 error overall, 0 errors among adjudicated cells).

## 1. Corpus & Blind Two-Family Adjudication
- **18 Dev / Open-Licence Practice Papers** (committed under [`dev/`](dev/manifest.json)):
  - **17/18** annotated by 3–4 independent readers across at least 2 model families (`neon` Gemini, `carbon` Gemini, `astra` OpenAI, plus `opus` Claude on 8 papers); `pfe2b5151a77e` was annotated by `carbon + neon` after `opus` stopped inside the sandbox without output.
  - **25,552** clusters -> **22,519** majority + **6** deterministic settled + **1,871** ruled by blind `sonnet + hydrogen` agreement (**1,597** kept, **274** dropped as not-a-cell) -> **25,278** final dev cells (**1,156** kept `unresolved` where the two blind judges split; **95.5%** settled).
- **12 Held-Back Papers (Aggregate Only)** ([`heldback-manifest.json`](heldback-manifest.json)):
  - All **12/12** annotated by 3–4 clean readers across at least 2 model families.
  - **20,645** clusters -> **17,580** majority + **80** deterministic settled + **1,935** ruled by blind `sonnet + hydrogen` agreement (**1,723** kept, **212** dropped as not-a-cell) -> **20,433** final held-back cells (**1,050** kept `unresolved`; **94.9%** settled).
  - Encrypted (`age`) and verified byte-for-byte via roundtrip download/decrypt on R2: `rewire-benchmark-sources/private/gold-heldback/gold-ruled-20261211.tgz.age` (`plaintext_sha256=b15e51fba3c4c59be57753ad63be628505dc50fa55aa267307f2c7218298e72f`).

## 2. Stored Extraction Arm Scores Against Dev Gold (`score.py` v4)
Full tables in [`dev-scores-summary.json`](dev-scores-summary.json).

### `dev12` (`dev_selection`, 12 papers)
| Arm | Primary Recall (macro / weighted) | Primary Precision | Primary F1 (macro) | Inventory Recall | Metric / System / Unit Acc |
|---|---|---|---|---|---|
| `v2-sdk-opus` | 0.650 / 0.930 | 0.272 | **0.647** | 0.410 | 0.632 / 0.658 / 0.982 |
| `v2-adk-flash` | 0.422 / 0.031 | 0.338 | **0.515** | 0.317 | 0.570 / 0.901 / 0.982 |

Paired bootstrap (`v2-sdk-opus` minus `v2-adk-flash`, 10,000 resamples):
- Primary F1 diff: **+0.1326** (95% CI `[+0.0526, +0.2218]`)
- Primary Recall diff: **+0.2283** (95% CI `[+0.0818, +0.4034]`)
- Primary Precision diff: **-0.0008** (95% CI `[-0.0191, +0.0229]`)

### `p10-dev6` (6 overlapping dev papers)
| Arm | Primary Recall (macro / weighted) | Primary Precision | Primary F1 (macro) | Inventory Recall |
|---|---|---|---|---|
| `p10-adk-hydrogen` | 0.710 / 0.439 | 0.542 | **0.758** | 0.571 |
| `p10-adk-flash` | 0.601 / 0.349 | 0.518 | **0.695** | 0.381 |
