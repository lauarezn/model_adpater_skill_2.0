// ============ 昇腾模型适配清单（支持多分类 Tab）============

let aaModelsData = [];
let aaFilteredModels = [];
let aaCurrentPage = 1;
const AA_PAGE_SIZE = 50;
let aaSearchTimer = null;
let aaQuerySeq = 0;
let aaCurrentView = 'card';
let aaCategory = 'large'; // large / small / official

// 各分类的数据源 API 路径
const AA_CATEGORY_API = {
  large:   '/admin/api/ascend-adapter',
  small:   '/admin/api/ascend-adapter/small',
  official:'/admin/api/ascend-adapter/official',
};
const AA_CATEGORY_LABEL = {
  large:   '大模型',
  small:   '小模型',
  official:'官方大模型',
};

// 视图切换
function setAaView(view) {
  aaCurrentView = view;
  try { localStorage.setItem('aaView', view); } catch (e) {}
  document.querySelectorAll('#aaViewToggle .ghw-view-btn').forEach(function (b) {
    b.classList.toggle('active', b.dataset.view === view);
  });
  renderAaModels();
}

// 分类 Tab 切换
function setAaCategory(cat) {
  if (cat === aaCategory) return;
  aaCategory = cat;
  document.querySelectorAll('#aaCategoryTabs .ghw-vendor-tab').forEach(function (b) {
    b.classList.toggle('active', b.dataset.vendor === cat);
  });
  // 清空筛选器
  resetAaFilters();
  showAaLoading();
  loadAaCategoryData(cat);
}

function resetAaFilters() {
  document.getElementById('aaSearchInput').value = '';
  ['aaStatusFilter','aaTypeFilter','aaVendorFilter','aaHardwareFilter','aaFrameworkFilter','aaTiFilter'].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) el.value = 'all';
  });
}

function showAaLoading() {
  var loadingEl = document.getElementById('aaLoadingIndicator');
  var gridEl = document.getElementById('aaModelGrid');
  var listEl = document.getElementById('aaModelList');
  var emptyEl = document.getElementById('aaEmptyState');
  var paginationEl = document.getElementById('aaPagination');
  if (loadingEl) loadingEl.style.display = '';
  if (gridEl) gridEl.style.display = 'none';
  if (listEl) listEl.style.display = 'none';
  if (emptyEl) emptyEl.style.display = 'none';
  if (paginationEl) paginationEl.style.display = 'none';
}

function loadAaCategoryData(cat) {
  var api = AA_CATEGORY_API[cat];
  var loadingEl = document.getElementById('aaLoadingIndicator');
  var gridEl = document.getElementById('aaModelGrid');
  var metaEl = document.getElementById('aaMetaInfo');

  fetch(api + '?page=1&page_size=50')
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      if (!data) throw new Error('加载失败');
      aaModelsData = data.models;
      fillAaFilters(data.filters || {});
      aaFilteredModels = data.models.slice();
      aaCurrentPage = 1;
      updateMetaInfo(metaEl, data);

      // 后台加载全部
      requestAnimationFrame(function () {
        fetch(api + '?page=1&page_size=5000').then(function (r) {
          if (r.ok) return r.json();
        }).then(function (d) {
          if (d && d.models) {
            aaModelsData = d.models;
            aaFilteredModels = d.models.slice();
            aaCurrentPage = 1;
            renderAaModels();
            updateMetaInfo(document.getElementById('aaMetaInfo'), d);
          }
        }).catch(function () {});
      });

      loadingEl.style.display = 'none';
      gridEl.style.display = '';
      renderAaModels();
    })
    .catch(function (e) {
      loadingEl.innerHTML = '<div class="empty-state" style="display:block"><div class="icon">⚠️</div><p>加载' + AA_CATEGORY_LABEL[cat] + '数据失败：' + e.message + '</p></div>';
    });
}

