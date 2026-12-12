#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>

namespace frametune {

enum class RtgError {
    None,
    Disabled,
    Unavailable,
    InvalidArgument,
    SystemError,
};

template <typename T>
struct RtgResult {
    std::optional<T> value;
    RtgError error{RtgError::None};
    int system_error{};
    std::string detail;

    explicit operator bool() const noexcept
    {
        return value.has_value() && error == RtgError::None;
    }
};

enum class RtgPriorityType : int {
    Vip = 0,
    TopTaskKey = 1,
    NormalTask = 2,
};

// openEuler RTG 用户态最小接口。所有帧操作都作用于调用线程当前所属分组。
class LinuxRtg final {
public:
    LinuxRtg() = default;
    LinuxRtg(const LinuxRtg&) = delete;
    LinuxRtg& operator=(const LinuxRtg&) = delete;
    ~LinuxRtg();

    static bool available() noexcept;

    RtgResult<bool> enable(std::string_view config =
        "sched_cycle:4;invalid_interval:50;frame_max_util:1024");
    RtgResult<bool> disable();
    RtgResult<int> enabled();

    RtgResult<int> createGroup(RtgPriorityType type, int rt_thread_count);
    RtgResult<int> addThread(int group_id, int tid, RtgPriorityType type);
    RtgResult<bool> setFrameAttributes(int group_id, int frame_rate, RtgPriorityType type);
    RtgResult<bool> beginFrame(int margin);
    RtgResult<bool> setMargin(int margin);
    RtgResult<bool> endFrame();
    RtgResult<int> searchGroup(int tid) const;
    RtgResult<bool> destroyGroup(int group_id);

    int groupId() const noexcept { return group_id_; }

private:
    struct IoctlResult {
        long value{};
        int system_error{};
    };

    RtgResult<bool> ensureOpen();
    RtgResult<bool> callGroupCommand(int command, int group_id = 0) const;
    RtgResult<IoctlResult> ioctlValue(unsigned long request, void* argument) const;
    RtgResult<bool> ioctlSuccess(unsigned long request, void* argument) const;

    int fd_{-1};
    int group_id_{-1};
    bool enabled_{};
};

std::string_view rtg_error_name(RtgError error) noexcept;

} // namespace frametune
