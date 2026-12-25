#!/usr/bin/env bash
# model_adapater 服务守护脚本
# 检测 server.py 是否存活，若未存活则用系统 Python(/usr/bin/python3.11，已带 flask 依赖) 重新拉起。
# 可被定时任务(如 JiuwenSwarm cron)周期性调用，实现"宕机后自动重启"。
#
# 用法:
#   ./start_server.sh          # 守护模式：未运行则启动
#   ./start_server.sh stop     # 停止服务
#   ./start_server.sh status   # 查看运行状态
set -u

PORT="${PORT:-8000}"
PYTHON="/usr/bin/python3.11"
APP_DIR="/home/app/.jiuwenswarm/agent/workspace/code/model_adapater"
LOG_FILE="${APP_DIR}/server.log"
PID_FILE="${APP_DIR}/server.pid"
# 建模仿真控制台（msmodeling）后端
MSM_DIR="${APP_DIR}/msmodeling"
MSM_PYTHON="/app/.venv/bin/python3"
MSM_PORT="${MSMODELING_PORT:-8123}"
MSM_LOG="${APP_DIR}/msmodeling.log"
MSM_MAIN="${MSM_DIR}/web_ui/backend/main.py"

# 兼容没有 pgrep 的环境，通过 /proc 遍历查找 server.py 进程
is_running() {
    for p in /proc/[0-9]*; do
        pid=${p#/proc/}
        [ -r "$p/cmdline" ] || continue
        cmd=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
        case "$cmd" in
            *"server.py"*)
                # 排除守护脚本自身进程名里带 server.py 的情况，以及只匹配 python 解释器启动的
                if [ "${cmd%% *}" != "$0" ] && [ "${cmd#*python}" != "$cmd" ]; then
                    echo "$pid"
                    return 0
                fi
                ;;
        esac
    done
    return 1
}

# 查找 msmodeling Web 后端进程（通过 cmdline 中的 main.py 绝对路径区分）
is_running_msm() {
    for p in /proc/[0-9]*; do
        pid=${p#/proc/}
        [ -r "$p/cmdline" ] || continue
        cmd=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
        case "$cmd" in
            *"msmodeling/web_ui/backend/main.py"*)
                echo "$pid"
                return 0
                ;;
        esac
    done
    return 1
}

start_msm() {
    if is_running_msm >/dev/null; then
        echo "msmodeling 后端已在运行 (pid=$(is_running_msm))，无需重复启动"
        return 0
    fi
    if [ ! -f "$MSM_MAIN" ] || [ ! -x "$MSM_PYTHON" ]; then
        echo "msmodeling 后端未就绪（缺少代码或 Python 环境），跳过启动" >&2
        return 1
    fi
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 启动 msmodeling 后端 (port=$MSM_PORT)" >> "$MSM_LOG"
    (
        cd "${MSM_DIR}/web_ui/backend" || exit 1
        PYTHONPATH="$MSM_DIR" MSMODELING_PORT="$MSM_PORT" \
            setsid nohup "$MSM_PYTHON" "$MSM_MAIN" >> "$MSM_LOG" 2>&1 &
    )
    # 首次启动需生成表单 schema，等待时间放宽到 90s
    for i in $(seq 1 90); do
        if curl -s -o /dev/null "http://127.0.0.1:${MSM_PORT}/api/health"; then
            echo "msmodeling 后端启动成功 (pid=$(is_running_msm | head -1), port=$MSM_PORT)"
            return 0
        fi
        sleep 1
    done
    echo "msmodeling 后端启动超时，请检查 $MSM_LOG" >&2
    return 1
}

