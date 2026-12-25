"""Executable SwarmFlow workflow for ascend-presales-quote-swarm.

Standalone Python workflow module: META + JSON Schema literals +
explicit swarmflow primitive imports + async def run(args).

Deterministic by design: the service catalog and unit price are passed in via
args, and all pricing is computed here in Python. No filesystem access, no
clock, no randomness.
"""
import json
import re
from string import Template

from swarmflow import agent, log, phase

META = {
    "name": "ascend-presales-quote-swarm",
    "description": "3-role sequential quote pipeline with deterministic pricing and an audit gate.",
    "whenToUse": "When a presales engineer needs an auditable Ascend AI enablement service quote from a raw customer requirement.",
    "phases": [
        {"title": "需求结构化", "detail": "把客户原文抽成带证据的槽位表，标出缺口与待确认问题"},
        {"title": "方案与选码", "detail": "撰写技术方案，并只从服务目录中挑选服务编码"},
        {"title": "确定性计价", "detail": "按人天乘单价生成明细与合计，不经过大模型"},
        {"title": "审核与回退", "detail": "审核编码、必选项与金额一致性，不通过则回退重做"},
        {"title": "汇总", "detail": "组装最终报价评审报告与状态"},
    ],
}

SLOT_SCHEMA = {
    "type": "object",
    "properties": {
        "slots": {"type": "object"},
        "gaps": {"type": "array"},
        "questions": {"type": "array"},
        "analysis": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "scope": {"type": "string"},
                "constraints": {"type": "string"},
                "risks": {"type": "string"},
            },
        },
    },
}

ARCHITECT_SCHEMA = {
    "type": "object",
    "properties": {
        "plan": {"type": "string"},
        "codes": {"type": "array"},
        "reasons": {"type": "array"},
        "details": {"type": "array"},
        "uncovered": {"type": "array"},
    },
}

AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "checklist": {"type": "array"},
        "issues": {"type": "array"},
        "verdict": {"type": "string"},
    },
}

# 七个必填槽位：缺失时必须显式标 UNKNOWN，不允许静默跳过
SLOT_KEYS = (
    "business_scenario",
    "target_model",
    "compute_scale",
    "deploy_env",
    "supporting_needs",
    "delivery_time",
    "constraints",
)

# 必选评估项规则：关键词命中时，编码必须出现在选码结果中
MANDATORY_RULES = (
    (("部署", "推理"), ("45SC0115",)),
    (("环境", "搭建"), ("45SC0112",)),
    (("迁移",), ("42SC0121",)),
)

# 轻量版裁剪提示词 — 在完整版编码基础上筛选出预算受限版本
LITE_PROMPT = Template(
    """你是昇腾AI使能服务的成本优化顾问。

客户原始需求：
$requirement

完整版已选中的服务编码（含人天）：
$catalog_text

策略：保留必选评估项和核心交付项，去掉附加值高/可延后/可后续补充的服务。
只输出一个 JSON 对象，不要输出其他文字。
{"lite_codes": ["服务编码1", "服务编码2"], "summary": "轻量版说明（100字内）"}

要求：
1. lite_codes 必须是完整版编码的子集，且不能为空。
2. 目录中标有"必选"的服务编码必须保留。
3. 赋能类（名称含"赋能"）优先裁剪，可改为内部自学或后期采购。
4. 不要编造目录中不存在的服务或编码。
"""
)

# 多机组网规则：2 台走双机组网，3 台及以上或集群/多机描述走多机组网
CLUSTER_DUAL_CODE = "45SC0121"
CLUSTER_MULTI_CODE = "45SC0122"
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_CLUSTER_KEYWORDS = ("集群", "多机", "多台", "组网", "跨交换机", "双机")


def scale_required_codes(text):
    """Return (codes, reason) when compute scale implies multi-node networking.

    Triggers on an explicit count (2 台 / 两台 / 3 个节点 ...) or cluster wording.
    A "2 台交换机" mention is ignored because it is not compute scale.
    """
    text = str(text or "")
    counts = []
    for match in re.finditer(r'(\d+|[一二两三四五六七八九十])\s*(?:台|节点|服务器|机)', text):
        if "交换机" in text[match.end():match.end() + 3]:
            continue
        raw = match.group(1)
        counts.append(int(raw) if raw.isdigit() else _CN_DIGITS.get(raw, 0))
    count = max(counts) if counts else 0
    if "双机" in text and count < 2:
        count = 2
    clusterish = any(word in text for word in _CLUSTER_KEYWORDS)
    if count < 2 and not clusterish:
        return [], ""
    if count == 2:
        return [CLUSTER_DUAL_CODE], "算力规模为 2 台，需双机组网"
    if count >= 3:
        return [CLUSTER_MULTI_CODE], "算力规模为 %d 台，需多机组网" % count
    return [CLUSTER_MULTI_CODE], "需求涉及集群/多机部署，需多机组网"

