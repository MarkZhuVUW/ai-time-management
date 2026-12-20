# Synthetic financial workflow acceptance

All assets, income, dates and expenditure below are invented test values; no personal settings or backups were read or copied. The audit uses the actual JSON import control, annual-assets route selector, display currency/purchasing-power selectors, financial-independence page and its retirement charts. The 20 broad profiles exercise A–D and all four corresponding FI trajectories; seven isolated profiles have manually derived numerical results. The regression checks each rendered card field, all annual series points (asset split, net/liquid wealth, investment tax, NCC), both tax-comparison plots and the FI series/ledger, rather than asserting only that the page loads. Actual real-currency scales and month-by-month cash-flow identities are also checked.

## Workflow map and judgment

| Synthetic profile | Independent business expectation | Review |
|---|---|---|
| No assets, income, costs or spending | All net assets and cash flows remain zero; no fictitious purchase | Zero curves and zero cards |
| Small savings at 64, no wage | Early funding fails in month 4; KiwiSaver becomes available at 65 | First-gap warning, withdrawal boundary and depleted assets reconcile |
| High income and employer base | SG and CC limits apply; Division 293 arises; more funds accrue | NZ/AU values and cap/tax ledgers reconcile |
| Underwater home, no mortgage payment | Unpaid interest compounds; sale realizes negative equity; D cannot buy | Negative home equity or deficit, no invented apartment |
| Interest-only payment, delayed sale | NZ debt stays unchanged until sale | A debt holds, cash and D purchase eligibility reconcile |
| Sell before moving, jobless gap | Sale proceeds become accessible; wages pause 12 months after moving | Sale and work dates exact; payout/cash curves sensible |
| Move before sale | Wages pause 5 months; house retained until month 18 | Sale event and income gap appear at the intended months |
| Sale/move beyond horizon | No move or sale during displayed period | All four route cards match when otherwise identical |
| -95% stock return, -30% home growth | Very large losses; no negative portfolio shares; A home falls to 49% in two years | Negative trajectory, bounded balances and no working AU stock liquidation |
| Strong positive returns and dividends | Growth plausible under assumptions; foreign investment taxes begin after modeled residency switch | Annual and retirement curves rise; post-switch tax and liquidity reconcile |
| No investment return, low salary | Expenses can consume all cash; AU working path records rather than finances deficits | Net wealth can remain positive while liquidity fails |
| Chinese property sale after retirement | First three years decline 6% p.a.; sale happens once and unlocks proceeds | China asset turns into shares/cash once; cash ledger balances |
| Initial Super above NCC thresholds | Excess KiwiSaver transfer waits; no forced misclassification as liquid before 65 | No illegal transfer; split persists and becomes accessible at 65 |
| Age 95 with existing AU Super | 14% annual pension minimum, even when living in NZ; no forced sale of unrelated shares | Prior geographic restriction corrected; minimum payout checked |
| 50-year compounding, optional rates inherited | Pension and dividend rates follow IBKR; no duplicate dividend return | Compounding, tax, asset and liquidity balances reconcile |
| 100-year extreme stress | No NaN/Infinity; zero nominal home growth erodes in real terms | Long horizon renders; this is stress, not a prediction |
| Family gift with no wage | Only 20 years of gifts; month 241 stops | Plateau after year 20 and FI funding gap shown |
| Transferred NZ principal, severe investment loss | NZ-source amount remains restricted until 65, reduced only by losses when host balance exhausted | No early NZ-source withdrawal; eligible assets separately tracked |
| Weekly mortgage, large FX shift | Four weekly payments in month one; native debt ledger unchanged by UI FX | Balances and display conversion agree |
| Extremely large fictional assets | Large but finite compounding; AU no-sale rule can lead to funding gap despite positive holdings | Large numbers wrap, totals and funding warnings reconcile |

## Independent exact arithmetic on the actual page (NZD, nominal)

| Scenario | Expected | Rendered (万 NZD, rounded) |
|---|---|---|
| No assets, $500 monthly spending | 12 × $500 = $6,000 deficit | All routes -0.6 |
| $50,000 home, $1,200 debt, $500 payment, $10,000 stock | A: $8,800 stock + $50,000 house; sell routes: $58,800 liquid | All net 5.9, A house 5.0 |
| $20,000 shares, 10% return, zero dividends | $22,000, no realised/distributed tax | All net 2.2 |
| $100,000 house falls 10%; $30,000 shares | A $120,000; sold routes $130,000 | 12.0 vs 13.0 |
| Eligible KiwiSaver $26,000, 0% return, modeled 5% × 10.5% PIE/PIR | NZ $26,000 × (1 - .05 × .105 / 12)^12; transfer to AU, zero dividend/return, $26,000 | All 2.6 rounded; unrounded values checked |
| Income $40,000, no expenses or investment growth | NZ tax $5,908 + ACC $692, savings $33,400. AU ordinary tax $3,379 + Medicare $800, salary savings $35,821; SG after 15% tax $4,080; total $39,901 | NZ 3.3; AU 4.0; exact wage/fund taxes checked |
| $650,000 home sold + $20,000 shares; $390,000 new apartment | Duty $15,870, fees $2,500, annual holding $5,000; because AU working path does not sell existing shares, shares $261,630 and unpaid costs $5,000; net $646,630 | D 64.7, shares 26.2, house 39.0, funding gap 0.5; other routes 67.0 |

