"""Small callable with one intentional decimal-conversion defect."""


def convert(value: float) -> str:
    """Convert the sample's supported integers to words.

    Decimal values should be rendered as ``<whole> point <fraction>``. The
    deliberate bug truncates them to the whole-number result.
    """
    if type(value) not in (int, float):
        raise TypeError("value must be an integer or float")
    words = {0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
    whole = int(value)
    return words.get(whole, str(whole))
