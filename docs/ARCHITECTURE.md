# Architecture

- **Provider isolation**: external APIs live under `src/freedomquant/data/`.
- **Normalized data**: analysis code consumes stable English column names.
- **Reproducibility**: record source, retrieval time, adjustment mode and data version.
- **Testability**: analysis and strategies accept DataFrames and avoid network calls.

A future normalized dataset should include `symbol`, `trade_date`, `report_period`,
`announcement_date`, `source`, `retrieved_at` and `adjustment`.

Financial backtests must use only information available on the simulated date.
Using financial statements before their actual announcement date creates look-ahead bias.
