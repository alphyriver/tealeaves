"""Forgetting a person deletes only tealeaves' series for them."""
from tealeaves.metrics.push import forget_selector, person_label


def test_forget_selector_is_scoped_to_tealeaves_jobs():
    sel = forget_selector([17])
    assert sel == '{job=~"tealeaves_.*",person="p017"}'
    assert person_label(17, me=1) in sel
