# ==========================================================
# MARKET SIGNAL GENERATOR
# ==========================================================


def generate(total_score):
    """
    Generate trading signal from total market score.

    Score ranges:

        >= 80  : STRONG BUY
        >= 60  : BUY
        >= 40  : HOLD
        >= 20  : SELL
        <  20  : STRONG SELL
    """

    # ------------------------------------------------------
    # SAFETY
    # ------------------------------------------------------

    try:
        total_score = float(total_score)

    except (TypeError, ValueError):

        return "HOLD"

    # ------------------------------------------------------
    # SIGNAL
    # ------------------------------------------------------

    if total_score >= 80:

        return "STRONG BUY"

    elif total_score >= 60:

        return "BUY"

    elif total_score >= 40:

        return "HOLD"

    elif total_score >= 20:

        return "SELL"

    else:

        return "STRONG SELL"


# ==========================================================
# TEST
# ==========================================================

if __name__ == "__main__":

    print("=" * 60)
    print("📡 MARKET SIGNAL GENERATOR TEST")
    print("=" * 60)

    test_scores = [
        100,
        80,
        75,
        60,
        50,
        40,
        30,
        20,
        10,
        0,
        -20,
        -65
    ]

    print(
        "\nScore → Signal"
    )

    print(
        "-" * 60
    )

    for score in test_scores:

        signal = generate(score)

        print(
            f"{score:>7} → {signal}"
        )

    print(
        "-" * 60
    )

    print(
        "\n✅ SIGNAL GENERATOR TEST COMPLETE"
    )

    print(
        "=" * 60
    )