#include <QDir>
#include <QFile>
#include <QGuiApplication>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonArray>
#include <QOpenGLContext>
#include <QOpenGLFunctions>
#include <QPainter>
#include <QPolygonF>
#include <QQuickPaintedItem>
#include <QQuickWindow>
#include <QRegularExpression>
#include <QSaveFile>
#include <QSGRendererInterface>
#include <QSocketNotifier>
#include <QTimer>

#include "frametune/linux_rtg.hpp"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <csignal>
#include <condition_variable>
#include <cstdio>
#include <fstream>
#include <functional>
#include <future>
#include <limits>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <unordered_set>
#include <vector>

#include <fcntl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

namespace {
constexpr auto version = "1.0.0";
constexpr qint64 nsPerMs = 1'000'000;
constexpr qint64 maxSlots = 120'000;
constexpr qint64 burstCycle = 60, burstActive = 10;
volatile std::sig_atomic_t stopSignal = 0;

enum class RtgPolicy { None, Legacy, U2, U3, U4, U5 };
enum class MesaExperiment { Off, Vanilla, Control, Treatment };

qint64 nowNs();

QJsonObject observeScheduling(int tid, int group)
{
    sched_param params{};
    const int policy = sched_getscheduler(tid);
    if (policy < 0 || sched_getparam(tid, &params) != 0)
        throw std::runtime_error("无法观测线程调度策略");
    return {{"tid", tid}, {"group", group}, {"policy", policy}, {"priority", params.sched_priority}};
}

class RtgController {
public:
    enum class Stage {
        Build,
        Render,
        Submit,
    };

    explicit RtgController(int gui_tid, RtgPolicy policy, size_t maxFrames) : policy_(policy)
    {
        if (policy_ >= RtgPolicy::U3)
            frames_.reserve(maxFrames);
        if (!frametune::LinuxRtg::available())
            throw std::runtime_error("当前内核没有 RTG 控制节点");
        require(rtg_.enable(), "启用 RTG");
        const auto group = rtg_.createGroup(frametune::RtgPriorityType::Vip, 5);
        require(group, "创建 RTG 分组");
        group_id_ = *group.value;
        require(rtg_.setFrameAttributes(
                    group_id_, 60, frametune::RtgPriorityType::Vip),
                "设置 RTG 帧属性");
        require(rtg_.addThread(
                    group_id_, gui_tid, frametune::RtgPriorityType::Vip),
                "加入 GUI 线程");
        threads_.insert(gui_tid);
        joined_threads_ = 1;
    }

    ~RtgController()
    {
        endFrame();
        rtg_.disable();
    }

    int groupId() const noexcept { return group_id_; }
    bool legacy() const noexcept { return policy_ == RtgPolicy::Legacy; }

    QJsonObject observeMember(int tid, bool expected)
    {
        const auto found = rtg_.searchGroup(tid);
        require(found, "查询 RTG 组成员");
        if (*found.value != (expected ? group_id_ : 0))
            throw std::runtime_error("实际 RTG 分组与设定不符");
        return observeScheduling(tid, *found.value);
    }

    void releaseExperimentGroup()
    {
        require(rtg_.destroyGroup(group_id_), "销毁实验 RTG 组");
    }

    void beginRevision(qint64 revision)
    {
        if (policy_ < RtgPolicy::U3)
            return;
        std::lock_guard lock(mutex_);
        if (!closeRevision("superseded") || !checked(rtg_.beginFrame(0), "开始修订"))
            return;
        frames_.push_back({revision, nowNs()});
        active_ = true;
        ++begun_frames_;
        if (policy_ >= RtgPolicy::U4 && checked(rtg_.setMargin(-3), "设置 Build 裕量"))
            frames_.back().build = nowNs();
    }

    void renderRevision(qint64 revision, bool beforeSubmit)
    {
        if (policy_ < RtgPolicy::U4 || !revision)
            return;
        std::lock_guard lock(mutex_);
        if (!active_ || frames_.back().revision != revision)
            return;
        auto &row = frames_.back();
        auto &stamp = beforeSubmit ? row.preSubmit : row.render;
        if (!stamp && checked(rtg_.setMargin(beforeSubmit ? -13 : -5), "设置渲染阶段裕量"))
            stamp = nowNs();
    }

    void endRevision(qint64 revision, const char *reason)
    {
        if (policy_ < RtgPolicy::U3)
            return;
        std::lock_guard lock(mutex_);
        if (active_ && (!revision || frames_.back().revision == revision))
            closeRevision(reason);
    }

    bool save(const QString &path) const
    {
        QSaveFile file(path);
        if (!file.open(QIODevice::WriteOnly))
            return false;
        const QByteArray header("revision,begin_ns,build_ns,render_ns,pre_submit_ns,end_ns,end_reason\n");
        if (file.write(header) != header.size())
            return false;
        for (const auto &frame : frames_) {
            QByteArray row;
            for (auto value : {frame.revision, frame.begin, frame.build, frame.render, frame.preSubmit, frame.end})
                row += QByteArray::number(value) + ',';
            row += QByteArray(frame.reason) + '\n';
            if (file.write(row) != row.size())
                return false;
        }
        return file.commit();
    }

    bool ensureThread(int tid)
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (threads_.count(tid))
            return true;
        const auto result = rtg_.addThread(
            group_id_, tid, frametune::RtgPriorityType::Vip);
        if (!result) {
            setError("加入 RTG 线程", result);
            return false;
        }
        threads_.insert(tid);
        joined_threads_++;
        return true;
    }

