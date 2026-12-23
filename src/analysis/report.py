"""
벤치마크(bench.jsonl) / RL(rl.jsonl) 결과 → Markdown 표.

표 구성
  1. 샌드박스 생성(할당) 지연: 콜드 vs 웜 풀, 동시성별 p50/p99
  2. 샌드박스 내부 실행 오버헤드: 워크로드별 p50 (runc-metal 대비 배수)
  3. 동시성 확장성: 동시 64개 스텝 wall-clock / p99 / 오류
  4. RL 스텝 구간 분해(T1~T6) 및 GPU 유휴 비율
  5. 병목 판정 (가장 큰 구간 + gpu-bubble-diagnosis.md 기준)
  6. 튜닝 전/후 비교 (tag 가 2개 이상일 때)
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
from collections import defaultdict

ORDER = ["runc-vm", "runc-userns", "gvisor-vm", "runc-metal", "gvisor-metal", "kata-qemu", "kata-fc", "kata-clh", "nitro"]
DESC = {
    "runc-vm": "runc / c7i.4xlarge(VM)",
    "runc-userns": "runc + 사용자 네임스페이스(hostUsers:false) / c7i.4xlarge(VM)",
    "gvisor-vm": "gVisor / c7i.4xlarge(VM)",
    "runc-metal": "runc / c7i.metal-24xl",
    "gvisor-metal": "gVisor / c7i.metal-24xl",
    "kata-qemu": "Kata-QEMU MicroVM / c7i.metal-24xl",
    "kata-fc": "Kata-Firecracker MicroVM / c7i.metal-24xl",
    "kata-clh": "Kata-Cloud Hypervisor MicroVM / c7i.metal-24xl",
    "nitro": "EC2 Nitro Sandbox(isolated-sandbox) / c7i.4xlarge(Auto Mode)",
}


def load(path):
    if not path or not os.path.exists(path):
        return []
    return [json.loads(l) for l in open(path) if l.strip()]


def ms(x):
    return "-" if x is None else f"{x * 1000:,.0f}"


def sec(x):
    return "-" if x is None else f"{x:,.2f}"


def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def order(keys):
    return sorted(keys, key=lambda k: (ORDER.index(k) if k in ORDER else 99, k))


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join([" :--- "] + [" ---: "] * (len(head) - 1)) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def bench_tables(B, tag):
    B = [r for r in B if r.get("tag", "baseline") == tag]
    g = defaultdict(list)
    for r in B:
        g[(r["profile"], r["mode"], r["concurrency"])].append(r)

    def agg(p, m, c, key, stat):
        return med([r[key].get(stat) for r in g.get((p, m, c), []) if r.get(key)])

    profiles = order({r["profile"] for r in B})
    # 최대 동시성: 기본 64, nitro 는 노드 용량(~60) 때문에 48
    def hi(p):
        return 64 if (p, "warm", 64) in g else 48
    out = []
    # 1. 생성 지연
    rows = []
    for p in profiles:
        rows.append([DESC.get(p, p),
                     ms(agg(p, "cold", 1, "t_claim", "p50")), ms(agg(p, "cold", 16, "t_claim", "p99")),
                     ms(agg(p, "warm", 1, "t_claim", "p50")), ms(agg(p, "warm", 16, "t_claim", "p99")),
                     ms(agg(p, "warm", hi(p), "t_claim", "p99")),
                     sec(med([r.get("pool_refill_wait") for r in g.get((p, "warm", hi(p)), [])][1:] or [None]))])
    out.append("#### 1. 샌드박스 생성(할당) 지연 — T2 (ms)\n\n" + table(
        ["런타임 / 노드", "콜드 c=1 p50", "콜드 c=16 p99", "웜풀 c=1 p50", "웜풀 c=16 p99", "웜풀 c=64* p99",
         "웜풀 64개* 재충전(s)"], rows) + "\n\n\\* nitro 는 노드 용량(4노드 × ~15개) 때문에 48")
    # 2. 실행 오버헤드
    base = {w: agg("runc-metal", "warm", 1, f"t_exec_{w}", "p50") for w in ["cpu", "syscall", "io", "reward"]}
    rows = []
    for p in profiles:
        row = [DESC.get(p, p), ms(agg(p, "warm", 1, "t_rtt", "p50"))]
        for w in ["cpu", "syscall", "io", "reward"]:
            v = agg(p, "warm", 1, f"t_exec_{w}", "p50")
            rel = f" (×{v / base[w]:.2f})" if v and base.get(w) else ""
            row.append(ms(v) + rel)
        row.append(ms(agg(p, "warm", 1, "t_cleanup", "p50")))
        rows.append(row)
    out.append("#### 2. 샌드박스 내부 실행 시간 — T3/T4/T5, 동시 1개, p50 (ms, 괄호는 runc-metal 대비)\n\n" + table(
        ["런타임 / 노드", "빈 명령 RTT", "CPU 연산", "Syscall 집약", "디스크 I/O 128MB", "RL 보상 검증", "kill"], rows))
    # 3. 동시성
    rows = []
    for p in profiles:
        r64 = g.get((p, "warm", hi(p)), [])
        rows.append([DESC.get(p, p),
                     sec(med([r["step_wall"] for r in g.get((p, "warm", 1), [])])),
                     sec(med([r["step_wall"] for r in g.get((p, "warm", 16), [])])),
                     sec(med([r["step_wall"] for r in r64])),
                     ms(agg(p, "warm", hi(p), "t_exec_reward", "p50")), ms(agg(p, "warm", hi(p), "t_exec_reward", "p99")),
                     f"{sum(r['n'] - r['ok'] for r in r64)}/{sum(r['n'] for r in r64)}" if r64 else "-"])
    out.append("#### 3. 동시성 확장성 — 웜 풀, 스텝(동시 N개 롤아웃 전체) wall-clock\n\n" + table(
        ["런타임 / 노드", "c=1 (s)", "c=16 (s)", "c=64* (s)", "c=64* 보상검증 p50 (ms)", "c=64* 보상검증 p99 (ms)",
         "c=64* 실패"], rows) + "\n\n\\* nitro 는 c=48")
    return "\n\n".join(out)


def rl_rows(R, tag):
    R = [r for r in R if r.get("type") != "summary" and r.get("tag", "baseline") == tag and r["step"] > 0]  # step 0 = 워밍업 제외
    g = defaultdict(list)
    for r in R:
        g[(r["profile"], r["sandbox_mode"])].append(r)
    res = {}
    for (p, m), rs in g.items():
        rs = [r for r in rs if r.get("pipeline", "sync") == "sync"]
        if not rs:
            continue
        for r in rs:  # 스텝 합계 / GPU 유휴 비율 (동기식: GPU 대기 = 보상 wall-clock)
            wait = r.get("gpu_wait", r.get("T_reward_wall"))
            r.setdefault("T_total", r["T1_generate"] + wait + r["T6_update"])
            r.setdefault("gpu_idle_ratio", wait / r["T_total"])
        res[(p, m)] = {k: med([r.get(k) for r in rs]) for k in
                       ["T1_generate", "T_reward_wall", "T2_claim_p50", "T2_claim_p99", "T34_exec_p50", "T34_exec_p99",
                        "T5_cleanup_p50", "T6_update", "T_total", "gpu_idle_ratio", "reward_mean"]}
        res[(p, m)]["errors"] = sum(r["errors"] for r in rs)
        res[(p, m)]["n"] = sum(r["n_sandboxes"] for r in rs)
    return res


def verdict(v):
    """gpu-bubble-diagnosis.md 의 판별 기준을 단순화해 적용."""
    tot = v["T_total"] or 1
    parts = {"T1 생성": v["T1_generate"] or 0, "샌드박스 보상 대기": v["T_reward_wall"] or 0, "T6 업데이트": v["T6_update"] or 0}
    top = max(parts, key=parts.get)
    msg = f"{top} {parts[top] / tot:.0%}"
    if top == "샌드박스 보상 대기":
        c, e = v["T2_claim_p99"] or 0, v["T34_exec_p99"] or 0
        if c > 0.5:
            msg += " → 할당(T2) 병목: 웜 풀/컨트롤 플레인"
        elif v["T34_exec_p50"] and e > 3 * v["T34_exec_p50"]:
            msg += " → 꼬리 지연(Straggler)"
        else:
            msg += " → 실행(T4) 병목: 런타임/CPU"
    return msg


def rl_table(R, tag):
    res = rl_rows(R, tag)
    rows = []
    for p in order({k[0] for k in res}):
        for m in ["cold", "warm", "reuse"]:
            v = res.get((p, m))
            if not v:
                continue
            rows.append([DESC.get(p, p), m, sec(v["T1_generate"]), sec(v["T_reward_wall"]),
                         ms(v["T2_claim_p50"]), ms(v["T2_claim_p99"]), ms(v["T34_exec_p50"]), ms(v["T34_exec_p99"]),
                         ms(v["T5_cleanup_p50"]), sec(v["T6_update"]), sec(v["T_total"]),
                         f"{(v['gpu_idle_ratio'] or 0):.0%}", f"{v['errors']}/{v['n']}", verdict(v)])
    return ("#### 4. RL(GRPO) 스텝 구간 분해 — 스텝당 64 롤아웃, step≥1 중앙값\n\n" + table(
        ["런타임 / 노드", "샌드박스 모드", "T1 생성(s)", "보상 대기(s)", "T2 할당 p50(ms)", "T2 할당 p99(ms)",
         "T3+T4 실행 p50(ms)", "T3+T4 실행 p99(ms)", "T5 정리 p50(ms)", "T6 업데이트(s)", "스텝 합계(s)",
         "GPU 유휴 비율", "실패", "최대 구간 / 판정"], rows)), res


def compare(R, tags):
    """프로파일별로 baseline(첫 tag) 과 튜닝(마지막 tag) 의 RL 스텝을 비교 (샌드박스 모드가 달라도 비교)."""
    a, b = tags[0], tags[-1]
    ra, rb = rl_rows(R, a), rl_rows(R, b)
    pa = {k[0]: (k[1], v) for k, v in ra.items()}
    pb = {k[0]: (k[1], v) for k, v in rb.items()}
    rows = []
    for k in order(set(pa) & set(pb)):
        (ma, va), (mb, vb) = pa[k], pb[k]
        for f, label, fmt in [("T_reward_wall", "보상 대기 = GPU 유휴(s)", sec), ("T2_claim_p99", "T2 할당 p99(ms)", ms),
                              ("T34_exec_p99", "실행 p99(ms)", ms), ("T_total", "스텝 합계(s)", sec),
                              ("gpu_idle_ratio", "GPU 유휴 비율", lambda x: f"{x:.0%}")]:
            x, y = va[f], vb[f]
            if x is None or y is None:
                continue
            d = f"{(y - x) / x:+.0%}" if x else "-"
            rows.append([DESC.get(k, k), f"{ma} → {mb}", label, fmt(x), fmt(y), d])
    return f"#### RL 병목 수정 전/후 — `{a}` → `{b}`\n\n" + table(["런타임 / 노드", "샌드박스 모드", "지표", a, b, "변화"], rows)


GEN_DESC = {"c5": "c5 (Intel Cascade Lake)", "c6i": "c6i (Intel Ice Lake)", "c7i": "c7i (Intel Sapphire Rapids)",
            "c8i": "c8i (Intel Granite Rapids)", "c6g": "c6g (Graviton2)", "c7g": "c7g (Graviton3)",
            "c8g": "c8g (Graviton4)", "c9g": "c9g (Graviton 최신)"}
GEN_ORDER = list(GEN_DESC)
ENGINE_COLS = [("godot_physics", "Godot 물리 1,500강체×600f"), ("godot_logic", "Godot GDScript 로직 틱"),
               ("bullet", "Bullet 물리 3,000강체×600스텝"), ("cs_logic", "C# 엔티티 틱"), ("cs_astar", "C# A* 경로탐색"),
               ("cs_gc", "C# GC 압력"), ("cc_single", "C++ 빌드 1코어"), ("cc_parallel", "C++ 빌드 8코어 동시")]


def engine_table(E, base="c5"):
    by = {r["gen"]: r for r in E}
    gens = [g for g in GEN_ORDER if g in by]
    if base not in by:
        base = gens[0]
    rows = []
    for g in gens:
        r = by[g]
        row = [GEN_DESC.get(g, g), r.get("arch")]
        for k, _ in ENGINE_COLS:
            v, b = r.get(k), by[base].get(k)
            row.append("-" if v is None else f"{v:.3f}s" + (f" (×{b / v:.2f})" if b and v else ""))
        rows.append(row)
    # 항목별 1위
    best = []
    for k, label in ENGINE_COLS:
        cand = [(by[g].get(k), g) for g in gens if by[g].get(k)]
        if cand:
            best.append(f"{label}: **{min(cand)[1]}**")
    return (f"#### EC2 세대별 헤드리스 게임 엔진 로직 성능 — 2xlarge(8 vCPU), 3회 중앙값 (괄호: {base} 대비 속도 배수, 클수록 빠름)\n\n"
            + table(["인스턴스", "아키텍처"] + [l for _, l in ENGINE_COLS], rows) + "\n\n항목별 최고: " + " · ".join(best))


def gpu_table(G):
    g = defaultdict(list)
    for r in G:
        g[r["runtime"]].append(r)
    cols = [("pod_start_s", "파드 기동(s)", "{:.0f}"), ("cuda_init_s", "CUDA 초기화(s)", "{:.2f}"),
            ("launch_us", "커널 런치 왕복(μs)", "{:.1f}"), ("matmul_tflops", "bf16 행렬곱(TFLOPS)", "{:.1f}"),
            ("h2d_gbps", "H2D(GB/s)", "{:.1f}"), ("d2h_gbps", "D2H(GB/s)", "{:.1f}"), ("llm_ms_per_tok", "LLM 생성(ms/token)", "{:.2f}")]
    rows = []
    base = g.get("runc")
    for rt in ["runc", "gvisor-gpu"]:
        if rt not in g:
            continue
        row = [{"runc": "runc (기본 nvidia 런타임)", "gvisor-gpu": "gVisor nvproxy"}[rt], g[rt][0].get("gpu", "")]
        for k, _, f in cols:
            v = med([r.get(k) for r in g[rt]])
            b = med([r.get(k) for r in base]) if base else None
            row.append("-" if v is None else f.format(v) + (f" ({(v - b) / b:+.0%})" if b and rt != "runc" else ""))
        rows.append(row)
    return "#### GPU 샌드박스 — runc vs gVisor nvproxy (g6e.2xlarge, 3회 중앙값, 괄호: runc 대비 변화)\n\n" + table(
        ["런타임", "GPU"] + [l for _, l, _ in cols], rows)


def async_table(R):
    S = [r for r in R if r.get("type") == "summary"]
    rows = []
    for r in sorted(S, key=lambda r: (ORDER.index(r["profile"]) if r["profile"] in ORDER else 99, r["sandbox_mode"],
                                      r["pipeline"], -r["max_inflight"])):
        rows.append([DESC.get(r["profile"], r["profile"]), r["sandbox_mode"], r["pipeline"], r["max_inflight"],
                     f"{r['gpu_util']:.0%}", f"{r['rollouts_per_sec']:.2f}", sec(r["wall"]),
                     ms(r["sandbox_sec_per_rollout"]), ms(r["cpu_sec_per_rollout"]),
                     f"{r['required_concurrency']:.1f}", f"{r['required_vcpu_busy']:.2f}", f"{r['reward_mean']:.2f}", r["errors"]])
    return ("#### 동기식 vs 큐 기반 비동기식 — GPU 가동률 · 처리량 · CPU 필요량\n\n" + table(
        ["런타임 / 노드", "샌드박스 모드", "파이프라인", "동시 샌드박스 상한 K", "GPU 가동률", "처리량(rollout/s)", "총 시간(s)",
         "롤아웃당 샌드박스 점유(ms)", "롤아웃당 CPU(ms)", "필요 동시 샌드박스(L=λW)", "실사용 vCPU(λ×CPU)", "평균 보상", "실패"], rows))


def bench_compare(B, a, b):
    rows = []
    def get(tag, p, c, key):
        xs = [r[key].get("p50") for r in B if r.get("tag", "baseline") == tag and r["profile"] == p and r["mode"] == "warm"
              and r["concurrency"] == c and r.get(key)]
        return med(xs)
    def wall(tag, p, c):
        return med([r["step_wall"] for r in B if r.get("tag", "baseline") == tag and r["profile"] == p and r["mode"] == "warm" and r["concurrency"] == c])
    for p in order({r["profile"] for r in B if r.get("tag") == b}):
        for c in [16, 48, 64]:
            for label, fa, fb, fmt in [("디스크 I/O 128MB p50", get(a, p, c, "t_exec_io"), get(b, p, c, "t_exec_io"), ms),
                                       ("스텝 wall-clock", wall(a, p, c), wall(b, p, c), sec)]:
                if fa is None or fb is None:
                    continue
                rows.append([DESC.get(p, p), c, label, fmt(fa), fmt(fb), f"{(fb - fa) / fa:+.0%}"])
    return f"#### 병목 수정 전/후 — 샌드박스 벤치마크 (`{a}` → `{b}`)\n\n" + table(["런타임 / 노드", "동시성", "지표", a, b, "변화"], rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", default="results/bench.jsonl")
    ap.add_argument("--rl", default="results/rl.jsonl")
    ap.add_argument("--engine", default="results/engine.jsonl")
    ap.add_argument("--gpu", default="results/gpu.jsonl")
    ap.add_argument("--out", default="results/report.md")
    a = ap.parse_args()
    B, R = load(a.bench), load(a.rl)
    tags = sorted({r.get("tag", "baseline") for r in B + R}, key=lambda t: (t != "baseline", t))
    parts = []
    for t in tags:
        parts.append(f"### [{t}]")
        if any(r.get("tag", "baseline") == t for r in B):
            parts.append(bench_tables(B, t))
        if any(r.get("tag", "baseline") == t for r in R):
            parts.append(rl_table(R, t)[0])
    rtags = [t for t in tags if any(r.get("tag", "baseline") == t for r in R)]
    for t in rtags:
        if t not in ("baseline", "async"):
            parts.append(compare(R, ["baseline", t]))
    btags = sorted({r.get("tag", "baseline") for r in B}, key=lambda t: (t != "baseline", t))
    if len(btags) > 1:
        parts.append(bench_compare(B, btags[0], btags[-1]))
    if any(r.get("type") == "summary" for r in R):
        parts.append(async_table(R))
    E, G = load(a.engine), load(a.gpu)
    if E:
        parts.append(engine_table(E))
    if G:
        parts.append(gpu_table(G))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    open(a.out, "w").write("\n\n".join(parts) + "\n")


if __name__ == "__main__":
    main()
