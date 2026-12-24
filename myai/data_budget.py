"""Die Monatsgrenze für Datendienste, die Geld kosten (der Katalog „Datenquellen“ einer Erweiterung).

Die Grenze gilt je Person und Dienst über **alle Vorhaben** und bleibt auf diesem Gerät: sie steht in der Datenbank,
nicht in einem Paket, nicht im Abgleich, nicht in der Sicherung und nicht in einer Schlüsselübertragung. Ohne Betrag gibt es
keinen Abruf; wer die Grenze selbst anhebt, hebt sie an.

Geld wird nur in Mikro-Dollar gerechnet (ganze Zahlen, ein Dollar sind eine Million), nie in Kommazahlen.

Ein Abruf läuft in drei Schritten, jeder fest in die Datenbank geschrieben, bevor es weitergeht:

1. ``reserve``: unter einer Sperre wird der höchstmögliche Preis des Abrufs auf den Monat geschrieben (Zustand ``offen``), wenn
   er unter die Grenze passt, sonst ``OverLimit``. Zwei gleichzeitige Abrufe (auch aus zwei Vorhaben) sehen die Vorbuchung des
   anderen; es passt nur, was zusammen noch unter die Grenze passt.
2. Die Anfrage geht hinaus.
3. ``settle`` schreibt den Preis, den der Dienst meldet (``fertig``); ``release`` nimmt die Vorbuchung zurück, wenn nichts hinaus
   ging; ``lose`` lässt sie stehen (``verloren``), wenn die Antwort fehlt: dann gilt der höchstmögliche Preis als ausgegeben.

Ein Neustart mitten im Abruf lässt die Vorbuchung ``offen`` stehen; auch sie zählt voll. Der Monat ist der Ortsmonat des Geräts,
in dem reserviert wurde.
"""

from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
import threading
import uuid

from sqlalchemy import Column, Integer, String

import myai.base.database as _database
from myai.base.database import Base

MICRO = 1_000_000
MAX_LIMIT_USD = 10_000  # darüber ist es ein Tippfehler
MIN_LIMIT_MICRO = 10_000  # 0,01 $
KEEP_MONTHS = 24
OPEN, DONE, LOST = 'offen', 'fertig', 'verloren'

_lock = threading.Lock()


class OverLimit(Exception):
    """Der Abruf passt nicht mehr unter die Monatsgrenze, oder es gibt keine."""

    def __init__(self, message, *, left=0, limit=None):
        super().__init__(message)
        self.left = left  # was noch frei ist, in Mikro-Dollar
        self.limit = limit  # die Grenze, in Mikro-Dollar, oder None ohne Grenze


class Limit(Base):
    __tablename__ = 'myai_data_limits'
    owner = Column(String, primary_key=True)
    service = Column(String(40), primary_key=True)
    micro = Column(Integer, nullable=False)  # SQLite-Integer sind 64 Bit


