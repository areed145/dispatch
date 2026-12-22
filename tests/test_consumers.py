"""Which durable consumer reads what: the table alone. ``test_relay.py`` runs it against a real NATS."""

from __future__ import annotations

from dispatch.consumers import Consumers, Wanted, owner
from dispatch.db import Database


def test_a_changed_pattern_keeps_its_consumer_within_a_domain() -> None:
    c = Consumers(Database("memory"))
    a, b = Wanted("trigger", "t", "sigint.*.alert.*", "t"), Wanted("trigger", "t", "ha.*.state.*", "t-1")
    assert c.assign([a, b], set()) == {"t": a, "t-1": b} and not c.stale()
    # the other way round, and one changed: each stays with its domain, whatever name it would get now
    b2, a2 = Wanted("trigger", "t", "ha.*.state.*", "t"), Wanted("trigger", "t", "sigint.*.door.*", "t-1")
    assert c.assign([b2, a2], set()) == {"t": a2, "t-1": b2} and not c.stale()


def test_the_pattern_read_now_is_the_one_matched_first() -> None:
    c = Consumers(Database("memory"))
    one, two = Wanted("trigger", "t", "sigint.*.a.*", "t"), Wanted("trigger", "t", "sigint.*.b.*", "t-1")
    c.assign([one, two], set())
    c.reads("t", "sigint.*.c.*")
    changed = Wanted("trigger", "t", "sigint.*.c.*", "t-1")
    assert c.assign([two, changed], set()) == {"t-1": two, "t": changed}


def test_what_nothing_wants_is_stale_unless_it_is_set_aside() -> None:
    c = Consumers(Database("memory"))
    c.assign([Wanted("trigger", "t", "sigint.*.a.*", "t", "hewie"), Wanted("page", "p", "sigint.*.b.*", "p", "hewie")], set())
    c.assign([], {owner("trigger", "t", "hewie")})
    assert c.stale() == {"p"}


def test_a_name_in_use_is_not_given_twice() -> None:
    c = Consumers(Database("memory"))
    first, second = Wanted("trigger", "t", "ha.*.a.*", "t-1"), Wanted("trigger", "t-1", "sigint.*.a.*", "t-1")
    out = c.assign([first, second], set())
    assert out["t-1"] == second and set(out.values()) == {first, second}  # as before names were written down
    assert c.assign([second, first], set()) == out


def test_a_rule_that_moves_from_a_setup_to_the_file_keeps_its_place() -> None:
    c = Consumers(Database("memory"))
    c.assign([Wanted("page", "p", "sigint.*.a.*", "p", "hewie")], set())
    mine = Wanted("page", "p", "sigint.*.a.*", "p")
    assert c.assign([mine], set()) == {"p": mine} and not c.stale()
    assert c.assign([mine], set()) == {"p": mine}


def test_one_that_takes_the_name_of_a_setup_set_aside_gets_its_own() -> None:
    c = Consumers(Database("memory"))
    theirs = Wanted("page", "p", "sigint.*.a.*", "p", "hewie")
    c.assign([theirs], set())
    mine = Wanted("page", "p", "sigint.*.a.*", "p")
    assert c.assign([mine], {theirs.owner}) == {"p-r2": mine} and c.stale() == {"p-r2"}
    assert c.assign([theirs], set()) == {"p": theirs}


def test_a_twin_goes_on_where_the_one_set_aside_was_and_hands_it_back() -> None:
    c = Consumers(Database("memory"))
    theirs = Wanted("page", "p", "sigint.*.a.*", "p", "hewie")
    c.assign([theirs], set())
    mine = Wanted("page", "p", "sigint.*.a.*", "p", twin=theirs.owner)
    assert c.assign([mine], {theirs.owner}) == {"p": mine}
    assert c.assign([mine], {theirs.owner}) == {"p": mine} and not c.stale()
    assert c.assign([theirs], set()) == {"p": theirs} and not c.stale()


def test_a_place_goes_back_to_a_setup_that_is_still_left_out() -> None:
    c = Consumers(Database("memory"))
    theirs = Wanted("page", "p", "sigint.*.a.*", "p", "hewie")
    c.assign([theirs], set())
    c.assign([Wanted("page", "p", "sigint.*.a.*", "p", twin=theirs.owner)], {theirs.owner})
    assert c.assign([], {theirs.owner}) == {} and not c.stale()
    assert c.assign([theirs], set()) == {"p": theirs} and not c.stale()


def test_a_place_goes_back_to_the_setup_it_came_from() -> None:
    c = Consumers(Database("memory"))
    hewie, donald = (Wanted("page", "p", "sigint.*.a.*", f"p-{s}", s) for s in ("hewie", "donald"))
    aside = {hewie.owner, donald.owner}
    c.assign([hewie, donald], set())
    copy = Wanted("page", "p", "sigint.*.a.*", "p", twin=donald.owner)
    other = Wanted("page", "p", "sigint.*.b.*", "p-b")  # the file may have two rules of one name
    assert c.assign([copy, other], aside) == {"p-donald": copy, "p-b": other}
    c.cleared("p-b")
    assert c.assign([copy], aside) == {"p-donald": copy} and c.stale() == {"p-b"}
    assert c.assign([], aside) == {} and c.stale() == {"p-b"}
    assert c.assign([hewie, donald], set()) == {"p-hewie": hewie, "p-donald": donald}


def test_a_setup_that_fits_again_gets_its_own_place_not_another_rules() -> None:
    c = Consumers(Database("memory"))
    other, theirs = Wanted("page", "p", "sigint.*.b.*", "a"), Wanted("page", "p", "sigint.*.a.*", "z", "hewie")
    c.assign([theirs, other], set())  # so the other's row comes first
    c.assign([other, Wanted("page", "p", "sigint.*.a.*", "p", twin=theirs.owner)], {theirs.owner})
    assert c.assign([theirs], set()) == {"z": theirs}


def test_a_place_in_each_domain_goes_over_and_back() -> None:
    c = Consumers(Database("memory"))
    theirs = [Wanted("trigger", "t", p, n, "hewie") for p, n in (("sigint.*.a.*", "t"), ("ha.*.a.*", "t-1"))]
    copies = [Wanted("trigger", "t", w.pattern, w.name, twin=w.owner) for w in theirs]
    c.assign(theirs, set())
    assert c.assign(copies, {theirs[0].owner}) == dict(zip(("t", "t-1"), copies, strict=True))
    assert c.assign(theirs, set()) == dict(zip(("t", "t-1"), theirs, strict=True)) and not c.stale()