function updateMetaInfo(el, data) {
  if (!el) return;
  var label = AA_CATEGORY_LABEL[aaCategory];
  var collected = data.collected_at ? '  📅 ' + data.collected_at : '';
  el.textContent = label + ' · 共 ' + data.total + ' 个模型' + collected;
}

// 渲染分类 Tab
function renderAaCategoryTabs() {
  var box = document.getElementById('aaCategoryTabs');
  if (!box) return;
  fetch('/admin/api/ascend-adapter/category-info')
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (info) {
      if (!info) return;
      var cats = [
        { key: 'large', label: info.large.label, count: info.large.count },
        { key: 'small', label: info.small.label, count: info.small.count },
        { key: 'official', label: info.official.label, count: info.official.count },
      ];
      box.innerHTML = cats.map(function (c) {
        return '<button class="ghw-vendor-tab' + (c.key === aaCategory ? ' active' : '') + '" data-vendor="' + c.key + '">' +
          c.label + '<span class="count">' + c.count + '</span></button>';
      }).join('');
      box.querySelectorAll('.ghw-vendor-tab').forEach(function (el) {
        el.addEventListener('click', function () { setAaCategory(el.dataset.vendor); });
      });
    }).catch(function () {});
}

// 加载数据（初始化）
async function initAscendAdapter() {
  try {
    var saved = localStorage.getItem('aaView');
    if (saved === 'card' || saved === 'list') aaCurrentView = saved;
  } catch (e) {}
  document.querySelectorAll('#aaViewToggle .ghw-view-btn').forEach(function (b) {
    b.classList.toggle('active', b.dataset.view === aaCurrentView);
  });

  renderAaCategoryTabs();
  loadAaCategoryData(aaCategory);
}

function fillAaFilters(filters) {
  var typeEl = document.getElementById('aaTypeFilter');
  var vendorEl = document.getElementById('aaVendorFilter');
  var hwEl = document.getElementById('aaHardwareFilter');
  var fwEl = document.getElementById('aaFrameworkFilter');
  var tiEl = document.getElementById('aaTiFilter');
  if (!typeEl) return;
  // 清除旧的选项（保留第一个 all）
  [typeEl, vendorEl, hwEl, fwEl, tiEl].forEach(function (sel) {
    if (!sel) return;
    while (sel.options.length > 1) sel.remove(sel.options.length - 1);
  });
  if (filters.model_types) {
    filters.model_types.forEach(function (v) {
      var opt = document.createElement('option');
      opt.value = v; opt.textContent = v; typeEl.appendChild(opt);
    });
  }
  if (filters.model_vendors) {
    filters.model_vendors.forEach(function (v) {
      var opt = document.createElement('option');
      opt.value = v; opt.textContent = v; vendorEl.appendChild(opt);
    });
  }
  if (filters.adapter_hardware) {
    filters.adapter_hardware.forEach(function (v) {
      var opt = document.createElement('option');
      opt.value = v; opt.textContent = v; hwEl.appendChild(opt);
    });
  }
  if (filters.adapter_frameworks) {
    filters.adapter_frameworks.forEach(function (v) {
      var opt = document.createElement('option');
      opt.value = v; opt.textContent = v || '(空)'; fwEl.appendChild(opt);
    });
  }
  if (filters.training_or_inference) {
    filters.training_or_inference.forEach(function (v) {
      var opt = document.createElement('option');
      opt.value = v; opt.textContent = v || '(空)'; tiEl.appendChild(opt);
    });
  }
}

// 防抖搜索
function filterAscendAdapter() {
  clearTimeout(aaSearchTimer);
  aaSearchTimer = setTimeout(doFilterAscendAdapter, 250);
}

