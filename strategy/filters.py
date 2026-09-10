def check(df):

    last = df.iloc[-1]

    if last["Volume"] <= 0:
        return False

    return True