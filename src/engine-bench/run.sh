#!/usr/bin/env bash
# 인스턴스 세대별 게임 엔진 로직 벤치마크 러너 (Job 파드 안에서 실행)
#   1) Godot 4 헤드리스 물리(강체 1,500개 × 600프레임) + GDScript 로직 틱
#   2) Bullet 물리 C++ (강체 3,000개 × 600스텝, 단일 스레드)
#   3) C++ 빌드: sqlite3 amalgamation -O2 컴파일 (단일 파일=단일 코어 / 8개 동시=전체 코어)
#   4) C# (.NET 9): 엔티티 틱, A* 경로 탐색, GC 압력
# 각 항목 3회 반복 후 중앙값. 결과: 표준출력 마지막 줄 JSON
set -euo pipefail
GEN=${GEN:-unknown}; ARCH=$(uname -m); REP=${REP:-3}
GODOT_VER=4.8-stable
export DEBIAN_FRONTEND=noninteractive DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
apt-get update -qq && apt-get install -y -qq g++ libbullet-dev unzip wget >/dev/null
W=/work; mkdir -p $W && cd $W
case $ARCH in x86_64) GA=x86_64;; aarch64) GA=arm64;; esac
wget -q https://github.com/godotengine/godot/releases/download/$GODOT_VER/Godot_v${GODOT_VER}_linux.$GA.zip -O godot.zip
unzip -q godot.zip && mv Godot_v${GODOT_VER}_linux.$GA godot && chmod +x godot
wget -q https://www.sqlite.org/2026/sqlite-amalgamation-3550000.zip -O sqlite.zip   # 버전 고정 (세대 간 동일 소스)
unzip -q -o sqlite.zip && SQL=$(ls -d sqlite-amalgamation-*/)sqlite3.c
g++ -O2 -march=native -I/usr/include/bullet /code/bullet_bench.cpp -o bullet \
  -lBulletDynamics -lBulletCollision -lLinearMath
cp -r /code-cs cs && (cd cs && dotnet publish -c Release -o out >/dev/null)

elapsed() { awk -v a="$1" -v b="$(date +%s.%N)" 'BEGIN{printf "%.4f", b-a}'; }
med() { sort -n | awk '{a[NR]=$1} END{print a[int((NR+1)/2)]}'; }
num() { grep -o "$1=[0-9.]*" | cut -d= -f2; }
declare -A R
for i in $(seq $REP); do
  o=$(./godot --headless --fixed-fps 60 --script /code/physics_bench.gd -- 1500 600 2>/dev/null | grep RESULT)
  R[godot_physics]+="$(echo "$o" | num physics_sec) "; R[godot_logic]+="$(echo "$o" | num logic_sec) "
  R[bullet]+="$(./bullet 3000 600 | num bullet_sec) "
  t=$(date +%s.%N); gcc -O2 -c $SQL -o /tmp/s.o; R[cc_single]+="$(elapsed $t) "
  t=$(date +%s.%N); for k in $(seq $(nproc)); do gcc -O2 -c $SQL -o /tmp/s$k.o & done; wait
  R[cc_parallel]+="$(elapsed $t) "
  o=$(cs/out/bench)
  R[cs_logic]+="$(echo "$o" | num cs_logic_sec) "; R[cs_astar]+="$(echo "$o" | num cs_astar_sec) "; R[cs_gc]+="$(echo "$o" | num cs_gc_sec) "
done
CPU=$(grep -m1 -E "model name|CPU part" /proc/cpuinfo | cut -d: -f2 | xargs || true)
J="{\"gen\":\"$GEN\",\"arch\":\"$ARCH\",\"nproc\":$(nproc),\"cpu\":\"$CPU\""
for k in "${!R[@]}"; do J+=",\"$k\":$(echo ${R[$k]} | tr ' ' '\n' | grep . | med)"; done
echo "JSON $J}"
