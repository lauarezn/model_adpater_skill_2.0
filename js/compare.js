// ============ 产品对比（大模型对比 / 服务器硬件产品对比）============
// 大模型对比严格参考 DataLearner benchmark-compare 布局：
//   左侧「选择模型」卡片 + 右侧「选择评测基准」卡片 + 底部「生成对比」按钮。
// 生成对比时抓取各评测基准的榜单，构建「模型 × 基准」得分对比矩阵（仅展示所选模型）。

let compareAllModels = [];   // 全部全球大模型
let compareAllBench = [];    // 全部评测基准

// 已选择项（Set 存储，分别用 model_code 与基准 urlCode 作为 key）
let selectedCompareModels = new Set();
let selectedCompareBench = new Set();
let selectedModelInfo = {};  // model_code -> { name, org }
let selectedBenchInfo = {};  // urlCode -> { name }

// ---------- 通用工具 ----------
function escCompare(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
  });
}
// 对比表高亮：同一行各产品取值不同（含“有值 vs 缺失”）时标记。
// 数值先归一化，避免 547 与 547.0 被当成差异。
function cmpCellKey(v) {
  const text = String(v === null || v === undefined ? '' : v).replace(/\s+/g, '').toLowerCase();
  if (!text) return '';
  const m = text.match(/^[-+]?\d+(?:\.\d+)?/);
  if (m) return 'n:' + parseFloat(m[0]) + ':' + text.slice(m[0].length);
  return 't:' + text;
}

function cmpRowHasDiff(values) {
  const seen = {};
  let distinct = 0;
  let hasValue = false;
  values.forEach(function (v) {
    const key = cmpCellKey(v);
    if (key) hasValue = true;
    if (!(key in seen)) { seen[key] = 1; distinct++; }
  });
  return hasValue && distinct > 1;
}

function fmtScore(v) {
  if (v === null || v === undefined || v === '') return '-';
  const n = Number(v);
  if (!isNaN(n)) return n;
  return escCompare(v);
}

// ============ 大模型对比：初始化 ============
async function initCompareModels() {
  try {
    // 加载评测基准（供评测选择框）
    const bResp = await fetch('/admin/api/benchmarks?page=1&page_size=2000');
    if (bResp.ok) {
      const bData = await bResp.json();
      compareAllBench = bData.benchmarks || [];
    }
  } catch (e) { console.warn('评测基准加载失败:', e); }
  try {
    // 加载全球大模型（供模型选择框）
    const mResp = await fetch('/admin/api/global-models?page=1&page_size=1000');
    if (mResp.ok) {
      const mData = await mResp.json();
      compareAllModels = mData.models || [];
    }
  } catch (e) { console.warn('模型数据加载失败:', e); }

  renderCompareModelList();
  renderCompareBenchList();
  updateModelSelectionUI();
  updateBenchSelectionUI();
  updateGenerateHint();
}

// ============ 模型选择框 ============
function currentCompareModelSearch() {
  const el = document.getElementById('dlModelSearch');
  return el ? (el.value || '').trim().toLowerCase() : '';
}
function filterCompareModels() { renderCompareModelList(); }

function renderCompareModelList() {
  const listEl = document.getElementById('dlModelList');
  if (!listEl) return;
  const q = currentCompareModelSearch();
  let items = compareAllModels;
  if (q) {
    items = items.filter(m =>
      (m.model_abbr_name || '').toLowerCase().includes(q) ||
      (m.orgName || '').toLowerCase().includes(q) ||
      (m.model_code || '').toLowerCase().includes(q)
    );
  }
  // 最多显示 60 条，避免列表过长
  const shown = items.slice(0, 60);
  if (shown.length === 0) {
    listEl.innerHTML = '<li class="dl-list-empty">无匹配模型</li>';
    return;
  }
  listEl.innerHTML = shown.map(m => {
    const code = m.model_code;
    const on = selectedCompareModels.has(code);
    return '<li class="dl-list-item' + (on ? ' dl-list-item--selected' : '') + '" data-code="' + escCompare(code) + '" onclick="toggleCompareModel(\'' + escCompare(code) + '\')">' +
      '<span class="dl-item-main"><span class="dl-item-name">' + escCompare(m.model_abbr_name) + '</span>' +
      '<span class="dl-item-sub">By ' + escCompare(m.orgName || '未知机构') + '</span></span>' +
      (on ? '<span class="dl-item-check">✓</span>' : '') +
    '</li>';
  }).join('');
}

function toggleCompareModel(code) {
  if (selectedCompareModels.has(code)) {
    selectedCompareModels.delete(code);
  } else {
    if (selectedCompareModels.size >= 10) {
      alert('最多选择 10 个模型');
      return;
    }
    selectedCompareModels.add(code);
    const m = compareAllModels.find(x => x.model_code === code);
    if (m) selectedModelInfo[code] = { name: m.model_abbr_name, org: m.orgName };
  }
  renderCompareModelList();
  updateModelSelectionUI();
}

function removeCompareModel(code) {
  selectedCompareModels.delete(code);
  renderCompareModelList();
  updateModelSelectionUI();
}

function updateModelSelectionUI() {
  const countEl = document.getElementById('dlModelCount');
  if (countEl) countEl.textContent = selectedCompareModels.size;
  const wrap = document.getElementById('dlSelectedModels');
  if (!wrap) return;
  if (selectedCompareModels.size === 0) {
    wrap.innerHTML = '<span class="dl-selected-empty">暂未选择模型</span>';
  } else {
    wrap.innerHTML = Array.from(selectedCompareModels).map(code => {
      const info = selectedModelInfo[code] || { name: code, org: '' };
      return '<span class="dl-chip">' + escCompare(info.name) +
        '<button class="dl-chip-x" onclick="removeCompareModel(\'' + escCompare(code) + '\')">&times;</button></span>';
    }).join('');
  }
  updateGenerateHint();
}

// ============ 评测基准选择框 ============
function currentCompareBenchSearch() {
  const el = document.getElementById('dlBenchSearch');
  return el ? (el.value || '').trim().toLowerCase() : '';
}
function filterCompareBench() { renderCompareBenchList(); }

function renderCompareBenchList() {
  const listEl = document.getElementById('dlBenchList');
  if (!listEl) return;
  const q = currentCompareBenchSearch();
  let items = compareAllBench;
  if (q) {
    items = items.filter(b =>
      (b.shortName || '').toLowerCase().includes(q) ||
      (b.fullName || '').toLowerCase().includes(q) ||
      (b.category || '').toLowerCase().includes(q)
    );
  }
  const shown = items.slice(0, 60);
  if (shown.length === 0) {
    listEl.innerHTML = '<li class="dl-list-empty">无匹配评测基准</li>';
    return;
  }
  listEl.innerHTML = shown.map(b => {
    const code = b.urlCode || b.benchmarkCode;
    const on = selectedCompareBench.has(code);
    return '<li class="dl-list-item' + (on ? ' dl-list-item--selected' : '') + '" data-code="' + escCompare(code) + '" onclick="toggleCompareBench(\'' + escCompare(code) + '\')">' +
      '<span class="dl-item-main"><span class="dl-item-name">' + escCompare(b.shortName) + '</span>' +
      '<span class="dl-item-sub">' + escCompare(b.category || '') + '</span></span>' +
      (on ? '<span class="dl-item-check">✓</span>' : '') +
    '</li>';
  }).join('');
}

function toggleCompareBench(code) {
  if (selectedCompareBench.has(code)) {
    selectedCompareBench.delete(code);
  } else {
    if (selectedCompareBench.size >= 8) {
      alert('最多选择 8 个评测基准');
      return;
    }
    selectedCompareBench.add(code);
    const b = compareAllBench.find(x => (x.urlCode || x.benchmarkCode) === code);
    if (b) selectedBenchInfo[code] = { name: b.shortName };
  }
  renderCompareBenchList();
  updateBenchSelectionUI();
}

function removeCompareBench(code) {
  selectedCompareBench.delete(code);
  renderCompareBenchList();
  updateBenchSelectionUI();
}

function updateBenchSelectionUI() {
  const countEl = document.getElementById('dlBenchCount');
  if (countEl) countEl.textContent = selectedCompareBench.size;
  const wrap = document.getElementById('dlSelectedBench');
  if (!wrap) return;
  if (selectedCompareBench.size === 0) {
    wrap.innerHTML = '<span class="dl-selected-empty">暂未选择评测基准</span>';
  } else {
    wrap.innerHTML = Array.from(selectedCompareBench).map(code => {
      const info = selectedBenchInfo[code] || { name: code };
      return '<span class="dl-chip dl-chip--bench">' + escCompare(info.name) +
        '<button class="dl-chip-x" onclick="removeCompareBench(\'' + escCompare(code) + '\')">&times;</button></span>';
    }).join('');
  }
}

// 生成按钮提示：至少选 2 个模型
function updateGenerateHint() {
  const btn = document.getElementById('dlGenerateBtn');
  const hint = document.getElementById('dlGenerateHint');
  if (!btn || !hint) return;
  if (selectedCompareModels.size >= 2) {
    btn.disabled = false;
    hint.style.display = 'none';
  } else {
    btn.disabled = true;
    hint.style.display = '';
  }
}

// ============ 生成对比：跳转到独立对比结果页 ============
function runModelCompare() {
  const modelCodes = Array.from(selectedCompareModels);
  if (modelCodes.length < 2) {
    const resultEl = document.getElementById('compareModelsResult');
    if (resultEl) resultEl.innerHTML = '<div class="empty-state"><div class="icon">⚠️</div><p>请至少选择 2 个模型</p></div>';
    return;
  }

  const benchCodes = Array.from(selectedCompareBench);
  // 用模型数字 ID 构建 modelInputString（与 DataLearner 对比页参数一致）
  const ids = modelCodes.map(c => {
    const m = compareAllModels.find(x => x.model_code === c);
    return (m && m.model_id != null) ? m.model_id : c;
  });
  const params = new URLSearchParams();
  params.set('modelInputString', ids.join(','));
  params.set('excludeParallel', 'true');
  if (benchCodes.length > 0) params.set('benchmark', benchCodes.join(','));
  window.location.href = 'model_compare.html?' + params.toString();
}

function renderModelCompareMatrix(matrix, benchCodes, benchMeta, selectedNames) {
  const resultEl = document.getElementById('compareModelsResult');
  const models = selectedNames.filter(n => matrix[n]);

  if (models.length === 0) {
    resultEl.innerHTML = '<div class="empty-state"><div class="icon">📭</div><p>所选基准暂未获取到模型榜单数据</p></div>';
    return;
  }

  const thead = '<th class="cmp-model-col">模型 / 机构</th>' +
    benchCodes.map(code => '<th class="cmp-score-col" title="' + escCompare((benchMeta[code] && benchMeta[code].shortName) || code) + '">' +
      escCompare((benchMeta[code] && benchMeta[code].shortName) || code) + '</th>').join('');

  const rows = models.map(name => {
    const m = matrix[name];
    const cells = benchCodes.map(code => {
      const v = m.scores[code];
      const cls = (v === null || v === undefined || v === '') ? 'cmp-na' : 'cmp-score';
      return '<td class="' + cls + '">' + fmtScore(v) + '</td>';
    }).join('');
    return '<tr>' +
      '<td class="cmp-model-name">' + escCompare(m.name) +
        (m.org ? '<div class="cmp-model-org">' + escCompare(m.org) + '</div>' : '') +
      '</td>' + cells + '</tr>';
  }).join('');

  const countSummary = models.length + ' 个模型 × ' + benchCodes.length + ' 个基准';
  resultEl.innerHTML =
    '<div class="compare-result-wrap">' +
      '<div class="compare-result-head">' +
        '<h3>🏆 模型评测得分对比</h3>' +
        '<span class="compare-result-count">' + countSummary + '</span>' +
      '</div>' +
      '<div class="bd-table-wrap"><table class="bd-table compare-matrix">' +
        '<thead><tr>' + thead + '</tr></thead>' +
        '<tbody>' + rows + '</tbody>' +
      '</table></div>' +
      '<div class="compare-footnote">数据来源：DataLearner 大模型评测基准榜单（"-" 表示该模型未参与该基准评测）</div>' +
    '</div>';
}

