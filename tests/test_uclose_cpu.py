"""CPU evidence must refuse reset counters, PID reuse and incomplete process scopes."""

from measure_uclose_cpu import valid_counters


def test_monotonic_stable_process_counters_are_valid():
    before = {1: ("browser", 1.0, 100), 2: ("GPU", 2.0, 200)}
    after = {1: ("browser", 1.1, 100), 2: ("GPU", 2.0, 200)}
    assert valid_counters(before, after)


def test_decreasing_counter_is_invalid_even_if_aggregate_is_positive():
    assert not valid_counters(
        {1: ("browser", 1, 100), 2: ("GPU", 2, 200)}, {1: ("browser", 10, 100), 2: ("GPU", 1, 200)}
    )


def test_pid_reuse_is_invalid():
    assert not valid_counters({1: ("browser", 1, 100)}, {1: ("browser", 2, 101)})


def test_process_type_change_is_invalid():
    assert not valid_counters({1: ("browser", 1, 100)}, {1: ("GPU", 2, 100)})


def test_incomplete_process_scope_is_invalid():
    assert not valid_counters({1: ("browser", 1, 100)}, {})


def test_empty_counter_scope_cannot_prove_zero_cpu():
    assert not valid_counters({}, {})
