#!/usr/bin/env python3
"""
辅助脚本：将 server.py 中的 admin API 路由按模块拆分为独立的 Blueprint 文件。

使用方法：
  cd /home/app/.jiuwenswarm/agent/workspace/code/model_adapater
  /usr/bin/python3.11 admin/split_helper.py

这个脚本会读取 server.py 中的代码段，为每个模块创建 Blueprint 文件，
然后更新 server.py，把被提取的代码替换为 import 语句。
"""
import os, sys, re

BASE_DIR = '/home/app/.jiuwenswarm/agent/workspace/code/model_adapater'
SERVER_PY = os.path.join(BASE_DIR, 'server.py')

# 读取 server.py
with open(SERVER_PY, 'r') as f:
    lines = f.readlines()

# 定义每个模块的拆分信息
# (模块名, 包含标记的开始行内容, 包含标记的结束行内容, 路由前缀, 额外引用)
# 使用行内容标记来定位代码块
MODULES = []

# ===== 1. calc (Token 计算器) =====
# _load_calc_engine, api_calc_token, api_calc_hw
# Start: "def _load_calc_engine(rel_module):"
# End: last route before next section
# The calc section starts with _load_calc_engine and ends before "# ============ 全球AI模型参数库"
# Actually calc is embedded inside model-params section. Let me check more carefully.

# Let me just print the line ranges first.
print("Server.py line count:", len(lines))
for i, l in enumerate(lines, 1):
    if i < 1500 or i > 1700:
        continue
    print(f"{i:5d}: {l.rstrip()[:120]}")
