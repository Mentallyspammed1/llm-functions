import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tools.bybit_paper as paper


class PaperLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path_patch = patch.object(paper, 'DB_PATH', Path(self.tmp.name) / 'ledger.sqlite3')
        self.path_patch.start()
        self.tick_patch = patch.object(paper, '_ticker', return_value={'last': 100.0})
        self.tick_patch.start()
        paper.run('reset')

    def tearDown(self):
        self.tick_patch.stop()
        self.path_patch.stop()
        self.tmp.cleanup()

    def test_fee_inclusive_cost_basis_and_realized_pnl(self):
        buy = paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=1, price=100,
                        setup='breakout', rationale='volume confirmation')
        self.assertAlmostEqual(buy['fee'], 0.1)
        pos = paper.run('positions')[0]
        self.assertAlmostEqual(pos['avg'], 100.1)
        with patch.object(paper, '_ticker', return_value={'last': 110.0}):
            sell = paper.run('paper_order', symbol='BTC/USDT', side='sell', qty=1, price=110,
                             lesson='honor exit')
        self.assertAlmostEqual(sell['realized_pnl'], 9.79)
        report = paper.run('pnl_report')
        self.assertAlmostEqual(report['realized_net_pnl'], 9.79)
        self.assertAlmostEqual(report['fees_paid'], 0.21)
        self.assertEqual(report['closed_trade_count'], 1)
        self.assertEqual(len(paper.run('journal')), 2)

    def test_explicit_paper_price_does_not_require_network_quote(self):
        with patch.object(paper, '_ticker', side_effect=AssertionError('unexpected network request')):
            result = paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=0.1, price=100)
        self.assertEqual(result['price'], 100)

    def test_invalid_bracket_values_do_not_poison_transaction(self):
        with self.assertRaisesRegex(ValueError, 'stop_loss'):
            paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=1, price=100,
                      stop_loss=float('nan'))
        paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=1, price=100)
        self.assertEqual(len(paper.run('positions')), 1)

    def test_rejects_oversell_without_mutating_ledger(self):
        with self.assertRaisesRegex(ValueError, 'cannot sell'):
            paper.run('paper_order', symbol='BTC/USDT', side='sell', qty=1, price=100)
        self.assertEqual(paper.run('positions'), [])
        self.assertAlmostEqual(paper.run('account')['cash'], paper.START_BALANCE)

    def test_attached_bracket_is_persisted_and_monitored(self):
        paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=1, price=100,
                  stop_loss=95, take_profit=110)
        with patch.object(paper, '_ticker', return_value={'last': 94.0, 'bid': 93.9}):
            result = paper.run('monitor_positions')
        self.assertEqual(result['events'][0]['trigger'], 'stop_loss')
        self.assertEqual(paper.run('positions'), [])
        self.assertEqual(paper.run('pnl_report')['closed_trade_count'], 1)

    def test_existing_brackets_survive_additional_entry(self):
        paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=1, price=100,
                  stop_loss=90, take_profit=120)
        paper.run('paper_order', symbol='BTC/USDT', side='buy', qty=1, price=105)
        pos = paper.run('positions')[0]
        self.assertEqual(pos['stop_loss'], 90)
        self.assertEqual(pos['take_profit'], 120)

    def test_candle_validation_rejects_inconsistent_data(self):
        bad = [{'timestamp': 1, 'open': 10, 'high': 9, 'low': 8, 'close': 9, 'volume': 1}]
        with self.assertRaisesRegex(ValueError, 'inconsistent OHLCV'):
            paper.validate_candles(bad)
        with self.assertRaisesRegex(ValueError, 'must not be empty'):
            paper.indicators([])

    def test_migrates_legacy_realized_pnl_for_entry_fee(self):
        legacy_path = Path(self.tmp.name) / 'legacy.sqlite3'
        migration_patch = patch.object(paper, 'DB_PATH', legacy_path)
        migration_patch.start()
        c = __import__('sqlite3').connect(legacy_path)
        c.executescript('''CREATE TABLE account(id INTEGER PRIMARY KEY,cash REAL,initial REAL);
            CREATE TABLE trades(id INTEGER PRIMARY KEY,ts REAL,symbol TEXT,side TEXT,qty REAL,price REAL,fee REAL,pnl REAL,status TEXT);
            CREATE TABLE positions(symbol TEXT PRIMARY KEY,qty REAL,avg REAL);
            CREATE TABLE journal(id INTEGER PRIMARY KEY,ts REAL NOT NULL,trade_id INTEGER,symbol TEXT,side TEXT,tags TEXT,setup TEXT,rationale TEXT,emotion TEXT,lesson TEXT,realized_pnl REAL);
            INSERT INTO account VALUES(1,10009.79,10000);
            INSERT INTO trades VALUES(1,1,'BTC/USDT','buy',1,100,.1,0,'filled_simulated');
            INSERT INTO trades VALUES(2,2,'BTC/USDT','sell',1,110,.11,9.89,'filled_simulated');''')
        c.commit(); c.close()
        conn = paper._db()
        try:
            pnl = conn.execute('SELECT pnl FROM trades WHERE id=2').fetchone()[0]
            self.assertAlmostEqual(pnl, 9.79)
        finally:
            conn.close()
            migration_patch.stop()

    def test_manual_journal_entry(self):
        row = paper.run('journal_add', symbol='ETH/USDT', journal_text='Wait for confirmation',
                        tags='process', emotion='calm')
        self.assertTrue(row['saved'])
        saved = paper.run('journal')[0]
        self.assertEqual(saved['rationale'], 'Wait for confirmation')
        self.assertEqual(saved['emotion'], 'calm')


if __name__ == '__main__':
    unittest.main()