// ============ 服务器硬件产品对比 ============
let compareAscendHw = [];      // 昇腾设备（左框）
let compareNonAscendHw = [];   // 非昇腾设备，如 NV（右框）
let selectedHwIds = new Set(); // 合并的选中集合（id 全局唯一）

async function initCompareHardware() {
  try {
    const resp = await fetch('/admin/api/homepage/hardware');
    if (resp.ok) {
      const data = await resp.json();
      compareAscendHw = data.hardware || [];
    }
  } catch (e) {
    console.warn('昇腾硬件数据加载失败:', e);
  }
  try {
    const resp = await fetch('/admin/api/homepage/nv-hardware');
    if (resp.ok) {
      const data = await resp.json();
      compareNonAscendHw = data.hardware || [];
    }
  } catch (e) {
    console.warn('非昇腾硬件数据加载失败:', e);
  }
  // 从对比结果页返回时，URL 携带 ids 参数，自动预选这些硬件
  try {
    const idsParam = new URLSearchParams(window.location.search).get('ids');
    if (idsParam) {
      idsParam.split(',').forEach(id => {
        id = (id || '').trim();
        if (id && (compareAscendHw.some(x => x.id === id) || compareNonAscendHw.some(x => x.id === id))) {
          if (selectedHwIds.size < 6) selectedHwIds.add(id);
        }
      });
    }
  } catch (e) { /* 忽略 URL 解析异常 */ }
  renderHwAscendList();
  renderHwNonAscendList();
  updateHwSelectionUI();
}

// 查找硬件（昇腾 + 非昇腾）
function findHardwareById(id) {
  return compareAscendHw.find(x => x.id === id) || compareNonAscendHw.find(x => x.id === id);
}

// ===== 左框：昇腾设备 =====
function currentHwAscendSearch() {
  const el = document.getElementById('dlHwAscendSearch');
  return el ? (el.value || '').trim().toLowerCase() : '';
}
function filterCompareHwAscend() { renderHwAscendList(); }

function renderHwAscendList() {
  const listEl = document.getElementById('dlHwAscendList');
  if (!listEl) return;
  const q = currentHwAscendSearch();
  let items = compareAscendHw;
  if (q) {
    items = items.filter(h =>
      (h.name || '').toLowerCase().includes(q) ||
      (h.type || '').toLowerCase().includes(q) ||
      (h.chip || '').toLowerCase().includes(q) ||
      (h.scenario || '').toLowerCase().includes(q)
    );
  }
  if (items.length === 0) {
    listEl.innerHTML = '<li class="dl-list-empty">无匹配昇腾设备</li>';
    return;
  }
  listEl.innerHTML = items.map(h => {
    const on = selectedHwIds.has(h.id);
    const sub = [h.type, h.chip].filter(Boolean).join(' · ');
    return '<li class="dl-list-item' + (on ? ' dl-list-item--selected' : '') + '" data-id="' + escCompare(h.id) + '" onclick="toggleHardware(\'' + escCompare(h.id) + '\')">' +
      '<span class="dl-item-main"><span class="dl-item-name">' + escCompare(h.name) + '</span>' +
      (sub ? '<span class="dl-item-sub">' + escCompare(sub) + '</span>' : '') + '</span>' +
      (on ? '<span class="dl-item-check">✓</span>' : '') +
    '</li>';
  }).join('');
}

// ===== 右框：非昇腾设备 =====
function currentHwNonAscendSearch() {
  const el = document.getElementById('dlHwNonAscendSearch');
  return el ? (el.value || '').trim().toLowerCase() : '';
}
function filterCompareHwNonAscend() { renderHwNonAscendList(); }

function renderHwNonAscendList() {
  const listEl = document.getElementById('dlHwNonAscendList');
  if (!listEl) return;
  const q = currentHwNonAscendSearch();
  let items = compareNonAscendHw;
  if (q) {
    items = items.filter(h =>
      (h.name || '').toLowerCase().includes(q) ||
      (h.type || '').toLowerCase().includes(q) ||
      (h.chip || '').toLowerCase().includes(q) ||
      (h.scenario || '').toLowerCase().includes(q)
    );
  }
  if (items.length === 0) {
    listEl.innerHTML = '<li class="dl-list-empty">无匹配非昇腾设备</li>';
    return;
  }
  listEl.innerHTML = items.map(h => {
    const on = selectedHwIds.has(h.id);
    const sub = [h.type, h.chip].filter(Boolean).join(' · ');
    return '<li class="dl-list-item' + (on ? ' dl-list-item--selected' : '') + '" data-id="' + escCompare(h.id) + '" onclick="toggleHardware(\'' + escCompare(h.id) + '\')">' +
      '<span class="dl-item-main"><span class="dl-item-name">' + escCompare(h.name) + '</span>' +
      (sub ? '<span class="dl-item-sub">' + escCompare(sub) + '</span>' : '') + '</span>' +
      (on ? '<span class="dl-item-check">✓</span>' : '') +
    '</li>';
  }).join('');
}

function toggleHardware(id) {
  if (selectedHwIds.has(id)) {
    selectedHwIds.delete(id);
  } else {
    if (selectedHwIds.size >= 6) { alert('最多选择 6 个硬件产品'); return; }
    selectedHwIds.add(id);
  }
  renderHwAscendList();
  renderHwNonAscendList();
  updateHwSelectionUI();
}

function removeHardware(id) {
  selectedHwIds.delete(id);
  renderHwAscendList();
  renderHwNonAscendList();
  updateHwSelectionUI();
}

function updateHwSelectionUI() {
  const ascendCountEl = document.getElementById('dlHwAscendCount');
  if (ascendCountEl) {
    ascendCountEl.textContent = Array.from(selectedHwIds).filter(id => compareAscendHw.some(x => x.id === id)).length;
  }
  const nonAscendCountEl = document.getElementById('dlHwNonAscendCount');
  if (nonAscendCountEl) {
    nonAscendCountEl.textContent = Array.from(selectedHwIds).filter(id => compareNonAscendHw.some(x => x.id === id)).length;
  }
  renderSelectedChips('dlSelectedHwAscend', compareAscendHw);
  renderSelectedChips('dlSelectedHwNonAscend', compareNonAscendHw);
  updateHwGenerateHint();
}

function renderSelectedChips(wrapId, pool) {
  const wrap = document.getElementById(wrapId);
  if (!wrap) return;
  const selectedInPool = Array.from(selectedHwIds).filter(id => pool.some(x => x.id === id));
  if (selectedInPool.length === 0) {
    const emptyText = (wrapId === 'dlSelectedHwAscend') ? '暂未选择昇腾设备' : '暂未选择非昇腾设备';
    wrap.innerHTML = '<span class="dl-selected-empty">' + emptyText + '</span>';
  } else {
    wrap.innerHTML = selectedInPool.map(id => {
      const h = pool.find(x => x.id === id);
      const name = h ? h.name : id;
      return '<span class="dl-chip dl-chip--hw">' + escCompare(name) +
        '<button class="dl-chip-x" onclick="removeHardware(\'' + escCompare(id) + '\')">×</button></span>';
    }).join('');
  }
}

function updateHwGenerateHint() {
  const btn = document.getElementById('dlHwGenerateBtn');
  const hint = document.getElementById('dlHwGenerateHint');
  if (!btn || !hint) return;
  if (selectedHwIds.size >= 2) { btn.disabled = false; hint.style.display = 'none'; }
  else { btn.disabled = true; hint.style.display = ''; }
}

function runHardwareCompare() {
  const resultEl = document.getElementById('compareHardwareResult');
  const loading = document.getElementById('compareHardwareLoading');
  const ids = Array.from(selectedHwIds);
  if (ids.length < 2) {
    if (resultEl) resultEl.innerHTML = '<div class="empty-state"><div class="icon">⚠️</div><p>请至少选择 2 个硬件产品</p></div>';
    return;
  }
  if (ids.length > 6) {
    if (resultEl) resultEl.innerHTML = '<div class="empty-state"><div class="icon">⚠️</div><p>最多选择 6 个硬件产品</p></div>';
    return;
  }
  // 跳转到独立的硬件对比结果页（与大模型对比一致），携带选中硬件 id
  const params = new URLSearchParams();
  params.set('ids', ids.join(','));
  window.location.href = 'hardware_compare.html?' + params.toString();
}

