import os
from pathlib import Path
import sqlite3

import pandas as pd


# ==========================================================
# CONFIGURATION
# ==========================================================

SYMBOL = "BTCUSDT"

SUPPORTED_TIMEFRAMES = [
    "1m",
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "1d",
    "1w",
    "1M",
]


# ==========================================================
# DATABASE PATH
# ==========================================================

BASE_DIR = Path(__file__).resolve().parent.parent

DATABASE_DIR = Path(os.getenv("BOT_DATA_DIR", str(BASE_DIR / "data")))

DATABASE_DIR.mkdir(
    parents=True,
    exist_ok=True
)

DATABASE_PATH = DATABASE_DIR / "market_data.db"


# ==========================================================
# DATABASE CONNECTION
# ==========================================================

def get_connection():
    """
    Return SQLite database connection.
    """

    connection = sqlite3.connect(
        DATABASE_PATH
    )

    return connection


# ==========================================================
# CREATE DATABASE
# ==========================================================

def create_database():
    """
    Create database and candle table if they do not exist.
    """

    connection = get_connection()

    try:

        cursor = connection.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS candles (
                timeframe TEXT NOT NULL,
                open_time TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,

                PRIMARY KEY (
                    timeframe,
                    open_time
                )
            )
            """
        )

        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_candles_timeframe_time
            ON candles (
                timeframe,
                open_time
            )
            """
        )

        connection.commit()

    finally:

        connection.close()


# ==========================================================
# NORMALIZE TIMEFRAME
# ==========================================================

def normalize_timeframe(timeframe):
    """
    Validate and normalize timeframe.
    """

    if timeframe is None:

        raise ValueError(
            "Timeframe is required."
        )

    timeframe = str(
        timeframe
    ).strip()

    if timeframe not in SUPPORTED_TIMEFRAMES:

        raise ValueError(
            f"Unsupported timeframe: {timeframe}. "
            f"Supported: {SUPPORTED_TIMEFRAMES}"
        )

    return timeframe


# ==========================================================
# NORMALIZE DATAFRAME
# ==========================================================