    bool beginFrame()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (active_)
            return true;
        const auto result = rtg_.beginFrame(0);
        if (!result) {
            setError("开始帧", result);
            return false;
        }
        active_ = true;
        begun_frames_++;
        return true;
    }

    bool setStage(Stage stage)
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!active_)
            return true;
        const int margin = stage == Stage::Build
            ? -3
            : (stage == Stage::Render ? -5 : -13);
        const auto result = rtg_.setMargin(margin);
        if (!result) {
            setError("设置帧阶段裕量", result);
            return false;
        }
        return true;
    }

    bool endFrame()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!active_)
            return true;
        const auto result = rtg_.endFrame();
        if (!result) {
            setError("结束帧", result);
            return false;
        }
        active_ = false;
        ended_frames_++;
        return true;
    }

    std::uint64_t joinedThreads() const
    {
        std::lock_guard<std::mutex> lock(mutex_);
        return joined_threads_;
    }

    std::uint64_t begunFrames() const
    {
        std::lock_guard<std::mutex> lock(mutex_);
        return begun_frames_;
    }

    std::uint64_t endedFrames() const
    {
        std::lock_guard<std::mutex> lock(mutex_);
        return ended_frames_;
    }

    std::string error() const
    {
        std::lock_guard<std::mutex> lock(mutex_);
        return error_;
    }

private:
    struct HintFrame {
        qint64 revision, begin, build = 0, render = 0, preSubmit = 0, end = 0;
        const char *reason = "";
    };

    template <typename T>
    bool checked(const frametune::RtgResult<T> &result, const char *operation)
    {
        if (!result)
            setError(operation, result);
        return bool(result);
    }

    bool closeRevision(const char *reason)
    {
        if (!active_)
            return true;
        if (!checked(rtg_.endFrame(), "关闭修订"))
            return false;
        frames_.back().end = nowNs();
        frames_.back().reason = reason;
        active_ = false;
        ++ended_frames_;
        return true;
    }

    template <typename T>
    void require(const frametune::RtgResult<T>& result, const char* operation)
    {
        if (!result) {
            throw std::runtime_error(
                std::string(operation) + "失败：" +
                std::string(frametune::rtg_error_name(result.error)) +
                "，errno=" + std::to_string(result.system_error));
        }
    }

    template <typename T>
    void setError(const char* operation, const frametune::RtgResult<T>& result)
    {
        if (error_.empty()) {
            error_ = std::string(operation) + "失败：" +
                std::string(frametune::rtg_error_name(result.error)) +
                "，errno=" + std::to_string(result.system_error);
        }
    }

    frametune::LinuxRtg rtg_;
    RtgPolicy policy_;
    std::vector<HintFrame> frames_;
    int group_id_{-1};
    bool active_{};
    std::uint64_t joined_threads_{};
    std::uint64_t begun_frames_{};
    std::uint64_t ended_frames_{};
    std::unordered_set<int> threads_{};
    mutable std::mutex mutex_;
    std::string error_;
};

