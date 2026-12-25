// ============ 全球多厂商硬件总览 ============
// 数据由服务端从 data/global-hardware.json 提供，通过 /admin/api/homepage/global-hardware 接口获取
window.GLOBAL_HARDWARE_DATA = [];
window.GLOBAL_HARDWARE_VENDORS = [];
window.GLOBAL_HARDWARE_CATEGORIES = [];

let ghwVendor = 'all';
let ghwType = 'all';
let ghwView = 'card';
let ghwSortKey = '';
let ghwSortDir = 'asc';
try {
  if (localStorage.getItem('ghwView') === 'list') ghwView = 'list';
} catch (e) {}

// ============ 列表排序 ============
function sortGhwList(key) {
  if (ghwSortKey === key) {
    ghwSortDir = ghwSortDir === 'asc' ? 'desc' : 'asc';
  } else {
    ghwSortKey = key;
    ghwSortDir = 'asc';
  }
  filterGlobalHardware();
}

function ghwSortValue(h, key) {
  if (key === 'memoryType') return String(h.memoryType || '');
  const raw = h[key];
  if (raw == null || raw === '') return null;
  const n = parseFloat(String(raw).replace(/[^\d.\-]/g, ''));
  return isNaN(n) ? null : n;
}

function sortGhwRows(data) {
  if (!ghwSortKey) return data;
  const key = ghwSortKey;
  const dir = ghwSortDir === 'asc' ? 1 : -1;
  return data.slice().sort((a, b) => {
    const av = ghwSortValue(a, key);
    const bv = ghwSortValue(b, key);
    const aMissing = av === null || av === '';
    const bMissing = bv === null || bv === '';
    if (aMissing && bMissing) return 0;
    if (aMissing) return 1;
    if (bMissing) return -1;
    if (key === 'memoryType') return av.localeCompare(bv) * dir;
    return (av - bv) * dir;
  });
}

function ghwSortTh(key, label) {
  const active = ghwSortKey === key;
  const arrow = active ? (ghwSortDir === 'asc' ? '▲' : '▼') : '↕';
  return `<th class="ghw-sortable${active ? ' active' : ''}" onclick="sortGhwList('${key}')">${label}<span class="ghw-sort-icon">${arrow}</span></th>`;
}

// ============ 视图切换（卡片 / 列表）============
function syncGhwViewButtons() {
  document.querySelectorAll('.ghw-view-btn').forEach(el => {
    el.classList.toggle('active', el.dataset.view === ghwView);
  });
}

function setGhwView(view) {
  ghwView = view === 'list' ? 'list' : 'card';
  try { localStorage.setItem('ghwView', ghwView); } catch (e) {}
  syncGhwViewButtons();
  filterGlobalHardware();
}

