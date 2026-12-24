"""Die Monatsgrenze für Datendienste, die Geld kosten (``myai.data_budget``): verbindlich je Person und Dienst über alle Vorhaben,
auch bei gleichzeitigen Abrufen, nach einem Neustart und bei einer verlorenen Antwort. Alles gegen eine echte Datenbank."""

import threading
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import myai.base.database as core_database
from myai import data_budget, upkeep

SERVICE = 'messdienst'
DAY = datetime(2026, 12, 16, 12, 0).timestamp()
NEXT_MONTH = datetime(2027, 1, 2, 12, 0).timestamp()


@pytest.fixture(autouse=True)
def budget(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "budget.sqlite"}', connect_args={'check_same_thread': False})
    core_database.Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    monkeypatch.setattr(core_database, 'SessionLocal', maker)
    monkeypatch.setattr(upkeep, 'clock', lambda: DAY)
    yield maker
    engine.dispose()


def test_text_becomes_exact_micro_dollars_and_back_to_words():
    assert data_budget.micro_of_text('5') == 5_000_000
    assert data_budget.micro_of_text('2,50') == 2_500_000
    assert data_budget.micro_of_text(' 0.5 $ ') == 500_000
    assert data_budget.micro_of_text(5) == 5_000_000
    for bad in ('', 'viel', '0', '0,001', '-3', '1e999', 'NaN', '10001', None, True, []):
        with pytest.raises(ValueError):
            data_budget.micro_of_text(bad)
    assert data_budget.in_words(24_000) == '0,024 $'
    assert data_budget.in_words(70_000) == '0,07 $'
    assert data_budget.in_words(5_000_000) == '5 $'
    assert data_budget.in_words(4_950_000) == '4,95 $'
    assert data_budget.in_words(0) == '0 $'
    assert data_budget.micro_of_usd(0.0168) == 16_800 and data_budget.micro_of_usd(0.0000001) == 1


def test_without_a_limit_there_is_no_call_and_the_sentence_says_what_to_do():
    with pytest.raises(data_budget.OverLimit, match='Ohne Betrag gibt es keinen Abruf') as refused:
        data_budget.reserve('alice', SERVICE, 24_000)
    assert refused.value.limit is None
    assert data_budget.state('alice', SERVICE)['ausgegeben'] == 0, 'nothing was booked'


def test_a_call_beyond_the_limit_is_refused_with_the_figures_and_nothing_is_booked():
    data_budget.set_limit('alice', SERVICE, 100_000)
    first = data_budget.reserve('alice', SERVICE, 60_000)
    with pytest.raises(data_budget.OverLimit) as refused:
        data_budget.reserve('alice', SERVICE, 60_000)
    assert 'Monatsgrenze von 0,10 $' in str(refused.value) and '0,06 $ sind schon ausgegeben' in str(refused.value)
    assert refused.value.left == 40_000
    assert data_budget.state('alice', SERVICE)['ausgegeben'] == 60_000
    data_budget.settle(first, 30_000)  # the service charged less: the rest is free again
    assert data_budget.room('alice', SERVICE) == 70_000
    data_budget.reserve('alice', SERVICE, 70_000)  # exactly the limit still fits
    with pytest.raises(data_budget.OverLimit):
        data_budget.reserve('alice', SERVICE, 1)


