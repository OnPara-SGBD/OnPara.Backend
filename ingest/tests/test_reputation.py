"""Proves del worker de reputació (bloc 4): les decisions, sense Redis ni PostgreSQL.

Executa-les amb:  docker compose run --rm reputation pytest
"""

from workers.reputation import decide_with_renfe, decide_with_votes, reputation_formula


# --- Reports que Renfe pot comprovar (RF-24) ---

def test_delay_confirmed_by_renfe():
    d = decide_with_renfe("retard", observed_min=9, official_min=7, cancelled=False)
    assert d.hit and d.reason == "Renfe ha confirmat el teu retard"


def test_delay_that_renfe_did_not_see():
    d = decide_with_renfe("retard", observed_min=10, official_min=1, cancelled=False)
    assert not d.hit


def test_delay_far_from_the_official_one():
    d = decide_with_renfe("retard", observed_min=25, official_min=8, cancelled=False)
    assert not d.hit and "+8 min" in d.reason


def test_on_time_report():
    assert decide_with_renfe("puntual", None, 2, False).hit
    d = decide_with_renfe("puntual", None, 11, False)
    assert not d.hit and d.reason == "Vas dir puntual i anava +11 min"  # com al disseny


def test_cancellation():
    assert decide_with_renfe("cancellat", None, None, cancelled=True).hit
    assert not decide_with_renfe("cancellat", None, 3, cancelled=False).hit


def test_no_official_data_means_no_decision():
    assert decide_with_renfe("retard", 9, None, False) is None


# --- Consens ponderat per la reputació (RF-25, RF-26) ---

def test_three_normal_voters_confirm():
    d = decide_with_votes("ple", author_weight=0.5, votes=[(1, 0.5), (1, 0.6), (1, 0.5)])
    assert d.hit and d.reason == "3 viatgers han confirmat «Ple»"


def test_not_enough_votes_yet():
    assert decide_with_votes("ple", author_weight=0.5, votes=[(1, 0.5)]) is None


def test_gps_verified_author_weighs_double():
    # L'autor amb GPS (0,8 x 2 = 1,6) + un vot (0,5): ja n'hi ha prou
    assert decide_with_votes("sense_clima", author_weight=1.6, votes=[(1, 0.5)]).hit
    # El mateix autor sense GPS (0,8) + un vot (0,5): encara no
    assert decide_with_votes("sense_clima", author_weight=0.8, votes=[(1, 0.5)]) is None


def test_reliable_voters_can_deny():
    d = decide_with_votes("aturat", author_weight=0.5, votes=[(-1, 0.9), (-1, 0.8), (-1, 0.7)])
    assert not d.hit and d.reason == "3 viatgers han desmentit «Aturat»"


def test_unreliable_crowd_weighs_less_than_reliable_voters():
    # 4 vots a favor de gent poc fiable (0,2) contra 2 en contra de gent fiable (0,9 x 2 GPS)
    votes = [(1, 0.2)] * 4 + [(-1, 1.8), (-1, 1.8)]
    assert not decide_with_votes("ple", author_weight=0.2, votes=votes).hit


def test_formula():
    assert reputation_formula(0, 0) == 0.5
    assert reputation_formula(40, 48) == 0.82
