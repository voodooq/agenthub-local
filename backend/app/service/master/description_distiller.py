"""
能力市场展示简介自然语言提炼器（DescriptionDistiller）。
职责：
1. 将原始 Prompt、Markdown 口径文档、SQL 规范或工具配置提炼为简洁可读的自然语言介绍，供能力市场卡片展示；
2. 优先尝试通过本地算力池 LightLLMRouter 进行语义归纳，无可用模型或超时时无缝降级为纯规则清洗提炼；
3. 主控市场目录返回时可对历史存量记录执行零侵入实时清洗，确保新旧能力卡片均保持整洁可读。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from ...core.logging_config import logger

_CAP_TYPE_CN: dict[str, str] = {
    "expert": "数字专家",
    "skill": "技能包",
    "kb": "知识库",
    "wiki": "Wiki 知识空间",
    "schema": "数据结构与业务口径",
    "mcp": "MCP 工具服务",
    "runbook": "运维剧本",
}

# 用于识别“纯技术实现细节/工具指令/SQL语法”行或片段，避免直接暴露在市场宣传摘要里
_INSTRUCTION_NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(list_kb_docs|list_kb_doc_toc|read_kb_slices)", re.IGNORECASE),
    re.compile(r"(COALESCE|SELECT\s+.+\s+FROM|LEFT\s+JOIN|GROUP\s+BY|COUNT\s*\()", re.IGNORECASE),
    re.compile(r"^\s*(严格禁止|严禁|必须先调用|优先按|先给明确结论|检索前门禁|目录定位与连续读片)"),
    re.compile(r"^\s*\{[^}]+\}\s*$"),
)


def _strip_markdown_syntax(text: str) -> str:
    """清除文本中的 Markdown 标题、引用、加粗、代码块与反引号等格式标记（兼容行首与行内拼接）。"""
    if not text:
        return ""
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    cleaned = re.sub(r"`([^`\n]{1,80})`", r"\1", cleaned)
    cleaned = cleaned.replace("`", "")
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"__([^_]+)__", r"\1", cleaned)
    # 同时清除行首和同一行内紧随句读/空白后的 Markdown 标题符 (# / ## / ###)
    cleaned = re.sub(r"(?:^|(?<=[\s。；;！!]))#{1,6}\s*", " ", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s{0,3}>\s*", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"(?:^|(?<=[\s。；;！!]))>\s*说明\s*[：:]\s*", " ", cleaned)
    cleaned = re.sub(r"^\s*[-*•]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*\d+[.、)]\s*", "", cleaned, flags=re.MULTILINE)
    cleaned = cleaned.replace("#", "").replace("*", "")
    return cleaned


def _truncate_at_sentence(text: str, max_len: int) -> str:
    """在不超过 max_len 的前提下尽可能截断在完整中文/英文句读处。"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= max_len:
        return s
    window = s[:max_len]
    for sep in ("。", "；", "！", "？", ".", ";"):
        idx = window.rfind(sep)
        if idx >= max_len // 2:
            return window[: idx + 1].strip()
    return f"{window[: max(10, max_len - 3)].rstrip('，,、：: ')}..."


def _build_fallback_summary(
    *,
    cap_type: str,
    name: str,
    domain: str,
    meta: dict[str, Any] | None = None,
) -> str:
    """当原始描述缺失或全为指令噪声时，基于能力元信息拼装自然语言说明。"""
    type_label = _CAP_TYPE_CN.get(cap_type, "能力模块")
    clean_name = (name or "该能力").strip()
    clean_domain = (domain or "general").strip()
    m = meta or {}

    if cap_type == "schema":
        target_db = str(m.get("target_db") or "").strip()
        entities = m.get("entities") if isinstance(m.get("entities"), list) else []
        db_part = f"面向 {target_db} 数据库，" if target_db else ""
        ent_part = f"覆盖 {len(entities)} 个核心业务实体与关联口径，" if entities else ""
        return f"{clean_name}：属于「{clean_domain}」领域的{type_label}，{db_part}{ent_part}用于规范多表查询与统计分析。"
    if cap_type == "kb":
        doc_cnt = int(m.get("doc_count") or 0)
        chunk_cnt = int(m.get("chunk_count") or 0)
        stat_part = f"已收录 {doc_cnt} 份业务文档（{chunk_cnt} 条知识切片），" if doc_cnt > 0 else ""
        return f"{clean_name}：属于「{clean_domain}」领域的专属{type_label}，{stat_part}支持基于权威资料的精准检索与问答。"
    if cap_type == "wiki":
        page_cnt = int(m.get("page_count") or 0)
        page_part = f"包含 {page_cnt} 篇结构化知识页面，" if page_cnt > 0 else ""
        return f"{clean_name}：属于「{clean_domain}」领域的{type_label}，{page_part}提供体系化业务规范与背景查阅。"
    if cap_type == "expert":
        return f"{clean_name}：面向「{clean_domain}」领域的智能{type_label}，结合挂载知识库与领域规则提供专业咨询与分析支持。"
    if cap_type == "skill":
        return f"{clean_name}：可复用的「{clean_domain}」领域{type_label}，用于标准化执行特定业务分析与操作流程。"
    if cap_type == "mcp":
        return f"{clean_name}：提供标准化外部数据与工具调用能力，适用于「{clean_domain}」业务自动化协同。"
    return f"{clean_name}：面向「{clean_domain}」领域的标准化{type_label}，已通过主控安全与规范校验。"


