"""
Main Oriental Wisdom Agent - Core System Integration
东方智慧智能体主模块 - 核心系统集成
"""

import asyncio
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
from dataclasses import dataclass, field

from config.settings import get_config
from core.types import (
    MemoryLayer, WuxingType, SenseType,
    ExecutionTask, ThinkingContext, TimeHorizon
)
# prediction_engine.HexagramType 才是完整六十四卦，core.types.HexagramType 只有八卦
from prediction.prediction_engine import PredictionEngine, HexagramType

from memory.system import MemorySystem
from thinking.system import ThinkingSystem
from execution.system import ExecutionSystem
from perception.system import PerceptionSystem
from body.system import BodyMappingSystem
from image.system import ImageAndQiSystem

from commercial.agent import CommercialAgent, ShangDaoAdvisor
from core.metaphor_invariants import (
    apply_consciousness_routing,
    infer_consciousness_activations,
)
from evolution.cultivation import CultivationProgress

logger = logging.getLogger(__name__)


# ============ 数据类 ============

@dataclass
class AgentState:
    """智能体状态"""
    status: str
    uptime: float
    cycle_count: int
    energy_level: float
    vitality: float
    active_systems: List[str]


@dataclass
class AgentResponse:
    """智能体响应"""
    response_text: str
    actions_taken: List[Dict[str, Any]]
    memory_updates: List[str]
    state_changes: Dict[str, Any]


# ============ 中文辅助工具 ============

# 中文关键词词典：用户常问主题 → 扩展关键词列表
_KEYWORD_DICT: Dict[str, List[str]] = {
    '商机': ['商机', '创业', '机会', '项目', '市场', '创业机会'],
    '投资': ['投资', '投', '融资', '回报', '回报', '收益', '风险'],
    '竞争': ['竞争', '对手', '对手', '对手', '竞争对手', '格局'],
    '商业模式': ['商业模式', '盈利', '变现', '收入', '成本'],
    '战略': ['战略', '策略', '布局', '长远', '方向'],
    '预测': ['预测', '卦', '卜', '算命', '易经', '梅花', '吉凶'],
    '身体': ['身体', '健康', '养生', '经络', '气血', '精神', '精气神'],
    '修炼': ['修炼', '修真', '功夫', '打坐', '冥想', '境界'],
    '情绪': ['情绪', '焦虑', '抑郁', '压力', '心', '心情'],
    '关系': ['关系', '人际', '合作', '矛盾', '沟通'],
    '金钱': ['金钱', '钱', '财务', '财运', '钱'],
    '运势': ['运势', '运气', '运程', '流年', '吉凶'],
    '五行': ['五行', '金木水火土', '生克'],
    '阴阳': ['阴阳', '太极', '平衡'],
    '八卦': ['八卦', '六十四卦', '乾坤震巽'],
}


def _normalize_user_id(user_id: Optional[Any]) -> str:
    """对话用户标识。空值归到 anonymous，避免把不同请求写进同一条无名记忆。"""
    text = str(user_id if user_id is not None else "anonymous").strip()
    text = re.sub(r"\s+", " ", text)
    if not text:
        return "anonymous"
    return text[:64]