function renderHardwareCompare(selected) {
  const resultEl = document.getElementById('compareHardwareResult');
  if (selected.length === 0) {
    resultEl.innerHTML = '<div class="empty-state"><div class="icon">📭</div><p>未找到所选硬件产品</p></div>';
    return;
  }

  const hwTypeCls = t => (t === '中心训练硬件' ? 'type-train' : 'type-infer');

  // ===== 0. 总结性结论 =====
  function parseFlops(s) {
    if (!s) return null;
    const m = String(s).match(/([\d.]+)\s*(P|T)?\s*FLOPS/i);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const unit = (m[2] || '').toUpperCase();
    if (unit === 'P') n = n * 1000; // 统一换算为 TFLOPS 以便比较
    return n;
  }
  function hardwareConclusionHtml(list) {
    const esc = escCompare;
    const isAscend = h => /atlas/i.test(h.id || '') || /昇腾|Atlas/i.test(h.chip || '') || (h.tags || []).some(t => /昇腾|Atlas/i.test(t));
    const isNvidia = h => /nvidia/i.test(h.id || '') || /nvidia/i.test(h.chip || '') || (h.tags || []).some(t => /nvidia/i.test(t));
    const ascendList = list.filter(isAscend);
    const nvidiaList = list.filter(isNvidia);
    const otherList = list.filter(h => !isAscend(h) && !isNvidia(h));

    // 内存容量解析（GB）
    function parseMemGB(s) {
      if (!s) return null;
      const m = String(s).match(/([\d.]+)\s*(T|G)?B/i);
      if (!m) return null;
      let n = parseFloat(m[1]);
      const unit = (m[2] || 'G').toUpperCase();
      if (unit === 'T') n = n * 1024;
      return n;
    }
    const typeCnt = {};
    list.forEach(h => {
      const t = h.type || '未分类';
      typeCnt[t] = (typeCnt[t] || 0) + 1;
    });
    const typeText = Object.keys(typeCnt).map(t => typeCnt[t] + ' 款「' + t + '」').join('、');

    // 生态总览
    const eco = [];
    if (ascendList.length) eco.push('昇腾（Ascend）生态 ' + ascendList.length + ' 款');
    if (nvidiaList.length) eco.push('NVIDIA 生态 ' + nvidiaList.length + ' 款');
    if (otherList.length) eco.push('其他 ' + otherList.length + ' 款');
    const ecoText = eco.length ? '本次对比覆盖 ' + eco.join('、') + '。' : '';

    // 算力梯队（FP16）
    const perfList = list.map(h => ({ h, v: parseFlops(h.fp16Perf) }))
      .filter(x => x.v != null).sort((a, b) => b.v - a.v);
    let perfText = '';
    if (perfList.length >= 2) {
      const top = perfList[0], bottom = perfList[perfList.length - 1];
      perfText = '从 FP16 算力看，' + top.h.name + ' 是本次对比的性能标杆（约 ' + top.v + ' TFLOPS）';
      if (bottom.h.name !== top.h.name) {
        const ratio = bottom.v > 0 ? (top.v / bottom.v).toFixed(1) : null;
        perfText += '，而 ' + bottom.h.name + ' 相对最轻量（约 ' + bottom.v + ' TFLOPS）' + (ratio ? '，两者相差约 ' + ratio + ' 倍' : '');
      }
      perfText += '。若面向超大模型训练/高并发推理，可优先锁定算力靠前的型号；若以低成本、边缘或轻负载为目标，则算力适中者性价比更高。';
    } else if (perfList.length === 1) {
      perfText = '本次对比中 ' + perfList[0].h.name + ' 提供约 ' + perfList[0].v + ' TFLOPS 的 FP16 算力，是当前唯一可量化算力标的。';
    }

    // 内存/显存分析
    const memList = list.map(h => ({ h, v: parseMemGB(h.memory) })).filter(x => x.v != null).sort((a, b) => b.v - a.v);
    let memText = '';
    if (memList.length) {
      const big = memList[0];
      memText = '内存/显存方面，' + big.h.name + ' 容量最充裕（' + esc(big.h.memory) + '）';
      if (memList.length >= 2 && memList[1].h.name !== big.h.name) {
        memText += '，其次为 ' + memList[1].h.name + '（' + esc(memList[1].h.memory) + '）';
      }
      memText += '。显存/片上内存容量直接决定可装载的模型参数量与批量大小，是推理吞吐和长上下文能力的关键约束。';
    }

    // 互联分析
    const interList = list.filter(h => h.interconnect);
    let interText = '';
    if (interList.length) {
      interText = '互联层面，' + interList.map(h => esc(h.name) + ' 采用 ' + esc(h.interconnect)).join('；') + '。互联带宽决定了多卡/多节点协同训练与推理的扩展效率，是集群场景的核心指标。';
    }

    // 类型分组建议（以产品定位 type 为准，避免按 scenario 关键字造成推理/训练重复归类）
    const trainHw = list.filter(h => /训练/.test(h.type || ''));
    const inferHw = list.filter(h => /推理/.test(h.type || ''));
    const cardHw = list.filter(h => /卡/.test(h.type || ''));
    const sugg = [];
    if (trainHw.length) {
      sugg.push('面向「训练」负载，建议优先评估 ' + trainHw.map(h => esc(h.name)).join('、') + '，重点看算力规模与互联带宽是否匹配模型参数量与并行策略');
    }
    if (inferHw.length) {
      sugg.push('面向「推理」场景，建议关注 ' + inferHw.map(h => esc(h.name)).join('、') + ' 的显存容量、单卡吞吐与能效，兼顾并发与成本');
    }
    if (cardHw.length) {
      sugg.push('作为「加速卡」形态，' + cardHw.map(h => esc(h.name)).join('、') + ' 更适合存量服务器 PCIe 扩展与灵活横向扩容，需核对主机 PCIe 通道与散热余量');
    }
    const suggText = sugg.length ? sugg.join('；') : '';

    // 差异化亮点
    const featText = list.map(h => {
      const feat = (h.features && h.features.length ? h.features : h.tags || []).slice(0, 3).join('、');
      return feat ? esc(h.name) + ' 主打 ' + esc(feat) : esc(h.name);
    }).join('；');

    return '<div class="hw-compare-block">' +
      '<div class="hw-block-head"><h3>💡 对比总结</h3><span class="compare-result-count">售前顾问视角</span></div>' +
      '<div class="hw-conclusion-body">' +
        '<p>本次对比共涉及 ' + list.length + ' 款AI硬件产品（' + typeText + '）。' + ecoText + '</p>' +
        (perfText ? '<p>' + perfText + '</p>' : '') +
        (memText ? '<p>' + memText + '</p>' : '') +
        (interText ? '<p>' + interText + '</p>' : '') +
        (suggText ? '<p>选型导向上，' + suggText + '。</p>' : '') +
        (featText ? '<p>产品差异化方面，' + featText + '。</p>' : '') +
        '<p class="hw-conclusion-tip">温馨提示：以上为基于已收录规格的售前分析，实际选型请结合具体业务负载、机房功耗散热、采购预算与厂商官方最新公告综合评估。</p>' +
      '</div>' +
    '</div>';
  }
  const conclusionHtml = hardwareConclusionHtml(selected);

  // ===== 1. 产品概览卡片 =====
  const overviewCards = selected.map(h => {
    const params = [];
    if (h.chip) params.push(['芯片', h.chip]);
    if (h.chipCount) params.push(['芯片数量', h.chipCount]);
    if (h.fp16Perf) params.push(['FP16 算力', h.fp16Perf]);
    if (h.memory) params.push(['内存', h.memory]);
    const paramHtml = params.map(([k, v]) =>
      '<div class="hwc-item"><div class="hwc-label">' + k + '</div><div class="hwc-value">' + escCompare(v) + '</div></div>'
    ).join('');
    const tags = (h.features && h.features.length ? h.features : h.tags || []).slice(0, 5);
    const tagHtml = tags.length ? '<div class="hwc-tags">' + tags.map(t => '<span class="hwc-tag">' + escCompare(t) + '</span>').join('') + '</div>' : '';
    return '<div class="hw-overview-card">' +
      '<div class="hwc-head">' +
        '<span class="hwc-type hw-badge" data-type="' + escCompare(h.type || '') + '">' + escCompare(h.type || '—') + '</span>' +
      '</div>' +
      '<h4 class="hwc-name">' + escCompare(h.name) + '</h4>' +
      (h.formFactor ? '<div class="hwc-form">' + escCompare(h.formFactor) + '</div>' : '') +
      '<div class="hwc-grid">' + paramHtml + '</div>' +
      tagHtml +
    '</div>';
  }).join('');

  // ===== 2. 核心规格对比表 =====
  const coreSpecs = [
    ['形态', h => h.formFactor],
    ['芯片', h => h.chip],
    ['芯片数量', h => h.chipCount],
    ['FP16 算力', h => h.fp16Perf],
    ['FP32 算力', h => h.fp32Perf],
    ['内存', h => h.memory],
    ['互联', h => h.interconnect],
    ['适用场景', h => h.scenario],
  ];
  const coreRows = coreSpecs.map(([label, getter]) => {
    const values = selected.map(h => getter(h));
    const rowClass = cmpRowHasDiff(values) ? ' class="cmp-row-diff"' : '';
    const cells = values.map(v =>
      '<td>' + (v ? escCompare(v) : '<span class="cmp-na">—</span>') + '</td>'
    ).join('');
    return '<tr' + rowClass + '><td class="cmp-spec-label">' + label + '</td>' + cells + '</tr>';
  }).join('');

  // ===== 3. 推荐模型对比 =====
  const recRows = selected.map(h => {
    return '<tr><td class="cmp-spec-label">' + escCompare(h.name) + '</td>' +
      '<td>' +
      (h.recommended ? escCompare(h.recommended) : '<span class="cmp-na">—</span>') +
      '</td></tr>';
  }).join('');

  // ===== 4. 详细规格逐项对比（语义分组 + 同义字段归并 + 文本清洗） =====
  // 不同厂商的原始字段命名各异（fp16Total / fp16TensorCore / fp16bf16 等），
  // 这里按语义归并为统一规格项，并按类别分组展示，避免把爬取字段直接平铺。
  const DETAIL_GROUPS = [
    { title: '⚡ AI 算力', items: [
      { label: 'AI 处理器', keys: ['aiProcessor', 'npuModule'] },
      { label: 'AI 算力（概要）', keys: ['aiPerfTotal', 'aiPerf'] },
      { label: 'FP16 算力', keys: ['fp16Total', 'fp16Single', 'fp16TensorCore', 'fp16bf16Total', 'fp16bf16Single', 'fp16bf16'] },
      { label: 'BF16 算力', keys: ['bf16TensorCore'] },
      { label: 'FP32 算力', keys: ['fp32Total', 'fp32Single', 'fp32'] },
      { label: 'TF32 算力', keys: ['tf32'] },
      { label: 'FP64 算力', keys: ['fp64TensorCore', 'fp64'] },
      { label: 'FP8 算力', keys: ['fp8Total', 'fp8Single', 'fp8', 'fp8TensorCore'] },
      { label: 'INT8 算力', keys: ['int8Total', 'int8Single', 'int8TensorCore', 'int8'] },
      { label: 'FP4 / mxFP4 算力', keys: ['mxfp4Total', 'mxfp4Single', 'nvfp4', 'mxfp4', 'fp4', 'fp4TensorCore'] },
      { label: 'HF32 算力', keys: ['hf32Total', 'hf32Single', 'hf32'] },
      { label: '注意力性能', keys: ['attentionPerf'] },
      { label: '综合性能', keys: ['performance'] },
    ] },
    { title: '🧠 内存与带宽', items: [
      { label: '显存 / 片上内存', keys: ['gpuMemory', 'onChipMemory', 'fastMemory'] },
      { label: '显存带宽', keys: ['memoryBandwidth', 'gpuMemoryBandwidth'] },
      { label: '内存规格', keys: ['memorySpec'] },
      { label: '系统内存', keys: ['systemMemory'] },
      { label: 'CPU 内存 / 带宽', keys: ['cpuMemory'] },
    ] },
    { title: '🖥️ CPU 与系统', items: [
      { label: 'CPU 处理器', keys: ['cpu'] },
      { label: 'CPU 核心数', keys: ['cpuCores'] },
      { label: 'CPU 算力', keys: ['cpuPerf'] },
      { label: 'GPU / 显卡', keys: ['gpu'] },
      { label: '基本形态', keys: ['formDetail'] },
      { label: '整机配置', keys: ['config', 'systemConfig'] },
      { label: '机架高度', keys: ['rackHeight', 'rackUnits'] },
    ] },
    { title: '🔗 互联与网络', items: [
      { label: '卡间互联', keys: ['cardInterconnect', 'interconnectDetail', 'gpuToGpuBandwidth'] },
      { label: 'NVLink', keys: ['nvlink', 'nvlinkBandwidth'] },
      { label: 'NVLink 交换系统', keys: ['nvlinkSwitch'] },
      { label: '框内互联', keys: ['intraNodeInterconnect'] },
      { label: '框间互联', keys: ['interNodeInterconnect'] },
      { label: '高速端口', keys: ['highSpeedPort'] },
      { label: 'PCIe 接口', keys: ['pcieInterface'] },
      { label: '交换网络', keys: ['network', 'networking'] },
      { label: '网络接口卡', keys: ['networkCard'] },
      { label: '网络带宽', keys: ['networkBandwidth'] },
      { label: 'IO 接口卡', keys: ['ioCard'] },
      { label: '管理网络', keys: ['managementNetwork'] },
    ] },
    { title: '💾 存储与接口', items: [
      { label: '存储', keys: ['storage'] },
      { label: 'PCIe 扩展槽位', keys: ['pcieSlots'] },
      { label: '外部接口', keys: ['interfaces'] },
      { label: '编解码能力', keys: ['codec', 'decoder'] },
    ] },
    { title: '🌡️ 散热与功耗', items: [
      { label: '散热方式', keys: ['cooling'] },
      { label: '风扇', keys: ['fan'] },
      { label: '整机功耗', keys: ['powerConsumption', 'powerSpec'] },
      { label: '模块功耗', keys: ['modulePower'] },
      { label: '最大功耗（TDP）', keys: ['maxTdp'] },
    ] },
    { title: '🛠️ 运维与环境', items: [
      { label: '系统管理', keys: ['management'] },
      { label: '虚拟化 / 实例切分', keys: ['virtualization', 'mig'] },
      { label: '集群扩展', keys: ['clusterExtend'] },
      { label: '安全特性', keys: ['security'] },
      { label: '环境规格', keys: ['environment'] },
      { label: '配套软件', keys: ['software'] },
      { label: '支持与服务', keys: ['support'] },
      { label: '服务器选项', keys: ['serverOptions'] },
      { label: 'NVIDIA AI Enterprise', keys: ['aiEnterprise'] },
    ] },
  ];

  // 清洗爬取文本：统一换行、压缩空白、去掉空行与行首尾空格
  function cleanSpecValue(v) {
    if (v === null || v === undefined) return '';
    return String(v).replace(/\r/g, '')
      .split('\n')
      .map(function (line) { return line.replace(/[ \t\u00a0]+/g, ' ').trim(); })
      .filter(function (line) { return line.length > 0; })
      .join('\n')
      .trim();
  }

  // 为同一规格项下的不同口径（整机 / 单卡）加标签，避免数值被误读
  function specKeyTag(key) {
    if (/Total$/i.test(key)) return '整机';
    if (/Single$/i.test(key) || /TensorCore$/i.test(key)) return '单卡';
    return '';
  }

  function renderSpecCell(h, item) {
    const ds = h.detailSpecs || {};
    const pieces = [];
    (item.keys || []).forEach(function (key) {
      const text = cleanSpecValue(ds[key]);
      if (!text) return;
      if (pieces.some(function (p) { return p.text === text; })) return;
      pieces.push({ text: text, tag: specKeyTag(key) });
    });
    if (!pieces.length) return '<span class="cmp-na">—</span>';
    return pieces.map(function (p) {
      const long = p.text.length > 90 || p.text.split('\n').length > 3;
      return '<div class="ds-piece' + (long ? ' ds-clampable' : '') + '"' + (long ? ' onclick="this.classList.toggle(\'ds-expanded\')"' : '') + '>' +
        (p.tag ? '<span class="ds-tag">' + p.tag + '</span>' : '') +
        '<span class="ds-text">' + escCompare(p.text) + '</span>' +
      '</div>';
    }).join('');
  }

  let dsRows = '';
  let dsItemCount = 0;
  DETAIL_GROUPS.forEach(function (group) {
    const visible = group.items.filter(function (item) {
      return selected.some(function (h) {
        const ds = h.detailSpecs || {};
        return (item.keys || []).some(function (k) { return !!cleanSpecValue(ds[k]); });
      });
    });
    if (!visible.length) return;
    dsRows += '<tr class="hw-spec-group"><td colspan="' + (selected.length + 1) + '">' + group.title + '</td></tr>';
    visible.forEach(function (item) {
      dsItemCount++;
      const values = selected.map(function (h) {
        const ds = h.detailSpecs || {};
        return (item.keys || []).map(function (k) { return cleanSpecValue(ds[k]); })
          .filter(Boolean).join(' | ');
      });
      const rowClass = cmpRowHasDiff(values) ? ' class="cmp-row-diff"' : '';
      const cells = selected.map(function (h) { return '<td>' + renderSpecCell(h, item) + '</td>'; }).join('');
      dsRows += '<tr' + rowClass + '><td class="cmp-spec-label">' + item.label + '</td>' + cells + '</tr>';
    });
  });

  let dsHtml = '';
  if (dsRows) {
    dsHtml =
      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>📋 详细规格逐项对比</h3>' +
        '<span class="compare-result-count">已归并为 ' + dsItemCount + ' 项关键规格，按类别整理</span></div>' +
        '<div class="bd-table-wrap"><table class="bd-table compare-hw-table hw-spec-table">' +
          '<thead><tr>' + '<th class="cmp-spec-label">规格项</th>' + selected.map(h => '<th>' + escCompare(h.name) + '</th>').join('') + '</tr></thead>' +
          '<tbody>' + dsRows + '</tbody>' +
        '</table></div>' +
        '<div class="compare-footnote">浅黄底纹表示该行各产品取值不同；— 表示该产品未提供此项，长文本点击可展开。</div>' +
      '</div>';
  }

  const thead = '<th class="cmp-spec-label">规格项</th>' +
    selected.map(h => '<th>' + escCompare(h.name) + '</th>').join('');

  resultEl.innerHTML =
    '<div class="compare-result-wrap hw-compare-report">' +
      '<div class="compare-result-head">' +
        '<h3>🖥️ 服务器硬件产品规格对比</h3>' +
        '<span class="compare-result-count">共 ' + selected.length + ' 款产品</span>' +
      '</div>' +

      conclusionHtml +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>✨ 产品概览</h3><span class="compare-result-count">核心参数一览</span></div>' +
        '<div class="hw-overview-grid">' + overviewCards + '</div>' +
      '</div>' +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>📊 核心规格对比</h3><span class="compare-result-count">关键参数并排对照</span></div>' +
        '<div class="bd-table-wrap"><table class="bd-table compare-hw-table">' +
          '<thead><tr>' + thead + '</tr></thead>' +
          '<tbody>' + coreRows + '</tbody>' +
        '</table></div>' +
        '<div class="compare-footnote">浅黄底纹表示该行各产品取值不同；— 表示该产品未提供此项。</div>' +
      '</div>' +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>🎯 推荐模型</h3><span class="compare-result-count">各产品适用大模型</span></div>' +
        '<div class="bd-table-wrap"><table class="bd-table compare-hw-table compare-rec-table">' +
          '<thead><tr>' + '<th class="cmp-spec-label">产品</th>' + '<th>推荐模型</th>' + '</tr></thead>' +
          '<tbody>' + recRows + '</tbody>' +
        '</table></div>' +
      '</div>' +

      dsHtml +

      '<div class="compare-footnote">数据来源：华为企业业务官网 · 昇腾计算产品线（仅供参考，请以官方最新公告为准）</div>' +
    '</div>';
}

