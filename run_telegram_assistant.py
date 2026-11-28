import os
from pathlib import Path
from dotenv import load_dotenv
if __name__ == '__main__':
    load_dotenv()
    directory=Path('assistant_data').resolve()
    os.environ['BOT_DATA_DIR']=str(directory)
    for k,v in {'BOT_TRADING_COSTS_ENABLED':'true','BOT_FEE_RATE':'0.001','BOT_SPREAD_ENABLED':'true','BOT_SPREAD_BPS':'5','BOT_SLIPPAGE_ENABLED':'true','BOT_SLIPPAGE_BPS':'5'}.items(): os.environ.setdefault(k,v)
    from multi_coin.interactive import run
    run(directory)
