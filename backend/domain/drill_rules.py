"""划程判定枚举与补练类型映射（与 SQL CHECK 约束保持一致）。"""

# stroke_windows.verdict -> drill_cards.drill
FAULTS = {
    "early_catch": "recovery_pause",
    "incomplete": "catch_connection",
}

VERDICTS = ("complete", "early_catch", "incomplete")
DRILLS = ("recovery_pause", "catch_connection")

# 段工作流状态：
# open 采集 -> decoding 首次诊断 -> diagnosed 可派卡 -> assigned 待签
# -> accepted 已签收；unsupported 不可诊断；
# correcting 波形更正后重算中（签收暂停，失败可重试，始终按最新波形判定）。
SEGMENT_STATES = (
    "open",
    "decoding",
    "diagnosed",
    "unsupported",
    "assigned",
    "accepted",
    "correcting",
)

CARD_STATUSES = ("pending", "accepted", "withdrawn")
