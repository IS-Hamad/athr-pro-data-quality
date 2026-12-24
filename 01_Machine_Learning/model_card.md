# ATHR PRO - Project Cancellation Risk Model Card

## Status
Exploratory prototype only. Not approved for operational decisions or automated intervention.

## Intended use
Demonstrate a reproducible classification workflow over the synthetic PMO project dataset and identify the limitations of trying to predict project cancellation with the currently available labels.

## Target
- `Cancelled` = 1
- `Completed` = 0
- `In Progress` and `On Hold` are excluded because their final outcomes are not yet known.

## Dataset size and imbalance
- Clean PMO snapshot: 320 projects.
- Eligible final outcomes: 301 projects.
- Completed: 284 (94.4%).
- Cancelled: 17 (5.6%).

## Features used
- `Planned Budget`
- `Complexity (1-5)`
- `Type`
- `Methodology`
- `Priority`
- `Vendor Dependent`

Identifiers, project names, `Status`, actual cost, actual end date, scope change requests, and team size were excluded. Actual cost/end date and Status are direct leakage risks. The timing/definition of scope changes and team size is not sufficiently documented to prove they are available at the prediction point.

## Method
- Stratified 75/25 holdout, random seed 42.
- Repeated stratified 3-fold cross-validation, 5 repeats (15 validation folds).
- Median imputation for numeric fields and most-frequent imputation for categorical fields occur inside the scikit-learn pipeline, separately within each training fold.
- One-hot encoding for categorical fields; StandardScaler for numeric fields.
- Logistic Regression with `class_weight='balanced'`, C=0.5.
- Decision threshold 0.50 for the reported holdout classification.
- Model selection compared against a prior-only dummy baseline, balanced Random Forest, and balanced Extra Trees.
- SMOTE was not used because there are only 17 cancellation examples; synthetic oversampling could overfit this very small minority class.

## Repeated cross-validation (mean ± standard deviation)
See `outputs/cross_validation_model_comparison.csv` for all metrics.

| Model | Average precision | Balanced accuracy | Cancelled recall | Cancelled precision | ROC-AUC |
|---|---:|---:|---:|---:|---:|
| Balanced Logistic Regression | 0.126 ± 0.062 | 0.564 ± 0.120 | 0.357 ± 0.281 | 0.073 ± 0.047 | 0.623 ± 0.125 |
| Balanced Random Forest | 0.116 ± 0.049 | 0.496 ± 0.044 | 0.033 ± 0.088 | 0.028 ± 0.075 | 0.604 ± 0.115 |
| Balanced Extra Trees | 0.115 ± 0.041 | 0.537 ± 0.099 | 0.180 ± 0.199 | 0.081 ± 0.088 | 0.592 ± 0.125 |
| Prior-only baseline | 0.058 ± 0.007 | 0.500 ± 0.000 | 0.000 ± 0.000 | 0.000 ± 0.000 | 0.500 ± 0.000 |


## Holdout results for selected model
- Test rows: 76 (72 Completed, 4 Cancelled).
- Accuracy: 0.776.
- Balanced accuracy: 0.646.
- Cancelled precision: 0.118.
- Cancelled recall: 0.500.
- Cancelled F1: 0.190.
- Average precision: 0.166.
- ROC-AUC: 0.681.
- Confusion matrix (actual rows / predicted columns; Completed, Cancelled): `[[57, 15], [2, 2]]`.

Interpretation: the model detected 2 of the 4 cancelled projects in the holdout, missed 2, and raised 15 false cancellation alerts among completed projects. Only about 12% of predicted cancellation alerts were correct in this holdout. The recall estimate is highly unstable because it is based on four cancelled test examples. The model's accuracy is lower than an always-Completed baseline because the dataset is severely imbalanced.

## Limitations and safeguards
1. The source data are synthetic/simulated; real-world validity is not established.
2. Only 17 cancelled projects are available. Any holdout metric is unstable.
3. Class-weighted scores are not calibrated probabilities. Treat `Cancelled_Risk_Score_Not_Calibrated` as a ranking score only.
4. Features must be captured at a clearly defined prediction date. A future production dataset should include time-stamped snapshots to prove no information from after the prediction date enters training.
5. Do not use this model to cancel projects, deny resources, evaluate staff, or trigger automatic escalation.
6. A larger and more representative set of labelled outcomes, temporal validation, calibration, and PMO review are required before operational use.

## Reproducibility
For the assembled V2.1 review folder, extract the Stage 1 ZIP inside `01_Machine_Learning` and run from the top-level folder:

```bash
python 01_Machine_Learning/ATHR_PRO_FINAL_PACKAGE/Machine_Learning/train_model.py \
  --input 06_Tableau_Dashboard/tableau_project_summary.csv \
  --output 01_Machine_Learning/ATHR_PRO_FINAL_PACKAGE/Machine_Learning/retrained_outputs
```

The bundled notebook still assumes the legacy `Data_Engineering` folder layout; prefer this command for reproducibility with the assembled V2.1 package. The saved estimator is `outputs/athr_project_cancellation_model.joblib`.
