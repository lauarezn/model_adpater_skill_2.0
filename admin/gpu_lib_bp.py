"""
GPU_LIB 参数库 Blueprint
提供 /admin/api/gpu-lib/* 接口（LLM Token 计算器与后台共用数据源）
"""
import re

from flask import Blueprint, jsonify, request

from admin.common import DATA_DIR, load_json, load_json_cached, save_json, escAttr

gpu_lib_bp = Blueprint('gpu_lib', __name__)

# GPU_LIB 数据文件
GPU_LIB_FILE = DATA_DIR / 'gpu_lib.json'


def load_gpu_lib():
    """加载 GPU_LIB 列表"""
    data = load_json_cached(GPU_LIB_FILE) or []
    if not isinstance(data, list):
        return []
    return data


def save_gpu_lib(items):
    """保存 GPU_LIB"""
    save_json(GPU_LIB_FILE, items)


# ============ 辅助函数 ============

def _parse_bandwidth(text):
    """从文本中解析显存带宽数值（GB/s）"""
    if not text:
        return None
    text = str(text).strip().lower().replace(',', '')
    # 匹配 "xxx GB/s" 或 "xxx gbps" 或纯数字
    m = re.search(r'(\d+(?:\.\d+)?)\s*(?:gb/?s|gbps|tbps)', text)
    if m:
        v = float(m.group(1))
        if 'tbps' in m.group(0).lower():
            v *= 1000
        return round(v, 1)
    try:
        v = float(text)
        if v > 1000:
            v = v / 1000  # 可能是 MB/s 误标
        return round(v, 1)
    except (ValueError, TypeError):
        return None


def _parse_vram(texts):
    """从文本列表中解析显存容量"""
    for text in texts:
        if not text:
            continue
        text = str(text).strip().lower().replace(',', '')
        m = re.search(r'(\d+(?:\.\d+)?)\s*(?:gb|g)', text)
        if m:
            return round(float(m.group(1)), 1)
        try:
            v = float(text)
            if v < 0.1:
                continue
            return v
        except (ValueError, TypeError):
            continue
    return None


def _parse_flops(text):
    """从文本中解析 TFLOPS"""
    if not text:
        return None
    text = str(text).strip().lower().replace(',', '')
    m = re.search(r'(\d+(?:\.\d+)?)\s*(?:tflops|t)', text)
    if m:
        return round(float(m.group(1)), 1)
    try:
        v = float(text)
        if v > 100000:
            v = v / 1000
        return round(v, 1)
    except (ValueError, TypeError):
        return None


def _extract_gpu_params(item):
    """从 hardware.json 或 nv-hardware.json 条目中提取 GPU 参数"""
    name = item.get('name', '') or item.get('model', '') or ''
    if not name:
        return None
    vram = _parse_vram([str(item.get(k, '')) for k in ['vram', 'vram_gb', 'memory_capacity', '显存容量', 'memory']])
    bw = _parse_bandwidth(item.get('bandwidth', '') or item.get('显存带宽', ''))
    fp16 = _parse_flops(item.get('fp16_tflops', '') or item.get('FP16算力', ''))
    fp8 = _parse_flops(item.get('fp8_tflops', '') or item.get('FP8算力', ''))
    ic = _parse_bandwidth(item.get('interconnect', '') or item.get('互联带宽', ''))
    memType = item.get('memType', '') or item.get('显存类型', '') or item.get('memory_type', '')
    price = item.get('price', '') or item.get('参考价格', '') or ''
    try:
        price = int(price) if price else None
    except (ValueError, TypeError):
        price = None
    return {'name': name, 'vram': vram, 'bw': bw, 'fp16': fp16, 'fp8': fp8,
            'ic': ic, 'memType': memType, 'price': price, '_fromGlobal': True}


def _extract_gpu_params_from_global_hw(item):
    """从 global-hardware.json 条目中提取 GPU 参数"""
    name = item.get('name', '') or ''
    if not name:
        return None
    vram = _parse_vram([str(item.get(k, '')) for k in ['vram_gb', 'memory_gb', 'vram', 'memory']])
    bw = _parse_bandwidth(item.get('bandwidth_gbps', '') or item.get('memory_bandwidth', ''))
    fp16 = _parse_flops(item.get('fp16_tflops', '') or item.get('fp16', ''))
    fp8 = _parse_flops(item.get('fp8_tflops', '') or item.get('fp8', ''))
    ic = _parse_bandwidth(item.get('interconnect_gbps', ''))
    memType = item.get('memory_type', '') or item.get('memType', '') or item.get('显存类型', '')
    price = item.get('price_usd', '') or item.get('price', '')
    try:
        price = int(price) if price else None
    except (ValueError, TypeError):
        price = None
    return {'name': name, 'vram': vram, 'bw': bw, 'fp16': fp16, 'fp8': fp8,
            'ic': ic, 'memType': memType, 'price': price, '_fromGlobal': True}


# ============ 路由 ============

