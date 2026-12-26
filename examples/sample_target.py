"""Small callable with one intentional decimal-conversion defect."""


def convert(value: float) -> str:
    """Render integer and float inputs using the integer-part word mapping.

    raises: TypeError
    raises: ValueError
    raises: OverflowError
    post: (
        __return__ == {0: 'zero', 1: 'one', 2: 'two', 3: 'three', 4: 'four', 5:
        'five'}.get(int(value), str(int(value)))
    )
    """
    if type(value) not in (int, float):
        raise TypeError("value must be an integer or float")
    words = {0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
    whole = int(value)
    return words.get(whole, str(whole))