start() {
    # 已运行则跳过 server.py 启动
    if is_running >/dev/null; then
        echo "server.py 已在运行 (pid=$(is_running))，无需重复启动"
    else
        cd "$APP_DIR" || { echo "无法进入目录 $APP_DIR" >&2; return 1; }
        # 记录启动命令，便于后续排查
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] 启动 server.py (port=$PORT)" >> "$LOG_FILE"
        # setsid: 让服务运行在独立会话中，避免随调用方(agent runtime worker)会话退出被批量清理
        setsid nohup "$PYTHON" server.py "$PORT" >> "$LOG_FILE" 2>&1 &
        # 等待端口就绪
        for i in $(seq 1 20); do
            if curl -s -o /dev/null "http://127.0.0.1:${PORT}/"; then
                pid=$(is_running | head -1)
                echo "${pid:-unknown}" > "$PID_FILE"
                echo "server.py 启动成功 (pid=${pid:-unknown}, port=$PORT)"
                break
            fi
            sleep 1
        done
        if ! curl -s -o /dev/null "http://127.0.0.1:${PORT}/"; then
            echo "server.py 启动超时，请检查 $LOG_FILE" >&2
            return 1
        fi
    fi
    start_msm
    return 0
}

# 查找 watchdog 循环进程
watchdog_pids() {
    for p in /proc/[0-9]*; do
        pid=${p#/proc/}
        [ -r "$p/cmdline" ] || continue
        cmd=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
        case "$cmd" in
            *"start_server.sh"*"watchdog-loop"*) echo "$pid"; return 0 ;;
        esac
    done
    return 1
}

# 自愈循环：定期执行 start，服务未运行则拉起（start 本身幂等）
watchdog_loop() {
    interval="${1:-300}"
    cd "$APP_DIR" || exit 1
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] watchdog 启动 (interval=${interval}s)" >> "$LOG_FILE"
    while true; do
        bash "$0" start >/dev/null 2>&1
        sleep "$interval"
    done
}

start_watchdog() {
    wd=$(watchdog_pids)
    if [ -n "$wd" ]; then
        echo "watchdog 已在运行 (pid=$wd)"
        return 0
    fi
    interval="${WATCHDOG_INTERVAL:-300}"
    # setsid: 独立会话，避免随调用方会话被清理
    setsid nohup bash "$0" watchdog-loop "$interval" >> "$LOG_FILE" 2>&1 < /dev/null &
    sleep 1
    wd=$(watchdog_pids)
    if [ -n "$wd" ]; then
        echo "watchdog 已启动 (pid=$wd, 间隔=${interval}s)"
        return 0
    fi
    echo "watchdog 启动失败，请检查 $LOG_FILE" >&2
    return 1
}

stop_watchdog() {
    wds=$(watchdog_pids)
    if [ -z "$wds" ]; then
        echo "watchdog 未在运行"
        return 0
    fi
    for w in $wds; do
        kill "$w" 2>/dev/null && echo "已停止 watchdog pid=$w"
    done
}

stop() {
    # 先停 watchdog，否则停止后会被它重新拉起
    stop_watchdog >/dev/null
    pids=$(is_running)
    if [ -n "$pids" ]; then
        # 只终止 server.py 进程，避免误杀守护脚本
        for p in $pids; do
            if tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q "server.py"; then
                kill "$p" 2>/dev/null && echo "已停止 pid=$p"
            fi
        done
    else
        echo "server.py 未在运行"
    fi
    mpids=$(is_running_msm)
    if [ -n "$mpids" ]; then
        for p in $mpids; do
            kill "$p" 2>/dev/null && echo "已停止 msmodeling 后端 pid=$p"
        done
    else
        echo "msmodeling 后端未在运行"
    fi
    rm -f "$PID_FILE"
}

status() {
    wd=$(watchdog_pids)
    if [ -n "$wd" ]; then
        echo "watchdog 正在运行 (pid=$wd)"
    else
        echo "watchdog 未运行"
    fi
    pids=$(is_running)
    mpids=$(is_running_msm)
    if [ -n "$pids" ]; then
        echo "server.py 正在运行 (pid=$pids)"
    else
        echo "server.py 未运行"
    fi
    if [ -n "$mpids" ]; then
        echo "msmodeling 后端正在运行 (pid=$mpids, port=$MSM_PORT)"
    else
        echo "msmodeling 后端未运行"
    fi
    [ -n "$pids" ] && return 0
    return 1
}

case "${1:-}" in
    stop) stop ;;
    status) status ;;
    watchdog) start_watchdog ;;
    watchdog-stop) stop_watchdog ;;
    watchdog-loop) watchdog_loop "${2:-300}" ;;
    *) start ;;
esac