ANALYST_PROMPT = Template(
    """你是昇腾 AI 使能服务售前流程中的需求分析师。

客户需求原文：
$requirement

服务目录仅用于理解服务边界，本阶段不要选择任何服务：
$catalog_text

只输出一个 JSON 对象，不要输出其他文字。格式：
{
  "slots": {
    "business_scenario": {"value": "...", "evidence": "..."},
    "target_model": {"value": "...", "evidence": "..."},
    "compute_scale": {"value": "...", "evidence": "..."},
    "deploy_env": {"value": "...", "evidence": "..."},
    "supporting_needs": {"value": "...", "evidence": "..."},
    "delivery_time": {"value": "...", "evidence": "..."},
    "constraints": {"value": "...", "evidence": "..."}
  },
  "gaps": [{"type": "GAP", "slot": "字段名", "detail": "说明"}],
  "questions": ["客户能直接回答的问题"],
  "analysis": {
    "summary": "一句话说明客户要做什么、目标是什么",
    "scope": "本次需求覆盖的范围与边界",
    "constraints": "关键约束：环境、时间、合规、验收方式等",
    "risks": "信息缺口对报价与交付的风险"
  }
}

规则：
1. 每个槽位必须有 value；原文没有的写 UNKNOWN，并放入 gaps。
2. 每个非 UNKNOWN 的槽位必须有 evidence，且 evidence 引用客户原文。
3. 不要推荐服务、不要写方案、不要估算人天或金额。
4. questions 最多 8 条，按对报价的影响排序。
5. analysis 必须基于原文与槽位，用客户能看懂的语言；信息不足时写进 risks，不要编造。
6. analysis 每项不超过 120 字，不复述 UNKNOWN 清单，不出现服务编码、人天或金额。
"""
)

ARCHITECT_PROMPT = Template(
    """你是昇腾 AI 使能服务售前流程中的方案与选码专家。

需求槽位表：
$slots_json

服务目录（唯一合法编码来源）：
$catalog_text

上一轮审核意见（首轮为“无”）：
$feedback

只输出一个 JSON 对象，不要输出其他文字。格式：
{
  "plan": "技术方案 markdown，含需求理解/总体架构/模型选型与理由/部署与实施步骤/服务项说明",
  "codes": ["服务编码"],
  "reasons": [{"code": "服务编码", "slot": "对应槽位", "reason": "选择理由"}],
  "details": [{"code": "服务编码", "implementation": "结合本项目的实施内容说明", "deliverables": ["交付物1", "交付物2"]}],
  "uncovered": ["未覆盖的槽位或 UNKNOWN 项"]
}

规则：
1. codes 只能使用目录中存在的编码，每个编码都要有 reasons 映射。
2. 涉及模型部署需包含 45SC0115，环境搭建需包含 45SC0112，模型迁移评估需包含 42SC0121（若目录存在）。
3. 不要输出人天合计、单价或金额。
4. 若提供了审核意见，逐条修复后重新输出完整方案。
5. details 必须覆盖 codes 中每个编码：implementation 写清本项目具体实施动作，deliverables 至少 1 项且可验收；不得与目录基线冲突。
6. 算力规模达到 2 台服务器/节点（含 A2、A3、650、850 等）时，必须包含双机组网 45SC0121；3 台及以上或跨交换机/集群部署时，必须包含多机跨交换机组网 45SC0122；多机场景建议同时评估 45SC0123 集群验证。
"""
)