qint64 nowNs()
{
    timespec time{};
    if (clock_gettime(CLOCK_MONOTONIC, &time) != 0)
        std::terminate();
    return time.tv_sec * qint64{1'000'000'000} + time.tv_nsec;
}

qint64 currentTid() { return syscall(SYS_gettid); }

QJsonObject readConfig(const QDir &directory)
{
    QFile file(directory.filePath("config.json"));
    if (!file.open(QIODevice::ReadOnly))
        throw std::runtime_error("无法读取 config.json");
    QJsonParseError error;
    const auto doc = QJsonDocument::fromJson(file.readAll(), &error);
    if (!doc.isObject() || error.error != QJsonParseError::NoError)
        throw std::runtime_error("config.json 必须是 JSON 对象");
    return doc.object();
}

enum Kind {
    ThreadStart, ThreadEnd, Request, Skipped, StageBegin, StageEnd,
    FrameBegin, Consume, RenderBegin, RenderEnd, Submit, Loss
};
constexpr const char *eventNames[]{
    "THREAD_START", "THREAD_END", "UPDATE_REQUEST", "UPDATE_SKIPPED", "STAGE_BEGIN", "STAGE_END",
    "FRAME_BEGIN", "SYNC_CONSUME", "RENDER_BEGIN", "RENDER_END", "FRAME_SUBMIT", "LOSS"
};

struct Event {
    qint64 time;
    Kind kind;
    qint64 update = 0, revision = 0, frame = 0, stage = 0, planned = 0, dropped = 0;
};

struct Lane {
    const char *key;
    qint64 tid = 0, ticks = 0, registered = 0, exited = 0;
    int nice = 0;
    std::vector<Event> events{};
    qint64 dropped = 0;

    void record(Event event)
    {
        if (events.size() < events.capacity())
            events.push_back(event);
        else
            ++dropped;
    }

    void begin()
    {
        tid = currentTid();
        std::ifstream file("/proc/self/task/" + std::to_string(tid) + "/stat");
        std::string line, field;
        std::getline(file, line);
        const auto end = line.rfind(')');
        if (end == std::string::npos)
            throw std::runtime_error("无法读取线程 stat");
        std::istringstream fields(line.substr(end + 1));
        for (int number = 3; number <= 22; ++number)
            if (!(fields >> field))
                throw std::runtime_error("线程 stat 缺少 starttime");
        ticks = std::stoll(field);
        errno = 0;
        nice = getpriority(PRIO_PROCESS, static_cast<id_t>(tid));
        if (errno != 0)
            throw std::runtime_error("无法读取线程 nice");
        registered = nowNs();
        record({registered, ThreadStart});
    }

    void end()
    {
        exited = nowNs();
        record({exited, ThreadEnd});
    }

    QJsonObject identity(const QJsonArray &roles) const
    {
        return {{"thread_key", key}, {"pid", getpid()}, {"tid", tid}, {"starttime_ticks", ticks},
                {"roles", roles}, {"original_nice", nice}, {"registered_ns", registered},
                {"exited_ns", exited ? QJsonValue(exited) : QJsonValue(QJsonValue::Null)}};
    }
};

class FrameHelper {
public:
    FrameHelper(size_t capacity, quint64 seed) : jobs(capacity), seed(seed)
    {
        std::promise<void> started;
        auto ready = started.get_future();
        lane.events.reserve(2);
        worker = std::thread([this, started = std::move(started)]() mutable {
            try {
                lane.begin();
                started.set_value();
            } catch (...) {
                started.set_exception(std::current_exception());
                return;
            }
            work();
            lane.end();
        });
        try {
            ready.get();
        } catch (...) {
            worker.join();
            throw;
        }
    }

    ~FrameHelper() { stop(); }

    void submit(qint64 update)
    {
        {
            std::lock_guard lock(mutex);
            jobs[queued++].update = update;
        }
        changed.notify_all();
    }

    quint32 consume(size_t revision)
    {
        std::unique_lock lock(mutex);
        changed.wait(lock, [&] { return completed >= revision; });
        auto &job = jobs[revision - 1];
        job.consumed = nowNs();
        return job.value;
    }

    void stop()
    {
        if (worker.joinable()) {
            {
                std::lock_guard lock(mutex);
                stopping = true;
            }
            changed.notify_all();
            worker.join();
        }
    }

    QJsonObject identity() const { return lane.identity({"frame_helper"}); }
    int tid() const { return int(lane.tid); }

    bool save(const QString &path) const
    {
        QSaveFile file(path);
        if (!file.open(QIODevice::WriteOnly))
            return false;
        QByteArray header("revision,update_id,started_ns,completed_ns,consumed_ns,value\n");
        if (file.write(header) != header.size())
            return false;
        for (size_t i = 0; i < completed; ++i) {
            const auto &job = jobs[i];
            const auto row = QByteArray::number(qulonglong(i + 1)) + ',' + QByteArray::number(job.update)
                + ',' + QByteArray::number(job.started) + ',' + QByteArray::number(job.completed)
                + ',' + QByteArray::number(job.consumed) + ',' + QByteArray::number(job.value) + '\n';
            if (file.write(row) != row.size())
                return false;
        }
        return file.commit();
    }

private:
    struct Job {
        qint64 update = 0, started = 0, completed = 0, consumed = 0;
        quint32 value = 0;
    };
    Lane lane{"frame-helper-1"};
    std::vector<Job> jobs;
    quint64 seed;
    std::mutex mutex;
    std::condition_variable changed;
    std::thread worker;
    size_t queued = 0, completed = 0;
    bool stopping = false;

    void work()
    {
        std::unique_lock lock(mutex);
        while (true) {
            changed.wait(lock, [&] { return stopping || completed < queued; });
            if (completed == queued)
                return;
            auto &job = jobs[completed];
            lock.unlock();
            job.started = nowNs();
            // 两边都执行固定轮数；用绝对槽位作输入，跳过前序帧不会改变结果。
            quint32 value = quint32(seed) ^ quint32(seed >> 32) ^ (quint32(job.update) * 0x9e3779b9U);
            for (int i = 0; i < 262144; ++i) {
                value ^= value << 13;
                value ^= value >> 17;
                value ^= value << 5;
                value += 0x9e3779b9U;
            }
            lock.lock();
            job.value = value;
            job.completed = nowNs();
            ++completed;
            changed.notify_all();
        }
    }
};

class Waveform : public QQuickPaintedItem {
public:
    explicit Waveform(QQuickItem *parent) : QQuickPaintedItem(parent)
    {
        setFillColor(QColor("#101928"));
    }

    std::function<void(qint64)> consumed;

    void prepare(qsizetype count) { points.resize(count); }

    void applyHelperValue(quint32 value)
    {
        // 保持绘制点数不变。依赖侧的最后一个点来自本帧辅助计算。
        points.last().setY(height() * (0.2 + 0.6 * (value & 0xffffU) / 65535.0));
    }

    void compute(quint64 seed, qint64 id, qint64 revision, int transforms)
    {
        // 每个点执行相同轮数；槽位决定输入，跳过前序槽位不会改变结果。
        const auto width = this->width();
        const auto height = this->height();
        quint32 state = quint32(seed) ^ quint32(seed >> 32) ^ (quint32(id) * 0x9e3779b9U);
        for (qsizetype i = 0; i < points.size(); ++i) {
            for (int j = 0; j < transforms; ++j) {
                state ^= state << 13;
                state ^= state >> 17;
                state ^= state << 5;
                state += 0x9e3779b9U;
            }
            points[i] = {width * i / std::max<qsizetype>(points.size() - 1, 1),
                         height * (0.2 + 0.6 * (state & 0xffffU) / 65535.0)};
        }
        stagedRevision = revision;
    }

    void paint(QPainter *painter) override
    {
        // Qt 在场景同步期间调用 paint，GUI 线程不会同时修改数据。
        painter->setPen(QPen(QColor("#60d8c8"), 1));
        if (!points.isEmpty())
            painter->drawPolyline(points);
        if (consumed)
            consumed(stagedRevision);
    }

private:
    QPolygonF points;
    qint64 stagedRevision = 0;
};

QString graphicsName(QSGRendererInterface::GraphicsApi api)
{
    switch (api) {
    case QSGRendererInterface::Software: return "software";
    case QSGRendererInterface::OpenGL: return "opengl";
    case QSGRendererInterface::Vulkan: return "vulkan";
    case QSGRendererInterface::Null: return "null";
    default: return "unknown";
    }
}

class Run : public QObject {
public:
    Run(const QString &runDirectory, RtgPolicy policy, MesaExperiment experiment)
        : directory(runDirectory), policy(policy), experiment(experiment)
    {
        const auto config = readConfig(directory);
        runId = config.value("run_id").toString();
        const auto workload = config.value("workload").toObject();
        const auto measurement = config.value("measurement").toObject();
        const auto profile = workload.value("profile").toString();
        const auto scene = workload.value("scene_id").toString();
        const bool helperDetached = scene == "waveform-helper-detached-v1" || scene == "waveform-burst-helper-detached-v1";
        helperRequired = scene == "waveform-helper-required-v1" || scene == "waveform-burst-helper-required-v1";
        burst = scene == "waveform-burst-v1" || scene == "waveform-burst-helper-detached-v1" ||
            scene == "waveform-burst-helper-required-v1";
        const bool withHelper = helperDetached || helperRequired;
        if (policy == RtgPolicy::U5 && !helperRequired)
            throw std::runtime_error("U5 只用于帧实际依赖辅助结果的场景");
        if (experiment != MesaExperiment::Off && (scene != "waveform-burst-helper-detached-v1" ||
            policy != (experiment == MesaExperiment::Vanilla ? RtgPolicy::None : RtgPolicy::U2)))
            throw std::runtime_error("软件渲染组成员实验仅用于 T6 detached 的 vanilla 或 U2");
        if (experiment == MesaExperiment::Vanilla && frametune::LinuxRtg::available())
            throw std::runtime_error("vanilla 不应暴露 RTG 控制接口");
        if (config.value("schema_version").toString() != version ||
            !QRegularExpression("^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$").match(runId).hasMatch() ||
            (scene != "waveform-v1" && scene != "waveform-burst-v1" && !withHelper) ||
            ((burst || withHelper) && profile != "heavy") ||
            (profile != "light" && profile != "heavy") || !measurement.value("start_at_ns").isNull())
            throw std::runtime_error("demo 需要连续或突发波形及等待握手的 v1 配置");
        const auto samples = workload.value("samples_per_update").toInteger(-1);
        const auto rounds = workload.value("transforms_per_sample").toInteger(-1);
        const auto inputSeed = workload.value("seed").toInteger(-1);
        const auto warmup = measurement.value("warmup_ns").toInteger(-1);
        const auto duration = measurement.value("duration_ns").toInteger(-1);
        period = workload.value("update_period_ns").toInteger(-1);
        if (samples < 2 || samples > 16384 || rounds < 1 || rounds > 1024 || inputSeed < 0 ||
            period < 1 || warmup < 0 || duration < 1 || warmup > maxRunNs || duration > maxRunNs - warmup)
            throw std::runtime_error("demo 工作量或窗口超出实现范围");
        span = warmup + duration;
        slotCount = 1 + (span - 1) / period;
        if (slotCount > maxSlots)
            throw std::runtime_error("demo 更新槽位超过 120000");
        seed = inputSeed;
        transforms = int(rounds);

        gui.events.reserve(size_t(slotCount) * 3 + 4096);
        render.events.reserve(size_t(slotCount) * 5 + 4096);
        // 基本循环的两个角色使用同一个缓冲区和线程身份。
        gui.events.reserve(gui.events.capacity() + render.events.capacity());
        gui.begin();
        if (policy != RtgPolicy::None)
            rtgController = std::make_unique<RtgController>(int(gui.tid), policy, size_t(slotCount));
        if (withHelper)
            helper = std::make_unique<FrameHelper>(size_t(slotCount), seed);

        window = std::make_unique<QQuickWindow>();
        window->setTitle(QStringLiteral("FrameTune · ") + scene);
        window->resize(960, 540);
        window->setPersistentGraphics(true);
        window->setPersistentSceneGraph(true);
        item = new Waveform(window->contentItem());
        item->setSize(QSizeF(window->width(), window->height()));
        connect(window.get(), &QQuickWindow::widthChanged, this, [this] { item->setWidth(window->width()); });
        connect(window.get(), &QQuickWindow::heightChanged, this, [this] { item->setHeight(window->height()); });
        item->prepare(samples);
        item->compute(seed, 0, 0, 1);
        item->consumed = [this](qint64 revision) {
            paintedRevision = revision;
            framePaintedRevision = revision;
            if (frame && revision)
                renderLane().record({nowNs(), Consume, 0, revision, frame});
        };
        connect(window.get(), &QQuickWindow::beforeFrameBegin, this, [this] {
            frame = recording.load(std::memory_order_acquire) ? ++frameCount : 0;
            frameEnded = false;
            framePaintedRevision = 0;
            if (frame)
                renderLane().record({nowNs(), FrameBegin, 0, 0, frame});
        }, Qt::DirectConnection);
        connect(window.get(), &QQuickWindow::beforeRendering, this, [this] {
            if (this->experiment != MesaExperiment::Off && !swapInitialized) {
                if (auto *context = QOpenGLContext::currentContext())
                    renderer = QString::fromLatin1(reinterpret_cast<const char *>(context->functions()->glGetString(GL_RENDERER)));
            }
            if (frame)
                renderLane().record({nowNs(), RenderBegin, 0, 0, frame});
            if (rtgController && rtgController->legacy()) {
                rtgController->ensureThread(int(currentTid()));
                rtgController->setStage(RtgController::Stage::Render);
            } else if (rtgController && frame)
                rtgController->renderRevision(framePaintedRevision, false);
        }, Qt::DirectConnection);
        connect(window.get(), &QQuickWindow::afterRendering, this, [this] {
            if (frame)
                renderLane().record({nowNs(), RenderEnd, 0, 0, frame});
            if (frame && rtgController && !rtgController->legacy())
                rtgController->renderRevision(framePaintedRevision, true);
        }, Qt::DirectConnection);
        connect(window.get(), &QQuickWindow::frameSwapped, this,
                [this, source = window.get()] { onSwap(*source); }, Qt::DirectConnection);
        connect(window.get(), &QQuickWindow::sceneGraphInvalidated, this, [this] {
            if (closing.load(std::memory_order_acquire) && render.tid && currentTid() == render.tid && !render.exited)
                render.end();
        }, Qt::DirectConnection);
        connect(window.get(), &QQuickWindow::sceneGraphError, this, [this](auto, const QString &message) {
            fail(message, 3);
        }, Qt::QueuedConnection);
        connect(window.get(), &QQuickWindow::visibilityChanged, this, [this](auto visibility) {
            if (visibility == QWindow::Hidden && !finished && !drained)
                fail("运行期间窗口隐藏", 3);
        }, Qt::QueuedConnection);

        timer.setSingleShot(true);
        timer.setTimerType(Qt::PreciseTimer);
        connect(&timer, &QTimer::timeout, this, [this] { tick(); });
        watchdog.setInterval(50);
        connect(&watchdog, &QTimer::timeout, this, [this] {
            if (stopSignal)
                fail(QString("收到信号 %1").arg(stopSignal), 128 + stopSignal);
        });
        watchdog.start();
        if (fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK) < 0)
            throw std::runtime_error("无法初始化 stdin");
        stdinNotifier = std::make_unique<QSocketNotifier>(STDIN_FILENO, QSocketNotifier::Read);
        connect(stdinNotifier.get(), &QSocketNotifier::activated, this, [this] { readStdin(); });
        QTimer::singleShot(15000, this, [this] { if (!ready) fail("首帧初始化超时", 3); });
        window->show();
    }

    ~Run() override
    {
        closing.store(true, std::memory_order_release);
        window.reset();
        if (exporter.joinable())
            exporter.join();
    }

private:
    static constexpr qint64 maxRunNs = 600'000'000'000;
    QDir directory;
    QString runId, backend;
    RtgPolicy policy;
    MesaExperiment experiment;
    QJsonObject membership;
    QJsonObject mesaMembers;
    QString renderer;
    Lane gui{"gui-1"}, render{"render-1"};
    QTimer timer, watchdog;
    std::unique_ptr<QSocketNotifier> stdinNotifier;
    std::unique_ptr<QQuickWindow> window;
    Waveform *item = nullptr;
    std::unique_ptr<RtgController> rtgController;
    std::unique_ptr<FrameHelper> helper;
    QByteArray commands;
    std::thread exporter;
    std::atomic<bool> recording{false}, closing{false};
    bool swapInitialized = false, frameEnded = false;
    bool ready = false, drained = false, finished = false;
    bool burst = false, helperRequired = false;
    qint64 period = 0, span = 0, slotCount = 0, start = 0, nextSlot = 1, revision = 0;
    qint64 frameCount = 0, frame = 0, paintedRevision = 0, framePaintedRevision = 0;
    quint64 seed = 0;
    int transforms = 0;

    Lane &renderLane() { return render.tid ? render : gui; }

    bool mesaTarget(const QString &name) const
    {
        return experiment == MesaExperiment::Treatment && name != "llvmpipe-0";
    }

    QJsonObject mesaSnapshot(bool join, bool released = false)
    {
        // 只认已确认渲染器进程自身的 worker；名字只用于这组固定 VM 实验。
        QJsonObject members;
        const QDir tasks("/proc/self/task");
        const QRegularExpression names("^llvmpipe-[0-3]$");
        for (const auto &entry : tasks.entryList(QDir::Dirs | QDir::NoDotAndDotDot)) {
            bool valid = false;
            const int tid = entry.toInt(&valid);
            if (!valid || tid <= 0)
                continue;
            QFile stat(tasks.filePath(entry + "/stat"));
            if (!stat.open(QIODevice::ReadOnly))
                continue;
            const QByteArray row = stat.readAll();
            const int left = row.indexOf('('), right = row.lastIndexOf(')');
            if (left < 0 || right <= left)
                continue;
            const auto name = QString::fromLatin1(row.mid(left + 1, right - left - 1));
            if (!names.match(name).hasMatch())
                continue;
            const auto fields = row.mid(right + 2).simplified().split(' ');
            if (members.contains(name) || fields.size() <= 19)
                throw std::runtime_error("Mesa worker 身份不唯一或 stat 不完整");
            const auto startTicks = fields.at(19).toLongLong(&valid);
            if (!valid || startTicks <= 0)
                throw std::runtime_error("Mesa worker starttime 无效");
            const auto before = mesaMembers.value(name).toObject();
            if (!join && (before.value("tid").toInt() != tid || before.value("starttime_ticks").toInteger() != startTicks))
                throw std::runtime_error("Mesa worker 生命周期变化");
            if (join && mesaTarget(name)) {
                rtgController->observeMember(tid, false);
                if (!rtgController->ensureThread(tid))
                    throw std::runtime_error(rtgController->error());
            }
            // vanilla 内核在启动时验收 RTG 已关闭；这里只读调度状态，不发送 ioctl。
            auto observed = rtgController ? rtgController->observeMember(tid, !released && mesaTarget(name))
                                          : observeScheduling(tid, 0);
            observed["pid"] = getpid();
            observed["starttime_ticks"] = startTicks;
            members[name] = observed;
        }
        if (members.size() != 4)
            throw std::runtime_error("没有观察到预期的四个同进程 Mesa worker");
        return members;
    }

    QJsonArray identities() const
    {
        auto threads = render.tid ? QJsonArray{gui.identity({"gui"}), render.identity({"render"})}
                                  : QJsonArray{gui.identity({"gui", "render"})};
        if (helper)
            threads.append(helper->identity());
        return threads;
    }

    void lifecycle(const QString &event, const QJsonObject &details = {}, const QJsonArray &threads = {})
    {
        const QJsonObject message{{"schema_version", version}, {"run_id", runId}, {"module", "demo"},
                                  {"event", event}, {"timestamp_ns", nowNs()}, {"pid", getpid()},
                                  {"details", details}, {"threads", threads}};
        const auto bytes = QJsonDocument(message).toJson(QJsonDocument::Compact) + '\n';
        std::fwrite(bytes.constData(), 1, size_t(bytes.size()), stdout);
        std::fflush(stdout);
    }

    void onSwap(QQuickWindow &source)
    {
        if (!swapInitialized) {
            swapInitialized = true;
            try {
                if (currentTid() != gui.tid)
                    render.begin();
                const auto actualBackend = graphicsName(source.rendererInterface()->graphicsApi());
                QMetaObject::invokeMethod(this, [this, actualBackend] {
                    if (finished)
                        return;
                    if (actualBackend == "unknown" || actualBackend == "null") {
                        fail("没有可用的 Qt Quick 图形后端", 3);
                        return;
                    }
                    if (rtgController && !rtgController->legacy()) {
                        try {
                            const auto renderTid = int(render.tid ? render.tid : gui.tid);
                            if (!rtgController->ensureThread(renderTid) ||
                                (policy == RtgPolicy::U5 && !rtgController->ensureThread(helper->tid())))
                                throw std::runtime_error(rtgController->error());
                            membership = {{"gui", rtgController->observeMember(int(gui.tid), true)},
                                          {"render", rtgController->observeMember(renderTid, true)}};
                            if (helper)
                                membership["frame_helper"] = rtgController->observeMember(helper->tid(), policy == RtgPolicy::U5);
                        } catch (const std::exception &error) {
                            fail(QString::fromUtf8(error.what()), 6);
                            return;
                        }
                    }
                    if (experiment != MesaExperiment::Off) {
                        try {
                            if (actualBackend != "opengl" || !render.tid || !renderer.contains("llvmpipe", Qt::CaseInsensitive))
                                throw std::runtime_error("需要线程化 OpenGL llvmpipe 渲染器");
                            mesaMembers = mesaSnapshot(true);
                        } catch (const std::exception &error) {
                            fail(QString::fromUtf8(error.what()), 6);
                            return;
                        }
                    }
                    backend = actualBackend;
                    ready = true;
                    lifecycle("ready", {{"version", version}, {"qt_version", qVersion()},
                        {"graphics_backend", backend}, {"render_loop", render.tid ? "threaded" : "basic"},
                        {"platform", QGuiApplication::platformName()},
                        {"rtg_group", rtgController ? QJsonValue(rtgController->groupId()) : QJsonValue()},
                        {"mesa_renderer", renderer}, {"mesa_members", mesaMembers},
                        {"rtg_membership", membership}},
                        identities());
                }, Qt::QueuedConnection);
            } catch (const std::exception &error) {
                const QString message = QString::fromUtf8(error.what());
                QMetaObject::invokeMethod(this, [this, message] { fail(message, 4); }, Qt::QueuedConnection);
            }
        }
        if (frame && !frameEnded && paintedRevision) {
            renderLane().record({nowNs(), Submit, 0, paintedRevision, frame});
            if (rtgController && rtgController->legacy()) {
                rtgController->ensureThread(int(currentTid()));
                rtgController->setStage(RtgController::Stage::Submit);
                rtgController->endFrame();
            } else if (rtgController && framePaintedRevision)
                rtgController->endRevision(framePaintedRevision, "submit");
            frameEnded = true;
        }
    }

    void readStdin()
    {
        char buf[4096];
        const auto size = ::read(STDIN_FILENO, buf, sizeof(buf));
        if (size < 0 && (errno == EAGAIN || errno == EINTR))
            return;
        if (size <= 0) {
            fail("stdin 中断", 5);
            return;
        }
        commands.append(buf, size);
        while (!finished && commands.contains('\n')) {
            const auto pos = commands.indexOf('\n');
            const auto msg = QJsonDocument::fromJson(commands.first(pos)).object();
            commands.remove(0, pos + 1);
            if (msg.value("schema_version").toString() != version || msg.value("run_id").toString() != runId) {
                fail("命令身份不匹配", 2);
                return;
            }
            const auto command = msg.value("command").toString();
            if (command == "start" && ready && !start) {
                const auto value = msg.value("start_at_ns").toInteger(-1);
                try {
                    const auto config = readConfig(directory);
                    if (config.value("run_id").toString() != runId || value != config.value("measurement").toObject()
                            .value("start_at_ns").toInteger(-1) || value <= nowNs() ||
                        value > std::numeric_limits<qint64>::max() - span)
                        throw std::runtime_error("共同起点已错过、溢出或与配置不符");
                    start = value;
                    schedule(start);
                } catch (const std::exception &error) {
                    fail(QString::fromUtf8(error.what()), 2);
                }
            } else if (command == "stop" && drained && msg.value("start_at_ns").isNull()) {
                finish({}, 0);
            } else {
                fail("命令顺序或参数无效", 2);
            }
        }
        if (commands.size() > 16384)
            fail("命令过长", 2);
    }

    void schedule(qint64 deadline)
    {
        const auto remaining = std::max<qint64>(0, deadline - nowNs());
        timer.start(int(remaining / nsPerMs + (remaining % nsPerMs != 0)));
    }

    void tick()
    {
        const auto time = nowNs();
        const auto end = start + span;
        if (time < start) {
            schedule(start);
            return;
        }
        if (nextSlot <= slotCount) {
            const auto latest = time < end ? 1 + (time - start) / period : slotCount;
            // 迟到时只做当前槽位；更早的槽位明确跳过，绝对起点不变。
            for (; nextSlot < latest || (time >= end && nextSlot <= slotCount); advanceSlot())
                gui.record({time, Skipped, nextSlot, 0, 0, 0, start + (nextSlot - 1) * period});
            if (nextSlot <= slotCount && nextSlot == latest) {
                const auto id = nextSlot;
                advanceSlot();
                ++revision;
                recording.store(true, std::memory_order_release);
                gui.record({time, Request, id, revision, 0, 0, start + (id - 1) * period});
                gui.record({nowNs(), StageBegin, 0, revision, 0, revision});
                if (rtgController && rtgController->legacy()) {
                    rtgController->ensureThread(int(currentTid()));
                    if (rtgController->beginFrame())
                        rtgController->setStage(RtgController::Stage::Build);
                } else if (rtgController)
                    rtgController->beginRevision(revision);
                if (helper)
                    helper->submit(id);
                item->compute(seed, id, revision, transforms);
                if (helperRequired)
                    item->applyHelperValue(helper->consume(size_t(revision)));
                gui.record({nowNs(), StageEnd, 0, revision, 0, revision});
                item->update();
            }
        }
        if (time >= end) {
            QTimer::singleShot(250, this, [this] {
                if (finished)
                    return;
                recording.store(false, std::memory_order_release);
                drained = true;
                lifecycle("drained");
            });
        } else {
            schedule(nextSlot <= slotCount ? start + (nextSlot - 1) * period : end);
        }
    }

    void advanceSlot()
    {
        ++nextSlot;
        // 保留绝对槽号，但空闲槽不唤醒计时器，也不生成请求或跳过记录。
        if (burst && (nextSlot - 1) % burstCycle == burstActive)
            nextSlot += burstCycle - burstActive;
    }

    bool writeCsv(qint64 lost)
    {
        QSaveFile file(directory.filePath("app_events.csv"));
        if (!file.open(QIODevice::WriteOnly))
            return false;
        auto line = QByteArray("schema_version,run_id,seq,timestamp_ns,thread_key,event,update_id,revision,frame_id,stage_id,planned_ns,dropped_count\n");
        if (file.write(line) != line.size())
            return false;
        qint64 seq = 0;
        const auto id = runId.toUtf8();
        auto emitRow = [&](const Event &event, const char *key) {
            line = QByteArray(version) + ',' + id + ',' + QByteArray::number(++seq) + ',' +
                QByteArray::number(event.time) + ',' + key + ',' + eventNames[event.kind];
            for (const auto field : {event.update, event.revision, event.frame, event.stage, event.planned, event.dropped}) {
                line += ',';
                if (field)
                    line += QByteArray::number(field);
            }
            line += '\n';
            return file.write(line) == line.size();
        };
        // 停止渲染后合并单生产者缓冲区，再写盘；热路径没有文件 I/O。
        auto a = gui.events.cbegin(), b = render.events.cbegin();
        while (a != gui.events.cend() || b != render.events.cend()) {
            const bool fromGui = b == render.events.cend() || (a != gui.events.cend() && a->time <= b->time);
            if (!emitRow(fromGui ? *a++ : *b++, fromGui ? gui.key : render.key))
                return false;
        }
        if (lost && !emitRow({nowNs(), Loss, 0, 0, 0, 0, 0, lost}, ""))
            return false;
        return file.commit();
    }

    void fail(const QString &why, int code) { finish(why, code); }

    void finish(QString why, int code)
    {
        if (finished)
            return;
        finished = true;
        timer.stop();
        watchdog.stop();
        stdinNotifier->setEnabled(false);
        recording.store(false, std::memory_order_release);
        closing.store(true, std::memory_order_release);
        if (rtgController && rtgController->legacy())
            rtgController->endFrame();
        else if (rtgController)
            rtgController->endRevision(0, "drain");
        if (rtgController && !rtgController->error().empty() &&
            code == 0 && why.isEmpty()) {
            why = QString::fromStdString(rtgController->error());
            code = 6;
        }
        QJsonObject released;
        if (experiment != MesaExperiment::Off && !code && !mesaMembers.isEmpty()) {
            try {
                if (mesaSnapshot(false) != mesaMembers)
                    throw std::runtime_error("运行前后 Mesa RTG 成员或实际优先级不一致");
                if (rtgController)
                    rtgController->releaseExperimentGroup();
                released = mesaSnapshot(false, true);
            } catch (const std::exception &error) {
                why = QString::fromUtf8(error.what());
                code = 6;
            }
        }
        window.reset(); // 析构结束后渲染线程不再写事件。
        if (helper)
            helper->stop();
        gui.end();
        if (render.tid && !render.exited) {
            render.end(); // 最晚以窗口清理完成作为探针停止的观测边界。
        }
        const auto lost = gui.dropped + render.dropped;
        const auto rtg_error = rtgController
            ? QString::fromStdString(rtgController->error())
            : QString{};
        const auto rtg_joined_threads = rtgController
            ? rtgController->joinedThreads()
            : 0;
        const auto rtg_begun_frames = rtgController
            ? rtgController->begunFrames()
            : 0;
        const auto rtg_ended_frames = rtgController
            ? rtgController->endedFrames()
            : 0;
        exporter = std::thread([this, why, code, lost, rtg_error, released,
                                rtg_joined_threads, rtg_begun_frames,
                                rtg_ended_frames] {
            const bool saved = writeCsv(lost) && (!helper || helper->save(directory.filePath("frame_helper.csv"))) &&
                (!rtgController || rtgController->legacy() || rtgController->save(directory.filePath("rtg_hints.csv")));
            QMetaObject::invokeMethod(this, [this, why, code, lost, saved, released,
                                             rtg_error,
                                             rtg_joined_threads, rtg_begun_frames,
                                             rtg_ended_frames] {
                if (!saved || code) {
                    const auto message = saved ? why : (why.isEmpty() ? "应用事件导出失败" : why + "；应用事件导出失败");
                    lifecycle("error", {{"message", message}, {"lost_events", saved ? QJsonValue(lost) : QJsonValue()}});
                } else {
                    lifecycle("done", {{"lost_events", lost},
                                       {"mesa_released", released},
                                       {"rtg_error", rtg_error},
                                       {"rtg_joined_threads", static_cast<qint64>(rtg_joined_threads)},
                                       {"rtg_begun_frames", static_cast<qint64>(rtg_begun_frames)},
                                       {"rtg_ended_frames", static_cast<qint64>(rtg_ended_frames)}},
                              identities());
                }
                QCoreApplication::exit(code ? code : (saved ? 0 : 5));
            }, Qt::QueuedConnection);
        });
    }
};
}

