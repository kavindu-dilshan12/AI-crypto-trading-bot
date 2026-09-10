from binance import ThreadedWebsocketManager
from dotenv import load_dotenv
import os

load_dotenv()

API_KEY = os.getenv("BINANCE_API_KEY")
API_SECRET = os.getenv("BINANCE_SECRET_KEY")


def handle_message(msg):

    if msg["e"] == "error":
        print("Error :", msg)

    else:

        symbol = msg["s"]
        price = msg["c"]

        print(f"{symbol} : {price}")


def start_socket():

    twm = ThreadedWebsocketManager(
        api_key=API_KEY,
        api_secret=API_SECRET,
        testnet=True
    )

    twm.start()

    twm.start_symbol_ticker_socket(
        callback=handle_message,
        symbol="BTCUSDT"
    )

    twm.join()