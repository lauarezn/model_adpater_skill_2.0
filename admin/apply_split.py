#!/usr/bin/env python3
"""
精确修改 server.py：一次性删除所有已提取模块 + 注册 Blueprint

方法：构建要保留的行集合，一次性写入新文件，避免行号偏移问题。

用法: cd /home/app/.jiuwenswarm/agent/workspace/code/model_adapater
       /usr/bin/python3.11 admin/apply_split.py
"""
import os, re, shutil

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(BASE_DIR, 'server.py')
COMMON_PY = os.path.join(BASE_DIR, 'admin/common.py')

# 备份
shutil.copy2(SERVER_PY, SERVER_PY + '.bak3')
print(f"Backup saved: {SERVER_PY}.bak3")

with open(SERVER_PY, 'r') as f:
    lines = f.readlines()

total_original = len(lines)
print(f"server.py: {total_original} lines")

# ============================================================
# 要删除的行范围（1-based inclusive）
# 这些行将替换为简短的注释
# ============================================================
REMOVALS = [
    (424,  542,   '# api_models 移至 admin/api_models_bp.py'),
    (543,  612,   '# api_homepage 移至 admin/api_homepage_bp.py'),
    (613,  702,   '# api_global_models 移至 admin/api_global_models_bp.py'),
    (703,  866,   '# api_hot_models 移至 admin/api_hot_models_bp.py'),
    (867,  1166,  '# api_global_detail 移至 admin/api_global_detail_bp.py'),
    (1167, 1323,  '# api_detail_spec 移至 admin/api_detail_spec_bp.py'),
    (1324, 1434,  '# api_hardware 移至 admin/api_hardware_bp.py'),
    (1435, 2136,  '# api_model_params 移至 admin/api_model_params_bp.py'),
    (2137, 2482,  '# api_train_models 移至 admin/api_train_models_bp.py'),
    (2483, 2787,  '# api_ascend_adapter 移至 admin/api_ascend_adapter_bp.py'),
    (2788, 2875,  '# api_benchmarks 移至 admin/api_benchmarks_bp.py'),
    (2876, 2955,  '# api_benchmark_detail 移至 admin/api_benchmark_detail_bp.py'),
    (3011, 4316,  '# api_quote 移至 admin/api_quote_bp.py'),
    (4317, 5454,  '# api_performance 移至 admin/api_performance_bp.py'),
    (5455, 7230,  '# api_compare 移至 admin/api_compare_bp.py'),
    (7330, 7407,  '# api_community 移至 admin/api_community_bp.py'),
    (7409, 7596,  '# api_presales 移至 admin/api_presales_bp.py'),
    (7597, total_original, '# api_end2end 移至 admin/api_end2end_bp.py'),
]

# 构建要保留的行范围
# 策略：遍历所有行，跳过在 REMOVALS 中的行范围
new_lines = []
removal_idx = 0  # 当前处理的删除区间

# 先把 REMOVALS 转换为 (start-1, end) 0-based 半开区间
removal_ranges = [(s-1, e) for s, e, _ in REMOVALS]

for i in range(total_original):
    # 检查当前行 i 是否在任何删除区间内
    in_removal = False
    replaced_by = None
    for s, e, comment in REMOVALS:
        if s-1 <= i < e:  # 0-based
            in_removal = True
            replaced_by = comment
            break
    
    if in_removal:
        # 只在区间第一行输出注释
        if i == s-1:
            new_lines.append(replaced_by + '\n')
        # 跳过后续行
        continue
    
    new_lines.append(lines[i])

print(f"After removal: {len(new_lines)} lines (removed {total_original - len(new_lines)})")

# ============================================================
# 添加 Blueprint 导入和注册
# ============================================================
ALL_BPS = [
    'api_models', 'api_homepage', 'api_global_models', 'api_hot_models',
    'api_global_detail', 'api_detail_spec', 'api_hardware', 'api_model_params',
    'api_train_models', 'api_ascend_adapter', 'api_benchmarks',
    'api_benchmark_detail', 'api_community', 'api_quote', 'api_performance',
    'api_compare', 'api_presales', 'api_end2end',
]

# 找到插入位置：在 'ADMIN_TOKEN = os.environ' 行之前
insert_at = None
for i, l in enumerate(new_lines):
    if 'ADMIN_TOKEN = os.environ.get' in l and "'ADMIN_TOKEN'" in l:
        insert_at = i
        break

if insert_at is None:
    print("ERROR: Cannot find ADMIN_TOKEN line!")
    exit(1)

# 构造插入代码
insert_code = ['\n']
for bp in ALL_BPS:
    insert_code.append(f'from admin.{bp}_bp import {bp}_bp\n')
insert_code.append('\n')
for bp in ALL_BPS:
    insert_code.append(f'app.register_blueprint({bp}_bp)\n')
insert_code.append('\n')

new_lines[insert_at:insert_at] = insert_code
print(f"Added {len(ALL_BPS)} imports and registrations")

# ============================================================
# 写回
# ============================================================
with open(SERVER_PY, 'w') as f:
    f.writelines(new_lines)

print(f"\nFinal server.py: {len(new_lines)} lines")
print("Done! Run syntax check now.")
