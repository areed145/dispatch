"""Which durable consumer reads what: the table alone. ``test_relay.py`` runs it against a real NATS."""

from __future__ import annotations

from dispatch.consumers import Consumers, Wanted
from dispatch.db import Database


def test_a_changed_pattern_keeps_its_consumer_within_a_domain() -> None:
    c = Consumers(Database("memory"))
    a, b = Wanted("trigger:t", "sigint.*.alert.*", "t"), Wanted("trigger:t", "ha.*.state.*", "t-1")
    assert c.assign([a, b], set()) == {"t": a, "t-1": b} and not c.stale()
    # the other way round, and one changed: each stays with its domain, whatever name it would get now
    b2, a2 = Wanted("trigger:t", "ha.*.state.*", "t"), Wanted("trigger:t", "sigint.*.door.*", "t-1")
    assert c.assign([b2, a2], set()) == {"t": a2, "t-1": b2} and not c.stale()


def test_the_pattern_read_now_is_the_one_matched_first() -> None:
    c = Consumers(Database("memory"))
    one, two = Wanted("trigger:t", "sigint.*.a.*", "t"), Wanted("trigger:t", "sigint.*.b.*", "t-1")
    c.assign([one, two], set())
    c.reads("t", "sigint.*.c.*")
    changed = Wanted("trigger:t", "sigint.*.c.*", "t-1")
    assert c.assign([two, changed], set()) == {"t-1": two, "t": changed}


def test_what_nothing_wants_is_stale_unless_it_is_set_aside() -> None:
    c = Consumers(Database("memory"))
    c.assign([Wanted("trigger:t@hewie", "sigint.*.a.*", "t"), Wanted("page:p@hewie", "sigint.*.b.*", "p")], set())
    c.assign([], {"trigger:t@hewie"})
    assert c.stale() == {"p"}


def test_a_name_in_use_is_not_given_twice() -> None:
    c = Consumers(Database("memory"))
    first, second = Wanted("trigger:t", "ha.*.a.*", "t-1"), Wanted("trigger:t-1", "sigint.*.a.*", "t-1")
    out = c.assign([first, second], set())
    assert list(out.values()) == [first, second] and len(out) == 2
    assert c.assign([second, first], set()) == out
