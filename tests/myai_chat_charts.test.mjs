import test from 'node:test';
import assert from 'node:assert/strict';
import {chartMarker, chartOptions, documentCharts, parseChartMarker, validChart} from '../myai/web/js/myaiChatCharts.js';

const chart = {title:'Morgens kommen mehr Gäste', category:'Stunde', unit:'Gäste', operation:'sum',
  file:'Kasse.csv', sheet:null, rows:3, points:[{label:'9 Uhr', value:12}, {label:'10 Uhr', value:0}]};
const theme = {ink:'black', accent:'blue', line:'gray', font:'sans-serif', size:14};

test('bars include zero and only use computed points', () => {
  assert(validChart(chart));
  const options = chartOptions(chart, theme);
  assert.equal(options.xAxis.min, 0);
  assert.deepEqual(options.series[0].data, [12, 0]);
  assert.deepEqual(options.yAxis.data, ['9 Uhr', '10 Uhr']);
  assert.equal(options.tooltip, undefined);
  const negative = chartOptions({...chart, points:[{label:'Rückgabe',value:-1}]}, theme);
  assert.equal(negative.xAxis.max, 0);
  assert.equal(negative.xAxis.min, undefined);
});

test('rejects untrusted saved options, links, non-numeric and excessive values', () => {
  for (const change of [{tooltip:{}}, {title:'https://example.invalid'}, {rows:0}, {rows:-1}, {points:[]},
    {points:Array(51).fill(chart.points[0])}, {points:[{label:'<b>',value:1}]},
    {points:[{label:'A',value:'2'}]}, {points:[{label:'A',value:Infinity}]},
    {points:[{label:'A',value:1, extra:2}]}, {points:[['A', 1]]},
    {title:'A\uFFFE'}, {points:[{label:'B\uFFFF', value:1}]},
    {unit:'Quelle data: x'}, {category:'http: x'}]) {
    assert.equal(validChart({...chart,...change}),false);
  }
  assert.equal(validChart([]), false);
  assert.equal(validChart(null), false);
});

test('client and server agree on words that only contain a scheme name', () => {
  assert(validChart({...chart, category:'Rohdata: A', unit:'Metadata'}));
});

test('chartMarker and parseChartMarker round-trip safely and reject invalid markers', () => {
  const withDashes = {...chart, title:'Umsatz -- Q1', points:[{label:'A --- B', value:5}]};
  const marker = chartMarker(withDashes);
  assert.ok(marker.startsWith('<!-- myai_chart ') && marker.endsWith(' -->'));
  assert.ok(!marker.slice(4, -3).includes('--'), 'dashes inside comment are escaped');
  assert.deepEqual(parseChartMarker(marker), withDashes);
  assert.deepEqual(parseChartMarker(`  \n ${marker} \t `), withDashes);

  const bound = chartMarker(chart, '/api/upload/chart_1.png');
  assert.deepEqual(parseChartMarker(bound), {...chart, image:'/api/upload/chart_1.png'});
  assert.equal(chartMarker(chart, 'https://evil.test/a.png'), '');
  assert.equal(parseChartMarker(`<!-- myai_chart ${JSON.stringify({...chart, image:'https://evil.test/a.png'})} -->`), null);
  assert.equal(validChart({...chart, image:'/api/upload/chart_1.png'}), false);

  const longValid = {...chart, rows:50, points:Array.from({length:50}, (_, i) => ({label:`--${i}--`.padEnd(100, '-'), value:i}))};
  assert.deepEqual(parseChartMarker(chartMarker(longValid)), longValid);

  assert.equal(chartMarker({...chart, extra:true}), '');
  assert.equal(chartMarker({...chart, points:[{label:'A', value:1, extra:2}]}), '');

  const escapedTags = `<!-- myai_chart ${JSON.stringify({...chart, title:'A < B > C'}).replace(/</g, '\\u003c').replace(/>/g, '\\u003e')} -->`;
  assert.equal(parseChartMarker(escapedTags), null, 'decoded < and > are still rejected by validChart');

  const extraKey = `<!-- myai_chart ${JSON.stringify({...chart, extra:1})} -->`;
  const extraPointKey = `<!-- myai_chart ${JSON.stringify({...chart, points:[{label:'A', value:1, extra:2}]})} -->`;
  const oversized = `<!-- myai_chart ${JSON.stringify({...chart, title:'A'.repeat(66000)})} -->`;
  for (const bad of [
    null, 123, '', '<!-- other -->', '<!-- myai_chart [] -->', '<!-- myai_chart {bad} -->',
    `<!-- myai_chart ${JSON.stringify({...chart, rows:0})} -->`,
    `<!-- myai_chart ${JSON.stringify({...chart, operation:'avg'})} -->`,
    `<!-- myai_chart ${JSON.stringify({...chart, points:[{label:'A', value:1.5}]})} -->`,
    `<!-- myai_chart ${JSON.stringify(chart).replace(',', ',\n')} -->`,
    extraKey, extraPointKey, oversized,
  ]) {
    assert.equal(parseChartMarker(bad), null);
  }
});

test('documentCharts emits image and myai_chart marker separated by blank lines', async () => {
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevStyle = Object.getOwnPropertyDescriptor(globalThis, 'getComputedStyle');
  const canvas = {
    removeAttribute() {},
    toBlob(cb) { cb(new Blob(['png'], {type:'image/png'})); },
  };
  const fakeWindow = {
    echarts: {
      init() {
        return {
          setOption() {},
          renderToCanvas() { return canvas; },
          dispose() {},
        };
      },
    },
  };
  const fakeDoc = {
    body: {},
    fonts: { load: async () => [] },
    head: { append(node) { queueMicrotask(() => node.onload?.()); } },
    createElement(tag) { return { tag }; },
  };
  Object.defineProperty(globalThis, 'document', {value:fakeDoc, configurable:true});
  Object.defineProperty(globalThis, 'window', {value:fakeWindow, configurable:true});
  Object.defineProperty(globalThis, 'getComputedStyle', {
    value: () => ({fontFamily:'sans-serif', fontSize:'16px', color:'#000', getPropertyValue: () => '#34A8C9'}),
    configurable: true,
  });
  try {
    const uploads = [];
    const md = await documentCharts([chart], async blob => {
      uploads.push(blob);
      return {url:'/api/upload/chart_1.png'};
    });
    assert.equal(uploads.length, 1);
    const blocks = md.trim().split('\n\n');
    assert.equal(blocks[0], '### Morgens kommen mehr Gäste');
    assert.equal(blocks[1], 'Gäste je Stunde');
    assert.equal(blocks[2], '![Grafik](/api/upload/chart_1.png)');
    assert.deepEqual(parseChartMarker(blocks[3]), {...chart, image:'/api/upload/chart_1.png'});
    assert.equal(blocks[4], 'Kasse\\.csv · 3 Datenzeilen');
  } finally {
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc); else delete globalThis.document;
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin); else delete globalThis.window;
    if (prevStyle) Object.defineProperty(globalThis, 'getComputedStyle', prevStyle); else delete globalThis.getComputedStyle;
  }
});
