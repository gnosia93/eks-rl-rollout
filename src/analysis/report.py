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

ORDER = ["runc-vm", "gvisor-vm", "runc-metal", "gvisor-metal", "kata-qemu", "kata-fc"]
DESC = {
    "runc-vm": "runc / c7i.4xlarge(VM)",
    "gvisor-vm": "gVisor / c7i.4xlarge(VM)",
    "runc-metal": "runc / c5.metal",
    "gvisor-metal": "gVisor / c5.metal",
    "kata-qemu": "Kata-QEMU MicroVM / c5.metal",
    "kata-fc": "Kata-Firecracker MicroVM / c5.metal",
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
    out = []
    # 1. 생성 지연
    rows = []
    for p in profiles:
        rows.append([DESC.get(p, p),
                     ms(agg(p, "cold", 1, "t_claim", "p50")), ms(agg(p, "cold", 16, "t_claim", "p99")),
                     ms(agg(p, "warm", 1, "t_claim", "p50")), ms(agg(p, "warm", 16, "t_claim", "p99")),
                     ms(agg(p, "warm", 64, "t_claim", "p99")),
                     sec(med([r.get("pool_refill_wait") for r in g.get((p, "warm", 64), [])][1:] or [None]))])
    out.append("#### 1. 샌드박스 생성(할당) 지연 — T2 (ms)\n\n" + table(
        ["런타임 / 노드", "콜드 c=1 p50", "콜드 c=16 p99", "웜풀 c=1 p50", "웜풀 c=16 p99", "웜풀 c=64 p99",
         "웜풀 64개 재충전(s)"], rows))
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
        r64 = g.get((p, "warm", 64), [])
        rows.append([DESC.get(p, p),
                     sec(med([r["step_wall"] for r in g.get((p, "warm", 1), [])])),
                     sec(med([r["step_wall"] for r in g.get((p, "warm", 16), [])])),
                     sec(med([r["step_wall"] for r in r64])),
                     ms(agg(p, "warm", 64, "t_exec_reward", "p50")), ms(agg(p, "warm", 64, "t_exec_reward", "p99")),
                     f"{sum(r['n'] - r['ok'] for r in r64)}/{sum(r['n'] for r in r64)}" if r64 else "-"])
    out.append("#### 3. 동시성 확장성 — 웜 풀, 스텝(동시 N개 롤아웃 전체) wall-clock\n\n" + table(
        ["런타임 / 노드", "c=1 (s)", "c=16 (s)", "c=64 (s)", "c=64 보상검증 p50 (ms)", "c=64 보상검증 p99 (ms)",
         "c=64 실패"], rows))
    return "\n\n".join(out)


def rl_rows(R, tag):
    R = [r for r in R if r.get("tag", "baseline") == tag and r["step"] > 0]  # step 0 = 워밍업 제외
    g = defaultdict(list)
    for r in R:
        g[(r["profile"], r["sandbox_mode"])].append(r)
    res = {}
    for (p, m), rs in g.items():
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
    a, b = tags[0], tags[-1]
    ra, rb = rl_rows(R, a), rl_rows(R, b)
    rows = []
    for k in order({x[0] for x in ra}):
        for m in ["cold", "warm", "reuse"]:
            if (k, m) in ra and (k, m) in rb:
                va, vb = ra[(k, m)], rb[(k, m)]
                for f, label, fmt in [("T_reward_wall", "보상 대기(s)", sec), ("T2_claim_p99", "T2 할당 p99(ms)", ms),
                                      ("T34_exec_p99", "실행 p99(ms)", ms), ("T_total", "스텝 합계(s)", sec),
                                      ("gpu_idle_ratio", "GPU 유휴 비율", lambda x: f"{x:.0%}")]:
                    x, y = va[f], vb[f]
                    if x is None or y is None:
                        continue
                    d = f"{(y - x) / x:+.0%}" if x else "-"
                    rows.append([DESC.get(k, k), m, label, fmt(x), fmt(y), d])
    return f"#### 튜닝 전/후 비교 — `{a}` → `{b}`\n\n" + table(["런타임 / 노드", "모드", "지표", a, b, "변화"], rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", default="results/bench.jsonl")
    ap.add_argument("--rl", default="results/rl.jsonl")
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
    if len(tags) > 1 and R:
        parts.append(compare(R, tags))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    open(a.out, "w").write("\n\n".join(parts) + "\n")


if __name__ == "__main__":
    main()