// ============ 全球硬件产品对比（多厂商，global-hardware.json）============
let compareGlobalHw = [];       // 全球多厂商硬件
let selectedGhCompareIds = new Set();

async function initCompareGlobalHardware() {
  try {
    const resp = await fetch('/admin/api/homepage/global-hardware');
    if (resp.ok) {
      const data = await resp.json();
      compareGlobalHw = data.hardware || [];
      const vendorEl = document.getElementById('dlGhCompareVendor');
      if (vendorEl) {
        const vendors = (data.vendors || []).map(v => v.name);
        vendorEl.innerHTML = '<option value="all">全部厂商</option>' +
          vendors.map(v => '<option value="' + escCompare(v) + '">' + escCompare(v) + '</option>').join('');
      }
    }
  } catch (e) {
    console.warn('全球硬件数据加载失败:', e);
  }
  // 从对比结果页返回时，URL 携带 ids 参数，自动预选
  try {
    const idsParam = new URLSearchParams(window.location.search).get('ids');
    if (idsParam) {
      idsParam.split(',').forEach(id => {
        id = (id || '').trim();
        if (id && compareGlobalHw.some(x => x.id === id) && selectedGhCompareIds.size < 6) {
          selectedGhCompareIds.add(id);
        }
      });
    }
  } catch (e) { /* 忽略 URL 解析异常 */ }
  renderGhCompareList();
  updateGhCompareUI();
}

function filterCompareGhList() { renderGhCompareList(); }

function renderGhCompareList() {
  const listEl = document.getElementById('dlGhCompareList');
  if (!listEl) return;
  const qEl = document.getElementById('dlGhCompareSearch');
  const q = qEl ? qEl.value.trim().toLowerCase() : '';
  const vendorEl = document.getElementById('dlGhCompareVendor');
  const vendor = vendorEl ? vendorEl.value : 'all';

  let items = compareGlobalHw;
  if (vendor && vendor !== 'all') items = items.filter(h => h.vendor === vendor);
  if (q) {
    items = items.filter(h => [h.name, h.vendor, h.chipArch, h.category, h.formFactor, h.config]
      .some(v => String(v || '').toLowerCase().includes(q)));
  }
  if (!items.length) {
    listEl.innerHTML = '<li class="dl-list-empty">无匹配产品</li>';
    return;
  }
  listEl.innerHTML = items.map(h => {
    const on = selectedGhCompareIds.has(h.id);
    const sub = [h.vendor, h.category].filter(Boolean).join(' · ');
    return '<li class="dl-list-item' + (on ? ' dl-list-item--selected' : '') + '" onclick="toggleGlobalHwCompare(\'' + escCompare(h.id) + '\')">' +
      '<span class="dl-item-main"><span class="dl-item-name">' + escCompare(h.name) + '</span>' +
      (sub ? '<span class="dl-item-sub">' + escCompare(sub) + '</span>' : '') +
      '</span>' + (on ? '<span class="dl-item-check">✓</span>' : '') +
    '</li>';
  }).join('');
}

function toggleGlobalHwCompare(id) {
  if (selectedGhCompareIds.has(id)) {
    selectedGhCompareIds.delete(id);
  } else {
    if (selectedGhCompareIds.size >= 6) { alert('最多选择 6 个硬件产品'); return; }
    selectedGhCompareIds.add(id);
  }
  renderGhCompareList();
  updateGhCompareUI();
}

function removeGlobalHwCompare(id) {
  selectedGhCompareIds.delete(id);
  renderGhCompareList();
  updateGhCompareUI();
}

// 供全球硬件总览卡片调用：加入对比集合并切换到对比板块
function addGlobalHardwareToCompare(id) {
  if (!id) return;
  if (!selectedGhCompareIds.has(id)) {
    if (selectedGhCompareIds.size >= 6) { alert('最多选择 6 个硬件产品'); return; }
    selectedGhCompareIds.add(id);
  }
  if (typeof switchSection === 'function') switchSection('compare-global-hardware');
  // 卡片通常在页面下方，切换板块后回到顶部，确保对比区可见
  if (typeof window.scrollTo === 'function') window.scrollTo({ top: 0, behavior: 'smooth' });
  renderGhCompareList();
  updateGhCompareUI();
}
window.addGlobalHardwareToCompare = addGlobalHardwareToCompare;

function updateGhCompareUI() {
  const countEl = document.getElementById('dlGhCompareCount');
  if (countEl) countEl.textContent = selectedGhCompareIds.size;

  const wrap = document.getElementById('dlGhCompareSelected');
  if (wrap) {
    const ids = Array.from(selectedGhCompareIds);
    if (!ids.length) {
      wrap.innerHTML = '<span class="dl-selected-empty">暂未选择产品</span>';
    } else {
      wrap.innerHTML = ids.map(id => {
        const h = compareGlobalHw.find(x => x.id === id);
        const name = h ? h.name : id;
        return '<span class="dl-chip dl-chip--hw">' + escCompare(name) +
          '<button class="dl-chip-x" onclick="removeGlobalHwCompare(\'' + escCompare(id) + '\')">×</button></span>';
      }).join('');
    }
  }

  const btn = document.getElementById('dlGhCompareBtn');
  const hint = document.getElementById('dlGhCompareHint');
  if (btn) btn.disabled = selectedGhCompareIds.size < 2;
  if (hint) hint.style.display = selectedGhCompareIds.size >= 2 ? 'none' : '';
}

function runGlobalHardwareCompare() {
  const ids = Array.from(selectedGhCompareIds);
  if (ids.length < 2) { alert('请至少选择 2 个硬件产品'); return; }
  if (ids.length > 6) { alert('最多选择 6 个硬件产品'); return; }
  window.location.href = 'hardware_compare.html?mode=global&ids=' + encodeURIComponent(ids.join(','));
}

