"""应用更新槽位与测量窗口的共同口径。"""

BURST_SCENE = "waveform-burst-v1"
BURST_CYCLE = 60
BURST_ACTIVE = 10


def active_slot(workload, slot):
    """slot 为从零开始的绝对槽位。"""
    return slot >= 0 and (workload.get("scene_id") != BURST_SCENE
                          or slot % BURST_CYCLE < BURST_ACTIVE)


def planned_count(workload, start, lower, upper):
    """统计半开区间 [lower, upper) 内有工作计划的槽位。"""
    period = workload["update_period_ns"]

    def before(boundary):
        slots = max(0, (boundary - start + period - 1) // period)
        if workload.get("scene_id") != BURST_SCENE:
            return slots
        cycles, tail = divmod(slots, BURST_CYCLE)
        return cycles * BURST_ACTIVE + min(tail, BURST_ACTIVE)

    return before(upper) - before(lower)
