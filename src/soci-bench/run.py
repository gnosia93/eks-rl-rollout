"""
SOCI 사용/미사용 이미지 기동 비교 (로컬에서 kubectl 로 실행).

조건(노드 클래스)마다 이미지를 하나씩 "처음" 받아 실행하고 다음을 기록한다.
  pull_s      : kubelet 이 보고한 이미지 받기 시간 (Pulled 이벤트의 "in Xs")
  e2e_s       : 파드 스케줄 → 컨테이너 시작 (초 단위 타임스탬프)
  start_ms    : 컨테이너 안에서 대표 기동 명령(import torch 등) 실행 시간
  fullread_ms : 컨테이너 안에서 rootfs 전체를 읽는 시간 (지연 로딩이면 이때 나머지를 받아 옴)

이미지는 노드에 한 번 받으면 캐시되므로, 같은 크기대에서 태그만 다른 이미지 2개(a/b)로 반복을 대신한다.
사용: python3 soci-bench/run.py cpu nitro soci-fast   (결과: results/soci.jsonl)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGES = [
    ("small-a", "public.ecr.aws/docker/library/python:3.11-slim", "python3 -c 'import json,ssl,sqlite3,asyncio'"),
    ("small-b", "public.ecr.aws/docker/library/python:3.13-slim", "python3 -c 'import json,ssl,sqlite3,asyncio'"),
    ("mid-a", "mcr.microsoft.com/dotnet/sdk:9.0", "dotnet --version"),
    ("mid-b", "mcr.microsoft.com/dotnet/sdk:8.0", "dotnet --version"),
    ("large-a", "docker.io/pytorch/pytorch:2.7.1-cuda12.6-cudnn9-runtime", "python -c 'import torch'"),
    ("large-b", "docker.io/pytorch/pytorch:2.7.0-cuda12.6-cudnn9-runtime", "python -c 'import torch'"),
]
DESC = {"cpu": "A. 관리형 노드 그룹 (AL2023, SOCI 없음, gp3 125MB/s)",
        "nitro": "B. Auto Mode (Bottlerocket, SOCI, 125MB/s)",
        "soci-fast": "C. Auto Mode (Bottlerocket, SOCI, 1000MB/s)",
        "soci-off-fast": "A2. 관리형 (AL2023, SOCI 없음, gp3 1000MB/s)",
        "soci-pp": "D. 관리형 (AL2023, SOCI 병렬 pull/unpack, gp3 125MB/s)",
        "soci-pp-fast": "E. 관리형 (AL2023, SOCI 병렬 pull/unpack, gp3 1000MB/s)"}
LOCK = threading.Lock()


def kubectl(*args, input=None, check=True):
    return subprocess.run(["kubectl", *args], input=input, capture_output=True, text=True, check=check).stdout


def go_dur(s: str) -> float:
    """Go duration 문자열(예: 1m2.5s, 954ms) → 초."""
    tot = 0.0
    for v, u in re.findall(r"([\d.]+)(h|ms|m|s|µs|us)", s):
        tot += float(v) * {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "µs": 1e-6, "us": 1e-6}[u]
    return tot


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def run_one(cls, label, image, start, out):
    name = f"soci-{cls}-{label}"
    kubectl("-n", "rl-bench", "delete", "pod", name, "--ignore-not-found", "--wait=true")
    tpl = open(os.path.join(HERE, "pod.yaml.tpl")).read()
    y = tpl.replace("__NAME__", name).replace("__CLASS__", cls).replace("__IMAGE__", image).replace("__START__", start)
    kubectl("apply", "-f", "-", input=y)
    t0 = time.time()
    phase = ""
    while time.time() - t0 < 1800:
        phase = kubectl("-n", "rl-bench", "get", "pod", name, "-o", "jsonpath={.status.phase}", check=False)
        if phase in ("Succeeded", "Failed"):
            break
        time.sleep(3)
    pod = json.loads(kubectl("-n", "rl-bench", "get", "pod", name, "-o", "json"))
    ev = json.loads(kubectl("-n", "rl-bench", "get", "events", "--field-selector", f"involvedObject.name={name}", "-o", "json"))
    pulled = [e for e in ev["items"] if e.get("reason") == "Pulled"]
    msg = pulled[-1]["message"] if pulled else ""
    m = re.search(r" in ([\dhmsµu.]+) \(", msg)
    size = re.search(r"Image size: (\d+) bytes", msg)
    sched = next((c["lastTransitionTime"] for c in pod["status"].get("conditions", []) if c["type"] == "PodScheduled"), None)
    cs = (pod["status"].get("containerStatuses") or [{}])[0].get("state", {})
    started = (cs.get("terminated") or cs.get("running") or {}).get("startedAt")
    logs = kubectl("-n", "rl-bench", "logs", name, check=False)
    res = re.search(r"RESULT (\{.*\})", logs)
    row = {"cls": cls, "desc": DESC.get(cls, cls), "label": label, "image": image, "phase": phase,
           "node": pod["spec"].get("nodeName"), "pull_s": go_dur(m.group(1)) if m else None,
           "image_bytes": int(size.group(1)) if size else None,
           "e2e_s": (ts(started) - ts(sched)) if started and sched else None,
           **(json.loads(res.group(1)) if res else {}), "pulled_msg": msg[:200]}
    with LOCK:
        out.write(json.dumps(row, ensure_ascii=False) + "\n"); out.flush()
        print(f"[{cls}] {label}: pull={row['pull_s']}s e2e={row['e2e_s']}s start={row.get('start_ms')}ms "
              f"fullread={row.get('fullread_ms')}ms phase={phase}", flush=True)
    kubectl("-n", "rl-bench", "delete", "pod", name, "--wait=false", check=False)


def main():
    classes = sys.argv[1:] or ["cpu", "nitro", "soci-fast"]
    os.makedirs("results", exist_ok=True)
    out = open("results/soci.jsonl", "a")
    th = [threading.Thread(target=lambda c=c: [run_one(c, *img, out) for img in IMAGES]) for c in classes]
    for t in th:
        t.start()
    for t in th:
        t.join()


if __name__ == "__main__":
    main()