function doFilterAscendAdapter() {
  var search = document.getElementById('aaSearchInput').value.trim().toLowerCase();
  var status = document.getElementById('aaStatusFilter').value;
  var type = document.getElementById('aaTypeFilter').value;
  var vendor = document.getElementById('aaVendorFilter').value;
  var hw = document.getElementById('aaHardwareFilter').value;
  var fw = document.getElementById('aaFrameworkFilter').value;
  var ti = document.getElementById('aaTiFilter').value;

  var hasQuery = search || status !== 'all' || type !== 'all' || vendor !== 'all' ||
                 hw !== 'all' || fw !== 'all' || ti !== 'all';
  if (hasQuery) {
    var seq = ++aaQuerySeq;
    var api = AA_CATEGORY_API[aaCategory];
    var params = new URLSearchParams({page: '1', page_size: '2000'});
    if (search) params.set('search', search);
    if (status !== 'all') params.set('adapter_status', status);
    if (type !== 'all') params.set('model_type', type);
    if (vendor !== 'all') params.set('model_vendor', vendor);
    if (hw !== 'all') params.set('adapter_hardware', hw);
    if (fw !== 'all') params.set('adapter_framework', fw);
    if (ti !== 'all') params.set('training_or_inference', ti);
    fetch(api + '?' + params.toString())
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || seq !== aaQuerySeq) return;
        aaFilteredModels = data.models || [];
        aaCurrentPage = 1;
        renderAaModels();
      }).catch(function () {});
  } else {
    var filtered = aaModelsData.filter(function (m) {
      if (status !== 'all' && m.adapter_status !== status) return false;
      if (type !== 'all' && m.model_type !== type) return false;
      if (vendor !== 'all' && m.model_vendor !== vendor) return false;
      if (hw !== 'all' && m.adapter_hardware !== hw) return false;
      if (fw !== 'all' && m.adapter_framework !== fw) return false;
      if (ti !== 'all' && m.training_or_inference !== ti) return false;
      if (search && !m.model_name.toLowerCase().includes(search) &&
          !(m.name || '').toLowerCase().includes(search) &&
          !(m.model_vendor || '').toLowerCase().includes(search) &&
          !(m.model_series || '').toLowerCase().includes(search) &&
          !(m.description || '').substring(0, 200).toLowerCase().includes(search)) {
        return false;
      }
      return true;
    });
    aaFilteredModels = filtered;
    aaCurrentPage = 1;
    renderAaModels();
  }
}

// ---- 渲染 ----
function renderAaModels() {
  var grid = document.getElementById('aaModelGrid');
  var listEl = document.getElementById('aaModelList');
  var empty = document.getElementById('aaEmptyState');
  var pagination = document.getElementById('aaPagination');
  var metaEl = document.getElementById('aaMetaInfo');

  if (!aaFilteredModels.length) {
    if (grid) grid.style.display = 'none';
    if (listEl) listEl.style.display = 'none';
    empty.style.display = 'block';
    pagination.style.display = 'none';
    if (metaEl) metaEl.textContent = '暂无数据';
    return;
  }
  empty.style.display = 'none';

  var total = aaFilteredModels.length;
  var totalPages = Math.ceil(total / AA_PAGE_SIZE);
  if (aaCurrentPage > totalPages) aaCurrentPage = totalPages;
  var start = (aaCurrentPage - 1) * AA_PAGE_SIZE;
  var pageItems = aaFilteredModels.slice(start, start + AA_PAGE_SIZE);

  if (aaCurrentView === 'card') {
    grid.style.display = '';
    if (listEl) listEl.style.display = 'none';
    renderAaCardView(grid, pageItems);
  } else {
    grid.style.display = 'none';
    if (!listEl) {
      listEl = document.createElement('div');
      listEl.id = 'aaModelList';
      listEl.className = 'ghw-list-wrap';
      listEl.style.marginBottom = '20px';
      grid.parentNode.insertBefore(listEl, grid.nextSibling);
    }
    listEl.style.display = '';
    renderAaListView(listEl, pageItems);
  }

  pagination.style.display = '';
  document.getElementById('aaPagePrev').disabled = aaCurrentPage <= 1;
  document.getElementById('aaPageNext').disabled = aaCurrentPage >= totalPages;
  var nums = document.getElementById('aaPageNumbers');
  nums.innerHTML = '';
  var maxButtons = 7;
  var half = Math.floor(maxButtons / 2);
  var pStart = Math.max(1, aaCurrentPage - half);
  var pEnd = Math.min(totalPages, pStart + maxButtons - 1);
  if (pEnd - pStart < maxButtons - 1) pStart = Math.max(1, pEnd - maxButtons + 1);
  for (var i = pStart; i <= pEnd; i++) {
    var btn = document.createElement('button');
    btn.className = 'pagination-btn' + (i === aaCurrentPage ? ' active' : '');
    btn.textContent = i;
    btn.onclick = (function (p) { return function () { aaGoPage(p); }; })(i);
    nums.appendChild(btn);
  }
  document.getElementById('aaPageInfo').textContent = '共 ' + total + ' 条，第 ' + aaCurrentPage + '/' + totalPages + ' 页';
  if (metaEl) metaEl.textContent = AA_CATEGORY_LABEL[aaCategory] + ' · 共 ' + total + ' 个';
}

