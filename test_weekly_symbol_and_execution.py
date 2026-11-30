"""
Regression test verifying:
1. Kotak option_chain inst['symbol'] (Weekly NIFTY26D01...) is resolved instead of falling back to Monthly NIFTY26DEC...
2. trigger_trade places BUY hedge first (MKT with wide Marketable Limit fallback) and SELL short leg second.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath("."))
import app as app_mod


class MockKotakClient:
    def __init__(self, reject_mkt=False):
        self.orders = []
        self.reject_mkt = reject_mkt
        self._ord_seq = 100

    def place_order(self, **kwargs):
        if self.reject_mkt and kwargs.get("order_type") == "MKT":
            return {"stat": "Not_Ok", "errMsg": "MKT disabled on far OTM"}
        self._ord_seq += 1
        ord_no = f"ORD_{self._ord_seq}"
        self.orders.append({"nOrdNo": ord_no, **kwargs})
        return {"stat": "Ok", "nOrdNo": ord_no}

    def order_report(self):
        return {
            "stat": "Ok",
            "data": [
                {
                    "nOrdNo": o["nOrdNo"],
                    "ordSt": "complete",
                    "trdSym": o["trading_symbol"],
                    "avgPrc": "14.00" if o["transaction_type"] == "B" else "95.00",
                    "flQty": o["quantity"],
                    "qty": o["quantity"],
                }
                for o in self.orders
            ],
        }

    def limits(self):
        return {"Net": "104000.00", "Collateral": "79000.00", "MarginUsed": "0.00"}

    def positions(self):
        return {"stat": "Ok", "data": []}

    def expiries(self, exchange="nse_fo", underlying="NIFTY"):
        return {"expiries": ["2026-12-01", "2026-12-08", "2026-12-15"]}


class WeeklySymbolExecutionTests(unittest.TestCase):
    def _build_engine(self, reject_mkt=False):
        eng = app_mod.MasterQuantEngine.__new__(app_mod.MasterQuantEngine)
        eng.client = MockKotakClient(reject_mkt=reject_mkt)
        eng.authenticated = True
        eng.execution_mode = "LIVE"
        eng.manual_paused = False
        eng.reconciliation_blocked = False
        eng.active_lots = 1
        eng.lot_size = 65
        eng.initial_capital = 104000.0
        eng.capital_per_lot = 100000.0
        eng.max_lots_cap = 5
        eng.last_closed_trade_cache = None
        eng.status_message = ""
        eng.terminal_order_ids = set()
        eng.state_lock = __import__("threading").Lock()
        eng.state = {
            "date": app_mod.get_ist_now().strftime("%Y-%m-%d"),
            "active_position": None,
            "today_wins": 0,
            "today_losses": 0,
            "circuit_breaker_active": False,
        }
        eng.save_state = lambda: None
        eng.get_broker_cash_margin = lambda force=False: 104000.0
        eng.has_open_broker_positions = lambda force=False: False
        eng.pulse = {
            "spot": 25950.0,
            "prev_close": 25800.0,
            "next_expiry": "2026-12-01",
            "wing_distance": 350,
            "mkt_lot": 65,
            "signal": "BULL_PUT_SPREAD",
            "pcr": 1.25,
            "daily_ema20": 25050.0,
            "ema9": 25920.0,
            "ema20": 25880.0,
            "ema50": 25820.0,
            "india_vix": 15.5,
            "vix_regime": "NORMAL_VOLATILITY (Champion)",
            "option_chain": {
                "spot": {"ltp": 25950.0, "prevClose": 25800.0},
                "common_data": {"expiryDt": "2026-12-01", "mktLot": 65},
                "call": [
                    {
                        "inst": {"strkPrc": "25950", "symbol": "NIFTY26D0125950CE"},
                        "quote": {"ltp": 110.0, "netChg": 10.0, "pctChg": 10.0, "vol": 1000},
                        "oi": {"cur": 100000, "prev": 90000},
                    },
                    {
                        "inst": {"strkPrc": "25600", "symbol": "NIFTY26D0125600CE"},
                        "quote": {"ltp": 380.0, "netChg": 20.0, "pctChg": 5.0, "vol": 500},
                        "oi": {"cur": 50000, "prev": 50000},
                    },
                ],
                "put": [
                    {
                        "inst": {"strkPrc": "25950", "symbol": "NIFTY26D0125950PE"},
                        "quote": {"ltp": 95.0, "netChg": -12.0, "pctChg": -11.0, "vol": 2000},
                        "oi": {"cur": 200000, "prev": 150000},
                    },
                    {
                        "inst": {"strkPrc": "25600", "symbol": "NIFTY26D0125600PE"},
                        "quote": {"ltp": 13.8, "netChg": -8.0, "pctChg": -36.0, "vol": 3000},
                        "oi": {"cur": 300000, "prev": 250000},
                    },
                ],
            },
        }
        return eng

    def test_weekly_symbol_resolved_and_mkt_executed(self):
        eng = self._build_engine(reject_mkt=False)
        table = eng.get_clean_option_chain_table()
        row_25600 = next(r for r in table if r["strike"] == 25600)
        self.assertEqual(row_25600["put_trd_sym"], "NIFTY26D0125600PE")

        ok, msg = eng.trigger_trade(force=True)
        self.assertTrue(ok, msg)
        self.assertEqual(len(eng.client.orders), 2)
        self.assertEqual(eng.client.orders[0]["transaction_type"], "B")
        self.assertEqual(eng.client.orders[0]["trading_symbol"], "NIFTY26D0125600PE")
        self.assertEqual(eng.client.orders[0]["order_type"], "MKT")
        self.assertEqual(eng.client.orders[1]["transaction_type"], "S")
        self.assertEqual(eng.client.orders[1]["trading_symbol"], "NIFTY26D0125950PE")

    def test_wide_marketable_limit_fallback_when_mkt_rejected(self):
        eng = self._build_engine(reject_mkt=True)
        ok, msg = eng.trigger_trade(force=True)
        self.assertTrue(ok, msg)
        self.assertEqual(len(eng.client.orders), 2)
        self.assertEqual(eng.client.orders[0]["trading_symbol"], "NIFTY26D0125600PE")
        self.assertEqual(eng.client.orders[0]["order_type"], "L")
        self.assertGreaterEqual(float(eng.client.orders[0]["price"]), 16.80)
        self.assertEqual(eng.client.orders[1]["trading_symbol"], "NIFTY26D0125950PE")
        self.assertEqual(eng.client.orders[1]["order_type"], "L")
        self.assertLessEqual(float(eng.client.orders[1]["price"]), 92.00)

    def test_expiry_day_auto_rolls_to_next_expiry(self):
        eng = self._build_engine(reject_mkt=False)
        self.assertEqual(eng.resolve_target_expiry("2026-11-30"), "2026-12-01")
        self.assertEqual(eng.resolve_target_expiry("2026-12-01"), "2026-12-08")


if __name__ == "__main__":
    unittest.main()
