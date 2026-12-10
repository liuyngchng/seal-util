#!/usr/bin/env bash
# 资源探测：按宿主机 CPU / 内存的一半分配给 seal-util，并推导并发数。
#
# 被 deploy.sh / deploy-host.sh 通过 `source "$SCRIPT_DIR/deploy/common.sh"` 引入，
# 引入后可用以下变量：
#   TOTAL_CPUS    宿主机总核数
#   CPUS_HALF     分配给本服务的核数（默认总核数一半）
#   MEM_HALF_MB   分配给本服务的内存(MB)（默认可用内存一半）
#   NUM_PARALLEL  传给 OLLAMA_NUM_PARALLEL 的并发请求数
#
# 可用环境变量覆盖（部署时按需调整）：
#   SEAL_CPUS           覆盖 --cpus
#   SEAL_MEMORY_MB      覆盖 --memory（单位 MB；设为 0 表示不限制）
#   OLLAMA_NUM_PARALLEL 覆盖并发数

TOTAL_CPUS="$(nproc)"
CPUS_HALF="$(( TOTAL_CPUS / 2 ))"
[[ $CPUS_HALF -lt 1 ]] && CPUS_HALF=1

MEM_AVAIL_KB="$(awk '/MemAvailable/{print $2}' /proc/meminfo 2>/dev/null || echo 0)"
MEM_HALF_MB="$(( MEM_AVAIL_KB / 1024 / 2 ))"

# 友好显示：可用内存转 GB（两位小数），供部署脚本控制台打印
MEM_AVAIL_GB="$(awk -v kb="$MEM_AVAIL_KB" 'BEGIN{printf "%.2f", kb/1024/1024}')"

# OLLAMA_NUM_PARALLEL 是「同时跑几个识别请求」，不是「用几个核」。
# 按分配到的核数保守取值：decode 阶段吃内存带宽，并行过多反而整体变慢。
if   (( CPUS_HALF >= 16 )); then NUM_PARALLEL=3
elif (( CPUS_HALF >= 8 ));  then NUM_PARALLEL=2
else NUM_PARALLEL=1
fi

# 环境变量覆盖优先
CPUS_HALF="${SEAL_CPUS:-$CPUS_HALF}"
MEM_HALF_MB="${SEAL_MEMORY_MB:-$MEM_HALF_MB}"
NUM_PARALLEL="${OLLAMA_NUM_PARALLEL:-$NUM_PARALLEL}"

# 分配内存的友好显示（覆盖后再算，避免 SEAL_MEMORY_MB 覆盖时 GB 值失真）
MEM_HALF_GB="$(awk -v mb="$MEM_HALF_MB" 'BEGIN{if(mb==0){print "不限"}else{printf "%.2f", mb/1024}}')"