def _pick_informative_sentences(cleaned_text: str) -> list[str]:
    """从清洗后的文本中拆分并筛选可读的业务说明句子，过滤指令片段和代码噪音。"""
    if not cleaned_text:
        return []
    # 剔除典型系统提示词前缀、章节编号及模板占位符
    text = re.sub(r"角色定位\s*[：:]?\s*", "", cleaned_text)
    text = re.sub(r"说明\s*[：:]\s*", "", text)
    text = re.sub(r"你是\s*【[^】]*】\s*咨询专家[，,。]?", "", text)
    text = re.sub(r"仅依据当前挂载的已发布知识库作答[，,。]?", "", text)
    text = re.sub(r"核心业务口径与防坑红线\s*", "", text)
    text = re.sub(r"(?:^|\s)(?:\d+[.、]\s*)?(?:检索前门禁与范围确认|目录定位与连续读片|输出规范)(?:[（(][^）)]*[）)])?\s*[：:]?\s*", " ", text)
    text = re.sub(r"先给明确结论[，,]?\s*", "", text)

    # 先按换行和句号拆段
    raw_segments = re.split(r"[\r\n]+|[。；;！!]", text)
    selected: list[str] = []
    for seg in raw_segments:
        s = re.sub(r"\s+", " ", seg).strip(" ，,：:-")
        if len(s) < 8:
            continue
        if any(pat.search(s) for pat in _INSTRUCTION_NOISE_PATTERNS):
            continue
        # 跳过几乎全由英文标识符/下划线/符号构成的技术行
        ascii_code_chars = len(re.findall(r"[A-Za-z0-9_=<>()\"'.`]", s))
        if ascii_code_chars > len(s) * 0.72 and len(re.findall(r"[\u4e00-\u9fff]", s)) < 4:
            continue
        selected.append(s)
        if len("。".join(selected)) >= 145:
            break
    return selected


def distill_natural_description(
    raw_text: str,
    *,
    cap_type: str = "",
    name: str = "",
    domain: str = "general",
    meta: dict[str, Any] | None = None,
    max_len: int = 160,
) -> str:
    """通过纯规则提炼出干净、易读的自然语言卡片简介（无 Markdown/SQL/提示词噪音）。"""
    m = meta or {}
    candidate_texts = [
        raw_text or "",
        str(m.get("description") or ""),
        str(m.get("full_description") or ""),
        str(m.get("system_prompt") or ""),
    ]
    source_text = next((t.strip() for t in candidate_texts if t and t.strip()), "")
    if not source_text:
        return _build_fallback_summary(cap_type=cap_type, name=name, domain=domain, meta=m)

    cleaned = _strip_markdown_syntax(source_text)
    sentences = _pick_informative_sentences(cleaned)
    if not sentences:
        return _build_fallback_summary(cap_type=cap_type, name=name, domain=domain, meta=m)

    merged = "。".join(sentences)
    if not merged.endswith(("。", "！", "？", ".", "!")):
        merged = f"{merged}。"
    # 若提炼结果仍然过短或缺失业务语义，回退到元信息增强描述
    if len(merged) < 12:
        return _build_fallback_summary(cap_type=cap_type, name=name, domain=domain, meta=m)
    clean_name = (name or "").strip()
    if clean_name and clean_name not in merged and len(merged) + len(clean_name) + 2 <= max_len:
        merged = f"{clean_name}：{merged}"
    return _truncate_at_sentence(merged, max_len)


