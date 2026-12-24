import xml.etree.ElementTree as ET

import pytest

from myai.engine.xlsx_dates import date_styles, format_serial


def test_date_styles_maps_builtin_and_custom_formats():
    root = ET.fromstring(
        '''<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="4">
            <numFmt numFmtId="164" formatCode="yyyy-mm-dd"/>
            <numFmt numFmtId="165" formatCode="h:mm:ss"/>
            <numFmt numFmtId="166" formatCode="yyyy-mm-dd hh:mm"/>
            <numFmt numFmtId="167" formatCode="0.00%"/>
          </numFmts>
          <cellXfs count="8">
            <xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="20"/>
            <xf numFmtId="22"/><xf numFmtId="164"/><xf numFmtId="165"/>
            <xf numFmtId="166"/><xf numFmtId="167"/>
          </cellXfs>
        </styleSheet>'''
    )
    assert date_styles(root) == {1: "date", 2: "time", 3: "datetime", 4: "date", 5: "time", 6: "datetime"}


@pytest.mark.parametrize(
    ("value", "kind", "date1904", "expected"),
    [
        ("1", "date", False, "1900-01-01"),
        ("59", "date", False, "1900-02-28"),
        ("59.999999", "date", False, "1900-02-28"),
        ("61", "date", False, "1900-03-01"),
        ("0", "date", True, "1904-01-01"),
        ("1", "date", True, "1904-01-02"),
        ("1.5", "time", False, "12:00:00"),
        ("2.25", "time", False, "06:00:00"),
        ("2.5", "datetime", False, "1900-01-02T12:00:00"),
        ("0.000011574074", "time", False, "00:00:01"),
    ],
)
def test_format_serial(value, kind, date1904, expected):
    assert format_serial(value, kind, date1904) == expected


@pytest.mark.parametrize("value", ["60", "-1", "999999999", "not-a-number", "NaN", "Infinity"])
def test_invalid_or_unrepresentable_serial_is_preserved(value):
    assert format_serial(value, "date", False) == value


@pytest.mark.parametrize("value", ["1e2", "", " 1"])
def test_invalid_time_values_are_preserved(value):
    assert format_serial(value, "time", False) == value


def test_time_format_does_not_turn_whole_days_into_dates():
    assert format_serial("3", "time", False) == "00:00:00"


def test_numbers_and_durations_are_not_clock_times():
    root = ET.fromstring(
        '<styleSheet><numFmts><numFmt numFmtId="164" formatCode="[h]:mm:ss"/>'
        '<numFmt numFmtId="165" formatCode="0.00 &quot;USD&quot;"/></numFmts>'
        '<cellXfs><xf numFmtId="46"/><xf numFmtId="164"/><xf numFmtId="165"/></cellXfs></styleSheet>'
    )
    assert date_styles(root) == {}
    assert format_serial('9' * 10000, 'date', False) == '9' * 10000


@pytest.mark.parametrize("code", ["mmm", "mmmm"])
def test_month_names_are_dates(code):
    root = ET.fromstring(
        f'<styleSheet><numFmts><numFmt numFmtId="164" formatCode="{code}"/></numFmts>'
        '<cellXfs><xf numFmtId="164"/></cellXfs></styleSheet>'
    )
    assert date_styles(root) == {0: "date"}