AUDITOR_PROMPT = Template(
    """你是昇腾 AI 使能服务售前流程中的报价审核专家。

原始需求：
$requirement

需求槽位表：
$slots_json

技术方案：
$plan

服务编码：
$codes_json

计价明细（由确定性函数生成）：
$items_json

服务目录：
$catalog_text

只输出一个 JSON 对象，不要输出其他文字。格式：
{
  "checklist": [{"item": "检查项", "result": "PASS", "evidence": "证据"}],
  "issues": [{"severity": "BLOCKER", "detail": "问题", "evidence": "证据", "fix": "修复方向"}],
  "verdict": "PASS"
}

规则：
1. 检查编码是否都在目录、必选项是否齐全、明细与编码是否一一对应、金额是否等于人天乘单价、方案承诺是否都有条目。
2. 检查服务项重复与超范围：同一项工作被多个编码重复覆盖（例如赋能类与实施类重复承担同一交付），或某个编码找不到需求原文依据，必须标记。重复计费类问题为 BLOCKER，无依据的超范围为 MAJOR。
3. 存在任一 BLOCKER 时 verdict 必须是 KICKBACK。
4. 核对每条明细的实施内容与交付物是否与方案一致、是否具体可验收；缺失或空泛为 MAJOR。
5. 每条问题必须有证据；没有问题也要列出已核对项。
6. 不要改方案、不要改金额、不要重新选型。
"""
)


def extract_json(text, fallback=None):
    """Extract the first JSON object from an LLM response."""
    fallback_value = {} if fallback is None else fallback
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        return fallback_value
    text = text.strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else fallback_value
    except (json.JSONDecodeError, ValueError):
        pass
    depth = 0
    start = None
    in_string = False
    escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        if ch == '{':
            if depth == 0:
                start = i
            depth += 1
        elif ch == '}' and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    parsed = json.loads(text[start:i + 1])
                    return parsed if isinstance(parsed, dict) else fallback_value
                except (json.JSONDecodeError, ValueError):
                    start = None
    return fallback_value