class Spend(Base):
    __tablename__ = 'myai_data_spend'
    id = Column(String(40), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    service = Column(String(40), nullable=False)
    month = Column(String(7), nullable=False)
    micro = Column(Integer, nullable=False)  # vorgebucht (offen, verloren) oder tatsächlich (fertig)
    state = Column(String(10), nullable=False)
    caller = Column(String(48), nullable=False, default='')  # welche Erweiterung den Abruf ausgelöst hat (leer: Kern)


class Standing(Base):
    """Was auf **diesem Gerät** ohne weiteren Klick bezahlen darf („jede Woche nachsehen“): das Zeichen der Zustimmung, die hier gegeben wurde.
    Im Vorhaben steht dasselbe Zeichen; ein anderes Gerät kennt es nicht und bezahlt darum nie von selbst."""

    __tablename__ = 'myai_data_standing'
    owner = Column(String, primary_key=True)
    subject = Column(String(400), primary_key=True)
    token = Column(String(40), nullable=False)


def init_store(db):
    Limit.__table__.create(db.connection(), checkfirst=True)
    Standing.__table__.create(db.connection(), checkfirst=True)
    Spend.__table__.create(db.connection(), checkfirst=True)


def month_of(seconds):
    return datetime.fromtimestamp(seconds).strftime('%Y-%m')


def _now():
    from myai import upkeep

    return upkeep.clock()


def micro_of_text(value):
    """Ein getippter Dollarbetrag („5“, „2,50“, „0.5“) in Mikro-Dollar, sonst ``ValueError`` mit einem Satz."""
    if not isinstance(value, str) and not (isinstance(value, (int, float)) and not isinstance(value, bool)):
        raise ValueError('Bitte gib einen Betrag in Dollar an, zum Beispiel 5.')
    text = str(value).strip().replace(' ', '').replace('$', '')
    if ',' in text and '.' in text:
        text = text.replace('.', '')
    text = text.replace(',', '.')
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError('Bitte gib einen Betrag in Dollar an, zum Beispiel 5.') from None
    if not amount.is_finite() or amount * MICRO < MIN_LIMIT_MICRO:
        raise ValueError('Der Betrag muss mindestens 0,01 $ sein. Ohne Betrag gibt es keinen Abruf.')
    if amount > MAX_LIMIT_USD:
        raise ValueError(f'Der Betrag darf höchstens {MAX_LIMIT_USD:,} $ sein.'.replace(',', '.'))
    return int((amount * MICRO).to_integral_value(rounding=ROUND_HALF_UP))


def micro_of_usd(value):
    """Der Preis eines Dienstes (Dollar als Zahl) in Mikro-Dollar, aufgerundet; nie negativ, nie unendlich."""
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError('cost')
    return int((amount * MICRO).to_integral_value(rounding=ROUND_CEILING))


def in_words(micro):
    """Mikro-Dollar in deutscher Schreibweise: ``0,024 $``, ``0,07 $``, ``5 $`` (höchstens sechs Stellen, zwei mindestens)."""
    amount = Decimal(micro) / MICRO
    text = f'{amount:f}'
    if '.' in text:
        whole, _, fraction = text.partition('.')
        fraction = fraction.rstrip('0')
        if not fraction:
            text = whole
        else:
            text = f'{whole},{fraction.ljust(2, "0")}'
    return f'{text} $'


def limit_of(owner, service):
    """Die Monatsgrenze in Mikro-Dollar oder None (keine eingetragen)."""
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        row = db.get(Limit, (owner, service))
        return row.micro if row else None


def set_limit(owner, service, micro):
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        row = db.get(Limit, (owner, service))
        if row is None:
            db.add(Limit(owner=owner, service=service, micro=micro))
        else:
            row.micro = micro
        db.commit()


def allow_standing(owner, subject):
    """Die Zustimmung der Person auf diesem Gerät; gibt ihr neues Zeichen."""
    token = uuid.uuid4().hex
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        db.merge(Standing(owner=owner, subject=subject, token=token))
        db.commit()
    return token


def standing(owner, subject):
    """Das Zeichen der Zustimmung auf diesem Gerät, oder None."""
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        row = db.get(Standing, (owner, subject))
        return row.token if row else None


def end_standing(owner, subject):
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        db.query(Standing).filter_by(owner=owner, subject=subject).delete()
        db.commit()


def _spent(db, owner, service, month):
    rows = db.query(Spend).filter_by(owner=owner, service=service, month=month).all()
    by_caller = {}
    for row in rows:
        if row.caller:
            by_caller[row.caller] = by_caller.get(row.caller, 0) + row.micro
    return sum(row.micro for row in rows), sum(1 for row in rows if row.state in (OPEN, LOST)), by_caller


def state(owner, service):
    """Was die Seite zeigt: ``{'grenze', 'ausgegeben', 'ohne_antwort', 'monat', 'by_caller'}`` (Mikro-Dollar;
    ``grenze`` None ohne Betrag). ``ohne_antwort`` zählt Abrufe, deren Antwort fehlte und die darum voll gezählt sind."""
    month = month_of(_now())
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        spent, lost, by_caller = _spent(db, owner, service, month)
        row = db.get(Limit, (owner, service))
        return {
            'grenze': row.micro if row else None,
            'ausgegeben': spent,
            'ohne_antwort': lost,
            'monat': month,
            'by_caller': by_caller,
        }


def room(owner, service):
    """Wie viel Mikro-Dollar in diesem Monat noch frei sind, oder None ohne Grenze."""
    now = state(owner, service)
    return None if now['grenze'] is None else max(now['grenze'] - now['ausgegeben'], 0)


def over_limit(now, micro):
    """Der Satz, warum ``micro`` nicht mehr passt, oder None; ``now`` ist ``state``."""
    if now['grenze'] is None:
        return 'Trag zuerst ein, wie viel du im Monat höchstens ausgeben willst. Ohne Betrag gibt es keinen Abruf.'
    left = max(now['grenze'] - now['ausgegeben'], 0)
    if micro <= left:
        return None
    return (
        f'Das passt nicht mehr in deine Monatsgrenze von {in_words(now["grenze"])}: '
        f'{in_words(now["ausgegeben"])} sind schon ausgegeben, frei sind noch {in_words(left)}. '
        'Du kannst die Grenze unter Datenquellen ändern.'
    )


def reserve(owner, service, micro, *, caller=''):
    """Die Vorbuchung des höchsten Preises; gibt ihre Kennung. ``OverLimit`` mit dem Satz, wenn es nicht passt."""
    if type(micro) is not int or micro < 0:
        raise ValueError('micro must be a non-negative integer')
    month = month_of(_now())
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        spent, lost, _ = _spent(db, owner, service, month)
        row = db.get(Limit, (owner, service))
        now = {'grenze': row.micro if row else None, 'ausgegeben': spent, 'ohne_antwort': lost, 'monat': month}
        if why := over_limit(now, micro):
            left = 0 if now['grenze'] is None else max(now['grenze'] - spent, 0)
            raise OverLimit(why, left=left, limit=now['grenze'])
        ticket = uuid.uuid4().hex
        db.add(
            Spend(
                id=ticket,
                owner=owner,
                service=service,
                month=month,
                micro=micro,
                state=OPEN,
                caller=str(caller or '')[:48],
            )
        )
        # nur die letzten Monate bleiben
        oldest = _oldest(month)
        db.query(Spend).filter(Spend.owner == owner, Spend.month < oldest).delete()
        db.commit()
        return ticket


class NotSent(Exception):
    """Der Abruf ging nicht hinaus: die Vorbuchung wird in ``call_with_budget`` wieder freigegeben."""


def call_with_budget(owner, service, *, max_micro, run, cost_of, caller=''):
    """Ein bezahlter Dienstaufruf in den drei festen Schritten (``reserve`` -> ``run`` -> ``settle``/``release``/``lose``).
    Wirft ``run`` ``NotSent``, entfällt die Vorbuchung; bei jedem anderen Fehler bleibt der Höchstpreis als ``verloren``."""
    ticket = reserve(owner, service, max_micro, caller=caller)
    try:
        result = run()
    except NotSent:
        release(ticket)
        raise
    except Exception:
        lose(ticket)
        raise
    try:
        actual = cost_of(result)
    except Exception:
        lose(ticket)
        raise
    settle(ticket, max_micro if actual is None else actual)
    return result


def _oldest(month):
    year, number = int(month[:4]), int(month[5:])
    total = year * 12 + number - 1 - KEEP_MONTHS
    return f'{total // 12:04d}-{total % 12 + 1:02d}'


def _change(ticket, state_, micro=None):
    if micro is not None and (type(micro) is not int or micro < 0):
        raise ValueError('micro must be a non-negative integer')
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        row = db.get(Spend, ticket)
        if row is None or row.state != OPEN:
            return False
        if state_ is None:
            db.delete(row)
        else:
            row.state = state_
            if micro is not None:
                row.micro = micro
        db.commit()
        return True


def settle(ticket, micro):
    """Der Dienst hat geantwortet: es zählt, was er berechnet (auch mehr als die Vorbuchung, auch 0)."""
    return _change(ticket, DONE, micro)


def release(ticket):
    """Nichts ging hinaus: die Vorbuchung entfällt."""
    return _change(ticket, None)


def lose(ticket):
    """Die Antwort fehlt: der höchste Preis bleibt als ausgegeben stehen."""
    return _change(ticket, LOST)


def forget_owner(owner):
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        db.query(Spend).filter_by(owner=owner).delete()
        db.query(Limit).filter_by(owner=owner).delete()
        db.query(Standing).filter_by(owner=owner).delete()
        db.commit()