int main(int argc, char **argv)
{
    if (argc == 2 && QByteArray(argv[1]) == "--version") {
        std::printf("frametune-demo %s (contract %s)\n", version, version);
        return 0;
    }
    if (argc == 2 && QByteArray(argv[1]) == "--help") {
        std::puts("frametune-demo --run-dir DIR [--rtg | --rtg-profile u2|u3|u4|u5]\n"
                  "运行固定输入 Qt Quick 波形并导出 v1 应用事件；指定 --rtg 时直接驱动 openEuler RTG 内核接口。");
        return 0;
    }
    QString directory;
    RtgPolicy policy = RtgPolicy::None;
    MesaExperiment experiment = MesaExperiment::Off;
    for (int index = 1; index < argc; ++index) {
        const QByteArray argument(argv[index]);
        if (argument == "--run-dir" && index + 1 < argc) {
            directory = QString::fromLocal8Bit(argv[++index]);
        } else if (argument == "--rtg" && policy == RtgPolicy::None) {
            policy = RtgPolicy::Legacy;
        } else if (argument == "--rtg-profile" && index + 1 < argc && policy == RtgPolicy::None) {
            const QByteArray name(argv[++index]);
            if (name == "u2") policy = RtgPolicy::U2;
            else if (name == "u3") policy = RtgPolicy::U3;
            else if (name == "u4") policy = RtgPolicy::U4;
            else if (name == "u5") policy = RtgPolicy::U5;
            else {
                std::fputs("未知 RTG 分级\n", stderr);
                return 2;
            }
        } else if (argument == "--mesa-worker-experiment" && index + 1 < argc && experiment == MesaExperiment::Off) {
            const QByteArray name(argv[++index]);
            if (name == "vanilla") experiment = MesaExperiment::Vanilla;
            else if (name == "control") experiment = MesaExperiment::Control;
            else if (name == "treatment") experiment = MesaExperiment::Treatment;
            else {
                std::fputs("未知 Mesa worker 实验组\n", stderr);
                return 2;
            }
        } else {
            std::fputs("无效参数；请运行 frametune-demo --help\n", stderr);
            return 2;
        }
    }
    if (directory.isEmpty()) {
        std::fputs("用法：frametune-demo --run-dir DIR [--rtg]\n", stderr);
        return 2;
    }
    if (qEnvironmentVariableIsEmpty("DISPLAY") && qEnvironmentVariableIsEmpty("WAYLAND_DISPLAY")) {
        std::fputs("缺少 Linux 图形会话（DISPLAY / WAYLAND_DISPLAY）\n", stderr);
        return 3;
    }
    std::signal(SIGINT, [](int signal) { stopSignal = signal; });
    std::signal(SIGTERM, [](int signal) { stopSignal = signal; });
    std::signal(SIGPIPE, SIG_IGN);
    QGuiApplication app(argc, argv);
    app.setQuitOnLastWindowClosed(false);
    if (app.platformName() != "xcb" && !app.platformName().startsWith("wayland")) {
        std::fputs("需要 X11 或 Wayland 图形会话\n", stderr);
        return 3;
    }
    try {
        Run run(directory, policy, experiment);
        return app.exec();
    } catch (const std::exception &error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 2;
    }
}
