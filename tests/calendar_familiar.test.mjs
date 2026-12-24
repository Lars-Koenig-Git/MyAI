import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildRrule, describeRrule, formatDayLong, formatWhen, matchRepeatChoice, overlapColumns, parseRrule, repeatChoices,
} from '../myai/web/js/calendar/utils.js';

const now = new Date(2026, 11, 3, 12);

test('times read like in common calendars, the year only for another year', () => {
  assert.equal(formatWhen(new Date(2026, 11, 4, 10), new Date(2026, 11, 4, 11), {now}), 'Fr., 4. Dez., 10:00–11:00');
  assert.equal(formatWhen(new Date(2027, 0, 8, 9, 30), new Date(2027, 0, 8, 10), {now}), 'Fr., 8. Jan. 2027, 09:30–10:00');
  assert.equal(formatWhen(new Date(2026, 11, 4, 22), new Date(2026, 11, 5, 6, 30), {now}), 'Fr., 4. Dez., 22:00 – Sa., 5. Dez., 06:30');
  // An all-day end is exclusive: one day shows once, three days show first and last.
  assert.equal(formatWhen(new Date(2026, 11, 12), new Date(2026, 11, 13), {allDay: true, now}), 'Sa., 12. Dez.');
  assert.equal(formatWhen(new Date(2026, 11, 21), new Date(2026, 11, 24), {allDay: true, now}), 'Mo., 21. Dez. – Mi., 23. Dez.');
  assert.equal(formatDayLong(new Date(2026, 11, 4), now), 'Freitag, 4. Dezember');
});

test('the repeat list offers the usual choices for the start date', () => {
  assert.deepEqual(repeatChoices('2026-12-04').map(choice => choice.label), [
    'Wiederholt sich nicht', 'Täglich', 'Wöchentlich am Freitag', 'Monatlich am 4.', 'Monatlich am ersten Freitag',
    'Jährlich am 4. Dezember', 'Jeden Werktag (Montag bis Freitag)',
  ]);
  assert.equal(repeatChoices('2026-12-31')[4].label, 'Monatlich am letzten Donnerstag');
  assert.equal(repeatChoices('2026-12-31')[4].value, 'FREQ=MONTHLY;BYDAY=-1TH');
  // An older plain weekly rule is the same as "Wöchentlich am <Starttag>".
  assert.equal(matchRepeatChoice('FREQ=WEEKLY', '2026-12-04'), 'FREQ=WEEKLY;BYDAY=FR');
  assert.equal(matchRepeatChoice('FREQ=WEEKLY;INTERVAL=2;BYDAY=FR', '2026-12-04'), null);
  assert.equal(matchRepeatChoice('', '2026-12-04'), '');
});

test('own rules ("Benutzerdefiniert") are built and named in plain words', () => {
  const rule = buildRrule({freq: 'WEEKLY', interval: 2, days: ['WE', 'MO'], ends: 'until', until: '2026-12-31'}, '2026-12-04');
  assert.equal(rule, 'FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;UNTIL=20261231T235959');
  assert.equal(describeRrule(rule, '2026-12-04', now), 'Alle 2 Wochen am Montag und Mittwoch, bis 31. Dez.');
  assert.equal(buildRrule({freq: 'MONTHLY', monthly: 'weekday', ends: 'count', count: 6}, '2026-12-04'),
    'FREQ=MONTHLY;BYDAY=1FR;COUNT=6');
  assert.equal(describeRrule('FREQ=MONTHLY;BYDAY=1FR;COUNT=6', '2026-12-04', now), 'Monatlich am ersten Freitag, 6 Mal');
  assert.equal(describeRrule('FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR', '2026-12-04', now), 'Jeden Werktag (Montag bis Freitag)');
  assert.equal(describeRrule('FREQ=YEARLY;UNTIL=20300101', '2026-12-04', now), 'Jährlich am 4. Dezember, bis 1. Jan. 2030');
  assert.deepEqual(parseRrule('RRULE:FREQ=DAILY;INTERVAL=3;COUNT=4'),
    {freq: 'DAILY', interval: 3, byday: [], bymonthday: '', count: 4, until: ''});
});

test('own date and time fields are German with 24 hours', async () => {
  const {formatDateField, parseClock, durationLabel} = await import('../myai/web/js/calendar/utils.js');
  assert.equal(formatDateField('2026-12-04'), 'Fr., 4. Dez. 2026');
  for (const [typed, clock] of [['9', '09:00'], ['930', '09:30'], ['1430', '14:30'], ['14.30', '14:30'], ['14:30 Uhr', '14:30'],
    ['7:05', '07:05'], ['9 pm', '21:00'], ['12am', '00:00'], ['0', '00:00'], ['23:45', '23:45']]) {
    assert.equal(parseClock(typed), clock, typed);
  }
  for (const wrong of ['24:00', '9:75', 'morgen', '', '13 pm', '123456']) assert.equal(parseClock(wrong), null, wrong);
  assert.deepEqual([15, 60, 90, 135].map(durationLabel), ['15 Min.', '1 Std.', '1,5 Std.', '2 Std. 15 Min.']);
});

test('an own rule follows a new start date', async () => {
  const {moveRrule} = await import('../myai/web/js/calendar/utils.js');
  // Friday → Monday: every other week on Friday and Saturday becomes Monday and Tuesday.
  assert.equal(moveRrule('FREQ=WEEKLY;INTERVAL=2;BYDAY=FR,SA;COUNT=6', '2026-12-04', '2026-12-07'), 'FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,TU;COUNT=6');
  assert.equal(moveRrule('FREQ=MONTHLY;BYDAY=1FR', '2026-12-04', '2026-12-31'), 'FREQ=MONTHLY;BYDAY=-1TH');
  assert.equal(moveRrule('FREQ=DAILY;INTERVAL=3', '2026-12-04', '2026-12-09'), 'FREQ=DAILY;INTERVAL=3');
  assert.equal(moveRrule('FREQ=WEEKLY;BYDAY=FR', '2026-12-04', '2026-12-04'), 'FREQ=WEEKLY;BYDAY=FR');
});

test('after a series was put back, its older "Rückgängig" entries are gone, others stay', async () => {
  const {dropSeriesUndos} = await import('../myai/web/js/calendar/utils.js');
  const drag = {label: 'move'};
  const stack = [
    {label: 'a', series: 'serie-1'}, drag, {label: 'b', series: 'serie-2'}, {label: 'c', series: 'serie-1'},
    {label: 'd', series: 'abgetrennt'},
  ];
  assert.deepEqual(dropSeriesUndos(stack, 'serie-1', 'abgetrennt', undefined).map(entry => entry.label), ['move', 'b']);
  assert.deepEqual(dropSeriesUndos(stack, undefined).map(entry => entry.label), ['move', 'b']);
});

test('appointments at the same time stand side by side, others keep the full width', () => {
  const at = (start, end) => ({start, end});
  const shown = items => overlapColumns(items).map(({column, columns}) => `${column}/${columns}`);
  assert.deepEqual(shown([at(0, 60), at(60, 120)]), ['0/1', '0/1']);
  assert.deepEqual(shown([at(30, 90), at(0, 60)]), ['1/2', '0/2']);
  // A chain of overlaps is one group; a freed column is used again.
  assert.deepEqual(shown([at(0, 60), at(30, 120), at(60, 90), at(200, 260)]), ['0/2', '1/2', '0/2', '0/1']);
  assert.deepEqual(shown([at(0, 90), at(0, 90), at(0, 90)]), ['0/3', '1/3', '2/3']);
  assert.deepEqual(shown([]), []);
});
