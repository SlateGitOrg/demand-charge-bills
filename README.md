# demand-charge-bills

[![CI](https://github.com/SlateGitOrg/demand-charge-bills/actions/workflows/ci.yml/badge.svg)](https://github.com/SlateGitOrg/demand-charge-bills/actions/workflows/ci.yml)

![demand-charge-bills](assets/hero.png)

demand-charge-bills bills a grocery chain's electricity the way a demand tariff does: by meter-read cycle, with an 80% ratchet that carries a summer on-peak peak into the next 11 bills. It traces every bill to the 15-minute interval that set it, prices what shaving 1 kW from any interval would save across all the bills it touches, reconciles the result against utility bills, and exports a Power BI project (PBIP, TMDL and DAX) that is checked statically against the exported data. All meter data is synthetic and generated from a seed.

## The problem

A regional grocery chain's energy manager reports kWh by store in Power BI, but about a third of each electricity bill is a demand charge set by the single highest 15-minute interval of the billing cycle. The tariff's ratchet makes it worse: billed demand is at least 80% of the highest summer on-peak interval in the preceding 11 cycles, so one refrigeration failure, or a defrost cycle that overlaps the afternoon air-conditioning peak, keeps raising the bill for a year. A kWh dashboard cannot show which interval set a bill, how much the ratchet cost, or what shaving one kilowatt would save.

## How it works

```mermaid
flowchart LR
    GEN["Seeded interval generator<br/>8 stores, 15-minute kWh"] --> DB[("DuckDB<br/>interval-start UTC")]
    TAR["tariff.yaml<br/>TOU, demand rate, ratchet"] --> ENG["Billing engine<br/>cycle bills"]
    DB --> ENG
    ENG --> SET["Setter tracing<br/>interval and premium"]
    ENG --> SHV["Counterfactual shave<br/>1 kW clipped, re-billed"]
    ENG --> REC["Reconcile<br/>vs utility bills"]
    ENG --> EXP["export-pbi<br/>CSV aggregates"]
    SET --> EXP
    SHV --> EXP
    EXP --> PBI["PBIP model<br/>TMDL + report"]
    REG["Measure registry<br/>metrics.py"] --> VAL["validate-pbi<br/>static checks"]
    PBI --> VAL
```

1. `generate` builds 8 stores of meter data for January 2023 to December 2025 and writes it to a git-ignored DuckDB file, together with each store's meter read schedule (28 to 33 days apart, reads at 00:00 local) and the utility bill fixtures in `data/bills/`.
2. The meter layer stores the interval **start** in UTC. A cycle is `[read at 00:00 local, next read at 00:00 local)` by interval start, so an interval that ends at 00:00 on a read date belongs to the earlier cycle.
3. The engine summarises each cycle (kWh by period, peak, summer on-peak peak) and bills them in order. Ratchet demand is 80% of the highest summer on-peak interval in the preceding 11 cycles that exist; billed demand is `max(actual peak, ratchet demand)`.
4. `setters` names the interval that set each bill, in the same cycle or an earlier one when the ratchet binds, and the premium `(billed - peak) x demand rate`.
5. `shave` clips one interval by 1 kW, re-bills the store and reports the saving in each affected cycle. `shave --top N` ranks each cycle's peak interval.
6. `export-pbi` writes the aggregates the model imports (`powerbi/data/`, committed). `validate-pbi` checks the PBIP against them and against the measure registry.

## Quick start

Python 3.11 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
source .venv/bin/activate

demand-charge-bills generate                                   # data/demand-charge-bills.duckdb and data/bills/*.csv
demand-charge-bills bill --store S03 --since 2024-07-01 --limit 13
demand-charge-bills setters --store S03 --since 2024-08-01 --limit 4
demand-charge-bills shave --store S03 --top 5
demand-charge-bills shave --store S03 --interval "2024-07-16 15:45"
demand-charge-bills reconcile
demand-charge-bills export-pbi                                 # powerbi/data/*.csv
demand-charge-bills validate-pbi
pytest -q
```

`--interval` takes a local interval-start time, or a timestamp with a UTC offset (`2024-07-16T20:45:00Z`). A local time that occurs twice (the fall-back hour) or never (the spring-forward hour) is refused until you give an offset.

To open the report, open `powerbi/StoreEnergy.pbip` in Power BI Desktop and set the `DataFolder` parameter to the absolute path of `powerbi/data/` with a trailing slash. CI does not open Power BI; `validate-pbi` is a static check.

## Example output

All of it comes from `demand-charge-bills generate` on the default seed (800,928 intervals: seven stores with 1,096 days of data and S05 from its opening on 2024-03-01).

S03's 13 bills around the planted compressor failure on 2024-07-16. The 369.0 kW interval sets the 2024-08-09 bill and, through the ratchet, the next 11:

```
Store S03: 13 cycles
 read date      kWh  peak kW  ratchet kW  billed kW  setter            premium $    total $
----------  -------  -------  ----------  ---------  ----------------  ---------  ---------
2024-07-10  150,864    287.9       257.1      287.9  2024-07-01 14:15       0.00  15,572.75
2024-08-09  149,505    369.0       257.1      369.0  2024-07-16 15:45       0.00  16,887.85
2024-09-10  150,490    278.5       295.2      295.2  2024-07-16 15:45     250.32  15,678.16
2024-10-12  138,337    248.6       295.2      295.2  2024-07-16 15:45     697.92  14,360.87
2024-11-09  115,598    214.4       295.2      295.2  2024-07-16 15:45   1,210.92  11,910.78
2024-12-11  132,014    214.2       295.2      295.2  2024-07-16 15:45   1,215.12  12,961.43
2025-01-09  119,346    212.3       295.2      295.2  2024-07-16 15:45   1,242.72  12,150.67
2025-02-10  131,745    212.1       295.2      295.2  2024-07-16 15:45   1,245.72  12,944.21
2025-03-10  115,106    210.7       295.2      295.2  2024-07-16 15:45   1,267.32  11,879.27
2025-04-11  131,580    213.3       295.2      295.2  2024-07-16 15:45   1,228.32  12,933.65
2025-05-10  123,361    257.2       295.2      295.2  2024-07-16 15:45     569.52  12,407.60
2025-06-08  131,074    291.2       295.2      295.2  2024-07-16 15:45      60.12  13,282.83
2025-07-07  141,493    291.8       295.2      295.2  2024-07-16 15:45      51.12  15,031.80
```

Shave value of S03's candidate intervals. Clipping 1 kW from the failure interval saves $15 in its own cycle and $12 (0.8 x $15) in each of the 11 bills the ratchet carries it into, $147.00 in all:

```
Top 5 intervals to shave by 1 kW
#  store  interval                   kW  bills  value $
-  -----  ----------------------  -----  -----  -------
1  S03    2024-07-16 15:45-05:00  369.0     12   147.00
2  S03    2023-08-29 14:00-05:00  321.4      8    99.00
3  S03    2023-01-22 08:00-06:00  211.7      1    15.00
4  S03    2023-02-19 14:15-06:00  223.9      1    15.00
5  S03    2023-05-08 14:00-05:00  256.5      1    15.00
```

Reconciliation against the utility bill fixtures. These fixtures are not independent utility data: `generate` writes the engine's own bills as utility bills and changes one row, so the S07 bill read on 2024-09-12 bills demand 10% above the meter peak and every other bill matches because it is a copy. The run shows the reconcile workflow, not agreement with a real utility (see Tests for the hand-keyed bills that do check the engine):

```
Compared 268 utility bills with 268 engine bills.
1 bill(s) differ by more than $1.00:
  S07 read 2024-09-12: engine $13,412.96, utility $13,796.96 (difference $384.00)
    differing determinant: billed_demand_kw (engine 256.000, utility 281.600)
```

Static validation of the Power BI project:

```
validate-pbi: powerbi/StoreEnergy.pbip
  tables         5 (1080 CSV rows checked)
  columns        46 (headers and types match the CSV files)
  relationships  4 (keys resolve and are unique on the one side)
  measures       10 (names and DAX match the registry)
  kW lint        7 kW columns summarizeBy none; measures use MAX or MAXX only
  report         3 pages, 14 visuals, 36 field bindings resolved
OK
```

## Design decisions

- **Integer energy, Decimal money.** Interval kWh is carried as integer hundredths of a kWh (meters read to 0.01 kWh), so 25 units are exactly 1 kW and every sum is exact; kW and dollars are `Decimal`. Bills reproduce hand arithmetic to the cent and the exported CSVs do not depend on floating-point summation order. The cost is a conversion at the edges.
- **Interval-start UTC storage.** Meters report interval-ending local time, which is ambiguous in the fall-back hour and skips an hour in spring. Storing interval start in UTC makes day lengths of 92 and 100 intervals fall out of the data, and puts the interval ending at 00:00 on a read date in the earlier cycle without special cases.
- **A shaved kW keeps its energy.** The counterfactual lowers the interval's demand for the peak calculation only; the kWh it represents is assumed to move to another time. The saving is therefore the demand charge alone, which is what makes the closed form exact: the demand rate once in the clipped cycle plus the ratchet fraction of it in every later cycle where the ratchet still binds. The cost is that it ignores the small energy-rate difference when load moves from on-peak to off-peak.
- **Candidates are each cycle's peak interval.** Only an interval that sets a bill can have shave value, and a cycle's overall peak is the only one that can set its own bill. Intervals that merely set the summer on-peak figure but are not the overall peak of their cycle are not ranked. Ties in the ratchet source go to the earliest cycle, and ties in the ranking to store then time.
- **Demand is never summed.** Every `*_kw` column has `summarizeBy: none` and the two kW measures (`Peak kW`, `Billed Demand kW`) use `MAX` or `MAXX`; `validate-pbi` fails otherwise. `Load Factor %` is therefore a cycle-hours-weighted mean of per-cycle load factors rather than a ratio of summed kW.
- **Fact rows filter nothing but themselves.** Relationships are single-direction many-to-one, so a table row from `FactSetter` cannot filter a `FactCycle` measure: the setter table would show the store's total premium on every row. It uses `Setter Premium`, a measure over `FactSetter[ratchet_premium]`, and `validate-pbi` fails any visual that puts a table's columns next to a measure that table does not filter. Report-level aggregations of kW columns must be Max (code 4 in the semantic query schema's `QueryAggregateFunction`: 0 Sum, 1 Average, 2 Distinct count, 3 Min, 4 Max, 5 Count).
- **Shave value is a what-if per row, not a total.** Each `FactShaveValue` row prices one interval on its own. Rows from the same store share a ratchet chain, so shaving two of them does not save the sum of the two values, and `Shave Value` over many rows is not an achievable saving. Read it for one interval, or for a ranking.
- **The cycle charts show one store.** The store slicer opens on S01 and the cycle charts use the store's cycle number as the axis; clear the slicer and the `Peak kW` and `Billed Demand kW` lines take the maximum across stores for each cycle number.
- **The model is validated statically.** Power BI cannot run in CI, so the tested Python in `metrics.py` is the reference and the DAX in the TMDL must equal the registry text. The report definition has not been opened in Power BI Desktop by the tests; the page layout is written to the PBIR format but its rendering is unverified.

## Testing

134 tests, run with `pytest -q`; the suite generates the full data set once per session and runs offline.

- Hand-computed three-cycle fixture: billed demand 300, 240 and 260 kW, demand charges $4,500, $3,600 and $3,900, plus cycle 1 energy and total worked by hand (including the 25-hour fall-back day in cycle 3).
- Shave value: exactly $27.00 on the fixture, and a property test of the closed form over random peaks.
- Meter conventions: interval-ending timestamps at a cycle boundary, 92-interval and 100-interval days, and every cycle's kWh against an independent SQL sum.
- Reconciliation: the bundled utility bills are the engine's own with S07 edited, so they only exercise the workflow; three bills keyed in by hand from the hand fixture are reconciled against the engine as the independent check, and a wrong hand-keyed demand is flagged. A utility bill with no engine cycle, an engine cycle with no utility bill, and a bill that differs only in its total are each flagged, so a short bills directory does not pass.
- Planted patterns recovered: S03 setter of every ratchet-bound cycle after the failure and the premium total to the cent, S05's short ratchet history, S07 as the only reconciliation difference, S08's EV load.
- Power BI: committed CSVs equal a fresh export, validation passes, and mutations (summed Peak kW, a missing column, an unregistered measure, a wrong value type, a broken key, a broken report binding, a fact table's rows next to a measure it does not filter, and a non-Max aggregation of a kW column) each fail, while a Max passes.

## Project layout

```
tariff.yaml                     time-of-use tariff, demand rate, ratchet
src/demand_charge_bills/
  tariff.py                     tariff loading and validation
  generator.py                  seeded 8-store interval and read-schedule generator
  meter.py                      DuckDB storage, UTC conversion, cycles, cycle summaries
  billing.py                    bill arithmetic (Decimal) and the ratchet
  engine.py                     DuckDB + tariff -> bills
  setters.py                    setter tracing and ratchet premium
  shave.py                      counterfactual shave values and ranking
  reconcile.py                  bills against utility bill fixtures
  fixtures.py                   utility bill fixtures, with the planted S07 error
  export.py, schema.py          CSV tables for the Power BI model
  metrics.py                    measure registry (names, DAX, Python reference)
  validate.py                   static PBIP validation
  cli.py, render.py             typer commands and text tables
data/bills/                     utility bill fixtures, one CSV per store
powerbi/                        PBIP project and data/ CSV tables
tools/build_pbip.py             writes the TMDL and report files from schema and registry
tests/                          pytest suite
```

## License

MIT