def _extract_chinese_keywords(text: str, top_n: int = 8) -> List[str]:
    """
    中文关键词：词典主题词优先，其次整段 2–4 字。
    不再把每个重叠字片都送去检索，避免「想投」「资1」这类碎片命中无关记忆。
    """
    text = text.strip()
    if not text:
        return []

    scored: Dict[str, int] = {}
    for word in re.findall(r"[a-zA-Z]{2,}", text):
        token = word.lower()
        scored[token] = scored.get(token, 0) + 2

    dictionary_hits: List[str] = []
    for key, expansions in _KEYWORD_DICT.items():
        terms = [key] + [item for item in expansions if item]
        if any(term in text for term in terms):
            dictionary_hits.append(key)
            scored[key] = scored.get(key, 0) + 5

    for chunk in re.findall(r"[\u4e00-\u9fff]+", text):
        if 2 <= len(chunk) <= 4:
            scored[chunk] = scored.get(chunk, 0) + 2
            continue
        if any(term in chunk for term in dictionary_hits):
            continue
        head = chunk[:4]
        tail = chunk[-4:]
        scored[head] = scored.get(head, 0) + 1
        if tail != head:
            scored[tail] = scored.get(tail, 0) + 1

    items = sorted(scored.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    result: List[str] = []
    for keyword, _score in items:
        if any(keyword in kept or kept in keyword for kept in result):
            continue
        result.append(keyword)
        if len(result) >= top_n:
            break
    return result


def _hexagram_name_from_prediction(pred: Any) -> str:
    """从综合预测结果里取出卦名。卦名在子预测的 result 里，不在顶层。"""
    result = getattr(pred, "result", None)
    if not isinstance(result, dict):
        return ""
    direct = result.get("hexagram")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    for item in result.get("predictions") or []:
        if not isinstance(item, dict):
            continue
        nested = item.get("hexagram")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
        inner = item.get("result")
        if isinstance(inner, dict):
            nested = inner.get("hexagram")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return ""


def _detect_intent(text: str) -> List[Tuple[str, float]]:
    """
    启发式意图识别，返回 [(intent, 置信度), ...] 按置信度降序。
    支持多意图场景（例如"我想创业投资"同时命中商机+投资）。
    """
    intents: List[Tuple[str, float]] = []
    t = text

    checks = [
        ('commercial_opportunity', 0.85, ['商机', '创业', '创业机会', '创业项目', '市场机会', '好项目', '开店', '做生意', '时机好', '能做吗', '赚钱', '能赚钱']),
        ('investment',            0.85, ['投资', '融资', '回报', '收益', '投什么', '入股', '风险大', 'invest', 'roi', 'npv']),
        ('strategy',              0.80, ['战略', '策略', '布局', '方向', '怎么做大', '发展']),
        ('competition',           0.80, ['竞争', '对手', '格局', '打败', '脱颖而出', '价格战']),
        ('prediction',            0.75, ['预测', '卜', '卦', '易经', '吉凶', '会怎样', '会成功吗', '起卦', '占卜']),
        ('body_health',           0.70, ['身体', '健康', '养生', '经络', '气血', '精气神', '失眠', '精力']),
        ('cultivation',           0.70, ['修炼', '修真', '打坐', '冥想', '境界', '修行']),
        ('emotion_support',       0.65, ['焦虑', '压力', '心情不好', '抑郁', '痛苦', '难受', '崩溃', '不开心', '难受']),
        ('relationship',          0.65, ['关系', '合作', '人际', '矛盾', '怎么相处', '合伙']),
        ('wisdom_advice',         0.50, ['怎么办', '怎么看', '如何', '该不该', '应该', '建议']),
        ('introduce_self',        0.80, ['介绍', '你是谁', '你能做', '你是干什么']),
        ('hello',                 0.60, ['你好', 'hi', 'hello', '您好', '在吗', '小缘你好']),
    ]

    for intent, base_conf, keywords in checks:
        hit = sum(1 for k in keywords if k in t)
        if hit > 0:
            conf = min(1.0, base_conf + 0.05 * (hit - 1))
            intents.append((intent, conf))

    intents.sort(key=lambda x: -x[1])
    return intents


# ============ 主智能体 ============

class OrientalWisdomAgent:
    """东方智慧智能体主类 - 融合商道、预测、修炼、身体等子系统"""

    def __init__(self, config_path: Optional[str] = None):
        self.config = get_config(config_path)

        self.memory_system = MemorySystem(self.config, persist_path=self._memory_db_path())
        self.thinking_system = ThinkingSystem(self.config, self.memory_system)
        self.execution_system = ExecutionSystem(self.config)
        self.perception_system = PerceptionSystem(self.config)
        self.body_system = BodyMappingSystem(self.config)
        self.image_system = ImageAndQiSystem(self.config)

        # 商道智能系统
        self.commercial_agent = CommercialAgent()
        self.shangdao_advisor = ShangDaoAdvisor()

        # 预测引擎（主对话里直接调用）
        self._prediction_engine = PredictionEngine()
        # 修炼进度用默认值，不在对话里随机突破。
        self.cultivation_progress = CultivationProgress()

        self.status = "initialized"
        self.start_time: Optional[datetime] = None
        self.cycle_count = 0

        self._main_loop_task: Optional[asyncio.Task] = None
        self._is_running = False

    async def start(self) -> None:
        """启动智能体"""
        if self.status == "running":
            return

        self.start_time = datetime.now()
        self.status = "starting"

        await self.memory_system.start()
        await self.execution_system.start()

        self._is_running = True
        self._main_loop_task = asyncio.create_task(self._main_loop())

        self.status = "running"

    async def stop(self) -> None:
        """停止智能体"""
        self._is_running = False

        if self._main_loop_task:
            self._main_loop_task.cancel()
            try:
                await self._main_loop_task
            except asyncio.CancelledError:
                pass

        await self.memory_system.stop()
        await self.execution_system.stop()

        self.status = "stopped"

    # ============ 主对话处理 ============

    async def process(self, input_data: Any, user_id: Optional[Any] = None) -> AgentResponse:
        """处理输入 - 多意图路由 + 子系统真正参与。user_id 只看见自己的记忆。"""
        self.cycle_count += 1
        speaker = _normalize_user_id(user_id)

        response_text = ""
        actions_taken: List[Dict[str, Any]] = []
        memory_updates: List[str] = []
        state_changes: Dict[str, Any] = {}
        sub_responses: List[str] = []  # 各子系统输出片段

        if not isinstance(input_data, str):
            return AgentResponse(
                response_text="请用中文描述您的问题，我来帮您分析。",
                actions_taken=[],
                memory_updates=[],
                state_changes={}
            )

        text = input_data.strip()
        if not text:
            return AgentResponse(
                response_text="请告诉我您想了解什么，我可以从商道、预测、养生、修炼等角度为您分析。",
                actions_taken=[],
                memory_updates=[],
                state_changes={}
            )

        # 1. 意图识别。八识激活度按 core.metaphor_invariants 的固定表调整置信度。
        detected_intents = apply_consciousness_routing(
            _detect_intent(text),
            infer_consciousness_activations(text),
        )
        if detected_intents:
            primary_intent, primary_conf = detected_intents[0]
        else:
            primary_intent, primary_conf = 'wisdom_advice', 0.0

        # 问候、自我介绍，以及置信度不足的句子不跑思考、身体和形象。
        if primary_intent in ('hello', 'introduce_self') or primary_conf < 0.6:
            if primary_intent in ('hello', 'introduce_self'):
                response_text = self._generate_response(text, None, [], detected_intents)
            else:
                response_text = (
                    "意图不够明确。请说明投资金额和现金流、要预测的问题，"
                    "或身体、战略方面的具体问题。"
                )
            return AgentResponse(
                response_text=response_text,
                actions_taken=[],
                memory_updates=[],
                state_changes={
                    'cycle': self.cycle_count,
                    'primary_intent': primary_intent,
                    'detected_intents': detected_intents[:3],
                    'light_path': True,
                    'user_id': speaker,
                },
            )

        # 2. 感知系统
        perception = self.perception_system.perceive(SenseType.MENTAL, {'thought': text})

        # 3. 只检索这个用户自己的记忆，并带上最近两轮，供回复引用。
        query = self._create_memory_query(text, speaker)
        relevant_memories = await self.memory_system.retrieve(query)
        recent_memories = await self.memory_system.recent_for_user(speaker, limit=2)
        memory_note = self._format_memory_note(recent_memories, relevant_memories)

        # 4. 根据意图调用对应子系统
        thinking_context = ThinkingContext(
            question=text,
            situation={'input': text, 'intent': primary_intent},
            available_options=self._generate_options(text),
            relevant_memories=relevant_memories
        )

        # 商道、预测、养生、修炼、情绪、人际只走主意图。
        if primary_conf >= 0.6:
            result = await self._dispatch_intent(primary_intent, text)
            if result:
                if result.get("text"):
                    sub_responses.append(result["text"])
                action = {
                    'intent': primary_intent,
                    'confidence': primary_conf,
                    'action': primary_intent,
                }
                if result.get("prediction_result"):
                    action["prediction_result"] = result["prediction_result"]
                actions_taken.append(action)

        # 5. 三教融合思考（所有场景都做，保证哲学底色）
        thinking_result = await self.thinking_system.analyze(thinking_context)

        # 6. 存储记忆。用户原话和回复分开记，都带上 user_id。
        memory_type = self._pick_memory_hexagram(primary_intent)
        memory_id = await self.memory_system.store(
            content=text,
            memory_type=memory_type,
            layer=MemoryLayer.HUMAN,
            context={
                'cycle': self.cycle_count,
                'intent': primary_intent,
                'user_id': speaker,
                'role': 'user',
            }
        )
        memory_updates.append(memory_id)

        # 7. 身体状态更新
        body_health = await self.body_system.diagnose_health()
        await self.image_system.update_image_state({
            'vitality': body_health.vitality_score,
            'activity_level': 'thinking' if thinking_result.confidence > 0.6 else 'resting'
        })

        # 8. 整合最终响应，再把回复写入该用户自己的记忆。
        response_text = self._generate_response(
            text, thinking_result, sub_responses, detected_intents, memory_note
        )
        reply_id = await self.memory_system.store(
            content=response_text[:500],
            memory_type=memory_type,
            layer=MemoryLayer.HUMAN,
            context={
                'cycle': self.cycle_count,
                'intent': primary_intent,
                'user_id': speaker,
                'role': 'assistant',
            }
        )
        memory_updates.append(reply_id)

        state_changes = {
            'cycle': self.cycle_count,
            'primary_intent': primary_intent,
            'detected_intents': detected_intents[:3],
            'vitality': body_health.vitality_score,
            'thinking_confidence': thinking_result.confidence,
            'philosophy_contributions': thinking_result.philosophy_contributions,
            'sub_systems_invoked': [a['intent'] for a in actions_taken],
            'user_id': speaker,
        }

        return AgentResponse(
            response_text=response_text,
            actions_taken=actions_taken,
            memory_updates=memory_updates,
            state_changes=state_changes
        )

    def _create_memory_query(self, input_data: str, user_id: Optional[str] = None):
        """创建记忆查询 - 词典主题词优先，并限定到当前用户。"""
        from core.types import MemoryQuery, QueryType
        keywords = _extract_chinese_keywords(input_data)
        if not keywords:
            keywords = input_data.split()[:3] or [input_data[:6]]
        return MemoryQuery(
            query_type=QueryType.KEYWORD,
            keywords=keywords,
            limit=10,
            user_id=user_id,
        )

    def _format_memory_note(self, recent: List[Any], matched: List[Any]) -> str:
        """把该用户自己的记忆写成回复里的一行。关键词命中优先，并先引用用户原话。"""
        ordered: List[Any] = []
        seen = set()
        for memory in list(matched) + list(recent):
            memory_id = getattr(memory, "memory_id", None)
            if memory_id in seen:
                continue
            if memory_id is not None:
                seen.add(memory_id)
            ordered.append(memory)

        def _role(memory: Any) -> str:
            context = getattr(memory, "context", None) or {}
            return str(context.get("role") or "")

        ordered.sort(key=lambda memory: 0 if _role(memory) == "user" else 1)
        lines: List[str] = []
        for memory in ordered:
            content = str(getattr(memory, "content", "")).replace("\n", " ").strip()
            if not content:
                continue
            lines.append(content[:40])
            if len(lines) >= 2:
                break
        if not lines:
            return ""
        return "相关记忆：" + "；".join(lines)

    def _generate_options(self, input_data: str) -> List[str]:
        """生成可选策略 - 基于意图的动态启发式"""
        intents = _detect_intent(input_data)
        primary = intents[0][0] if intents else 'wisdom_advice'

        option_map: Dict[str, List[str]] = {
            'commercial_opportunity': [
                '系统扫描市场机会并评估进入门槛',
                '分析商业模式盈利性与竞争格局',
                '结合商道智慧给出天时地利人和判断',
            ],
            'investment': [
                '使用 DCF/ROI 模型评估回报',
                '从五行生克视角判断风险时机',
                '综合评分并给出投资建议',
            ],
            'strategy': [
                '制定分阶段战略路线图',
                '分析竞争格局与差异化定位',
                '结合周易智慧给出战略时机建议',
            ],
            'competition': [
                '五力模型分析竞争强度',
                'SWOT 分析找出差异化优势',
                '结合商道给出竞争策略建议',
            ],
            'prediction': [
                '易经六十四卦推演吉凶',
                '干支时空能量计算应期',
                '综合多维度推理给出概率判断',
            ],
            'body_health': [
                '经络能量诊断与健康评估',
                '五行调理方案推荐',
                '结合精气神给出养生建议',
            ],
            'cultivation': [
                '评估当前修炼境界与瓶颈',
                '制定渐进式修炼路线图',
                '结合武道五禽戏给出锻炼方案',
            ],
            'emotion_support': [
                '情绪能量诊断（喜怒忧恐惊）',
                '道家无为建议化解内心焦虑',
                '儒家中庸之道平衡情绪',
            ],
            'relationship': [
                '人际五行关系分析（生克）',
                '儒家仁义礼智信建议',
                '给出沟通与相处策略',
            ],
        }

        if primary in option_map:
            return option_map[primary]

        # 通用：没有识别到明确意图
        return [
            '从易经角度推演变化趋势',
            '结合三教智慧给出综合建议',
            '调用预测系统评估概率',
            '记忆关联分析历史经验',
        ]

    def _pick_memory_hexagram(self, intent: str) -> HexagramType:
        """根据意图选记忆卦象"""
        mapping = {
            'commercial_opportunity': HexagramType.GUA_40,   # 益卦
            'investment':            HexagramType.GUA_57,   # 既济
            'strategy':              HexagramType.GUA_10,   # 泰卦
            'competition':           HexagramType.GUA_41,   # 夬卦（决断）
            'prediction':            HexagramType.QIAN,     # 乾卦
            'body_health':           HexagramType.GUA_50,   # 艮卦（止）
            'cultivation':           HexagramType.GUA_25,   # 颐卦
            'emotion_support':       HexagramType.GUA_51,   # 渐卦
            'relationship':          HexagramType.GUA_7,    # 小畜
            'introduce_self':        HexagramType.LI,
            'hello':                 HexagramType.LI,
        }
        return mapping.get(intent, HexagramType.GUA_11)  # 默认同人卦

    # ============ 意图分发 ============

    async def _dispatch_intent(self, intent: str, text: str) -> Optional[Dict[str, Any]]:
        """根据意图调用子系统，返回回复片段和可选的结构化结果。"""
        try:
            if intent == 'commercial_opportunity':
                result = self.commercial_agent.analyze_opportunity({'query': text})
                if isinstance(result, dict):
                    if result.get('data_status') == '数据不足':
                        return {"text": f"📊 商道洞察：{result.get('message') or '数据不足'}"}
                    opp_type = result.get('opportunity_type', '商机分析')
                    score = result.get('market_score', result.get('feasibility', 0))
                    if isinstance(score, (int, float)):
                        return {"text": f"📊 商道洞察：{opp_type}，机会评分 {score:.2f}"}
                    return {"text": f"📊 商道洞察：{opp_type}"}
                return None

            elif intent == 'investment':
                result = self.commercial_agent.analyze_investment({'query': text})
                if isinstance(result, dict):
                    if result.get('error'):
                        return {"text": f"💰 投资分析：{result['error']}"}
                    warnings = result.get('warnings') or []
                    if warnings:
                        advice = result.get('recommendation') or '；'.join(warnings)
                        return {"text": f"💰 投资分析：{advice}"}
                    ir = result.get('roi', 0)
                    risk = result.get('risk_level', '')
                    if isinstance(ir, (int, float)):
                        return {"text": f"💰 投资分析：ROI {ir:.2%}，风险等级 {risk}".strip()}
                    return {"text": f"💰 投资分析：风险等级 {risk}".strip()}
                return None

            elif intent == 'strategy':
                result = self.commercial_agent.formulate_strategy({'query': text})
                if isinstance(result, dict):
                    direction = result.get('strategic_direction', '战略方向')
                    return {"text": f"🎯 战略建议：{direction}"}
                return None

            elif intent == 'competition':
                result = self.commercial_agent.analyze_competition({'query': text}, None)
                if isinstance(result, dict):
                    intensity = result.get('competition_intensity', '')
                    return {"text": f"⚔️ 竞争分析：{intensity}"} if intensity else None
                return None

            elif intent == 'prediction':
                pred = self._prediction_engine.predict(text)
                hex_name = _hexagram_name_from_prediction(pred) or "起卦推演"
                conf = pred.confidence
                interp = pred.interpretation or ""
                disclaimer = pred.heuristic_disclaimer or "这是问句哈希得到的启发式参考，不是测算概率。"
                reply = (
                    f"🔮 预测推演：{hex_name}。"
                    f"启发式参考分 {conf:.2f}（同一问句稳定，不是测算概率）。{interp}"
                )
                if disclaimer not in reply:
                    reply = f"{reply}\n{disclaimer}"
                return {
                    "text": reply,
                    "prediction_result": {
                        "hexagram": hex_name,
                        "heuristic": True,
                        "confidence": conf,
                        "probability": pred.probability,
                    },
                }

            elif intent == 'body_health':
                return {"text": await self._reply_body()}

            elif intent == 'cultivation':
                return {"text": self._reply_cultivation()}

            elif intent == 'emotion_support':
                return {"text": self._reply_emotion(text)}

            elif intent == 'relationship':
                return {"text": self._reply_relationship(text)}

            elif intent == 'introduce_self':
                return None

        except Exception as e:
            logger.warning("dispatch intent %s error: %s", intent, e)
            return None

        return None

    async def _reply_body(self) -> str:
        """把人体映射的当前状态写进回复，并标明不是医疗诊断。"""
        state = await self.body_system.get_system_state()
        vitality = float(state.get("vitality") or 0)
        organs = state.get("organ_health") or {}
        overall = float(organs.get("overall") or 0) if isinstance(organs, dict) else 0.0
        blockages = state.get("meridian_blockages") or []
        if blockages:
            names = "、".join(
                str(item.get("meridian") or "")
                for item in blockages[:3]
                if isinstance(item, dict)
            )
            extra = f"隐喻堵塞：{names}。" if names else "隐喻模型标出了堵塞。"
        else:
            extra = "当前隐喻模型没有标出堵塞。"
        return (
            f"🌿 养生参照：活力 {vitality:.2f}，脏腑综合 {overall:.2f}。{extra}"
            "这是内部隐喻状态，不是医疗诊断。"
        )

    def _reply_cultivation(self) -> str:
        progress = self.cultivation_progress
        return (
            f"🧘 修炼参照：{progress.current_level.value}，"
            f"方法 {progress.cultivation_method.value}，"
            f"本阶进度 {progress.progress_percentage:.0f}%。"
            "这是内部修炼状态，不是现实功法指导。"
        )

    def _reply_emotion(self, text: str) -> str:
        cues = [
            word for word in ("焦虑", "压力", "抑郁", "崩溃", "痛苦", "难受", "不开心")
            if word in text
        ]
        rhythm = self.body_system.heart_system.check_rhythm()
        shown = "、".join(cues) if cues else "情绪波动"
        status = rhythm.get("status", "正常")
        return (
            f"💛 情绪支持：识别到{shown}。隐喻心律状态 {status}。"
            "这不是临床诊断。如果只想先稳住，把最具体的一件事写出来即可。"
        )

    def _reply_relationship(self, text: str) -> str:
        if any(word in text for word in ("家", "父母", "孩子", "家人")):
            relationship_type = "family"
        elif any(word in text for word in ("同事", "工作", "客户", "合伙")):
            relationship_type = "professional"
        else:
            relationship_type = "society"
        result = self.thinking_system.ethical_system.evaluate_social_relationship(
            relationship_type,
            text,
            {"situation": text},
        )
        labels = {
            "family": "家庭",
            "professional": "共事",
            "society": "社会",
        }
        norms = "、".join(result.get("relevant_norms") or [])
        health = result.get("relationship_health")
        health_text = getattr(health, "value", str(health or ""))
        shown = labels.get(relationship_type, "社会")
        return (
            f"🤝 人际：按{shown}关系看，相关规范 {norms or '礼'}。"
            f"伦理判断：{health_text}。先把双方各自要守的一件事说清楚。"
        )

    # ============ 响应生成 ============

    def _generate_response(
        self,
        original_input: str,
        thinking_result,
        sub_responses: List[str],
        intents: List[Tuple[str, float]],
        memory_note: str = "",
    ) -> str:
        """融合多来源输出生成最终回答"""
        primary_intent = intents[0][0] if intents else 'wisdom_advice'

        # 特殊场景：自我介绍
        if primary_intent == 'introduce_self':
            return (
                "我是东方智慧智能体——融合中国哲学与现代 AI 的思考伙伴。\n"
                "我能做的事：\n"
                "  • 商道智能：商机洞察、商业模式评估、竞争分析、投资决策\n"
                "  • 智能预测：易经卦象推演、梅花易数、五行生克、干支时空综合判断\n"
                "  • 养生修炼：经络能量诊断、精气神调理、武道五禽戏指导\n"
                "  • 情绪与人际：结合儒家仁义礼智信与道家无为的建议\n"
                "  • 三教融合思考：佛家因果 + 道家辩证 + 儒家中庸\n\n"
                "您可以直接问我：'现在创业好不好？'、'帮我预测这个项目能成吗？'、"
                "'我最近身体状态怎么样？'，我会从多角度为您分析。"
            )

        if primary_intent == 'hello':
            return "您好！我是东方智慧智能体，很高兴为您服务。请问您想了解什么？"

        # 基础层：三教融合思考结论
        conclusion = thinking_result.conclusion or {}
        if not isinstance(conclusion, dict):
            conclusion = {}

        dialectical_insight = conclusion.get('dialectical_insight', '')
        harmony_with_tao = conclusion.get('harmony_with_tao', 0.5)
        confidence = thinking_result.confidence

        # 哲学贡献展开
        contributions = thinking_result.philosophy_contributions or {}
        top_philos = sorted(contributions.items(), key=lambda x: -x[1])[:2]
        philos_text = '、'.join(
            f"{name} {score:.2f}" for name, score in top_philos
        ) if top_philos else ''

        # 推荐动作
        recs = thinking_result.recommended_actions or []
        rec_text = ''
        if recs:
            top_recs = recs[:3]
            rec_text = '\n    建议行动：' + '；'.join(top_recs)

        # 组装回答
        parts: List[str] = []

        # 子系统输出先放前面（具体数据更直观）
        for sr in sub_responses:
            if sr:
                parts.append(sr)

        if memory_note:
            parts.append(memory_note)

        # 思考层结论
        insight_line = f"思考洞察：{dialectical_insight}" if dialectical_insight else None
        harmony_line = f"合道程度：{harmony_with_tao:.2f}"
        conf_line = f"整体置信度：{confidence:.2f}"

        philosophy_line = f"哲学底色：{philos_text}" if philos_text else None

        body = [p for p in [insight_line, harmony_line, conf_line, philosophy_line] if p]
        if body:
            parts.append('\n'.join(body))

        if rec_text:
            parts.append(rec_text)

        return '\n\n'.join(parts) if parts else (
            f"我已综合分析您的问题，置信度 {confidence:.2f}。"
            f"合道程度 {harmony_with_tao:.2f}，辩证洞察：{dialectical_insight or '变化之中自有定数'}。"
        )

    # ============ 主循环 & 状态 ============

    async def _main_loop(self) -> None:
        """主循环"""
        cycle_duration = self.config.get('core.system_cycle_duration', 0.5)

        while self._is_running:
            try:
                await asyncio.sleep(cycle_duration)

                if self.execution_system:
                    await self.execution_system.optimize_energy()

                body_state = await self.body_system.get_system_state()
                if body_state.get('vitality', 1.0) < 0.3:
                    await self.body_system.repair('full')

            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("主循环本轮失败，下一轮继续")

    async def get_state(self) -> AgentState:
        """获取状态"""
        uptime = (datetime.now() - self.start_time).total_seconds() if self.start_time else 0

        memory_state = await self.memory_system.get_system_state()
        body_state = await self.body_system.get_system_state()
        image_state = await self.image_system.get_system_state()

        energy_level = body_state.get('metabolism', {}).get('qi_total', 0) / 100.0
        vitality = body_state.get('vitality', 0.8)

        return AgentState(
            status=self.status,
            uptime=uptime,
            cycle_count=self.cycle_count,
            energy_level=energy_level,
            vitality=vitality,
            active_systems=['memory', 'thinking', 'execution', 'perception', 'body', 'image', 'commercial', 'prediction']
        )

    async def get_full_state(self) -> Dict[str, Any]:
        """获取完整状态"""
        return {
            'agent': {
                'status': self.status,
                'uptime': (datetime.now() - self.start_time).total_seconds() if self.start_time else 0,
                'cycle_count': self.cycle_count
            },
            'memory': await self.memory_system.get_system_state(),
            'thinking': await self.thinking_system.get_system_state(),
            'execution': await self.execution_system.get_system_state(),
            'perception': self.perception_system.get_system_state(),
            'body': await self.body_system.get_system_state(),
            'image': await self.image_system.get_system_state(),
            'commercial': self.commercial_agent.get_state(),
            'prediction_history_len': len(self._prediction_engine.prediction_history),
        }

    # ==================== 商道智能系统接口 ====================

    def analyze_business_opportunity(self, market_data: Dict[str, Any]) -> Dict[str, Any]:
        return self.commercial_agent.analyze_opportunity(market_data)

    def analyze_business_model(self, model_data: Dict[str, Any]) -> Dict[str, Any]:
        return self.commercial_agent.analyze_business_model(model_data)

    def analyze_competition(
        self,
        competitor_data: Dict[str, Any],
        market_data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return self.commercial_agent.analyze_competition(competitor_data, market_data)

    def analyze_investment(self, project_data: Dict[str, Any]) -> Dict[str, Any]:
        return self.commercial_agent.analyze_investment(project_data)

    def formulate_strategy(self, business_data: Dict[str, Any]) -> Dict[str, Any]:
        return self.commercial_agent.formulate_strategy(business_data)

    def generate_commercial_report(self, context: Dict[str, Any]) -> Any:
        return self.commercial_agent.generate_comprehensive_report(context)

    def get_shangdao_wisdom(self) -> List[Dict[str, Any]]:
        return self.commercial_agent.get_wisdom_insights()

    def get_shangdao_advice(self, situation: str) -> Dict[str, str]:
        return self.shangdao_advisor.get_advice(situation)

    def evaluate_business_decision(
        self,
        decision: str,
        context: Dict[str, Any]
    ) -> Dict[str, Any]:
        return self.shangdao_advisor.evaluate_decision(decision, context)


    @staticmethod
    def _memory_db_path() -> Optional[str]:
        """对话记忆默认落到 SQLite。MEMORY_DB_PATH 为空字符串时退回纯内存。"""
        raw = os.environ.get("MEMORY_DB_PATH")
        if raw is not None and not raw.strip():
            return None
        if raw and raw.strip():
            return raw.strip()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(root, "data", "agent_memory.sqlite")


async def create_agent(config_path: Optional[str] = None) -> OrientalWisdomAgent:
    """创建智能体实例"""
    agent = OrientalWisdomAgent(config_path)
    await agent.start()
    return agent


if __name__ == "__main__":
    async def main():
        agent = await create_agent()

        print("东方智慧智能体已启动")
        print("=" * 50)

        # 测试几个典型对话
        for q in [
            "你是谁，能做什么？",
            "现在创业有什么好机会吗？",
            "帮我预测一下这个项目能成吗？",
        ]:
            resp = await agent.process(q)
            print(f"\nQ: {q}")
            print(f"A: {resp.response_text}")

        state = await agent.get_state()
        print(f"\n智能体状态: 运行 {state.uptime:.2f}s, 循环 {state.cycle_count}, 活力 {state.vitality:.2f}")

        await agent.stop()
        print("\n智能体已停止")

    asyncio.run(main())
