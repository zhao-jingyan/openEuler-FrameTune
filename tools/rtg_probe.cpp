#include "frametune/linux_rtg.hpp"

#include <cstdio>
#include <cstring>
#include <string_view>
#include <sys/syscall.h>
#include <type_traits>
#include <unistd.h>

namespace {

template <typename T>
int report(const char* operation, const frametune::RtgResult<T>& result)
{
    if (!result) {
        std::fprintf(stderr, "%s 失败：%s errno=%d %s\n", operation,
                     std::string(frametune::rtg_error_name(result.error)).c_str(),
                     result.system_error, result.detail.c_str());
        return 1;
    }
    if constexpr (std::is_same_v<T, bool>) {
        std::printf("%s 成功\n", operation);
    } else {
        std::printf("%s 成功：%d\n", operation, *result.value);
    }
    return 0;
}

int smoke()
{
    if (!frametune::LinuxRtg::available()) {
        std::fprintf(stderr, "当前内核没有可写的 RTG 控制节点\n");
        return 2;
    }

    frametune::LinuxRtg rtg;
    if (report("启用 RTG", rtg.enable()))
        return 1;

    const auto group = rtg.createGroup(frametune::RtgPriorityType::Vip, 5);
    if (report("创建 RTG 分组", group))
        return 1;

    const int tid = static_cast<int>(::syscall(SYS_gettid));
    if (report("加入当前线程", rtg.addThread(*group.value, tid,
                                             frametune::RtgPriorityType::Vip)))
        return 1;
    if (report("设置帧属性", rtg.setFrameAttributes(
            *group.value, 60, frametune::RtgPriorityType::Vip)))
        return 1;
    if (report("查询线程分组", rtg.searchGroup(tid)))
        return 1;
    if (report("开始帧", rtg.beginFrame(0)))
        return 1;
    if (report("设置 Build 裕量", rtg.setMargin(-3)))
        return 1;

    volatile std::uint64_t accumulator = 0;
    for (int i = 0; i < 2'000'000; ++i)
        accumulator += static_cast<std::uint64_t>(i);

    if (report("设置 Render 裕量", rtg.setMargin(-5)))
        return 1;
    if (report("结束帧", rtg.endFrame()))
        return 1;
    if (report("销毁 RTG 分组", rtg.destroyGroup(*group.value)))
        return 1;
    return report("关闭 RTG", rtg.disable());
}

int status()
{
    const bool available = frametune::LinuxRtg::available();
    std::printf("available=%d\n", available ? 1 : 0);
    if (!available)
        return 1;

    frametune::LinuxRtg rtg;
    const auto enabled = rtg.enabled();
    if (!enabled)
        return report("读取 RTG 状态", enabled);
    if (*enabled.value == 0) {
        std::printf("enabled=0 group=unassigned\n");
        return 0;
    }
    const int tid = static_cast<int>(::syscall(SYS_gettid));
    const auto group = rtg.searchGroup(tid);
    if (!group)
        return report("读取当前线程分组", group);
    std::printf("enabled=%d current_tid=%d group=%d\n",
                *enabled.value, tid, *group.value);
    return 0;
}

} // namespace

int main(int argc, char** argv)
{
    if (argc == 2 && std::string_view(argv[1]) == "--available")
        return frametune::LinuxRtg::available() ? 0 : 1;
    if (argc == 1 || (argc == 2 && std::string_view(argv[1]) == "smoke"))
        return smoke();
    if (argc == 2 && std::string_view(argv[1]) == "status")
        return status();
    std::fputs("用法：frametune-rtg-probe [smoke|status|--available]\n", stderr);
    return 2;
}