// ===== 全球硬件：客观事实对照（不评分、不排名）=====
const GH_FACT_METRICS = [
  ['fp16', 'FP16 算力', 'TFLOPS'],
  ['bf16', 'BF16 算力', 'TFLOPS'],
  ['fp8', 'FP8 算力', 'TFLOPS'],
  ['fp4', 'FP4 算力', 'TFLOPS'],
  ['int8', 'INT8 算力', 'TOPS'],
  ['memoryGB', '显存容量', 'GB'],
  ['memoryBandwidth', '显存带宽', 'GB/s'],
  ['totalBandwidth', '单卡总带宽', 'GB/s'],
  ['d2dBandwidth', '框内 D2D 带宽', 'GB/s'],
  ['scaleUpBandwidth', 'scale-up 互联带宽', 'GB/s'],
  ['scaleOutBandwidth', 'scale-out 互联带宽', 'Gbps'],
  ['powerCard', '单卡功耗', 'W'],
  ['powerRack', '整机/柜功耗', 'KW'],
];
// 功耗不换算：W 只与 W 比，KW 只与 KW 比。
const GH_POWER_FIELDS = { powerCard: true, powerRack: true };

let lastGhCompareSelected = [];
let lastGhPlanId = '';

function ghFormClass(h) {
  const remark = h.remark || '';
  if (/整柜|整机/.test(remark)) return '聚合口径';
  if (/单卡|单模组|单芯片/.test(remark)) return '单卡口径';
  const form = h.formFactor || '';
  if (/服务器|超节点|刀片/.test(form)) return '聚合口径';
  if (/FHFL|HHHL|OAM|SXM/.test(form)) return '单卡口径';
  if (h.category === '加速卡/模组') return '单卡口径';
  if (h.category === '服务器/超节点') return '聚合口径';
  return '口径未知';
}

function ghParseNum(v) {
  if (v === null || v === undefined) return null;
  let text = String(v).replace(/\s/g, '').replace(/[~?—]/g, '');
  if (!text || text === '-') return null;
  text = text.replace(/(\d),(\d{1,2})$/, '$1.$2').replace(/,/g, '');
  const m = text.match(/-?\d+(?:\.\d+)?/);
  return m ? parseFloat(m[0]) : null;
}

function ghRemarkUnit(remark, field) {
  if (!remark || remark.indexOf(field) === -1) return '';
  const tail = remark.slice(remark.indexOf(field) + field.length, remark.indexOf(field) + field.length + 20);
  if (tail.indexOf('PFLOPS') !== -1) return 'PFLOPS';
  if (tail.indexOf('TB/s') !== -1) return 'TB/s';
  if (tail.indexOf('Tb/s') !== -1) return 'Tb/s';
  return '';
}

function ghMetricValue(h, field, baseUnit) {
  let num = ghParseNum(h[field]);
  if (num === null) return null;
  let note = '';
  if (!GH_POWER_FIELDS[field]) {
    const hint = ghRemarkUnit(h.remark || '', field);
    if (hint === 'PFLOPS' && baseUnit === 'TFLOPS') {
      num *= 1000; note = '备注标注 PFLOPS，已换算为 TFLOPS';
    } else if (hint === 'TB/s' && baseUnit === 'GB/s') {
      num *= 1024; note = '备注标注 TB/s，已换算为 GB/s';
    } else if (hint === 'TB/s' && baseUnit === 'Gbps') {
      num *= 8192; note = '备注标注 TB/s，已换算为 Gbps';
    } else if (hint === 'Tb/s' && baseUnit === 'GB/s') {
      num *= 125; note = '备注标注 Tb/s，已换算为 GB/s';
    } else if (hint === 'Tb/s' && baseUnit === 'Gbps') {
      num *= 1000; note = '备注标注 Tb/s，已换算为 Gbps';
    }
  }
  return { raw: String(h[field]), value: Math.round(num * 1000) / 1000, unit: baseUnit, note: note };
}

function ghFmtNum(n) {
  if (!isFinite(n)) return '';
  return String(Math.round(n * 1000) / 1000);
}

function ghFactsHtml(selected) {
  const esc = escCompare;
  const groups = {};
  selected.forEach(h => {
    const form = ghFormClass(h);
    (groups[form] || (groups[form] = [])).push(h);
  });

  let html = '';
  Object.keys(groups).forEach(form => {
    const list = groups[form];
    const rows = [];
    GH_FACT_METRICS.forEach(([field, label, unit]) => {
      const vals = list.map(h => ({ h, mv: ghMetricValue(h, field, unit) })).filter(x => x.mv);
      if (!vals.length) return;
      // 行内取值（缺失留空）用于判断差异；有值 vs 缺失也算差异
      const values = list.map(h => {
        const mv = ghMetricValue(h, field, unit);
        return mv ? ghFmtNum(mv.value) : '';
      });
      const rowClass = cmpRowHasDiff(values) ? ' class="cmp-row-diff"' : '';
      const cells = list.map((h, i) =>
        '<td>' + (values[i] ? esc(values[i]) + ' ' + esc(unit) : '<span class="cmp-na">—</span>') + '</td>'
      ).join('');
      let range = '仅 1 款提供可比数值';
      if (vals.length >= 2) {
        // 按取值分组：让“相差几倍”能对应到具体产品，而不只是最大/最小两款
        const buckets = [];
        const byValue = {};
        vals.forEach(x => {
          const key = ghFmtNum(x.mv.value);
          if (!byValue[key]) {
            byValue[key] = { value: x.mv.value, names: [] };
            buckets.push(byValue[key]);
          }
          byValue[key].names.push(x.h.name);
        });
        buckets.sort((a, b) => b.value - a.value);
        const missingNames = list
          .filter(h => !ghMetricValue(h, field, unit))
          .map(h => h.name);
        const missingNote = missingNames.length
          ? '（' + esc(missingNames.join('、')) + ' 未提供）'
          : '';
        if (buckets.length === 1) {
          range = '共 ' + vals.length + ' 款相同：' + ghFmtNum(buckets[0].value) + ' ' + esc(unit) + missingNote;
        } else {
          const parts = buckets.map(b =>
            esc(b.names.join('、')) + ' ' + ghFmtNum(b.value) + ' ' + esc(unit)
          );
          let ratioText = '';
          const maxVal = buckets[0].value;
          const minVal = buckets[buckets.length - 1].value;
          if (minVal > 0) {
            const ratio = Math.round(maxVal / minVal * 100) / 100;
            ratioText = '，最大相差 ' + ratio + '×';
          }
          range = parts.join(' ～ ') + ratioText + missingNote;
        }
      }
      rows.push('<tr' + rowClass + '><td class="cmp-spec-label">' + label + '</td>' + cells +
        '<td class="ghw-range">' + range + '</td></tr>');
    });
    if (!rows.length) return;
    html += '<div class="ghw-fact-group">' +
      '<h4>' + esc(form) + '（' + list.length + ' 款）</h4>' +
      '<div class="bd-table-wrap"><table class="bd-table compare-hw-table ghw-fact-table">' +
        '<thead><tr><th class="cmp-spec-label">指标</th>' +
          list.map(h => '<th>' + esc(h.name) + '</th>').join('') +
          '<th>数值对照</th></tr></thead>' +
        '<tbody>' + rows.join('') + '</tbody>' +
      '</table></div></div>';
  });

  const caveats = [];
  if (Object.keys(groups).length > 1) {
    caveats.push('本次包含多种口径，已按口径分组，未跨口径比较。');
  }
  selected.forEach(h => {
    const missing = GH_FACT_METRICS
      .filter(([field, , unit]) => !ghMetricValue(h, field, unit))
      .map(([, label]) => label);
    if (missing.length) caveats.push(h.name + ' 缺失：' + missing.join('、'));
    if (/推测|TBD/i.test(h.remark || '')) caveats.push(h.name + ' 来源标记为推测/TBD');
  });
  const caveatHtml = caveats.length
    ? '<div class="ghw-fact-caveats">⚠ ' + caveats.map(esc).join('；') + '</div>'
    : '';

  return html + caveatHtml +
    '<div class="ghw-fact-note">浅黄底纹表示该行各产品取值不同；功耗保持原始单位（W / KW），不做换算；FP16/BF16/FP8/FP4/INT8 分别展示，不合并；GB/s 与 Gbps 分层比较，不互相换算。</div>';
}

let ghAgentSessionId = '';
let ghAgentRunning = false;

function ghAgentPanelHtml() {
  return '<div class="ghw-agent-panel">' +
    '<div class="ghw-agent-head">' +
      '<h4>🧭 智能体选型</h4>' +
      '<div class="ghw-agent-sub">用一句话描述需求，智能体自行选择工具筛选与解释；数字均来自工具返回，不评分、不排名。</div>' +
    '</div>' +
    '<div class="ghw-agent-input-row">' +
      '<textarea id="ghwAgentQuery" class="ghw-agent-input" rows="2" ' +
        'placeholder="例如：训练场景，单卡口径，显存至少 90G，单卡功耗不超过 700W，对比这几款"></textarea>' +
      '<button type="button" class="ghw-ai-btn" id="ghwAgentBtn" onclick="ghAgentRun()">运行智能体</button>' +
    '</div>' +
    '<div class="ghw-agent-examples">示例：' +
      '<button type="button" onclick="ghAgentFill(\'训练场景，单卡口径，显存至少 90G，单卡功耗不超过 700W\')">训练选型</button>' +
      '<button type="button" onclick="ghAgentFill(\'推理场景，整机口径，整机功耗不超过 100KW\')">推理选型</button>' +
      '<button type="button" onclick="ghAgentFill(\'这几款哪些字段取值不同？\')">差异字段</button>' +
    '</div>' +
    '<div id="ghwAgentSteps" class="ghw-agent-steps"></div>' +
    '<div id="ghwAgentResult" class="ghw-agent-result"></div>' +
  '</div>';
}

function ghAgentFill(text) {
  const el = document.getElementById('ghwAgentQuery');
  if (el) el.value = text;
}

function ghAgentStepsHtml(steps) {
  const esc = escCompare;
  if (!steps || !steps.length) return '';
  return '<div class="ghw-agent-step-title">工具调用轨迹</div>' +
    '<ol class="ghw-agent-step-list">' +
      steps.map(function (s) {
        return '<li><span class="ghw-agent-step-tool">' + esc(s.tool) + '</span>' +
          '<span class="ghw-agent-step-sum">' + esc(s.summary) + '</span></li>';
      }).join('') +
    '</ol>';
}

function ghAgentAnswerHtml(fin) {
  const esc = escCompare;
  const a = (fin && fin.answer) || {};
  const nameById = {};
  lastGhCompareSelected.forEach(h => { nameById[h.id] = h.name; });

  let html = '';
  if (fin && fin.degraded) {
    html += '<div class="ghw-ai-hint">⚠ 智能体达到步数或时长上限，以下仅为已完成的事实。</div>';
  }
  if (a.summary) {
    html += '<div class="ghw-ai-summary">' + esc(a.summary) + '</div>';
  }
  if (a.claims && a.claims.length) {
    html += '<div class="ghw-ai-section"><h5>可核对结论</h5>' +
      '<ul class="ghw-agent-claims">' +
        a.claims.map(function (c) {
          return '<li>' + esc(c.text) +
            '<span class="ghw-ai-reco-field">' + esc(c.field) + '：' + esc(c.value) + '</span></li>';
        }).join('') +
      '</ul></div>';
  }
  html += ghRecommendationHtml(a.recommendation, nameById);
  if (a.no_match_reason) {
    html += '<div class="ghw-ai-nomatch">⚠ ' + esc(a.no_match_reason) + '</div>';
  }
  if (a.dropped_claims && a.dropped_claims.length) {
    html += '<div class="ghw-ai-hint">已剔除 ' + a.dropped_claims.length +
      ' 条无法溯源的结论（数字或字段不在工具返回中）。</div>';
  }
  html += '<div class="ghw-ai-foot">智能体编排 · 数字均来自工具返回 · 不评分不排名 · 不构成采购结论</div>';
  return html;
}