@gpu_lib_bp.route('/admin/api/gpu-lib')
def api_gpu_lib_list():
    search = request.args.get('search', '').lower()
    source = request.args.get('source', 'all')
    items = load_gpu_lib()
    if search:
        items = [h for h in items if search in h.get('name', '').lower()]
    if source == 'original':
        items = [h for h in items if not h.get('_fromGlobal') and not h.get('_fromGlobalV2')]
    elif source == 'global':
        items = [h for h in items if h.get('_fromGlobal') or h.get('_fromGlobalV2')]
    return jsonify({'hardware': items, 'total_all': len(load_gpu_lib())})


@gpu_lib_bp.route('/admin/api/gpu-lib', methods=['POST'])
def api_gpu_lib_create():
    data = request.json or {}
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'GPU型号不能为空'}), 400
    items = load_gpu_lib()
    if any(h.get('name') == name for h in items):
        return jsonify({'error': f'GPU "{name}" 已存在'}), 409
    entry = {'name': name}
    for k in ['bw', 'fp16', 'fp8', 'vram', 'ic', 'price']:
        v = data.get(k)
        if v is not None and v != '':
            try:
                entry[k] = float(v)
            except (ValueError, TypeError):
                entry[k] = None
        else:
            entry[k] = None
    entry['memType'] = data.get('memType', '')
    items.append(entry)
    save_gpu_lib(items)
    return jsonify({'success': True, 'entry': entry}), 201


@gpu_lib_bp.route('/admin/api/gpu-lib/<path:gpu_name>', methods=['PUT'])
def api_gpu_lib_update(gpu_name):
    data = request.json or {}
    items = load_gpu_lib()
    target = next((h for h in items if h.get('name') == gpu_name), None)
    if not target:
        return jsonify({'error': 'GPU 不存在'}), 404
    for k in ['name', 'memType']:
        if k in data:
            target[k] = data[k]
    for k in ['bw', 'fp16', 'fp8', 'vram', 'ic', 'price']:
        if k in data:
            v = data[k]
            if v is not None and v != '':
                try:
                    target[k] = float(v)
                except (ValueError, TypeError):
                    target[k] = None
            else:
                target[k] = None
    save_gpu_lib(items)
    return jsonify({'success': True})


@gpu_lib_bp.route('/admin/api/gpu-lib/<path:gpu_name>', methods=['DELETE'])
def api_gpu_lib_delete(gpu_name):
    items = load_gpu_lib()
    remaining = [h for h in items if h.get('name') != gpu_name]
    if len(remaining) == len(items):
        return jsonify({'error': 'GPU 不存在'}), 404
    save_gpu_lib(remaining)
    return jsonify({'success': True})


@gpu_lib_bp.route('/admin/api/gpu-lib/import-global', methods=['POST'])
def api_gpu_lib_import_global():
    body = request.json or {}
    source_type = body.get('source', 'ascend_nv')
    items = load_gpu_lib()
    existing_names = {h.get('name') for h in items}
    added = 0
    added_names = []
    skipped = 0

    if source_type == 'ascend_nv':
        for fname in ['hardware.json', 'nv-hardware.json']:
            src = load_json_cached(DATA_DIR / fname) or []
            for item in src:
                params = _extract_gpu_params(item)
                if params and params['name'] not in existing_names:
                    items.append(params)
                    existing_names.add(params['name'])
                    added += 1
                    added_names.append(params['name'])
                elif params:
                    skipped += 1
    elif source_type == 'global':
        src = load_json_cached(DATA_DIR / 'global-hardware.json') or []
        for item in src:
            params = _extract_gpu_params_from_global_hw(item)
            if params and params['name'] not in existing_names:
                items.append(params)
                existing_names.add(params['name'])
                added += 1
                added_names.append(params['name'])
            elif params:
                skipped += 1

    if added > 0:
        save_gpu_lib(items)
    return jsonify({
        'success': True,
        'added': added,
        'added_names': added_names,
        'skipped_existing': skipped,
        'total': len(items),
    })


@gpu_lib_bp.route('/admin/api/gpu-lib/export', methods=['POST'])
def api_gpu_lib_export():
    body = request.json or {}
    fmt = body.get('format', 'json')
    items = load_gpu_lib()
    if fmt == 'csv':
        header = 'name,bw,fp16,fp8,vram,memType,ic,price'
        rows = [header]
        for h in items:
            row = ','.join([
                str(h.get('name', '')),
                str(h.get('bw', '') or ''),
                str(h.get('fp16', '') or ''),
                str(h.get('fp8', '') or ''),
                str(h.get('vram', '') or ''),
                str(h.get('memType', '') or ''),
                str(h.get('ic', '') or ''),
                str(h.get('price', '') or ''),
            ])
            rows.append(row)
        return jsonify({'success': True, 'content': '\n'.join(rows), 'count': len(items)})
    else:
        import json
        return jsonify({'success': True, 'content': json.dumps(items, ensure_ascii=False, indent=2), 'count': len(items)})
