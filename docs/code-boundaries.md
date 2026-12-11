# 代码边界：实现、实验与测试

仓库把交付中的机制实现与验证它的代码分开放置。实现代码优先保证清晰的模块职责、稳定接口、生命周期和可维护性；实验代码优先保证目标实验可执行、结果可复核。两者的质量侧重点不同，但不能互相混放或形成反向依赖。

## 目录职责

| 目录 | 职责 | 约束 |
| --- | --- | --- |
| `src/frametune/` | OpenHarmony 帧感知调度机制在 openEuler 上的正式实现 | 放领域模型、服务、策略、OS 后端和公开接口；不放实验阈值、批次脚本或数据集逻辑 |
| `experiments/` | 具体实验的批次生成、运行编排和专项离线判定 | 可调用实现和测试台；实验条件、随机化、门槛等只在此层维护 |
| `tests/` | 自动化测试和测试替身 | 按被测实现或实验工具组织；不承担运行时功能，不混入生产实现包 |
| `demo/` | 驱动机制实现的可重复 Qt 示例应用 | 作为示例/验证客户端，不承载策略服务或 OS 调度实现 |
| `runner/`、`collector/`、`analyze/`、`tools/` | 现有通用实验测试台 | 属于验证基础设施，不代表帧感知机制实现；后续仅在接口稳定、确有通用性时提取共用能力 |
| `controller/` | 旧固定 nice 实验后端 | 属于实验基线控制，不是 OpenHarmony 机制的正式实现；后续可在明确抽象后迁入或替换实现包 |

## 依赖方向

```text
                 tests/
                ↙      ↘
src/frametune/  ←──  experiments/
       ↑                   ↑
       └── demo/       runner/ collector/ analyze/ tools/
```

- `src/frametune/` 不导入 `experiments/`、`tests/`、`runner/`、`analyze/` 或批次专用配置。
- `experiments/` 可导入实现包、通用测试台和数据校验器；实验判定逻辑不得反向进入实现包。
- `tests/` 通过公开接口测试实现，通过纯函数/CLI 测试实验工具；替身只放测试代码。
- `demo/` 作为客户端通过公开协议调用实现，不直接依赖实验脚本内部函数。
- 实验输出、原始测量与临时诊断继续写入 `runs/`，不写进实现源码目录。

## 现有代码归类

`experiments/batches/run_p1.py`、`experiments/analysis/p1.py` 和 `experiments/analysis/submit_chain.py` 是 K3–K5/F0 专项实验逻辑，已从 `tools/` 和 `analyze/` 中分离。`tests/` 保持独立。`runner/`、`collector/` 和通用分析模块继续作为测试台；在机制实现开工时，新实现从 `src/frametune/` 建立明确接口，不把实验编排直接扩展成常驻系统服务。