async function ghAgentRun() {
  const esc = escCompare;
  if (ghAgentRunning) return;
  const queryEl = document.getElementById('ghwAgentQuery');
  const resultEl = document.getElementById('ghwAgentResult');
  const stepsEl = document.getElementById('ghwAgentSteps');
  const btn = document.getElementById('ghwAgentBtn');
  const scenarioEl = document.getElementById('ghwAiScenario');
  const query = ((queryEl && queryEl.value) || '').trim();

  if (!query) {
    if (resultEl) resultEl.innerHTML = '<div class="ghw-ai-error">请先描述需求，例如“训练场景，单卡，显存至少 90G”。</div>';
    return;
  }
  if (!lastGhCompareSelected.length) {
    if (resultEl) resultEl.innerHTML = '<div class="ghw-ai-error">请先选择对比产品。</div>';
    return;
  }

  const ids = lastGhCompareSelected.map(h => h.id);
  const scenario = (scenarioEl && scenarioEl.value) || 'general';
  const steps = [];
  ghAgentRunning = true;
  if (btn) { btn.disabled = true; btn.textContent = '运行中…'; }
  if (stepsEl) stepsEl.innerHTML = '';
  if (resultEl) resultEl.innerHTML = '<div class="ghw-ai-loading">智能体已启动，正在选择工具…</div>';

  function handleEvent(ev) {
    if (!ev || !ev.type) return;
    if (ev.type === 'session') {
      ghAgentSessionId = ev.session_id || ghAgentSessionId;
      if (resultEl) resultEl.innerHTML = '<div class="ghw-ai-loading">已建立会话，智能体正在分析…</div>';
      return;
    }
    if (ev.type === 'tool') {
      steps.push({ tool: ev.tool, summary: ev.summary });
      if (stepsEl) stepsEl.innerHTML = ghAgentStepsHtml(steps);
      return;
    }
    if (ev.type === 'final') {
      if (stepsEl) stepsEl.innerHTML = ghAgentStepsHtml(ev.steps || steps);
      if (resultEl) resultEl.innerHTML = ghAgentAnswerHtml(ev);
      return;
    }
    if (ev.type === 'error') {
      throw new Error(ev.error || '智能体执行失败');
    }
  }

  function handleChunk(chunk) {
    chunk.split('\n').forEach(function (line) {
      if (line.indexOf('data: ') !== 0) return;
      let ev = null;
      try { ev = JSON.parse(line.slice(6)); } catch (e) { return; }
      handleEvent(ev);
    });
  }

  try {
    const resp = await fetch('/admin/api/compare/agent/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        query: query,
        ids: ids,
        scenario: scenario,
        session_id: ghAgentSessionId || undefined
      })
    });
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      throw new Error(data.error || ('HTTP ' + resp.status));
    }

    if (!resp.body || !resp.body.getReader) {
      handleChunk(await resp.text());
    } else {
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf('\n\n')) >= 0) {
          handleChunk(buffer.slice(0, idx));
          buffer = buffer.slice(idx + 2);
        }
      }
      if (buffer.trim()) handleChunk(buffer);
    }
  } catch (e) {
    if (resultEl) {
      resultEl.innerHTML = '<div class="ghw-ai-error">智能体暂不可用：' + esc(e.message || '网络异常') +
        '。<button type="button" class="ghw-ai-retry" onclick="ghAgentRun()">重试</button></div>';
    }
  } finally {
    ghAgentRunning = false;
    if (btn) { btn.disabled = false; btn.textContent = '运行智能体'; }
  }
}
window.ghAgentRun = ghAgentRun;
window.ghAgentFill = ghAgentFill;

function ghAiPanelHtml() {
  const vendors = Array.from(new Set(lastGhCompareSelected.map(h => h.vendor).filter(Boolean)));
  const vendorOptions = '<option value="all">不限</option>' +
    vendors.map(v => '<option value="' + escCompare(v) + '">' + escCompare(v) + '</option>').join('');
  return '<div class="ghw-ai-panel">' +
    '<div class="ghw-ai-head">' +
      '<div><h4>🤖 参数解读 / 约束内推荐</h4>' +
        '<div class="ghw-ai-sub">硬约束由服务端筛选；AI 只在满足约束的候选内解释推荐，不评分、不做跨约束排名。</div></div>' +
      '<div class="ghw-ai-actions">' +
        '<select id="ghwAiScenario" class="filter-select">' +
          '<option value="general">通用对比</option>' +
          '<option value="train">训练场景</option>' +
          '<option value="infer">推理场景</option>' +
          '<option value="edge">边缘/低功耗</option>' +
        '</select>' +
        '<button type="button" class="ghw-ai-btn" id="ghwAiBtn" onclick="requestGhAiInsight()">生成解读</button>' +
      '</div>' +
    '</div>' +
    '<div class="ghw-ai-constraints">' +
      '<div class="ghw-ai-constraint-title">可选硬约束（不填则不做筛选）</div>' +
      '<div class="ghw-ai-constraint-grid">' +
        '<label>口径<select id="ghwCForm" class="filter-select">' +
          '<option value="all">不限</option><option value="聚合口径">聚合口径（整机/整柜）</option>' +
          '<option value="单卡口径">单卡口径（卡/模组/芯片）</option></select></label>' +
        '<label>显存 ≥ <input id="ghwCMem" type="number" min="0" step="1" placeholder="GB"></label>' +
        '<label>单卡功耗 ≤ <input id="ghwCPowerCard" type="number" min="0" step="1" placeholder="W"></label>' +
        '<label>整机功耗 ≤ <input id="ghwCPowerRack" type="number" min="0" step="1" placeholder="KW"></label>' +
        '<label>厂商<select id="ghwCVendor" class="filter-select">' + vendorOptions + '</select></label>' +
      '</div>' +
      '<div class="ghw-ai-constraint-note">缺失对应字段的产品会被硬约束排除，不做推断。生成前会先按同一规则在本页预估结果。</div>' +
      '<div id="ghwCPreview" class="ghw-ai-preview"></div>' +
    '</div>' +
    '<div id="ghwAiResult" class="ghw-ai-result"></div>' +
  '</div>';
}

function ghAiConstraints() {
  const out = {};
  const formEl = document.getElementById('ghwCForm');
  if (formEl && formEl.value && formEl.value !== 'all') out.form = formEl.value;
  const vendorEl = document.getElementById('ghwCVendor');
  if (vendorEl && vendorEl.value && vendorEl.value !== 'all') out.vendor = vendorEl.value;
  const numFields = [
    ['ghwCMem', 'memoryMinGB'],
    ['ghwCPowerCard', 'powerCardMaxW'],
    ['ghwCPowerRack', 'powerRackMaxKW'],
  ];
  numFields.forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (!el) return;
    const raw = (el.value || '').trim();
    if (!raw) return;
    const n = Number(raw);
    if (isFinite(n) && n >= 0) out[key] = n;
  });
  return out;
}

// 本地按与后端相同的规则预估筛选结果，仅用于提交前提示；最终以服务端为准。
function ghConstraintEval() {
  const c = ghAiConstraints();
  const eligible = [];
  const excluded = [];
  lastGhCompareSelected.forEach(h => {
    const reasons = [];
    const form = ghFormClass(h);
    if (c.form && form !== c.form) reasons.push('口径为' + form + '，不满足' + c.form);
    if (c.vendor && (h.vendor || '') !== c.vendor) {
      reasons.push('厂商为' + (h.vendor || '未知') + '，不满足' + c.vendor);
    }
    if (c.memoryMinGB !== undefined) {
      const mv = ghMetricValue(h, 'memoryGB', 'GB');
      if (!mv) reasons.push('缺少显存容量数据');
      else if (mv.value < c.memoryMinGB) {
        reasons.push('显存 ' + ghFmtNum(mv.value) + ' GB < ' + ghFmtNum(c.memoryMinGB) + ' GB');
      }
    }
    if (c.powerCardMaxW !== undefined) {
      const mv = ghMetricValue(h, 'powerCard', 'W');
      if (!mv) reasons.push('缺少单卡功耗数据');
      else if (mv.value > c.powerCardMaxW) {
        reasons.push('单卡功耗 ' + ghFmtNum(mv.value) + ' W > ' + ghFmtNum(c.powerCardMaxW) + ' W');
      }
    }
    if (c.powerRackMaxKW !== undefined) {
      const mv = ghMetricValue(h, 'powerRack', 'KW');
      if (!mv) reasons.push('缺少整机/柜功耗数据');
      else if (mv.value > c.powerRackMaxKW) {
        reasons.push('整机/柜功耗 ' + ghFmtNum(mv.value) + ' KW > ' + ghFmtNum(c.powerRackMaxKW) + ' KW');
      }
    }
    if (reasons.length) excluded.push({ id: h.id, name: h.name, reasons: reasons });
    else eligible.push({ id: h.id, name: h.name });
  });
  return { constraints: c, eligible: eligible, excluded: excluded };
}

function ghConstraintPreview() {
  const box = document.getElementById('ghwCPreview');
  if (!box) return;
  const btn = document.getElementById('ghwAiBtn');
  const busy = btn && btn.getAttribute('data-busy') === '1';
  const res = ghConstraintEval();
  const c = res.constraints;
  const esc = escCompare;

  if (!Object.keys(c).length) {
    box.innerHTML = '<span class="ghw-ai-preview-idle">未设置硬约束：只做客观解读，不指定推荐产品。</span>';
    if (btn && !busy) { btn.disabled = false; btn.textContent = '生成解读'; }
    return;
  }

  const hints = [];
  if (c.form === '单卡口径' && c.powerRackMaxKW !== undefined) {
    hints.push('单卡口径通常不提供整机/柜功耗，该约束会把全部单卡产品排除');
  }
  if (c.form === '聚合口径' && c.powerCardMaxW !== undefined) {
    hints.push('聚合口径通常不提供单卡功耗，该约束会把全部整机产品排除');
  }

  let html = '';
  if (hints.length) {
    html += '<div class="ghw-ai-hint">⚠ ' + hints.map(esc).join('；') + '</div>';
  }
  html += '预计满足 <b>' + res.eligible.length + '</b> 款';
  if (res.excluded.length) {
    html += '，排除 ' + res.excluded.length + ' 款' +
      '<ul>' + res.excluded.map(e =>
        '<li>' + esc(e.name) + '：' + e.reasons.map(esc).join('；') + '</li>'
      ).join('') + '</ul>';
  }
  if (!res.eligible.length) {
    html += '<div class="ghw-ai-hint">⚠ 当前约束下没有候选产品，请放宽条件后再生成。</div>';
  }
  box.innerHTML = html;

  if (btn && !busy) {
    btn.disabled = res.eligible.length === 0;
    btn.textContent = res.eligible.length === 0 ? '无满足约束的候选' : '生成解读';
  }
}

function ghBindConstraintPreview() {
  ['ghwCForm', 'ghwCMem', 'ghwCPowerCard', 'ghwCPowerRack', 'ghwCVendor'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', ghConstraintPreview);
    el.addEventListener('change', ghConstraintPreview);
  });
  ghConstraintPreview();
}

function ghConstraintResultHtml(cr) {
  const esc = escCompare;
  if (!cr) return '';
  let html = '<div class="ghw-ai-constraint-result">约束筛选：满足 ' +
    (cr.eligible || []).length + ' 款';
  if (cr.excluded && cr.excluded.length) {
    html += '，排除 ' + cr.excluded.length + ' 款' +
      '<ul>' + cr.excluded.map(e =>
        '<li>' + esc(e.name) + '：' + (e.reasons || []).map(esc).join('；') + '</li>'
      ).join('') + '</ul>';
  }
  return html + '</div>';
}