def build_llm_distill_context(
    raw_text: str,
    *,
    cap_type: str,
    name: str,
    domain: str = "general",
    meta: dict[str, Any] | None = None,
) -> str:
    """构造送入轻量大模型进行简介归纳的紧凑上下文。"""
    m = meta or {}
    parts: list[str] = [
        f"能力名称：{name}",
        f"能力类型：{_CAP_TYPE_CN.get(cap_type, cap_type)}",
        f"业务领域：{domain}",
    ]
    if cap_type == "schema":
        if m.get("target_db"):
            parts.append(f"目标数据库：{m.get('target_db')}")
        entities = m.get("entities") if isinstance(m.get("entities"), list) else []
        if entities:
            ent_names = [
                str(e.get("table_name") or e.get("name") or "")
                for e in entities[:12]
                if isinstance(e, dict)
            ]
            ent_names = [n for n in ent_names if n]
            if ent_names:
                parts.append(f"核心表/实体：{', '.join(ent_names)}")
    elif cap_type == "kb" and m.get("doc_count"):
        parts.append(f"文档数量：{m.get('doc_count')} 份，切片数：{m.get('chunk_count') or 0}")
    elif cap_type == "wiki" and m.get("page_count"):
        parts.append(f"知识页面数：{m.get('page_count')}")

    body_candidates = [
        raw_text or "",
        str(m.get("full_description") or ""),
        str(m.get("description") or ""),
        str(m.get("system_prompt") or ""),
        str(m.get("sop_content") or ""),
    ]
    merged_body = "\n".join(b.strip() for b in body_candidates if b and b.strip())
    if merged_body:
        parts.append(f"原始说明内容：\n{merged_body[:1800]}")
    return "\n".join(parts)


async def distill_description_with_llm(
    raw_text: str,
    *,
    cap_type: str,
    name: str,
    domain: str = "general",
    meta: dict[str, Any] | None = None,
    max_len: int = 160,
    timeout_sec: float = 8.0,
) -> tuple[str, str]:
    """优先使用轻量大模型提炼 1~2 句自然语言简介；不可用或超时则回退至规则提炼器。"""
    fallback = distill_natural_description(
        raw_text,
        cap_type=cap_type,
        name=name,
        domain=domain,
        meta=meta,
        max_len=max_len,
    )
    context_txt = build_llm_distill_context(
        raw_text,
        cap_type=cap_type,
        name=name,
        domain=domain,
        meta=meta,
    )
    if len(context_txt.strip()) < 20:
        return fallback, "rule"

    system_prompt = (
        "你是企业 AI 能力市场的产品文案助手。"
        "请根据提供的能力元信息与原始说明，用 1~2 句通顺、专业、客观的中文自然语言介绍该能力的用途与适用场景。"
        "严格要求：1) 字数控制在 45~130 字；2) 严禁使用任何 Markdown 符号（如 #、*、>、`）、编号列表或 SQL 代码；"
        "3) 不要出现“仅依据知识库作答”“必须先调用某工具”等底层 Prompt 控制指令；4) 直接输出简介正文，不要加标题或引号。"
    )
    try:
        from ...providers.light_llm_router import light_llm_router

        llm_out = await asyncio.wait_for(
            light_llm_router.complete(
                prompt=context_txt,
                system_prompt=system_prompt,
                temperature=0.2,
                max_tokens=220,
            ),
            timeout=timeout_sec,
        )
        if llm_out and llm_out.strip():
            clean_llm = _strip_markdown_syntax(llm_out).strip(" \"'“”`")
            clean_llm = re.sub(r"\s+", " ", clean_llm).strip()
            if len(clean_llm) >= 12:
                return _truncate_at_sentence(clean_llm, max_len), "llm"
    except asyncio.TimeoutError:
        logger.debug(f"[DescriptionDistiller] 轻量 LLM 提炼超时 ({timeout_sec}s)，回退规则提炼: {name}")
    except Exception as exc:
        logger.debug(f"[DescriptionDistiller] 轻量 LLM 提炼跳过，回退规则提炼: {exc}")

    return fallback, "rule"

