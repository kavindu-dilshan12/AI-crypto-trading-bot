import sys
import os

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

sys.path.insert(0, PROJECT_ROOT)

from decision_engine.engine import make_decision


def run_test(name, market_result, strategy_result, expected):
    result = make_decision(
        market_result,
        strategy_result
    )

    actual = result["signal"]

    status = "PASS" if actual == expected else "FAIL"

    print("=" * 60)
    print(f"TEST : {name}")
    print("=" * 60)

    print(f"Market Signal   : {market_result['signal']}")
    print(f"Strategy Signal : {strategy_result['signal']}")
    print(f"Expected        : {expected}")
    print(f"Actual          : {actual}")
    print(f"Result          : {status}")

    if status == "FAIL":
        print(f"Reason          : {result['reason']}")

    print()

    return status == "PASS"


def main():

    passed = 0
    failed = 0

    # ========================================================
    # TEST 1
    # MARKET BUY + STRATEGY BUY
    # Expected: BUY
    # ========================================================

    if run_test(
        "BUY AGREEMENT",

        {
            "signal": "STRONG BUY",
            "total": 170
        },

        {
            "signal": "BUY",
            "buy_score": 80,
            "sell_score": 20,
            "confidence": 80
        },

        "BUY"
    ):
        passed += 1
    else:
        failed += 1


    # ========================================================
    # TEST 2
    # MARKET SELL + STRATEGY SELL
    # Expected: SELL
    # ========================================================

    if run_test(
        "SELL AGREEMENT",

        {
            "signal": "STRONG SELL",
            "total": 30
        },

        {
            "signal": "SELL",
            "buy_score": 20,
            "sell_score": 80,
            "confidence": 80
        },

        "SELL"
    ):
        passed += 1
    else:
        failed += 1


    # ========================================================
    # TEST 3
    # MARKET BUY + STRATEGY HOLD
    # Expected: HOLD
    # ========================================================

    if run_test(
        "BUY + HOLD",

        {
            "signal": "STRONG BUY",
            "total": 100
        },

        {
            "signal": "HOLD",
            "buy_score": 50,
            "sell_score": 50,
            "confidence": 50
        },

        "HOLD"
    ):
        passed += 1
    else:
        failed += 1


    # ========================================================
    # TEST 4
    # MARKET BUY + STRATEGY SELL
    # Expected: HOLD
    # ========================================================

    if run_test(
        "BUY + SELL CONFLICT",

        {
            "signal": "BUY",
            "total": 120
        },

        {
            "signal": "SELL",
            "buy_score": 30,
            "sell_score": 70,
            "confidence": 70
        },

        "HOLD"
    ):
        passed += 1
    else:
        failed += 1


    # ========================================================
    # TEST 5
    # MARKET SELL + STRATEGY BUY
    # Expected: HOLD
    # ========================================================

    if run_test(
        "SELL + BUY CONFLICT",

        {
            "signal": "SELL",
            "total": 80
        },

        {
            "signal": "BUY",
            "buy_score": 70,
            "sell_score": 30,
            "confidence": 70
        },

        "HOLD"
    ):
        passed += 1
    else:
        failed += 1


    # ========================================================
    # FINAL REPORT
    # ========================================================

    print("=" * 60)
    print("🧪 DECISION ENGINE TEST REPORT")
    print("=" * 60)

    print(f"Total Tests : {passed + failed}")
    print(f"Passed      : {passed}")
    print(f"Failed      : {failed}")

    if failed == 0:
        print("Status      : ✅ ALL TESTS PASSED")
    else:
        print("Status      : ❌ SOME TESTS FAILED")

    print("=" * 60)


if __name__ == "__main__":
    main()