#!/usr/bin/env bash
# OpenResty 网关启停脚本
# 用法:
#   ./start.sh test      # 校验配置
#   ./start.sh start     # 启动
#   ./start.sh reload    # 热加载
#   ./start.sh stop      # 停止
#   ./start.sh status    # 查看状态
set -u

PREFIX="$(cd "$(dirname "$0")" && pwd)"
NGINX_BIN="${OPENRESTY_BIN:-/usr/local/openresty/nginx/sbin/nginx}"

if [ ! -x "$NGINX_BIN" ]; then
    echo "未找到 OpenResty nginx 可执行文件: $NGINX_BIN" >&2
    echo "请先安装 OpenResty，或通过 OPENRESTY_BIN 指定路径" >&2
    exit 1
fi

mkdir -p "$PREFIX/logs"
mkdir -p "$PREFIX/lua"

nginx_cmd() {
    "$NGINX_BIN" -p "$PREFIX/" -c conf/nginx.conf "$@"
}

case "${1:-}" in
    test)
        nginx_cmd -t
        ;;
    start)
        if nginx_cmd -t; then
            nginx_cmd
            echo "OpenResty 已启动 (prefix=$PREFIX)"
        fi
        ;;
    reload)
        nginx_cmd -t && nginx_cmd -s reload && echo "OpenResty 已热加载"
        ;;
    stop)
        nginx_cmd -s quit && echo "OpenResty 已停止"
        ;;
    status)
        if [ -f "$PREFIX/logs/nginx.pid" ] && kill -0 "$(cat "$PREFIX/logs/nginx.pid")" 2>/dev/null; then
            echo "OpenResty 正在运行 (pid=$(cat "$PREFIX/logs/nginx.pid"))"
        else
            echo "OpenResty 未运行"
            exit 1
        fi
        ;;
    *)
        echo "用法: $0 {test|start|reload|stop|status}" >&2
        exit 1
        ;;
esac
