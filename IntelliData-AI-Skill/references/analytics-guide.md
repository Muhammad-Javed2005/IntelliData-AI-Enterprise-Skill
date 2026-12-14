# Analytics & Visualization Guide

## 1. Recommended Analytical Sequence

1. **Profile First (`inspect_data.py`)**: Review column types, missing-value percentages, duplicate row count, identifier columns, and any mixed-type warnings before interpreting numbers.
2. **Clean Non-Destructively (`clean_data.py`)**: Normalize inconsistent date strings or whitespace and resolve duplicates/missing values into a separate cleaned output file.
3. **Run Statistical & EDA Suite (`analyze_data.py`)**:
   - **Descriptive Stats**: Mean, median, mode, min/max, range, sample variance, sample standard deviation, IQR, and percentiles (`P5`, `P25`, `P50`, `P75`, `P90`, `P95`, `P99`).
   - **Correlations**: Pairwise Pearson `r` across numeric columns. Values `|r| >= 0.75` are flagged as strong; `0.50 <= |r| < 0.75` as moderate. Always explain that correlation does not establish causation.
   - **Outlier Detection**: Combines `1.5 * IQR` fences and `|Z-score| >= 3.0` checks. Flagged rows should be reviewed as either data errors or genuine tail events.
   - **Time-Series & Forecasting**: Groups records by `YYYY-MM`, computes month-over-month percent change, and estimates a simple OLS linear trend projection with explicit caveats regarding seasonality.

## 2. Chart Selection Matrix (`visualize_data.py`)

| Data Pattern | Chart Type (`--chart`) | Notes |
| :--- | :--- | :--- |
| Category + Numeric metric | `bar` or `horizontal_bar` | Uses zero baseline; `horizontal_bar` preferred for long category labels. |
| Date/Period + Numeric metric | `time_series` or `line` | Aggregates by month (`YYYY-MM`) for `time_series`. |
| Single Numeric distribution | `histogram` or `box` | Shows bin frequency (`histogram`) or quartiles/whiskers (`box`). |
| Two Numeric columns | `scatter` | Automatically downsamples large series (>800 points) for SVG legibility. |
| Multiple Numeric columns | `heatmap` | Renders Pearson correlation matrix (`-1.0` to `+1.0`). |
| Part-to-whole share (<=8 groups) | `pie` | Restrict to small category counts; prefer `bar` otherwise. |
| Single headline total | `kpi` | Displays total, mean, and record count. |