## Visual acceptance observations and fixes

- Inspected rendered mobile cards, asset rings, timelines, tax and retirement cash/shortfall plots for the 20 broad cases and seven independent references. No personal settings appear in screenshots or fixtures.
- Corrected KiwiSaver at 65, withdrawal cash flow and the NZ-source component that remains locked after a KiwiSaver-to-AU transfer. Existing Australian Super can be released regardless of residing in NZ when eligibility is met, for an ordinary taxed fund. Retirement accounting uses net available withdrawal cash; no double counting.
- D's label now explains a failed cash purchase rather than implying it completed; cash shortfalls are recorded separately from assets under the chosen no-sale working rule.
- Fixed the real cumulative investment-tax/NCC display to sum payments using each month's purchasing power (same convention as the dedicated tax comparison). Actual nominal tax calculation and contributions are unchanged.
- First shortfall and a fully recovered end-of-period gap are distinguished. Repaired clipping of the final month/period axis label.
- WebKit exposed stale summary geometry on the first frame after switching from edited parameters; render immediately on showing the annual page instead of relying on ResizeObserver. Ensure cross-tab import tests wait for the actual saved backup before refreshing. Offline update discovery cancels the old page's pending manifest request on navigation/close, and restarts on pageshow; no pending service-worker readiness promise is needed.
- Evidence for age rules: [IRD KiwiSaver retirement/withdrawal guidance](https://www.ird.govt.nz/kiwisaver/kiwisaver-individuals/getting-my-kiwisaver-when-i-retire); [ATO Trans-Tasman retirement savings transfers](https://www.ato.gov.au/individuals/super/foreign-super-funds/trans-tasman-retirement-savings-transfers/); [SIS Regulations Part 12A source-component preservation](https://www.legislation.gov.au/F1996B00580/2026-07-01/2026-07-01/text/1/epub/OEBPS/document_1/document_1.html). The release does not optimize a second retirement-phase transfer after later unlock; untransferred accumulation balances retain modeled tax treatment. It does not promise decades of future tax legislation, benefits or realized returns. The hypothetical years/returns are stress tests.

The automated tests rerun the exact workflow and retain the independent arithmetic and constraints. Run with WEALTH_AUDIT_SCREENSHOTS set to a local output directory to reproduce synthetic captures without committing images.

## Follow-up: adjustable CPI and current-plan decision display

Scope revised before release: no new retirement optimization, cost-basis, tax-residency, contribution, cash-reserve, offer, stress-scenario, pension or migration-preset inputs. Only CPI is newly configurable. Existing retirement plan is not changed when calculating route thresholds.

Independent browser check: fictional NZ$10,000 stock plus NZ$100,000 property, zero investment/house returns, no working cash income, three-year comparison, 5% CPI. Nominal net assets NZ$110,000 therefore have real year-three purchasing power of NZ$95,022.14 (9.5万 shown). At one year of continued work, a NZ$500 monthly current-value retirement budget becomes NZ$525 at retirement start. The browser confirmed both values, preserved the saved CPI, and recalculated the existing charts.

Decision panel: same fictional parameters, four routes and four threshold rows, no change to parameters; revised table fits all columns in 390px mobile Chromium and iPhone 13 WebKit without page overflow. D is marked as still renting if purchase funds are insufficient. Editing retirement spending invalidates the old comparison. Manual visual review confirmed the two compact tables and no horizontal clipping after the layout fix. The 50-year result extrapolates the specified budget when necessary; gaps are evaluated only for the selected retirement duration.

All figures in this record are synthetic regression inputs, not user financial records.


## Independent follow-up acceptance of P2 (synthetic only)

The original 27-profile financial browser audit remains in CI. The new 27 independent model integration tests use separate closed-form budget/return/tax references, not a copy of any personal settings. Nine CPI values exercise each route while working and in FI (all months), plus all display currency conversions. Independent oracles:
- Starting NZ monthly budget 640, AU monthly 810 AUD, 1.18 NZD/AUD. In later years multiply NZ by (1+CPI), AU by (1+CPI+0.5 percentage points), and retirement budget 570 by (1+CPI); each month of the zero-gain portfolio must reconcile to initial NZ$310,000 minus cumulative spending. Blank CPI means 2%, explicit zero is distinct.
- AU balance NZ$2.9m at age 60; at CPI -5%, 0%, 5%, 20%, compare the two-year projected transfer cap and minimum payout independently. A transfer/draw is not investment return. Nonpositive CPI cannot reduce the general cap. The AU stock CGT fixture carries a synthetic NZ$100k holding with 12% total return, applies the actual modeled rebase after month 48, indexes eligible cost thereafter, and solves the retirement-sale amount including incremental tax algebraically.
- At 12% total return on synthetic NZ$100k equities and NZ$50k AU Super (2.4% Super dividend, 15% tax, CPI 20%), gross nominal return NZ$17,990.0024, tax NZ$189.3814; real gross NZ$16,293.1076, real tax NZ$171.5243 (monthly discounting). Negative/zero gross returns show no misleading percentage. Additional separate NZ equities/KiwiSaver cases verify no duplicate counted dividends or contributions.
- With NZ$125k property, NZ$4,200 fixed selling cost and 4% variable cost, the B–A sale-price break-even is (125,000+4,200)/0.96 = NZ$134,583.33. Equal 1% stock and house growth on a small tax-free stock portfolio yields equal wealth. Low-income salary crossing derives from NZ PAYE/ACC vs AU untaxed wage + net SG. Other cases cover ties, no crossing, two roots, nonfinite inputs, sale at month 600, work beyond 50 years, and deficits already present at retirement.
- Actual mobile UI review uncovered and fixed horizontally clipped tax ratio columns, final monthly axis label collisions, repeated identical retirement events obscuring the chart, and imprecise crossing wording/opening-deficit status. Added regressions for these observations. Charts retain full touch/keyboard readings even when some axis labels are suppressed for space.

No canceled P0/P1 settings or personal financial inputs were added to the app or test fixtures.

Eight additional actual-page profiles (each in Chromium and mobile WebKit): CPI 0% positive (NZ$20k × 1.015^50 = NZ$42,104.84); deflation -5% (NZ$50k nominal → NZ$52,631.58 year-one real); CPI 5% and house growth 5% (constant real house value, gross sale parity ≈ NZ$1,156,740 with NZ$10k costs); CPI 20% with salary/rent (first retirement month NZ$645.20 nominal → NZ$529.56 month-end real); age 64 to 65 pension unlock; small dividend-tax portfolio; negative portfolio return (undefined ratio); positive dividends at CPI 5% (NZ$1,050.68 real gross, NZ$37.77 real investment tax, ratio 3.6%). In addition to these separate oracles, every profile reconciles all four route cards, all tax ratio cells, selected retirement cards, all retirement spending points, and all decision rows and crossing values against the actual engine. The three-decimal tax cells are checked to 0.00051 ten-thousands (five currency units), not the looser one-decimal display tolerance. Reviewed screenshots of each profile in both mobile engines for legibility, units, and consistent values.

### Retirement chart removal
The monthly retirement income, share-sale and investment-tax chart was removed at the owner's request. The calculation engine, first-month summary, decision analysis and three other retirement charts are unchanged. The prior chart-specific rendering assertions are superseded; financial ledger checks, independent monthly spending and pension-access checks remain, with browser regressions for absence, first-month summary and remaining liquid/gap values.

### Simplified dashboard
The requested decision and break-even module has been removed, including its obsolete crossing search and release asset. Independent financial model tests are retained. Tax comparison moved directly after the four-route net-wealth chart and before the asset composition controls. The generic partial-route gap banner was removed; exact per-route amounts and other distinct funding warnings remain.

### Tax-only sales during employment
Fictional A$80,000 salary (2025 thresholds, 16% and 30% income brackets plus 2% Medicare) yields A$5,301 monthly. With A$100,000 equities, 12% total return and 2% dividends, monthly dividend tax is A$53.33. A$5,100 expenses leave A$201, so contribute A$147.67 with zero disposal. A$5,301 expenses leave zero cash: sell about A$53.40 including the modeled realized-gain tax, resulting in no deficit. A$5,500 expenses create A$199 non-tax deficit; no shares sold for living expenses. A separate 50-year high-asset profile verifies no tax-only deficit after the 48-month residency rebase, while Super positive/loss cases independently reconcile fund tax gross-up and balance without using household cash.

### FI cumulative tax charts
The two requested charts use the uninterrupted work-plus-retirement monthly ledger, independently summing deductions through selected year (not adding the same tax twice across resignation). Synthetic NZ$20k stock with 4% total return/dividends and 5% CPI verifies each monthly taxable dividend, per-payment discounting, every annual point and zero-year/retirement/end snapshots in all currencies for 0, 2 and 5 years of work. All existing financial browser profiles also reconcile all four FI route series and seven tax categories to each monthly ledger; slider and currency changes are checked.
