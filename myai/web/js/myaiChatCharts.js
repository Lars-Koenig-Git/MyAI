// Only named, bounded data fields cross into the chart. All drawing options are local.
const text = value => typeof value === 'string' && value.trim().length > 0 && value.length <= 255 &&
  !/[<>\x00-\x1f\x7f\ufffe\uffff]|\b(?:https?|javascript|data)\s*:/i.test(value);
const isPlainObject = value => !!value && typeof value === 'object' && !Array.isArray(value);
const OWN_IMAGE = /^\/api\/(?:upload\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}|generated-image\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}|myai\/assistant\/images\/(?:by-id\/)?[A-Za-z0-9][A-Za-z0-9._-]{0,127})$/;
const ownImage = value => typeof value === 'string' && OWN_IMAGE.test(value) && !/[\u0000-\u001f\u007f\\]|\.\./.test(value);
const keys = new Set(['title','category','unit','operation','file','sheet','rows','points']);
export function validChart(chart) {
  return isPlainObject(chart) && Object.keys(chart).every(key => keys.has(key)) &&
    [chart.title, chart.category, chart.unit, chart.file].every(text) &&
    (chart.sheet === null || text(chart.sheet)) && ['count','sum'].includes(chart.operation) &&
    Number.isInteger(chart.rows) && chart.rows >= 1 && chart.rows <= 200000 && Array.isArray(chart.points) &&
    chart.points.length > 0 && chart.points.length <= Math.min(50, chart.rows) &&
    chart.points.every(point => isPlainObject(point) &&
      Object.keys(point).every(k => k === 'label' || k === 'value') &&
      text(point.label) && Number.isSafeInteger(point.value));
}

export function chartMarker(chart, image = '') {
  if (!validChart(chart)) return '';
  const clean = {
    title: chart.title,
    category: chart.category,
    unit: chart.unit,
    operation: chart.operation,
    file: chart.file,
    sheet: chart.sheet,
    rows: chart.rows,
    points: chart.points.map(point => ({ label: point.label, value: point.value })),
  };
  if (image) {
    if (!ownImage(image)) return '';
    clean.image = image;
  }
  const json = JSON.stringify(clean).replace(/--/g, '\\u002d\\u002d').replace(/</g, '\\u003c').replace(/>/g, '\\u003e');
  return `<!-- myai_chart ${json} -->`;
}

export function parseChartMarker(value) {
  if (typeof value !== 'string') return null;
  const match = /^\s*<!--\s*myai_chart\s+(\{[^\n]{1,65536}\})\s*-->\s*$/.exec(value);
  if (!match) return null;
  try {
    const parsed = JSON.parse(match[1]);
    if (!isPlainObject(parsed)) return null;
    if (parsed.image === undefined) return validChart(parsed) ? parsed : null;
    if (!ownImage(parsed.image)) return null;
    const { image, ...rest } = parsed;
    return validChart(rest) ? { ...rest, image } : null;
  } catch {
    return null;
  }
}

const number = new Intl.NumberFormat('de-DE');
export function chartOptions(chart, theme) {
  const values = chart.points.map(point => point.value);
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  const label = {color:theme.ink, fontFamily:theme.font, fontSize:theme.size};
  return {
    animation:false, grid:{left:'32%', right:'8%', top:8, bottom:32},
    xAxis:{type:'value', min:low === 0 ? 0 : undefined, max:high === 0 ? (low === 0 ? 1 : 0) : undefined,
      minInterval:1, splitNumber:3, axisLabel:{...label, hideOverlap:true, formatter:value => number.format(value)},
      splitLine:{lineStyle:{color:theme.line}}},
    yAxis:{type:'category', inverse:true, data:chart.points.map(point => point.label),
      axisLabel:{...label, interval:0, width:theme.labelWidth, overflow:'truncate'}, axisTick:{show:false}},
    series:[{type:'bar', silent:true, barMaxWidth:theme.size * 1.5, data:values, itemStyle:{color:theme.accent}}],
  };
}

let loading;
function library() {
  if (!loading) loading = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/static/lib/echarts.simple.min.js?v=6.1.0';
    script.onload = () => resolve(window.echarts);
    script.onerror = () => { loading = null; reject(new Error('Grafik nicht verfügbar')); };
    document.head.append(script);
  });
  return loading;
}

