"""实验方案中的 setup、policy 和 scene 定义。"""

SETUPS = {
    "S0-matched": {
        "walt": False,
        "rtg": False,
        "frame_rtg": False,
        "rt_thread_limit": False,
    },
    "S0-vanilla": {
        "walt": False,
        "rtg": False,
        "frame_rtg": False,
        "rt_thread_limit": False,
    },
    "S1-walt": {
        "walt": True,
        "rtg": False,
        "frame_rtg": False,
        "rt_thread_limit": False,
    },
    "S2-rtg-core": {
        "walt": True,
        "rtg": True,
        "frame_rtg": False,
        "rt_thread_limit": False,
    },
    "S3-frame-rtg": {
        "walt": True,
        "rtg": True,
        "frame_rtg": True,
        "rt_thread_limit": False,
    },
    "S4-frame-rtg-limit": {
        "walt": True,
        "rtg": True,
        "frame_rtg": True,
        "rt_thread_limit": True,
    },
}

POLICIES = {
    "P0-inactive": {"controlled": False},
    "P1-frame-controlled": {"controlled": True},
}

FOREGROUNDS = {
    "F0-idle": {"profile": "light", "ui_burst": False},
    "F1-steady-light": {"profile": "light", "ui_burst": False},
    "F2-steady-heavy": {"profile": "heavy", "ui_burst": False},
    "F3-burst-ui": {"profile": "heavy", "ui_burst": True},
}

BACKGROUNDS = {
    "B0-none": {
        "workers": 0,
        "mode": "continuous",
        "burst_work_ms": 20,
        "burst_idle_ms": 80,
        "phase_stride_ms": 0,
    },
    "B1-continuous-1": {
        "workers": 1,
        "mode": "continuous",
        "burst_work_ms": 20,
        "burst_idle_ms": 80,
        "phase_stride_ms": 0,
    },
    "B2-continuous-2": {
        "workers": 2,
        "mode": "continuous",
        "burst_work_ms": 20,
        "burst_idle_ms": 80,
        "phase_stride_ms": 0,
    },
    "B3-continuous-4": {
        "workers": 4,
        "mode": "continuous",
        "burst_work_ms": 20,
        "burst_idle_ms": 80,
        "phase_stride_ms": 0,
    },
    "B4-burst-sync-2": {
        "workers": 2,
        "mode": "periodic",
        "burst_work_ms": 20,
        "burst_idle_ms": 80,
        "phase_stride_ms": 0,
    },
    "B5-burst-stagger-2": {
        "workers": 2,
        "mode": "periodic",
        "burst_work_ms": 20,
        "burst_idle_ms": 80,
        "phase_stride_ms": 40,
    },
}

PHASES = ("phase-a", "phase-b", "phase-c")


def policy_for_condition(condition):
    """把旧的 default/controlled CLI 映射到协议中的 policy ID。"""
    if condition == "default":
        return "P0-inactive"
    if condition == "controlled":
        return "P1-frame-controlled"
    raise ValueError(f"未知运行条件：{condition}")


def scene_id(foreground_id, background_id):
    if foreground_id not in FOREGROUNDS:
        raise ValueError(f"未知前台场景：{foreground_id}")
    if background_id not in BACKGROUNDS:
        raise ValueError(f"未知后台场景：{background_id}")
    return f"{foreground_id}+{background_id}"
