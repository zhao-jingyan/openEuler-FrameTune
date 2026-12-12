#include "frametune/linux_rtg.hpp"

#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <sys/ioctl.h>
#include <utility>
#include <unistd.h>

namespace frametune {
namespace {

constexpr int kMaxTids = 5;
constexpr int kMaxGroups = 19;
constexpr int kMaxDataLength = 256;
constexpr unsigned long kRtgMagic = 0xAB;

enum CommandId : int {
    kSetEnable = 1,
    kSetRtg = 2,
    kSetConfig = 3,
    kSetRtgAttr = 4,
    kBeginFrameFreq = 5,
    kEndFrameFreq = 6,
    kEndScene = 7,
    kSetMinUtil = 8,
    kSetMargin = 9,
    kListRtg = 10,
    kListRtgThread = 11,
    kSearchRtg = 12,
    kGetEnable = 13,
};

enum GroupCommand : int {
    kCreateGroup = 0,
    kAddThread = 1,
    kRemoveThread = 2,
    kClearGroup = 3,
    kDestroyGroup = 4,
};

struct RtgEnableData {
    int enable;
    int length;
    char* data;
};

struct RtgStringData {
    int type;
    int length;
    char* data;
};

struct ProcStateData {
    int group_id;
    int state_param;
};

struct RtgGroupData {
    int command;
    int group_id;
    int group_type;
    int rt_count;
    int tid_count;
    int tids[kMaxTids];
};

struct RtgInfo {
    int group_count;
    int groups[kMaxGroups];
};

static_assert(sizeof(RtgEnableData) == 16);
static_assert(sizeof(RtgStringData) == 16);
static_assert(sizeof(ProcStateData) == 8);
static_assert(sizeof(RtgGroupData) == 40);

constexpr unsigned long setEnableRequest()
{
    return _IOWR(kRtgMagic, kSetEnable, RtgEnableData);
}

constexpr unsigned long setRtgRequest()
{
    return _IOWR(kRtgMagic, kSetRtg, RtgGroupData);
}

constexpr unsigned long setRtgAttrRequest()
{
    return _IOWR(kRtgMagic, kSetRtgAttr, RtgStringData);
}

constexpr unsigned long beginFrameRequest()
{
    return _IOWR(kRtgMagic, kBeginFrameFreq, ProcStateData);
}

constexpr unsigned long endFrameRequest()
{
    return _IOWR(kRtgMagic, kEndFrameFreq, ProcStateData);
}

constexpr unsigned long setMarginRequest()
{
    return _IOWR(kRtgMagic, kSetMargin, ProcStateData);
}

constexpr unsigned long searchRtgRequest()
{
    return _IOWR(kRtgMagic, kSearchRtg, ProcStateData);
}

constexpr unsigned long getEnableRequest()
{
    return _IOWR(kRtgMagic, kGetEnable, RtgEnableData);
}

template <typename T>
RtgResult<T> failure(RtgError error, int system_error, std::string detail)
{
    return {std::nullopt, error, system_error, std::move(detail)};
}

bool validPriorityType(RtgPriorityType type) noexcept
{
    const auto value = static_cast<int>(type);
    return value >= static_cast<int>(RtgPriorityType::Vip) &&
           value <= static_cast<int>(RtgPriorityType::NormalTask);
}

} // namespace

LinuxRtg::~LinuxRtg()
{
    if (group_id_ > 0)
        destroyGroup(group_id_);
    if (fd_ >= 0)
        ::close(fd_);
}

bool LinuxRtg::available() noexcept
{
    return ::access("/proc/self/sched_rtg_ctrl", R_OK | W_OK) == 0;
}

RtgResult<bool> LinuxRtg::ensureOpen()
{
    if (fd_ >= 0)
        return {true, RtgError::None, 0, {}};

    fd_ = ::open("/proc/self/sched_rtg_ctrl", O_RDWR | O_CLOEXEC);
    if (fd_ < 0) {
        const int error = errno;
        return failure<bool>(error == ENOENT ? RtgError::Unavailable : RtgError::SystemError,
                             error, "无法打开 /proc/self/sched_rtg_ctrl");
    }
    return {true, RtgError::None, 0, {}};
}

RtgResult<LinuxRtg::IoctlResult> LinuxRtg::ioctlValue(
    unsigned long request, void* argument) const
{
    if (fd_ < 0)
        return failure<IoctlResult>(RtgError::SystemError, EBADF, "RTG 控制节点尚未打开");

    errno = 0;
    const long value = ::ioctl(fd_, request, argument);
    if (value < 0) {
        const int error = errno;
        const auto kind = error == ENOENT || error == ENODEV
            ? RtgError::Unavailable
            : (error == EINVAL ? RtgError::InvalidArgument : RtgError::SystemError);
        return failure<IoctlResult>(kind, error, "RTG ioctl 调用失败");
    }
    return {IoctlResult{value, 0}, RtgError::None, 0, {}};
}

RtgResult<bool> LinuxRtg::ioctlSuccess(
    unsigned long request, void* argument) const
{
    const auto result = ioctlValue(request, argument);
    if (!result)
        return failure<bool>(result.error, result.system_error, result.detail);
    return {true, RtgError::None, 0, {}};
}

RtgResult<bool> LinuxRtg::enable(std::string_view config)
{
    const auto opened = ensureOpen();
    if (!opened)
        return opened;
    if (config.empty() || config.size() >= kMaxDataLength)
        return failure<bool>(RtgError::InvalidArgument, EINVAL, "RTG 配置长度无效");

    std::string storage(config);
    RtgEnableData data{1, static_cast<int>(storage.size()), storage.data()};
    const auto result = ioctlSuccess(setEnableRequest(), &data);
    if (result)
        enabled_ = true;
    return result;
}

RtgResult<bool> LinuxRtg::disable()
{
    if (fd_ < 0)
        return {true, RtgError::None, 0, {}};

    RtgEnableData data{0, 0, nullptr};
    const auto result = ioctlSuccess(setEnableRequest(), &data);
    if (result)
        enabled_ = false;
    return result;
}

RtgResult<int> LinuxRtg::enabled()
{
    const auto opened = ensureOpen();
    if (!opened)
        return failure<int>(opened.error, opened.system_error, opened.detail);

    RtgEnableData data{0, 0, nullptr};
    const auto result = ioctlValue(getEnableRequest(), &data);
    if (!result)
        return failure<int>(result.error, result.system_error, result.detail);
    return {static_cast<int>(result.value->value), RtgError::None, 0, {}};
}

RtgResult<int> LinuxRtg::createGroup(RtgPriorityType type, int rt_thread_count)
{
    if (!validPriorityType(type) || rt_thread_count <= 0)
        return failure<int>(RtgError::InvalidArgument, EINVAL, "RTG 分组参数无效");

    RtgGroupData data{};
    data.command = kCreateGroup;
    data.group_type = static_cast<int>(type);
    data.rt_count = rt_thread_count;
    const auto result = ioctlValue(setRtgRequest(), &data);
    if (!result)
        return failure<int>(result.error, result.system_error, result.detail);
    if (result.value->value <= 0)
        return failure<int>(RtgError::Unavailable, ENOSPC, "内核未返回可用 RTG 分组");

    group_id_ = static_cast<int>(result.value->value);
    return {group_id_, RtgError::None, 0, {}};
}

RtgResult<int> LinuxRtg::addThread(
    int group_id, int tid, RtgPriorityType type)
{
    if (group_id <= 0 || tid <= 0 || !validPriorityType(type))
        return failure<int>(RtgError::InvalidArgument, EINVAL, "RTG 加线程参数无效");

    RtgGroupData data{};
    data.command = kAddThread;
    data.group_id = group_id;
    data.group_type = static_cast<int>(type);
    data.tid_count = 1;
    data.tids[0] = tid;
    const auto result = ioctlValue(setRtgRequest(), &data);
    if (!result)
        return failure<int>(result.error, result.system_error, result.detail);
    if (result.value->value != 0)
        return failure<int>(RtgError::InvalidArgument, EINVAL, "内核拒绝加入 RTG 线程");
    return {static_cast<int>(result.value->value), RtgError::None, 0, {}};
}

RtgResult<bool> LinuxRtg::setFrameAttributes(
    int group_id, int frame_rate, RtgPriorityType type)
{
    if (group_id <= 0 || frame_rate < 1 || frame_rate > 120 || !validPriorityType(type))
        return failure<bool>(RtgError::InvalidArgument, EINVAL, "RTG 帧属性参数无效");

    std::string storage = "rtgId:" + std::to_string(group_id) +
        ";rate:" + std::to_string(frame_rate) +
        ";type:" + std::to_string(static_cast<int>(type));
    RtgStringData data{0, static_cast<int>(storage.size()), storage.data()};
    return ioctlSuccess(setRtgAttrRequest(), &data);
}

RtgResult<bool> LinuxRtg::beginFrame(int margin)
{
    ProcStateData data{0, margin};
    return ioctlSuccess(beginFrameRequest(), &data);
}

RtgResult<bool> LinuxRtg::setMargin(int margin)
{
    ProcStateData data{0, margin};
    return ioctlSuccess(setMarginRequest(), &data);
}

RtgResult<bool> LinuxRtg::endFrame()
{
    ProcStateData data{0, 0};
    return ioctlSuccess(endFrameRequest(), &data);
}

RtgResult<int> LinuxRtg::searchGroup(int tid) const
{
    if (fd_ < 0 || tid <= 0)
        return failure<int>(RtgError::InvalidArgument, EINVAL, "RTG 查询参数无效");

    ProcStateData data{0, tid};
    const auto result = ioctlValue(searchRtgRequest(), &data);
    if (!result)
        return failure<int>(result.error, result.system_error, result.detail);
    return {static_cast<int>(result.value->value), RtgError::None, 0, {}};
}

RtgResult<bool> LinuxRtg::destroyGroup(int group_id)
{
    if (group_id <= 0)
        return failure<bool>(RtgError::InvalidArgument, EINVAL, "RTG 分组编号无效");

    RtgGroupData data{};
    data.command = kDestroyGroup;
    data.group_id = group_id;
    const auto result = ioctlSuccess(setRtgRequest(), &data);
    if (result && group_id_ == group_id)
        group_id_ = -1;
    return result;
}

std::string_view rtg_error_name(RtgError error) noexcept
{
    switch (error) {
    case RtgError::None: return "none";
    case RtgError::Disabled: return "disabled";
    case RtgError::Unavailable: return "unavailable";
    case RtgError::InvalidArgument: return "invalid_argument";
    case RtgError::SystemError: return "system_error";
    }
    return "unknown";
}

} // namespace frametune
