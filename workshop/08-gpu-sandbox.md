# 8. (선택) GPU 샌드박스 — runc vs gVisor nvproxy

리워드 모델·생성 서버처럼 **GPU 를 쓰는 코드도 격리해야 할 때** 선택지는 다음과 같습니다.

| 방식 | 격리 | 상태 |
| :--- | :--- | :--- |
| runc + nvidia-container-runtime | 네임스페이스 (커널 공유) | 기본, 측정 |
| gVisor + nvproxy | 사용자 공간 커널, GPU ioctl 은 허용 목록으로 중계 | **측정** |
| Kata + VFIO 패스스루 | VM (GPU 를 통째로 VM 에 할당) | 범위 밖 |
| Nitro Sandbox | VM | GPU 미지원 |

## 사전 조건

- GPU 노드(g6e.2xlarge, AL2023, NVIDIA 드라이버 580.196.11). nvproxy 가 드라이버 버전을 지원하는지 확인:
  `runsc nvproxy list-supported-drivers | grep 580.196.11`
- 학습 driver 파드가 GPU 1장을 쓰고 있으므로 스크립트가 측정 동안 내렸다가 끝나면 다시 띄웁니다.

## 런타임 등록 (`src/infra/runtimes/gvisor-gpu.yaml`)

DaemonSet 이 GPU 노드에 runsc 를 설치하고 containerd 에 핸들러 `runsc-gpu` 를 추가합니다.

```toml
# /etc/containerd/runsc-gpu.toml
[runsc_config]
  nvproxy = "true"
  nvproxy-docker = "true"     # NVIDIA_VISIBLE_DEVICES 등 nvidia 런타임 방식의 환경변수로 장치 주입

# /etc/containerd/config.toml 에 추가
[plugins."io.containerd.cri.v1.runtime".containerd.runtimes.runsc-gpu]
  runtime_type = "io.containerd.runsc.v1"
[plugins."io.containerd.cri.v1.runtime".containerd.runtimes.runsc-gpu.options]
  TypeUrl = "io.containerd.runsc.v1.options"
  ConfigPath = "/etc/containerd/runsc-gpu.toml"
```

> **하지 말 것**: `runtime_type = "io.containerd.runc.v2"` + `BinaryName = nvidia-container-runtime → runsc` 처럼 runc shim 에 runsc 를 끼우는 방식.
> 컨테이너는 실행되지만 종료 코드와 stdout 이 shim 에 전달되지 않아 **파드가 Running 에서 멈추고 logs/exec 가 실패**합니다 (`runsc list` 에서는 이미 stopped).
> 반드시 runsc 전용 shim(`io.containerd.runsc.v1`)을 써야 합니다.

## 실행

```bash
cd src
./08-run-gpu-sandbox.sh                 # runc, gvisor-gpu 각 3회 → results/gpu.jsonl (~10분)
RTS=gvisor-gpu ./08-run-gpu-sandbox.sh  # 한 런타임만 다시
```

측정 항목 (`src/gpu-bench/gpu_bench.py`): 파드 기동, `import torch`+CUDA 초기화, 커널 launch 왕복, bf16 matmul, H2D/D2H, Qwen2.5-0.5B 토큰 지연.

## 결과 (L40S, 3회 중앙값)

| 항목 | runc | gVisor nvproxy | 차이 |
| :--- | ---: | ---: | ---: |
| 파드 생성 → 컨테이너 시작 | 1s | 1s | 0 |
| `import torch` + 첫 CUDA 컨텍스트 | 1.37s | 2.18s | **+59%** |
| 첫 CUDA 컨텍스트 생성만 | 0.216s | 0.269s | +25% |
| 작은 커널 launch+sync 왕복 | 13.5µs | 14.4µs | +6% |
| bf16 8192² matmul | 210 TFLOPS | 210 TFLOPS | 0 |
| H2D / D2H | 13.47 / 13.22 GB/s | 13.47 / 13.22 GB/s | 0 |
| Qwen2.5-0.5B 생성 | 19.7 ms/tok | 20.1 ms/tok | +2.5% |

해석
- GPU 연산과 DMA 는 gVisor 를 거치지 않으므로 **처리량 손실 없음**.
- 오버헤드는 기동 시 파일 열기(`import torch`, +0.8s)와 CUDA 초기화 ioctl(+50ms)에 집중.
- 상주형 GPU 워커는 gVisor 로 격리해도 비용이 거의 없고, 짧은 GPU 작업을 자주 띄우는 구조라면 기동 비용이 누적되므로 워커를 재사용할 것.

## 정리

스크립트가 마지막에 `k8s/driver.yaml` 을 다시 적용합니다. 중간에 실패했다면 직접 복구:

```bash
kubectl apply -f src/k8s/driver.yaml && kubectl -n rl-bench wait --for=condition=Ready pod/driver --timeout=20m
```
