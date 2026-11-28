from multi_coin.interactive import Watchlist, Assistant

def test_watchlist_and_auth(tmp_path):
    path=tmp_path/'watch.db'; store=Watchlist(path); sent=[]
    bot=Assistant(store,'42',lambda x:x.upper()+'USDT',lambda s:('HOLD',s),sent.append)
    msg={'chat':{'id':42,'type':'private'},'from':{'id':42},'text':'Analyze BTC ETH'}
    bot.handle({**msg,'from':{'id':99}}); assert not store.symbols()
    bot.handle(msg); assert store.symbols()==['BTCUSDT','ETHUSDT']; assert len(sent)==2
    store.db.close(); store=Watchlist(path); assert len(store.symbols())==2
    store.remove('BTCUSDT'); assert store.symbols()==['ETHUSDT']

def test_capacity(tmp_path):
    import pytest
    store=Watchlist(tmp_path/'watch.db',1); store.add('BTCUSDT'); store.add('BTCUSDT')
    with pytest.raises(ValueError): store.add('ETHUSDT')
