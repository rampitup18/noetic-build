from noetic.exports.roundtrip import classify


def test_classify():
    assert classify("a", "a") == "same"
    assert classify(None, "") == "same"
    assert classify("x", "") == "lost"
    assert classify("", "x") == "added"
    assert classify("2024-06-21T14:01:26.000", "2024-06-21T00:00:00.000") == "time_dropped"
    assert classify("1799539.00", "1799539") == "format"
    assert classify("POINT (-97.10 30.20)", "POINT (-97.1 30.2)") == "format"
    assert classify("a\r\nb ", "a\nb") == "format"
    assert classify("2024-06-21T00:00:00.000", "2024-06-22T00:00:00.000") == "different"
    assert classify("Approved", "Expired") == "different"
