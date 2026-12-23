# GPU 샌드박스 벤치마크 파드. __RC__ = runc(기본, runtimeClassName 없음) | gvisor-gpu
apiVersion: v1
kind: Pod
metadata: { name: gpu-bench-__NAME__, namespace: rl-bench, labels: { app: gpu-bench } }
spec:
  __RCLINE__
  restartPolicy: Never
  nodeSelector: { role: gpu }
  tolerations: [{ key: nvidia.com/gpu, operator: Exists, effect: NoSchedule }]
  containers:
    - name: bench
      image: pytorch/pytorch:2.7.1-cuda12.6-cudnn9-runtime
      command: ["bash", "-c", "pip install -q 'transformers>=4.51,<5' && python /code/gpu_bench.py"]
      env:
        - { name: RUNTIME, value: __NAME__ }
        - { name: HF_HOME, value: /results/hf-cache }
      resources: { limits: { nvidia.com/gpu: 1 } }
      volumeMounts:
        - { name: code, mountPath: /code }
        - { name: results, mountPath: /results }
  volumes:
    - { name: code, configMap: { name: gpu-code } }
    - { name: results, hostPath: { path: /var/lib/rl-results, type: DirectoryOrCreate } }