def safe_get(obj, key, default=""):
    """Safely get a key from an agent result."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return default


def parse_args(args):
    """Normalize args to dict. Swarmflow may pass JSON string or dict."""
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            return json.loads(args) if args.strip() else {}
        except json.JSONDecodeError:
            return {}
    return {}


def as_list(value):
    """Coerce an LLM field to a list without iterating over string characters."""
    if isinstance(value, list):
        return value
    if value is None or value == "":
        return []
    return [value]


def emit_phase_summary(name, lines, detail=""):
    """Emit a structured phase summary through log().

    The server shim parses the marker and attaches the lines to the phase card,
    so the run panel can show what each phase actually produced. `detail` is a
    longer analysis block rendered separately from the compact card lines.
    """
    cleaned = [str(x).strip() for x in lines if str(x).strip()]
    payload = {"phase": name, "lines": cleaned}
    if detail:
        payload["detail"] = str(detail).strip()
    if cleaned or detail:
        log("PHASE_SUMMARY::" + json.dumps(payload, ensure_ascii=False))


def build_catalog_text(catalog):
    """Render the catalog for prompts. Pure formatting, no I/O."""
    lines = []
    for item in catalog:
        lines.append("[" + str(item.get("code", "")) + "] " + str(item.get("name", ""))
                     + "（" + str(item.get("days", "")) + "人天）")
    return "\n".join(lines)


def catalog_index(catalog):
    """Map code to catalog entry."""
    index = {}
    for item in catalog:
        code = str(item.get("code", "")).strip()
        if code:
            index[code] = item
    return index


def gate_slots(slot_result):
    """Gate 1: every slot is filled or explicitly UNKNOWN, with evidence."""
    errors = []
    slots = safe_get(slot_result, "slots", {})
    if not isinstance(slots, dict) or not slots:
        return ["槽位表为空或不是对象"]
    for key in SLOT_KEYS:
        entry = slots.get(key)
        if isinstance(entry, dict):
            value = str(entry.get("value", "")).strip()
            evidence = str(entry.get("evidence", "")).strip()
        elif entry is None:
            value, evidence = "", ""
        else:
            value, evidence = str(entry).strip(), ""
        if not value:
            errors.append("槽位 " + key + " 缺失，必须填值或标 UNKNOWN")
            continue
        if value.upper() not in ("UNKNOWN", "CONFLICT") and not evidence:
            errors.append("槽位 " + key + " 缺少原文证据")
    questions = safe_get(slot_result, "questions", [])
    if isinstance(questions, list) and len(questions) > 8:
        errors.append("待确认问题超过 8 条，需要收敛")
    return errors


def gate_codes(codes, index, requirement, slot_result, reasons=None):
    """Gate 2: codes exist in catalog, are non-empty, cover mandatory items,
    and every code maps to a known non-UNKNOWN requirement slot."""
    errors = []
    if not isinstance(codes, list) or not codes:
        return ["未选出任何服务编码"]
    normalized = []
    for code in codes:
        text = str(code).strip()
        if not text:
            continue
        if text not in index:
            errors.append("编码 " + text + " 不在服务目录中")
        elif text not in normalized:
            normalized.append(text)
    if not normalized:
        errors.append("过滤后没有可用的目录内编码")

    slots = slot_result if isinstance(slot_result, dict) else {}
    if isinstance(slots.get("slots"), dict):
        slots = slots["slots"]
    reason_slots = {}
    for entry in as_list(reasons):
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("code", "")).strip()
        slot = str(entry.get("slot", "")).strip()
        reason = str(entry.get("reason", "")).strip()
        if code and slot and reason:
            reason_slots[code] = slot
    for code in normalized:
        slot = reason_slots.get(code)
        if not slot:
            errors.append("编码 " + code + " 缺少槽位映射理由")
            continue
        slot_tokens = [token for token in re.split(r"[/、,，;；\s]+", slot) if token]
        valid_slots = [token for token in slot_tokens if token in SLOT_KEYS]
        if not valid_slots:
            errors.append("编码 " + code + " 映射到未知槽位 " + slot)
            continue
        confirmed = []
        for token in valid_slots:
            entry = slots.get(token)
            value = entry.get("value", "") if isinstance(entry, dict) else entry
            if value and str(value).strip().upper() not in ("UNKNOWN", "CONFLICT"):
                confirmed.append(token)
        if not confirmed:
            errors.append("编码 " + code + " 依赖的槽位 " + slot + " 没有确定事实")

    slot_text = json.dumps(slot_result, ensure_ascii=False)
    probe = requirement + " " + slot_text
    for keywords, required_codes in MANDATORY_RULES:
        if any(keyword in probe for keyword in keywords):
            for code in required_codes:
                if code in index and code not in normalized:
                    errors.append("需求命中必选规则，缺少编码 " + code)

    scale_codes, scale_reason = scale_required_codes(probe)
    for code in scale_codes:
        if code in index and code not in normalized:
            errors.append(scale_reason + "，缺少编码 " + code)
    return errors


def build_priced_items(codes, index, price_per_day, details=None):
    """Gate 3 input: deterministic pricing + item scope/deliverables.

    Catalog scope/deliverables are the authoritative baseline; the architect's
    project-specific details may enrich them but never override the catalog when
    a field is empty.
    """
    detail_map = {}
    for entry in as_list(details):
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("code", "")).strip()
        if not code:
            continue
        deliverables = entry.get("deliverables") or []
        if isinstance(deliverables, str):
            deliverables = [deliverables]
        detail_map[code] = {
            "implementation": str(entry.get("implementation", "")).strip(),
            "deliverables": [str(x).strip() for x in deliverables if str(x).strip()],
        }

    items = []
    for code in codes:
        entry = index.get(code)
        if entry is None:
            continue
        days = int(entry.get("days", 0) or 0)
        name = str(entry.get("name", ""))
        base_deliverables = entry.get("deliverables") or []
        if isinstance(base_deliverables, str):
            base_deliverables = [base_deliverables]
        base_deliverables = [str(x).strip() for x in base_deliverables if str(x).strip()]
        detail = detail_map.get(code, {})
        items.append({
            "code": code,
            "name": name,
            "days": days,
            "price_per_day": price_per_day,
            "amount": days * price_per_day,
            "implementation": detail.get("implementation")
                              or str(entry.get("scope", "")).strip()
                              or ("完成" + name + "相关的实施工作。"),
            "deliverables": detail.get("deliverables") or base_deliverables
                            or [name + "交付记录"],
        })
    total_days = sum(item["days"] for item in items)
    total_amount = sum(item["amount"] for item in items)
    return items, total_days, total_amount


def gate_pricing(items, codes, price_per_day):
    """Gate 3: items match codes and every amount is days times unit price."""
    errors = []
    if not items:
        return ["计价明细为空"]
    if len(items) != len(codes):
        errors.append("明细行数与编码数不一致")
    for item in items:
        expected = int(item.get("days", 0)) * price_per_day
        if int(item.get("amount", -1)) != expected:
            errors.append("编码 " + str(item.get("code", "")) + " 金额不等于人天乘单价")
        if not str(item.get("implementation", "")).strip():
            errors.append("编码 " + str(item.get("code", "")) + " 缺少实施内容说明")
        if not item.get("deliverables"):
            errors.append("编码 " + str(item.get("code", "")) + " 缺少交付物")
    total = sum(int(item.get("amount", 0)) for item in items)
    if total != sum(int(item.get("days", 0)) * price_per_day for item in items):
        errors.append("合计不等于各行金额之和")
    return errors


def gate_audit(audit_result):
    """Gate 4: verdict is PASS or KICKBACK; KICKBACK must carry a BLOCKER."""
    verdict = str(safe_get(audit_result, "verdict", "")).strip().upper()
    if verdict not in ("PASS", "KICKBACK"):
        return ["审核结论必须是 PASS 或 KICKBACK"], verdict
    issues = safe_get(audit_result, "issues", [])
    blockers = []
    if isinstance(issues, list):
        for issue in issues:
            if isinstance(issue, dict):
                severity = str(issue.get("severity", "")).strip().upper()
                if severity == "BLOCKER":
                    blockers.append(issue)
    major = []
    if isinstance(issues, list):
        for issue in issues:
            if isinstance(issue, dict):
                if str(issue.get("severity", "")).strip().upper() == "MAJOR":
                    major.append(issue)
    if verdict == "KICKBACK" and not blockers and not major:
        return ["KICKBACK 必须至少包含一条 BLOCKER 或 MAJOR"], verdict
    if verdict == "PASS" and blockers:
        return ["存在 BLOCKER 却给出 PASS"], verdict
    return [], verdict


def cn_upper_amount(num):
    """Convert an integer amount to Chinese uppercase RMB."""
    units = ("", "拾", "佰", "仟", "万", "拾", "佰", "仟", "亿")
    digits = "零壹贰叁肆伍陆柒捌玖"
    value = int(round(num))
    if value == 0:
        return "零元整"
    parts = []
    for unit, chunk in (("亿", value // 100000000),
                        ("万", (value % 100000000) // 10000),
                        ("", value % 10000)):
        if not chunk:
            continue
        text = ""
        zero_seen = False
        for pos in range(3, -1, -1):
            digit = (chunk // (10 ** pos)) % 10
            if digit == 0:
                zero_seen = True
            else:
                if zero_seen and text:
                    text += "零"
                zero_seen = False
                text += digits[digit] + ("", "拾", "佰", "仟")[pos]
        parts.append(text + unit)
    return "".join(parts) + "元整"


async def run(args):
    """Execute the workflow and return a JSON-serializable result."""
    args = parse_args(args)

    requirement = str(args.get("requirement", "")).strip()
    customer = str(args.get("customer", "")).strip()
    catalog = args.get("service_catalog") or []
    price_per_day = int(args.get("price_per_day", 6000) or 6000)
    max_audit_rounds = int(args.get("max_audit_rounds", 2) or 2)
    index = catalog_index(catalog)
    catalog_text = build_catalog_text(catalog)

    result = {
        "status": "degraded",
        "customer": customer,
        "requirement": requirement,
        "slots": {},
        "analysis": {},
        "gaps": [],
        "questions": [],
        "plan": "",
        "codes": [],
        "items": [],
        "total_days": 0,
        "total_amount": 0,
        "total_amount_cn": "",
        "lite_items": [],
        "lite_days": 0,
        "lite_amount": 0,
        "lite_amount_cn": "",
        "price_per_day": price_per_day,
        "audit": {},
        "audit_rounds": 0,
        "gates": {},
    }

    if not requirement:
        result["error"] = "缺少客户需求"
        return result

    phase("需求结构化")
    log("需求结构化：抽取槽位并检查证据")
    slot_result = {}
    slot_errors = ["尚未执行"]
    feedback = "无"
    for attempt in range(2):
        prompt = ANALYST_PROMPT.substitute(
            requirement=requirement,
            catalog_text=catalog_text,
        )
        if attempt:
            prompt = prompt + "\n上次输出未通过门禁：\n" + "\n".join(slot_errors) + "\n请修正后重新输出。"
        try:
            raw = await agent(prompt, label="requirement-analyst", phase="需求结构化",
                              schema=SLOT_SCHEMA)
        except Exception as exc:
            log("需求分析师调用失败：" + type(exc).__name__)
            raw = None
        slot_result = extract_json(raw, fallback={})
        slot_errors = gate_slots(slot_result)
        if not slot_errors:
            break
        log("需求结构化门禁未通过，重试一次：" + "；".join(slot_errors))
    result["slots"] = safe_get(slot_result, "slots", {})
    result["gaps"] = as_list(safe_get(slot_result, "gaps", []))
    result["questions"] = as_list(safe_get(slot_result, "questions", []))
    analysis = safe_get(slot_result, "analysis", {})
    result["analysis"] = analysis if isinstance(analysis, dict) else {}
    result["gates"]["slots"] = {"passed": not slot_errors, "errors": slot_errors}

    confirmed = []
    for key in SLOT_KEYS:
        entry = result["slots"].get(key)
        value = entry.get("value") if isinstance(entry, dict) else entry
        value = str(value or "").strip()
        if value and value.upper() not in ("UNKNOWN", "CONFLICT"):
            confirmed.append(key + "=" + value)
    analysis_detail = []
    for key, label in (("summary", "需求概述"), ("scope", "范围与边界"),
                       ("constraints", "关键约束"), ("risks", "报价风险")):
        value = str(result["analysis"].get(key, "")).strip()
        if value:
            analysis_detail.append(label + "：" + value)
    emit_phase_summary("需求结构化", [
        "已确认 %d/%d 个槽位" % (len(confirmed), len(SLOT_KEYS)),
        ("关键信息：" + "；".join(confirmed[:3])) if confirmed else "关键信息均待确认",
        ("待确认问题 %d 条" % len(result["questions"])) if result["questions"]
        else "无待确认问题",
        ("槽位门禁未通过：" + "；".join(slot_errors)) if slot_errors else "槽位门禁通过",
    ], detail="\n".join(analysis_detail))

    phase("方案与选码")
    log("方案与选码：生成技术方案并挑选目录内编码")
    architect_result = {}
    code_errors = ["尚未执行"]
    for attempt in range(2):
        prompt = ARCHITECT_PROMPT.substitute(
            slots_json=json.dumps(result["slots"], ensure_ascii=False),
            catalog_text=catalog_text,
            feedback=feedback,
        )
        if attempt:
            prompt = prompt + "\n上次选码门禁未通过：\n" + "\n".join(code_errors) + "\n请修正后重新输出。"
        try:
            raw = await agent(prompt, label="solution-architect", phase="方案与选码",
                              schema=ARCHITECT_SCHEMA)
        except Exception as exc:
            log("方案角色调用失败：" + type(exc).__name__)
            raw = None
        architect_result = extract_json(raw, fallback={})
        codes = [str(c).strip() for c in as_list(safe_get(architect_result, "codes", []))]
        code_errors = gate_codes(codes, index, requirement, result["slots"],
                                 safe_get(architect_result, "reasons", []))
        if not code_errors:
            break
        log("选码门禁未通过，重试一次：" + "；".join(code_errors))

    codes = [str(c).strip() for c in as_list(safe_get(architect_result, "codes", []))]
    codes = [c for c in codes if c in index]
    plan = str(safe_get(architect_result, "plan", ""))
    result["plan"] = plan
    result["codes"] = codes
    result["architect_reasons"] = as_list(safe_get(architect_result, "reasons", []))
    result["uncovered"] = as_list(safe_get(architect_result, "uncovered", []))
    result["gates"]["codes"] = {"passed": not code_errors, "errors": code_errors}

    chosen_names = [str(index[c].get("name", "")) for c in codes]
    scale_codes, scale_reason = scale_required_codes(
        requirement + " " + json.dumps(result["slots"], ensure_ascii=False))
    scale_line = "规模规则：%s（%s）" % (scale_reason, "、".join(scale_codes)) if scale_codes else ""
    emit_phase_summary("方案与选码", [
        "选用服务 %d 项：%s" % (len(codes), "、".join(chosen_names[:4])
                                + ("…" if len(chosen_names) > 4 else "")),
        ("未覆盖需求 %d 项" % len(result["uncovered"])) if result["uncovered"]
        else "需求已全部覆盖",
        scale_line,
        ("选码门禁未通过：" + "；".join(code_errors)) if code_errors else "选码门禁通过",
    ])

    phase("确定性计价")
    log("确定性计价：按人天乘单价生成明细")
    items, total_days, total_amount = build_priced_items(
        codes, index, price_per_day, safe_get(architect_result, "details", []))
    pricing_errors = gate_pricing(items, codes, price_per_day)
    result["items"] = items
    result["total_days"] = total_days
    result["total_amount"] = total_amount
    result["total_amount_cn"] = cn_upper_amount(total_amount)
    result["gates"]["pricing"] = {"passed": not pricing_errors, "errors": pricing_errors}

    emit_phase_summary("确定性计价", [
        "明细 %d 项，合计 %d 人天" % (len(items), total_days),
        "金额 ¥%s（单价 ¥%s/人天）" % (format(total_amount, ","), format(price_per_day, ",")),
        ("计价门禁未通过：" + "；".join(pricing_errors)) if pricing_errors
        else "计价门禁通过",
    ])

    phase("审核与回退")
    log("审核与回退：核对编码、必选项与金额，不通过则回退方案")
    audit_result = {}
    audit_errors = ["尚未执行"]
    audit_verdict = "KICKBACK"
    audit_round = 0
    rework_count = 0
    for audit_round in range(max_audit_rounds + 1):
        prompt = AUDITOR_PROMPT.substitute(
            requirement=requirement,
            slots_json=json.dumps(result["slots"], ensure_ascii=False),
            plan=result["plan"],
            codes_json=json.dumps(result["codes"], ensure_ascii=False),
            items_json=json.dumps(result["items"], ensure_ascii=False),
            catalog_text=catalog_text,
        )
        try:
            raw = await agent(prompt, label="quote-auditor", phase="审核与回退",
                              schema=AUDIT_SCHEMA)
        except Exception as exc:
            log("审核角色调用失败：" + type(exc).__name__)
            raw = None
        audit_result = extract_json(raw, fallback={})
        audit_errors, audit_verdict = gate_audit(audit_result)
        if not audit_errors and audit_verdict == "PASS":
            break

        if audit_round >= max_audit_rounds:
            log("审核回退次数用尽，转人工复核")
            break

        feedback = json.dumps(as_list(safe_get(audit_result, "issues", [])), ensure_ascii=False)
        log("审核未通过，回退方案角色重做：第 " + str(audit_round + 1) + " 次")
        rework_prompt = ARCHITECT_PROMPT.substitute(
            slots_json=json.dumps(result["slots"], ensure_ascii=False),
            catalog_text=catalog_text,
            feedback=feedback,
        )
        try:
            rework_raw = await agent(rework_prompt, label="solution-architect-rework",
                                     phase="审核与回退", schema=ARCHITECT_SCHEMA)
        except Exception as exc:
            log("方案回退调用失败：" + type(exc).__name__)
            rework_raw = None
        rework = extract_json(rework_raw, fallback={})
        new_codes = [str(c).strip() for c in as_list(safe_get(rework, "codes", []))]
        new_errors = gate_codes(new_codes, index, requirement, result["slots"],
                                safe_get(rework, "reasons", []))
        if new_errors:
            log("回退选码仍未通过：" + "；".join(new_errors))
            if rework_raw is None:
                log("回退未产出结果，终止审核循环并转人工复核")
                break
            continue
        result["plan"] = str(safe_get(rework, "plan", ""))
        result["codes"] = [c for c in new_codes if c in index]
        result["architect_reasons"] = as_list(safe_get(rework, "reasons", []))
        result["uncovered"] = as_list(safe_get(rework, "uncovered", []))
        result["gates"]["codes"] = {"passed": True, "errors": []}
        rework_count += 1
        items, total_days, total_amount = build_priced_items(
            result["codes"], index, price_per_day, safe_get(rework, "details", []))
        pricing_errors = gate_pricing(items, result["codes"], price_per_day)
        result["items"] = items
        result["total_days"] = total_days
        result["total_amount"] = total_amount
        result["total_amount_cn"] = cn_upper_amount(total_amount)
        result["gates"]["pricing"] = {"passed": not pricing_errors, "errors": pricing_errors}

    result["audit"] = audit_result
    result["audit_rounds"] = audit_round + 1
    result["gates"]["audit"] = {"passed": not audit_errors, "errors": audit_errors,
                                "verdict": audit_verdict}

    checklist = as_list(safe_get(audit_result, "checklist", []))
    issues = as_list(safe_get(audit_result, "issues", []))
    issue_brief = "；".join(
        str(i.get("item") or i.get("detail") or i)[:40] if isinstance(i, dict) else str(i)[:40]
        for i in issues[:2])
    if rework_count:
        # 回退重做过，计价卡片用最终明细覆盖，避免展示旧金额
        emit_phase_summary("确定性计价", [
            "明细 %d 项，合计 %d 人天（审核回退后重算）" % (
                len(result["items"]), result["total_days"]),
            "金额 ¥%s（单价 ¥%s/人天）" % (
                format(result["total_amount"], ","), format(price_per_day, ",")),
            "计价门禁通过" if result["gates"]["pricing"].get("passed") else "计价门禁未通过",
        ])
    emit_phase_summary("审核与回退", [
        "审核结论 %s，共 %d 轮" % (audit_verdict, audit_round + 1),
        "检查项 %d 项，问题 %d 条" % (len(checklist), len(issues)),
        ("回退重做 %d 次，最终方案 %d 项 / %d 人天" % (
            rework_count, len(result["items"]), result["total_days"]))
        if rework_count else "无回退，方案未变更",
        ("主要问题：" + issue_brief) if issue_brief else "未发现阻断问题",
    ])

    # 轻量版：在最终 codes 基础上裁剪（预算不足场景）
    final_codes = list(result["codes"])
    if final_codes:
        lite_lines = []
        for code in final_codes:
            s = index.get(code)
            if s:
                lite_lines.append(f"[{s['code']}] {s['name']}（{s['days']}人天）")
        lite_prompt = LITE_PROMPT.substitute(
            requirement=requirement,
            catalog_text="\n".join(lite_lines),
        )
        lite_raw = None
        try:
            lite_raw = await agent(lite_prompt, label="cost-optimizer",
                                   phase="审核与回退", schema={
                                       "type": "object",
                                       "properties": {
                                           "lite_codes": {"type": "array"},
                                           "summary": {"type": "string"},
                                       },
                                   })
        except Exception as exc:
            log("轻量版裁剪调用失败：" + type(exc).__name__)
        if lite_raw:
            lite_obj = extract_json(lite_raw, fallback={})
            if isinstance(lite_obj, dict):
                lcodes = [str(c).strip() for c in (lite_obj.get("lite_codes") or [])
                          if str(c).strip() and c in index]
                # 保留"必选"
                for s in catalog:
                    if "必选" in s.get("name", "") and s["code"] in final_codes:
                        if s["code"] not in lcodes:
                            lcodes.append(s["code"])
                if lcodes:
                    lite_items, lite_days, lite_amount = build_priced_items(
                        lcodes, index, price_per_day, [])
                    result["lite_items"] = lite_items
                    result["lite_days"] = lite_days
                    result["lite_amount"] = lite_amount
                    result["lite_amount_cn"] = cn_upper_amount(lite_amount)
                    result["lite_codes"] = lcodes
                    result["lite_summary"] = str(lite_obj.get("summary", "") or "").strip()
                else:
                    log("轻量版裁剪结果为空，跳过")

    phase("汇总")
    log("汇总：组装报价评审报告")
    all_gates_passed = all(
        bool(result["gates"].get(name, {}).get("passed"))
        for name in ("slots", "codes", "pricing", "audit")
    )
    if all_gates_passed and audit_verdict == "PASS":
        result["status"] = "complete"
    elif audit_verdict == "PASS":
        result["status"] = "degraded"
    else:
        result["status"] = "human_review"

    emit_phase_summary("汇总", [
        "流程状态 %s" % result["status"],
        "完整版 %d 项 / %d 人天 / ¥%s" % (
            len(result["items"]), result["total_days"],
            format(result["total_amount"], ",")),
        ("轻量版 %d 项 / %d 人天 / ¥%s" % (
            len(result["lite_items"]), result["lite_days"],
            format(result["lite_amount"], ","))) if result.get("lite_amount")
        else "轻量版未生成",
        "大写：" + result["total_amount_cn"],
    ])
    return result