function ghRecommendationHtml(r, nameById) {
  const esc = escCompare;
  if (!r) return '';
  const escName = id => (nameById && nameById[id]) || id;
  let html = '<div class="ghw-ai-reco">' +
    '<div class="ghw-ai-reco-title">🎯 约束内推荐：<b>' + esc(r.name || r.id) + '</b></div>';
  if (r.conditions && r.conditions.length) {
    html += '<div class="ghw-ai-reco-cond">约束：' + r.conditions.map(esc).join('；') + '</div>';
  }
  if (r.basis && r.basis.length) {
    html += '<ul class="ghw-ai-reco-basis">' + r.basis.map(b =>
      '<li>' + esc(b.statement) +
      '<span class="ghw-ai-reco-field">' + esc(b.field) + '：' + esc(b.value) + '</span></li>'
    ).join('') + '</ul>';
  }
  if (r.alternatives && r.alternatives.length) {
    html += '<div class="ghw-ai-reco-alt">备选：' + r.alternatives.map(a =>
      esc(a.when) + ' → ' + esc(escName(a.id))
    ).join('；') + '</div>';
  }
  if (r.risks && r.risks.length) {
    html += '<div class="ghw-ai-caveat">风险：' + r.risks.map(esc).join('；') + '</div>';
  }
  return html + '</div>';
}

function renderGhAiInsight(data) {
  const el = document.getElementById('ghwAiResult');
  if (!el) return;
  const esc = escCompare;
  const nameById = {};
  lastGhCompareSelected.forEach(h => { nameById[h.id] = h.name; });

  let html = '';
  if (data.no_match_reason) {
    html += '<div class="ghw-ai-nomatch">⚠ ' + esc(data.no_match_reason) + '</div>';
  }
  html += ghConstraintResultHtml(data.constraint_result);
  html += ghRecommendationHtml(data.recommendation, nameById);
  if (data.recommendation_dropped_reason) {
    html += '<div class="ghw-ai-hint">⚠ ' + esc(data.recommendation_dropped_reason) +
      '，其余解读仍然可用。</div>';
  }
  if (data.summary) {
    html += '<div class="ghw-ai-summary">' + esc(data.summary) + '</div>';
  }
  if (data.tradeoffs && data.tradeoffs.length) {
    html += '<div class="ghw-ai-section"><h5>条件式取舍</h5><ul>' +
      data.tradeoffs.map(t => '<li><b>' + esc(t.condition) + '</b>：' + esc(t.observation) + '</li>').join('') +
      '</ul></div>';
  }
  if (data.product_notes && data.product_notes.length) {
    html += '<div class="ghw-ai-section"><h5>产品事实</h5><ul>' +
      data.product_notes.map(p => {
        const name = nameById[p.id] || p.id;
        let line = '<li><b>' + esc(name) + '</b>';
        if (p.facts && p.facts.length) line += '：' + p.facts.map(esc).join('；');
        if (p.caveats && p.caveats.length) {
          line += '<div class="ghw-ai-caveat">注意：' + p.caveats.map(esc).join('；') + '</div>';
        }
        return line + '</li>';
      }).join('') + '</ul></div>';
  }
  if (data.data_gaps && data.data_gaps.length) {
    html += '<div class="ghw-ai-section"><h5>数据缺口</h5><ul>' +
      data.data_gaps.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul></div>';
  }
  if (data.risks && data.risks.length) {
    html += '<div class="ghw-ai-section"><h5>风险提示</h5><ul>' +
      data.risks.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul></div>';
  }
  const foot = data.derived_by === 'rule'
    ? '结果由硬约束规则直接生成（仅一个候选符合条件），未调用 AI 模型；不构成采购结论。'
    : (data.recommendation
        ? '基于给定硬约束的推荐，不构成采购结论；请以厂商官方数据为准。'
        : 'AI 生成，仅转述输入数据中的事实；请以厂商官方数据为准。');
  html += '<div class="ghw-ai-foot">' + foot + ' 置信度：' +
    esc(data.confidence || '中') + (data.cached ? '（缓存结果）' : '') + '</div>';
  el.innerHTML = html;
}

