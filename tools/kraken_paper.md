# Bybit paper trading and technical-analysis toolkit

Public market data is fetched from Bybit using CCXT. No private credentials are read and no live orders are possible. Use CCXT symbols such as `BTC/USDT`; choose `--market_type spot|linear|inverse` (default `spot`). The ledger and simulated order behavior are documented below. The legacy `kraken_paper` filename/launcher remains a compatibility alias for this Bybit implementation.

## Actions

- `ticker`, `ohlcv`: current public ticker or klines (OHLCV timestamp/open/high/low/close/volume).
- `indicators`, `signal`: RSI, EMA 9/21/50, MACD/signal, ATR, Bollinger bands, volume SMA, OBV, returns; `signal` adds a simple directional score.
- `trend_analysis`: EMA/MACD alignment, swing structure, ATR/volatility, nearest pivot support/resistance zones, Fibonacci retracements/extensions.
- `support_resistance`, `fibonacci`: focused level views.
- `trade_plan`: ATR-derived stop, target, risk/reward, risk-budget-based size and estimated two-sided taker fees; no order is placed.
- `backtest`: EMA 9/21 long-only close-crossover simulation.
- `paper_order`, `buy`, `sell`, `account`, `positions`, `history`, `journal`, `journal_add`, `pnl_report`, `set_brackets`, `monitor_positions`, `reset`.

Examples:

```sh
bin/bybit_paper '{"action":"trend_analysis","symbol":"BTC/USDT","timeframe":"4h","limit":500}'
bin/bybit_paper '{"action":"support_resistance","symbol":"ETH/USDT","market_type":"linear"}'
bin/bybit_paper '{"action":"fibonacci","symbol":"BTC/USDT","timeframe":"1d"}'
bin/bybit_paper '{"action":"trade_plan","symbol":"BTC/USDT","side":"buy","risk_pct":1,"rr":2,"stop_atr":1.5,"account_balance":10000}'
bin/bybit_paper '{"action":"paper_order","symbol":"BTC/USDT","side":"buy","qty":0.01,"setup":"breakout","rationale":"close above resistance","tags":"trend","emotion":"calm"}'
bin/bybit_paper '{"action":"journal_add","symbol":"BTC/USDT","journal_text":"Waited for confirmation","tags":"process","lesson":"Do not chase"}'
bin/bybit_paper '{"action":"journal"}'
bin/bybit_paper '{"action":"pnl_report"}'
bin/bybit_paper '{"action":"paper_order","symbol":"BTC/USDT","side":"buy","qty":0.01,"stop_loss":62000,"take_profit":68000}'
bin/bybit_paper '{"action":"set_brackets","symbol":"BTC/USDT","stop_loss":62000,"take_profit":68000}'
bin/bybit_paper '{"action":"monitor_positions"}'
```

## Assumptions and safety

Immediate paper fills are taker: reference rates are spot 0.10%, linear/inverse 0.055%; override with `--fee_rate` as a fraction (e.g. `0.0006`). Actual rates depend on account, tier, product and region. Marketable orders have spread/slippage effects not modeled. Maker estimates are informational only. The paper ledger uses `$HOME/.llm-functions/bybit_paper.sqlite3` (override `BYBIT_PAPER_DB`) and starts with 10,000 simulated quote units. `reset` clears positions, trade history and journal explicitly. Entry fees are capitalized into average cost basis; exit fees are deducted from proceeds, so realized PnL includes both entry and exit fees (including proportional fee basis on partial exits). `account` reports marked equity and unrealized PnL; `pnl_report` summarizes realized net PnL, fees, closed exits and win rate. Every simulated fill automatically appends a journal record; include `--setup`, `--rationale`, `--tags`, `--emotion`, and `--lesson`, or create freeform records using `journal_add` and `--journal_text`.

Swing pivots require right-side confirmation candles and levels can change as candles arrive. S/R zones cluster historical pivots within 0.35 ATR; they are not guarantees. Fibonacci levels use the latest confirmed pivot leg. Trade-plan size is a simplified linear quote-notional approximation; it does not model contract multipliers, leverage, funding, liquidation, precision/minimums, spread or stop execution. Paper ledger order execution is long-only spot-style accounting for every market type: sell orders close existing simulated long inventory and cannot open shorts. `linear`/`inverse` selects Bybit public market data and fee assumptions only; it does not simulate derivatives margin, leverage, funding, contract multipliers or liquidation. Stop-loss/take-profit values attached on a buy persist in the simulated position; `set_brackets` can change them. `monitor_positions` performs a one-shot public ticker check, and simulates a close when the observed bid/last crosses a bracket. It is not a background watcher: schedule repeated calls if desired. Stops can gap and these simulated exits do not guarantee real execution. Backtests omit spread, slippage, funding, liquidity, partial fills and out-of-sample validation. Outputs are for research, not financial advice.

The `bin/` launcher accepts one JSON object argument (repository-standard tool format); direct Python invocation also supports argparse flags. Install `ccxt` to fetch Bybit data. Database-only account/history actions can work without market data access.