def normalize_dataframe(df):
    """
    Normalize candle dataframe before saving/loading.

    Ensures:
        - required columns exist
        - timestamps are UTC-aware
        - numeric columns are numeric
        - invalid rows are removed
        - data is sorted chronologically
        - duplicate timestamps are removed
    """

    if df is None:

        return pd.DataFrame()

    if not isinstance(
        df,
        pd.DataFrame
    ):

        raise TypeError(
            "df must be a pandas DataFrame."
        )

    if df.empty:

        return pd.DataFrame(
            columns=[
                "Open Time",
                "Open",
                "High",
                "Low",
                "Close",
                "Volume",
            ]
        )

    df = df.copy()

    # ------------------------------------------------------
    # Normalize column names
    # ------------------------------------------------------

    column_mapping = {

        "open_time": "Open Time",
        "Open Time": "Open Time",

        "open": "Open",
        "Open": "Open",

        "high": "High",
        "High": "High",

        "low": "Low",
        "Low": "Low",

        "close": "Close",
        "Close": "Close",

        "volume": "Volume",
        "Volume": "Volume",
    }

    df = df.rename(
        columns=column_mapping
    )

    required_columns = [
        "Open Time",
        "Open",
        "High",
        "Low",
        "Close",
        "Volume",
    ]

    missing_columns = [
        column
        for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:

        raise ValueError(
            "Missing required candle columns: "
            + ", ".join(
                missing_columns
            )
        )

    # ------------------------------------------------------
    # Timestamp normalization
    #
    # IMPORTANT:
    #
    # format="mixed" handles both:
    #
    # 2026-08-19 13:00:00
    #
    # and:
    #
    # 2026-08-19 13:00:00+00:00
    #
    # utc=True converts everything to UTC-aware.
    # ------------------------------------------------------

    df["Open Time"] = pd.to_datetime(
        df["Open Time"],
        format="mixed",
        utc=True,
        errors="coerce"
    )

    # ------------------------------------------------------
    # Numeric columns
    # ------------------------------------------------------

    numeric_columns = [
        "Open",
        "High",
        "Low",
        "Close",
        "Volume",
    ]

    for column in numeric_columns:

        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    # ------------------------------------------------------
    # Remove invalid rows
    # ------------------------------------------------------

    df = df.dropna(
        subset=required_columns
    )

    # ------------------------------------------------------
    # Sort chronologically
    # ------------------------------------------------------

    df = df.sort_values(
        by="Open Time"
    )

    # ------------------------------------------------------
    # Remove duplicate candle timestamps
    # ------------------------------------------------------

    df = df.drop_duplicates(
        subset=["Open Time"],
        keep="last"
    )

    # ------------------------------------------------------
    # Reset index
    # ------------------------------------------------------

    df = df.reset_index(
        drop=True
    )

    return df[
        required_columns
    ]


# ==========================================================
# SAVE CANDLES
# ==========================================================

def save_candles(
    df,
    timeframe
):
    """
    Save candles to SQLite.

    Existing candles are updated/replaced using:
        timeframe + open_time

    Returns:
        number of rows received/saved.
    """

    timeframe = normalize_timeframe(
        timeframe
    )

    create_database()

    df = normalize_dataframe(
        df
    )

    if df.empty:

        return 0

    connection = get_connection()

    try:

        cursor = connection.cursor()

        rows = []

        for _, row in df.iterrows():

            # ------------------------------------------------
            # Store timestamps as ISO8601 UTC strings.
            #
            # Example:
            # 2026-08-19T13:00:00+00:00
            # ------------------------------------------------

            timestamp = (
                pd.Timestamp(
                    row["Open Time"]
                )
                .tz_convert("UTC")
                .isoformat()
            )

            rows.append(
                (
                    timeframe,
                    timestamp,
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    float(row["Volume"]),
                )
            )

        cursor.executemany(
            """
            INSERT INTO candles (
                timeframe,
                open_time,
                open,
                high,
                low,
                close,
                volume
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)

            ON CONFLICT (
                timeframe,
                open_time
            )
            DO UPDATE SET
                open = excluded.open,
                high = excluded.high,
                low = excluded.low,
                close = excluded.close,
                volume = excluded.volume
            """,
            rows
        )

        connection.commit()

        return len(rows)

    finally:

        connection.close()


# ==========================================================
# LOAD CANDLES
# ==========================================================

def load_candles(
    timeframe,
    limit=300
):
    """
    Load candles for one timeframe.

    Returns dataframe sorted oldest -> newest.

    Timestamp output is:
        datetime64[ns, UTC]
    """

    timeframe = normalize_timeframe(
        timeframe
    )

    create_database()

    try:

        limit = int(
            limit
        )

    except (
        TypeError,
        ValueError
    ):

        limit = 300

    if limit <= 0:

        limit = 300

    connection = get_connection()

    try:

        query = """
            SELECT
                timeframe,
                open_time,
                open,
                high,
                low,
                close,
                volume
            FROM candles
            WHERE timeframe = ?
            ORDER BY open_time DESC
            LIMIT ?
        """

        df = pd.read_sql_query(
            query,
            connection,
            params=(
                timeframe,
                limit,
            )
        )

    finally:

        connection.close()

    if df.empty:

        return pd.DataFrame(
            columns=[
                "Open Time",
                "Open",
                "High",
                "Low",
                "Close",
                "Volume",
            ]
        )

    # ------------------------------------------------------
    # Rename database columns
    # ------------------------------------------------------

    df.rename(
        columns={
            "open_time": "Open Time",
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        },
        inplace=True
    )

    # ------------------------------------------------------
    # IMPORTANT TIMEZONE FIX
    #
    # Handles:
    #
    # 2026-08-19 13:00:00
    #
    # and:
    #
    # 2026-08-19 13:00:00+00:00
    #
    # and ISO strings.
    # ------------------------------------------------------

    df["Open Time"] = pd.to_datetime(
        df["Open Time"],
        format="mixed",
        utc=True,
        errors="coerce"
    )

    # ------------------------------------------------------
    # Numeric conversion
    # ------------------------------------------------------

    for column in [
        "Open",
        "High",
        "Low",
        "Close",
        "Volume",
    ]:

        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    # ------------------------------------------------------
    # Remove invalid timestamps
    # ------------------------------------------------------

    df = df.dropna(
        subset=[
            "Open Time",
            "Open",
            "High",
            "Low",
            "Close",
            "Volume",
        ]
    )

    # ------------------------------------------------------
    # Sort oldest -> newest
    #
    # Important because the SQL query gets newest first.
    # ------------------------------------------------------

    df = df.sort_values(
        by="Open Time"
    )

    df = df.reset_index(
        drop=True
    )

    # ------------------------------------------------------
    # Final column order
    # ------------------------------------------------------

    df = df[
        [
            "Open Time",
            "Open",
            "High",
            "Low",
            "Close",
            "Volume",
        ]
    ]

    return df


# ==========================================================
# LOAD ALL TIMEFRAMES
# ==========================================================

def load_all_timeframes(
    limit=300
):
    """
    Load all supported timeframes.

    Returns:

        {
            "1m": dataframe,
            "5m": dataframe,
            ...
        }
    """

    data = {}

    for timeframe in SUPPORTED_TIMEFRAMES:

        try:

            df = load_candles(
                timeframe=timeframe,
                limit=limit
            )

            if df is None or df.empty:

                print(
                    f"⚠️ No data "
                    f"[{timeframe}]"
                )

                continue

            data[
                timeframe
            ] = df

        except Exception as e:

            print(
                f"❌ Database load error "
                f"[{timeframe}]: {e}"
            )

    return data


# ==========================================================
# GET DATABASE STATUS
# ==========================================================

def get_database_status():
    """
    Print database status for all supported timeframes.
    """

    create_database()

    connection = get_connection()

    try:

        print(
            "\n" + "=" * 60
        )

        print(
            "💾 MULTI-TIMEFRAME DATABASE STATUS"
        )

        print(
            "=" * 60
        )

        for timeframe in SUPPORTED_TIMEFRAMES:

            cursor = connection.cursor()

            cursor.execute(
                """
                SELECT
                    COUNT(*),
                    MAX(open_time)
                FROM candles
                WHERE timeframe = ?
                """,
                (
                    timeframe,
                )
            )

            row = cursor.fetchone()

            count = (
                int(row[0])
                if row and row[0] is not None
                else 0
            )

            latest = (
                row[1]
                if row and row[1] is not None
                else "N/A"
            )

            latest_close = None

            if count > 0:

                cursor.execute(
                    """
                    SELECT close
                    FROM candles
                    WHERE timeframe = ?
                    ORDER BY open_time DESC
                    LIMIT 1
                    """,
                    (
                        timeframe,
                    )
                )

                close_row = (
                    cursor.fetchone()
                )

                if (
                    close_row
                    and close_row[0] is not None
                ):

                    latest_close = float(
                        close_row[0]
                    )

            if latest != "N/A":

                try:

                    latest_timestamp = (
                        pd.to_datetime(
                            latest,
                            format="mixed",
                            utc=True
                        )
                    )

                    latest = (
                        latest_timestamp
                        .isoformat()
                    )

                except Exception:

                    pass

            if latest_close is None:

                print(
                    f"{timeframe:>3} : "
                    f"{count:>6} candles | "
                    f"Latest: {latest}"
                )

            else:

                print(
                    f"{timeframe:>3} : "
                    f"{count:>6} candles | "
                    f"Latest: {latest} | "
                    f"Close: {latest_close}"
                )

        print(
            "=" * 60
        )

    finally:

        connection.close()


# ==========================================================
# DATABASE INFO
# ==========================================================

def get_database_path():
    """
    Return database path.
    """

    return DATABASE_PATH


# ==========================================================
# DATABASE TEST
# ==========================================================

if __name__ == "__main__":

    print("=" * 60)
    print("💾 DATABASE TEST")
    print("=" * 60)

    print(
        f"Database : {DATABASE_PATH}"
    )

    print(
        f"Symbol   : {SYMBOL}"
    )

    print(
        "Timeframes : "
        + ", ".join(
            SUPPORTED_TIMEFRAMES
        )
    )

    create_database()

    print(
        "\n✅ Database initialized."
    )

    get_database_status()

    print(
        "\n📥 Testing 1h load..."
    )

    df = load_candles(
        "1h",
        limit=5
    )

    if df.empty:

        print(
            "⚠️ No 1h data available."
        )

    else:

        print(df)

        print()

        print(
            "Timestamp dtype:",
            df["Open Time"].dtype
        )

    print(
        "\n✅ DATABASE TEST COMPLETE"
    )