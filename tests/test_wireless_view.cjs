const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

function fakeNode(tag) {
  return {
    tag, hidden: true, children: [], style: {}, addEventListener() {},
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; }
  };
}

function fixture() {
  const elements = new Map();
  const mounted = [];
  const document = {
    createElement: fakeNode,
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, fakeNode(id));
      return elements.get(id);
    }
  };
  const state = {
    settings: {output_directory: 'C:/monitor'},
    monitor: {run_id: 'one', analysis: 'working'},
    chart_version: null
  };
  let chartResponse;
  let tick;
  const window = {WirelessCharts: {mount(node, data) { mounted.push(data); }}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,
    '../sim2030/presentation/static/wireless-view.js'), 'utf8'), {
    window, document, setInterval(cb) { tick = cb; },
    fetch: async url => ({ok: true, json: async () =>
      url === '/api/wireless/charts' ? chartResponse : {...state}})
  });
  window.WirelessView.bind();
  function setCharts(version, charts) {
    state.chart_version = version;
    chartResponse = {...state, charts};
  }
  return {view: window.WirelessView, mounted, elements, setCharts,
    tick: () => tick(), state};
}

test('the previous three-chart set remains visible until the next set is ready', async () => {
  const ui = fixture();
  const charts = {spectrum: {kind: 'spectrum'}, search: {kind: 'search'},
    correlation: {kind: 'correlation'}};
  ui.view.scene(true);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.mounted.length, 0);
  ui.setCharts('segment_1', charts);
  await ui.tick();
  const panel = ui.elements.get('wireless-tasks');
  const first = panel.children[0];
  assert.equal(first.children.length, 3);
  assert.equal(ui.mounted.length, 3);
  await ui.tick();
  assert.equal(panel.children[0], first);
  ui.setCharts('segment_11', charts);
  await ui.tick();
  assert.notEqual(panel.children[0], first);
  assert.equal(panel.children[0].children.length, 3);
  assert.equal(ui.mounted.length, 6);
});

test('short first volume displays a spectrum and two insufficient-sample labels', async () => {
  const ui = fixture();
  ui.setCharts('segment_1', {spectrum: {kind:'spectrum'}, search: [], correlation: []});
  ui.view.scene(true);
  await new Promise(resolve => setImmediate(resolve));
  const cards = ui.elements.get('wireless-tasks').children[0].children;
  assert.equal(ui.mounted.length, 1);
  assert.equal(cards[1].children[1].textContent, '采样不足');
  assert.equal(cards[2].children[1].textContent, '采样不足');
  assert.equal(ui.elements.get('wireless-directory').value, 'C:/monitor');
  ui.view.scene(false);
  assert.equal(ui.elements.get('wireless-recover').hidden, true);
  assert.deepEqual(ui.elements.get('wireless-tasks').children, []);
});

test('capture progress updates without a chart set or MATLAB connection', async () => {
  const ui = fixture();
  ui.state.monitor = {run_id:'one', phase:'running', bytes:1048576, volumes:2,
    analysis:'waiting_connection'};
  ui.view.scene(true);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(ui.elements.get('wireless-monitor-status').textContent, /正在采集.*1\.0 MiB.*2 个分卷/);
  assert.equal(ui.elements.get('wireless-analysis-status').textContent, '等待后台分析连接');
  assert.equal(ui.mounted.length, 0);
  ui.state.monitor = {...ui.state.monitor, phase:'paused', bytes:2097152, volumes:4};
  await ui.tick();
  assert.match(ui.elements.get('wireless-monitor-status').textContent, /采集已暂停.*2\.0 MiB.*4 个分卷/);
});
