"""
OpenSandbox 기반 GRPO(RLVR) 학습 루프 + 구간별 타임스탬프 계측.

정책 모델(Qwen2.5-Coder-0.5B-Instruct)이 MBPP 문제에 대한 코드를 생성하면,
completion 1개당 샌드박스 1개에서 `코드 + assert 테스트`를 실행해 통과 여부(0/1)를 보상으로 사용한다.

스텝 구간 (bottlenecks/gpu-bubble-diagnosis.md 의 T1~T6 정의를 따름)
  T1 generate : GPU 추론 (prompts x group_size completion 생성)
  T2 claim    : 샌드박스 할당 (Sandbox.create, 웜 풀 / 콜드)
  T3+T4 exec  : 코드 전송 + 실행 + 결과 수신
  T5 cleanup  : sandbox.kill()
  T_reward    : T2~T5 를 동시 실행한 wall-clock (GPU 입장에서의 대기 시간)
  T6 update   : logprob 계산 + backward + optimizer step

--sandbox-mode
  cold  : 스텝마다 이미지로 새 샌드박스 생성 (풀 없음)
  warm  : 스텝마다 웜 풀(poolRef)에서 claim 후 kill
  reuse : 첫 스텝에 N개를 할당해 두고 이후 스텝은 재사용 (세션 재사용 패턴)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import statistics
import time
from datetime import timedelta

import torch
from datasets import load_dataset
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig
from transformers import AutoModelForCausalLM, AutoTokenizer

SYSTEM = "You are a Python expert. Reply with a single ```python code block that defines the requested function. No explanations."
CODE_RE = re.compile(r"```(?:python)?\n(.*?)```", re.S)


def build_prompt(tok, ex) -> str:
    tests = "\n".join(ex["test_list"])
    user = f"{ex['prompt']}\nYour code should pass these tests:\n{tests}"
    return tok.apply_chat_template([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                                   tokenize=False, add_generation_prompt=True)


def make_script(completion: str, ex) -> str:
    m = CODE_RE.search(completion)
    code = m.group(1) if m else completion
    imports = ex.get("test_imports") or []
    return "\n".join(list(imports) + [code, ""] + list(ex["test_list"]) + ["print('PASS')"])


class SandboxRunner:
    def __init__(self, url: str, mode: str, pool: str | None, image: str, exec_timeout: int):
        self.cfg = ConnectionConfig(domain=url.replace("http://", ""), api_key=os.environ.get("OPEN_SANDBOX_API_KEY"),
                                    request_timeout=timedelta(seconds=300))
        self.mode, self.pool, self.image, self.exec_timeout = mode, pool, image, exec_timeout
        self.reused: list[Sandbox] = []

    async def _create(self) -> Sandbox:
        kw = dict(connection_config=self.cfg, timeout=timedelta(minutes=30), ready_timeout=timedelta(seconds=180),
                  resource={"cpu": "1", "memory": "1Gi"})
        if self.mode == "warm":
            return await Sandbox.create(extensions={"poolRef": self.pool}, **kw)
        return await Sandbox.create(self.image, **kw)

    async def _exec(self, sbx: Sandbox, script: str) -> float:
        b64 = base64.b64encode(script.encode()).decode()
        cmd = f"echo {b64} | base64 -d > /tmp/sol.py && timeout {self.exec_timeout} python3 /tmp/sol.py"
        ex = await sbx.commands.run(cmd)
        out = "".join(m.text for m in ex.logs.stdout)
        return 1.0 if (ex.error is None and (ex.exit_code in (0, None)) and "PASS" in out) else 0.0

    async def _one(self, idx: int, script: str) -> dict:
        r: dict = {"reward": 0.0}
        t0 = time.perf_counter()
        try:
            sbx = self.reused[idx] if self.mode == "reuse" else await self._create()
        except Exception as e:  # noqa: BLE001
            r.update(t_claim=time.perf_counter() - t0, error=f"create:{type(e).__name__}:{e}"[:200])
            return r
        r["t_claim"] = time.perf_counter() - t0
        t = time.perf_counter()
        try:
            r["reward"] = await self._exec(sbx, script)
        except Exception as e:  # noqa: BLE001
            r["error"] = f"exec:{type(e).__name__}:{e}"[:200]
        r["t_exec"] = time.perf_counter() - t
        if self.mode != "reuse":
            t = time.perf_counter()
            try:
                await sbx.kill()
            except Exception:  # noqa: BLE001
                pass
            await sbx.close()
            r["t_cleanup"] = time.perf_counter() - t
        else:
            # 세션 재사용: kill 대신 작업 디렉터리만 초기화
            t = time.perf_counter()
            try:
                await sbx.commands.run("rm -f /tmp/sol.py")
            except Exception:  # noqa: BLE001
                pass
            r["t_cleanup"] = time.perf_counter() - t
        return r

    async def prepare(self, n: int) -> float:
        if self.mode != "reuse":
            return 0.0
        t = time.perf_counter()
        self.reused = list(await asyncio.gather(*[self._create() for _ in range(n)]))
        return time.perf_counter() - t

    async def run(self, scripts: list[str]) -> list[dict]:
        return list(await asyncio.gather(*[self._one(i, s) for i, s in enumerate(scripts)]))

    async def shutdown(self):
        for s in self.reused:
            try:
                await s.kill()
                await s.close()
            except Exception:  # noqa: BLE001
                pass


def p(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--sandbox-mode", choices=["cold", "warm", "reuse"], default="warm")
    ap.add_argument("--pool", default=None)
    ap.add_argument("--image", default="python:3.12-slim")
    ap.add_argument("--model", default="Qwen/Qwen2.5-Coder-0.5B-Instruct")
    ap.add_argument("--steps", type=int, default=6)
    ap.add_argument("--prompts-per-step", type=int, default=8)
    ap.add_argument("--group-size", type=int, default=8)
    ap.add_argument("--max-new-tokens", type=int, default=320)
    ap.add_argument("--lr", type=float, default=1e-6)
    ap.add_argument("--exec-timeout", type=int, default=10)
    ap.add_argument("--out", default="/results/rl.jsonl")
    ap.add_argument("--tag", default="baseline", help="튜닝 전/후 비교용 라벨 (baseline / tuned-...)")
    a = ap.parse_args()

    torch.manual_seed(0)
    dev = "cuda"
    tok = AutoTokenizer.from_pretrained(a.model, padding_side="left")
    model = AutoModelForCausalLM.from_pretrained(a.model, torch_dtype=torch.bfloat16).to(dev)
    model.gradient_checkpointing_enable()
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr)
    ds = load_dataset("google-research-datasets/mbpp", "sanitized", split="train").shuffle(seed=0)

    runner = SandboxRunner(a.url, a.sandbox_mode, a.pool or f"pool-{a.profile}", a.image, a.exec_timeout)
    loop = asyncio.new_event_loop()
    n_total = a.prompts_per_step * a.group_size
    t_prepare = loop.run_until_complete(runner.prepare(n_total))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    fout = open(a.out, "a")

    for step in range(a.steps):
        exs = [ds[(step * a.prompts_per_step + i) % len(ds)] for i in range(a.prompts_per_step)]
        prompts = [build_prompt(tok, ex) for ex in exs for _ in range(a.group_size)]
        exs_rep = [ex for ex in exs for _ in range(a.group_size)]
        t_step = time.perf_counter()

        # ---- T1: GPU 생성 ----
        torch.cuda.synchronize(); t = time.perf_counter()
        model.eval(); model.config.use_cache = True
        enc = tok(prompts, return_tensors="pt", padding=True).to(dev)
        with torch.no_grad():
            gen = model.generate(**enc, do_sample=True, temperature=1.0, top_p=1.0,
                                 max_new_tokens=a.max_new_tokens, pad_token_id=tok.pad_token_id)
        torch.cuda.synchronize(); t1 = time.perf_counter() - t
        comp_ids = gen[:, enc["input_ids"].shape[1]:]
        completions = tok.batch_decode(comp_ids, skip_special_tokens=True)
        gen_tokens = int((comp_ids != tok.pad_token_id).sum())

        # ---- T2~T5: 샌드박스 보상 ----
        scripts = [make_script(c, ex) for c, ex in zip(completions, exs_rep)]
        t = time.perf_counter()
        res = loop.run_until_complete(runner.run(scripts))
        t_reward = time.perf_counter() - t
        rewards = torch.tensor([r["reward"] for r in res], dtype=torch.float32)

        # ---- T6: GRPO 업데이트 ----
        torch.cuda.synchronize(); t = time.perf_counter()
        model.train(); model.config.use_cache = False
        g = rewards.view(a.prompts_per_step, a.group_size)
        adv = ((g - g.mean(1, keepdim=True)) / (g.std(1, keepdim=True) + 1e-4)).view(-1).to(dev)
        attn = (gen != tok.pad_token_id).long()
        attn[:, : enc["input_ids"].shape[1]] = enc["attention_mask"]
        comp_mask = attn[:, enc["input_ids"].shape[1]:].float()
        opt.zero_grad(set_to_none=True)
        mb = 16
        for i in range(0, gen.shape[0], mb):
            logits = model(input_ids=gen[i:i + mb], attention_mask=attn[i:i + mb]).logits
            logits = logits[:, enc["input_ids"].shape[1] - 1:-1].float()
            lp = torch.log_softmax(logits, -1).gather(-1, comp_ids[i:i + mb].unsqueeze(-1)).squeeze(-1)
            m = comp_mask[i:i + mb]
            seq_lp = (lp * m).sum(1) / m.sum(1).clamp(min=1)
            loss = -(adv[i:i + mb] * seq_lp).sum() / gen.shape[0]
            loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        torch.cuda.synchronize(); t6 = time.perf_counter() - t

        t_total = time.perf_counter() - t_step
        claims = [r.get("t_claim") for r in res]
        execs = [r.get("t_exec") for r in res]
        cleans = [r.get("t_cleanup") for r in res]
        row = {
            "tag": a.tag, "profile": a.profile, "sandbox_mode": a.sandbox_mode, "step": step, "n_sandboxes": n_total,
            "t_prepare": t_prepare if step == 0 else 0.0,
            "T1_generate": t1, "T_reward_wall": t_reward, "T6_update": t6, "T_total": t_total,
            "T2_claim_p50": p(claims, .5), "T2_claim_p99": p(claims, .99),
            "T34_exec_p50": p(execs, .5), "T34_exec_p99": p(execs, .99),
            "T5_cleanup_p50": p(cleans, .5), "T5_cleanup_p99": p(cleans, .99),
            "gpu_idle_ratio": t_reward / t_total,
            "reward_mean": float(rewards.mean()), "gen_tokens": gen_tokens,
            "errors": sum("error" in r for r in res),
            "error_samples": [r["error"] for r in res if "error" in r][:2],
        }
        fout.write(json.dumps(row) + "\n"); fout.flush()
        print(f"[{a.profile}/{a.sandbox_mode}] step={step} T1={t1:.1f}s reward_wall={t_reward:.2f}s T6={t6:.1f}s "
              f"total={t_total:.1f}s idle={row['gpu_idle_ratio']:.0%} reward={row['reward_mean']:.2f} err={row['errors']}",
              flush=True)

    loop.run_until_complete(runner.shutdown())


if __name__ == "__main__":
    main()