async function requestGhAiInsight() {
  const resultEl = document.getElementById('ghwAiResult');
  const btn = document.getElementById('ghwAiBtn');
  const scenarioEl = document.getElementById('ghwAiScenario');
  if (!lastGhCompareSelected.length) return;

  // 约束已在本页预估为 0 款时不再发请求，避免无意义等待
  const pre = ghConstraintEval();
  if (!pre.eligible.length) { ghConstraintPreview(); return; }

  const ids = lastGhCompareSelected.map(h => h.id);
  const scenario = (scenarioEl && scenarioEl.value) || 'general';
  if (btn) {
    btn.disabled = true;
    btn.setAttribute('data-busy', '1');
    btn.textContent = '生成中…';
  }
  if (resultEl) {
    resultEl.innerHTML = '<div class="ghw-ai-loading">已按约束筛出 ' + pre.eligible.length +
      ' 款，正在生成解读…（约 20 秒）</div>';
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 90000);
  try {
    const resp = await fetch('/admin/api/compare/insight', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: controller.signal,
      body: JSON.stringify({
        mode: 'global', ids: ids, scenario: scenario, lang: 'zh',
        constraints: pre.constraints
      })
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
    renderGhAiInsight(data);
  } catch (e) {
    const msg = (e && e.name === 'AbortError')
      ? '生成超时（90 秒）'
      : (e.message || '网络异常');
    if (resultEl) {
      resultEl.innerHTML = '<div class="ghw-ai-error">AI 解读暂不可用：' + escCompare(msg) +
        '。上方客观差异不受影响。' +
        '<button type="button" class="ghw-ai-retry" onclick="requestGhAiInsight()">重试</button></div>';
    }
  } finally {
    clearTimeout(timer);
    if (btn) btn.removeAttribute('data-busy');
    ghConstraintPreview();
  }
}
window.requestGhAiInsight = requestGhAiInsight;

// 全球硬件规格对比渲染（字段与 global-hardware.json 一致）
function renderGlobalHardwareCompare(selected) {
  const resultEl = document.getElementById('compareHardwareResult');
  if (!resultEl) return;
  if (!selected || selected.length === 0) {
    resultEl.innerHTML = '<div class="empty-state"><div class="icon">📭</div><p>未找到所选硬件产品</p></div>';
    return;
  }
  ghAgentSessionId = '';   // 换产品即开新会话
  const esc = escCompare;
  const val = (v, unit) => (v === null || v === undefined || v === '') ? '' : String(v) + (unit || '');
  lastGhCompareSelected = selected;

  // ===== 产品概览卡片 =====
  const overviewCards = selected.map(h => {
    const params = [];
    if (h.chipArch) params.push(['核心类型', h.chipArch]);
    if (h.fp16) params.push(['FP16 算力', val(h.fp16, ' TFLOPS')]);
    if (h.memoryGB) params.push(['内存', val(h.memoryGB, ' GB') + (h.memoryType ? ' ' + h.memoryType : '')]);
    if (h.powerCard) params.push(['单卡功耗', val(h.powerCard, ' W')]);
    const paramHtml = params.map(([k, v]) =>
      '<div class="hwc-item"><div class="hwc-label">' + k + '</div><div class="hwc-value">' + esc(v) + '</div></div>'
    ).join('');
    const tags = [h.vendor, h.formFactor, h.config].filter(Boolean).slice(0, 4);
    const tagHtml = tags.length
      ? '<div class="hwc-tags">' + tags.map(t => '<span class="hwc-tag">' + esc(t) + '</span>').join('') + '</div>'
      : '';
    return '<div class="hw-overview-card">' +
      '<div class="hwc-head"><span class="hwc-type hw-badge" data-type="' + esc(h.category || '') + '">' + esc(h.category || '—') + '</span></div>' +
      '<h4 class="hwc-name">' + esc(h.name) + '</h4>' +
      '<div class="hwc-form">' + esc(h.vendor || '') + '</div>' +
      '<div class="hwc-grid">' + paramHtml + '</div>' + tagHtml +
    '</div>';
  }).join('');

  // ===== 核心规格对比表 =====
  const coreSpecs = [
    ['厂商', h => h.vendor],
    ['形态分类', h => h.category],
    ['产品形态', h => h.formFactor],
    ['配置', h => h.config],
    ['核心类型', h => h.chipArch],
    ['数据格式', h => h.dataFormats],
    ['标卡尺寸/机架高度', h => h.size],
    ['FP16 算力', h => val(h.fp16, ' TFLOPS')],
    ['FP8 算力', h => val(h.fp8, ' TFLOPS')],
    ['INT8 算力', h => val(h.int8, ' TOPS')],
    ['内存', h => h.memoryGB ? val(h.memoryGB, ' GB') + (h.memoryType ? ' ' + h.memoryType : '') : h.memoryType],
    ['内存带宽', h => val(h.memoryBandwidth, ' GB/s')],
    ['单卡功耗', h => val(h.powerCard, ' W')],
    ['整机/机柜功耗', h => val(h.powerRack, ' KW')],
  ];
  const coreRows = coreSpecs
    .filter(([, get]) => selected.some(h => get(h)))
    .map(([label, get]) => {
      const values = selected.map(h => get(h));
      const rowClass = cmpRowHasDiff(values) ? ' class="cmp-row-diff"' : '';
      const cells = values.map(v =>
        '<td>' + (v ? esc(v) : '<span class="cmp-na">—</span>') + '</td>'
      ).join('');
      return '<tr' + rowClass + '><td class="cmp-spec-label">' + label + '</td>' + cells + '</tr>';
    }).join('');

  // ===== 详细规格分组对比 =====
  const detailGroups = [
    { title: '⚡ AI 算力', items: [
      ['FP64', h => val(h.fp64, ' TFLOPS')],
      ['FP32', h => val(h.fp32, ' TFLOPS')],
      ['FP16', h => val(h.fp16, ' TFLOPS')],
      ['BF16', h => val(h.bf16, ' TFLOPS')],
      ['FP8', h => val(h.fp8, ' TFLOPS')],
      ['FP4', h => val(h.fp4, ' TFLOPS')],
      ['INT8', h => val(h.int8, ' TOPS')],
    ] },
    { title: '💾 内存与带宽', items: [
      ['内存类型', h => h.memoryType],
      ['内存容量', h => val(h.memoryGB, ' GB')],
      ['内存带宽', h => val(h.memoryBandwidth, ' GB/s')],
      ['单卡总带宽', h => val(h.totalBandwidth, ' GB/s')],
    ] },
    { title: '🔗 互联与网络', items: [
      ['框内（单机）互联', h => h.intraInterconnect],
      ['框内 D2D 互联带宽', h => val(h.d2dBandwidth, ' GB/s')],
      ['超节点 scale-up 互联', h => h.scaleUp],
      ['scale-up 互联带宽', h => val(h.scaleUpBandwidth, ' GB/s')],
      ['scale-out 互联', h => h.scaleOut],
      ['scale-out 互联带宽', h => val(h.scaleOutBandwidth, ' Gbps')],
    ] },
    { title: '🔌 功耗与形态', items: [
      ['产品形态', h => h.formFactor],
      ['标卡尺寸/服务器高度', h => h.size],
      ['单卡功耗', h => val(h.powerCard, ' W')],
      ['整机/柜功耗', h => val(h.powerRack, ' KW')],
    ] },
    { title: '🔲 虚拟化与安全', items: [
      ['机密计算', h => h.confidential],
      ['虚拟方案', h => h.virtualization],
      ['虚拟化实例', h => h.vmInstances],
    ] },
    { title: '🎬 编解码与主机接口', items: [
      ['解码器', h => h.decoder],
      ['编码器', h => h.encoder],
      ['图片解码', h => h.jpegDecoder],
      ['Host2Device 接口', h => h.hostInterface],
      ['Host2Device 带宽（双向）', h => h.hostBandwidth],
    ] },
    { title: '📝 其他', items: [
      ['备注', h => h.remark],
    ] },
  ];

  let detailRows = '';
  detailGroups.forEach(group => {
    const visible = group.items.filter(([, get]) => selected.some(h => get(h)));
    if (!visible.length) return;
    detailRows += '<tr class="hw-spec-group"><td colspan="' + (selected.length + 1) + '">' + group.title + '</td></tr>';
    visible.forEach(([label, get]) => {
      const values = selected.map(h => get(h));
      const rowClass = cmpRowHasDiff(values) ? ' class="cmp-row-diff"' : '';
      const cells = values.map(v =>
        '<td class="ds-text">' + (v ? esc(v) : '<span class="cmp-na">—</span>') + '</td>'
      ).join('');
      detailRows += '<tr' + rowClass + '><td class="cmp-spec-label">' + label + '</td>' + cells + '</tr>';
    });
  });

  const thead = '<th class="cmp-spec-label">规格项</th>' +
    selected.map(h => '<th>' + esc(h.name) + '</th>').join('');

  resultEl.innerHTML =
    '<div class="compare-result-wrap hw-compare-report">' +
      '<div class="compare-result-head">' +
        '<h3>🌐 全球硬件产品规格对比</h3>' +
        '<span class="compare-result-count">共 ' + selected.length + ' 款产品</span>' +
        '<span style="margin-left:auto;display:flex;gap:8px;flex-wrap:wrap">' +
          '<button class="btn btn-sm btn-outline" onclick="presalesSavePlan()">💾 保存方案</button>' +
          '<button class="btn btn-sm btn-outline" onclick="presalesSharePlan()">🔗 分享方案</button>' +
          '<button class="btn btn-sm btn-outline" onclick="presalesQuoteFromCompare()">📥 带入选型报价</button>' +
        '</span>' +
      '</div>' +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>✨ 产品概览</h3><span class="compare-result-count">核心参数一览</span></div>' +
        '<div class="hw-overview-grid">' + overviewCards + '</div>' +
      '</div>' +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>📐 客观差异</h3><span class="compare-result-count">同口径 · 同指标 · 不评分</span></div>' +
        ghFactsHtml(selected) +
        ghAgentPanelHtml() +
        ghAiPanelHtml() +
      '</div>' +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>📊 核心规格对比</h3><span class="compare-result-count">关键参数并排对照</span></div>' +
        '<div class="bd-table-wrap"><table class="bd-table compare-hw-table">' +
          '<thead><tr>' + thead + '</tr></thead>' +
          '<tbody>' + coreRows + '</tbody>' +
        '</table></div>' +
        '<div class="compare-footnote">浅黄底纹表示该行各产品取值不同；— 表示该产品未提供此项。</div>' +
      '</div>' +

      '<div class="hw-compare-block">' +
        '<div class="hw-block-head"><h3>📈 实测性能</h3><span class="compare-result-count">来自选型实测（performance.json）· 标称/实测分别标注</span></div>' +
        '<div class="gh-measured-loading" id="ghMeasuredLoading">加载实测数据…</div>' +
        '<div class="bd-table-wrap" id="ghMeasuredTable" style="display:none"></div>' +
      '</div>' +

      (detailRows
        ? '<div class="hw-compare-block">' +
            '<div class="hw-block-head"><h3>📋 详细规格逐项对比</h3><span class="compare-result-count">按类别整理</span></div>' +
            '<div class="bd-table-wrap"><table class="bd-table compare-hw-table hw-spec-table">' +
              '<thead><tr>' + thead + '</tr></thead>' +
              '<tbody>' + detailRows + '</tbody>' +
            '</table></div>' +
            '<div class="compare-footnote">浅黄底纹表示该行各产品取值不同；— 表示该产品未提供此项。</div>' +
          '</div>'
        : '') +

      '<div class="compare-footnote">数据来源：全球多厂商硬件参数库（data/global-hardware.json），仅供参考，请以厂商官方最新公告为准。</div>' +
    '</div>';

  ghBindConstraintPreview();
  renderGhMeasuredPerformance(selected);
}

// 对比页：拉取各机型的实测性能并渲染（标称/实测分别标注）
function renderGhMeasuredPerformance(selected) {
  const ids = (selected || []).map(h => h.id).filter(Boolean);
  const loading = document.getElementById('ghMeasuredLoading');
  const tableWrap = document.getElementById('ghMeasuredTable');
  if (!ids.length || !tableWrap) { if (loading) loading.textContent = '无可比机型'; return; }
  fetch('/admin/api/performance/by-device?ids=' + encodeURIComponent(ids.join(',')))
    .then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(function (data) {
      const devs = data.devices || {};
      const measuredIds = ids.filter(function (id) { return devs[id] && devs[id].is_measured; });
      if (!measuredIds.length) {
        loading.textContent = '所选机型暂无实测数据（performance.json），仅展示产品标称参数。';
        return;
      }
      loading.style.display = 'none';
      tableWrap.style.display = '';

      // 表头：机型（标称/实测标注）
      const heads = selected.map(function (h) {
        const d = devs[h.id];
        const tag = d && d.is_measured ? '<span class="badge src-measured">实测</span>' : '<span class="badge src-official">标称</span>';
        return '<th>' + escCompare(h.name || h.id) + '<br>' + tag + '</th>';
      }).join('');

      const row = function (label, getter, fmt) {
        const cells = selected.map(function (h) {
          const d = devs[h.id];
          if (!d) return '<td><span class="cmp-na">—</span></td>';
          let v = getter(d);
          if (v === null || v === undefined || v === '') return '<td><span class="cmp-na">—</span></td>';
          if (fmt) v = fmt(v);
          return '<td>' + escCompare(v) + '</td>';
        }).join('');
        return '<tr><td class="cmp-spec-label">' + label + '</td>' + cells + '</tr>';
      };
      const num = function (v) { return v === null || v === undefined ? null : Number(v); };
      const fmt = function (v, unit) { return v === null ? '' : ghFmtNum(v) + (unit || ''); };
      const srcDate = (devs[measuredIds[0]] && devs[measuredIds[0]].updated_at) || '';

      let rows =
        row('记录数', function (d) { return d.records; }) +
        row('典型模型', function (d) { return d.top_model || ''; }) +
        row('TTFT 中位(ms)', function (d) { return num(d.ttft_ms); }, function (v) { return fmt(v, ' ms'); }) +
        row('TTFT P90(ms)', function (d) { return num(d.ttft_p90); }, function (v) { return fmt(v, ' ms'); }) +
        row('TPOT 中位(ms)', function (d) { return num(d.tpot_ms); }, function (v) { return fmt(v, ' ms'); }) +
        row('总吞吐 e2e(tps)', function (d) { return num(d.e2e_tps); }, function (v) { return fmt(v); }) +
        row('单卡 e2e(tps)', function (d) { return num(d.per_card_e2e_tps); }, function (v) { return fmt(v); }) +
        row('输出吞吐(tps)', function (d) { return num(d.output_tps); }, function (v) { return fmt(v); }) +
        row('单卡输出(tps)', function (d) { return num(d.per_card_output_tps); }, function (v) { return fmt(v); }) +
        row('QPS', function (d) { return num(d.qps); }, function (v) { return fmt(v); }) +
        row('实测卡数', function (d) { return num(d.total_cards); }, function (v) { return fmt(v, ' 卡'); });
      tableWrap.innerHTML =
        '<table class="bd-table compare-hw-table">' +
          '<thead><tr><th class="cmp-spec-label">实测指标</th>' + heads + '</tr></thead>' +
          '<tbody>' + rows + '</tbody>' +
        '</table>' +
        (srcDate ? '<div class="compare-footnote">实测数据来源：performance.json（更新于 ' + escCompare(srcDate) + '），口径为各机型实测聚合，仅供参考。</div>' : '');
    })
    .catch(function (e) {
      loading.textContent = '实测数据加载失败：' + e.message;
    });
}
window.renderGlobalHardwareCompare = renderGlobalHardwareCompare;

// 从对比结果「带入选型报价」：把当前对比的机型传入报价页
function presalesQuoteFromCompare() {
  const sel = (typeof lastGhCompareSelected !== 'undefined' && lastGhCompareSelected) || [];
  if (!sel.length) { alert('暂无可带入选型的机型'); return; }
  const names = sel.map(h => h.name || h.id || '').filter(Boolean);
  if (!names.length) { alert('机型名称缺失，无法带入'); return; }
  // 从「售前选型」带入的单卡数（可选，未填则让报价页留空自行补充）
  let cards = [];
  try { cards = JSON.parse(localStorage.getItem('presales-compare-cards') || '[]') || []; } catch (e) { cards = []; }
  let url = 'quote.html?devices=' + encodeURIComponent(names.join(','));
  if (cards.length) url += '&cards=' + encodeURIComponent(cards.join(','));
  window.open(url, '_blank');
}
window.presalesQuoteFromCompare = presalesQuoteFromCompare;

// 保存当前对比为统一方案对象（对比页 → plans.json）
function presalesSavePlan() {
  const sel = (typeof lastGhCompareSelected !== 'undefined' && lastGhCompareSelected) || [];
  if (!sel.length) { alert('暂无可保存的对比机型'); return; }
  const ids = sel.map(h => h.id).filter(Boolean);
  const selectedDevices = sel.map(h => ({ id: h.id, name: h.name || h.id || '' })).filter(d => d.id);
  // 读取「售前选型」带入的单卡数
  let cards = [];
  try { cards = JSON.parse(localStorage.getItem('presales-compare-cards') || '[]') || []; } catch (e) { cards = []; }
  selectedDevices.forEach(function (d, i) { if (cards[i]) d.cards = cards[i]; });

  const title = window.prompt('方案名称（用于保存与分享）：', sel.map(h => h.name).join(' vs ') + ' 对比');
  if (title === null) return;
  const scenario = window.prompt('业务场景（可选）：', '智能问答')
    || '';

  fetch('/admin/api/plans', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      title: title || '硬件选型对比',
      scenario: scenario,
      ids: ids,
      selected_devices: selectedDevices,
    }),
  })
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
    .then(function (res) {
      if (!res.ok) { alert('保存失败：' + (res.data.error || '未知错误')); return; }
      lastGhPlanId = res.data.plan.id;
      alert('方案已保存（ID: ' + lastGhPlanId + '）。可点击「分享方案」生成对外链接。');
    })
    .catch(function (e) { alert('保存失败：' + e.message); });
}

// 为当前保存的方案生成分享链接
function presalesSharePlan() {
  if (!lastGhPlanId) { alert('请先「保存方案」再分享'); return; }
  fetch('/admin/api/plans/' + encodeURIComponent(lastGhPlanId) + '/share', {
    method: 'POST',
  })
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
    .then(function (res) {
      if (!res.ok) { alert('分享失败：' + (res.data.error || '未知错误')); return; }
      const url = res.data.share_url;
      window.prompt('分享链接（客户可无需登录查看）：', url);
    })
    .catch(function (e) { alert('分享失败：' + e.message); });
}

// ---------- 初始化 ----------
function initCompare() {
  initCompareModels();
  initCompareHardware();
  initCompareGlobalHardware();
}
if (typeof window.initCompare === 'undefined') {
  window.initCompare = initCompare;
}
// 仅在包含对比选择 UI（大模型或硬件列表）的页面上自动初始化；
// 独立对比结果页（如 hardware_compare.html）无选择列表，跳过初始化以避免多余请求。
document.addEventListener('DOMContentLoaded', function () {
  var hasCompareUI = document.getElementById('dlHwAscendList') || document.getElementById('dlModelList') ||
                     document.getElementById('dlGhCompareList');
  if (hasCompareUI) initCompare();
});
