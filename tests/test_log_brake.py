import logging

from myai.base import log_brake


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append((record.name, record.levelno, record.getMessage()))


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _setup(**options):
    handler = _Collect()
    clock = _Clock()
    log_brake.attach(handler, clock=clock, **options)
    logger = logging.Logger("test-brake", logging.DEBUG)
    logger.addHandler(handler)
    return handler, clock, logger


def _other(handler, name):
    return [line for line in handler.lines if line[0] == name]


def test_same_message_is_limited_and_summarised():
    handler, clock, logger = _setup()
    for _ in range(10_000):
        logger.error("page broken")
    assert len(handler.lines) == 20
    clock.now += 61
    logger.info("later")
    assert len(handler.lines) == 22
    assert "9980-mal wiederholt (unterdrückt)" in handler.lines[20][2]
    assert "page broken" in handler.lines[20][2]
    assert handler.lines[21][2] == "later"


def test_changing_numbers_in_args_count_as_same():
    handler, clock, logger = _setup()
    for number in range(500):
        logger.warning("object %d is broken", number)
    assert len(handler.lines) == 20


def test_different_sources_and_levels_do_not_disturb_each_other():
    handler, clock, logger = _setup()
    other = logging.Logger("other", logging.DEBUG)
    other.addHandler(handler)
    for _ in range(100):
        logger.warning("same")
    for _ in range(100):
        other.warning("same")
        logger.error("same")
    assert len(_other(handler, "other")) == 20
    assert len([line for line in handler.lines if line[1] == logging.ERROR]) == 20
    assert len([line for line in handler.lines if line[:2] == ("test-brake", logging.WARNING)]) == 20


def test_window_over_lets_message_through_again_with_summary():
    handler, clock, logger = _setup()
    for _ in range(30):
        logger.warning("same")
    clock.now += 61
    logger.warning("same")
    messages = [line[2] for line in handler.lines]
    assert len(messages) == 22
    assert messages[20].endswith("10-mal wiederholt (unterdrückt)")
    assert messages[21] == "same"
    for _ in range(25):
        logger.warning("same")
    assert len(handler.lines) == 22 + 19


def test_critical_always_passes():
    handler, clock, logger = _setup()
    for _ in range(100):
        logger.critical("fatal")
    assert len(handler.lines) == 100


def test_many_different_messages_of_one_logger_are_limited():
    handler, clock, logger = _setup()
    for number in range(5000):
        logger.warning(f"line {number}")
    assert len(handler.lines) == 600
    other = logging.Logger("quiet", logging.DEBUG)
    other.addHandler(handler)
    other.warning("still here")
    assert handler.lines[-1] == ("quiet", logging.WARNING, "still here")
    clock.now += 61
    other.warning("again")
    summary = handler.lines[-2][2]
    assert summary.startswith("test-brake")
    assert "4400-mal wiederholt (unterdrückt)" in summary


def test_tracked_keys_stay_bounded():
    handler, clock, logger = _setup(max_keys=50, per_logger_limit=10**9)
    brake = handler.filters[0]
    for number in range(2000):
        logger.warning(f"distinct {number}")
    assert len(brake._messages) <= 50
    assert len(brake._loggers) <= 50
    assert len(handler.lines) == 2000


def test_evicted_key_reports_what_it_held_back():
    handler, clock, logger = _setup(max_keys=3)
    for _ in range(25):
        logger.warning("first")
    for number in range(3):
        logger.warning(f"other {number}")
    assert any("5-mal wiederholt (unterdrückt)" in line[2] for line in handler.lines)


def test_application_attaches_brake_to_both_handlers():
    import logging.handlers

    from myai.app import application  # noqa: F401

    handlers = logging.getLogger().handlers
    assert handlers
    for handler in handlers:
        if isinstance(handler, (logging.StreamHandler, logging.handlers.RotatingFileHandler)):
            assert any(isinstance(f, log_brake.LogBrake) for f in handler.filters)
