"""
OpenSandbox 기반 GRPO(RLVR) 학습 루프 + 구간별 타임스탬프 계측 (동기식 / 큐 기반 비동기식).

정책 모델(Qwen2.5-Coder-0.5B-Instruct)이 MBPP 문제에 대한 코드를 생성하면,
completion 1개당 샌드박스 1개에서 `코드 + assert 테스트`를 실행해 통과 여부(0/1)를 보상으로 사용한다.

──────────────────────────────────────────────────────────────────────────────
파이프라인 (--staleness)
  0 (동기식, 기본)   : [T1 생성] → [샌드박스 보상 대기] → [T6 업데이트] → 다음 스텝
                       GPU 는 보상 대기 동안 유휴(GPU Bubble).
  S>=1 (큐 비동기식) : GPU 는 배치 k 를 생성하자마자 보상 큐에 넣고, 바로 배치 k+1 생성을 시작한다.
                       보상 워커(별도 스레드의 asyncio 루프)가 큐에서 롤아웃을 꺼내 샌드박스로 실행하고,
                       GPU 는 S 스텝 이전 배치의 보상이 준비되면 그 배치로 업데이트한다.
                       → 생성/업데이트(GPU)와 보상 계산(CPU 샌드박스)이 겹쳐서 실행된다.
                       대가: 최대 S 스텝 지난(off-policy) 정책의 샘플로 업데이트한다.

샌드박스 할당 (--sandbox-mode)
  cold  : 롤아웃마다 이미지로 새 샌드박스 생성 (풀 없음)
  warm  : 롤아웃마다 웜 풀(poolRef)에서 claim 후 kill
  reuse : 샌드박스 K 개를 미리 할당해 두고 롤아웃이 돌려가며 사용 (세션 재사용 패턴)
          장애 복구는 파드 IP 가 아니라 샌드박스 ID 기준 (파드 재생성·컨테이너 재시작으로 IP/토큰이 바뀌어도 동작):
            실행 실패 1회차 → Sandbox.connect(id) 로 엔드포인트를 다시 조회해 재접속 후 재시도
            실행 실패 2회차 → 그 샌드박스를 kill 하고 웜 풀에서 새로 claim 해 교체 (K 유지), 교체본으로 재시도
          세 번 다 실패한 롤아웃은 보상 0 이 아니라 '결과 없음'(None)으로 기록하고 advantage 계산에서 뺀다
          (인프라 장애가 '코드가 틀렸다'는 학습 신호로 섞이지 않게). 헬스체크는 실패할 때만 하므로
          정상 경로의 T2~T5 계측은 바뀌지 않는다. 샌드박스 TTL(60분)은 백그라운드에서 20분마다 연장한다.

동시 실행 상한 (--max-inflight K)
  동시에 실행 중인 샌드박스 수의 상한 = "샌드박스에 배정한 CPU 용량"의 대리 변수.
  K 를 줄여 가며 GPU 가동률이 떨어지기 시작하는 지점을 찾으면 필요한 CPU 양을 실측할 수 있다.

계측 (bottlenecks/gpu-bubble-diagnosis.md 의 T1~T6 정의)
  T1 generate  : GPU 추론
  T2 claim     : Sandbox.create (웜 풀 / 콜드)
  T3+T4 exec   : 코드 전송 + 실행 + 결과 수신
  T5 cleanup   : kill (reuse 모드는 작업 파일 정리)
  T6 update    : logprob 계산 + backward + optimizer step
  gpu_wait     : GPU 가 보상을 기다리며 논 시간 (동기식에서는 = 보상 wall-clock)
  cpu_sec      : 샌드박스 안에서 사용자 코드가 실제로 쓴 CPU 시간 (getrusage) → CPU 사이징 근거
──────────────────────────────────────────────────────────────────────────────
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import json
import os
import re
import threading
import time
from datetime import timedelta

import torch
from datasets import load_dataset
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig
from transformers import AutoModelForCausalLM, AutoTokenizer

SYSTEM = "You are a Python expert. Reply with a single ```python code block that defines the requested function. No explanations."
CODE_RE = re.compile(r"```(?:python)?\n(.*?)```", re.S)

# 샌드박스 안에서 실행되는 래퍼: 사용자 코드를 timeout 으로 실행하고, 자식 프로세스 CPU 시간(user+sys)을 출력
RUNNER = (
    "import subprocess,resource,sys\n"
    "p=subprocess.run(['timeout','{t}','python3','{d}/sol.py'],capture_output=True,text=True)\n"
    "r=resource.getrusage(resource.RUSAGE_CHILDREN)\n"
    "print(p.stdout[-2000:]);print('__CPU=%.4f'%(r.ru_utime+r.ru_stime));sys.exit(p.returncode)\n"
)
CPU_RE = re.compile(r"__CPU=([0-9.]+)")

# --jail bwrap: 세션 재사용 샌드박스 안에서 롤아웃마다 bubblewrap 으로 한 번 더 격리
#   - 루트 파일시스템 읽기 전용, /tmp 는 롤아웃마다 새 tmpfs (이전 롤아웃의 흔적이 안 보임)
#   - 네트워크·IPC·UTS·사용자 네임스페이스 분리 (네트워크 차단)
#   - PID 네임스페이스는 쓰지 않음: 컨테이너 안에서는 새 /proc 마운트가 막혀 있어(가려진 /proc 경로) 기존 /proc 를 읽기 전용으로 연결
JAIL_DIR = "/w"
BWRAP = ("bwrap --unshare-user --unshare-ipc --unshare-net --unshare-uts --unshare-cgroup-try --die-with-parent "
         "--new-session --ro-bind / / --tmpfs /tmp --bind /w /w --dev /dev --ro-bind /proc /proc --chdir /w ")
JAIL_SETUP = ("command -v bwrap >/dev/null || (apt-get -qq update >/dev/null && "
              "DEBIAN_FRONTEND=noninteractive apt-get -qq install -y bubblewrap >/dev/null); mkdir -p /w; command -v bwrap")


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


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


class SandboxRunner:
    """보상 워커. 전용 스레드의 asyncio 루프에서 동작하며, 배치 단위 작업을 Future 로 돌려준다."""

    def __init__(self, url, mode, pool, image, exec_timeout, max_inflight, jail="none"):
        self.cfg = ConnectionConfig(domain=url.replace("http://", ""), api_key=os.environ.get("OPEN_SANDBOX_API_KEY"),
                                    request_timeout=timedelta(seconds=300))
        self.mode, self.pool, self.image, self.exec_timeout = mode, pool, image, exec_timeout
        self.jail = jail
        self.wdir = JAIL_DIR if jail == "bwrap" else "/tmp"
        self.max_inflight = max_inflight
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.sem: asyncio.Semaphore | None = None
        self.free: asyncio.Queue | None = None
        self.active: dict[str, Sandbox] = {}  # reuse 모드: 샌드박스 ID → 현재 연결 (TTL 연장·종료용)
        self.renew_task: asyncio.Task | None = None
        self.busy_sec = 0.0  # 샌드박스 점유 시간 합계 (동시성 실측용)

    def call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    async def _create(self) -> Sandbox:
        kw = dict(connection_config=self.cfg, timeout=timedelta(minutes=60), ready_timeout=timedelta(seconds=180),
                  resource={"cpu": "1", "memory": "1Gi"})
        # warm: 롤아웃마다 웜 풀에서 claim / reuse: 처음 K 개만 웜 풀에서 claim 해 두고 계속 재사용 / cold: 이미지로 새로 생성
        if self.mode in ("warm", "reuse"):
            return await Sandbox.create(extensions={"poolRef": self.pool}, **kw)
        return await Sandbox.create(self.image, **kw)

    async def _prepare(self) -> float:
        self.sem = asyncio.Semaphore(self.max_inflight)
        if self.mode != "reuse":
            return 0.0
        t = time.perf_counter()
        # 풀이 K 개 이상 준비될 때까지 대기 (모자란 상태로 K 개를 동시에 claim 하면 초과분이 POD_READY_TIMEOUT)
        if self.pool:
            import sys
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # ConfigMap 마운트(/code)
            from sandbox_bench import wait_pool
            await wait_pool(self.pool, self.max_inflight)
        res = await asyncio.gather(*[self._create() for _ in range(self.max_inflight)], return_exceptions=True)
        self.free = asyncio.Queue()
        for s in res:
            if not isinstance(s, BaseException):
                self.free.put_nowait(s)
                self.active[s.id] = s
        if self.jail == "bwrap" and not any(isinstance(x, BaseException) for x in res):
            res = list(res) + list(await asyncio.gather(*[self._setup_jail(sb) for sb in res], return_exceptions=True))
            res = [x for x in res if x is not None]
        errs = [e for e in res if isinstance(e, BaseException)]
        if errs:  # 일부만 성공한 경우 잡아둔 샌드박스를 반납하고 실패 (풀 누수 방지)
            await self._shutdown()
            raise errs[0]
        self.renew_task = asyncio.ensure_future(self._renew_loop())
        return time.perf_counter() - t

    async def _setup_jail(self, sb: Sandbox) -> None:
        ex = await sb.commands.run(JAIL_SETUP)
        if "bwrap" not in "".join(m.text for m in ex.logs.stdout):
            raise RuntimeError("bubblewrap 설치 실패 (샌드박스 egress 확인)")

    async def _renew_loop(self) -> None:
        """reuse 모드: 샌드박스 TTL(60분) 연장. renew 는 생명주기 API(서버)라 파드 IP 와 무관하다."""
        while True:
            await asyncio.sleep(20 * 60)
            for sb in list(self.active.values()):
                try:
                    await sb.renew(timedelta(minutes=60))
                except Exception:  # noqa: BLE001  (죽은 샌드박스는 다음 실행 실패 때 교체된다)
                    pass

    async def _recover(self, old: Sandbox, hard: bool) -> Sandbox:
        """reuse 모드 장애 복구 (샌드박스 ID 기준).
        hard=False: 같은 ID 로 재접속. 서버에 엔드포인트를 다시 물어보므로 파드 IP·execd 토큰이 바뀌었어도 새 주소로 붙는다.
        hard=True 또는 재접속 실패: 기존 샌드박스를 kill 하고 웜 풀에서 새로 claim 해 교체한다."""
        if not hard:
            try:
                sb = await Sandbox.connect(old.id, connection_config=self.cfg, connect_timeout=timedelta(seconds=10))
                if self.jail == "bwrap":
                    await self._setup_jail(sb)  # 컨테이너가 재시작됐으면 /w 와 bwrap 설치가 사라졌을 수 있다
                await self._close_quietly(old, kill=False)
                self.active[sb.id] = sb
                return sb
            except Exception:  # noqa: BLE001
                pass
        self.active.pop(old.id, None)
        await self._close_quietly(old, kill=True)
        sb = await self._create()
        self.active[sb.id] = sb
        if self.jail == "bwrap":
            await self._setup_jail(sb)
        return sb

    @staticmethod
    async def _close_quietly(sb: Sandbox, kill: bool) -> None:
        try:
            if kill:
                await sb.kill()
            await sb.close()
        except Exception:  # noqa: BLE001
            pass

    def prepare(self) -> float:
        return self.call(self._prepare()).result()

    async def _exec(self, sbx: Sandbox, script: str) -> tuple[float, float | None]:
        b64s = base64.b64encode(script.encode()).decode()
        b64r = base64.b64encode(RUNNER.format(t=self.exec_timeout, d=self.wdir).encode()).decode()
        d = self.wdir
        run = (BWRAP if self.jail == "bwrap" else "") + f"python3 {d}/run.py"
        cmd = f"echo {b64s} | base64 -d > {d}/sol.py && echo {b64r} | base64 -d > {d}/run.py && {run}"
        ex = await sbx.commands.run(cmd)
        out = "".join(m.text for m in ex.logs.stdout)
        m = CPU_RE.search(out)
        ok = ex.error is None and ex.exit_code in (0, None) and "PASS" in out
        return (1.0 if ok else 0.0), (float(m.group(1)) if m else None)

    async def _one_reuse(self, script: str) -> dict:
        """reuse 모드 롤아웃: 실행 실패 시 재접속 → 교체 순으로 복구하고, 교체본을 큐에 돌려 K 를 유지한다."""
        r: dict = {"reward": None}
        async with self.sem:
            t0 = time.perf_counter()
            try:
                # 모든 샌드박스가 교체 실패로 사라졌을 때 영원히 기다리지 않도록 상한을 둔다
                sbx = await asyncio.wait_for(self.free.get(), timeout=300)
            except asyncio.TimeoutError:
                r.update(t_claim=time.perf_counter() - t0, error="create:no healthy sandbox in reuse queue")
                return r
            r["t_claim"] = time.perf_counter() - t0
            t = time.perf_counter()
            for attempt in range(3):  # 원래 샌드박스 → 같은 ID 재접속 → 새 샌드박스
                try:
                    # 사라진 파드 IP 로 보낸 요청은 연결 거부 없이 TCP 재시도(~2분)까지 매달린다 (EKS 실측 165초).
                    # 사용자 코드는 샌드박스 안에서 exec_timeout 으로 끊기므로, 그 + 15초 안에 응답이 없으면 장애로 본다.
                    r["reward"], r["cpu_sec"] = await asyncio.wait_for(self._exec(sbx, script),
                                                                       timeout=self.exec_timeout + 15)
                    break
                except Exception as e:  # noqa: BLE001  (사용자 코드 실패는 예외가 아니라 exit code 로 온다 → 여기는 인프라 오류)
                    r["error"] = f"exec:{type(e).__name__}:{e}"[:200]
                    try:
                        sbx = await self._recover(sbx, hard=attempt > 0)
                        r["recovered"] = r.get("recovered", 0) + 1
                    except Exception as e2:  # noqa: BLE001  교체본도 못 만들면 이 슬롯은 잃는다
                        r["error"] = f"recover:{type(e2).__name__}:{e2}"[:200]
                        sbx = None
                        break
            if r["reward"] is not None:
                r.pop("error", None)  # 복구 후 재시도에 성공했으면 오류가 아니다 (recovered 로만 남김)
            r["t_exec"] = time.perf_counter() - t
            t = time.perf_counter()
            if sbx is not None:
                try:
                    await sbx.commands.run(f"rm -rf {self.wdir}/sol.py {self.wdir}/run.py {self.wdir}/__pycache__")
                except Exception:  # noqa: BLE001  (정리 실패는 다음 롤아웃의 실행 실패 → 복구 경로로 처리된다)
                    pass
                self.free.put_nowait(sbx)
            r["t_cleanup"] = time.perf_counter() - t
            self.busy_sec += time.perf_counter() - t0
        return r

    async def _one(self, script: str) -> dict:
        if self.mode == "reuse":
            return await self._one_reuse(script)
        r: dict = {"reward": 0.0}
        async with self.sem:
            t0 = time.perf_counter()
            try:
                sbx = await self._create()
            except Exception as e:  # noqa: BLE001
                r.update(t_claim=time.perf_counter() - t0, error=f"create:{type(e).__name__}:{e}"[:200])
                return r
            r["t_claim"] = time.perf_counter() - t0
            t = time.perf_counter()
            try:
                r["reward"], r["cpu_sec"] = await self._exec(sbx, script)
            except Exception as e:  # noqa: BLE001
                r["error"] = f"exec:{type(e).__name__}:{e}"[:200]
            r["t_exec"] = time.perf_counter() - t
            t = time.perf_counter()
            try:
                await sbx.kill()
            except Exception:  # noqa: BLE001
                pass
            await sbx.close()
            r["t_cleanup"] = time.perf_counter() - t
            self.busy_sec += time.perf_counter() - t0
        return r

    async def _batch(self, scripts):
        t = time.perf_counter()
        res = await asyncio.gather(*[self._one(s) for s in scripts])
        return list(res), time.perf_counter() - t

    def submit(self, scripts):
        """논블로킹: 배치를 보상 큐에 넣고 Future 를 반환."""
        return self.call(self._batch(scripts))

    async def _shutdown(self):
        if self.renew_task:
            self.renew_task.cancel()
        # 큐에 있는 것뿐 아니라 복구 과정에서 교체된 샌드박스까지 ID 기준으로 모두 반납 (풀 누수 방지)
        sbs = dict(self.active)
        if self.free:
            while not self.free.empty():
                s = self.free.get_nowait()
                sbs.setdefault(s.id, s)
        self.active.clear()
        await asyncio.gather(*[self._close_quietly(s, kill=True) for s in sbs.values()])

    def shutdown(self):
        self.call(self._shutdown()).result()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--sandbox-mode", choices=["cold", "warm", "reuse"], default="warm")
    ap.add_argument("--staleness", type=int, default=0, help="0=동기식, S>=1=큐 비동기식(최대 S 스텝 지연)")
    ap.add_argument("--max-inflight", type=int, default=64, help="동시 실행 샌드박스 상한 K")
    ap.add_argument("--pool", default=None)
    ap.add_argument("--image", default="python:3.12-slim")
    ap.add_argument("--model", default="Qwen/Qwen2.5-Coder-0.5B-Instruct")
    ap.add_argument("--steps", type=int, default=6)
    ap.add_argument("--prompts-per-step", type=int, default=8)
    ap.add_argument("--group-size", type=int, default=8)
    ap.add_argument("--max-new-tokens", type=int, default=320)
    ap.add_argument("--lr", type=float, default=1e-6)
    ap.add_argument("--exec-timeout", type=int, default=10)
    ap.add_argument("--jail", choices=["none", "bwrap"], default="none", help="reuse 모드에서 롤아웃별 bubblewrap 격리")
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
    runner = SandboxRunner(a.url, a.sandbox_mode, a.pool or f"pool-{a.profile}", a.image, a.exec_timeout,
                           a.max_inflight, a.jail)
    t_prepare = runner.prepare()
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    fout = open(a.out, "a")
    pipeline = "sync" if a.staleness == 0 else f"async-s{a.staleness}"

    def generate(step):
        """T1: GPU 생성. 반환: 업데이트에 필요한 텐서 + 보상 스크립트."""
        exs = [ds[(step * a.prompts_per_step + i) % len(ds)] for i in range(a.prompts_per_step)]
        prompts = [build_prompt(tok, ex) for ex in exs for _ in range(a.group_size)]
        exs_rep = [ex for ex in exs for _ in range(a.group_size)]
        torch.cuda.synchronize(); t = time.perf_counter()
        model.eval(); model.config.use_cache = True
        enc = tok(prompts, return_tensors="pt", padding=True).to(dev)
        with torch.no_grad():
            gen = model.generate(**enc, do_sample=True, temperature=1.0, top_p=1.0,
                                 max_new_tokens=a.max_new_tokens, pad_token_id=tok.pad_token_id)
        torch.cuda.synchronize(); t1 = time.perf_counter() - t
        plen = enc["input_ids"].shape[1]
        comp_ids = gen[:, plen:]
        completions = tok.batch_decode(comp_ids, skip_special_tokens=True)
        scripts = [make_script(c, ex) for c, ex in zip(completions, exs_rep)]
        return {"step": step, "gen": gen, "enc_mask": enc["attention_mask"], "plen": plen, "comp_ids": comp_ids,
                "t1": t1, "gen_tokens": int((comp_ids != tok.pad_token_id).sum()), "scripts": scripts}

    def update(b, rewards):
        """T6: GRPO 업데이트 (그룹 내 정규화 advantage, 시퀀스 평균 logprob)."""
        torch.cuda.synchronize(); t = time.perf_counter()
        model.train(); model.config.use_cache = False
        # 보상이 NaN(인프라 장애로 결과 없음)인 롤아웃은 그룹 평균/표준편차 계산에서 빼고 advantage 0 으로 둔다.
        # NaN 이 없으면 기존 식 (g - mean) / (std + 1e-4) (std 는 불편 추정)과 같은 값이다.
        g = rewards.view(a.prompts_per_step, a.group_size)
        valid = ~torch.isnan(g)
        cnt = valid.sum(1, keepdim=True)
        mean = torch.where(valid, g, 0.0).sum(1, keepdim=True) / cnt.clamp(min=1)
        var = torch.where(valid, (g - mean) ** 2, 0.0).sum(1, keepdim=True) / (cnt - 1).clamp(min=1)
        adv = torch.where(valid, (g - mean) / (var.sqrt() + 1e-4), 0.0).view(-1).to(dev)
        gen, plen, comp_ids = b["gen"], b["plen"], b["comp_ids"]
        attn = (gen != tok.pad_token_id).long()
        attn[:, :plen] = b["enc_mask"]
        comp_mask = attn[:, plen:].float()
        opt.zero_grad(set_to_none=True)
        mb = 16
        for i in range(0, gen.shape[0], mb):
            logits = model(input_ids=gen[i:i + mb], attention_mask=attn[i:i + mb]).logits[:, plen - 1:-1].float()
            lp = torch.log_softmax(logits, -1).gather(-1, comp_ids[i:i + mb].unsqueeze(-1)).squeeze(-1)
            m = comp_mask[i:i + mb]
            seq_lp = (lp * m).sum(1) / m.sum(1).clamp(min=1)
            (-(adv[i:i + mb] * seq_lp).sum() / gen.shape[0]).backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        torch.cuda.synchronize()
        return time.perf_counter() - t

    def finish(b, fut, t_submit):
        """보상 Future 를 기다린 뒤(=GPU 유휴) 업데이트하고 결과 행을 기록."""
        t = time.perf_counter()
        res, t_reward = fut.result()
        gpu_wait = time.perf_counter() - t
        rewards = torch.tensor([float("nan") if r["reward"] is None else r["reward"] for r in res], dtype=torch.float32)
        t6 = update(b, rewards)
        n = len(res)
        row = {
            "tag": a.tag, "profile": a.profile, "sandbox_mode": a.sandbox_mode, "pipeline": pipeline,
            "max_inflight": a.max_inflight, "step": b["step"], "n_sandboxes": n,
            "T1_generate": b["t1"], "T_reward_wall": t_reward, "gpu_wait": gpu_wait, "T6_update": t6,
            "T2_claim_p50": pct([r.get("t_claim") for r in res], .5), "T2_claim_p99": pct([r.get("t_claim") for r in res], .99),
            "T34_exec_p50": pct([r.get("t_exec") for r in res], .5), "T34_exec_p99": pct([r.get("t_exec") for r in res], .99),
            "T5_cleanup_p50": pct([r.get("t_cleanup") for r in res], .5),
            "cpu_sec_mean": (sum(r.get("cpu_sec") or 0 for r in res) / n) if n else None,
            "sandbox_sec_mean": (sum((r.get("t_claim") or 0) + (r.get("t_exec") or 0) + (r.get("t_cleanup") or 0)
                                     for r in res) / n) if n else None,
            "reward_mean": float(torch.nanmean(rewards)), "gen_tokens": b["gen_tokens"],
            "errors": sum("error" in r for r in res), "error_samples": [r["error"] for r in res if "error" in r][:2],
            # reuse 모드 장애 복구: recovered = 재접속/교체가 일어난 롤아웃 수, no_reward = 복구 후에도 실패해 학습에서 뺀 수
            "recovered": sum(1 for r in res if r.get("recovered")), "no_reward": sum(r["reward"] is None for r in res),
        }
        fout.write(json.dumps(row) + "\n"); fout.flush()
        print(f"[{a.profile}/{a.sandbox_mode}/{pipeline}/K={a.max_inflight}] step={b['step']} T1={b['t1']:.1f}s "
              f"reward={t_reward:.2f}s gpu_wait={gpu_wait:.2f}s T6={t6:.1f}s r={row['reward_mean']:.2f} "
              f"cpu/rollout={row['cpu_sec_mean'] or 0:.3f}s err={row['errors']}", flush=True)
        return row

    # ---------------- 메인 루프 ----------------
    pending = collections.deque()
    rows = []
    t_start = time.perf_counter()
    for step in range(a.steps):
        b = generate(step)
        pending.append((b, runner.submit(b.pop("scripts")), time.perf_counter()))
        # 동기식(S=0): 바로 기다림. 비동기식: S 개까지는 기다리지 않고 다음 배치 생성으로 진행.
        while len(pending) > a.staleness:
            rows.append(finish(*pending.popleft()))
    while pending:
        rows.append(finish(*pending.popleft()))
    wall = time.perf_counter() - t_start

    # ---------------- 실행 요약 (GPU 가동률 / 처리량 / CPU 필요량) ----------------
    steady = rows[1:] if len(rows) > 1 else rows  # 첫 스텝(워밍업) 제외 평균
    gpu_busy = sum(r["T1_generate"] + r["T6_update"] for r in rows)
    rollouts = sum(r["n_sandboxes"] for r in rows)
    cpu_mean = sum(r["cpu_sec_mean"] or 0 for r in steady) / max(len(steady), 1)
    sbx_mean = sum(r["sandbox_sec_mean"] or 0 for r in steady) / max(len(steady), 1)
    thr = rollouts / wall
    summary = {
        "type": "summary", "tag": a.tag, "profile": a.profile, "sandbox_mode": a.sandbox_mode, "pipeline": pipeline,
        "max_inflight": a.max_inflight, "steps": a.steps, "wall": wall, "t_prepare": t_prepare,
        "gpu_util": gpu_busy / wall, "rollouts_per_sec": thr,
        "cpu_sec_per_rollout": cpu_mean, "sandbox_sec_per_rollout": sbx_mean,
        # 리틀의 법칙: 필요 동시 샌드박스 수 L = 처리량(λ) × 샌드박스 점유 시간(W)
        "required_concurrency": thr * sbx_mean,
        # 실제로 소모되는 vCPU = 처리량 × 롤아웃당 CPU-초 (노드 여유분/가상화 오버헤드는 별도)
        "required_vcpu_busy": thr * cpu_mean,
        "reward_mean": sum(r["reward_mean"] for r in rows) / len(rows),
        "errors": sum(r["errors"] for r in rows),
    }
    fout.write(json.dumps(summary) + "\n"); fout.flush()
    print("SUMMARY " + json.dumps(summary), flush=True)
    runner.shutdown()


if __name__ == "__main__":
    main()