def test_parallel_calls_never_get_past_the_limit_even_from_different_vorhaben():
    data_budget.set_limit('alice', SERVICE, 1_000_000)
    booked, refused = [], []
    start = threading.Barrier(40)

    def call():
        start.wait()
        try:
            booked.append(data_budget.reserve('alice', SERVICE, 132_000))
        except data_budget.OverLimit:
            refused.append(1)

    threads = [threading.Thread(target=call) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(booked) == 7 and len(refused) == 33, 'only seven times 0,132 $ fit into 1 $'
    assert data_budget.state('alice', SERVICE)['ausgegeben'] == 7 * 132_000 <= 1_000_000


def test_a_lost_answer_counts_as_spent_in_full_and_so_does_a_call_left_open_by_a_restart(budget):
    data_budget.set_limit('alice', SERVICE, 200_000)
    lost = data_budget.reserve('alice', SERVICE, 132_000)
    data_budget.lose(lost)
    now = data_budget.state('alice', SERVICE)
    assert now['ausgegeben'] == 132_000 and now['ohne_antwort'] == 1
    open_one = data_budget.reserve('alice', SERVICE, 60_000)  # the process ends here: the booking stays „offen“
    assert open_one and data_budget.state('alice', SERVICE)['ohne_antwort'] == 2
    # a new process reads the same database: the limit still holds, nothing came back
    with pytest.raises(data_budget.OverLimit):
        data_budget.reserve('alice', SERVICE, 10_000)
    assert data_budget.room('alice', SERVICE) == 8_000


def test_a_call_that_never_went_out_is_released_and_a_finished_one_counts_what_the_service_charged():
    data_budget.set_limit('alice', SERVICE, 100_000)
    gone = data_budget.reserve('alice', SERVICE, 90_000)
    assert data_budget.release(gone) is True and data_budget.state('alice', SERVICE)['ausgegeben'] == 0
    done = data_budget.reserve('alice', SERVICE, 90_000)
    data_budget.settle(done, 16_800)
    assert data_budget.state('alice', SERVICE) | {'monat': ''} == {
        'grenze': 100_000, 'ausgegeben': 16_800, 'ohne_antwort': 0, 'monat': '', 'by_caller': {}}  # fmt: skip
    assert data_budget.settle(done, 150_000) is False  # settled bookings stay immutable
    assert data_budget.release(done) is False
    higher = data_budget.reserve('alice', SERVICE, 80_000)
    assert data_budget.settle(higher, 150_000) is True  # a higher price than booked is counted as it is, never hidden
    assert data_budget.state('alice', SERVICE)['ausgegeben'] == 166_800
    assert data_budget.release('does-not-exist') is False


def test_the_month_is_the_local_month_and_a_new_month_starts_at_zero_with_the_same_limit(monkeypatch):
    data_budget.set_limit('alice', SERVICE, 100_000)
    data_budget.settle(data_budget.reserve('alice', SERVICE, 90_000), 90_000)
    assert data_budget.state('alice', SERVICE)['monat'] == '2026-12' and data_budget.room('alice', SERVICE) == 10_000
    monkeypatch.setattr(upkeep, 'clock', lambda: NEXT_MONTH)
    assert data_budget.state('alice', SERVICE) | {'x': 1} == {
        'grenze': 100_000, 'ausgegeben': 0, 'ohne_antwort': 0, 'monat': '2027-01', 'by_caller': {}, 'x': 1}  # fmt: skip
    data_budget.reserve('alice', SERVICE, 100_000)


def test_each_person_and_each_service_has_a_limit_of_their_own_and_a_deleted_person_takes_theirs_along():
    data_budget.set_limit('alice', SERVICE, 50_000)
    data_budget.set_limit('bob', SERVICE, 500_000)
    data_budget.settle(data_budget.reserve('alice', SERVICE, 50_000), 50_000)
    assert data_budget.room('alice', SERVICE) == 0 and data_budget.room('bob', SERVICE) == 500_000
    assert data_budget.room('alice', 'other') is None
    data_budget.set_limit('alice', SERVICE, 20_000)  # the person lowers it below what is spent: nothing more fits
    with pytest.raises(data_budget.OverLimit):
        data_budget.reserve('alice', SERVICE, 1)
    data_budget.forget_owner('alice')
    assert data_budget.limit_of('alice', SERVICE) is None and data_budget.limit_of('bob', SERVICE) == 500_000


def test_only_the_last_two_years_of_booking_are_kept(budget, monkeypatch):
    data_budget.set_limit('alice', SERVICE, 100_000)
    monkeypatch.setattr(upkeep, 'clock', lambda: datetime(2024, 5, 1).timestamp())
    data_budget.settle(data_budget.reserve('alice', SERVICE, 1_000), 1_000)
    monkeypatch.setattr(upkeep, 'clock', lambda: DAY)
    data_budget.reserve('alice', SERVICE, 1_000)
    with budget() as db:
        assert {row.month for row in db.query(data_budget.Spend)} == {'2026-12'}


def test_call_with_budget_settles_releases_loses_and_counts_by_caller():
    data_budget.set_limit('alice', SERVICE, 100_000)
    out = data_budget.call_with_budget(
        'alice',
        SERVICE,
        max_micro=30_000,
        caller='beispiel',
        run=lambda: {'cost': 12_000},
        cost_of=lambda r: r['cost'],
    )
    assert out == {'cost': 12_000}
    assert data_budget.state('alice', SERVICE)['by_caller'] == {'beispiel': 12_000}
    with pytest.raises(data_budget.NotSent):
        data_budget.call_with_budget(
            'alice',
            SERVICE,
            max_micro=40_000,
            caller='beispiel',
            run=lambda: (_ for _ in ()).throw(data_budget.NotSent('offline')),
            cost_of=lambda _: 0,
        )
    assert data_budget.state('alice', SERVICE)['ausgegeben'] == 12_000
    with pytest.raises(RuntimeError):
        data_budget.call_with_budget(
            'alice',
            SERVICE,
            max_micro=20_000,
            caller='other',
            run=lambda: (_ for _ in ()).throw(RuntimeError('dropped')),
            cost_of=lambda _: 0,
        )
    now = data_budget.state('alice', SERVICE)
    assert now['ausgegeben'] == 32_000 and now['ohne_antwort'] == 1
    assert now['by_caller'] == {'beispiel': 12_000, 'other': 20_000}