function ghwEsc(val) {
  return String(val == null ? '' : val)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function ghwPerf(val) {
  return val ? val + ' TFLOPS' : '';
}

function ghwMemory(h) {
  if (!h.memoryGB) return h.memoryType || '';
  return h.memoryGB + 'GB' + (h.memoryType ? ' ' + h.memoryType : '');
}

function ghwSpec(label, val) {
  return val ? `<dt>${label}</dt><dd>${ghwEsc(val)}</dd>` : '';
}

// ============ 厂商分类标签 ============
function setGhwVendor(vendor) {
  ghwVendor = vendor;
  document.querySelectorAll('.ghw-vendor-tab').forEach(el => {
    el.classList.toggle('active', el.dataset.vendor === vendor);
  });
  filterGlobalHardware();
}

function renderGhwVendorTabs(vendors) {
  const box = document.getElementById('ghwVendorTabs');
  if (!box) return;
  const total = window.GLOBAL_HARDWARE_DATA.length;
  const tabs = [{ name: 'all', label: '全部厂商', count: total }].concat(
    vendors.map(v => ({ name: v.name, label: v.name, count: v.count }))
  );
  box.innerHTML = tabs.map(v => `
    <button class="ghw-vendor-tab${v.name === ghwVendor ? ' active' : ''}"
            data-vendor="${ghwEsc(v.name)}">
      ${ghwEsc(v.label)}<span class="count">${v.count}</span>
    </button>`).join('');
  box.querySelectorAll('.ghw-vendor-tab').forEach(el => {
    el.addEventListener('click', () => setGhwVendor(el.dataset.vendor));
  });
}

// ============ 产品卡片 ============
function renderGlobalHardware(data) {
  const grid = document.getElementById('globalHardwareGrid');
  const list = document.getElementById('globalHardwareList');
  const empty = document.getElementById('ghwEmptyState');
  const summary = document.getElementById('ghwSummary');
  if (!grid) return;

  if (summary) {
    summary.textContent = `共 ${data.length} 款产品 · ${window.GLOBAL_HARDWARE_VENDORS.length} 家厂商` +
      (ghwVendor === 'all' ? '' : ` · 当前厂商：${ghwVendor}`);
  }

  const isList = ghwView === 'list';
  grid.style.display = isList ? 'none' : '';
  if (list) list.style.display = isList ? '' : 'none';

  if (data.length === 0) {
    grid.innerHTML = '';
    if (list) list.innerHTML = '';
    if (empty) empty.style.display = 'block';
    return;
  }
  if (empty) empty.style.display = 'none';

  if (isList) {
    grid.innerHTML = '';
    if (list) {
      const rows = sortGhwRows(data);
      list.innerHTML = `
        <table class="ghw-list-table">
          <thead>
            <tr>
              <th>产品名称</th>
              <th>厂商</th>
              <th>形态分类</th>
              <th>核心类型</th>
              ${ghwSortTh('fp16', 'FP16 算力')}
              ${ghwSortTh('memoryGB', '内存容量')}
              ${ghwSortTh('memoryType', '内存类型')}
              ${ghwSortTh('powerCard', '单卡功耗')}
              ${ghwSortTh('totalBandwidth', '单卡总带宽')}
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(h => `
              <tr onclick="showGlobalHardwareDetail('${ghwEsc(h.id)}')">
                <td>
                  <div class="ghw-list-name">${ghwEsc(h.name)}</div>
                  ${h.formFactor ? `<div class="ghw-list-sub">${ghwEsc(h.formFactor)}</div>` : ''}
                </td>
                <td>${ghwEsc(h.vendor)}</td>
                <td><span class="ghw-list-badge">${ghwEsc(h.category)}</span></td>
                <td>${ghwEsc(h.chipArch || '-')}</td>
                <td>${h.fp16 ? ghwEsc(ghwPerf(h.fp16)) : '-'}</td>
                <td>${h.memoryGB ? ghwEsc(h.memoryGB + ' GB') : '-'}</td>
                <td>${h.memoryType ? ghwEsc(h.memoryType) : '-'}</td>
                <td>${h.powerCard ? ghwEsc(h.powerCard + ' W') : '-'}</td>
                <td>${h.totalBandwidth ? ghwEsc(h.totalBandwidth + ' GB/s') : '-'}</td>
                <td>
                  <button class="ghw-list-compare" type="button" title="加入产品对比"
                          onclick="compareGlobalHardware(event, '${ghwEsc(h.id)}')">⚖️ 对比</button>
                </td>
              </tr>`).join('')}
          </tbody>
        </table>`;
    }
    return;
  }

  grid.innerHTML = data.map(h => {
    let specs = ghwSpec('核心类型', h.chipArch);
    specs += ghwSpec('FP16 算力', ghwPerf(h.fp16));
    specs += ghwSpec('内存容量', h.memoryGB ? h.memoryGB + ' GB' : '');
    specs += ghwSpec('内存类型', h.memoryType);
    specs += ghwSpec('单卡功耗', h.powerCard ? h.powerCard + ' W' : '');
    specs += ghwSpec('单卡总带宽', h.totalBandwidth ? h.totalBandwidth + ' GB/s' : '');
    specs += ghwSpec('形态', h.formFactor);

    return `
    <div class="ascend-hw-card ghw-card" onclick="showGlobalHardwareDetail('${ghwEsc(h.id)}')" style="cursor:pointer">
      <button class="ghw-compare-btn" type="button" title="加入产品对比"
              onclick="compareGlobalHardware(event, '${ghwEsc(h.id)}')">⚖️ 对比</button>
      <h3>${ghwEsc(h.name)}</h3>
      <div class="hw-subtitle">${ghwEsc(h.vendor)} · ${ghwEsc(h.chipArch || h.formFactor)}</div>
      <span class="hw-badge" data-type="${ghwEsc(h.category)}">${ghwEsc(h.category)}</span>
      <div class="hw-specs">${specs}</div>
      <div class="hw-card-footer">
        <span class="hw-detail-trigger">📋 点击查看详细规格</span>
      </div>
    </div>`;
  }).join('');
}

// 卡片右上角「对比」：加入对比集合并切换到全球硬件产品对比板块
function compareGlobalHardware(e, id) {
  if (e) e.stopPropagation();
  if (typeof window.addGlobalHardwareToCompare === 'function') {
    window.addGlobalHardwareToCompare(id);
  } else {
    window.location.href = '/?section=compare-global-hardware&ids=' + encodeURIComponent(id);
  }
}

function filterGlobalHardware() {
  const searchEl = document.getElementById('ghwSearchInput');
  const typeEl = document.getElementById('ghwTypeFilter');
  const search = searchEl ? searchEl.value.trim().toLowerCase() : '';
  ghwType = typeEl ? typeEl.value : 'all';

  const filtered = window.GLOBAL_HARDWARE_DATA.filter(h => {
    if (ghwVendor !== 'all' && h.vendor !== ghwVendor) return false;
    if (ghwType !== 'all' && h.category !== ghwType) return false;
    if (!search) return true;
    return [h.name, h.vendor, h.chipArch, h.config, h.formFactor, h.memoryType]
      .some(v => String(v || '').toLowerCase().includes(search));
  });
  renderGlobalHardware(filtered);
}

// ============ 详情 Modal ============
function ghwDetailSection(title, icon, rows) {
  const body = rows.filter(r => r[1]).map(r => `<dt>${ghwEsc(r[0])}</dt><dd>${ghwEsc(r[1])}</dd>`).join('');
  if (!body) return '';
  return `
    <div class="hw-detail-section">
      <div class="section-header"><h4>${icon} ${title}</h4></div>
      <div class="section-body"><dl class="hw-detail-specs">${body}</dl></div>
    </div>`;
}

function showGlobalHardwareDetail(id) {
  const h = window.GLOBAL_HARDWARE_DATA.find(x => x.id === id);
  if (!h) return;

  const docHtml = h.docUrl && /^https?:\/\//i.test(h.docUrl)
    ? `<div class="hw-detail-section">
        <div class="section-header"><h4>🔗 产品资料</h4></div>
        <div class="section-body"><p><a href="${ghwEsc(h.docUrl)}" target="_blank" rel="noopener">${ghwEsc(h.docUrl)}</a></p></div>
      </div>`
    : '';

  const sections = [
    ghwDetailSection('基本信息', '📦', [
      ['厂商', h.vendor],
      ['形态分类', h.category],
      ['产品形态', h.formFactor],
      ['配置（整机/标卡）', h.config],
      ['核心类型', h.chipArch],
      ['数据格式', h.dataFormats],
      ['标卡尺寸/服务器高度', h.size],
      ['备注', h.remark]
    ]),
    ghwDetailSection('算力', '⚡', [
      ['FP64', ghwPerf(h.fp64)],
      ['FP32', ghwPerf(h.fp32)],
      ['FP16', ghwPerf(h.fp16)],
      ['BF16', ghwPerf(h.bf16)],
      ['FP8', ghwPerf(h.fp8)],
      ['FP4', ghwPerf(h.fp4)],
      ['INT8', h.int8 ? h.int8 + ' TOPS' : '']
    ]),
    ghwDetailSection('内存', '💾', [
      ['内存类型', h.memoryType],
      ['内存容量', h.memoryGB ? h.memoryGB + ' GB' : ''],
      ['内存带宽', h.memoryBandwidth ? h.memoryBandwidth + ' GB/s' : ''],
      ['单卡总带宽', h.totalBandwidth ? h.totalBandwidth + ' GB/s' : '']
    ]),
    ghwDetailSection('功耗', '🔌', [
      ['单卡功耗', h.powerCard ? h.powerCard + ' W' : ''],
      ['整机/柜功耗', h.powerRack ? h.powerRack + ' KW' : '']
    ]),
    ghwDetailSection('互联', '🔗', [
      ['框内（单机）互联', h.intraInterconnect],
      ['框内 D2D 互联带宽', h.d2dBandwidth ? h.d2dBandwidth + ' GB/s' : ''],
      ['超节点 scale-up 互联', h.scaleUp],
      ['scale-up 互联带宽', h.scaleUpBandwidth ? h.scaleUpBandwidth + ' GB/s' : ''],
      ['scale-out 互联', h.scaleOut],
      ['scale-out 互联带宽', h.scaleOutBandwidth ? h.scaleOutBandwidth + ' Gbps' : '']
    ]),
    ghwDetailSection('虚拟化与安全', '🔲', [
      ['机密计算', h.confidential],
      ['虚拟方案', h.virtualization],
      ['虚拟化实例', h.vmInstances]
    ]),
    ghwDetailSection('编解码', '🎬', [
      ['解码器', h.decoder],
      ['编码器', h.encoder],
      ['图片解码', h.jpegDecoder]
    ]),
    ghwDetailSection('主机接口', '🔧', [
      ['Host2Device 接口', h.hostInterface],
      ['Host2Device 带宽（双向）', h.hostBandwidth]
    ])
  ].join('');

  document.getElementById('modalBody').innerHTML = `
    <div class="hw-detail-modal">
      <div class="hw-detail-header">
        <h2>${ghwEsc(h.name)}</h2>
        <div class="hw-meta">
          <span class="hw-spec-label type-infer">${ghwEsc(h.category)}</span>
          <span>${ghwEsc(h.vendor)}</span>
          <span>·</span>
          <span>${ghwEsc(h.chipArch || h.formFactor)}</span>
        </div>
      </div>
      ${sections}
      ${docHtml}
    </div>
  `;
  const modal = document.getElementById('modalContent');
  if (modal) modal.scrollTop = 0;
  document.getElementById('modalOverlay').classList.add('active');
  document.body.style.overflow = 'hidden';
}

// ============ 加载数据 ============
async function loadGlobalHardwareData() {
  try {
    const resp = await fetch('/admin/api/homepage/global-hardware');
    if (!resp.ok) return;
    const data = await resp.json();
    window.GLOBAL_HARDWARE_DATA = data.hardware || [];
    window.GLOBAL_HARDWARE_VENDORS = data.vendors || [];
    window.GLOBAL_HARDWARE_CATEGORIES = data.categories || [];

    const typeFilter = document.getElementById('ghwTypeFilter');
    if (typeFilter) {
      typeFilter.innerHTML = '<option value="all">全部形态</option>' +
        window.GLOBAL_HARDWARE_CATEGORIES.map(c => `<option value="${ghwEsc(c)}">${ghwEsc(c)}</option>`).join('');
    }

    renderGhwVendorTabs(window.GLOBAL_HARDWARE_VENDORS);
    syncGhwViewButtons();
    filterGlobalHardware();
  } catch (e) {
    console.warn('全球硬件数据加载失败:', e);
  }
}
