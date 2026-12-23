"""
GPU 샌드박스 벤치마크 (runc vs gVisor nvproxy) — 같은 파드 스펙에서 runtimeClassName 만 바꿔 실행.

측정 항목
  cuda_init      : 프로세스 시작 → 첫 CUDA 컨텍스트 생성 (nvproxy 의 드라이버 ioctl 검사 비용이 크게 드러남)
  launch_us      : 아주 작은 커널 1개 실행+동기화 왕복 지연 (μs)  ← ioctl 경로 오버헤드
  matmul_tflops  : bf16 8192x8192 행렬곱 처리량 (GPU 연산 자체 — 런타임과 무관해야 정상)
  h2d/d2h_gbps   : pinned 1GiB 호스트↔GPU 복사 대역폭
  llm_ms_per_tok : Qwen2.5-0.5B 배치 1 생성 지연 (실제 추론 워크로드)
"""
import json, os, sys, time
T0 = time.perf_counter()
import torch

def timed(fn, n):
    torch.cuda.synchronize(); t = time.perf_counter()
    for _ in range(n): fn()
    torch.cuda.synchronize(); return (time.perf_counter() - t) / n

r = {"runtime": os.environ.get("RUNTIME", "?")}
t = time.perf_counter(); torch.zeros(1, device="cuda"); torch.cuda.synchronize()
r["cuda_init_s"] = time.perf_counter() - t
r["import_and_init_s"] = time.perf_counter() - T0
r["gpu"] = torch.cuda.get_device_name(0)
x = torch.zeros(1, device="cuda")
for _ in range(100): x.add_(1)
r["launch_us"] = timed(lambda: (x.add_(1), torch.cuda.synchronize()), 2000) * 1e6
a = torch.randn(8192, 8192, device="cuda", dtype=torch.bfloat16); b = torch.randn_like(a)
for _ in range(3): a @ b
s = timed(lambda: a @ b, 20); r["matmul_tflops"] = 2 * 8192**3 / s / 1e12
h = torch.empty(1 << 28, dtype=torch.float32).pin_memory(); d = torch.empty_like(h, device="cuda")
s = timed(lambda: d.copy_(h, non_blocking=True), 10); r["h2d_gbps"] = h.numel() * 4 / s / 1e9
s = timed(lambda: h.copy_(d, non_blocking=True), 10); r["d2h_gbps"] = h.numel() * 4 / s / 1e9
try:
    from transformers import AutoModelForCausalLM, AutoTokenizer
    m = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
    tok = AutoTokenizer.from_pretrained(m); model = AutoModelForCausalLM.from_pretrained(m, torch_dtype=torch.bfloat16).cuda().eval()
    ids = tok("def fibonacci(n):", return_tensors="pt").to("cuda")
    with torch.no_grad():
        model.generate(**ids, max_new_tokens=16, do_sample=False)
        torch.cuda.synchronize(); t = time.perf_counter()
        out = model.generate(**ids, max_new_tokens=128, min_new_tokens=128, do_sample=False)
        torch.cuda.synchronize()
    r["llm_ms_per_tok"] = (time.perf_counter() - t) / (out.shape[1] - ids["input_ids"].shape[1]) * 1000
except Exception as e:  # noqa: BLE001
    r["llm_error"] = str(e)[:200]
print("JSON " + json.dumps(r), flush=True)
