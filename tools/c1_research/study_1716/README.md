# C1.7.16 – Detecting injected changes in soil moisture

This development study asks whether longer history and neighbour information improve detection of controlled changes in Hollin Hill readings. It does not issue C1 operational decisions. The frozen V2 model and Golden publication policy are unchanged.

## Reproduce

Use Python 3.12 with NumPy, pandas, SciPy and scikit-learn. From this directory run the following with a fresh output directory outside Git.

```powershell
$env:OMP_NUM_THREADS = '1'
$env:OPENBLAS_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
python -B -m unittest -v
python -B study.py "$HOME\Desktop\J26-IT-331\data\external\Moisture_20cm_all_locations.csv" "$HOME\Desktop\C1716_$(Get-Date -Format yyyyMMdd_HHmmss)"
```

Input is data/moisture/Moisture_20cm_all_locations.csv from data_HH.zip, Zenodo record 13118624. The script enforces SHA-256 45c88dca4ff2c346b723ab3e895474edff2c4b70b8a18cabf90d544b8bef3d58. Scaling by 100 and interpreting times as UTC are provisional. Keep source, observations, truth, predictions, reports and manifests outside Git.

## Protocol

Use Jan–Feb 2021 for fitting, Mar–Apr for selecting the threshold maximizing positive F1 per configuration on a 0.05–0.95 grid in 0.05 steps, and May–Jun for development evaluation. Reset history and omit 48 half-hour rows at each split start. The entire period was previously exposed. Sensor 6 is excluded from fitting and validation including peer inputs in transfer runs. All five sensors provide test context in those runs, scored only on Sensor 6. Same-time peers are assumed available offline.

Three base seeds (17160, 17170, 17180) each use split offsets 0, 1, 2. Inject spike, bias, drift, stuck, noise and quantization at 0.1, 0.5 and 2 settings. Stuck uses a held value regardless of amplitude. Positive means numerically changed by injection. Exclude unchanged rows within injections and missing targets. Background readings have unknown natural fault status. No genuine CLEAN or VALID_EVENT labels are established.

Each population and seed compares four feature sets on matched targets. HistGradientBoostingClassifier uses 100 iterations maximum, 15 leaves maximum and 5:1 positive weighting. Hidden injection metadata is excluded. An episode is detected if any changed row alerts. Delay starts at the first changed reading. Scores are uncalibrated.

## Development evidence

Mean positive F1 (%) across three seeds. Episode counts pool seeds. Windows used Python 3.12.15, pandas 3.0.6, NumPy 2.5.4, scikit-learn 1.9.1 and SciPy 1.18.1. Linux used Python 3.12.16, pandas 2.2.3, NumPy 2.3.5, scikit-learn 1.8.0 and SciPy 1.17.0.

| Population and platform | Value | Short | Persistent | Context | Persistent to context episodes |
|---|---:|---:|---:|---:|---:|
| All, Windows | 9.29 | 27.77 | 29.99 | 31.75 | 168 to 162 of 270 |
| All, Linux | 10.00 | 26.16 | 27.02 | 33.10 | 179 to 163 of 270 |
| Sensor 6, Windows | 8.84 | 25.03 | 35.27 | 34.23 | 31 to 27 of 54 |
| Sensor 6, Linux | 11.05 | 27.16 | 32.35 | 32.42 | 30 to 30 of 54 |

All 36 observation and truth files matched after line-ending conversion. Prediction files differed. The cause remains unresolved. On Windows, all-sensor context increased precision from 24.16% to 27.17% while recall fell from 40.71% to 39.65%. Transfer gains were inconsistent. Retain persistent history as a comparison baseline. No deployment choice follows from this experiment.

Future work includes a matched software environment, causal rainfall and peer availability, deployment-specific units and health, genuine independent fault and event labels, and an untouched evaluation period following exposure review. This study excludes rainfall and voltage.
