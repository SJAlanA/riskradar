# Iterations: MLOps / DevOps (Prediction agent)

## 1. The model had nothing to learn: add past disruptions to the training history

**What failed.** `python -m src.ml.train` at commit `5b21ae5`, then the walk-forward backtest over the replay window (`src/ml/backtest.py`, the eval now in `evals/devops/backtest_eval.py`):

| | Validation AUC | Replay AUC | Early (14-28 days, of 6) | False alarms / 100 supplier-days |
| --- | --- | --- | --- | --- |
| Model | 0.590 | **0.518** | 3 | 27.3 |
| Baseline (90-day late rate) | 0.479 | 0.621 | 5 | 62.1 |

The model was barely better than chance on the replay window and lost to the trailing late rate. Its three "early" flags came from alarming on more than a quarter of all supplier-days (the baseline's five came from alarming on almost two thirds).

**Why.** The planted disruptions are all in the replay window, and training stops before it. The 18 months of training history held only noise and false-alarm blips, so the model never saw a precursor drift followed by a real disruption. There was nothing for it to learn.

**First fix, which made it worse.** Adding 14 past disruptions at random dates put only **one** in the validation split. Validation positives became almost all random background lates, so the hyperparameters and threshold were picked on noise. Validation AUC fell to **0.35**, below chance. A per-feature check ruled out supplier memorisation as the cause: the dynamic features alone also inverted.

**What changed.** `data/generate_synthetic.py` (commit `53634bc`): 20 past disruptions, **one per equal time slot** of the training history, with the same precursor mechanics as the planted ones. They are not in `disruption_truth.csv`, which still lists only the six planted in the window.

**After** (same seed, same training procedure):

| | Validation AUC | Replay AUC | Brier | Precision / recall | Early (of 6) | False alarms / 100 |
| --- | --- | --- | --- | --- | --- | --- |
| Model | 0.565 | **0.669** | 0.181 | 0.63 / 0.38 | 2 | 5.9 |
| Baseline | 0.564 | 0.602 | 0.214 | 0.57 / 0.05 | 0 | 1.0 |

Replay AUC went from 0.52 to 0.67, and false alarms dropped from 27 to 6 per 100 supplier-days. The model now beats the baseline on AUC, Brier and recall. On the charter target it flags **2 of 6** early (D3 at 30 days, D6 operational at 29 days), down from 3 of 6 flagged by alarming on everything, and still short of the ≥ 4 target. The remaining four have no delivery signal until about two weeks before the hit; their warning has to come from the news/event side of the system (Risk agent), not this model.

**Old behaviour runnable:** `git checkout 5b21ae5 -- data/generate_synthetic.py && make train backtest` reproduces the "before" row.
