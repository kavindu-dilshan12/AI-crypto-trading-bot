from multi_coin.runner import MultiCoinPaperRunner
from multi_coin.watchlist import WatchlistStore
from types import SimpleNamespace

def test_disabled_overrides_legacy_env(tmp_path, monkeypatch):
    store=WatchlistStore(tmp_path/'watch.sqlite')
    monkeypatch.setenv('BOT_DYNAMIC_AUTOTRADE','true')
    runner=SimpleNamespace(watchlist_store=store, symbols=('BTCUSDT',))
    runner.is_dynamic_autotrade_enabled=lambda: MultiCoinPaperRunner.is_dynamic_autotrade_enabled(runner)
    store.add('BNBUSDT'); store.set_autotrade_enabled(True)
    assert MultiCoinPaperRunner.dynamic_eligible(runner,'BNBUSDT')
    store.set_autotrade_enabled(False)
    assert not MultiCoinPaperRunner.dynamic_eligible(runner,'BNBUSDT')
    assert MultiCoinPaperRunner.dynamic_eligible(runner,'BTCUSDT')
    store.set_autotrade_enabled(True); store.pause('BNBUSDT')
    assert not MultiCoinPaperRunner.dynamic_eligible(runner,'BNBUSDT')
    store.close()