function getAaModelUrl(m) {
  // 小模型用 readme_url，大模型用 url
  return m.readme_url || m.url || '#';
}

function getAaModelName(m) {
  return (m.name || m.model_name || '').trim() || '未知';
}

function getAaModelSeries(m) {
  var n = (m.name || '').trim();
  var mn = (m.model_name || '').trim();
  if (n && mn && n !== mn) return mn;
  return (m.model_series || mn || '').trim() || '-';
}

function renderAaCardView(grid, pageItems) {
  grid.innerHTML = pageItems.map(function (m) {
    var statusBadge = m.adapter_status === '已适配'
      ? '<span class="support-badge support-supported">' + m.adapter_status + '</span>'
      : '<span class="support-badge support-experimental">' + m.adapter_status + '</span>';
    var starsHtml = m.stars > 0 ? '<span class="meta-tag">⭐ ' + m.stars + '</span>' : '';
    var descHtml = m.description
      ? '<p class="aa-desc">' + (m.description.length > 150 ? m.description.substring(0, 150) + '...' : m.description) + '</p>'
      : '';
    var tagsHtml = (m.tags && m.tags.length)
      ? '<div class="tags">' + m.tags.slice(0, 5).map(function (t) { return '<span class="tag">' + t + '</span>'; }).join('') + '</div>'
      : '';
    var vendorHtml = m.model_vendor ? '<span class="meta-tag">🏢 ' + m.model_vendor + '</span>' : '';
    var seriesHtml = getAaModelSeries(m) !== '-' ? '<span class="meta-tag">📁 ' + getAaModelSeries(m) + '</span>' : '';
    var hwHtml = m.adapter_hardware ? '<span class="meta-tag">🖥️ ' + m.adapter_hardware + '</span>' : '';
    var fwHtml = m.adapter_framework ? '<span class="meta-tag">🔧 ' + m.adapter_framework + '</span>' : '';
    var tiHtml = m.training_or_inference ? '<span class="meta-tag">' + (m.training_or_inference === '推理' ? '⚡' : '🏋️') + ' ' + m.training_or_inference + '</span>' : '';
    var url = getAaModelUrl(m);
    return '<div class="model-card">' +
      '<div class="model-card-header">' +
        '<div>' +
          '<div class="model-card-name">' + getAaModelName(m) + '</div>' +
          '<div class="model-card-developer">' + (m.model_vendor || '未知') + '</div>' +
        '</div>' +
        statusBadge +
      '</div>' +
      descHtml +
      '<div class="model-card-meta">' +
        vendorHtml + seriesHtml + hwHtml + fwHtml + tiHtml + starsHtml +
      '</div>' +
      '<div class="model-card-meta" style="margin-top:6px">' +
        '<span class="meta-tag">📂 ' + (m.model_type || '其他') + '</span>' +
        (url !== '#' ? '<span class="meta-tag">🔗 <a href="' + url + '" target="_blank" rel="noopener" style="color:var(--color-primary)" onclick="event.stopPropagation()">查看源码</a></span>' : '') +
        '<span class="meta-tag" title="' + (m.last_updated || '') + '">🕐 ' + formatAaDate(m.last_updated) + '</span>' +
      '</div>' +
      tagsHtml +
    '</div>';
  }).join('');
}

