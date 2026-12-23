"""
OpenSandbox 런타임별 샌드박스 벤치마크.

각 런타임 프로파일(OpenSandbox server 엔드포인트)에 대해 RL 롤아웃의 한 스텝을 흉내 내며
구간별 시간을 측정한다.

  T2 claim   : Sandbox.create() 호출 ~ 반환 (웜 풀 claim 또는 콜드 생성)
  T3 rtt     : 빈 명령(`true`) 실행 왕복 시간 = SDK → execd 네트워크/RPC 오버헤드
  T4 exec    : 워크로드 실행 시간 (cpu / syscall / io / reward)
  T5 cleanup : sandbox.kill() 소요 시간

사용 예:
  python sandbox_bench.py --profiles runc-metal=http://opensandbox-runc-metal.opensandbox-system:80 \
      --mode warm --pool pool-runc-metal --concurrency 1,16,64 --out /results/bench.jsonl
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from datetime import timedelta

from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig

try:
    from kubernetes import client as k8s, config as k8s_config
    k8s_config.load_incluster_config()
    _CRD = k8s.CustomObjectsApi()
except Exception:  # noqa: BLE001  (로컬 실행 시 풀 대기 생략)
    _CRD = None

POOL_NS = os.environ.get("SANDBOX_NAMESPACE", "opensandbox")


def pool_available(name: str) -> int:
    if _CRD is None:
        return 1 << 30
    obj = _CRD.get_namespaced_custom_object("sandbox.opensandbox.io", "v1alpha1", POOL_NS, "pools", name)
    return int(obj.get("status", {}).get("available", 0))


async def wait_pool(name: str, need: int, timeout: float = 900) -> float:
    """웜 풀 available >= need 가 될 때까지 대기. 걸린 시간(= 풀 보충 시간)을 반환."""
    t = time.perf_counter()
    while pool_available(name) < need:
        if time.perf_counter() - t > timeout:
            break
        await asyncio.sleep(0.5)
    return time.perf_counter() - t

# 샌드박스 내부에서 실행할 워크로드. 모두 python:3.12-slim 기준.
WORKLOADS = {
    # 순수 연산: 파이썬 루프 (가상화 CPU 오버헤드)
    "cpu": "python3 -c \"s=0\nfor i in range(3_000_000): s+=i*i\nprint(s)\"",
    # 시스템 콜 집약: 작은 파일 2,000개 생성/stat/삭제 (gVisor 오버헤드가 크게 드러나는 구간)
    "syscall": (
        "python3 -c \"import os\nd='/tmp/sc'\nos.makedirs(d,exist_ok=True)\n"
        "for i in range(2000):\n p=f'{d}/{i}'\n open(p,'w').write('x')\n os.stat(p)\n os.remove(p)\nprint('ok')\""
    ),
    # 디스크 I/O: 128MB 쓰기+fsync 후 읽기
    "io": "dd if=/dev/zero of=/tmp/io.bin bs=1M count=128 conv=fsync status=none && dd if=/tmp/io.bin of=/dev/null bs=1M status=none && echo ok",
    # RL 보상 검증과 같은 형태: 생성 코드 + 테스트 실행
    "reward": (
        "python3 -c \"\ndef f(n):\n  return [i for i in range(2,n) if all(i%j for j in range(2,int(i**.5)+1))]\n"
        "assert f(20)==[2,3,5,7,11,13,17,19]\nassert len(f(20000))==2262\nprint('pass')\""
    ),
}


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


async def one_rollout(cfg: ConnectionConfig, image: str, pool: str | None, workloads: list[str]) -> dict:
    rec: dict = {"ok": False}
    t0 = time.perf_counter()
    kwargs = dict(
        connection_config=cfg,
        timeout=timedelta(minutes=10),
        ready_timeout=timedelta(seconds=180),
        resource={"cpu": "1", "memory": "1Gi"},
    )
    try:
        if pool:
            sbx = await Sandbox.create(extensions={"poolRef": pool}, **kwargs)
        else:
            sbx = await Sandbox.create(image, **kwargs)
    except Exception as e:  # noqa: BLE001
        rec["error"] = f"create: {type(e).__name__}: {e}"[:300]
        rec["t_claim"] = time.perf_counter() - t0
        return rec
    rec["t_claim"] = time.perf_counter() - t0
    try:
        t = time.perf_counter()
        await sbx.commands.run("true")
        rec["t_rtt"] = time.perf_counter() - t
        for w in workloads:
            t = time.perf_counter()
            ex = await sbx.commands.run(WORKLOADS[w])
            rec[f"t_exec_{w}"] = time.perf_counter() - t
            rec[f"exit_{w}"] = ex.exit_code if ex.error is None else -1
        rec["ok"] = True
    except Exception as e:  # noqa: BLE001
        rec["error"] = f"exec: {type(e).__name__}: {e}"[:300]
    finally:
        t = time.perf_counter()
        try:
            await sbx.kill()
        except Exception as e:  # noqa: BLE001
            rec.setdefault("error", f"kill: {e}"[:300])
        rec["t_cleanup"] = time.perf_counter() - t
        await sbx.close()
    rec["t_total"] = time.perf_counter() - t0
    return rec


async def run_step(cfg, image, pool, workloads, concurrency: int) -> tuple[list[dict], float]:
    t = time.perf_counter()
    recs = await asyncio.gather(*[one_rollout(cfg, image, pool, workloads) for _ in range(concurrency)])
    return list(recs), time.perf_counter() - t


def summarize(recs: list[dict], key: str) -> dict:
    xs = [r[key] for r in recs if r.get("ok") and key in r]
    if not xs:
        return {}
    return {"p50": pct(xs, 0.5), "p95": pct(xs, 0.95), "p99": pct(xs, 0.99), "mean": statistics.fmean(xs), "max": max(xs)}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", required=True, help="name=url[,name=url...]")
    ap.add_argument("--mode", choices=["cold", "warm"], default="warm")
    ap.add_argument("--pool-prefix", default="pool-", help="warm 모드에서 poolRef = <prefix><profile>")
    ap.add_argument("--image", default="python:3.12-slim")
    ap.add_argument("--concurrency", default="1,16,64")
    ap.add_argument("--repeat", type=int, default=3, help="동시성 단계당 반복 스텝 수")
    ap.add_argument("--workloads", default="cpu,syscall,io,reward")
    ap.add_argument("--out", default="bench.jsonl")
    ap.add_argument("--tag", default="baseline", help="튜닝 전/후 비교용 라벨 (baseline / tuned-...)")
    a = ap.parse_args()

    workloads = a.workloads.split(",")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "a") as f:
        for item in a.profiles.split(","):
            name, url = item.split("=", 1)
            cfg = ConnectionConfig(domain=url.replace("http://", ""), api_key=os.environ.get("OPEN_SANDBOX_API_KEY"),
                                   request_timeout=timedelta(seconds=300))
            pool = f"{a.pool_prefix}{name}" if a.mode == "warm" else None
            # 워밍업 1회 (이미지 캐시, 커넥션 생성)
            if pool:
                await wait_pool(pool, 1)
            await run_step(cfg, a.image, pool, ["reward"], 1)
            for c in [int(x) for x in a.concurrency.split(",")]:
                for rep in range(a.repeat):
                    refill = await wait_pool(pool, c) if pool else 0.0
                    recs, wall = await run_step(cfg, a.image, pool, workloads, c)
                    ok = sum(r["ok"] for r in recs)
                    row = {"tag": a.tag, "profile": name, "mode": a.mode, "concurrency": c, "rep": rep, "step_wall": wall,
                           "ok": ok, "n": c, "pool_refill_wait": refill, "errors": [r["error"] for r in recs if "error" in r][:3]}
                    for k in ["t_claim", "t_rtt", "t_cleanup", "t_total"] + [f"t_exec_{w}" for w in workloads]:
                        row[k] = summarize(recs, k)
                    f.write(json.dumps(row) + "\n")
                    f.flush()
                    print(f"[{name}/{a.mode}] c={c} rep={rep} ok={ok}/{c} wall={wall:.2f}s "
                          f"claim_p50={row['t_claim'].get('p50', float('nan')):.3f}s "
                          f"reward_p50={row.get('t_exec_reward', {}).get('p50', float('nan')):.3f}s", flush=True)
                    await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