// Canvas does not repaint automatically when a fallback font finishes loading.
async function chartEngine(chart) {
  const labels = chart.points.map(point => point.label).join('');
  const font = getComputedStyle(document.body).fontFamily;
  const [engine] = await Promise.all([library(), document.fonts.load('1em ' + font, labels)]);
  return engine;
}

function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
}

export function mountCharts(wrap, message) {
  const charts = message?.metadata?.charts;
  if (!Array.isArray(charts)) return;
  for (const chart of charts.slice(0, 3).filter(validChart)) {
    const card = element('section');
    card.className = 'myai-chat-card myai-chart';
    const plot = element('div');
    plot.style.height = Math.max(12, 3 + chart.points.length * 2.2) + 'em';
    plot.setAttribute('aria-hidden', 'true');
    const source = element('p', [chart.file, chart.sheet, number.format(chart.rows) +
      (chart.rows === 1 ? ' Datenzeile' : ' Datenzeilen')].filter(Boolean).join(' · '));
    source.className = 'myai-chat-card-meta';
    const details = element('details');
    const table = element('table');
    const head = table.createTHead().insertRow();
    head.append(element('th', chart.category), element('th', chart.unit));
    const body = table.createTBody();
    for (const point of chart.points) body.insertRow().append(element('td', point.label), element('td', number.format(point.value)));
    details.append(element('summary', 'Zahlen anzeigen'), table);
    card.append(element('h3', chart.title), element('p', chart.unit + ' je ' + chart.category), plot, source, details);
    wrap.append(card);
    chartEngine(chart).then(engine => {
      if (!plot.isConnected) return;
      // Keep only the canvas between renders. Resizing a tab also reflows the labels.
      let lastWidth = 0;
      const observer = new ResizeObserver(() => {
        if (!plot.isConnected) { observer.disconnect(); return; }
        const width = plot.clientWidth;
        if (!width || lastWidth === width) return;
        lastWidth = width;
        const style = getComputedStyle(card);
        try {
          plot.replaceChildren(draw(engine, chart, style, width, plot.clientHeight));
        } catch {
          observer.disconnect();
          plot.hidden = true;
          details.open = true;
        }
      });
      observer.observe(plot);
    }).catch(() => { plot.hidden = true; details.open = true; });
  }
}

function draw(engine, chart, style, width, height, paper = false) {
  const token = key => style.getPropertyValue(key).trim();
  const image = engine.init(element('div'), null, {width, height, renderer:'canvas'});
  try {
    image.setOption(chartOptions(chart, {
      ink:paper ? token('--paper-ink') : style.color, font:style.fontFamily,
      size:parseFloat(style.fontSize) * (paper ? 1 : .85),
      accent:token('--myai-magenta'), line:token('--myai-line'), labelWidth:width * .28,
    }));
    const canvas = image.renderToCanvas({pixelRatio:2, backgroundColor:paper ? token('--paper') : undefined});
    canvas.removeAttribute('style');
    return canvas;
  } finally {
    image.dispose();
  }
}

// Draw from the saved points at print width, even on a narrow phone or in a hidden tab.
export async function documentCharts(charts, upload) {
  if (!Array.isArray(charts)) return '';
  const plain = text => text.replace(/([\\`*_[\]{}()#+.!|>~-])/g, '\\$1');
  let result = '';
  for (const chart of charts.slice(0, 3).filter(validChart)) {
    const canvas = draw(await chartEngine(chart), chart, getComputedStyle(document.body),
      800, Math.max(260, 64 + chart.points.length * 32), true);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw new Error('Das Bild der Grafik konnte nicht erstellt werden.');
    const {url} = await upload(blob);
    const source = [chart.file, chart.sheet, number.format(chart.rows) +
      (chart.rows === 1 ? ' Datenzeile' : ' Datenzeilen')].filter(Boolean).join(' · ');
    result += `\n\n### ${plain(chart.title)}\n\n${plain(chart.unit)} je ${plain(chart.category)}\n\n![Grafik](${url})\n\n${chartMarker(chart, url)}\n\n${plain(source)}`;
  }
  return result;
}