function renderAaListView(listEl, pageItems) {
  var table = document.createElement('table');
  table.className = 'ghw-list-table';
  var now = new Date();
  var sixMonthsAgo = new Date(now);
  sixMonthsAgo.setMonth(sixMonthsAgo.getMonth() - 6);

  table.innerHTML = '<thead><tr>' +
    '<th>模型名称</th>' +
    '<th>厂商</th>' +
    '<th>类型</th>' +
    '<th>系列</th>' +
    '<th>适配状态</th>' +
    '<th>适配硬件</th>' +
    '<th>框架</th>' +
    '<th>推理/训练</th>' +
    (aaCategory === 'large' ? '<th>收藏</th>' : '') +
    '<th>更新时间</th>' +
    '<th></th>' +
    '</tr></thead><tbody>' +
    pageItems.map(function (m) {
      var updated = formatAaDate(m.last_updated);
      var isRecent = false;
      try {
        var d = new Date(m.last_updated);
        if (!isNaN(d.getTime()) && d > sixMonthsAgo) isRecent = true;
      } catch (e) {}
      var statusClass = m.adapter_status === '已适配' ? 'support-supported' : 'support-experimental';
      var starStr = m.stars > 0 ? '⭐ ' + m.stars : '-';
      var url = getAaModelUrl(m);
      return '<tr>' +
        '<td><strong>' + getAaModelName(m) + '</strong></td>' +
        '<td>' + (m.model_vendor || '-') + '</td>' +
        '<td>' + (m.model_type || '-') + '</td>' +
        '<td>' + getAaModelSeries(m) + '</td>' +
        '<td><span class="support-badge ' + statusClass + '">' + m.adapter_status + '</span></td>' +
        '<td>' + (m.adapter_hardware || '-') + '</td>' +
        '<td>' + (m.adapter_framework || '-') + '</td>' +
        '<td>' + (m.training_or_inference || '-') + '</td>' +
        (aaCategory === 'large' ? '<td>' + starStr + '</td>' : '') +
        '<td' + (isRecent ? ' style="color:var(--color-primary);font-weight:500"' : '') + '>' + updated + '</td>' +
        '<td>' + (url !== '#' ? '<a href="' + url + '" target="_blank" rel="noopener" style="color:var(--color-primary);text-decoration:none">查看源码</a>' : '-') + '</td>' +
        '</tr>';
    }).join('') +
    '</tbody>';
  listEl.innerHTML = '';
  listEl.appendChild(table);
}

function aaGoPage(page) {
  var totalPages = Math.ceil(aaFilteredModels.length / AA_PAGE_SIZE);
  if (page < 1 || page > totalPages) return;
  aaCurrentPage = page;
  renderAaModels();
  var el = document.getElementById('aaModelGrid') || document.getElementById('aaModelList');
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function formatAaDate(dateStr) {
  if (!dateStr) return '';
  try {
    var d = new Date(dateStr);
    if (isNaN(d.getTime())) return dateStr.substring(0, 10);
    return d.toISOString().substring(0, 10);
  } catch (e) {
    return dateStr.substring(0, 10) || '';
  }
}

document.addEventListener('DOMContentLoaded', function () {
  if (document.getElementById('section-ascend-adapter')) {
    initAscendAdapter();
  }
});
